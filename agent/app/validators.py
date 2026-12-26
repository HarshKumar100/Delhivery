import hashlib
import hmac
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import settings

logger = logging.getLogger("agent.validators")

IST = timezone(timedelta(hours=5, minutes=30))

_PLACEHOLDER_NAME_WORDS = {
    "test",
    "sample",
    "dummy",
    "demo",
    "customer",
    "user",
    "unknown",
    "na",
    "n/a",
    "none",
    "null",
}


def _normalize_phone_digits(phone: str | None) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", str(phone))
    if not digits:
        return ""
    if len(digits) > 10 and digits.startswith("91"):
        digits = digits[-10:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[-10:]
    return digits


def hash_phone(phone: str | None, *, secret: str | None = None) -> str:
    """
    Return a deterministic HMAC-SHA256 hash of a normalized phone number using PHONE_HASH_SECRET.
    Never falls back to unsalted hashing if secret is missing/placeholder.
    """
    digits = _normalize_phone_digits(phone)
    if not digits:
        return ""
    sec = (secret if secret is not None else settings.phone_hash_secret).strip()
    if not sec or sec.startswith("change-me"):
        logger.error("PHONE_HASH_SECRET is missing or placeholder; refusing unsalted phone hash")
        raise ValueError("PHONE_HASH_SECRET is required for secure phone hashing")
    return hmac.new(sec.encode("utf-8"), digits.encode("utf-8"), hashlib.sha256).hexdigest()


def legacy_unsalted_phone_hash(phone: str | None) -> str:
    """Legacy unsalted SHA-256 hash ONLY for migrating existing opted_out records in MongoDB."""
    digits = _normalize_phone_digits(phone)
    if not digits:
        return ""
    return hashlib.sha256(digits.encode("utf-8")).hexdigest()


def normalize_customer_name(name: str | None) -> str:
    """Collapse whitespace and lowercase for consistent customer identity matching."""
    return " ".join((name or "").strip().lower().split())


def clean_first_name(name: str | None) -> str:
    """
    Extract a safe first name for customer-facing messages.
    Returns '' if empty, numeric, single-letter, or contains test/placeholder words.
    """
    cleaned = " ".join((name or "").strip().split())
    if not cleaned:
        return ""
    tokens = re.findall(r"[^\s,]+", cleaned)
    if not tokens:
        return ""
    for tok in tokens:
        norm_tok = re.sub(r"[^a-zA-Z0-9/]", "", tok).lower()
        if norm_tok in _PLACEHOLDER_NAME_WORDS:
            return ""
    first = re.sub(r"^[^\w\u0900-\u097F\u0B80-\u0BFF]+|[^\w\u0900-\u097F\u0B80-\u0BFF]+$", "", tokens[0])
    if not first or first.isdigit() or len(first) <= 1:
        return ""
    return first.capitalize() if first.islower() else first


def clean_brand_name(brand: str | None) -> str:
    """Return cleaned brand name or '' if missing/invalid/placeholder."""
    cleaned = " ".join((brand or "").strip().split())
    if not cleaned or cleaned.isdigit() or len(cleaned) <= 1:
        return ""
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_NAME_WORDS or lowered in {"brand", "order", "your order"}:
        return ""
    if any(w in _PLACEHOLDER_NAME_WORDS for w in re.findall(r"[a-zA-Z]+", lowered)):
        return ""
    return cleaned

VALID_SLOTS = {"morning", "afternoon", "evening"}

OPT_OUT_PHRASES = {
    "stop",
    "unsubscribe",
    "stop bhejna band karo",
    "band karo",
    "mat bhejo",
    "message mat bhejo",
    "message anuppadha",
    "anuppadha",
    "niruthu",
    "बंद करो",
    "मत भेजो",
    "मैसेज बंद करो",
    "मैसेज मत भेजो",
    "நிறுத்து",
    "நிறுத்துங்கள்",
    "செய்தி அனுப்பாதீர்கள்",
}

FORBIDDEN_PROMISE_PATTERNS = [
    r"\bdiscount\b",
    r"\brefund\b",
    r"\bcashback\b",
    r"\bfree\s+delivery\b",
    r"\bwaive\b",
    r"\bcompensation\b",
    r"\b\d+%\s*off\b",
    r"छूट",
    r"रिफंड",
    r"தள்ளுபடி",
]


def is_asking_discount_message(text: str | None) -> bool:
    """Deterministic Python check for discount/refund/cashback requests."""
    if not text:
        return False
    low = text.lower()
    if any(re.search(pat, low, re.IGNORECASE) for pat in FORBIDDEN_PROMISE_PATTERNS):
        return True
    return any(k in low for k in ("kam karo", "paise kam", "chhoot", "sasta", "free me", "free mein"))

HINGLISH_MARKERS = {
    "haan", "han", "hn", "nahi", "nhi", "kal", "parso", "aaj", "subah", "shaam", "dopahar",
    "baje", "chahiye", "chahta", "chahti", "chahte", "bhej", "karo", "karna", "krna", "kya",
    "hai", "hu", "hoon", "theek", "thik", "sahi", "ghar", "bhaiya", "aap", "main", "mai",
    "mera", "mere", "pass", "paas", "galat", "le", "lunga", "dijiye", "band", "kyun",
    "pagal", "mat", "bhejo", "toh", "skta", "sakta", "kr", "krdo", "dedo", "dena",
}

TANGLISH_MARKERS = {
    "naalaikku", "naalai", "innaikku", "kaalaila", "kaalai", "madhiyam",
    "saayankaalam", "maalai", "anuppunga", "anuppadha", "aamaam", "sari",
    "vendam", "illa", "illai", "niruthu", "thallupadi", "irukku", "pannunga",
    "venum", "veetla", "mugavari",
}


def mask_phone(phone: str | None) -> str:
    """Mask phone number, keeping only the last 4 digits."""
    if not phone:
        return "******0000"
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) <= 4:
        return "*" * len(digits)
    return ("*" * (len(digits) - 4)) + digits[-4:]


