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


def _registered_hours_ago(chat_id, hours, onboarded=1):
    db.save_user(chat_id, lang="ru", onboarded=onboarded)
    _sql(f"UPDATE users SET registered_at = datetime('now', '-{hours} hours') WHERE chat_id = ?", chat_id)


def _candidate_ids():
    return sorted(r[0] for r in db.get_first_task_nudge_candidates())


def test_nudge_targets_day_old_users_without_tasks(tmp_db):
    _registered_hours_ago(1, 24)            # candidate
    _registered_hours_ago(2, 5)             # too fresh
    _registered_hours_ago(3, 24 * 5)        # too old — don't wake long-gone users
    _registered_hours_ago(4, 24, onboarded=0)  # never picked a language
    _registered_hours_ago(5, 24)
    db.save_task_to_db(5, {"title": "x", "quadrant": "Q1"})  # already has a task
    _registered_hours_ago(6, 24)
    db.save_user(6, reengagement_off=1)     # opted out of nudges
    assert _candidate_ids() == [1]


def test_nudge_sent_only_once(tmp_db):
    _registered_hours_ago(1, 24)
    db.save_user(1, first_task_nudged=1)
    assert _candidate_ids() == []


def test_calendar_imports_are_not_counted_as_own_tasks(tmp_db):
    """Events pulled in from Google Calendar (no quadrant) are not bot tasks."""
    db.save_user(1)
    db.save_user(2)
    db.save_task_to_db(1, {"title": "own", "quadrant": "Q2"})
    db.save_task_to_db(1, {"title": "own synced", "quadrant": "Q1"},
                       synced_to_calendar=1, google_event_id="g1")
    _sql("INSERT INTO tasks (chat_id, title, quadrant, quadrant_name, google_event_id, synced_to_calendar) "
         "VALUES (2, 'meeting', '', '', 'g2', 1)")
    totals = db.get_usage_totals(ALL_TIME)
    assert totals["tasks_total"] == 2
    assert totals["cal_imported"] == 1
    funnel = db.get_new_user_funnel(ALL_TIME)
    assert funnel["activated"] == 1  # user 2 only has an imported meeting
