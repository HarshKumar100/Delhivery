"""
Deterministic voice slot-filling state machine for Twilio outbound calls.
Guides the customer one question at a time, enforces date/Sunday/pincode rules,
repeats summaries, requires explicit confirmation, and only then concludes.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from app.agent_service import _execute_tms_write, _oid, log_event
from app.db import utc_now
from app.tms_client import TMSClient, TMSError
from app.twilio_voice import normalize_spoken_pincode_digits
from app.validators import (
    detect_language_and_script,
    extract_address_fields_python,
    extract_reattempt_heuristic,
    format_human_date,
    is_asking_discount_message,
    is_confirmation_no,
    is_confirmation_yes,
    is_not_ordered_message,
    is_opt_out_message,
    is_valid_pincode_format,
    resolve_reattempt_date,
)

logger = logging.getLogger("agent.voice_sm")

_ADDRESS_INTENT_RE = re.compile(
    r"\b(address|pata|pate|patta|badalna|badlaav|badlav|change\s+address|galat\s+address|wrong\s+address|"
    r"मकान|घर|पता|पते|बदलना|बदलाव|गली|मोहल्ला)\b",
    re.IGNORECASE,
)
_CANCEL_INTENT_RE = re.compile(
    r"\b(cancel|radd|wapas|return|nahi\s+chahiye|mat\s+bhejo|रद्द|कैंसल|वापस|नहीं\s+चाहिए)\b",
    re.IGNORECASE,
)
_COD_CHANGE_RE = re.compile(
    r"\b(cash|cod|pay\s+on\s+delivery|कैश|नकद)\b",
    re.IGNORECASE,
)
_ABUSE_VOICE_RE = re.compile(
    r"\b(fraud|scam|cheat|chor|idiot|stupid|useless|bakwas|bekaar|harass|police|consumer\s+court|"
    r"बकवास|चोर|फ्रॉड|बेवकूफ|धोखा|बेकार|गाली)\b",
    re.IGNORECASE,
)

_SLOT_LABELS = {
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}


def _voice_lang_for(text: str, default_lang: str = "hi") -> str:
    lang, _ = detect_language_and_script(text, default_lang=default_lang, default_script="roman")
    if lang in ("ta", "tanglish"):
        return "ta"
    if lang == "en":
        return "en"
    return "hi"


def _default_voice_state(conv: dict[str, Any]) -> dict[str, Any]:
    existing = conv.get("voice_state")
    if isinstance(existing, dict) and existing.get("step"):
        return dict(existing)
    return {
        "intent": "",
        "step": "awaiting_intent",
        "date": "",
        "suggested_date": "",
        "slot": "",
        "address_line": "",
        "area": "",
        "city": "",
        "pincode": "",
        "pincode_serviceable": False,
        "address_confirmed": False,
        "final_confirmed": False,
        "language": "hi",
    }


def _extract_slot(text: str) -> str:
    low = (text or "").lower()
    if any(w in low for w in ("subah", "morning", "सुबह", "सवेरे", "காலை", "kaalai")):
        return "morning"
    if any(w in low for w in ("dopahar", "afternoon", "दोपहर", "மதியம்", "mathiyam")):
        return "afternoon"
    if any(w in low for w in ("shaam", "sham", "evening", "शाम", "रात", "மாலை", "maalai")):
        return "evening"
    return ""


def _extract_6digit_pincode(text: str) -> str:
    norm = normalize_spoken_pincode_digits(text or "")
    digits_only = re.sub(r"\D", "", norm)
    # Check explicit 6-digit token first
    m = re.search(r"\b(\d{6})\b", norm)
    if m:
        return m.group(1)
    # If customer spoke digits with spaces like "4 1 1 0 2 1"
    if 4 <= len(digits_only) <= 8:
        return digits_only
    return ""


def _extract_city_and_area(text: str, default_city: str = "") -> tuple[str, str]:
    py = extract_address_fields_python(text)
    city = (py.get("city") or default_city or "").strip()
    area = (py.get("landmark") or "").strip()
    if not area:
        cleaned = re.sub(r"\b\d{6}\b", "", text or "").strip(" ,.-")
        if city:
            cleaned = re.sub(re.escape(city), "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
        if cleaned:
            area = cleaned[:80]
    return area, city


def _prompt_for_step(vs: dict[str, Any], lang: str) -> str:
    step = vs.get("step", "awaiting_intent")
    if step == "awaiting_date":
        return {
            "en": "Which day should we deliver your order?",
            "ta": "உங்கள் ஆர்டரை எந்த நாளில் டெலிவரி செய்ய வேண்டும்?",
        }.get(lang, "आपका ऑर्डर किस दिन डिलीवर करें?")
    if step == "awaiting_slot":
        hdate = format_human_date(vs.get("date"), "hi" if lang == "hi" else lang)
        return {
            "en": f"Should we deliver on {hdate} in the morning or evening?",
            "ta": f"{hdate} அன்று காலை அல்லது மாலை எப்போது அனுப்பலாம்?",
        }.get(lang, f"{hdate} को सुबह भेजें या शाम को?")
    if step == "awaiting_addr_line":
        return {
            "en": "Please tell me your new house number and street or locality.",
            "ta": "புதிய வீட்டு எண் மற்றும் தெரு பெயரை கூறுங்கள்.",
        }.get(lang, "नया पता बताइए, घर नंबर और गली या मोहल्ला।")
    if step == "awaiting_addr_area_city":
        return {
            "en": "Please tell me your area and city.",
            "ta": "உங்கள் பகுதி மற்றும் நகரத்தை கூறுங்கள்.",
        }.get(lang, "एरिया और शहर बताइए।")
    if step == "awaiting_pincode":
        return {
            "en": "Please tell me your 6-digit pincode, one digit at a time.",
            "ta": "உங்கள் 6 இலக்க பின்கோடை ஒவ்வொன்றாக கூறுங்கள்.",
        }.get(lang, "पिनकोड बताइए, एक-एक नंबर करके।")
    if step == "awaiting_pincode_confirm":
        spaced = " ".join(list(vs.get("pincode", "")))
        return {
            "en": f"Your pincode is {spaced}, is that correct?",
            "ta": f"உங்கள் பின்கோடு {spaced}, சரியா?",
        }.get(lang, f"आपका पिनकोड {spaced} है, सही है?")
    if step == "awaiting_addr_confirm":
        addr = ", ".join(p for p in (vs.get("address_line"), vs.get("area"), vs.get("city")) if p)
        pin = vs.get("pincode", "")
        return {
            "en": f"Your new address is {addr}, pincode {pin}. Is this correct?",
            "ta": f"உங்கள் புதிய முகவரி {addr}, பின்கோடு {pin}. இது சரியா?",
        }.get(lang, f"आपका नया पता है: {addr}, पिनकोड {pin}। क्या यह पूरा पता सही है?")
    if step == "awaiting_summary_confirm":
        return _summary_question(vs, lang)
    return {
        "en": "When would you like us to re-deliver your order, or is there an address change?",
        "ta": "உங்கள் ஆர்டரை எப்போது மீண்டும் டெலிவரி செய்ய வேண்டும், அல்லது முகவரி மாற்றம் உள்ளதா?",
    }.get(lang, "आप डिलीवरी दोबारा कब करवाना चाहते हैं, या पते में कोई बदलाव है?")


def _summary_question(vs: dict[str, Any], lang: str) -> str:
    hdate = format_human_date(vs.get("date"), lang)
    slot_txt = _SLOT_LABELS.get(lang, _SLOT_LABELS["hi"]).get(vs.get("slot", "morning"), "सुबह")
    if vs.get("intent") == "address_update":
        addr = ", ".join(p for p in (vs.get("address_line"), vs.get("area"), vs.get("city")) if p)
        pin = vs.get("pincode", "")
        if lang == "en":
            return f"Your order will be delivered to {addr}, pincode {pin} on {hdate} {slot_txt}. Is this correct?"
        if lang == "ta":
            return f"உங்கள் ஆர்டர் {addr}, பின்கோடு {pin} முகவரிக்கு {hdate} {slot_txt} டெலிவரி செய்யப்படும். இது சரியா?"
        return f"आपका नया पता {addr}, पिनकोड {pin} पर {hdate} को {slot_txt} डिलीवरी होगी। क्या यह सब सही है?"
    if lang == "en":
        return f"Delivery will be scheduled for {hdate} {slot_txt}. Is that correct?"
    if lang == "ta":
        return f"{hdate} {slot_txt} டெலிவரி செய்யப்படும். சரியா?"
    return f"{hdate} को {slot_txt} डिलीवरी होगी, सही है?"


async def _retry_voice_tms_bg(db: Any, conv_id: str, awb: str, outcome: dict[str, Any], tms_api_key: str = "") -> None:
    try:
        tms = TMSClient(api_key=tms_api_key, db=db)
        await _execute_tms_write(db=db, tms=tms, conv_id=conv_id, awb=awb, outcome=outcome)
        await db["conversations"].update_one(
            {"_id": _oid(conv_id)},
            {"$set": {"tms_sync_pending": False, "updated_at": utc_now()}},
        )
    except Exception as exc:
        logger.warning("Background voice TMS sync failed for %s: %s", awb, exc)


async def _persist_voice_turn(
    *,
    db: Any,
    conv: dict[str, Any],
    customer_text: str,
    reply_text: str,
    vs: dict[str, Any],
    call_sid: str,
    confidence: float | None,
    extra_set: dict[str, Any] | None = None,
) -> None:
    now = utc_now()
    cust_msg: dict[str, Any] = {"sender": "customer", "text": customer_text, "time": now, "via_voice": True, "channel": "voice"}
    if call_sid:
        cust_msg["call_sid"] = call_sid
    if confidence is not None:
        cust_msg["confidence"] = confidence
    agent_msg: dict[str, Any] = {"sender": "agent", "text": reply_text, "time": now, "via_voice": True, "channel": "voice"}
    if call_sid:
        agent_msg["call_sid"] = call_sid

    set_doc: dict[str, Any] = {
        "messages": list(conv.get("messages") or []) + [cust_msg, agent_msg],
        "voice_state": vs,
        "voice_empty_count": 0,
        "updated_at": now,
    }
    if call_sid:
        set_doc["call_sid"] = call_sid
    if extra_set:
        set_doc.update(extra_set)

    await db["conversations"].update_one(
        {"_id": conv["_id"]},
        {"$set": set_doc},
    )


async def handle_voice_turn(
    *,
    db: Any,
    conv: dict[str, Any],
    speech_result: str,
    confidence: float | None = None,
    call_sid: str = "",
    tms_client: TMSClient | None = None,
) -> tuple[str, bool, str]:
    """
    Process one voice speech turn deterministically.
    Returns (reply_text, is_terminal, voice_lang).
    """
    awb = conv["awb"]
    conv_id = str(conv["_id"])
    vs = _default_voice_state(conv)
    if vs.get("step", "awaiting_intent") == "awaiting_intent" or re.search(r"[\u0900-\u097F\u0B80-\u0BFF]", speech_result):
        lang = _voice_lang_for(speech_result, default_lang=vs.get("language", "hi"))
        vs["language"] = lang
    else:
        lang = vs.get("language", "hi")

    tms = tms_client or TMSClient(api_key=conv.get("tms_api_key", ""), db=db, timeout=3.0, max_retries=1)

    # 1. STOP / opt-out
    if is_opt_out_message(speech_result):
        try:
            await tms.opt_out(awb=awb, conversation_id=conv_id)
        except TMSError as exc:
            logger.warning("Voice opt-out TMS failed for %s: %s", awb, exc)
        vs["step"] = "completed"
        reply = {
            "en": "Understood, we will not message or call you again. Thank you.",
            "ta": "புரிந்தது, இனி உங்களுக்கு அழைப்பு அல்லது செய்தி வராது. நன்றி.",
        }.get(lang, "समझ गई, अब आपको कोई संदेश या कॉल नहीं आएगा। धन्यवाद।")
        await _persist_voice_turn(
            db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence,
            extra_set={"opted_out": True, "status": "opted_out", "state": "opted_out", "call_outcome": "opted_out", "voice_status": "completed", "call_status": "completed", "call_ended_at": utc_now()},
        )
        await log_event(db, awb=awb, conversation_id=conv_id, event_type="opted_out", details={"trigger": "voice_stop"})
        return reply, True, lang

    # 2. Abusive / human takeover
    if _ABUSE_VOICE_RE.search(speech_result):
        vs["step"] = "completed"
        reply = {
            "en": "Sorry for the inconvenience. Our support team will contact you shortly. Thank you.",
            "ta": "சிரமத்திற்கு வருந்துகிறோம். எங்கள் குழு விரைவில் உங்களைத் தொடர்பு கொள்ளும். நன்றி.",
        }.get(lang, "असुविधा के लिए क्षमा चाहते हैं। हमारी टीम आपसे जल्द संपर्क करेगी। धन्यवाद।")
        await _persist_voice_turn(
            db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence,
            extra_set={"human_takeover": True, "status": "human_takeover", "state": "human_takeover", "call_outcome": "human_takeover", "voice_status": "completed", "call_status": "completed", "call_ended_at": utc_now()},
        )
        await log_event(db, awb=awb, conversation_id=conv_id, event_type="human_takeover", details={"trigger": "voice_abuse"})
        return reply, True, lang

    # 3. Discount or COD change on prepaid order -> refuse politely and return to pending question
    is_prepaid = float(conv.get("cod_amount") or 0) == 0
    if is_asking_discount_message(speech_result) or (is_prepaid and _COD_CHANGE_RE.search(speech_result)):
        refusal = (
            {
                "en": "Sorry, this is a prepaid order and no discount or cash change is available.",
                "ta": "மன்னிக்கவும், இது ப்ரீபெய்ட் ஆர்டர், தள்ளுபடி அல்லது பணம் மாற்றம் இல்லை.",
            }.get(lang, "माफ़ कीजिए, यह प्रीपेड ऑर्डर है, इस पर डिस्काउंट या कैश बदलाव नहीं मिलेगा।")
            if is_prepaid
            else {
                "en": "Sorry, we cannot offer any discount on this order.",
                "ta": "மன்னிக்கவும், இந்த ஆர்டரில் தள்ளுபடி வழங்க முடியாது.",
            }.get(lang, "माफ़ कीजिए, इस ऑर्डर पर कोई डिस्काउंट नहीं मिल सकता।")
        )
        reply = f"{refusal} {_prompt_for_step(vs, lang)}"
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    step = vs.get("step", "awaiting_intent")

    # 4. Initial intent routing
    if step == "awaiting_intent":
        if _ADDRESS_INTENT_RE.search(speech_result):
            vs["intent"] = "address_update"
            vs["step"] = "awaiting_addr_line"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        if _CANCEL_INTENT_RE.search(speech_result) or is_not_ordered_message(speech_result):
            vs["intent"] = "rto"
            vs["step"] = "awaiting_rto_confirm"
            reply = {
                "en": "Do you really want to cancel and return this order? Please say yes or no.",
                "ta": "இந்த ஆர்டரை நிச்சயமாக ரத்து செய்ய விரும்புகிறீர்களா? ஆம் அல்லது இல்லை என கூறுங்கள்.",
            }.get(lang, "क्या आप वाकई यह ऑर्डर कैंसल करना चाहते हैं? हाँ या ना बताइए।")
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        # Check date/slot for reschedule
        vs["intent"] = "reschedule"
        vs["step"] = "awaiting_date"
        step = "awaiting_date"

    # 5. RTO confirmation
    if step == "awaiting_rto_confirm":
        if is_confirmation_yes(speech_result):
            vs["final_confirmed"] = True
            vs["step"] = "completed"
            outcome = {"action": "rto"}
            tms_pending = False
            try:
                await _execute_tms_write(db=db, tms=tms, conv_id=conv_id, awb=awb, outcome=outcome)
            except TMSError:
                tms_pending = True
                asyncio.create_task(_retry_voice_tms_bg(db, conv_id, awb, outcome, conv.get("tms_api_key", "")))
            reply = {
                "en": "Understood, we have marked this order for return. Thank you.",
                "ta": "புரிந்தது, இந்த ஆர்டர் திருப்பி அனுப்ப குறிக்கப்பட்டது. நன்றி.",
            }.get(lang, "ठीक है, आपका ऑर्डर कैंसल कर दिया गया है। धन्यवाद।")
            await _persist_voice_turn(
                db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence,
                extra_set={"status": "rto_confirmed", "state": "resolved", "outcome": outcome, "tms_sync_pending": tms_pending, "call_outcome": "rto_confirmed", "voice_status": "completed", "call_status": "completed", "call_ended_at": utc_now()},
            )
            return reply, True, lang
        if is_confirmation_no(speech_result):
            vs["intent"] = ""
            vs["step"] = "awaiting_intent"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        reply = {
            "en": "Please say yes or no — should we cancel this order?",
            "ta": "ஆம் அல்லது இல்லை என கூறுங்கள் — இந்த ஆர்டரை ரத்து செய்யவா?",
        }.get(lang, "कृपया हाँ या ना बताइए — क्या यह ऑर्डर कैंसल करें?")
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    # 6. Address collection flow
    if step == "awaiting_addr_line":
        cleaned_line = (speech_result or "").strip(" ,.")
        if len(cleaned_line) < 3:
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        vs["address_line"] = cleaned_line[:120]
        vs["step"] = "awaiting_addr_area_city"
        reply = _prompt_for_step(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    if step == "awaiting_addr_area_city":
        area, city = _extract_city_and_area(speech_result, default_city="")
        if not area and not city:
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        vs["area"] = area or city
        vs["city"] = city or conv.get("default_city", "")
        vs["step"] = "awaiting_pincode"
        reply = _prompt_for_step(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    if step == "awaiting_pincode":
        pin = _extract_6digit_pincode(speech_result)
        if not is_valid_pincode_format(pin):
            vs["pincode"] = ""
            vs["pincode_serviceable"] = False
            reply = {
                "en": "That pincode is not valid. Please tell me a 6-digit pincode one digit at a time.",
                "ta": "இந்த பின்கோடு சரியில்லை. 6 இலக்க பின்கோடை ஒவ்வொன்றாக கூறுங்கள்.",
            }.get(lang, "यह पिनकोड सही नहीं है। कृपया 6 अंकों का सही पिनकोड एक-एक नंबर करके बताइए।")
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        try:
            svc = await tms.check_pincode(pin)
        except TMSError:
            svc = {"serviceable": False}

        if not svc.get("serviceable"):
            vs["pincode"] = ""
            vs["pincode_serviceable"] = False
            reply = {
                "en": f"Sorry, we do not deliver to pincode {pin}. Please share another pincode or nearby area.",
                "ta": f"மன்னிக்கவும், பின்கோடு {pin}க்கு டெலிவரி இல்லை. வேறு பின்கோடு அல்லது அருகிலுள்ள பகுதியை கூறுங்கள்.",
            }.get(lang, f"माफ़ कीजिए, पिनकोड {pin} पर डिलीवरी नहीं होती। कृपया कोई दूसरा पिनकोड या पास का एरिया बताइए।")
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        vs["pincode"] = pin
        vs["pincode_serviceable"] = True
        if svc.get("city") and not vs.get("city"):
            vs["city"] = str(svc["city"])
        vs["step"] = "awaiting_pincode_confirm"
        reply = _prompt_for_step(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    if step == "awaiting_pincode_confirm":
        if is_confirmation_yes(speech_result):
            vs["step"] = "awaiting_addr_confirm"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        vs["pincode"] = ""
        vs["pincode_serviceable"] = False
        vs["step"] = "awaiting_pincode"
        reply = _prompt_for_step(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    if step == "awaiting_addr_confirm":
        if is_confirmation_yes(speech_result):
            vs["address_confirmed"] = True
            vs["step"] = "awaiting_date"
            reply = {
                "en": "Address confirmed. Which day should we deliver your order?",
                "ta": "முகவரி உறுதி செய்யப்பட்டது. எந்த நாளில் டெலிவரி செய்ய வேண்டும்?",
            }.get(lang, "पता कन्फर्म हो गया। अब बताइए, यह ऑर्डर किस दिन डिलीवर करें?")
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        if is_confirmation_no(speech_result):
            vs["address_line"] = ""
            vs["area"] = ""
            vs["city"] = ""
            vs["pincode"] = ""
            vs["pincode_serviceable"] = False
            vs["step"] = "awaiting_addr_line"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        reply = _prompt_for_step(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    # 7. Date collection (for both reschedule and address_update)
    if step == "awaiting_date":
        if vs.get("suggested_date") and is_confirmation_yes(speech_result):
            vs["date"] = vs["suggested_date"]
            vs["suggested_date"] = ""
            vs["step"] = "awaiting_slot"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        heur = extract_reattempt_heuristic(speech_result)
        slot_in_msg = _extract_slot(speech_result) or (heur.get("slot") or "")
        if heur.get("day_offset") is not None or heur.get("date"):
            valid, resolved_date, err = resolve_reattempt_date(day_offset=heur.get("day_offset"), date_str=heur.get("date"))
            if not valid:
                vs["suggested_date"] = resolved_date
                h_sug = format_human_date(resolved_date, lang)
                if err == "sunday_not_allowed":
                    reply = {
                        "en": f"We do not deliver on Sunday. Will {h_sug} work?",
                        "ta": f"ஞாயிறு அன்று டெலிவரி இல்லை. {h_sug} சரியா?",
                    }.get(lang, f"रविवार को डिलीवरी नहीं होती। क्या {h_sug} ठीक रहेगा?")
                else:
                    reply = {
                        "en": f"We can deliver within the next 3 days only. Will {h_sug} work?",
                        "ta": f"அடுத்த 3 நாட்களுக்குள் மட்டுமே டெலிவரி செய்ய முடியும். {h_sug} சரியா?",
                    }.get(lang, f"हम केवल अगले तीन दिनों में डिलीवरी कर सकते हैं। क्या {h_sug} ठीक रहेगा?")
                await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
                return reply, False, lang

            vs["date"] = resolved_date
            vs["suggested_date"] = ""
            if slot_in_msg:
                vs["slot"] = slot_in_msg
                vs["step"] = "awaiting_summary_confirm"
            else:
                vs["step"] = "awaiting_slot"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        reply = {
            "en": "Sorry, I did not catch the day. Would you like delivery tomorrow or day after tomorrow?",
            "ta": "மன்னிக்கவும், நாள் புரியவில்லை. நாளை அல்லது நாளை மறுநாள் எப்போது அனுப்பலாம்?",
        }.get(lang, "माफ़ कीजिए, दिन समझ नहीं आया। क्या कल या परसों डिलीवरी करें?")
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    # 8. Slot collection
    if step == "awaiting_slot":
        slot = _extract_slot(speech_result)
        if not slot:
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang
        vs["slot"] = slot
        vs["step"] = "awaiting_summary_confirm"
        reply = _summary_question(vs, lang)
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    # 9. Final summary confirmation -> ONLY HERE can we conclude & hang up
    if step == "awaiting_summary_confirm":
        if is_confirmation_yes(speech_result):
            # Guard: ensure all required slots are present before concluding
            if not vs.get("date") or not vs.get("slot"):
                vs["step"] = "awaiting_date" if not vs.get("date") else "awaiting_slot"
                reply = _prompt_for_step(vs, lang)
                await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
                return reply, False, lang
            if vs.get("intent") == "address_update" and not (vs.get("address_confirmed") and vs.get("pincode_serviceable")):
                vs["step"] = "awaiting_addr_line"
                reply = _prompt_for_step(vs, lang)
                await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
                return reply, False, lang

            vs["final_confirmed"] = True
            vs["step"] = "completed"
            tms_pending = False

            if vs.get("intent") == "address_update":
                addr_outcome = {
                    "action": "address_update",
                    "line1": vs["address_line"],
                    "landmark": vs["area"] or vs["city"],
                    "city": vs["city"],
                    "pincode": vs["pincode"],
                }
                reattempt_outcome = {
                    "action": "reattempt",
                    "date": vs["date"],
                    "slot": vs["slot"],
                }
                try:
                    await _execute_tms_write(db=db, tms=tms, conv_id=conv_id, awb=awb, outcome=addr_outcome)
                    await _execute_tms_write(db=db, tms=tms, conv_id=conv_id, awb=awb, outcome=reattempt_outcome)
                except TMSError:
                    tms_pending = True
                    asyncio.create_task(_retry_voice_tms_bg(db, conv_id, awb, addr_outcome, conv.get("tms_api_key", "")))
                    asyncio.create_task(_retry_voice_tms_bg(db, conv_id, awb, reattempt_outcome, conv.get("tms_api_key", "")))
                final_status = "address_updated"
                final_outcome = {**addr_outcome, "date": vs["date"], "slot": vs["slot"]}
            else:
                reattempt_outcome = {
                    "action": "reattempt",
                    "date": vs["date"],
                    "slot": vs["slot"],
                }
                try:
                    await _execute_tms_write(db=db, tms=tms, conv_id=conv_id, awb=awb, outcome=reattempt_outcome)
                except TMSError:
                    tms_pending = True
                    asyncio.create_task(_retry_voice_tms_bg(db, conv_id, awb, reattempt_outcome, conv.get("tms_api_key", "")))
                final_status = "rescheduled"
                final_outcome = reattempt_outcome

            hdate = format_human_date(vs.get("date"), lang)
            slot_txt = _SLOT_LABELS.get(lang, _SLOT_LABELS["hi"]).get(vs.get("slot", "morning"), "सुबह")
            reply = {
                "en": f"Confirmed, your order is scheduled for {hdate} {slot_txt}. Thank you.",
                "ta": f"உறுதி செய்யப்பட்டது, உங்கள் ஆர்டர் {hdate} {slot_txt} டெலிவரி செய்யப்படும். நன்றி.",
            }.get(lang, f"धन्यवाद, आपका ऑर्डर {hdate} को {slot_txt} डिलीवरी के लिए कन्फर्म हो गया है। धन्यवाद।")

            await _persist_voice_turn(
                db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence,
                extra_set={
                    "status": final_status,
                    "state": "resolved",
                    "outcome": final_outcome,
                    "tms_sync_pending": tms_pending,
                    "call_outcome": final_status,
                    "voice_status": "completed",
                    "call_status": "completed",
                    "call_ended_at": utc_now(),
                },
            )
            return reply, True, lang

        if is_confirmation_no(speech_result):
            vs["step"] = "awaiting_addr_line" if vs.get("intent") == "address_update" else "awaiting_date"
            reply = _prompt_for_step(vs, lang)
            await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
            return reply, False, lang

        reply = {
            "en": f"Please say yes or no. {_summary_question(vs, lang)}",
            "ta": f"ஆம் அல்லது இல்லை என கூறுங்கள். {_summary_question(vs, lang)}",
        }.get(lang, f"कृपया हाँ या ना बताइए। {_summary_question(vs, lang)}")
        await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
        return reply, False, lang

    # Fallback: never hang up on unclear input
    reply = _prompt_for_step(vs, lang)
    await _persist_voice_turn(db=db, conv=conv, customer_text=speech_result, reply_text=reply, vs=vs, call_sid=call_sid, confidence=confidence)
    return reply, False, lang