def mask_address_for_log(address: dict[str, Any] | None) -> dict[str, Any]:
    """Strip street-level PII before logging or sending context to LLM."""
    if not address:
        return {}
    return {
        "city": address.get("city", ""),
        "pincode": address.get("pincode", ""),
    }


def detect_language_and_script(
    text: str,
    default_lang: str = "en",
    default_script: str = "roman",
) -> tuple[str, str]:
    """
    Detect (language, script) from customer text using Unicode ranges first.
    Scripts: 'devanagari', 'tamil', 'roman'.
    Languages: 'en', 'hinglish', 'hi', 'ta', 'tanglish'.
    """
    if not text:
        return default_lang, default_script

    devanagari_count = len(re.findall(r"[\u0900-\u097F]", text))
    tamil_count = len(re.findall(r"[\u0B80-\u0BFF]", text))

    # Meaningful non-Latin characters win even in mixed messages (e.g. with city/pincode)
    if devanagari_count >= 2 and devanagari_count >= tamil_count:
        return "hi", "devanagari"
    if tamil_count >= 2:
        return "ta", "tamil"

    words = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if words & TANGLISH_MARKERS:
        return "tanglish", "roman"
    if words & HINGLISH_MARKERS:
        return "hinglish", "roman"

    # Short neutral replies ("yes", "ok", "411021") preserve current conversation language/script
    if len(words) <= 2 and default_lang in {"en", "hinglish", "hi", "ta", "tanglish"}:
        return default_lang, default_script

    return "en", "roman"


def detect_language_heuristic(text: str, default: str = "en") -> str:
    """Detect English, Hindi (Devanagari), Hinglish (Roman), Tamil, or Tanglish."""
    lang, _ = detect_language_and_script(text, default_lang=default)
    return lang


def is_opt_out_message(text: str) -> bool:
    """Check if the customer message is an explicit STOP / opt-out request in any script."""
    cleaned = re.sub(r"[!.,?।]+", "", (text or "").strip().lower())
    if cleaned in OPT_OUT_PHRASES:
        return True
    if cleaned.startswith("stop ") or cleaned == "stop":
        return True
    return any(
        phrase in cleaned
        for phrase in ("band karo", "mat bhejo", "anuppadha", "niruthu", "बंद करो", "मत भेजो", "நிறுத்து")
    )


def contains_forbidden_promise(text: str) -> bool:
    """Code-level guard to prevent promising discounts, refunds, or free delivery."""
    lowered = (text or "").lower()
    for pattern in FORBIDDEN_PROMISE_PATTERNS:
        if re.search(pattern, lowered):
            # Allow explicit refusal like "we cannot offer a discount"
            if any(neg in lowered for neg in ("cannot", "can't", "no discount", "not able", "nahi de sakte", "नहीं दे सकते", "முடியாது")):
                continue
            return True
    return False


