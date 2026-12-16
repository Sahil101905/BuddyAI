from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from buddy.conversation import ConversationWorker
from buddy.core import DesktopWorker, Store
from buddy.provider import OpenAIProvider, ProviderError, Settings
from buddy.server import make_server


def turn(identifier='turn-1', text='Check Buddy', conversation='conversation-1'):
    return {'protocol_version': 1, 'request_id': identifier, 'device_id': 'test-chat',
            'action': 'conversation.reply', 'payload': {'conversation_id': conversation, 'text': text}}


def reply(text):
    return {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
             'content': [{'type': 'output_text', 'text': text}]}]}


def call(name, arguments, call_id='call-1'):
    return {'status': 'completed', 'output': [
        {'type': 'reasoning', 'id': 'reasoning-1', 'encrypted_content': 'opaque-reasoning', 'summary': []},
        {'type': 'function_call', 'name': name, 'arguments': json.dumps(arguments), 'call_id': call_id}]}


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.inputs = []

    def respond(self, instructions, inputs, tools):
        self.inputs.append(deepcopy(inputs))
        return self.responses.pop(0)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        initialized = subprocess.run(['git', 'init', str(self.repo)], capture_output=True, text=True)
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        self.store = Store(Path(self.temp.name) / 'tasks.db')
        self.desktop = DesktopWorker(self.store, {'buddy': self.repo})

    def tearDown(self):
        if self.desktop.thread.is_alive():
            self.desktop.close()
        self.store.close()
        self.temp.cleanup()

    def worker(self, provider, apps=None):
        return ConversationWorker(self.store, {'buddy': self.repo}, apps,
                                  settings_loader=lambda: Settings('test-key'),
                                  provider_factory=lambda settings: provider)

    def test_model_tool_result_round_trip_with_real_git_and_opaque_reasoning(self):
        provider = FakeProvider([call('check_project', {'project': 'buddy'}), reply('Buddy has no commits yet.')])
        worker = self.worker(provider)
        self.desktop.start()
        task, _ = self.store.submit(turn())
        worker.step()
        task = self.store.get(task['id'])
        self.assertEqual(task['status'], 'completed')
        receipt = task['result']['tools'][0]
        self.assertEqual(receipt['status'], 'completed')
        self.assertIn('##', receipt['result']['git_status'])
        self.assertEqual(self.store.get(receipt['task_id'])['action'], 'project.status')
        self.assertEqual(provider.inputs[1][1]['encrypted_content'], 'opaque-reasoning')
        self.assertEqual(provider.inputs[1][-1]['type'], 'function_call_output')
        self.assertEqual([m['role'] for m in self.store.messages('conversation-1')], ['user', 'assistant'])

    def test_followup_includes_completed_previous_reply_but_not_future_turn(self):
        first, _ = self.store.submit(turn(text='Hello'))
        second, _ = self.store.submit(turn('turn-2', 'What did I say?'))
        third, _ = self.store.submit(turn('turn-3', 'Future message'))
        provider = FakeProvider([reply('Hi Sahil'), reply('You said hello.')])
        worker = self.worker(provider)
        worker.step()
        worker.step()
        self.assertEqual([m['content'] for m in provider.inputs[1]], ['Hello', 'Hi Sahil', 'What did I say?'])
        # History must be chronological by turn, not by delayed message insertion.
        self.assertNotIn('Future message', str(provider.inputs[1]))
        self.assertEqual(self.store.get(third['id'])['status'], 'queued')

    def test_context_is_bounded_and_other_conversations_are_excluded(self):
        for index in range(20):
            task, _ = self.store.submit(turn(f'old-{index}', 'x' * 8000))
            self.store.claim(conversation=True)
            self.store.finish(task['id'], {'text': 'Previous reply'})
        self.store.submit(turn('unrelated', 'Private unrelated text', 'other-conversation'))
        # Leave the unrelated task queued; invoke the desired task explicitly.
        task, _ = self.store.submit(turn('current', 'Current request'))
        provider = FakeProvider([reply('Done')])
        self.store.db.execute("UPDATE tasks SET status='running' WHERE id=?", (task['id'],))
        result = self.worker(provider).execute(self.store.get(task['id']))
        inputs = provider.inputs[0]
        self.assertLessEqual(len(inputs), 12)
        self.assertLessEqual(sum(len(m['content']) for m in inputs), 24000)
        self.assertNotIn('Private unrelated text', str(inputs))
        self.assertEqual(inputs[-1]['content'], 'Current request')
        self.assertEqual(result['text'], 'Done')

    def test_unknown_tools_or_model_supplied_paths_do_not_execute(self):
        provider = FakeProvider([call('open_project', {'project': '../../secret', 'command': 'cmd'}), reply('Unavailable')])
        task, _ = self.store.submit(turn())
        self.worker(provider).step()
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(self.store.get(task['id'])['result']['tools'][0]['status'], 'failed')

    def test_cancel_during_model_request_stops_subsequent_tool_execution(self):
        task, _ = self.store.submit(turn())
        provider = FakeProvider([])
        def respond(*args):
            self.store.cancel(task['id'])
            return call('open_project', {'project': 'buddy'})
        provider.respond = respond
        self.worker(provider).step()
        self.assertEqual(self.store.get(task['id'])['status'], 'cancelled')
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(len(self.store.messages('conversation-1')), 1)

    def test_cancellation_cascades_to_pending_child(self):
        parent, _ = self.store.submit(turn())
        self.store.claim(conversation=True)
        child, _ = self.store.submit({'protocol_version': 1, 'request_id': 'tool-' + parent['id'] + '-child',
                                     'device_id': 'test', 'action': 'desktop.open_project', 'payload': {'project': 'buddy'}})
        self.store.cancel(parent['id'])
        with patch('buddy.core.subprocess.Popen') as launch:
            self.assertFalse(self.desktop.step())
            launch.assert_not_called()
        self.assertEqual(self.store.get(child['id'])['status'], 'cancelled')

    def test_model_round_limit_does_not_loop_forever(self):
        provider = FakeProvider([call('list_capabilities', {}, f'call-{i}') for i in range(4)])
        task, _ = self.store.submit(turn())
        self.worker(provider).step()
        task = self.store.get(task['id'])
        self.assertEqual(task['status'], 'failed')
        self.assertIn('round limit', task['error'])
        self.assertEqual(len(provider.inputs), 4)

    def test_slow_model_does_not_block_direct_desktop_tasks(self):
        entered, release = threading.Event(), threading.Event()
        provider = FakeProvider([])
        def respond(*args):
            entered.set()
            release.wait(3)
            return reply('Hello')
        provider.respond = respond
        worker = self.worker(provider)
        self.desktop.start()
        worker.start()
        try:
            parent, _ = self.store.submit(turn())
            self.assertTrue(entered.wait(2))
            direct, _ = self.store.submit({'protocol_version': 1, 'request_id': 'direct', 'device_id': 'morph',
                                          'action': 'demo.echo', 'payload': {'text': 'Immediate feedback'}})
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline and self.store.get(direct['id'])['status'] != 'completed':
                release.wait(0.02)
            self.assertEqual(self.store.get(direct['id'])['status'], 'completed')
            self.assertEqual(self.store.get(parent['id'])['status'], 'running')
        finally:
            release.set()
            worker.close()

    def test_configured_app_launch_uses_exact_executable_without_arguments(self):
        executable = self.repo / 'app.exe'
        executable.write_bytes(b'test fixture - never executed')
        desktop = DesktopWorker(self.store, {}, {'editor': executable})
        task, _ = self.store.submit({'protocol_version': 1, 'request_id': 'open-app', 'device_id': 'test',
                                     'action': 'desktop.open_app', 'payload': {'app': 'editor'}})
        process = Mock()
        process.poll.return_value = None
        with patch('buddy.core.os.environ', {**dict(os.environ), 'OPENAI_API_KEY': 'secret', 'BUDDY_API_TOKEN': 'secret'}), \
                patch('buddy.core.subprocess.Popen', return_value=process) as launch:
            desktop.step()
        self.assertEqual(launch.call_args.args[0], [str(executable.resolve())])
        self.assertFalse(launch.call_args.kwargs['shell'])
        self.assertNotIn('OPENAI_API_KEY', launch.call_args.kwargs['env'])
        self.assertTrue(self.store.get(task['id'])['result']['launched'])

    def test_cancelled_claimed_launch_never_spawns(self):
        executable = self.repo / 'app.exe'
        executable.write_bytes(b'not executable')
        desktop = DesktopWorker(self.store, {}, {'editor': executable})
        task, _ = self.store.submit({'protocol_version': 1, 'request_id': 'cancel-launch', 'device_id': 'test',
                                     'action': 'desktop.open_app', 'payload': {'app': 'editor'}})
        claimed = self.store.claim()
        self.store.cancel(task['id'])
        with patch('buddy.core.subprocess.Popen') as launch:
            result = desktop.execute(claimed)
            launch.assert_not_called()
        self.assertFalse(result['launched'])


