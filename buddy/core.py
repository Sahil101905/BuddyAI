"""Persistent tasks and a single, bounded desktop worker. No model dependency."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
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
        elif action == 'project.status':
            if set(payload) != {'project'} or not isinstance(payload['project'], str) or not 1 <= len(payload['project']) <= 128:
                raise ValueError('project.status requires a configured project name.')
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
            return self.get(task_id), True

    def _transition(self, task_id, status, result=None, error=None):
        timestamp = now()
        self.db.execute('UPDATE tasks SET status=?,result=?,error=?,updated_at=? WHERE id=?',
                        (status, json.dumps(result) if result is not None else None, error, timestamp, task_id))
        self.db.execute('INSERT INTO events(task_id,status,timestamp) VALUES (?,?,?)',
                        (task_id, status, timestamp))

    def claim(self):
        with self.lock, self.db:
            row = self.db.execute("SELECT id FROM tasks WHERE status='queued' ORDER BY created_at, id LIMIT 1").fetchone()
            if row is None:
                return None
            self._transition(row['id'], 'running')
            return self.get(row['id'])

    def finish(self, task_id, result=None, error=None):
        with self.lock, self.db:
            if self.get(task_id)['status'] == 'running':
                self._transition(task_id, 'failed' if error is not None else 'completed', result, error)

    def cancel(self, task_id):
        with self.lock, self.db:
            if self.get(task_id)['status'] in ('queued', 'running'):
                self._transition(task_id, 'cancelled')
            return self.get(task_id)

    def events(self, task_id):
        with self.lock:
            self.get(task_id)
            return [dict(row) for row in self.db.execute(
                'SELECT * FROM events WHERE task_id=? ORDER BY sequence', (task_id,))]

    def close(self):
        self.db.close()


class DesktopWorker:
    def __init__(self, store, projects=None):
        self.store = store
        self.projects = {key: Path(value).resolve() for key, value in (projects or {}).items()}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name='buddy-worker', daemon=True)

    def execute(self, task):
        if task['action'] == 'demo.echo':
            return {'text': task['payload']['text'], 'execution_mode': 'demo'}
        project = task['payload']['project']
        if project not in self.projects:
            raise ValueError('Project is not configured on this desktop.')
        path = self.projects[project]
        if not path.is_dir():
            raise ValueError('Configured project directory does not exist.')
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