def safe_fallback_no_promise(language: str) -> str:
    if language == "hi":
        return "माफ़ कीजिए, हम छूट या रिफंड नहीं दे सकते। क्या आप डिलीवरी के लिए नया समय चुनना चाहेंगे या ऑर्डर वापस भेज दें?"
    if language == "hinglish":
        return "Sorry, hum discount ya refund offer nahi kar sakte. Kya aap delivery ka naya time rakhna chahenge ya order wapas bhej dein?"
    if language == "ta":
        return "மன்னிக்கவும், தள்ளுபடி அல்லது பணம் திரும்பப் பெறுதல் வழங்க முடியாது. மறு டெலிவரி நேரம் வேண்டுமா அல்லது ரத்து செய்யலாமா?"
    if language == "tanglish":
        return "Sorry, discount alladhu refund kudukka mudiyadhu. Pudhu delivery time venuma alladhu order cancel pannalama?"
    return "Sorry, we cannot offer any discount or refund. Would you like to schedule another delivery or cancel the order?"


FORBIDDEN_KNOWN_INFO_PATTERNS = [
    r"\border\s*(id|number|no\.?)\b",
    r"\btracking\s*(id|number|no\.?)\b",
    r"\bawb\s*(number|no\.?)?\b.{0,20}\b(share|send|provide|tell|bata|bataye|batayein|batao|de|dijiye|karenge)\b",
    r"\b(share|send|provide|tell|bata|bataye|batayein|batao|dijiye|karenge).{0,25}\b(order\s*id|tracking\s*number|awb|phone\s*number|mobile\s*number)\b",
    r"\b(phone|mobile)\s*number\b.{0,20}\b(share|send|provide|tell|bata|bataye|batayein|batao|dijiye)\b",
    r"(ऑर्डर\s*(आईडी|नंबर)|ट्रैकिंग\s*नंबर|फोन\s*नंबर|मोबाइल\s*नंबर).{0,25}(बताएं|दें|शेयर|भेजें)",
    r"(ஆர்டர்\s*(எண்|ஐடி)|டிராக்கிங்\s*எண்|போன்\s*நம்பர்)",
]


def asks_for_known_info(text: str) -> bool:
    """Block outgoing replies that ask the customer for order ID, tracking/AWB, or phone number we already know."""
    lowered = (text or "").lower()
    return any(re.search(pat, lowered) for pat in FORBIDDEN_KNOWN_INFO_PATTERNS)


def safe_fallback_clarify(language: str) -> str:
    if language == "hi":
        return "मेरे पास आपके ऑर्डर की जानकारी है। कृपया बताएं कि क्या आप डिलीवरी का नया समय चाहते हैं या ऑर्डर वापस भेज दें?"
    if language == "hinglish":
        return "Mere paas aapke order ki details hain. Please batayein kya aap delivery ka naya time chahenge ya order wapas bhej dein?"
    if language == "ta":
        return "உங்கள் ஆர்டர் விவரங்கள் எங்களிடம் உள்ளன. மறு டெலிவரி நேரம் வேண்டுமா அல்லது ஆர்டரை ரத்து செய்யலாமா?"
    if language == "tanglish":
        return "Unga order details engakitta irukku. Pudhu delivery time venuma alladhu order cancel pannalama?"
    return "I already have your order details. Would you like to pick a new delivery time or cancel this order?"


def is_confirmation_yes(text: str) -> bool:
    """Detect affirmative confirmation across EN, Hinglish, Hindi Devanagari, Tamil, and Tanglish."""
    lowered = re.sub(r"[!.,?।]+", "", (text or "").strip().lower())
    yes_markers = (
        "yes", "yep", "yeah", "yup", "ok", "okay", "sure", "confirm", "confirmed",
        "correct", "right", "go ahead", "do it", "proceed", "send me",
        "haan", "han", "ha ", "hn ", "sahi hai", "theek hai", "thik hai", "kar do", "kardo", "krdo",
        "kar dijiye", "chahta hu", "chahta hoon", "karna hai", "krna hai",
        "हाँ", "हां", "सही है", "ठीक है", "कन्फर्म", "यस", "कर दो", "कर दीजिए", "चाहता हूँ", "चाहती हूँ",
        "ஆம்", "சரி", "உறுதி",
        "aamaam", "aamam", "sari", "pannunga",
    )
    if lowered in {"ha", "haan", "han", "hn", "yes", "ok", "okay", "sari", "ஆம்", "हाँ", "हां"} or lowered.startswith("hn "):
        return True
    return any(m in lowered for m in yes_markers)


