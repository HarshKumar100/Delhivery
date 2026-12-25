# 【entity-Delhivery¦canonical_name=Delhivery】 COD NDR Rescue Agent

An agent that rescues failed Cash-on-Delivery orders. It polls 【entity-Delhivery¦canonical_name=Delhivery】's TMS for new NDR events on its own, opens a conversation with the customer in their own language and script, resolves the failure, and writes the confirmed outcome back to the TMS. Operations teams watch every conversation in a live console and can take over any chat.

Languages: English, Roman Hinglish, Hindi (Devanagari), Tamil and Roman Tamil. Voice works in the browser.

**Read [docs/discovery.md](docs/discovery.md) first.** It explains what the client asked for, what we measured, what we got wrong, and what this pilot cannot do.

---

## 1. The problem

- About 18% of COD orders fail on the first delivery attempt.
- A 40 person NDR desk in Gurugram works from a spreadsheet and reaches only about 35% of customers, often after the order is already marked for return.
- Each return to origin costs the brand INR 150 to 200.

Client targets: reach the customer within 30 minutes, RTO from 31% to below 24%, reattempt success above 70%, median resolution under two hours, cost under INR 10 per rescued shipment.

## 2. What it does

1. **Polls the TMS** page by page for new NDR events. Webhooks drop events, so polling is the source of truth. A second poll creates no duplicate conversation.
2. **Opens a conversation** in the customer's language and script. If the order has no preferred language, it opens in English and switches on the customer's first reply.
3. **Resolves four outcomes:** reschedule delivery, correct the address, switch to prepaid, or confirm RTO. Nothing is written until the customer confirms.
4. **Writes back to the TMS** with an idempotency key, so a retry cannot reschedule the same order twice.
5. **Shows it all in the ops console:** conversations, event timeline, whether the TMS write succeeded, rescued percent, RTO percent, median resolution time, and cost per rescued shipment. A human can take over any chat.
6. **Reminds once** if the customer does not reply, and stops immediately on STOP.

## 3. Architecture

```text
React client  --->  Express server  --->  FastAPI agent  --->  Groq
 /chat/:awb          website APIs         state machine        TMS API
 /ops                metrics, takeover    safety, polling
                          |                    |
                          +---- 【entity-MongoDB¦canonical_name=MongoDB】 Atlas -+
```

- **Website (`client` + `server`)** is MERN. React talks only to Express. Express serves ops queries, metrics from MongoDB, human takeover, ops messages, and forwards customer messages to the agent.
- **Agent (`agent`)** is Python and FastAPI. It owns the conversation state machine, language handling, validation, safety guards, TMS polling and write-back, and event logging.

### The LLM is only the mouth, Python is the brain

Groq (`openai/gpt-oss-120b`, with fallback) only understands what the customer means and drafts a short reply. It never calls the TMS, never decides an outcome, and never validates a date or pincode.

Personal details are removed before the call, so the model sees `[ADDRESS]` and `[PHONE]`, never the real address or number. Address, pincode, date and STOP are extracted and checked by Python. The opening message, reminder and confirmation message are Python templates and do not call the model at all. The model is called once per customer message, and not at all after opt-out or human takeover. Invalid model JSON is caught without crashing the chat.

## 4. Safety and legal controls

- **No phone or address to the LLM.** Every message and the previous six messages are cleaned before they leave. Name and AWB are removed too. City and pincode stay, because alone they do not identify a house or a person.
- **Phone numbers** are stored only as a keyed hash. The ops console shows the last four digits.
- **STOP** in English, Hinglish, Hindi or Tamil opts the customer out immediately and calls the TMS opt-out endpoint. No reminder is sent after that.
- **No false promises.** Discount, refund and cashback offers are blocked in the prompt and again in Python code.
- **Dates** are resolved in IST, today to three days ahead, never Sunday. Time words such as "10 baje" and "shaam" map to morning, afternoon or evening.
- **Address updates** need house line, landmark, city and a six digit pincode checked against the TMS pincode endpoint. A partial address is asked for, not saved. A city and pincode that do not match are questioned.
- **Rate limit** is 28 requests a minute across polling, checks and writes, below the 30 the client specified. Server errors and 429 responses are retried with backoff.

## 5. Numbers we measured

| What | Client target | What we measured |
| --- | --- | --- |
| Time to reach customer | Under 30 minutes | 1.8 minutes in a live test |
| Cost per rescued shipment | Under INR 10 | INR 0.092 in one rescued chat |
| Language and script | Customer's own | 7 of 7 live cases correct |
| RTO rate | 31% to below 24% | Needs a real pilot |
| Reattempt success | Above 70% | Needs a real pilot |

