# Project: realtime audio chat

**Status: proposal. Nothing of this is implemented, and no code change was made
for it.** The notes below are the result of the analysis on 2026-12-05: what
exists in this repository, what the live API offers, what the blockers are, and
what a phased implementation would look like. It is a record, not a plan that
was approved.

## Goal

Talk to the existing chat by voice instead of typing: microphone in, spoken
answer out, with the same abilities as the text chat (lookup, planned
recordings, library, the `query` procedure) and the same history.

## Known constraints

| Fact | Evidence |
|---|---|
| The app is served over HTTPS `https://tc.schieggs.eu/` by an external reverse proxy. | Operator, 2026-12-05. The compose file itself maps `10015:8080` (plain HTTP); TLS terminates in front. |
| A secure context is required for microphone access; `https://tc.schieggs.eu/` provides it. Without HTTPS, `getUserMedia` is blocked in Chrome, Firefox and Safari (except on `localhost`). | Browser platform rule. This was the original blocker and it is solved by the reverse proxy. |
| The server can host the WebSocket itself. | `pyproject.toml`: `uvicorn[standard]>=0.30`, which includes `websockets`; measured in the venv: `websockets` 17.4. |
| The chat is a text HTTP turn: browser `POST /api/chat` -> `app.py` `post_chat` -> `chat.py` tool loop, tools executed by `run_chat_tool`. | `frontend/src/views/ChatView.vue`, `frontend/src/api.ts`, `src/avior_mediamanagement/app.py`, `src/avior_mediamanagement/chat.py`. |
| Tools are offered per instance and include `query` behind `LLM_CHAT_ALLOW_QUERIES`. | `chat.tools_for(allow_queries)`, `llm.chat.allow_queries` in `config.py`, README. |
| Conversations are archived in `state/chats.sqlite` (`ChatStore`). | `src/avior_mediamanagement/app.py` (`service.chat_history`), `/api/chats`. |

### The reverse proxy must support the live path

- Forward the WebSocket upgrade on `/api/chat/live` (`Upgrade`/`Connection`
  headers, no request buffering).
- `proxy_read_timeout`/`proxy_send_timeout` at least as long as one session; the
  server should cap a session (10 minutes proposed) instead of relying on the
  proxy.
- No response buffering for the audio stream (nginx: `proxy_buffering off`;
  Caddy proxies WebSockets by default).
- Everything stays same-origin under `tc.schieggs.eu`, so the existing session
  cookie and `current_user` check work unchanged in the WebSocket handler.

## Reported model tier

The operator reported the following free-tier models on 2026-12-05. These are
**AI Studio names, not verified API model ids**; the code must read the live
model list (`GET /v1beta/models`) and configure the id, never hard-code a name.

| Model | Reported limits |
|---|---|
| Gemini 4 Hydrogen (text) | 5 req/min, 250K tokens/min, 20 req/day |
| Antigravity (agents/decisions) | 60 req/min, 100K tokens/min, 100 req/day |
| Gemini Decision 1 | 200 req/min, 50K tokens/min, 10K req/day |
| Gemini 3.8 Flash TTS / Flash Lite TTS | 3 req/min, 10K tokens/min, 10 req/day |
| Gemini 4 Live / Gemini 4 Live Translate | 65K / 20K tokens/min, unlimited requests reported |
| Gemini 3.8 Live / 3.8 Live Extended Thinking | 65K tokens/min each |
| Gemini 3.5 Transcribe Live / 3.5 Live Translate | 20K tokens/min each |
| Gemini 2.5 Flash Native Audio Dialog | 1M tokens/min |

Consequences to verify in phase 0:

- A live session consumes tokens continuously. The reported limits are per
  minute; daily quotas for the Live models are unknown and are **not exposed by
  the API** - only a 429 reveals them, or the AI Studio console.
- Anthropic-style naming ("Gemini 4 Live") is not in the public API reference
  known at the time of writing; the running account decides which ids exist.

## Options

| Option | Latency | Effort | Trade-offs |
|---|---|---|---|
| **Backend WebSocket proxy** (recommended) | LAN hop, ~ms | 2-3 days | Live protocol must be proxied server-side; tool calls stay where the data is; key stays server-side. |
| Browser direct to Google with ephemeral token | minimal | 1-2 days | Tool calls still have to round-trip to this service; needs a token endpoint; key handling moves closer to the browser. |
| Push-to-talk: record -> transcribe -> existing `/api/chat` -> TTS | 3-8 s | half a day | No duplex, no barge-in; TTS free tier (10 req/day) is tight. |
| Local STT/TTS (whisper.cpp + Piper) | 3-8 s | 1-2 days | No quotas, no cloud dependency; still needs HTTPS for the microphone. |

## Recommended architecture

```mermaid
sequenceDiagram
  participant B as Browser (ChatView)
  participant S as FastAPI /api/chat/live (WS)
  participant G as Live API
  B->>S: PCM16 16 kHz mono audio frames
  S->>G: realtimeInput (BidiGenerateContent)
  G->>S: serverContent audio (24 kHz) + transcriptions
  G->>S: toolCall (lookup, planned_recordings, query ...)
  S->>S: run_chat_tool() against index/EPG/timers
  S->>G: toolResponse
  S->>B: audio frames + transcript bubbles
```