def is_confirmation_no(text: str) -> bool:
    """Detect negative/change response during confirmation."""
    lowered = re.sub(r"[!.,?।]+", "", (text or "").strip().lower())
    if lowered in {"no", "nope", "nahi", "nhi", "na", "नहीं", "இல்லை", "illai", "illa"}:
        return True
    return any(m in lowered for m in ("mat karo", "cancel mat", "change", "गलत", "बदलो", "नहीं चाहिए नहीं"))


def is_not_ordered_message(text: str) -> bool:
    """Detect when customer says they did not place the order."""
    lowered = (text or "").lower()
    markers = (
        "did not order",
        "didn't order",
        "never ordered",
        "not ordered",
        "nahi kiya",
        "nhi kiya",
        "order nahi",
        "order nhi",
        "मैंने ऑर्डर नहीं",
        "ऑर्डर नहीं किया",
        "ஆர்டர் செய்யவில்லை",
        "order pannala",
    )
    return any(m in lowered for m in markers)


FORBIDDEN_INTERNAL_NAMES_PATTERN = re.compile(
    r"\b(line1|reason_code|failure_reason|rto_confirmed|in_progress|opted_out|address_updated|prepaid_switch|human_takeover|pending_outcome|idempotency_key|re-?attempt|opt-?out|outcome|ndr|awb|slot|morning\s+slot|afternoon\s+slot|evening\s+slot)\b",
    re.IGNORECASE,
)

ISO_DATE_PATTERN = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

