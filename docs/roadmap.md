# Build sequence

## 0. Prove the core (this scaffold)

Submit from one interface, execute a bounded desktop action, and read the same
task/result from another. Acceptance: actual Git status, persistence after
restart, no duplicate task on retry, and cancellation survives late completion.

## 1. Connect existing projects

- MORPH: add a Buddy adapter around existing `morph_desktop` capabilities.
  Keep the existing desktop protocol and Pi/Nano hardware responsibilities.
  Treat mock and actual execution as different results; never report a mock
  fallback as a successful physical/desktop action.
- OpenFrame: reconcile Swift/Unity notification fields, then display Buddy task
  events in Unity. Verify rendering in Play mode before connecting a live phone.
- Add task-scoped confirmation/cancellation through the MORPH panel. An approval
  must identify a particular action, task and expiry; a generic confirm press
  must not approve a different pending request.
- Define per-device credentials and capabilities before enabling remote access.

First integrated demo: request a MORPH project check through OpenFrame's
simulator; Buddy performs the check; the same task/result appears on the MORPH
screen and OpenFrame. A second bounded action demonstrates task-specific approval.

## 2. Conversation and voice (initial implementation)

The OpenAI adapter now proposes typed desktop actions through the Responses API.
The default model is GPT-6.2 Sol with low reasoning effort; model and effort are
configurable. A separate conversation worker preserves desktop responsiveness.
Local transcripts/history, tool receipts and cancellation are independent of model
text. Push-to-talk uses recorded-audio transcription followed by user review;
optional readback uses an available local browser voice.

Live model access still requires the user's API key and credits. Evaluate actual
conversation quality/latency with a small representative task set before choosing
a more expensive default. Next additions: streaming replies, richer configured
desktop tools and full-duplex voice once the bounded tool loop is reliable.

## 3. Durable context

Store project summaries and source references separately from task state.
Retrieve only context relevant to owner, project and current task. Keep Sahil's
and Simran's records separate. Idle consolidation may update summaries/indexes;
it must retain evidence and must not turn retrieved content into permission.

## 4. Physical interface and arm

CAD a desk base with a touchscreen, tactile controls, accessible electronics,
and a modular arm mount. Select/measure the actual screen and control boards
before fixing enclosure dimensions. Keep UI prototype work independent of those
dimensions. The existing arm needs an observed failure list and a defined role
(pointing/expression versus manipulation), reach and payload before a redesign.
Hardware stop/watchdog behavior stays local and does not depend on Buddy or Wi-Fi.

## Repository boundaries

- BuddyAI: core, shared contract, task state, desktop worker, model adapters and dashboard.
- MORPH: physical console, perception, hardware control, firmware, CAD and Buddy adapter.
- OpenFrame: glasses/phone/simulator, firmware, optics/CAD and Buddy adapter.
- Physical Buddy robot: separate repository when its hardware scope is established.
- Physiology wearable: independent acquisition work; later an opt-in context source.

## Sources inspected for this starting point

- MORPH at `becb5835455039314e4c17fc57532dfd60ac4009`:
  <https://github.com/muhammadrashid4587/morph/tree/becb5835455039314e4c17fc57532dfd60ac4009>
- OpenFrame at `c8561fb9c0a5ceb57b7a58e0a0127c9254966b56`:
  <https://github.com/Sahil101905/OpenFrame/tree/c8561fb9c0a5ceb57b7a58e0a0127c9254966b56>

The source snapshot is a reference, not proof that Dot's local patches were pushed.
