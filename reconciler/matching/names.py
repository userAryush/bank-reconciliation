import re

from rapidfuzz import fuzz


LEGAL_FORM_PATTERN = re.compile(
    r"\b(?:gmbh|ag|ug|kg|ohg|mbh|co|e\.k\.|ek)\b",
    re.IGNORECASE,
)
PUNCTUATION_PATTERN = re.compile(r"[^a-z0-9\s]+")


def normalize_name(name: str) -> str:
    if not isinstance(name, str):
        return ""

    normalized = name.casefold()
    normalized = normalized.replace("ä", "ae").replace("ö", "oe")
    normalized = normalized.replace("ü", "ue").replace("ß", "ss")
    normalized = re.sub(r"\bu\.\s*", "und ", normalized)
    normalized = re.sub(r"\bu\b", "und", normalized)
    normalized = normalized.replace("&", " und ")
    normalized = normalized.replace("e.k.", " ek ")
    normalized = PUNCTUATION_PATTERN.sub(" ", normalized)
    normalized = LEGAL_FORM_PATTERN.sub(" ", normalized)
    return " ".join(normalized.split())


def name_similarity(a: str, b: str) -> float:
    normalized_a = normalize_name(a)
    normalized_b = normalize_name(b)
    if not normalized_a or not normalized_b:
        return 0.0
    return fuzz.token_sort_ratio(normalized_a, normalized_b) / 100.0
