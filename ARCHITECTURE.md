# System Architecture — Delhivery COD NDR Rescue Agent

## 1. High-Level Topology

```mermaid
flowchart LR
    C["React Frontend\n(AWS Amplify)"] -->|HTTPS REST| S["Express API Server\n(EC2 :5000)"]
    T["Twilio Voice PSTN"] -->|HTTPS POST/GET| Y["Caddy Reverse Proxy\n(EC2 :80 / :443)"]
    C -->|HTTPS| Y
    Y -->|/twilio/* & /api/eval/*| A["FastAPI Agent\n(EC2 :8000)"]
    Y -->|/*| S
    S -->|HTTP internal| A
    A -->|PII-redacted JSON| G["Groq LLM\n(openai/gpt-oss-120b)"]
    A -->|Rate-limited + Idempotent| TMS["Delhivery TMS Sandbox"]
    A --> M["MongoDB Atlas\n(conversations, events, ai_calls)"]
    S --> M
```

### Design Principle: "LLM is the mouth, Python is the brain"
- **MERN (`client/` + `server/`)**: Owns the WhatsApp-style customer UI, Ops Console UI, metrics aggregation, human takeover controls, and manual backup voice trigger.
- **Python FastAPI (`agent/`)**: Owns all business logic—NDR polling, language/script detection, PII redaction, state machines (chat & voice), date/Sunday/pincode validation, safety guards, idempotent TMS write-backs, and background schedulers.

---

## 2. Components & Responsibilities

### 2.1 Frontend (`client/`)
- **Homepage (`/`)**: Launches or resumes a visitor's isolated sandbox NDR session (`localStorage` key `delhivery_demo_awb`) with a `"New Chat"` reset option.
- **Customer Chat (`/chat/:awb`)**: WhatsApp-style chat supporting text and browser Web Speech API voice input/TTS (mode-matched: text stays text, mic enables voice replies, header mute + per-message speaker button).
- **Ops Console (`/ops`)**: Displays 6 live KPI cards (`Contacted`, `Resolved`, `Rescued %`, `RTO %`, `Median Time to Resolve`, `Cost per Rescued Shipment`), filterable conversation list, human takeover/resume, ops messaging, human-readable `Event Timeline`, and per-case `Voice Call` status + backup trigger.

### 2.2 Express Server (`server/`)
- [index.js](server/src/index.js): Mounts `/health`, `/api/conversations`, `/api/metrics`, `/api/ops`.
- [conversations.js](server/src/routes/conversations.js): Proxies customer chat creation/messaging to FastAPI, handles `takeover`/`release`/`ops-message`, and strips sensitive fields (`tms_api_key`, `voice_call_phone`) from API responses.
- [ops.js](server/src/routes/ops.js): `POST /api/ops/cases/:awb/call` validates E.164 phone numbers and triggers a backup outbound Twilio call.
- [metrics.js](server/src/routes/metrics.js): Computes rescued %, RTO %, median resolution time (excluding >2h stale outliers), and real ₹ AI cost from MongoDB `ai_calls`.

### 2.3 FastAPI Agent (`agent/`)
- [main.py](agent/app/main.py): Exposes `/health`, `/api/eval/*`, `/internal/*`, `/twilio/voice*` webhooks, and runs three `asyncio` background loops in `lifespan`:
  1. `_reminder_scheduler_loop` (every 20s): Sends at most one polite reminder per silent chat.
  2. `_ndr_polling_loop` (every `NDR_POLL_INTERVAL_SECONDS`): Polls TMS `GET /v1/ndr` page by page + page-1 safety check.
  3. `_voice_call_scheduler_loop` (every 5s): Triggers automatic outbound Twilio voice calls after `VOICE_NO_REPLY_SECONDS` (default 60s).