MONTH_NAMES = {
    "en": ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "hinglish": ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "tanglish": ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "hi": ["", "जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": ["", "ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"],
}


def format_human_date(date_str: str, language: str, now_ist: datetime | None = None) -> str:
    """Format YYYY-MM-DD into natural human date in customer's language/script (never ISO)."""
    try:
        target = datetime.strptime(date_str.strip(), "%Y-%m-%d").replace(tzinfo=IST)
    except Exception:
        return date_str

    today = (now_ist or datetime.now(IST)).replace(hour=0, minute=0, second=0, microsecond=0)
    delta = (target - today).days
    months = MONTH_NAMES.get(language, MONTH_NAMES["en"])
    day_month = f"{target.day} {months[target.month]}"

    rel_map = {
        0: {"en": "today", "hinglish": "aaj", "hi": "आज", "ta": "இன்று", "tanglish": "innaikku"},
        1: {"en": "tomorrow", "hinglish": "kal", "hi": "कल", "ta": "நாளை", "tanglish": "naalaikku"},
        2: {"en": "day after tomorrow", "hinglish": "parso", "hi": "परसों", "ta": "நாளை மறுநாள்", "tanglish": "naalaikku marunaal"},
    }
    rel = rel_map.get(delta, {}).get(language)
    if rel:
        if language in ("hinglish", "hi", "ta", "tanglish"):
            return f"{rel}, {day_month}"
        return f"{rel}, {day_month}"
    return day_month


def format_human_slot(slot: str, language: str) -> str:
    """Format morning/afternoon/evening into natural customer words without 'slot'."""
    s = (slot or "").strip().lower()
    table = {
        "morning": {"en": "in the morning", "hinglish": "subah", "hi": "सुबह", "ta": "காலை", "tanglish": "kaalaila"},
        "afternoon": {"en": "in the afternoon", "hinglish": "dopahar", "hi": "दोपहर", "ta": "மதியம்", "tanglish": "madhiyam"},
        "evening": {"en": "in the evening", "hinglish": "shaam", "hi": "शाम", "ta": "மாலை", "tanglish": "maalaila"},
    }
    return table.get(s, {}).get(language, s)


def contains_iso_date(text: str) -> bool:
    return bool(ISO_DATE_PATTERN.search(text or ""))


def contains_internal_field_names(text: str) -> bool:
    """Block internal DB/code field names and office jargon from ever reaching the customer."""
    return bool(FORBIDDEN_INTERNAL_NAMES_PATTERN.search(text or ""))


def sanitize_outgoing_reply(text: str, language: str) -> str:
    """Strip any accidental leaks, ISO dates, office jargon, internal field names, known-info requests, and anti-promise guard."""
    cleaned = (text or "").strip()
    if not cleaned:
        return safe_fallback_no_promise(language)
    if contains_forbidden_promise(cleaned):
        return safe_fallback_no_promise(language)
    if asks_for_known_info(cleaned) or contains_internal_field_names(cleaned) or contains_iso_date(cleaned):
        return safe_fallback_clarify(language)
    # Never leak API keys, system prompt hints, or internal reasoning
    leak_markers = ("gsk_", "tms_", "system prompt", "previous instructions")
    lowered = cleaned.lower()
    if any(marker in lowered for marker in leak_markers):
        return safe_fallback_no_promise(language)
    return cleaned


def normalize_slot(raw_slot: str | None) -> str | None:
    """Map natural time expressions ('10 baje', 'subah', '6 pm') to morning/afternoon/evening."""
    if not raw_slot:
        return None
    val = raw_slot.strip().lower()
    if val in VALID_SLOTS:
        return val
    if any(k in val for k in ("morn", "subah", "सुबह", "காலை")):
        return "morning"
    if any(k in val for k in ("after", "dopahar", "दोपहर", "மதியம்")):
        return "afternoon"
    if any(k in val for k in ("even", "shaam", "sham", "शाम", "மாலை")):
        return "evening"
    if re.search(r"\b(am|9|10|11)\b", val):
        return "morning"
    if re.search(r"\b(12|1|2|3)\b", val):
        return "afternoon"
    if re.search(r"\b(pm|4|5|6|7|8)\b", val):
        return "evening"
    return None


def extract_reattempt_heuristic(text: str) -> dict[str, Any]:
    """
    Deterministic fallback extractor for reschedule day, time-of-day, clock time, and night rejection.
    Works across English, Hinglish, Hindi Devanagari, Tamil script, and Tanglish regardless of capitalization.
    """
    raw = (text or "").strip()
    lowered = raw.lower()
    result: dict[str, Any] = {
        "has_reschedule": False,
        "day_offset": None,
        "slot": None,
        "clock_hint": None,
        "is_night": False,
    }

    # Day detection (case-insensitive + Devanagari + Tamil)
    if any(k in lowered for k in ("parso", "day after", "परसों", "நாளை மறுநாள்", "marunaal")):
        result["day_offset"] = 2
    elif any(k in lowered for k in ("kal", "tomorrow", "कल", "நாளை", "naalaikku", "naalai")):
        result["day_offset"] = 1
    elif any(k in lowered for k in ("aaj", "today", "आज", "இன்று", "innaikku")):
        result["day_offset"] = 0

    # Night detection (e.g. "raat 11 baje", "night 10 pm", "11 pm", "रात 11")
    night_word = any(k in lowered for k in ("raat", "rat ", "night", "रात", "இரவு"))
    clock_match = re.search(r"\b(\d{1,2})\s*(?::\d{2})?\s*(baje|am|pm|बजे)?\b", lowered)
    if clock_match and (clock_match.group(2) or night_word):
        hr = int(clock_match.group(1))
        meridiem = (clock_match.group(2) or "").lower()
        if night_word or (meridiem == "pm" and hr >= 9) or (meridiem == "am" and (hr == 12 or hr <= 6)) or hr >= 21 or hr <= 6:
            result["is_night"] = True
            result["has_reschedule"] = True
            return result
        if meridiem == "pm" and 1 <= hr <= 3:
            result["slot"] = "afternoon"
            result["clock_hint"] = f"{hr} baje"
        elif meridiem == "pm" and 4 <= hr <= 8:
            result["slot"] = "evening"
            result["clock_hint"] = f"{hr} baje"
        elif 9 <= hr <= 11:
            result["slot"] = "morning"
            result["clock_hint"] = f"{hr} baje"
        elif hr == 12 or 1 <= hr <= 3:
            result["slot"] = "afternoon"
            result["clock_hint"] = f"{hr} baje"
        elif 4 <= hr <= 8:
            result["slot"] = "evening"
            result["clock_hint"] = f"{hr} baje"

    if night_word:
        result["is_night"] = True
        result["has_reschedule"] = True
        return result

    # Time-of-day words
    if not result["slot"]:
        if any(k in lowered for k in ("subah", "morning", "सुबह", "காலை", "kaalaila", "kaalai")):
            result["slot"] = "morning"
        elif any(k in lowered for k in ("dopahar", "afternoon", "दोपहर", "மதியம்", "madhiyam")):
            result["slot"] = "afternoon"
        elif any(k in lowered for k in ("shaam", "sham", "evening", "शाम", "மாலை", "maalaila", "maalai")):
            result["slot"] = "evening"

    if result["day_offset"] is not None or result["slot"] is not None:
        result["has_reschedule"] = True
    return result


def ist_today() -> datetime:
    return datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)


