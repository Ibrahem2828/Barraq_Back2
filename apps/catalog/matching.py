"""Normalisation and matching of a project name against the curriculum.

A student who names a project "الفيزيولوجيا" (or "Physiology", "فسيولوجيا")
should be offered the Damascus University subject of that name. Matching is
deliberately conservative: a wrong suggestion is worse than none.
"""

from __future__ import annotations

import re
import unicodedata

_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_NON_WORD = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)

_STOP_WORDS = {
    "مادة",
    "المادة",
    "مقرر",
    "المقرر",
    "كتاب",
    "الكتاب",
    "كورس",
    "دورة",
    "فصل",
    "الفصل",
    "جزء",
    "الجزء",
    "project",
    "course",
    "subject",
    "book",
    "part",
    "the",
    "of",
    "and",
    "for",
    "my",
}

_AR_FOLD = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ؤ": "و",
        "ة": "ه",
    }
)


def _fold_word(word: str) -> str:
    if len(word) > 3 and word.startswith("ال"):
        word = word[2:]
    return word


def normalize_title(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = _DIACRITICS.sub("", text)
    text = text.translate(_AR_FOLD).casefold()
    text = text.replace("ة", "ه")
    words = [_fold_word(word) for word in _NON_WORD.split(text) if word]
    words = [word for word in words if word and word not in _STOP_WORDS]
    return " ".join(words)


def _tokens(value: str | None) -> set[str]:
    return {token for token in normalize_title(value).split() if len(token) >= 2}


def _score(query: str, candidates: list[str]) -> int:
    """0 when unrelated; 100 exact; 80 containment; 55-75 token overlap."""
    if not query:
        return 0
    best = 0
    query_tokens = _tokens(query)
    for candidate in candidates:
        norm = normalize_title(candidate)
        if not norm:
            continue
        if norm == query:
            return 100
        if len(norm) >= 3 and (norm in query or query in norm):
            best = max(best, 80)
            continue
        candidate_tokens = _tokens(candidate)
        if not query_tokens or not candidate_tokens:
            continue
        overlap = len(query_tokens & candidate_tokens)
        if overlap:
            ratio = overlap / min(len(query_tokens), len(candidate_tokens))
            if overlap >= 1 and ratio >= 0.6:
                best = max(best, int(55 + 20 * ratio))
    return best


def match_subject(title: str, subjects) -> tuple[object | None, int]:
    """Return the best matching subject (from ``subjects``) and its score."""
    best_subject = None
    best_score = 0
    for subject in subjects:
        names = [subject.name_ar, subject.name_en, *(subject.aliases or [])]
        score = _score(title, [name for name in names if isinstance(name, str)])
        if score > best_score:
            best_subject = subject
            best_score = score
    if best_score < 60:
        return None, best_score
    return best_subject, best_score
