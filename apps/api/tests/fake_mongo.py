"""Tiny in-memory stand-in for the pymongo collection API the services use.

Implements exactly the operators the simulator service relies on, with Mongo
semantics: equality, $gte/$gt/$lte/$lt/$in/$ne, sort/skip/limit, exclusion
projection, distinct, count_documents, update_one($set), delete_one.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any, Iterable


def _matches(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, cond in query.items():
        value = doc.get(key)
        if isinstance(cond, dict) and any(k.startswith("$") for k in cond):
            for op, arg in cond.items():
                if op == "$gte" and not (value is not None and value >= arg):
                    return False
                if op == "$gt" and not (value is not None and value > arg):
                    return False
                if op == "$lte" and not (value is not None and value <= arg):
                    return False
                if op == "$lt" and not (value is not None and value < arg):
                    return False
                if op == "$in" and value not in arg:
                    return False
                if op == "$ne" and value == arg:
                    return False
                if op not in ("$gte", "$gt", "$lte", "$lt", "$in", "$ne"):
                    raise NotImplementedError(f"operator {op} not supported by FakeCollection")
        elif value != cond:
            return False
    return True


class FakeCursor:
    def __init__(self, docs: list[dict[str, Any]], projection: dict[str, int] | None) -> None:
        self._docs = docs
        self._projection = projection

    def sort(self, key_or_list, direction: int | None = None) -> "FakeCursor":
        keys = key_or_list if isinstance(key_or_list, list) else [(key_or_list, direction or 1)]
        for key, d in reversed(keys):
            self._docs.sort(key=lambda doc, k=key: (doc.get(k) is None, doc.get(k)), reverse=d < 0)
        return self

    def skip(self, n: int) -> "FakeCursor":
        self._docs = self._docs[n:]
        return self

    def limit(self, n: int) -> "FakeCursor":
        self._docs = self._docs[:n] if n else self._docs
        return self

    def __iter__(self):
        for doc in self._docs:
            out = copy.deepcopy(doc)
            if self._projection:
                for field, flag in self._projection.items():
                    if flag == 0:
                        out.pop(field, None)
            yield out


class FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict[str, Any]] = []

    def insert_one(self, doc: dict[str, Any]):
        self.docs.append(copy.deepcopy(doc))
        return SimpleNamespace(inserted_id=len(self.docs))

    def find_one(self, query: dict[str, Any], projection: dict[str, int] | None = None):
        for doc in self.docs:
            if _matches(doc, query):
                return next(iter(FakeCursor([doc], projection)))
        return None

    def find(self, query: dict[str, Any] | None = None, projection: dict[str, int] | None = None):
        return FakeCursor([d for d in self.docs if _matches(d, query or {})], projection)

    def count_documents(self, query: dict[str, Any]) -> int:
        return sum(1 for d in self.docs if _matches(d, query))

    def distinct(self, key: str, query: dict[str, Any] | None = None) -> list[Any]:
        seen: list[Any] = []
        for d in self.docs:
            if _matches(d, query or {}) and d.get(key) is not None and d[key] not in seen:
                seen.append(d[key])
        return seen

    def update_one(self, query: dict[str, Any], update: dict[str, Any]):
        for doc in self.docs:
            if _matches(doc, query):
                doc.update(copy.deepcopy(update.get("$set", {})))
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def delete_one(self, query: dict[str, Any]):
        for i, doc in enumerate(self.docs):
            if _matches(doc, query):
                del self.docs[i]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class FakeDatabase(dict):
    """``db["Name"]`` creates collections on demand, like pymongo."""

    def __missing__(self, name: str) -> FakeCollection:
        self[name] = FakeCollection()
        return self[name]