- [agent_service.py](agent/app/agent_service.py): Chat state machine, PII redaction before Groq calls, HMAC phone hashing, cross-AWB opt-out check, reminder & auto-voice schedulers, and idempotent TMS write-back.
- [voice_state_machine.py](agent/app/voice_state_machine.py): Deterministic slot-filling state machine for Twilio voice calls.
- [twilio_voice.py](agent/app/twilio_voice.py): Spec-compliant TwiML builders, spoken-digit pincode normalizer, speech sanitizer, and Twilio `Calls.json` REST client.
- [tms_client.py](agent/app/tms_client.py): Async `httpx` client with 28 req/min sliding-window rate limiter, exponential backoff on `429`/`5xx`, and `Idempotency-Key` persistence in MongoDB.
- [validators.py](agent/app/validators.py): Pure Python language/script detection, IST date & Sunday validation, address/pincode extraction, PII redaction, and outgoing message guard (`_finalize_customer_reply`).

---

## 3. Key Runtime Flows

### 3.1 Non-Blocking Twilio Voice Flow (`<2s` Webhook SLA)
1. **Auto-trigger or Ops backup** calls Twilio `Calls.json` with `Url=https://3-105-92-30.sslip.io/twilio/voice?awb=<AWB>`.
2. `GET/POST /twilio/voice` returns `<Gather input="speech" language="hi-IN" speechTimeout="auto" timeout="8" action="https://.../twilio/voice/respond?awb=<AWB>&turn=1">`.
3. `POST /twilio/voice/respond` starts `_process_voice_turn` in a background `asyncio.Task` and **immediately (<2s)** returns `<Say>एक सेकंड, मैं चेक करके बताती हूँ।</Say><Redirect method="GET">.../twilio/voice/wait?...</Redirect>`.
4. `GET /twilio/voice/wait` polls the background job (0.5s timeout, max 8 hops) so every HTTP response returns in `<2s` even if Groq or TMS is slow.
5. `handle_voice_turn` guides the caller step-by-step (reschedule date → slot → summary confirm; or address line → area/city → 6-digit TMS pincode check → digit-by-digit confirm → full address confirm → date → slot → final summary confirm) and only emits `<Hangup/>` after explicit confirmation.
6. If TMS write-back fails (`5xx`) on confirmation, the agent still confirms to the customer, marks `tms_sync_pending=true`, and retries TMS in the background.

### 3.2 Automatic No-Reply Voice Call Lifecycle
- `start_conversation` sets `voice_scheduled_at = now + VOICE_NO_REPLY_SECONDS` and `voice_status = "scheduled"` (or `"not_configured"` if Twilio env vars are absent).
- Any customer chat reply, `STOP`, human takeover, or terminal status immediately sets `voice_status = "cancelled"`.
- After the timer expires, `process_due_voice_calls` atomically claims the case (`voice_idempotency_key = voice-<awb>-noreply`) so restarts or concurrent workers never place duplicate calls.

### 3.3 Privacy & Idempotency
- **PII Redaction**: Customer messages and chat history have phone numbers, street/landmark phrases, names, and AWBs replaced with `[PHONE]`, `[ADDRESS]`, `[NAME]`, `[AWB]` before reaching Groq.
- **Phone Hashing**: `HMAC-SHA256(PHONE_HASH_SECRET, digits)` is used for opt-out matching; full phone numbers are never logged or returned to the frontend.
- **TMS Idempotency**: Deterministic key `delhivery-{conversation_id}-{awb}-{action_sig}` is persisted in MongoDB before writing and verified against `GET /v1/shipments/{awb}` on retry.

---

## 4. Data Model (MongoDB Atlas)

