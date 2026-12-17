"""The question script every caller speaks: ``.txt`` (one per line), ``.csv`` or ``.json``."""
from __future__ import annotations

import csv
import hashlib
import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from apps.simulator import languages


class ScriptError(ValueError):
    """The question script is unreadable or has a bad line; the message names the line."""


@dataclass(frozen=True)
class Question:
    index: int       # position in the script (0-based), stable across shuffles
    text: str
    language: str

    def key(self) -> str:
        return hashlib.sha1(f"{self.language}\0{self.text}".encode("utf-8")).hexdigest()[:16]


def _check_language(code: str, where: str) -> str:
    try:
        return languages.get(code).code
    except languages.UnknownLanguage:
        raise ScriptError(f"{where}: unsupported language {code!r} (use one of {', '.join(languages.codes())})") from None


def _clean(text: object, where: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ScriptError(f"{where}: the question is empty")
    return " ".join(text.split())


def load_script(path: str, default_language: str = "hi", *, limit: Optional[int] = None,
                shuffle_seed: Optional[int] = None) -> List[Question]:
    """Read the script. ``limit`` keeps the first N (after the optional seeded shuffle)."""
    p = Path(path)
    default_language = _check_language(default_language, "language")
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ScriptError(f"cannot read {path}: {e}") from e
    suffix = p.suffix.lower()
    rows: List[tuple] = []   # (text, language)
    if suffix == ".json":
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise ScriptError(f"{path}: not valid JSON: {e}") from e
        if not isinstance(data, list):
            raise ScriptError(f"{path}: expected a JSON list of questions")
        for i, item in enumerate(data, 1):
            where = f"{p.name} item {i}"
            if isinstance(item, str):
                rows.append((_clean(item, where), default_language))
            elif isinstance(item, dict):
                lang = _check_language(item.get("language") or default_language, where)
                rows.append((_clean(item.get("question"), where), lang))
            else:
                raise ScriptError(f"{where}: expected a string or an object with 'question'")
    elif suffix == ".csv":
        reader = csv.reader(raw.splitlines())
        for n, row in enumerate(reader, 1):
            if not row or not any(c.strip() for c in row):
                continue
            if n == 1 and row[0].strip().lower() == "question":
                continue   # header
            where = f"{p.name} line {n}"
            lang = _check_language(row[1].strip(), where) if len(row) > 1 and row[1].strip() else default_language
            rows.append((_clean(row[0], where), lang))
    else:   # .txt and anything else: one question per line
        for n, line in enumerate(raw.splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            rows.append((_clean(line, f"{p.name} line {n}"), default_language))
    if not rows:
        raise ScriptError(f"{path}: no questions found")
    questions = [Question(i, text, lang) for i, (text, lang) in enumerate(rows)]
    if shuffle_seed is not None:
        random.Random(shuffle_seed).shuffle(questions)
    if limit is not None:
        questions = questions[:limit]
    return questions
