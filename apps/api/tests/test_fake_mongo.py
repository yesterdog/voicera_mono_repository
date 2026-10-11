"""The test double must itself behave like Mongo, or the service tests prove nothing."""
import pytest

from tests.fake_mongo import FakeDatabase


def col():
    db = FakeDatabase()
    c = db["C"]
    for i, (org, who, t) in enumerate([("o1", "a", "2026-10-01"), ("o1", "b", "2026-10-03"),
                                       ("o2", "a", "2026-10-02"), ("o1", "a", "2026-10-05")]):
        c.insert_one({"n": i, "org": org, "who": who, "t": t, "heavy": [1, 2, 3]})
    return c


def test_equality_range_in_and_ne():
    c = col()
    assert c.count_documents({"org": "o1"}) == 3
    assert c.count_documents({"org": "o1", "t": {"$gte": "2026-10-03", "$lte": "2026-10-05"}}) == 2
    assert c.count_documents({"who": {"$in": ["a"]}}) == 3
    assert c.count_documents({"who": {"$ne": "a"}}) == 1
    assert c.count_documents({"t": {"$gt": "2026-10-03"}}) == 1


def test_sort_skip_limit_projection_and_isolation():
    c = col()
    rows = list(c.find({"org": "o1"}, {"heavy": 0}).sort([("t", -1)]).skip(1).limit(1))
    assert [r["n"] for r in rows] == [1] and "heavy" not in rows[0]
    rows[0]["who"] = "mutated"
    assert c.find_one({"n": 1})["who"] == "b"          # returned docs are copies


def test_update_delete_distinct():
    c = col()
    assert c.update_one({"n": 0}, {"$set": {"who": "z"}}).matched_count == 1
    assert c.update_one({"n": 99}, {"$set": {"who": "z"}}).matched_count == 0
    assert sorted(c.distinct("who", {"org": "o1"})) == ["b", "z", "a"] or set(c.distinct("who", {"org": "o1"})) == {"a", "b", "z"}
    assert c.delete_one({"n": 2}).deleted_count == 1 and c.delete_one({"n": 2}).deleted_count == 0


def test_unsupported_operator_fails_loudly():
    with pytest.raises(NotImplementedError):
        col().count_documents({"t": {"$regex": "x"}})