class ProviderTests(unittest.TestCase):
    def transport(self, data):
        transport = Mock()
        transport.return_value = BytesIO(json.dumps(data).encode())
        return transport

    def test_responses_request_uses_server_key_and_bounded_settings(self):
        transport = self.transport(reply('Hello'))
        provider = OpenAIProvider(Settings('secret-key'), transport)
        provider.respond('instructions', [{'role': 'user', 'content': 'Hello'}], [])
        request = transport.call_args.args[0]
        data = json.loads(request.data)
        self.assertEqual(data['model'], 'gpt-6.2-sol')
        self.assertEqual(data['reasoning']['effort'], 'low')
        self.assertFalse(data['store'])
        self.assertEqual(data['include'], ['reasoning.encrypted_content'])
        self.assertNotIn('secret-key', request.data.decode())
        self.assertNotIn('secret-key', repr(provider.settings))
        self.assertEqual(request.full_url, 'https://api.openai.com/v1/responses')

    def test_missing_key_never_contacts_provider(self):
        transport = Mock()
        with self.assertRaises(ProviderError):
            OpenAIProvider(Settings(), transport).respond('system', [], [])
        transport.assert_not_called()

    def test_billing_error_does_not_expose_upstream_body_or_key(self):
        transport = Mock(side_effect=HTTPError('https://api.openai.com', 429, 'secret-key', {}, BytesIO(b'secret-key')))
        with self.assertRaises(ProviderError) as caught:
            OpenAIProvider(Settings('secret-key'), transport).respond('system', [], [])
        self.assertIn('credit limit', str(caught.exception))
        self.assertNotIn('secret-key', str(caught.exception))

    def test_transcription_is_multipart_and_rejects_invalid_audio_before_upload(self):
        transport = self.transport({'text': 'Open Buddy'})
        provider = OpenAIProvider(Settings('secret-key'), transport)
        self.assertEqual(provider.transcribe(b'fake-audio', 'audio/webm')['text'], 'Open Buddy')
        request = transport.call_args.args[0]
        self.assertIn(b'name="model"', request.data)
        self.assertIn(b'gpt-transcribe', request.data)
        self.assertIn(b'fake-audio', request.data)
        self.assertNotIn(b'secret-key', request.data)
        transport.reset_mock()
        with self.assertRaises(ValueError):
            provider.transcribe(b'x', 'text/html')
        transport.assert_not_called()

    def test_settings_reload_key_from_file_and_environment_takes_precedence(self):
        with tempfile.TemporaryDirectory() as folder, patch('buddy.provider.os.environ', {}):
            path = Path(folder) / '.env'
            path.write_text('OPENAI_API_KEY=first\n', encoding='utf-8')
            self.assertTrue(Settings.load(path).public()['configured'])
            path.write_text('OPENAI_API_KEY=second\nBUDDY_MODEL=gpt-6.3-astra\n', encoding='utf-8')
            self.assertEqual(Settings.load(path).api_key, 'second')
            self.assertEqual(Settings.load(path).model, 'gpt-6.3-astra')
            with patch('buddy.provider.os.environ', {'OPENAI_API_KEY': 'environment-key'}):
                self.assertEqual(Settings.load(path).api_key, 'environment-key')


class ConversationAPITests(unittest.TestCase):
    def test_key_status_and_missing_key_errors_do_not_expose_credentials(self):
        from urllib.request import Request, urlopen
        store = Store(':memory:')
        server = make_server(store, 'installation-token', port=0, settings_loader=lambda: Settings())
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            headers = {'Authorization': 'Bearer installation-token', 'Content-Type': 'application/json'}
            with urlopen(Request(base + '/v1/model', headers=headers)) as response:
                data = json.load(response)
                self.assertFalse(data['configured'])
                self.assertNotIn('api_key', data)
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(base + '/v1/tasks', data=json.dumps(turn()).encode(), headers=headers))
            self.assertEqual(caught.exception.code, 503)
            self.assertEqual(store.list(), [])
            with self.assertRaises(HTTPError) as caught:
                urlopen(base + '/v1/conversations/conversation-1')
            self.assertEqual(caught.exception.code, 401)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            store.close()


if __name__ == '__main__':
    unittest.main()
