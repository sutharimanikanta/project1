import hashlib
import json
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher

from pydantic import BaseModel


PERSONAL_QUESTION_PATTERN = re.compile(
    r"\b(full name|first name|last name|email|phone|mobile|github|linkedin|"
    r"contact number|address|date of birth|dob)\b",
    re.IGNORECASE,
)


class RememberedAnswer(BaseModel):
    memory_id: str
    question: str
    normalized_question: str
    answer: str
    context: str
    company: str | None = None
    role: str | None = None
    profile_fingerprint: str
    created_at: datetime
    updated_at: datetime
    profile_changed: bool = False
    similarity: float = 1.0


def normalize_question(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def memory_id_for(question: str, context: str) -> str:
    payload = f"{normalize_question(question)}\0{context.strip().casefold()}"
    return "memory_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def profile_fingerprint(profile: dict) -> str:
    payload = json.dumps(profile, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_personal_question(question: str) -> bool:
    return bool(PERSONAL_QUESTION_PATTERN.search(question))


def question_similarity(left: str, right: str) -> float:
    normalized_left = normalize_question(left)
    normalized_right = normalize_question(right)
    if normalized_left == normalized_right:
        return 1.0
    left_tokens = set(normalized_left.split())
    right_tokens = set(normalized_right.split())
    if not left_tokens or not right_tokens:
        return 0.0
    jaccard = len(left_tokens & right_tokens) / len(left_tokens | right_tokens)
    sequence = SequenceMatcher(None, normalized_left, normalized_right).ratio()
    return max(jaccard, sequence)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