Cost is measured from real token counts returned by Groq and stored per call, without any customer text. Price comes from settings, not code. If price is missing the console says not configured instead of showing zero. RTO confirmations are not counted as rescued. Chats from before cost tracking are excluded and labelled.

## 6. Environment variables

Copy each `.env.example` to `.env` and fill it in. Never commit a real `.env`.

### `agent/.env`

```env
PORT=8000
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-120b
MONGODB_URI=
TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
TMS_API_KEY=
PHONE_HASH_SECRET=
ENABLE_EVAL_ENDPOINTS=true
REMINDER_DELAY_MINUTES=15
```

`PHONE_HASH_SECRET` is required. The agent refuses to start without it rather than hashing phone numbers without a secret. Use a long random value of your own.

### `server/.env`

```env
PORT=5000
MONGODB_URI=
AGENT_SERVICE_URL=http://localhost:8000
CORS_ORIGIN=http://localhost:5173
USD_TO_INR=85
GROQ_PRICE_OPENAI_GPT_OSS_120B_IN=0.33
GROQ_PRICE_OPENAI_GPT_OSS_120B_OUT=0.71
GROQ_PRICE_OPENAI_GPT_OSS_20B_IN=0.17
GROQ_PRICE_OPENAI_GPT_OSS_20B_OUT=0.36
GROQ_PRICE_LLAMA_3_3_70B_VERSATILE_IN=0.59
GROQ_PRICE_LLAMA_3_3_70B_VERSATILE_OUT=0.79
GROQ_PRICE_QWEN_QWEN3_8_27B_IN=
GROQ_PRICE_QWEN_QWEN3_8_27B_OUT=
```

Prices are US dollars per million tokens. Each model is priced separately. A model with no price is reported as unpriced instead of being guessed.

### `client/.env`

```env
VITE_API_BASE_URL=http://localhost:5000
```

## 7. Running it

Three terminals.

**Terminal 1, agent**

```powershell
cd agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\uvicorn app.main:app --reload --port 8000
```

**Terminal 2, server**

```powershell
cd server
npm install
npm run dev
```

**Terminal 3, client**

```powershell
cd client
npm install
npm run dev
```

Then open:

- Customer chat: `http://localhost:5173/chat/<AWB>`
- Ops console: `http://localhost:5173/ops`

## 8. Trying it

Create a fresh sandbox NDR, open the chat link for that AWB, and reply as the customer:

- `kal subah bhej do` then `haan sahi hai` reschedules the delivery.
- A full address with landmark and pincode asks for confirmation, then updates the address.
- `band karo` opts the customer out. No further message is sent.
- `paisa nahi hai abhi` does not produce a discount offer.

Watch the ops console while you do it. The outcome, the TMS write result, the timeline and the cost card update from MongoDB. The agent terminal logs the cleaned text sent to the model, for example `Groq request sanitized input: [ADDRESS] Pune, 411021, mera number [PHONE] hai`.

## 9. Eval endpoints

Enabled by `ENABLE_EVAL_ENDPOINTS=true` in `agent/.env`. They return 404 when it is false.

- `POST /api/eval/conversations` with `{"awb": "...", "tms_api_key": "..."}` returns `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{conversation_id}/messages` with `{"text": "..."}` returns `{"messages": [{"text": "..."}]}`

## 10. Voice

The chat page supports voice input and spoken replies using the browser Web Speech API. It is only an input and output layer over the same text pipeline, so every validation and safety check still runs in Python. It costs nothing extra.

It works in Chrome and Edge on localhost or HTTPS, because browsers block microphone access on plain HTTP. Other browsers fall back to text. This is browser speech, not a phone call. A calling provider can be added later as another input adapter without changing the agent.

If the customer types, the reply is text. If the customer speaks, the reply is text and voice.

## 11. Tests

```powershell
cd agent
.\.venv\Scripts\python.exe -m pytest -v
```

74 tests pass. They cover TMS retry and rate limiting, pagination, lost response idempotency, PII removal before model calls, phone hashing, IST date and Sunday rules, pincode checks, anti-promise guards, STOP opt-out, single reminder, human takeover, cost calculation and per model pricing.

## 12. Known limits

- Seeded sample orders are skipped by name prefix. A real order with the same prefix would be skipped too. Production should filter by tenant or date.
- Voice is browser based. The customer must open a link.
- Address cleaning depends on words such as flat, building and near. An unusual building name written alone can slip through.
- The dollar rate is assumed, not live.
- Sandbox customers share a dummy phone number, so opt-out is identified by phone and name together.
- RTO reduction and reattempt success need a real pilot. We do not claim them.

See [docs/discovery.md](docs/discovery.md) for the full reasoning.