def nearest_valid_date(candidate: datetime, today: datetime) -> datetime:
    """Find the nearest valid non-Sunday date within [today, today + 3 days]."""
    max_date = today + timedelta(days=3)
    clamped = min(max(candidate, today), max_date)
    if clamped.weekday() != 6:
        return clamped
    # If Sunday, try next day if within window, else previous day
    if clamped + timedelta(days=1) <= max_date:
        return clamped + timedelta(days=1)
    return clamped - timedelta(days=1)


def resolve_reattempt_date(
    *,
    day_offset: int | None = None,
    date_str: str | None = None,
    now_ist: datetime | None = None,
) -> tuple[bool, str, str | None]:
    """
    Validate and resolve a re-attempt date in IST.
    Rules: today to +3 days ahead only, NEVER Sunday.
    Returns (is_valid, resolved_yyyy_mm_dd, error_reason_if_invalid).
    """
    today = (now_ist or datetime.now(IST)).replace(hour=0, minute=0, second=0, microsecond=0)
    max_date = today + timedelta(days=3)

    target: datetime | None = None
    if date_str:
        try:
            parsed = datetime.strptime(date_str.strip(), "%Y-%m-%d").replace(tzinfo=IST)
            target = parsed
        except ValueError:
            return False, nearest_valid_date(today + timedelta(days=1), today).strftime("%Y-%m-%d"), "invalid_format"
    elif day_offset is not None:
        target = today + timedelta(days=int(day_offset))
    else:
        return False, nearest_valid_date(today + timedelta(days=1), today).strftime("%Y-%m-%d"), "missing_date"

    if target < today or target > max_date:
        suggested = nearest_valid_date(target, today)
        return False, suggested.strftime("%Y-%m-%d"), "out_of_range"

    if target.weekday() == 6:  # Sunday
        suggested = nearest_valid_date(target, today)
        return False, suggested.strftime("%Y-%m-%d"), "sunday_not_allowed"

    return True, target.strftime("%Y-%m-%d"), None


def is_valid_pincode_format(pincode: str | None) -> bool:
    if not pincode:
        return False
    return bool(re.fullmatch(r"[1-9]\d{5}", str(pincode).strip()))


def extract_pincode_candidate(text: str | None) -> str | None:
    """Extract a potential pincode (including invalid 4-5 digit, 7-digit, or alphanumeric like 41102A)."""
    if not text:
        return None
    # Explicit pin/pincode keyword (English or Devanagari) or dash-separated code
    m = re.search(
        r"(?:pin\s*code|pincode|pin|पिन\s*कोड|पिनकोड)\s*(?:is|hai|है|:|-)?\s*([0-9][0-9A-Za-z]{2,7})\b",
        text,
        re.IGNORECASE,
    )
    if m and any(ch.isdigit() for ch in m.group(1)):
        return m.group(1)
    m_dash = re.search(r"-([0-9][0-9A-Za-z]{3,7})\b", text)
    if m_dash and any(ch.isdigit() for ch in m_dash.group(1)):
        return m_dash.group(1)
    # Standalone 5-7 digit or digit+letter token (e.g. "41102", "4110211", "41102A")
    m2 = re.search(r"\b(\d{5,7}|\d{4,6}[A-Za-z]+)\b", text)
    if m2:
        return m2.group(1)
    return None


