"""Loopback-only HTTP API and dashboard, using the Python standard library."""

from __future__ import annotations

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets

from .core import Conflict, DesktopWorker, Store
from .conversation import ConversationWorker
from .provider import OpenAIProvider, ProviderError, Settings


def make_server(store, token, port=8766, projects=None, apps=None, settings_loader=None, provider_factory=None):
    settings_loader = settings_loader or Settings.load
    provider_factory = provider_factory or OpenAIProvider
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Do not log headers, payloads, project paths or tokens.

        def send(self, status, value, content_type='application/json; charset=utf-8'):
            data = (json.dumps(value) if content_type.startswith('application/json') else value).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def route(self):
            store = self.server.store
            host = self.headers.get('Host', '')
            allowed_hosts = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            if host not in allowed_hosts:
                return self.send(403, {'error': 'Invalid Host.'})
            origin = self.headers.get('Origin')
            if origin is not None and origin not in {f'http://{host}'}:
                return self.send(403, {'error': 'Cross-origin requests are not supported.'})
            if self.command == 'GET' and self.path == '/health':
                return self.send(200, {'status': 'ok', 'protocol_version': 1})
            static = {'/': ('index.html', 'text/html; charset=utf-8'),
                      '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                      '/chat.js': ('chat.js', 'text/javascript; charset=utf-8'),
                      '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if self.command == 'GET' and self.path in static:
                filename, mime = static[self.path]
                return self.send(200, (Path(__file__).parent / 'web' / filename).read_text(encoding='utf-8'), mime)
            supplied = self.headers.get('Authorization', '')
            if not hmac.compare_digest(supplied.encode(), f'Bearer {token}'.encode()):
                return self.send(401, {'error': 'A valid Bearer token is required.'})
            if self.command == 'GET' and self.path == '/v1/projects':
                return self.send(200, {'projects': sorted(projects or {})})
            if self.command == 'GET' and self.path == '/v1/model':
                return self.send(200, {**settings_loader().public(), 'projects': sorted(projects or {}),
                                       'apps': sorted(apps or {})})
            if self.command == 'POST' and self.path == '/v1/transcriptions':
                mime = self.headers.get('Content-Type', '').split(';')[0].strip()
                if mime not in ('audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav'):
                    return self.send(415, {'error': 'Use WebM, MP4, Ogg or WAV audio.'})
                settings = settings_loader()
                if not settings.api_key:
                    return self.send(503, {'error': 'Add OPENAI_API_KEY to your local .env file first.'})
                audio = self.read_body(5_000_000)
                return self.send(200, provider_factory(settings).transcribe(audio, mime))
            parts = self.path.strip('/').split('/')
            if self.command == 'GET' and len(parts) == 3 and parts[:2] == ['v1', 'conversations']:
                if len(parts[2]) > 128:
                    raise ValueError('Invalid conversation ID.')
                return self.send(200, {'messages': store.messages(parts[2])})
            if self.path == '/v1/tasks':
                if self.command == 'GET':
                    return self.send(200, {'tasks': store.list()})
                if self.command == 'POST':
                    if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                        return self.send(415, {'error': 'Use application/json.'})
                    body = self.read_body(65536)
                    request = json.loads(body)
                    if len(body) > 16384 and (not isinstance(request, dict) or request.get('action') != 'conversation.reply'):
                        raise BodyTooLarge()
                    if isinstance(request, dict) and request.get('action') == 'conversation.reply' and not settings_loader().api_key:
                        return self.send(503, {'error': 'Add OPENAI_API_KEY to your local .env file first.'})
                    task, created = store.submit(request)
                    return self.send(201 if created else 200, task)
            if len(parts) in (3, 4) and parts[:2] == ['v1', 'tasks']:
                task_id = parts[2]
                if self.command == 'GET' and len(parts) == 3:
                    return self.send(200, store.get(task_id))
                if self.command == 'GET' and len(parts) == 4 and parts[3] == 'events':
                    return self.send(200, {'events': store.events(task_id)})
                if self.command == 'POST' and len(parts) == 4 and parts[3] == 'cancel':
                    return self.send(200, store.cancel(task_id))
            return self.send(404, {'error': 'Route not found.'})

        def read_body(self, maximum):
            size = int(self.headers.get('Content-Length', '0'))
            if not 1 <= size <= maximum or self.headers.get('Transfer-Encoding'):
                raise BodyTooLarge()
            self.connection.settimeout(5)
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError('Incomplete body.')
            return body

        def handle_request(self):
            try:
                self.route()
            except Conflict as exc:
                self.send(409, {'error': str(exc)})
            except BodyTooLarge:
                self.send(413, {'error': 'Request body exceeds the endpoint limit or is empty.'})
            except ProviderError as exc:
                self.send(502, {'error': str(exc)})
            except KeyError:
                self.send(404, {'error': 'Task not found.'})
            except (ValueError, UnicodeError, RecursionError):
                self.send(400, {'error': 'Invalid request or unsupported action. See docs/protocol.md.'})
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        do_GET = handle_request
        do_POST = handle_request

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.store = store
    return server


class BodyTooLarge(ValueError):
    pass


def main():
    parser = argparse.ArgumentParser(description='Buddy Core V0 (local desktop only)')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--data-dir', type=Path, default=Path('.buddy'))
    parser.add_argument('--projects', type=Path, help='Local JSON mapping of project names to trusted repository paths')
    parser.add_argument('--apps', type=Path, help='Local JSON mapping of application names to installed executable paths')
    parser.add_argument('--env-file', type=Path, default=Path('.env'), help='Local model configuration; never sent to clients')
    args = parser.parse_args()
    projects = json.loads(args.projects.read_text(encoding='utf-8')) if args.projects else {}
    apps = json.loads(args.apps.read_text(encoding='utf-8')) if args.apps else {}
    if not isinstance(projects, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in projects.items()
    ):
        parser.error('Projects must be a JSON object mapping names to paths.')
    if not isinstance(apps, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in apps.items()):
        parser.error('Apps must be a JSON object mapping names to executable paths.')
    settings_loader = lambda: Settings.load(args.env_file)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    token_path = args.data_dir / 'token'
    token = os.environ.get('BUDDY_API_TOKEN')
    if token is None:
        if not token_path.exists():
            with token_path.open('x', encoding='utf-8') as file:
                file.write(secrets.token_urlsafe(32))
            token_path.chmod(0o600)
        token = token_path.read_text(encoding='utf-8').strip()
    if len(token) < 32:
        parser.error('BUDDY_API_TOKEN or the token file must contain at least 32 characters.')
    # Bind first: a second instance on this port must not recover the active
    # instance's running tasks before it discovers that the port is occupied.
    server = make_server(None, token, args.port, projects, apps, settings_loader)
    store = Store(args.data_dir / 'tasks.sqlite3')
    server.store = store
    worker = DesktopWorker(store, projects, apps)
    conversation = ConversationWorker(store, projects, apps, settings_loader)
    worker.start()
    conversation.start()
    print(f'Buddy Core: http://127.0.0.1:{server.server_port}')
    print('API token: BUDDY_API_TOKEN environment variable' if os.environ.get('BUDDY_API_TOKEN')
          else f'API token file: {token_path.resolve()} (paste into the dashboard)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        conversation.close()
        worker.close()
        store.close()
