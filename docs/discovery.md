# Discovery Note: Delhivery COD NDR Rescue Pilot

## 1. Users & Today's Process

- **Primary Users**:
  - **COD Customers** across ~2,000 D2C brands (~18% first-attempt failure rate across English, Hinglish, Hindi Devanagari, Tamil, and Roman Tamil speakers).
  - **40-person NDR Ops Desk (Gurugram)** currently working failed shipments from spreadsheets, reaching only ~35% of customers—frequently after the courier has already marked the shipment for Return-to-Origin (RTO).
  - **Last-Mile Operations & Finance Leads** tracking RTO cost (INR 150–200 two-way freight per RTO) and rescue unit economics.

## 2. Success Metrics

| Metric | Baseline / Problem | 4-Week Pilot Target |
| --- | --- | --- |
| Time to first customer contact | Hours (manual spreadsheet) | **< 30 minutes** |
| Customer reach rate | ~35% | Automated chat + auto-voice fallback |
| RTO rate (pilot brands) | 31% | **< 24%** |
| Re-attempt success | Low / manual | **> 70%** |
| Median time to resolve | Hours / days | **< 2 hours** |
| AI cost per rescued shipment | Unmeasured | **< INR 10** |

## 3. Scope & Non-Scope

### In Scope (Pilot)
- **Automated TMS NDR Polling**: Paginated `GET /v1/ndr` polling (50/page) with rate-limit throttling (28 req/min), retry/backoff on `5xx`/`429`, and idempotent write-backs (`Idempotency-Key`).
- **Multilingual Rescue Agent**: WhatsApp-style web chat + browser speech + automatic Twilio outbound voice call after `VOICE_NO_REPLY_SECONDS` (60s) of silence.
- **Four Structured Outcomes**: Re-attempt reschedule (today to +3 days IST, no Sundays, `morning`/`afternoon`/`evening`), address correction (house/flat + landmark + city + 6-digit TMS pincode serviceability check), COD-to-prepaid switch, and polite RTO confirmation.
- **Ops Console**: Live conversation list, filters, human-readable timeline, human takeover/resume, metrics (including median resolution time and ₹ cost per rescued shipment), and manual voice call backup.
- **Legal & Brand Guardrails**: PII redaction before Groq calls, HMAC-SHA256 phone hashing, immediate `STOP` opt-out (plus cross-AWB opt-out matching), and hard blocks on discount/refund/cashback promises.

### Out of Scope (Non-Scope)
- Direct WhatsApp Business API (BSP) onboarding (simulated via WhatsApp-style web chat + Twilio voice).
- Real payment gateway checkout UI (prepaid switch triggers the TMS payment-link flow).
- Automated courier route re-sequencing or warehouse/WMS inventory changes.
- Multi-tenant RBAC/SSO login for the Ops Console.

## 4. Risks & Mitigations

| Risk | Impact | Mitigation in Pilot |
| --- | --- | --- |
| **TMS `500` errors & lost write responses** | Double-booked re-attempts or hung calls | Deterministic `Idempotency-Key` per outcome; pre-write state check; non-blocking `<2s` Twilio `/wait` loop + background TMS sync retry (`tms_sync_pending`). |
| **PII leakage to third-party LLM** | Legal/compliance violation | Python strips phone numbers, street/landmark addresses, names, and AWBs (`[PHONE]`, `[ADDRESS]`, `[NAME]`, `[AWB]`) before calling Groq; phones stored only as keyed HMAC hashes. |
| **False promises (discounts/refunds)** | Brand penalty / billing | Dual enforcement: explicit system-prompt rule + deterministic Python outgoing guard (`_finalize_customer_reply`). |
| **Customer non-response on chat** | Unrescued shipment turns into RTO | Single polite reminder + automatic outbound Twilio voice call after 60s of silence (cancelled immediately if customer replies, opts out, or ops takes over). |
| **LLM shortcutting voice calls** | Call hangs up before collecting slot/address | Dedicated deterministic slot-filling voice state machine (`voice_state_machine.py`) requiring explicit summary confirmation before `<Hangup/>`. |

## 5. Week-1 Rollout Measurement Plan

1. **Funnel & SLA**: `% NDRs contacted < 30m`, chat reply rate, auto-voice pickup & completion rate, and `tms_sync_pending` retry rate.
2. **Resolution Quality**: Reschedule vs. address-update vs. RTO split, pincode rejection rate, and human-takeover escalation rate.
3. **Unit Economics**: Actual Groq token cost per rescued shipment (measured via MongoDB `ai_calls`; currently `INR 0.46` across live Ops cases vs. `INR 10` target).