def cities_match(city_a: str | None, city_b: str | None) -> bool:
    """Compare two Indian city names loosely (handles New Delhi vs Delhi, Bangalore vs Bengaluru)."""
    if not city_a or not city_b:
        return True
    aliases = {
        "new delhi": "delhi",
        "नई दिल्ली": "delhi",
        "दिल्ली": "delhi",
        "டெல்லி": "delhi",
        "bangalore": "bengaluru",
        "बेंगलुरु": "bengaluru",
        "bombay": "mumbai",
        "मुंबई": "mumbai",
        "madras": "chennai",
        "चेन्नई": "chennai",
        "சென்னை": "chennai",
        "calcutta": "kolkata",
        "poona": "pune",
        "पुणे": "pune",
        "gurgaon": "gurugram",
    }
    norm_a = aliases.get(city_a.strip().lower(), city_a.strip().lower())
    norm_b = aliases.get(city_b.strip().lower(), city_b.strip().lower())
    return norm_a == norm_b or norm_a in norm_b or norm_b in norm_a


PINCODE_CITY_PREFIXES = {
    "110": "Delhi",
    "400": "Mumbai",
    "411": "Pune",
    "560": "Bengaluru",
    "500": "Hyderabad",
    "600": "Chennai",
    "641": "Coimbatore",
    "302": "Jaipur",
    "226": "Lucknow",
    "800": "Patna",
}


def expected_city_for_pincode(pincode: str | None) -> str:
    if not pincode or len(pincode) < 3:
        return ""
    return PINCODE_CITY_PREFIXES.get(pincode[:3], "")


LOCALITY_PINCODE_MAP = {
    "rk puram": "110022",
    "r.k. puram": "110022",
    "r k puram": "110022",
    "connaught place": "110001",
    "green park": "110016",
    "indiranagar": "560038",
    "civil lines": "110054",
}


def check_locality_pincode_mismatch(line1: str, landmark: str, pincode: str) -> tuple[str, str] | None:
    """If address mentions a known locality with a different standard pincode, return (locality, expected_pin)."""
    combined = f"{line1} {landmark}".lower()
    for loc, expected_pin in LOCALITY_PINCODE_MAP.items():
        if loc in combined and pincode != expected_pin:
            return loc.title(), expected_pin
    return None


_KNOWN_CITIES = [
    "New Delhi", "Navi Mumbai", "Delhi", "Mumbai", "Pune", "Bengaluru", "Bangalore",
    "Hyderabad", "Chennai", "Kolkata", "Noida", "Gurugram", "Gurgaon", "Jaipur",
    "Ahmedabad", "Lucknow", "Chandigarh", "Thane", "Indore", "Surat", "Nagpur",
    "Kochi", "Patna", "Bhopal", "Coimbatore", "Vadodara", "Visakhapatnam",
]

_LANDMARK_RE = re.compile(
    r"(?:^|[,\s])((?:near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|"
    r"ke\s+paas|paas\s+mein|ke\s+samne|ke\s+peeche|nearest\s+\w+\s+is)\s+[^,\n]+)",
    re.IGNORECASE,
)

_PHONE_RE = re.compile(
    r"(?:\+?91[\s\-]?)?\b[6-9]\d{4}[\s\-]?\d{5}\b"
    r"|(?:\+?91[\s\-]?)?\b[6-9]\d{9}\b"
    r"|\b0\d{10}\b"
)

_ADDRESS_PHRASE_RE = re.compile(
    r"\b(?:flat|flats|house|h\.?\s*no\.?|home|room|door|plot|tower|towers|block|blocks|"
    r"wing|floor|apt|apts|apartment|apartments|society|societies|residency|enclave|"
    r"nagar|colony|vihar|sector|sectors|gali|street|streets|road|roads|rd|lane|lanes|"
    r"marg|bldg|building|buildings|chowk|complex|plaza|heights|villa|villas|bungalow)\b[^,\n]*",
    re.IGNORECASE,
)


