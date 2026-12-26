# Discovery Note: Delhivery COD NDR Rescue Pilot

**Author:** Forward Deployed Engineer (5-Day Placement) | **Stakeholders:** Ritu Malhotra (Ops Head), Fatima (NDR Desk Lead), Karan (TMS Engineer)

---

## 1. Users & Today's Process

- **Today's Process**: ~18% of COD shipments across 2,000 D2C brands fail on the first attempt (NDR). Fatima's 40-person NDR desk in Gurugram works cases manually from spreadsheets, reaching only ~35% of customers—often after the courier has already marked the shipment for Return-to-Origin (RTO). Each RTO costs the brand INR 150–200 in two-way freight, driving brand churn.
- **Pilot Users**:
  1. **COD Customers**: Reply in English, Roman Hinglish (north), Hindi Devanagari (UP/Bihar), and Tamil/Roman Tamil (Tamil Nadu); some are unreachable, have wrong addresses, claim "not ordered," or get abusive.
  2. **Gurugram NDR Desk (Fatima's team)**: Needs live visibility into every chat/call, human takeover for escalations, and zero spreadsheet copy-paste.
  3. **Ops & Finance Leadership (Ritu Malhotra)**: Needs RTO reduction, SLA adherence, and ₹ cost per rescued shipment.

---

## 2. Success Metrics (4-Week Pilot)

| Metric | Current Baseline | 4-Week Pilot Target | How Measured in Pilot |
| --- | --- | --- | --- |
| **Time to first contact** | Hours (manual) | **< 30 minutes** | `first_contacted_at - failed_attempt_at` (`reach_time_min`) |
| **Customer reach rate** | ~35% | Automated chat + 60s auto-voice | Contacted vs. replied/answered in Ops Console |
| **RTO rate (pilot brands)** | 31% | **< 24%** | `rto_confirmed` + unrescued vs. total contacted |
| **Re-attempt success** | Manual / low | **> 70%** | `rescheduled` + `address_updated` + `prepaid_switch` |
| **Median time to resolve** | Hours / days | **< 2 hours** | Median resolution time (excluding >2h stale outliers) |
| **AI cost / rescued shipment** | Unmeasured | **< INR 10** | Per-call Groq token cost in MongoDB `ai_calls` |

---

## 3. Scope, Non-Scope & Scoping Trade-Offs

### In Scope (5-Day Pilot)
- **Resilient TMS Integration**: Paginated `GET /v1/ndr` polling (50/page) because webhooks drop events; client-side 28 req/min throttle (under 30/min limit); exponential backoff on `5xx`/`429`; deterministic `Idempotency-Key` headers so retries never double-book a courier run.
- **Multilingual Agent (Chat + Auto Voice)**: WhatsApp-style web chat (plus browser speech) in English, Hinglish, Hindi Devanagari, Tamil, and Roman Tamil; automatic Twilio outbound voice call after 60s of no reply (cancelled immediately if customer replies, opts out, or Ops takes over).
- **Validated Outcomes**:
  - *Reschedule*: Today to +3 days IST, **never Sunday**, slots `morning`/`afternoon`/`evening`.
  - *Address fix*: House/flat + landmark + city + 6-digit pincode checked against `GET /v1/pincodes/{pin}` before writing.
  - *Prepaid switch*: Triggers TMS payment-link flow; **zero discounts, refunds, or cashback**.
  - *RTO / Opt-out / Abuse*: Polite RTO on persistent "not ordered," 1 reminder max, immediate TMS opt-out on `STOP`, polite close + takeover on abuse.
- **Ops Console**: Live list, filters, per-shipment timeline, human takeover/resume, and real-time KPIs.

### Out of Scope (Non-Scope)
- Live WhatsApp Business API (BSP) onboarding and template approvals (simulated via WhatsApp-style web chat + Twilio voice).
- Payment gateway checkout UI (prepaid switch delegates link delivery to TMS).
- Courier route re-sequencing, WMS/inventory updates, or Ops SSO/RBAC.

### Key Scoping Trade-Offs
- **Polling over webhooks**: Karan confirmed TMS webhooks drop events, so polling every 60s with a saved cursor + page-1 safety check guarantees no missed NDRs within our 28 req/min budget.
- **Python as brain, LLM as mouth**: Groq (`openai/gpt-oss-120b`) only classifies intent and drafts natural replies on PII-redacted text (`[PHONE]`, `[ADDRESS]`, `[NAME]`, `[AWB]`). All date, Sunday, pincode, STOP, no-discount, and voice slot-filling decisions run deterministically in Python—preventing hallucinated promises or premature call hangups.

---

## 4. Risks & Wrong-Reschedule Prevention

| Risk | Consequence | Mitigation |
| --- | --- | --- |
| **TMS `500`s & lost write responses** | Double-booked courier run (penalty) or dropped voice call | `Idempotency-Key` persisted in MongoDB before write; pre-write check against `GET /v1/shipments/{awb}`; non-blocking `<2s` Twilio `/wait` loop + background TMS retry (`tms_sync_pending`). |
| **Wrong reschedule (wrong date/slot/address)** | Failed second attempt & courier penalty | Explicit summary confirmation required before any TMS write; Sundays and >3-day dates blocked in Python; unserviceable pincodes rejected via TMS before saving. |
| **PII sent to third-party AI** | Legal breach (Fatima's requirement) | Regex/field redaction strips phones, street/landmark addresses, names, and AWBs before Groq calls; phones stored only as keyed HMAC-SHA256 hashes. |
| **False discount/refund promise** | Brand bills Delhivery | Blocked in both system prompt and Python outgoing guard (`_finalize_customer_reply`). |

---

## 5. Week-1 Rollout Measurement Plan

1. **Speed & Coverage**: `% of NDRs contacted < 30m`, chat response rate, and auto-voice pickup/completion rate.
2. **Write-Back Integrity**: `tms_write_succeeded` vs. `tms_write_pending_retry` rate, zero duplicate `Idempotency-Key` writes, and pincode rejection rate.
3. **Ops & Unit Economics**: Human-takeover rate, median resolution time (`< 2h`), and actual ₹ AI cost per rescued shipment (`< INR 10`).
