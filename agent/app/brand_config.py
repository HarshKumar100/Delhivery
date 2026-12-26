from typing import Any

DEFAULT_BRAND_CONFIG: dict[str, Any] = {
    "tone": "warm_polite",
    "tone_instruction": "Keep replies warm, polite, and concise.",
    "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
    "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
}

BRAND_CONFIGS: dict[str, dict[str, Any]] = {
    "bewakoof": {
        "tone": "friendly_casual",
        "tone_instruction": "Use a friendly, upbeat D2C tone while staying respectful.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
    "boat": {
        "tone": "friendly_crisp",
        "tone_instruction": "Keep replies crisp, energetic, and solution-focused.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
    "mamaearth": {
        "tone": "warm_caring",
        "tone_instruction": "Use a gentle, caring, and reassuring tone.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
    "plum": {
        "tone": "warm_polite",
        "tone_instruction": "Use a polite, helpful, and calm tone.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
    "snitch": {
        "tone": "modern_concise",
        "tone_instruction": "Keep replies modern, polite, and to the point.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
    "wakefit": {
        "tone": "warm_polite",
        "tone_instruction": "Use a polite, reassuring tone suitable for home-delivery orders.",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "languages": ["en", "hinglish", "hi", "ta", "tanglish"],
    },
}


def get_brand_config(brand: str | None) -> dict[str, Any]:
    """Return per-brand tone, allowed actions, and supported languages."""
    if not brand:
        return dict(DEFAULT_BRAND_CONFIG)
    key = brand.strip().lower()
    cfg = BRAND_CONFIGS.get(key)
    return dict(cfg) if cfg else dict(DEFAULT_BRAND_CONFIG)