Why the proxy: the tools live in this service, the API key never leaves the
server, and auth/history stay identical to the text chat. Voice becomes an I/O
layer over the same tool loop, not a second assistant.

### Components to add

| Component | Where |
|---|---|
| WS endpoint `/api/chat/live`; session cookie check; per-account session cap | `src/avior_mediamanagement/app.py` |
| Live protocol (setup, realtimeInput, serverContent, toolCall/toolResponse, interrupted), model/voice from env | new `src/avior_mediamanagement/live.py` |
| Microphone capture, Float32 -> PCM16 @ 16 kHz (AudioWorklet), playback queue @ 24 kHz, device picker, mute/stop | `frontend/src/views/ChatView.vue` + a composable |
| Voice prompt (short answers, no tables, no paths spelled out) | `src/avior_mediamanagement/chat.py` |
| Switches per instance: `LLM_LIVE_ENABLED` (default off), `LLM_LIVE_MODEL`, `LLM_LIVE_VOICE`, session cap | `config.py`, `config.example.yaml`, `compose.yaml` |
| Transcript persistence into `state/chats.sqlite` so a voice turn continues as text | `app.py`, `chat_history` |

### Device handling (Windows + Chrome, Bluetooth headset)

- Chrome uses the Windows **default communication device** for
  `getUserMedia({audio: true})`; an optional device picker uses
  `enumerateDevices()` and `deviceId: {exact: ...}`.
- Output can be routed explicitly with `AudioContext({sinkId})` /
  `AudioContext.setSinkId()` (Chrome desktop).
- A Bluetooth headset with mic + playback runs in HFP: 16 kHz mono capture,
  ~100-300 ms extra latency, Windows may reroute playback to the headset.
  That is fine for speech.
- Handle `devicechange` (headset connected/removed) by re-acquiring the track
  or pausing the session.
- Prerequisites: site microphone permission, Windows privacy settings, one user
  gesture before audio playback (the "speak" button supplies it).

## Phases

| Phase | Content | Estimate |
|---|---|---|
| 0 - probe | With the existing `LLM_CHAT_API_KEY`: list the live model ids, open one `BidiGenerateContent` session, send a text turn, receive audio + transcription, run one tool-call round trip. Temporary script, not committed. | ~25-30 min of work, < 1 min runtime |
| 1 - push-to-talk | One spoken turn per click: record, send PCM to the Live API, speak the answer, show the transcript. Behind `LLM_LIVE_ENABLED`. | half a day |
| 2 - duplex | Continuous session with barge-in, tools during the call, transcripts in `chats.sqlite`, session cap. | 2-3 days |

Phase 0 limitations, stated honestly:

- The API does not report daily quotas; only a 429 does.
- Audio input cannot be verified without a microphone; phase 0 proves the
  protocol, text-in/audio-out and tool calls. That 16 kHz PCM from the browser
  arrives is shown in phase 1.

## Measured constraints and risks

- **Echo and self-answer**: without `interrupted` handling and echo cancellation
  the model answers its own audio. `echoCancellation: true` is the Chrome
  default; a headset makes it a non-issue.
- **Voice reading JSON**: `query` returns rows; the voice prompt must ask for
  aggregated answers ("how many", "which genres"), never for a list of sixty
  rows to read aloud.
- **Quotas**: per-minute token ceilings bound one session, not the day. A hard
  per-session cap and an off switch per instance are mandatory.
- **Latency budget**: LAN -> proxy -> Google ~200-500 ms, Bluetooth adds
  ~100-200 ms. Fine for conversation, not for instant answers.
- **Browser support**: Chrome/Edge desktop are the target; iOS Safari works over
  HTTPS but needs a user gesture and careful AudioContext handling.

## Open decisions

1. Phase order: push-to-talk first (measurable quickly) or straight to duplex?
2. Model id and voice: which of the reported ids actually exist for the key, and
   which voice (the Live config takes one voice name).
3. Cost ceiling: maximum session minutes per account and per day.
4. Whether voice transcripts should be written into the same `chats.sqlite`
   threads as text chats (proposed: yes, one thread per session).
5. Local fallback (whisper.cpp/Piper) only if the hosted quotas turn out to be
   too small.

## Verification plan (when implemented)

1. Phase 0 script prints the model list, the session events and the tool-call
   round trip.
2. `pytest` for the WS handler with a mocked Live transport: auth refusal without
   a session, tool call executed against a fake library, session cap enforced,
   graceful close on client disconnect.
3. Browser smoke on `https://tc.schieggs.eu/`: Chrome, Windows default device,
   Bluetooth headset; spoken question -> spoken answer; transcript visible;
   headset removed mid-session does not hang the UI.
4. Quota observation: 429 handling shows a readable message instead of a silent
   drop.
