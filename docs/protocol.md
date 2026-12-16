# Buddy contract v1 — implemented V0 subset

Transport: JSON over loopback HTTP. Use `Authorization: Bearer <token>` for every
`/v1/` request. POST submissions also require `Content-Type: application/json`.
Task request bodies are limited to 16 KiB, or 64 KiB for `conversation.reply`
(to accommodate JSON escaping of an 8000-character message). No CORS access is enabled.

## Submit a task

`POST /v1/tasks`

```json
{
  "protocol_version": 1,
  "request_id": "a-stable-client-generated-uuid",
  "device_id": "openframe-simulator",
  "action": "project.status",
  "payload": {"project": "morph"}
}
```

Allowed actions:

| Action | Payload | Result |
| --- | --- | --- |
| `demo.echo` | `{"text":"Hello"}` (up to 2000 characters) | Text and `execution_mode: "demo"` |
| `project.status` | `{"project":"configured-name"}` | Project, Git status, truncation flag, `includes_untracked: false`, and `execution_mode: "real"` |
| `desktop.open_project` | `{"project":"configured-name"}` | Configured project name, `launched`, `execution_mode: "real"` |
| `desktop.open_app` | `{"app":"configured-name"}` | Configured app name, `launched`, `execution_mode: "real"` |
| `conversation.reply` | `{"conversation_id":"client-session-id","text":"Check Buddy"}` | Assistant text, model, tool receipts, elapsed milliseconds, provider usage |

Only the five documented top-level fields are accepted. Owner identity is set
server-side to `sahil`. Request/device IDs are strings of 1–128 characters.
The server returns the task with HTTP 201; an identical retry returns the same
task with HTTP 200. Reusing a request ID with different content returns HTTP 409.
Preserve request IDs across transport retries. Use a new ID for a deliberate new run.

Task fields: `protocol_version`, `id`, `request_id`, `owner_id`, `device_id`,
`action`, `payload`, `status`, `result`, `error`, `created_at`, `updated_at`.
Timestamps use UTC ISO 8601. Results/errors are null until available.

## Read and cancel

| Route | Response |
| --- | --- |
| `GET /health` | Public liveness and protocol version; no task data |
| `GET /v1/projects` | `{"projects":["morph"]}`; names only, no filesystem paths |
| `GET /v1/tasks` | `{"tasks":[...]}`; newest 100 tasks |
| `GET /v1/tasks/{id}` | One task |
| `GET /v1/tasks/{id}/events` | `{"events":[...]}` ordered by increasing sequence |
| `POST /v1/tasks/{id}/cancel` | Current task after cancellation; no body required |
| `GET /v1/model` | Key configured flag, model names, reasoning effort and configured aliases; no key or balance |
| `GET /v1/conversations/{id}` | Most recent 100 persisted conversation messages, in turn order |
| `POST /v1/transcriptions` | Raw audio body with audio Content-Type; returns `{"text":"..."}` |

Events contain `sequence`, `task_id`, `status`, `timestamp`. Sequence is a durable
database-wide increasing integer. Clients should poll while a task is pending;
the prototype dashboard polls the task list once a second. Streaming is future work.

Transitions:

```text
queued -> running -> completed | failed
queued | running -> cancelled
```

Cancellation of a terminal task returns that task unchanged. Late worker results
cannot overwrite cancellation. On restart, `running` becomes `failed` and is not
automatically retried. Cancellation is NOT a guarantee that a running Git process
has stopped. Robot stop control must remain local to the robot.

Errors: 400 invalid request, 401 invalid/missing credentials, 403 host/origin
rejected, 404 missing task/route, 409 request-ID conflict, 413 invalid body size,
415 incorrect submission content type. Error bodies have an `error` string.

## Conversation and voice

Conversation submission without a configured model key returns 503 without
creating a task. Transcription requires the installation token and configured key,
accepts WebM/MP4/Ogg/WAV Content-Types, and has a 5 MB limit. Provider failures return
sanitized 502 errors. Audio is processed in memory and not saved locally.

The conversation worker uses function calls to submit normal desktop tasks. Their
request IDs include the parent turn ID and a hash of the model call ID, so a
repeated call ID reuses its task. Cancelling a parent turn cancels queued/running
children; already launched windows remain open. A provider call may finish after
cancellation, but its reply is discarded and it cannot submit subsequent tools.

## Upcoming contract additions

Device enrollment and capabilities, task-scoped approvals, streaming events,
worker execution receipts, and deadlines. Device clients should adapt this
envelope to existing local protocols rather than replacing their safety loops.
