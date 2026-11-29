"""Usage analytics in db.py: registration, onboarding, activity, funnel."""
import sqlite3

import pytest

import db

ALL_TIME = "2000-01-01 00:00:00"


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db.init_db()
    yield


def _sql(query, *args):
    conn = sqlite3.connect("users.db")
    conn.execute(query, args)
    conn.commit()
    conn.close()


def test_registered_at_set_on_insert_only(tmp_db):
    db.save_user(1)
    _sql("UPDATE users SET registered_at = '2020-01-01 00:00:00' WHERE chat_id = 1")
    db.save_user(1, first_name="A")
    assert db.get_new_user_funnel(ALL_TIME)["new"] == 1
    assert db.get_new_user_funnel("2021-01-01 00:00:00")["new"] == 0


def test_legacy_user_without_registered_at_never_becomes_new(tmp_db):
    db.save_user(1)
    _sql("UPDATE users SET registered_at = NULL WHERE chat_id = 1")
    db.save_user(1, first_name="A")
    assert db.get_new_user_funnel(ALL_TIME)["new"] == 0


def test_new_user_is_not_onboarded_until_language_pick(tmp_db):
    db.save_user(1)
    assert db.is_onboarded(1) is False
    db.save_user(1, lang="uk", onboarded=1)
    assert db.is_onboarded(1) is True


def test_existing_users_marked_onboarded_by_migration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    conn = sqlite3.connect("users.db")
    conn.execute("CREATE TABLE users (chat_id INTEGER PRIMARY KEY, lang TEXT DEFAULT 'ru', "
                 "calendar_token TEXT, first_task_done INTEGER DEFAULT 0, calendar_connected INTEGER DEFAULT 0)")
    conn.execute("INSERT INTO users (chat_id) VALUES (7)")
    conn.commit()
    conn.close()
    db.init_db()
    assert db.is_onboarded(7) is True
    db.init_db()  # second run must not touch new users
    db.save_user(8)
    db.init_db()
    assert db.is_onboarded(8) is False


def test_activity_counts_distinct_users_once_per_day(tmp_db):
    db.save_user(1)
    db.save_user(2)
    db.record_activity(1, "2026-11-28")
    db.record_activity(1, "2026-11-28")
    db.record_activity(1, "2026-11-29")
    db.record_activity(2, "2026-11-29")
    assert db.count_active_users("2026-11-29") == 2
    assert db.count_active_users("2026-11-28") == 2
    assert db.active_users_by_period("2026-11-01", monthly=False) == {
        "2026-11-28": 1, "2026-11-29": 2,
    }
    assert db.active_users_by_period("2026-11-01", monthly=True) == {"2026-11": 2}


def test_owner_excluded(tmp_db):
    db.save_user(1)
    db.save_user(99)
    db.record_activity(99, "2026-11-29")
    assert db.count_active_users("2026-11-29", exclude_id=99) == 0
    assert db.get_new_user_funnel(ALL_TIME, exclude_id=99)["new"] == 1
    assert db.get_usage_totals(ALL_TIME, exclude_id=99)["total_users"] == 1


def test_funnel(tmp_db):
    for cid in (1, 2, 3):
        db.save_user(cid)
    db.save_task_to_db(1, {"title": "x", "quadrant": "Q1"})
    db.save_task_to_db(2, {"title": "y", "quadrant": "Q1"})
    db.record_activity(1, "2026-11-28")
    db.record_activity(1, "2026-11-29")
    db.record_activity(3, "2026-11-29")
    assert db.get_new_user_funnel(ALL_TIME) == {"new": 3, "activated": 2, "returned": 1}


def test_activity_backfilled_from_old_events(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    conn = sqlite3.connect("users.db")
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, chat_id INTEGER, event_type TEXT, created_at TEXT)")
    conn.execute("INSERT INTO events (chat_id, event_type, created_at) VALUES (5, 'text_task', '2026-11-20 23:30:00')")
    conn.commit()
    conn.close()
    db.init_db()
    # 23:30 UTC is already the next day in Kyiv
    assert db.active_users_by_period("2026-11-01", monthly=False) == {"2026-11-21": 1}