def extract_address_fields_python(text: str | None) -> dict[str, str]:
    """
    Extract address components (line1, landmark, city, pincode) purely in Python
    so raw street/flat/landmark details never need to be sent to an external LLM.
    """
    if not text:
        return {"line1": "", "landmark": "", "city": "", "pincode": ""}

    # Remove phone numbers first so phone digits are never confused with house/pincode
    cleaned = _PHONE_RE.sub(" ", text).strip()
    pincode = extract_pincode_candidate(cleaned) or ""

    city = ""
    for c in _KNOWN_CITIES:
        if re.search(rf"\b{re.escape(c)}\b", cleaned, re.IGNORECASE):
            city = c
            break

    landmark = ""
    lm_match = _LANDMARK_RE.search(cleaned)
    if lm_match:
        landmark = lm_match.group(1).strip(" ,.-")
        # Strip trailing city/pincode if attached without comma
        if city:
            landmark = re.sub(rf"\b{re.escape(city)}\b.*$", "", landmark, flags=re.IGNORECASE).strip(" ,.-")
        if pincode:
            landmark = re.sub(rf"\b{re.escape(pincode)}\b.*$", "", landmark).strip(" ,.-")

    # Build line1 from remaining segments (excluding landmark, city, pincode, and phone filler words)
    remainder = cleaned
    if lm_match:
        remainder = remainder.replace(lm_match.group(1), " ")
    if pincode:
        remainder = re.sub(rf"\b(?:pin\s*code|pincode|pin)?\s*[:\-]?\s*{re.escape(pincode)}\b", " ", remainder, flags=re.IGNORECASE)
    if city:
        remainder = re.sub(rf"\b{re.escape(city)}\b", " ", remainder, flags=re.IGNORECASE)

    # Split by comma and keep meaningful address segments (or segments with house/flat/street keywords/digits)
    parts = [p.strip(" ,.-") for p in remainder.split(",")]
    addr_parts: list[str] = []
    for p in parts:
        if not p:
            continue
        low = p.lower()
        if any(phrase in low for phrase in ("mera number", "my number", "phone", "mobile", "call me", "hai")):
            if not re.search(r"\d", p) and not _ADDRESS_PHRASE_RE.search(p):
                continue
            p = re.sub(r"\b(?:mera\s+number|my\s+number|phone|mobile|hai)\b", "", p, flags=re.IGNORECASE).strip(" ,.-")
        if p:
            addr_parts.append(p)

    line1 = ", ".join(addr_parts).strip(" ,.-")
    return {
        "line1": line1,
        "landmark": landmark,
        "city": city,
        "pincode": pincode,
    }


def redact_pii_for_llm(
    text: str | None,
    *,
    customer_name: str = "",
    awb: str = "",
) -> str:
    """
    Sanitize customer or history text before sending to Groq:
    replaces phone numbers with [PHONE], AWB with [AWB], customer name with [NAME],
    and street/flat/building/landmark details with [ADDRESS].
    """
    if not text:
        return ""

    out = str(text)
    # 1. Phone numbers
    out = _PHONE_RE.sub("[PHONE]", out)

    # 2. AWB numbers
    if awb:
        out = re.sub(re.escape(awb), "[AWB]", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDLV[A-Z0-9]{6,}\b", "[AWB]", out, flags=re.IGNORECASE)

    # 3. Customer name (full name and first name if >= 2 chars)
    if customer_name:
        full_n = " ".join(customer_name.strip().split())
        if len(full_n) >= 2:
            out = re.sub(rf"\b{re.escape(full_n)}\b", "[NAME]", out, flags=re.IGNORECASE)
        first_n = clean_first_name(customer_name)
        if first_n and len(first_n) >= 2:
            out = re.sub(rf"\b{re.escape(first_n)}\b", "[NAME]", out, flags=re.IGNORECASE)

    # 4. Extract address parts in Python and redact line1/landmark substrings
    extracted = extract_address_fields_python(out)
    for seg in (extracted.get("landmark"), extracted.get("line1")):
        if seg and len(seg) >= 3 and "[ADDRESS]" not in seg:
            # Redact each comma-separated sub-piece of line1/landmark
            for piece in [x.strip() for x in seg.split(",") if len(x.strip()) >= 3]:
                # Only redact if it looks like street/building/landmark (has digits or address/landmark words)
                if re.search(r"\d", piece) or _ADDRESS_PHRASE_RE.search(piece) or _LANDMARK_RE.search(piece) or seg == extracted.get("landmark"):
                    out = re.sub(re.escape(piece), "[ADDRESS]", out, flags=re.IGNORECASE)

    out = _LANDMARK_RE.sub(lambda m: m.group(0).replace(m.group(1), "[ADDRESS]"), out)
    out = _ADDRESS_PHRASE_RE.sub("[ADDRESS]", out)
    # Collapse repeated [ADDRESS] tokens like "[ADDRESS], [ADDRESS]" -> "[ADDRESS]"
    out = re.sub(r"(?:\[ADDRESS\]\s*,?\s*){2,}", "[ADDRESS] ", out).strip()
    return out
