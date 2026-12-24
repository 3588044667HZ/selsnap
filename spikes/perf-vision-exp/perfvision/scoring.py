from __future__ import annotations

import re
import unicodedata
from typing import Any

from .questions import Question

_ANSWER_RE = re.compile(r"ANSWER\s*\**\s*[:：]", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([tneli]\d+)(?![A-Za-z0-9])", re.IGNORECASE)


def _clean_markdown(text: str) -> str:
    cleaned = text.replace("**", "").replace("__", "").replace("`", "")
    return cleaned.strip()


def parse_answer_line(text: str) -> str:
    raw = text or ""
    matches = list(_ANSWER_RE.finditer(raw))
    if matches:
        remainder = raw[matches[-1].end() :]
        for line in remainder.splitlines():
            cleaned = _clean_markdown(line)
            if cleaned:
                return cleaned
        return ""
    for line in reversed(raw.splitlines()):
        cleaned = _clean_markdown(line)
        if cleaned:
            return cleaned
    return ""


def _extract_number(line: str) -> float | None:
    normalized = unicodedata.normalize("NFKC", line)
    match = _NUMBER_RE.search(normalized)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _extract_tokens(line: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", line)
    return [token.lower() for token in _TOKEN_RE.findall(normalized)]


def _normalize_text(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value)).lower()
    return re.sub(r"[^\w]|_", "", normalized)


def score(question: Question, raw_text: str) -> tuple[bool, Any]:
    line = parse_answer_line(raw_text)
    if not line:
        return False, None

    if question.answer_type == "number":
        try:
            expected = float(question.expected)
        except (TypeError, ValueError):
            return False, None
        parsed = _extract_number(line)
        if parsed is None:
            return False, None
        tolerance = question.tolerance if question.tolerance > 0 else 1e-9
        return abs(parsed - expected) <= tolerance + 1e-12, parsed

    if question.answer_type == "token":
        tokens = _extract_tokens(line)
        if not tokens:
            return False, None
        parsed = tokens[0]
        return parsed == str(question.expected).strip().lower(), parsed

    if question.answer_type == "tokens":
        tokens = _extract_tokens(line)
        if not tokens:
            return False, None
        expected_list = (
            [str(item).strip().lower() for item in question.expected]
            if isinstance(question.expected, (list, tuple))
            else [str(question.expected).strip().lower()]
        )
        return tokens == expected_list, tokens

    if question.answer_type == "text":
        candidate = _normalize_text(line)
        if not candidate:
            return False, None
        targets = [question.expected, *question.aliases]
        normalized_targets = [
            norm for norm in (_normalize_text(target) for target in targets) if norm
        ]
        for target in normalized_targets:
            if candidate == target or target in candidate or candidate in target:
                return True, candidate
        return False, candidate

    return False, None
