# Delhivery COD NDR Rescue Agent

An autonomous AI rescue agent for failed Cash-on-Delivery (COD) shipments. It polls Delhivery's TMS feed for new Non-Delivery Reports (NDRs), contacts the customer in their own language and script (WhatsApp-style web chat + browser voice + **automatic Twilio outbound voice calls** on no-reply), collects a validated outcome, and writes it back idempotently to the TMS. Operations teams monitor every case, timeline, cost, and voice status in a live Ops Console and can take over any conversation at any time.

> **Read [docs/discovery.md](docs/discovery.md)** for the FDE discovery note (users, baseline process, scope/non-scope, risks, and measured numbers) and **[ARCHITECTURE.md](ARCHITECTURE.md)** for the full system design.

---

## Live Deployment

- **Customer Portal & Homepage**: https://main.d3jbvyvabbx74b.amplifyapp.com
- **Ops Console**: https://main.d3jbvyvabbx74b.amplifyapp.com/ops
- **Sample Seeded Chat**: https://main.d3jbvyvabbx74b.amplifyapp.com/chat/DLVS00B3FFCA
- **Backend API Health**: https://3-105-92-30.sslip.io/health
- **Twilio Voice Webhook**: https://3-105-92-30.sslip.io/twilio/voice

---

## 1. The Problem & Targets

- ~18% of COD orders fail on the first delivery attempt.
- A 40-person NDR desk in Gurugram works from spreadsheets and reaches only ~35% of customers, often after the shipment is already marked RTO.
- Each RTO costs the brand INR 150–200 in two-way freight.

| Metric | Client Target | Pilot Implementation |
| --- | --- | --- |
| Time to reach customer | < 30 minutes | Polls TMS every 60s; 1.8m measured in live poll test |
| Cost per rescued shipment | < INR 10 | Tracked per Groq call in MongoDB (`INR 0.46` live Ops average) |
| Median time to resolve | < 2 hours | Live median (excluding >2h stale outliers) |
| RTO rate | 31% → < 24% | Requires production pilot traffic |
| Re-attempt success | > 70% | Requires production pilot traffic |

---

## 2. Core & Bonus Capabilities

### Mandatory (M1–M6)
1. **TMS Polling & Sync (M2)**: Paginated `GET /v1/ndr` polling (50/page) with resume state, page-1 safety check, client-side rate limiting (28 req/min < 30/min cap), exponential backoff on `429`/`5xx`, and `Idempotency-Key` write-backs (`delhivery-{conv_id}-{awb}-{action_sig}`).
2. **Multilingual Conversation Agent (M3)**: Supports English, Roman Hinglish, Hindi (Devanagari), Tamil script, and Roman Tamil (`tanglish`). Opens according to failure reason (`ADDRESS_ISSUE`, `CUSTOMER_NOT_REACHABLE`, `CUSTOMER_REFUSED`, `COD_NOT_READY`) and switches to the customer's detected script.
3. **Structured Outcomes & Write-Back (M4)**: Reschedule (today to +3 days IST, **no Sundays**, slots `morning`/`afternoon`/`evening`), address update (house/flat + landmark + city + 6-digit TMS-verified pincode), prepaid switch, and RTO confirmation. Full per-shipment human-readable timeline.
4. **Ops Console (M5)**: Live metrics (`Contacted`, `Resolved`, `Rescued %`, `RTO %`, `Median Time to Resolve`, `Cost per Rescued Shipment`), filters, human takeover/resume, ops messaging, and per-case voice status.
5. **Safety & Legal Controls (M6)**:
   - PII (`[PHONE]`, `[ADDRESS]`, `[NAME]`, `[AWB]`) redacted before any Groq call; phone numbers stored only as keyed HMAC-SHA256 hashes (`PHONE_HASH_SECRET`).
   - Immediate `STOP` / opt-out across all languages + cross-AWB opt-out matching (`phone_hash` + normalized name).
   - Zero discount, refund, or cashback promises enforced in both prompt and Python guard.

### Good-to-Have (G1–G2) & Bonus
- **G1**: 300-sample offline eval harness ([agent/scripts/eval_300_samples.py](agent/scripts/eval_300_samples.py)) + real-time ₹ cost tracking per rescued shipment (`ai_calls`).
- **G2**: Per-brand configuration ([agent/app/brand_config.py](agent/app/brand_config.py)) for tone, allowed actions, and languages.
- **Bonus — Outbound Twilio Voice Call**:
  - **Automatic No-Reply Trigger**: Schedules an outbound call `VOICE_NO_REPLY_SECONDS` (default `60s`) after the opening chat message if the customer hasn't replied; cancels automatically on reply, `STOP`, terminal status, or human takeover; idempotent per AWB.
  - **Deterministic Voice State Machine** ([agent/app/voice_state_machine.py](agent/app/voice_state_machine.py)): Guides the caller one question at a time (slot collection, step-by-step address + digit-by-digit pincode readback & TMS check, Sunday refusal, explicit final summary confirmation before `<Hangup/>`).
  - **Non-Blocking `<2s` Webhooks**: `POST /twilio/voice/respond` starts processing in the background and returns a Hindi wait-redirect to `GET /twilio/voice/wait` in `<2s` so slow TMS retries never hit Twilio's 15s timeout.
  - **Manual Backup**: Ops Console includes a `Call Customer` backup trigger (`POST /api/ops/cases/:awb/call`).
