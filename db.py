"""
db.py — SQLite data layer for Get My Task bot.

All functions here are pure database operations.
No Telegram, no Google, no UI logic.
"""
from __future__ import annotations
import sqlite3
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


# ─── Schema ───────────────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            chat_id INTEGER PRIMARY KEY,
            lang TEXT DEFAULT 'ru',
            calendar_token TEXT,
            first_task_done INTEGER DEFAULT 0,
            calendar_connected INTEGER DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS sent_reminders (
            chat_id INTEGER,
            event_id TEXT,
            remind_at TEXT,
            PRIMARY KEY (chat_id, event_id, remind_at)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            event_type TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            chat_id INTEGER,
            code_verifier TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            title TEXT,
            quadrant TEXT,
            suggested_date TEXT,
            suggested_time TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    for col, definition in [
        ("timezone", "TEXT DEFAULT 'Europe/Moscow'"),
        ("reminder_time", "TEXT DEFAULT '08:00'"),
        ("reminder_enabled", "INTEGER DEFAULT 1"),
        ("reminder_before", "INTEGER DEFAULT 30"),
        ("reminder_minutes", "INTEGER DEFAULT 30"),
        ("pending_task_json", "TEXT DEFAULT NULL"),
        ("last_active", "TEXT DEFAULT NULL"),
        ("ical_token", "TEXT DEFAULT NULL"),
        ("last_reengagement", "TEXT DEFAULT NULL"),
        ("reengagement_count", "INTEGER DEFAULT 0"),
        ("reengagement_off", "INTEGER DEFAULT 0"),
        ("first_name", "TEXT DEFAULT NULL"),
        ("username", "TEXT DEFAULT NULL"),
        ("registered_at", "TEXT DEFAULT NULL"),
        ("source", "TEXT DEFAULT NULL"),
        ("first_task_nudged", "INTEGER DEFAULT 0"),
    ]:
        try:
            c.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
        except sqlite3.OperationalError:
            pass
    # `lang` defaults to 'ru', so it can't tell whether a user actually went
    # through the language picker. `onboarded` can. When the column is first
    # added, everyone already in the table counts as onboarded.
    try:
        c.execute("ALTER TABLE users ADD COLUMN onboarded INTEGER DEFAULT 0")
        c.execute("UPDATE users SET onboarded = 1")
    except sqlite3.OperationalError:
        pass
    for col, definition in [
        ("description", "TEXT DEFAULT ''"),
        ("quadrant_name", "TEXT DEFAULT ''"),
        ("done", "INTEGER DEFAULT 0"),
        ("synced_to_calendar", "INTEGER DEFAULT 0"),
        ("google_event_id", "TEXT DEFAULT NULL"),
        ("task_url", "TEXT DEFAULT NULL"),
        ("goal_id", "INTEGER DEFAULT NULL"),
    ]:
        try:
            c.execute(f"ALTER TABLE tasks ADD COLUMN {col} {definition}")
        except sqlite3.OperationalError:
            pass
    c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_event_id ON tasks(google_event_id)")
    # Remove duplicate tasks
    c.execute("""
        DELETE FROM tasks
        WHERE google_event_id IS NULL
          AND (chat_id || '|' || title || '|' || suggested_date || '|' || COALESCE(suggested_time,'')) IN (
              SELECT chat_id || '|' || title || '|' || suggested_date || '|' || COALESCE(suggested_time,'')
              FROM tasks WHERE google_event_id IS NOT NULL
          )
    """)
    c.execute("""
        DELETE FROM tasks WHERE id NOT IN (
            SELECT MAX(id) FROM tasks
            GROUP BY chat_id, title, suggested_date, COALESCE(suggested_time, '')
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            title TEXT,
            criteria TEXT,
            deadline TEXT,
            quadrant TEXT DEFAULT 'Q2',
            quadrant_name TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS recurring_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            title TEXT,
            google_event_id TEXT,
            rrule TEXT,
            suggested_time TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    try:
        c.execute("ALTER TABLE oauth_states ADD COLUMN code_verifier TEXT")
    except sqlite3.OperationalError:
        pass
    # Experimental: checklists (admin only for now)
    c.execute("""
        CREATE TABLE IF NOT EXISTS checklists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            title TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS checklist_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checklist_id INTEGER,
            text TEXT,
            done INTEGER DEFAULT 0,
            position INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    # One row per user per local (Kyiv) day with any interaction — the basis
    # for DAU/WAU/MAU. On first creation, backfill from what was logged before
    # (task/voice/calendar events and created tasks), shifted to Kyiv time.
    has_activity = c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_activity'"
    ).fetchone()
    c.execute("""
        CREATE TABLE IF NOT EXISTS daily_activity (
            chat_id INTEGER,
            day TEXT,
            PRIMARY KEY (chat_id, day)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_daily_activity_day ON daily_activity(day)")
    if not has_activity:
        c.execute("""
            INSERT OR IGNORE INTO daily_activity (chat_id, day)
            SELECT chat_id, date(created_at, '+2 hours') FROM events
            WHERE chat_id IS NOT NULL AND created_at IS NOT NULL
        """)
        c.execute("""
            INSERT OR IGNORE INTO daily_activity (chat_id, day)
            SELECT chat_id, date(created_at, '+2 hours') FROM tasks
            WHERE chat_id IS NOT NULL AND created_at IS NOT NULL
        """)
    conn.commit()
    conn.close()


# ─── Checklists (experimental) ───────────────────────────────────────────────

def create_checklist(chat_id: int, title: str, items: list[str]) -> int:
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("INSERT INTO checklists (chat_id, title) VALUES (?, ?)", (chat_id, title))
    cid = c.lastrowid
    for i, item_text in enumerate(items):
        c.execute("INSERT INTO checklist_items (checklist_id, text, position) VALUES (?,?,?)",
                  (cid, item_text, i))
    conn.commit()
    conn.close()
    return cid


def get_checklist(checklist_id: int) -> dict | None:
    conn = sqlite3.connect("users.db")
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM checklists WHERE id=?", (checklist_id,)).fetchone()
    if not row:
        conn.close()
        return None
    items = conn.execute(
        "SELECT id, text, done, position FROM checklist_items WHERE checklist_id=? ORDER BY done ASC, position ASC, id ASC",
        (checklist_id,)
    ).fetchall()
    conn.close()
    return {
        "id": row["id"],
        "chat_id": row["chat_id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "items": [dict(i) for i in items],
    }


def list_checklists(chat_id: int) -> list[dict]:
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        """SELECT cl.id, cl.title, cl.created_at,
                  (SELECT COUNT(*) FROM checklist_items WHERE checklist_id=cl.id) AS total,
                  (SELECT COUNT(*) FROM checklist_items WHERE checklist_id=cl.id AND done=1) AS done_count
           FROM checklists cl WHERE cl.chat_id=? ORDER BY cl.id DESC""",
        (chat_id,)
    ).fetchall()
    conn.close()
    return [{"id": r[0], "title": r[1], "created_at": r[2], "total": r[3], "done": r[4]} for r in rows]


def toggle_checklist_item(item_id: int) -> None:
    conn = sqlite3.connect("users.db")
    conn.execute("UPDATE checklist_items SET done = 1 - done WHERE id=?", (item_id,))
    conn.commit()
    conn.close()


def add_checklist_items(checklist_id: int, items: list[str]) -> None:
    conn = sqlite3.connect("users.db")
    cur = conn.execute("SELECT COALESCE(MAX(position), -1) FROM checklist_items WHERE checklist_id=?", (checklist_id,))
    base = cur.fetchone()[0]
    for i, txt in enumerate(items, start=1):
        conn.execute("INSERT INTO checklist_items (checklist_id, text, position) VALUES (?,?,?)",
                     (checklist_id, txt, base + i))
    conn.commit()
    conn.close()


def delete_checklist_item(item_id: int) -> None:
    conn = sqlite3.connect("users.db")
    conn.execute("DELETE FROM checklist_items WHERE id=?", (item_id,))
    conn.commit()
    conn.close()


def delete_checklist(checklist_id: int) -> None:
    conn = sqlite3.connect("users.db")
    conn.execute("DELETE FROM checklist_items WHERE checklist_id=?", (checklist_id,))
    conn.execute("DELETE FROM checklists WHERE id=?", (checklist_id,))
    conn.commit()
    conn.close()


# ─── Users ────────────────────────────────────────────────────────────────────

def log_event(chat_id, event_type):
    conn = sqlite3.connect("users.db")
    conn.execute("INSERT INTO events (chat_id, event_type) VALUES (?, ?)", (chat_id, event_type))
    conn.execute("UPDATE users SET last_active=datetime('now') WHERE chat_id=?", (chat_id,))
    conn.commit()
    conn.close()


def get_user(chat_id):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE chat_id = ?", (chat_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return {
            "chat_id": row[0], "lang": row[1], "calendar_token": row[2],
            "first_task_done": row[3], "calendar_connected": row[4],
            "timezone": row[5] if len(row) > 5 and row[5] else "Europe/Moscow",
            "reminder_time": row[6] if len(row) > 6 and row[6] else "08:00",
            "reminder_enabled": row[7] if len(row) > 7 else 1,
            "reminder_before": row[8] if len(row) > 8 and row[8] is not None else 30,
            "reminder_minutes": row[9] if len(row) > 9 and row[9] is not None else 30,
            "pending_task_json": row[10] if len(row) > 10 else None,
            "last_active": row[11] if len(row) > 11 else None,
            "ical_token": row[12] if len(row) > 12 else None,
            "last_reengagement": row[13] if len(row) > 13 else None,
            "reengagement_count": row[14] if len(row) > 14 else 0,
            "first_name": row[15] if len(row) > 15 else None,
            "username": row[16] if len(row) > 16 else None,
        }
    return None


_ALLOWED_USER_COLS = {
    "lang", "calendar_token", "first_task_done", "calendar_connected",
    "timezone", "reminder_time", "reminder_enabled", "reminder_before",
    "reminder_minutes", "pending_task_json", "last_active", "ical_token",
    "last_reengagement", "reengagement_count", "reengagement_off",
    "first_name", "username", "registered_at", "source", "onboarded",
    "first_task_nudged",
}


def save_user(chat_id, **kwargs):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (chat_id) VALUES (?)", (chat_id,))
    # Stamp registered_at only when the row was just created. Users who
    # predate the column keep NULL instead of looking "new" on their next visit.
    if c.rowcount == 1:
        c.execute(
            "UPDATE users SET registered_at = datetime('now') WHERE chat_id = ?",
            (chat_id,)
        )
    for key, val in kwargs.items():
        if key not in _ALLOWED_USER_COLS:
            logger.warning(f"save_user: ignoring unknown column '{key}'")
            continue
        c.execute(f"UPDATE users SET {key} = ? WHERE chat_id = ?", (val, chat_id))
    conn.commit()
    conn.close()


def set_user_source(chat_id: int, source: str) -> None:
    """Record where a user came from (first touch only — never overwrites)."""
    conn = sqlite3.connect("users.db")
    conn.execute(
        "UPDATE users SET source = ? WHERE chat_id = ? AND source IS NULL",
        (source, chat_id),
    )
    conn.commit()
    conn.close()


def get_source_breakdown(since: str, exclude_id: int = 0) -> list[tuple[str, int]]:
    """New users registered since `since`, grouped by acquisition source.

    Users who joined before source tracking existed show up as 'unknown'.
    """
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        "SELECT COALESCE(source, 'unknown') AS src, COUNT(*) FROM users "
        "WHERE registered_at >= ? AND chat_id != ? "
        "GROUP BY src ORDER BY COUNT(*) DESC, src",
        (since, exclude_id),
    ).fetchall()
    conn.close()
    return [(r[0], r[1]) for r in rows]


def is_onboarded(chat_id: int) -> bool:
    """True once the user has picked a language (finished first /start)."""
    conn = sqlite3.connect("users.db")
    row = conn.execute("SELECT onboarded FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
    conn.close()
    return bool(row and row[0])


def get_first_task_nudge_candidates(min_age_hours: int = 20, max_age_hours: int = 72) -> list[tuple]:
    """Onboarded users who registered 20–72h ago and still have no tasks.

    Each gets at most one nudge (`first_task_nudged`). The upper bound keeps
    long-gone users out, so the first run after deploy doesn't message
    everyone who ever skipped their first task.
    """
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        "SELECT chat_id, lang, timezone FROM users "
        "WHERE onboarded = 1 AND COALESCE(first_task_nudged, 0) = 0 "
        "AND COALESCE(reengagement_off, 0) = 0 "
        "AND registered_at <= datetime('now', ?) AND registered_at >= datetime('now', ?) "
        "AND chat_id NOT IN (SELECT DISTINCT chat_id FROM tasks)",
        (f"-{min_age_hours} hours", f"-{max_age_hours} hours"),
    ).fetchall()
    conn.close()
    return rows


def record_activity(chat_id: int, day: str) -> None:
    """Mark the user active on `day` (YYYY-MM-DD, local). Idempotent per day."""
    conn = sqlite3.connect("users.db")
    cur = conn.execute(
        "INSERT OR IGNORE INTO daily_activity (chat_id, day) VALUES (?, ?)",
        (chat_id, day),
    )
    if cur.rowcount == 1:
        conn.execute("UPDATE users SET last_active=datetime('now') WHERE chat_id=?", (chat_id,))
    conn.commit()
    conn.close()


def count_active_users(since_day: str, exclude_id: int = 0) -> int:
    """Distinct users with any interaction on or after `since_day`."""
    conn = sqlite3.connect("users.db")
    n = conn.execute(
        "SELECT COUNT(DISTINCT chat_id) FROM daily_activity WHERE day >= ? AND chat_id != ?",
        (since_day, exclude_id),
    ).fetchone()[0]
    conn.close()
    return n


def active_users_by_period(since_day: str, monthly: bool, exclude_id: int = 0) -> dict[str, int]:
    """Distinct active users per day (YYYY-MM-DD) or per month (YYYY-MM)."""
    bucket = "substr(day, 1, 7)" if monthly else "day"
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        f"SELECT {bucket} AS b, COUNT(DISTINCT chat_id) FROM daily_activity "
        "WHERE day >= ? AND chat_id != ? GROUP BY b ORDER BY b",
        (since_day, exclude_id),
    ).fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


# Calendar sync copies the user's Google Calendar events into `tasks` with an
# empty quadrant. They are meetings, not tasks made in the bot, so the stats
# leave them out of task counts and activation.
_IS_CAL_IMPORT = "(COALESCE(quadrant, '') = '' AND google_event_id IS NOT NULL)"
_OWN_TASK_USERS = f"SELECT DISTINCT chat_id FROM tasks WHERE NOT {_IS_CAL_IMPORT}"


def get_new_user_funnel(since_utc: str, exclude_id: int = 0) -> dict[str, int]:
    """Users registered since `since_utc` and how far they got.

    new       — pressed /start in the period
    activated — created at least one task in the bot (calendar imports don't count)
    returned  — were active on two or more different days
    """
    conn = sqlite3.connect("users.db")
    base = "FROM users WHERE registered_at >= ? AND chat_id != ?"
    args = (since_utc, exclude_id)
    new = conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    activated = conn.execute(
        f"SELECT COUNT(*) {base} AND chat_id IN ({_OWN_TASK_USERS})", args
    ).fetchone()[0]
    returned = conn.execute(
        f"SELECT COUNT(*) {base} AND chat_id IN ("
        "SELECT chat_id FROM daily_activity GROUP BY chat_id HAVING COUNT(DISTINCT day) >= 2)",
        args,
    ).fetchone()[0]
    conn.close()
    return {"new": new, "activated": activated, "returned": returned}


def get_usage_totals(since_utc: str, exclude_id: int = 0) -> dict[str, int]:
    """All-time user counts plus task/event counts since `since_utc`.

    tasks_total counts tasks made in the bot; cal_imported counts events
    copied in from Google Calendar.
    """
    conn = sqlite3.connect("users.db")
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    totals = {
        "total_users": q("SELECT COUNT(*) FROM users WHERE chat_id != ?", exclude_id),
        "cal_users": q("SELECT COUNT(*) FROM users WHERE calendar_connected=1 AND chat_id != ?", exclude_id),
        "tasks_total": q(f"SELECT COUNT(*) FROM tasks WHERE created_at >= ? AND chat_id != ? AND NOT {_IS_CAL_IMPORT}", since_utc, exclude_id),
        "cal_imported": q(f"SELECT COUNT(*) FROM tasks WHERE created_at >= ? AND chat_id != ? AND {_IS_CAL_IMPORT}", since_utc, exclude_id),
        "voice_total": q("SELECT COUNT(*) FROM events WHERE event_type='voice_task' AND created_at >= ? AND chat_id != ?", since_utc, exclude_id),
        "text_total": q("SELECT COUNT(*) FROM events WHERE event_type='text_task' AND created_at >= ? AND chat_id != ?", since_utc, exclude_id),
        "cal_connects": q("SELECT COUNT(*) FROM events WHERE event_type='calendar_connected' AND created_at >= ? AND chat_id != ?", since_utc, exclude_id),
    }
    conn.close()
    return totals


# ─── Reminder dedup ───────────────────────────────────────────────────────────

def reminder_already_sent(chat_id, event_id, remind_at):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT 1 FROM sent_reminders WHERE chat_id=? AND event_id=? AND remind_at=?",
              (chat_id, event_id, remind_at))
    result = c.fetchone()
    conn.close()
    return result is not None


def mark_reminder_sent(chat_id, event_id, remind_at):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO sent_reminders VALUES (?,?,?)", (chat_id, event_id, remind_at))
    conn.commit()
    conn.close()


# ─── Tasks ────────────────────────────────────────────────────────────────────

def get_active_task_count(chat_id):
    conn = sqlite3.connect("users.db")
    user = get_user(chat_id)
    tz_name = user["timezone"] if user else "Europe/Moscow"
    today = datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
    # All upcoming undone tasks, not just today's — the menu badge sat at 0
    # while the user had a list of tasks waiting for the days ahead.
    count = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE chat_id=? AND suggested_date >= ? AND done=0",
        (chat_id, today)
    ).fetchone()[0]
    conn.close()
    return count


def find_upcoming_tasks(chat_id: int, query: str) -> list[dict]:
    """Search undone future tasks by title (case-insensitive substring match)."""
    user = get_user(chat_id)
    tz_name = user["timezone"] if user else "Europe/Moscow"
    today = datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        "SELECT id, title, suggested_date, suggested_time, google_event_id "
        "FROM tasks WHERE chat_id=? AND done=0 AND suggested_date >= ? "
        "AND LOWER(title) LIKE ? ORDER BY suggested_date, suggested_time",
        (chat_id, today, f"%{query.lower()}%")
    ).fetchall()
    conn.close()
    return [
        {"id": r[0], "title": r[1], "suggested_date": r[2],
         "suggested_time": r[3], "google_event_id": r[4]}
        for r in rows
    ]


def reschedule_task_in_db(task_id: int, new_date: str, new_time: str | None = None):
    """Update suggested_date (and optionally suggested_time) of a saved task."""
    conn = sqlite3.connect("users.db")
    if new_time is not None:
        conn.execute(
            "UPDATE tasks SET suggested_date=?, suggested_time=? WHERE id=?",
            (new_date, new_time, task_id)
        )
    else:
        conn.execute(
            "UPDATE tasks SET suggested_date=? WHERE id=?",
            (new_date, task_id)
        )
    conn.commit()
    conn.close()


def save_task_to_db(chat_id, task, synced_to_calendar=0, google_event_id=None):
    conn = sqlite3.connect("users.db")
    # ── Dedup guard: if an identical task (same title+date+time) was created
    # within the last 60 seconds for this chat, return that id without
    # inserting a duplicate. Protects against rapid double-taps and any
    # upstream code path that might re-fire a save.
    title = task["title"]
    sdate = task.get("suggested_date", "")
    stime = task.get("suggested_time", "") or ""
    dup_row = conn.execute(
        "SELECT id FROM tasks WHERE chat_id=? AND title=? AND suggested_date=? "
        "AND COALESCE(suggested_time,'')=? "
        "AND created_at >= datetime('now','-60 seconds') "
        "ORDER BY id DESC LIMIT 1",
        (chat_id, title, sdate, stime)
    ).fetchone()
    if dup_row:
        conn.close()
        return dup_row[0]
    cur = conn.execute(
        "INSERT INTO tasks (chat_id, title, description, quadrant, quadrant_name, suggested_date, "
        "suggested_time, done, synced_to_calendar, google_event_id, task_url, goal_id) "
        "VALUES (?,?,?,?,?,?,?,0,?,?,?,?)",
        (chat_id, title, task.get("description", ""), task.get("quadrant", ""),
         task.get("quadrant_name", ""), sdate, task.get("suggested_time", ""),
         synced_to_calendar, google_event_id,
         task.get("url") or task.get("task_url"), task.get("goal_id"))
    )
    # User created a task — they're active again. Reset the re-engagement
    # streak so future nudges start fresh from message #1.
    conn.execute("UPDATE users SET reengagement_count=0 WHERE chat_id=?", (chat_id,))
    conn.commit()
    task_id = cur.lastrowid
    conn.close()
    return task_id


def update_task_calendar_link(task_id: int, google_event_id: str):
    """Mark an already-saved task as synced to Google Calendar (no new row)."""
    conn = sqlite3.connect("users.db")
    conn.execute(
        "UPDATE tasks SET synced_to_calendar=1, google_event_id=? WHERE id=?",
        (google_event_id, task_id)
    )
    conn.commit()
    conn.close()


def link_task_to_goal(task_id: int, goal_id: int):
    """Update an already-saved task row to link it to a goal (no duplicate insert)."""
    conn = sqlite3.connect("users.db")
    conn.execute("UPDATE tasks SET goal_id=? WHERE id=?", (goal_id, task_id))
    conn.commit()
    conn.close()


def get_recurring_tasks_for_today(chat_id: int, today: str) -> list[dict]:
    """Return recurring tasks that fire on the given date based on their rrule."""
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        "SELECT title, rrule, suggested_time FROM recurring_tasks WHERE chat_id=?",
        (chat_id,)
    ).fetchall()
    conn.close()
    _WD = {0: "MO", 1: "TU", 2: "WE", 3: "TH", 4: "FR", 5: "SA", 6: "SU"}
    today_wd = _WD[datetime.strptime(today, "%Y-%m-%d").weekday()]
    result = []
    for title, rrule, suggested_time in rows:
        if not rrule:
            continue
        if "FREQ=DAILY" in rrule:
            result.append({"title": title, "suggested_time": suggested_time or ""})
        elif "FREQ=WEEKLY" in rrule and "BYDAY=" in rrule:
            byday = rrule.split("BYDAY=")[1].split(";")[0]
            if today_wd in byday.split(","):
                result.append({"title": title, "suggested_time": suggested_time or ""})
    return result


def save_recurring_task_to_db(chat_id: int, title: str, event_id: str, rrule: str, time: str | None):
    conn = sqlite3.connect("users.db")
    conn.execute(
        "INSERT INTO recurring_tasks (chat_id, title, google_event_id, rrule, suggested_time) VALUES (?,?,?,?,?)",
        (chat_id, title, event_id, rrule, time)
    )
    conn.commit()
    conn.close()


# ─── Goals ────────────────────────────────────────────────────────────────────

def save_goal_to_db(chat_id: int, title: str, criteria: str, deadline: str,
                    quadrant: str = "Q2", quadrant_name: str = "") -> int:
    conn = sqlite3.connect("users.db")
    cur = conn.execute(
        "INSERT INTO goals (chat_id, title, criteria, deadline, quadrant, quadrant_name) VALUES (?,?,?,?,?,?)",
        (chat_id, title, criteria, deadline, quadrant, quadrant_name)
    )
    goal_id = cur.lastrowid
    conn.commit()
    conn.close()
    return goal_id


def get_active_goals(chat_id: int) -> list[dict]:
    conn = sqlite3.connect("users.db")
    rows = conn.execute(
        "SELECT id, title, criteria, deadline, quadrant, quadrant_name, status FROM goals "
        "WHERE chat_id=? AND status='active' ORDER BY created_at DESC",
        (chat_id,)
    ).fetchall()
    conn.close()
    return [{"id": r[0], "title": r[1], "criteria": r[2], "deadline": r[3],
             "quadrant": r[4], "quadrant_name": r[5], "status": r[6]} for r in rows]


def delete_goal_from_db(goal_id: int, delete_tasks: bool) -> int:
    """Delete a goal and handle linked tasks.
    If delete_tasks=True, deletes all linked tasks.
    If delete_tasks=False, unlinks them (goal_id=NULL).
    Returns count of affected tasks."""
    conn = sqlite3.connect("users.db")
    n = conn.execute("SELECT COUNT(*) FROM tasks WHERE goal_id=?", (goal_id,)).fetchone()[0]
    if delete_tasks:
        conn.execute("DELETE FROM tasks WHERE goal_id=?", (goal_id,))
    else:
        conn.execute("UPDATE tasks SET goal_id=NULL WHERE goal_id=?", (goal_id,))
    conn.execute("UPDATE goals SET status='deleted' WHERE id=?", (goal_id,))
    conn.commit()
    conn.close()
    return n


def get_goal_progress(goal_id: int) -> tuple[int, int]:
    """Returns (done_count, total_count) for tasks linked to this goal."""
    conn = sqlite3.connect("users.db")
    total = conn.execute("SELECT COUNT(*) FROM tasks WHERE goal_id=?", (goal_id,)).fetchone()[0]
    done = conn.execute("SELECT COUNT(*) FROM tasks WHERE goal_id=? AND done=1", (goal_id,)).fetchone()[0]
    conn.close()
    return done, total


# ─── OAuth states ─────────────────────────────────────────────────────────────

def save_oauth_state(state, chat_id, code_verifier=None):
    conn = sqlite3.connect("users.db")
    conn.execute("DELETE FROM oauth_states WHERE created_at < datetime('now', '-1 hour')")
    conn.execute(
        "INSERT OR REPLACE INTO oauth_states (state, chat_id, code_verifier) VALUES (?, ?, ?)",
        (state, chat_id, code_verifier)
    )
    conn.commit()
    conn.close()


def pop_oauth_state(state):
    """Returns (chat_id, code_verifier) for state and deletes it, or (None, None) if not found."""
    conn = sqlite3.connect("users.db")
    row = conn.execute("SELECT chat_id, code_verifier FROM oauth_states WHERE state=?", (state,)).fetchone()
    if row:
        conn.execute("DELETE FROM oauth_states WHERE state=?", (state,))
        conn.commit()
    conn.close()
    return (row[0], row[1]) if row else (None, None)
