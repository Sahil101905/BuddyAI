# BuddyAI

Buddy is Sahil's shared intelligence and task layer for desktop, MORPH, OpenFrame,
and a future physical Buddy companion. Each device keeps its own repository and
local controls. Buddy Core owns the shared task history and routes work.

The core includes a **conversation and desktop tool layer**. It has:

- A browser dashboard suitable for prototyping a future touchscreen interface.
- A versioned HTTP API, persistent SQLite tasks, and ordered task events.
- Request deduplication, queued/running cancellation, and restart recovery.
- A demo message action and a real, read-only Git status action.
- GPT-6.2 Sol conversation through OpenAI's Responses API, with bounded recent history.
- Push-to-talk transcription, editable transcripts, and optional local voice readback.
- Tools to check projects, open their folders, and launch configured applications.
- A local bearer token; no arbitrary shell execution, file editing, or robot motion.

## Run locally

Install Python 3.11 or newer and Git. There are no Python package dependencies.
Run from the repository root:

```powershell
python -m buddy
```

If Windows provides Python as `py`, use `py -3 -m buddy` instead. Open
<http://127.0.0.1:8766>. The first run generates `.buddy/token`. Open that file and
paste its contents into the dashboard's local connection token field. The dashboard keeps it only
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

## Enable conversation and voice

1. Sign in to [OpenAI API Platform](https://platform.openai.com/) with your own account.
2. Check [API billing / Credit grants](https://platform.openai.com/settings/organization/billing/overview)
   before purchasing credits. Eligible Pro subscriptions can have a claimed API
   credit benefit. Monthly grants expire at the billing cycle's end; they do not
   accumulate. A previous Pro subscription does not establish a current balance.
3. If you have no active grant or purchased balance, set up API billing yourself.
   API billing is separate from ChatGPT. Review automatic recharge settings before buying credits.
4. Create a key on the [API keys page](https://platform.openai.com/api-keys).
5. Copy `.env.example` to `.env` if the local file does not already exist. Paste
   the key after `OPENAI_API_KEY=` using a local editor. Never put it in Buddy's
   chat panel, a GitHub issue, a commit, or another chat.

The **OpenAI key** in `.env` enables model access. The **local connection token**
in `.buddy/token` connects the dashboard to your own service. They are different
credentials. Both files are ignored by Git.

The running core rereads `.env` for each new turn and model-status check, so a
newly saved key is picked up without restarting. Environment variables override
the file, including `OPENAI_API_KEY`. The dashboard exposes only configuration
status and model names, never the key. Account balance and model access are not
verified merely by detecting a key.

Defaults are `BUDDY_MODEL=gpt-6.2-sol`, `BUDDY_REASONING_EFFORT=low`, and
`BUDDY_TRANSCRIBE_MODEL=gpt-transcribe`. Change them in `.env` to evaluate another
model supported by this API adapter. No automatic fallback silently changes models.

To launch installed apps, copy `apps.example.json` to `apps.local.json`, adjust
the executable paths, and run:

```powershell
python -m buddy --projects projects.local.json --apps apps.local.json
```

Configure only trusted installed apps. The model supplies an alias, never an
executable path or command-line arguments. Folder opens use the operating system's
file manager. App/folder results mean the launch was submitted, not that a window
was inspected or an application workflow was completed.

Try: “What projects can you access?”, “Check the Buddy project”, “Open the Buddy
folder”, or “Open Notepad” (if that alias is configured). The chat's recent history
persists in the same local SQLite database as task records. Desktop tools create
their own task receipts visible in Shared task history.

**Voice:** click Record voice, allow microphone access yourself, and stop when
finished. The recording is sent to OpenAI for transcription; review the transcript
before pressing Send. Recording is limited to 60 seconds and a 5 MB upload. Audio
is not saved locally. Conversation text and tool results are sent to OpenAI when
the model is called. Readback uses a browser-exposed local English voice when
available and is optional. This is push-to-talk, not continuous listening or
full-duplex Realtime voice.

The conversation worker is separate from the desktop worker. Each turn has a
four-model-round/four-tool-call limit and 30-second per-provider-request timeout.
Only 12 recent messages, up to 24,000 characters, enter the next model turn. That
is bounded short-term context, not complete memory or semantic retrieval.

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
- Cancelling a conversation prevents subsequent tools and cancels its pending
  child tasks. It does not recall an already submitted app launch, close launched
  windows, or immediately abort an in-flight model request. Late replies are discarded.
- File writes, arbitrary commands, general mouse/keyboard control, semantic memory,
  task approvals for higher-impact actions, full-duplex voice, touchscreen hardware,
  live OpenFrame adapters, and MORPH adapters are not connected yet.
- Tokens, task history and local project paths stay out of Git via `.gitignore`.
  Use one server instance per data directory and keep that directory private.

See [the API contract](docs/protocol.md) and [the build sequence](docs/roadmap.md).

References: [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol),
[function calling](https://developers.openai.com/api/docs/guides/function-calling),
[transcription](https://developers.openai.com/api/docs/guides/speech-to-text),
[Pro API credit eligibility](https://help.openai.com/en/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions).