- **Bonus — Pincode Serviceability & Hindi/Tamil Scripts**: Live `/v1/pincodes/{pin}` check + native Devanagari and Tamil script replies.

---

## 3. Architecture Overview

```text
React Client (Amplify) ──▶ Express Server (EC2 :5000) ──▶ FastAPI Agent (EC2 :8000) ──▶ Groq LLM
  / , /chat/:awb, /ops       REST APIs, Ops, Takeover       State machines, Guardrails      (PII-redacted)
                                      │                                │
Twilio Voice ──▶ Caddy HTTPS ─────────┴──────────▶ MongoDB Atlas ◀─────┴──▶ Delhivery TMS Sandbox
  /twilio/*        (:80/:443)                      (conversations,           (rate-limited,
                                                    events, ai_calls)         idempotent)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for full component details, sequence flows, and database schemas.

---

## 4. Automated Evaluation Endpoints

Enabled via `ENABLE_EVAL_ENDPOINTS=true`:

- `POST /api/eval/conversations`
  - Request: `{"awb": "...", "tms_api_key": "..."}`
  - Reads the NDR from TMS using the **caller's** `tms_api_key`, starts the conversation, and returns `{"conversation_id": "...", "messages": [{"text": "..."}]}`.
- `POST /api/eval/conversations/{id}/messages`
  - Request: `{"text": "..."}`
  - Runs the full Python + Groq pipeline synchronously (including TMS write-back) and returns `{"messages": [{"text": "..."}]}`.

---

## 5. Local Setup & Environment Variables

### Prerequisites
- Python 3.12+ (`agent/`)
- Node.js 20+ (`server/`, `client/`)
- MongoDB Atlas URI + Groq API key + Delhivery TMS API key

### Environment Files
Copy the example files and fill in your values (never commit `.env` files):

- `agent/.env` (from [agent/.env.example](agent/.env.example)):
  - `PORT=8000`
  - `GROQ_API_KEY`, `GROQ_MODEL=openai/gpt-oss-120b`
  - `MONGODB_URI`, `TMS_BASE_URL`, `TMS_API_KEY`
  - `PHONE_HASH_SECRET` (random secret for HMAC-SHA256 phone hashing)
  - `ENABLE_EVAL_ENDPOINTS=true`, `ENABLE_NDR_POLLING=true`, `NDR_POLL_INTERVAL_SECONDS=60`
  - `ENABLE_AUTO_VOICE_CALL=true`, `VOICE_NO_REPLY_SECONDS=60`, `PUBLIC_BASE_URL=https://3-105-92-30.sslip.io`
  - Optional Twilio: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `DEMO_CALL_PHONE`
- `server/.env` (from [server/.env.example](server/.env.example)):
  - `PORT=5000`, `MONGODB_URI`, `AGENT_SERVICE_URL=http://localhost:8000`
  - Optional Twilio (for Ops backup call): `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `PUBLIC_BASE_URL`
- `client/.env`:
  - `VITE_API_BASE_URL=http://localhost:5000` (or `https://3-105-92-30.sslip.io` for production build)

### Run Locally
```bash
# 1. FastAPI Agent
cd agent
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000

# 2. Express Server
cd server
npm install
npm start

# 3. React Client
cd client
npm install
npm run dev
```

---

## 6. Testing

```bash
# Full Python test suite (mandatory + G1/G2 + voice bonus)
cd agent
.venv\Scripts\python.exe -m pytest tests -q

# Focused voice state machine, webhook, and auto-call tests
.venv\Scripts\python.exe -m pytest tests\test_voice_state_machine.py tests\test_twilio_voice.py tests\test_auto_voice_call.py -v

# Node syntax check & Vite production build
node --check server\src\index.js server\src\routes\conversations.js server\src\routes\ops.js server\src\models\Conversation.js
npm --prefix client run build
```

Latest verified test run: **89 passed, 2 failed** (the 2 failures in `tests/test_bug_fixes_3.py` occur only on Saturdays because `"kal"` resolves to Sunday, which the agent correctly refuses). All **15/15** Twilio voice, state-machine, and auto-call tests pass.
