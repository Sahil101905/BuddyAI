"""Persistent tasks and a single, bounded desktop worker. No model dependency."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
                owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
                action TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL, result TEXT, error TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL, status TEXT NOT NULL, timestamp TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversation_messages (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL, task_id TEXT NOT NULL,
                role TEXT NOT NULL, content TEXT NOT NULL, timestamp TEXT NOT NULL,
                UNIQUE(task_id, role)
            );
        """)
        # Never silently re-execute work that was interrupted by a restart.
        with self.lock, self.db:
            for row in self.db.execute("SELECT id FROM tasks WHERE status='running'").fetchall():
                self._transition(row['id'], 'failed', error='Service restarted during execution.')

    def _read(self, row):
        if row is None:
            raise KeyError('Task not found.')
        task = dict(row)
        task['payload'] = json.loads(task['payload'])
        task['result'] = json.loads(task['result']) if task['result'] is not None else None
        task['protocol_version'] = 1
        return task

    def get(self, task_id):
        with self.lock:
            return self._read(self.db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())

    def list(self):
        with self.lock:
            return [self._read(row) for row in self.db.execute(
                'SELECT * FROM tasks ORDER BY created_at DESC, id DESC LIMIT 100')]

    def submit(self, request):
        if not isinstance(request, dict) or set(request) != {
            'protocol_version', 'request_id', 'device_id', 'action', 'payload'
        }:
            raise ValueError('Expected protocol_version, request_id, device_id, action, payload only.')
        if type(request['protocol_version']) is not int or request['protocol_version'] != 1:
            raise ValueError('Unsupported protocol_version; expected 1.')
        for field in ('request_id', 'device_id'):
            if not isinstance(request[field], str) or not 1 <= len(request[field]) <= 128:
                raise ValueError(f'{field} must be a string of 1–128 characters.')
        action, payload = request['action'], request['payload']
        if not isinstance(payload, dict):
            raise ValueError('payload must be an object.')
        if action == 'demo.echo':
            if set(payload) != {'text'} or not isinstance(payload['text'], str) or len(payload['text']) > 2000:
                raise ValueError('demo.echo requires text of at most 2000 characters.')
        elif action in ('project.status', 'desktop.open_project'):
            if set(payload) != {'project'} or not isinstance(payload['project'], str) or not 1 <= len(payload['project']) <= 128:
                raise ValueError('A configured project name is required.')
        elif action == 'desktop.open_app':
            if set(payload) != {'app'} or not isinstance(payload['app'], str) or not 1 <= len(payload['app']) <= 128:
                raise ValueError('A configured application name is required.')
        elif action == 'conversation.reply':
            if set(payload) != {'conversation_id', 'text'}:
                raise ValueError('Expected conversation_id and text.')
            if not isinstance(payload['conversation_id'], str) or not 1 <= len(payload['conversation_id']) <= 128:
                raise ValueError('Invalid conversation ID.')
            if not isinstance(payload['text'], str) or not payload['text'].strip() or len(payload['text']) > 8000:
                raise ValueError('Conversation messages must contain 1–8000 characters.')
        else:
            raise ValueError('Unsupported action.')
        encoded = json.dumps(payload, sort_keys=True)
        with self.lock, self.db:
            existing = self.db.execute('SELECT * FROM tasks WHERE request_id=?', (request['request_id'],)).fetchone()
            if existing:
                if (existing['device_id'], existing['action'], existing['payload']) != (request['device_id'], action, encoded):
                    raise Conflict('request_id already belongs to a different request.')
                return self._read(existing), False
            task_id, timestamp = str(uuid4()), now()
            self.db.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?)', (
                task_id, request['request_id'], 'sahil', request['device_id'], action,
                encoded, 'queued', None, None, timestamp, timestamp))
            self.db.execute('INSERT INTO events(task_id,status,timestamp) VALUES (?,?,?)',
                            (task_id, 'queued', timestamp))
            if action == 'conversation.reply':
                self.db.execute('INSERT INTO conversation_messages(conversation_id,task_id,role,content,timestamp) VALUES (?,?,?,?,?)',
                                (payload['conversation_id'], task_id, 'user', payload['text'], timestamp))
            return self.get(task_id), True

    def _transition(self, task_id, status, result=None, error=None):
        timestamp = now()
        self.db.execute('UPDATE tasks SET status=?,result=?,error=?,updated_at=? WHERE id=?',
                        (status, json.dumps(result) if result is not None else None, error, timestamp, task_id))
        self.db.execute('INSERT INTO events(task_id,status,timestamp) VALUES (?,?,?)',
                        (task_id, status, timestamp))

    def claim(self, conversation=False):
        with self.lock, self.db:
            condition = "action='conversation.reply'" if conversation else "action!='conversation.reply'"
            row = self.db.execute(f"SELECT id FROM tasks WHERE status='queued' AND {condition} ORDER BY created_at, id LIMIT 1").fetchone()
            if row is None:
                return None
            self._transition(row['id'], 'running')
            return self.get(row['id'])

    def finish(self, task_id, result=None, error=None):
        with self.lock, self.db:
            task = self.get(task_id)
            if task['status'] == 'running':
                self._transition(task_id, 'failed' if error is not None else 'completed', result, error)
                if task['action'] == 'conversation.reply' and error is None:
                    self.db.execute('INSERT OR IGNORE INTO conversation_messages(conversation_id,task_id,role,content,timestamp) VALUES (?,?,?,?,?)',
                                    (task['payload']['conversation_id'], task_id, 'assistant', result['text'], now()))

    def messages(self, conversation_id, through_task=None, limit=100):
        with self.lock:
            boundary = self.db.execute('SELECT created_at FROM tasks WHERE id=?',
                                       (through_task,)).fetchone() if through_task else None
            rows = self.db.execute('''SELECT m.*, t.status, t.error FROM conversation_messages m
                JOIN tasks t ON t.id=m.task_id WHERE conversation_id=? AND t.created_at<=?
                ORDER BY t.created_at DESC, t.id DESC, m.sequence DESC LIMIT ?''',
                (conversation_id, boundary['created_at'] if boundary else '9999', limit)).fetchall()
            return [dict(row) for row in reversed(rows)]

    def cancel(self, task_id):
        with self.lock, self.db:
            task = self.get(task_id)
            if task['status'] in ('queued', 'running'):
                self._transition(task_id, 'cancelled')
                if task['action'] == 'conversation.reply':
                    for child in self.db.execute("SELECT id FROM tasks WHERE request_id LIKE ? AND status IN ('queued','running')",
                                                 ('tool-' + task_id + '-%',)).fetchall():
                        self._transition(child['id'], 'cancelled')
            return self.get(task_id)

    def events(self, task_id):
        with self.lock:
            self.get(task_id)
            return [dict(row) for row in self.db.execute(
                'SELECT * FROM events WHERE task_id=? ORDER BY sequence', (task_id,))]

    def close(self):
        self.db.close()


