"""Acquisition source tracking in db.py (first touch, breakdown)."""
import pytest

import db


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db.init_db()
    yield


def _register(chat_id, lang="en"):
    db.save_user(chat_id, lang=lang)


def test_source_is_first_touch_only(tmp_db):
    _register(1)
    db.set_user_source(1, "landing_hero")
    db.set_user_source(1, "direct")
    assert db.get_source_breakdown("2000-01-01 00:00:00") == [("landing_hero", 1)]


def test_breakdown_groups_and_marks_legacy_unknown(tmp_db):
    for cid, src in [(1, "landing_hero"), (2, "landing_hero"), (3, "direct")]:
        _register(cid)
        db.set_user_source(cid, src)
    _register(4)  # pre-tracking user, no source
    assert db.get_source_breakdown("2000-01-01 00:00:00") == [
        ("landing_hero", 2), ("direct", 1), ("unknown", 1),
    ]


def test_breakdown_respects_since(tmp_db):
    _register(1)
    db.set_user_source(1, "direct")
    assert db.get_source_breakdown("2999-01-01 00:00:00") == []
