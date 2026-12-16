import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from buddy.core import Conflict, DesktopWorker, Store
from buddy.server import make_server


def request(request_id='request-1', device='openframe-simulator', action='demo.echo', payload=None):
    return {'protocol_version': 1, 'request_id': request_id, 'device_id': device,
            'action': action, 'payload': {'text': 'Check MORPH'} if payload is None else payload}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'tasks.db'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_retry_reuses_task_and_conflicting_retry_fails(self):
        first, created = self.store.submit(request())
        second, repeated = self.store.submit(request())
        self.assertTrue(created)
        self.assertFalse(repeated)
        self.assertEqual(first['id'], second['id'])
        with self.assertRaises(Conflict):
            self.store.submit(request(payload={'text': 'Different request'}))
        self.assertEqual(len(self.store.events(first['id'])), 1)

    def test_task_and_ordered_events_survive_restart(self):
        task, _ = self.store.submit(request())
        DesktopWorker(self.store).step()
        self.store.close()
        self.store = Store(self.path)
        result = self.store.get(task['id'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['result']['text'], 'Check MORPH')
        self.assertEqual(result['owner_id'], 'sahil')
        events = self.store.events(task['id'])
        self.assertEqual([e['status'] for e in events], ['queued', 'running', 'completed'])
        self.assertEqual([e['sequence'] for e in events], sorted(e['sequence'] for e in events))

    def test_queued_cancellation_prevents_execution(self):
        task, _ = self.store.submit(request())
        self.store.cancel(task['id'])
        self.assertFalse(DesktopWorker(self.store).step())
        self.assertEqual(self.store.get(task['id'])['status'], 'cancelled')

    def test_cancelled_running_task_cannot_be_overwritten(self):
        task, _ = self.store.submit(request())
        self.store.claim()
        self.store.cancel(task['id'])
        self.store.finish(task['id'], result={'should': 'be discarded'})
        self.assertEqual(self.store.get(task['id'])['status'], 'cancelled')
        self.assertIsNone(self.store.get(task['id'])['result'])

    def test_restart_marks_interrupted_task_failed_without_replay(self):
        task, _ = self.store.submit(request())
        self.store.claim()
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.get(task['id'])['status'], 'failed')
        self.assertFalse(DesktopWorker(self.store).step())

    def test_concurrent_retries_create_one_task(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.store.submit(request())[0]['id'])) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 8)
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(len(self.store.list()), 1)

    def test_untrusted_payloads_do_not_become_commands_or_identity(self):
        bad = [request(action='shell', payload={'command': 'anything'}),
               request(action='project.status', payload={'path': '/tmp'}),
               {**request(), 'owner_id': 'simran'},
               {**request(), 'protocol_version': True},
               request(payload={'text': 'x' * 2001})]
        for value in bad:
            with self.subTest(value=str(value)[:80]), self.assertRaises(ValueError):
                self.store.submit(value)

    def test_real_git_status_only_for_configured_project(self):
        repo = Path(self.temp.name) / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', str(repo)], check=True, capture_output=True)
        task, _ = self.store.submit(request(action='project.status', payload={'project': 'morph'}))
        worker = DesktopWorker(self.store, {'morph': repo})
        worker.step()
        result = self.store.get(task['id'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['result']['execution_mode'], 'real')
        self.assertIn('##', result['result']['git_status'])
        missing, _ = self.store.submit(request('missing', action='project.status', payload={'project': 'unconfigured'}))
        worker.step()
        self.assertEqual(self.store.get(missing['id'])['status'], 'failed')


class APITests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.token = 'test-token-which-is-at-least-32-characters'
        self.server = make_server(self.store, self.token, port=0, projects={'morph': '/placeholder'})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.store.close()

    def call(self, path, method='GET', value=None, authenticated=True, headers=None):
        supplied = {'Content-Type': 'application/json'}
        if authenticated:
            supplied['Authorization'] = f'Bearer {self.token}'
        supplied.update(headers or {})
        req = Request(self.base + path, method=method,
                      data=json.dumps(value).encode() if value is not None else None, headers=supplied)
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.loads(response.read())

    def test_two_interfaces_share_task_history_and_result(self):
        status, task = self.call('/v1/tasks', 'POST', request())
        self.assertEqual(status, 201)
        DesktopWorker(self.store).step()
        _, tasks = self.call('/v1/tasks')  # A second client reads the same durable task.
        self.assertEqual(tasks['tasks'][0]['id'], task['id'])
        self.assertEqual(tasks['tasks'][0]['result']['text'], 'Check MORPH')
        _, events = self.call(f"/v1/tasks/{task['id']}/events")
        self.assertEqual(events['events'][-1]['status'], 'completed')
        status, duplicate = self.call('/v1/tasks', 'POST', request())
        self.assertEqual(status, 200)
        self.assertEqual(duplicate['id'], task['id'])

    def test_auth_protects_reads_submissions_and_cancellation(self):
        for path, method, body in [('/v1/tasks', 'GET', None), ('/v1/tasks', 'POST', request()),
                                    ('/v1/projects', 'GET', None), ('/v1/tasks/unknown/cancel', 'POST', None)]:
            with self.subTest(path=path, method=method):
                self.assertEqual(self.call(path, method, body, authenticated=False)[0], 401)
        self.assertEqual(self.call('/v1/tasks', headers={'Authorization': 'Bearer wrong'})[0], 401)

    def test_background_worker_completes_a_submitted_task(self):
        worker = DesktopWorker(self.store)
        worker.start()
        try:
            _, task = self.call('/v1/tasks', 'POST', request())
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                _, current = self.call(f"/v1/tasks/{task['id']}")
                if current['status'] == 'completed':
                    break
                worker.stop.wait(0.02)
            self.assertEqual(current['status'], 'completed')
            self.assertEqual(current['result']['execution_mode'], 'demo')
        finally:
            worker.close()

    def test_browser_origin_and_dns_rebinding_rejected(self):
        self.assertEqual(self.call('/v1/tasks', headers={'Origin': 'https://other.example'})[0], 403)
        self.assertEqual(self.call('/health', headers={'Host': 'other.example'})[0], 403)
        self.assertEqual(self.call('/v1/tasks', headers={'Origin': self.base})[0], 200)

    def test_protocol_errors_and_request_conflict(self):
        self.assertEqual(self.call('/v1/tasks', 'POST', {'bad': 'request'})[0], 400)
        self.assertEqual(self.call('/v1/tasks', 'POST', request(), headers={'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.call('/v1/tasks', 'POST', request(payload={'text': 'x' * 17000}))[0], 413)
        self.call('/v1/tasks', 'POST', request())
        self.assertEqual(self.call('/v1/tasks', 'POST', request(payload={'text': 'changed'}))[0], 409)
        self.assertEqual(self.call('/v1/tasks/not-found')[0], 404)

    def test_cancel_from_another_interface_and_terminal_idempotence(self):
        _, task = self.call('/v1/tasks', 'POST', request())
        for _ in range(2):
            status, cancelled = self.call(f"/v1/tasks/{task['id']}/cancel", 'POST')
            self.assertEqual(status, 200)
            self.assertEqual(cancelled['status'], 'cancelled')
        self.assertEqual(len(self.store.events(task['id'])), 2)

    def test_dashboard_has_no_embedded_token_and_sets_security_headers(self):
        with urlopen(self.base, timeout=5) as response:
            page = response.read().decode()
            self.assertIn('Start a task', page)
            self.assertNotIn(self.token, page)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])


if __name__ == '__main__':
    unittest.main()