class DesktopWorker:
    def __init__(self, store, projects=None, apps=None):
        self.store = store
        self.projects = {key: Path(value).resolve() for key, value in (projects or {}).items()}
        self.apps = {key: Path(value).resolve() for key, value in (apps or {}).items()}
        self.processes = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name='buddy-worker', daemon=True)

    def execute(self, task):
        if task['action'] == 'demo.echo':
            return {'text': task['payload']['text'], 'execution_mode': 'demo'}
        if task['action'] == 'desktop.open_app':
            app = task['payload']['app']
            executable = self.apps.get(app)
            if executable is None or not executable.is_file():
                raise ValueError('Application is not configured or installed.')
            launched = self._launch_for_task(task, [str(executable)])
            return {'app': app, 'launched': launched, 'execution_mode': 'real'}
        project = task['payload']['project']
        if project not in self.projects:
            raise ValueError('Project is not configured on this desktop.')
        path = self.projects[project]
        if not path.is_dir():
            raise ValueError('Configured project directory does not exist.')
        if task['action'] == 'desktop.open_project':
            if sys.platform == 'win32':
                command = [str(Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'explorer.exe'), str(path)]
            elif sys.platform == 'darwin':
                command = ['open', str(path)]
            else:
                command = ['xdg-open', str(path)]
            launched = self._launch_for_task(task, command)
            return {'project': project, 'launched': launched, 'execution_mode': 'real'}
        # Request payloads never provide paths, commands or command-line options.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')
        proc = subprocess.run(
            ['git', '-c', 'core.fsmonitor=false', '-C', str(path), 'status',
             '--short', '--branch', '--untracked-files=no'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=10, env=env, shell=False,
        )
        if proc.returncode:
            raise ValueError('Git status failed; check that the configured directory is a trusted repository.')
        return {'project': project, 'git_status': proc.stdout[:16000],
                'truncated': len(proc.stdout) > 16000, 'execution_mode': 'real',
                'includes_untracked': False}

    def _launch_for_task(self, task, command):
        with self.store.lock:
            if self.store.get(task['id'])['status'] != 'running':
                return False
            self._launch(command)
            return True

    def _launch(self, command):
        # Only desktop-configured executables or OS folder openers, without model-supplied arguments.
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith('GIT_') and
               not any(word in k.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD'))}
        process = subprocess.Popen(command, shell=False, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes = [proc for proc in self.processes if proc.poll() is None]
        self.processes.append(process)

    def step(self):
        task = self.store.claim()
        if task is None:
            return False
        try:
            result = self.execute(task)
        except subprocess.TimeoutExpired:
            self.store.finish(task['id'], error='Git status exceeded the 10 second limit.')
        except (OSError, ValueError):
            self.store.finish(task['id'], error='Action failed. Check Git installation and project configuration.')
        else:
            self.store.finish(task['id'], result=result)
        return True

    def run(self):
        while not self.stop.is_set():
            if not self.step():
                self.stop.wait(0.1)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=12)