1. **`conversations`** (one document per shipment rescue lifecycle)
   - Identity & Order: `awb` (indexed), `ndr_id`, `ndr_dedupe_key`, `brand`, `cod_amount`, `items`, `customer_name`, `customer_name_norm`, `masked_phone`, `phone_hash` (HMAC-SHA256, indexed), `failure_reason`, `language`, `script`.
   - Lifecycle & Safety: `status` (`in_progress`, `rescheduled`, `address_updated`, `prepaid_switch`, `rto_confirmed`, `opted_out`, `human_takeover`), `state`, `human_takeover`, `opted_out`, `reminder_sent`, `reminder_count`, `pending_outcome`, `outcome`, `idempotency_keys` (`{action_sig: key}`), `tms_sync_pending`.
   - Messages: `messages[]` (`sender`, `text`, `time`, `via_voice`, `channel`, `call_sid`, `confidence`).
   - Voice Scheduling & State: `voice_status` (`scheduled`, `calling`, `completed`, `cancelled`, `not_configured`), `voice_scheduled_at`, `voice_call_claimed`, `voice_idempotency_key`, `voice_state` (`intent`, `step`, `date`, `slot`, `address_line`, `area`, `city`, `pincode`, `pincode_serviceable`, `address_confirmed`, `final_confirmed`), `call_sid`, `call_status`, `call_outcome`, `call_duration`.
   - SLA Timing: `failed_attempt_at`, `first_contacted_at`, `reach_time_min`, `created_at`, `updated_at`.
2. **`events`** (per-shipment audit & Ops timeline)
   - `awb`, `conversation_id`, `event_type` (`ndr_picked_up`, `message_sent`, `customer_replied`, `outcome_confirmed`, `tms_write_started`, `tms_write_succeeded`, `tms_write_failed`, `tms_write_retried`, `tms_write_pending_retry`, `voice_call_scheduled`, `voice_call_initiated`, `opted_out`, `human_takeover`), `details`, `created_at`.
3. **`ai_calls`** (unit-economics cost tracking — zero PII stored)
   - `conversation_id`, `awb`, `model`, `purpose`, `input_tokens`, `output_tokens`, `success`, `created_at`.
4. **`poll_state`** (TMS feed cursor)
   - `_id: "ndr_feed"`, `resume_page`, `last_polled_at`.

---

## 5. Architecture Trade-Offs

- **TMS Polling + Page-1 Check vs. Webhooks**: Webhooks drop events, so polling every 60s with a saved `resume_page` plus a page-1 check guarantees zero missed NDRs while staying under the 30 req/min limit (throttled at 28 req/min).
- **Split MERN + FastAPI vs. Single Monolith**: Express serves fast React/Ops queries and MongoDB aggregations, while Python FastAPI owns the AI pipeline, state machines, and Twilio webhooks without blocking Node's event loop.
- **Python State Machine + Masked LLM vs. Pure Agentic Tool-Calling**: Groq never calls TMS directly and never sees raw phone numbers or street addresses; Python enforces date/Sunday/pincode, `STOP`, no-discount, and voice slot-filling rules deterministically.
- **Non-Blocking `<2s` Voice `/wait` Redirect vs. Synchronous Twilio Webhook**: TMS `500` retries can take >15s (Twilio's timeout), so `/twilio/voice/respond` offloads processing to a background `asyncio.Task` and polls `/twilio/voice/wait` in `<2s` hops.
- **In-Memory Background Job Map (`_VOICE_JOBS`) vs. External Redis Queue**: Keeps single-instance EC2 deployment simple with zero extra infra for the pilot; moving to multi-worker Uvicorn in production only requires swapping `_VOICE_JOBS` for Redis.

---

## 6. Deployment Topology

- **EC2 (`3.105.92.30`, `ap-southeast-2`)**: Docker Compose running `caddy` (`:80/:443` with automatic Let's Encrypt TLS via `3-105-92-30.sslip.io`), `server` (`:5000`), and `agent` (`:8000`).
- **AWS Amplify**: Hosts the React static build (`VITE_API_BASE_URL=https://3-105-92-30.sslip.io`) at `https://main.d3jbvyvabbx74b.amplifyapp.com`.
- **MongoDB Atlas**: Shared persistence for `conversations`, `events`, `ai_calls`, and `poll_state`.
