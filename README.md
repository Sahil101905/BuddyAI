# BuddyAI

Buddy is Sahil's shared intelligence and task layer for desktop, MORPH, OpenFrame,
and a future physical Buddy companion. Each device keeps its own repository and
local controls. Buddy Core owns the shared task history and routes work.

This first slice is a **working task service**, not an AI assistant yet. It has:

- A browser dashboard suitable for prototyping a future touchscreen interface.
- A versioned HTTP API, persistent SQLite tasks, and ordered task events.
- Request deduplication, queued/running cancellation, and restart recovery.
- A demo message action and a real, read-only Git status action.
- A local bearer token; no arbitrary shell execution or robot motion.

## Run locally

Install Python 3.11 or newer and Git. There are no Python package dependencies.
Run from the repository root:

```powershell
python -m buddy
```

If Windows provides Python as `py`, use `py -3 -m buddy` instead. Open
<http://127.0.0.1:8766>. The first run generates `.buddy/token`. Open that file and
paste its contents into the dashboard's token field. The dashboard keeps it only
in page memory. Local task data is in `.buddy/tasks.sqlite3`.

Use **Send a demo message** to verify submission, execution and persistent results.
Open a second browser tab and connect with the same token to see the same task
history. Reloading a page requires entering the token again.

To enable actual repository checks:

1. Copy `projects.example.json` to `projects.local.json`.
2. Replace its placeholder paths with trusted Git checkout paths on this computer.
3. Restart with:

```powershell
python -m buddy --projects projects.local.json
```

Choose **Check a project's Git status** in the dashboard. This runs only a fixed
`git status` operation for a configured name. It excludes untracked files and
does not fetch, edit, commit, push, or run tests. Output includes the current
branch and tracked changes. A configured directory inside a Git checkout will
report that enclosing checkout; configure repository roots for clear results.

## Test

```powershell
python -m unittest discover -s tests -v
```

The suite covers real Git execution, task persistence/recovery, concurrent
retries, cancellation, API authentication, identity/payload validation, and
cross-origin rejection. CI runs on Windows and Linux with Python 3.11 and 3.13.

## Boundaries of V0

- One desktop process, one owner (`sahil`), one installation token. `device_id`
  is a source label, **not an authenticated device identity**. Anyone with the
  token can read/cancel tasks. Multi-user access and device enrollment are future work.
- HTTP binds to `127.0.0.1` only. Remote glasses/phones/robots cannot connect yet.
  Remote connectivity needs device credentials, secure transport, and an explicit
  capability policy before deployment.
- Cancelling a queued task prevents execution. Cancelling a running read-only
  check discards its result; the Git process may continue until it exits or its
  10-second timeout. This is not a motor stop or a general process cancellation system.
- Completed tasks persist across restarts. Interrupted running tasks become
  failed; queued tasks resume. Retries reuse the same request ID to avoid duplicates.
- There is no LLM, speech, semantic memory, approval flow, touchscreen hardware,
  live OpenFrame adapter, or MORPH adapter connected in this slice.
- Tokens, task history and local project paths stay out of Git via `.gitignore`.
  Use one server instance per data directory and keep that directory private.

See [the API contract](docs/protocol.md) and [the build sequence](docs/roadmap.md).
