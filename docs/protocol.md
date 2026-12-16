# Buddy contract v1 — implemented V0 subset

Transport: JSON over loopback HTTP. Use `Authorization: Bearer <token>` for every
`/v1/` request. POST submissions also require `Content-Type: application/json`.
Request bodies are limited to 16 KiB. No CORS access is enabled.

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

## Upcoming contract additions

Device enrollment and capabilities, task-scoped approvals, streaming events,
worker execution receipts, and deadlines. Device clients should adapt this
envelope to existing local protocols rather than replacing their safety loops.
