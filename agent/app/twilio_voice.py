"""
Twilio Voice (TwiML) helpers for outbound NDR rescue calls.
Reuses existing agent pipeline; handles only TwiML formatting, Polly voice
selection, speech sanitization, and spoken-digit pincode normalization.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings
from app.validators import clean_brand_name, clean_first_name

logger = logging.getLogger("agent.voice")

SPEECH_HINTS = (
    "delivery, kal, parso, subah, dopahar, shaam, address, pincode, "
    "cancel, Sunday, ravivar, prepaid, online, payment, stop, haan, nahi, "
    "ji, house, flat, near, landmark, डिलीवरी, कल, परसों, सुबह, दोपहर, शाम, पता, पिनकोड, रद्द"
)

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_AWB_RE = re.compile(r"\bDLV[A-Z0-9]{4,}\b", re.IGNORECASE)
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u27BF"
    "]+",
    flags=re.UNICODE,
)

_SPOKEN_DIGIT_MAP = {
    "0": "0", "zero": "0", "शून्य": "0", "सुन्न": "0", "सिफर": "0", "shunya": "0",
    "1": "1", "one": "1", "एक": "1", "ek": "1",
    "2": "2", "two": "2", "दो": "2", "do": "2",
    "3": "3", "three": "3", "तीन": "3", "teen": "3",
    "4": "4", "four": "4", "चार": "4", "chaar": "4", "char": "4",
    "5": "5", "five": "5", "पांच": "5", "पाँच": "5", "paanch": "5", "panch": "5",
    "6": "6", "six": "6", "छह": "6", "छे": "6", "chhah": "6", "chhe": "6", "che": "6",
    "7": "7", "seven": "7", "सात": "7", "saat": "7", "sat": "7",
    "8": "8", "eight": "8", "आठ": "8", "aath": "8", "ath": "8",
    "9": "9", "nine": "9", "नौ": "9", "nau": "9", "no": "9",
}


def select_polly_voice(text: str) -> tuple[str, str]:
    """Select Amazon Polly voice and language tag by reply script."""
    if _DEVANAGARI_RE.search(text or ""):
        return "Polly.Aditi", "hi-IN"
    if _TAMIL_RE.search(text or ""):
        return "Polly.Pallavi", "ta-IN"
    return "Polly.Kajal", "en-IN"


def sanitize_for_speech(text: str, max_len: int = 340) -> str:
    """Strip markdown, URLs, AWB-heavy text, and emojis; keep spoken reply short."""
    cleaned = (text or "").strip()
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _AWB_RE.sub("aapka order", cleaned)
    cleaned = _EMOJI_RE.sub("", cleaned)
    cleaned = re.sub(r"[*_`#~|]+", "", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cut = cleaned[:max_len]
        last_punct = max(cut.rfind("।"), cut.rfind("."), cut.rfind("?"), cut.rfind("!"))
        if last_punct > 80:
            cleaned = cut[: last_punct + 1].strip()
        else:
            cleaned = cut.rsplit(" ", 1)[0].strip()
    return cleaned


def normalize_spoken_pincode_digits(text: str) -> str:
    """Convert 6 consecutive spoken Hindi/English digit words into a 6-digit pincode."""
    if not text:
        return text
    tokens = text.split()
    out: list[str] = []
    i = 0
    while i < len(tokens):
        matched_digits: list[str] = []
        j = i
        while j < len(tokens) and len(matched_digits) < 6:
            tok = re.sub(r"[,.;:!?।]+$", "", tokens[j]).lower()
            if tok in _SPOKEN_DIGIT_MAP:
                matched_digits.append(_SPOKEN_DIGIT_MAP[tok])
                j += 1
            else:
                break
        if len(matched_digits) == 6:
            # Ensure it starts with 1-9 like a valid Indian pincode
            pin = "".join(matched_digits)
            if pin[0] != "0":
                out.append(pin)
                i = j
                continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


_REASON_HINDI = {
    "ADDRESS_ISSUE": "पते में थोड़ी दिक्कत की वजह से",
    "CUSTOMER_NOT_REACHABLE": "संपर्क न हो पाने की वजह से",
    "COD_NOT_READY": "कैश ऑन डिलीवरी की वजह से",
    "FUTURE_DELIVERY_REQUESTED": "आपके कहे समय के अनुसार",
}


def build_greeting_text(customer_name: str | None, brand: str | None, reason_code: str | None = None) -> str:
    """Build short Hindi greeting for outbound call Gather prompt."""
    first = clean_first_name(customer_name)
    brand_clean = clean_brand_name(brand)
    greet = f"नमस्ते {first}" if first else "नमस्ते"
    order_part = f"आपका {brand_clean} ऑर्डर" if brand_clean else "आपका ऑर्डर"
    reason_txt = _REASON_HINDI.get(reason_code or "", "")
    reason_part = f" {reason_txt}" if reason_txt else ""
    return (
        f"{greet}, मैं डेलीवरी टीम से बोल रही हूँ। आज{reason_part} {order_part} डिलीवर नहीं हो पाया। "
        "आप डिलीवरी दोबारा कब करवाना चाहते हैं, या पते में कोई बदलाव है?"
    )


def build_gather_xml(
    say_text: str,
    action_url: str,
    *,
    voice: str = "",
    language: str = "hi-IN",
    redirect_url: str | None = None,
) -> str:
    """Render minimal, spec-compliant TwiML <Response> with <Gather>."""
    escaped_action = html.escape(action_url, quote=True)
    escaped_say = html.escape(say_text)
    voice_attr = f' voice="{voice}"' if voice else ""
    redirect_line = (
        f'  <Redirect method="POST">{html.escape(redirect_url, quote=True)}</Redirect>\n'
        if redirect_url
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Gather input="speech" language="hi-IN" speechTimeout="auto" timeout="8" '
        f'actionOnEmptyResult="true" method="POST" action="{escaped_action}">\n'
        f'    <Say{voice_attr} language="{language}">{escaped_say}</Say>\n'
        "  </Gather>\n"
        f"{redirect_line}"
        "</Response>"
    )


def build_say_hangup_xml(
    say_text: str,
    *,
    voice: str = "",
    language: str = "hi-IN",
) -> str:
    """Render TwiML <Response> with <Say> followed by <Hangup/>."""
    escaped_say = html.escape(say_text)
    voice_attr = f' voice="{voice}"' if voice else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Say{voice_attr} language="{language}">{escaped_say}</Say>\n'
        "  <Hangup/>\n"
        "</Response>"
    )


def build_say_redirect_xml(
    say_text: str,
    redirect_url: str,
    *,
    method: str = "GET",
    voice: str = "",
    language: str = "hi-IN",
) -> str:
    """Render TwiML <Response> with <Say> followed by <Redirect>."""
    escaped_say = html.escape(say_text)
    escaped_url = html.escape(redirect_url, quote=True)
    voice_attr = f' voice="{voice}"' if voice else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f'  <Say{voice_attr} language="{language}">{escaped_say}</Say>\n'
        f'  <Redirect method="{method}">{escaped_url}</Redirect>\n'
        "</Response>"
    )


_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def normalize_e164_phone(raw: str | None) -> str:
    """Normalize raw phone string into E.164 format (+91... for 10-digit Indian numbers), or '' if invalid/masked."""
    if not raw:
        return ""
    cleaned = re.sub(r"[\s\-()]+", "", str(raw).strip())
    if "*" in cleaned:
        return ""
    if _E164_RE.match(cleaned):
        return cleaned
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+{digits}"
    return ""


def is_twilio_configured() -> bool:
    return bool(
        (settings.twilio_account_sid or "").strip()
        and (settings.twilio_auth_token or "").strip()
        and (settings.twilio_from_number or "").strip()
        and (settings.public_base_url or "").strip()
    )


async def place_twilio_outbound_call(
    *,
    awb: str,
    to_phone: str,
    transport: Any = None,
) -> dict[str, Any]:
    """Place an outbound Twilio voice call pointing to /twilio/voice?awb=<AWB>."""
    if not is_twilio_configured():
        return {"configured": False, "call_sid": "", "status": "not_configured"}

    sid = settings.twilio_account_sid.strip()
    token = settings.twilio_auth_token.strip()
    from_number = settings.twilio_from_number.strip()
    base_url = settings.public_base_url.strip().rstrip("/")

    voice_url = f"{base_url}/twilio/voice?awb={quote(awb, safe='')}"
    status_url = f"{base_url}/twilio/voice/status"
    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{quote(sid, safe='')}/Calls.json"

    form_data = [
        ("To", to_phone),
        ("From", from_number),
        ("Url", voice_url),
        ("Method", "POST"),
        ("StatusCallback", status_url),
        ("StatusCallbackMethod", "POST"),
        ("StatusCallbackEvent", "initiated"),
        ("StatusCallbackEvent", "ringing"),
        ("StatusCallbackEvent", "answered"),
        ("StatusCallbackEvent", "completed"),
    ]

    from urllib.parse import urlencode

    encoded_body = urlencode(form_data)

    async with httpx.AsyncClient(timeout=15.0, transport=transport) as client:
        resp = await client.post(
            endpoint,
            content=encoded_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            auth=(sid, token),
        )
        resp.raise_for_status()
        payload = resp.json()

    return {
        "configured": True,
        "call_sid": str(payload.get("sid") or ""),
        "status": str(payload.get("status") or "initiated"),
    }
