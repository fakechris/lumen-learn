"""
SQLite store for everything that is not a bulky artifact: documents, plans,
runs, per-run events, per-session build records + QA, and usage. Artifacts
(audio, images, widgets, compiled sessions) stay on disk under output/ and
are referenced by path.

One DB per output root: <output>/hk.db. stdlib sqlite3 only.
"""

from __future__ import annotations

import json
import os
import sqlite3
import logging
import threading
import time
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  doc_key TEXT PRIMARY KEY, title TEXT, source_path TEXT, pages INTEGER, sections INTEGER,
  figures INTEGER, chars INTEGER, created REAL);
CREATE TABLE IF NOT EXISTS plans (
  course_id TEXT PRIMARY KEY, doc_key TEXT, title TEXT, chapters INTEGER, sessions INTEGER,
  segments INTEGER, json TEXT, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, kind TEXT, course_id TEXT, doc_key TEXT, scope TEXT, status TEXT,
  started REAL, finished REAL, cost_usd REAL, calls INTEGER, tokens INTEGER, tts_chars INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, stage TEXT, detail TEXT, session_id TEXT);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS sessions (
  course_id TEXT, session_id TEXT, chapter_id TEXT, title TEXT, steps INTEGER, widgets INTEGER,
  figures INTEGER, exercises INTEGER, warnings INTEGER, duration_ms INTEGER, cost_usd REAL,
  qa_score REAL, qa_pass INTEGER, qa_json TEXT, attempts INTEGER, run_id TEXT, updated REAL,
  PRIMARY KEY (course_id, session_id));
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, run_id TEXT, kind TEXT, model TEXT, purpose TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, reasoning_tokens INTEGER, chars INTEGER,
  seconds REAL, cost_usd REAL);
CREATE INDEX IF NOT EXISTS usage_run ON usage(run_id);
-- pre-INV-506 course-scoped learner tables are renamed to *_legacy_local on open;
-- they are never created again.
CREATE TABLE IF NOT EXISTS learners (
  learner_id TEXT PRIMARY KEY, label TEXT, created REAL);
CREATE TABLE IF NOT EXISTS learning_attempts (
  attempt_id TEXT PRIMARY KEY, learner_id TEXT, course_id TEXT, session_id TEXT,
  started REAL, state TEXT, summary TEXT, score REAL, revision_id TEXT);
CREATE INDEX IF NOT EXISTS attempts_learner ON learning_attempts(learner_id, course_id, session_id);
CREATE TABLE IF NOT EXISTS learner_v2 (
  learner_id TEXT, course_id TEXT, session_id TEXT, memory REAL, comprehension REAL, structure REAL, application REAL,
  events INTEGER, wrong_streak INTEGER, note TEXT, updated REAL, folded_through INTEGER DEFAULT 0,
  needs_review INTEGER DEFAULT 0,
  PRIMARY KEY (learner_id, course_id, session_id));
CREATE TABLE IF NOT EXISTS learner_events_v2 (
  id INTEGER PRIMARY KEY AUTOINCREMENT, learner_id TEXT, course_id TEXT, session_id TEXT, ts REAL,
  kind TEXT, correct INTEGER, quality REAL, detail TEXT, attempt_id TEXT,
  response_id TEXT, assisted INTEGER DEFAULT 0, exercise_id TEXT, review TEXT);
CREATE INDEX IF NOT EXISTS learner_events_v2_session ON learner_events_v2(learner_id, course_id, session_id, id);
CREATE TABLE IF NOT EXISTS video_notes (
  learner_id TEXT, course_id TEXT, sid TEXT, note TEXT, position REAL, updated REAL,
  PRIMARY KEY(learner_id,course_id,sid));
CREATE TABLE IF NOT EXISTS lab_plans (
  course_id TEXT NOT NULL, revision INTEGER NOT NULL, cutoff INTEGER NOT NULL,
  steps TEXT NOT NULL, PRIMARY KEY(course_id,revision));
CREATE TABLE IF NOT EXISTS lab_rounds (
  id INTEGER PRIMARY KEY AUTOINCREMENT, learner_id TEXT NOT NULL, course_id TEXT NOT NULL,
  kind TEXT NOT NULL, inverse INTEGER NOT NULL, config TEXT NOT NULL, response TEXT, correct INTEGER);
CREATE INDEX IF NOT EXISTS lab_by_course ON lab_rounds(course_id,id);
CREATE INDEX IF NOT EXISTS lab_history ON lab_rounds(learner_id,course_id,id);
CREATE UNIQUE INDEX IF NOT EXISTS lab_pending ON lab_rounds(learner_id,course_id,kind,inverse)
  WHERE response IS NULL;
CREATE TABLE IF NOT EXISTS transfer_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, learner_id TEXT NOT NULL, course_id TEXT NOT NULL,
  version TEXT NOT NULL, event_id INTEGER NOT NULL, round INTEGER NOT NULL, data TEXT NOT NULL,
  choice INTEGER, correct INTEGER, answered TEXT, UNIQUE(learner_id, event_id, round));
CREATE INDEX IF NOT EXISTS transfer_course ON transfer_attempts(learner_id, course_id);
CREATE TABLE IF NOT EXISTS study_notes (
  learner_id TEXT, course_id TEXT, session_id TEXT, kind TEXT, ref TEXT, data TEXT, updated REAL,
  PRIMARY KEY (learner_id, kind, ref));
CREATE TABLE IF NOT EXISTS learner_profile_v2 (
  learner_id TEXT, course_id TEXT, level TEXT, pace REAL, skips INTEGER, gates_ok INTEGER, gates_total INTEGER, updated REAL,
  PRIMARY KEY (learner_id, course_id));
"""

LEGACY_TABLES = ("learner", "learner_events", "learner_profile")


class DB:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._legacy_to_local()
        self._conn.executescript(SCHEMA)
        for stmt in (
            "ALTER TABLE lab_rounds ADD COLUMN binding TEXT",
            "ALTER TABLE lab_rounds ADD COLUMN issued_at REAL",
            "ALTER TABLE lab_rounds ADD COLUMN answered_at REAL",
            "ALTER TABLE lab_rounds ADD COLUMN bridge TEXT",
            "ALTER TABLE learning_attempts ADD COLUMN revision_id TEXT",      # INV-508
            "ALTER TABLE learner_events_v2 ADD COLUMN response_id TEXT",      # INV-507
            "ALTER TABLE learner_events_v2 ADD COLUMN assisted INTEGER DEFAULT 0",
            "ALTER TABLE learner_events_v2 ADD COLUMN exercise_id TEXT",
            "ALTER TABLE learner_events_v2 ADD COLUMN review TEXT",
            "ALTER TABLE learner_v2 ADD COLUMN folded_through INTEGER DEFAULT 0",
            "ALTER TABLE learner_v2 ADD COLUMN needs_review INTEGER DEFAULT 0",
        ):
            try:
                self._conn.execute(stmt)
            except sqlite3.OperationalError:
                pass
        self._conn.executescript(
            "CREATE UNIQUE INDEX IF NOT EXISTS ev_response_unique ON learner_events_v2(learner_id, response_id) "
            "WHERE response_id IS NOT NULL;")

    def _exec(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def _rows(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def check_ready(self):
        self._rows("SELECT 1 FROM study_notes LIMIT 1")

    # ---- documents / plans ----
    def upsert_document(self, key: str, title: str, source_path: Optional[str], pages: int, sections: int,
                        figures: int, chars: int) -> None:
        self._exec("INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?,?,?,?)",
                   (key, title, source_path, pages, sections, figures, chars, time.time()))

    def upsert_plan(self, course_id: str, doc_key: str, title: str, chapters: int, sessions: int, segments: int,
                    plan_json: str) -> None:
        now = time.time()
        self._exec("INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(course_id) DO UPDATE SET "
                   "doc_key=excluded.doc_key, title=excluded.title, chapters=excluded.chapters, sessions=excluded.sessions, "
                   "segments=excluded.segments, json=excluded.json, updated=excluded.updated",
                   (course_id, doc_key, title, chapters, sessions, segments, plan_json, now, now))

    # ---- runs / events ----
    def start_run(self, run_id: str, kind: str, course_id: Optional[str], doc_key: Optional[str], scope: str) -> None:
        self._exec("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (run_id, kind, course_id, doc_key, scope, "running", time.time(), None, 0.0, 0, 0, 0, None))

    def finish_run(self, run_id: str, status: str, usage_total: Optional[dict] = None, error: Optional[str] = None,
                   course_id: Optional[str] = None) -> None:
        u = usage_total or {}
        self._exec("UPDATE runs SET status=?, finished=?, cost_usd=?, calls=?, tokens=?, tts_chars=?, error=?, "
                   "course_id=COALESCE(?, course_id) WHERE run_id=?",
                   (status, time.time(), u.get("cost_usd", 0.0), u.get("calls", 0),
                    u.get("prompt_tokens", 0) + u.get("completion_tokens", 0) + u.get("reasoning_tokens", 0),
                    u.get("tts_chars", 0), error, course_id, run_id))

    def add_event(self, run_id: Optional[str], stage: str, detail: str, session_id: Optional[str] = None) -> None:
        self._exec("INSERT INTO events (run_id, ts, stage, detail, session_id) VALUES (?,?,?,?,?)",
                   (run_id, time.time(), stage, detail, session_id))

    def abort_stale_runs(self, older_than_s: float = 0) -> int:
        """Runs still 'running' from a process that is gone (killed CLI) become 'aborted'.
        Called when a new CLI run starts; server jobs finish their own runs."""
        with self._lock:
            cur = self._conn.execute("UPDATE runs SET status='aborted', finished=? WHERE status='running' AND started < ?",
                                     (time.time(), time.time() - older_than_s))
            self._conn.commit()
            return cur.rowcount

    def runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (limit,))

    def run(self, run_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM runs WHERE run_id=?", (run_id,))
        return rows[0] if rows else None

    def events(self, run_id: str, after_id: int = 0, limit: int = 500) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT ?", (run_id, after_id, limit))

    # ---- sessions ----
    def upsert_session(self, course_id: str, session_id: str, **fields) -> None:
        cols = ["chapter_id", "title", "steps", "widgets", "figures", "exercises", "warnings", "duration_ms", "cost_usd",
                "qa_score", "qa_pass", "qa_json", "attempts", "run_id"]
        vals = [fields.get(c) for c in cols]
        if isinstance(fields.get("qa_json"), (dict, list)):
            vals[cols.index("qa_json")] = json.dumps(fields["qa_json"], ensure_ascii=False)
        self._exec(f"INSERT OR REPLACE INTO sessions (course_id, session_id, {', '.join(cols)}, updated) "
                   f"VALUES (?,?,{','.join('?' * len(cols))},?)", (course_id, session_id, *vals, time.time()))

    def sessions(self, course_id: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM sessions WHERE course_id=? ORDER BY session_id", (course_id,))

    def session(self, course_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM sessions WHERE course_id=? AND session_id=?", (course_id, session_id))
        return rows[0] if rows else None

    # ---- usage ----
    def add_usage(self, run_id: Optional[str], rec) -> None:
        self._exec("INSERT INTO usage (ts, run_id, kind, model, purpose, prompt_tokens, completion_tokens, reasoning_tokens, "
                   "chars, seconds, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (rec.ts, run_id, rec.kind, rec.model, rec.purpose, rec.prompt_tokens, rec.completion_tokens,
                    rec.reasoning_tokens, rec.chars, rec.seconds, rec.cost_usd))

    def usage_summary(self, run_id: Optional[str] = None) -> Dict[str, Any]:
        where, params = ("WHERE run_id=?", (run_id,)) if run_id else ("", ())
        rows = self._rows(f"SELECT purpose, COUNT(*) calls, SUM(prompt_tokens) pt, SUM(completion_tokens) ct, "
                          f"SUM(reasoning_tokens) rt, SUM(chars) chars, SUM(seconds) secs, SUM(cost_usd) cost "
                          f"FROM usage {where} GROUP BY purpose ORDER BY cost DESC", params)
        total = {"calls": sum(r["calls"] for r in rows), "cost_usd": round(sum(r["cost"] or 0 for r in rows), 6),
                 "tokens": sum((r["pt"] or 0) + (r["ct"] or 0) + (r["rt"] or 0) for r in rows),
                 "seconds": round(sum(r["secs"] or 0 for r in rows), 1)}
        return {"total": total, "by_purpose": rows}


    # ---- learner model (four-axis mastery), learner-scoped since INV-506 ----
    def _legacy_to_local(self) -> None:
        """Pre-INV-506 tables were course-scoped (single-user prototype). Rename them
        aside as *_legacy_local — data is kept, marked aggregate, never mixed into
        the per-learner tables."""
        have = {r["name"] for r in self._rows("SELECT name FROM sqlite_master WHERE type='table'")}
        moved = []
        with self._lock:
            for t in ("learner", "learner_events", "learner_profile"):
                if t not in have:
                    continue
                target = f"{t}_legacy_local"
                if target in have:
                    n = self._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    if n == 0:          # an empty schema-only leftover from an earlier open
                        self._conn.execute(f"DROP TABLE {t}")
                        continue
                    target = f"{t}_legacy_local_{int(time.time())}"
                self._conn.execute(f"ALTER TABLE {t} RENAME TO {target}")
                moved.append(target)
            self._conn.commit()
        if moved:
            log.warning("legacy course-scoped learner tables kept aside: %s", moved)

    def ensure_learner(self, learner_id: str, label: str = "") -> None:
        self._exec("INSERT OR IGNORE INTO learners VALUES (?,?,?)", (learner_id, label[:120], time.time()))

    def start_attempt(self, learner_id: str, course_id: str, session_id: str,
                      revision_id: Optional[str] = None) -> str:
        import uuid as _uuid
        attempt_id = _uuid.uuid4().hex[:16]
        self._exec("INSERT INTO learning_attempts VALUES (?,?,?,?,?,?,?,?,?)",
                   (attempt_id, learner_id, course_id, session_id, time.time(), "open", None, None, revision_id))
        return attempt_id

    def attempt(self, attempt_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM learning_attempts WHERE attempt_id=?", (attempt_id,))
        return rows[0] if rows else None

    def latest_attempt(self, learner_id: str, course_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM learning_attempts WHERE learner_id=? AND course_id=? AND session_id=? "
                          "ORDER BY started DESC LIMIT 1", (learner_id, course_id, session_id))
        return rows[0] if rows else None

    def open_attempt(self, learner_id: str, course_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM learning_attempts WHERE learner_id=? AND course_id=? AND session_id=? "
                          "AND state='open' ORDER BY started DESC LIMIT 1", (learner_id, course_id, session_id))
        return rows[0] if rows else None

    def finish_attempt(self, attempt_id: str, summary: Optional[str] = None, score: Optional[float] = None) -> None:
        self._exec("UPDATE learning_attempts SET state='done', summary=COALESCE(?, summary), score=COALESCE(?, score) "
                   "WHERE attempt_id=?", (summary, score, attempt_id))

    def add_learner_event(self, course_id: str, session_id: str, kind: str, correct: Optional[bool],
                          quality: Optional[float] = None, detail: str = "", learner_id: str = "",
                          attempt_id: Optional[str] = None, response_id: Optional[str] = None,
                          assisted: bool = False, exercise_id: Optional[str] = None,
                          review: Optional[str] = None) -> tuple:
        """Insert one evidence event. A repeated response_id is a no-op (INV-507:
        retries/re-submissions count exactly once). Returns (event_id, inserted)."""
        sql = ("INSERT INTO learner_events_v2 (learner_id, course_id, session_id, ts, kind, correct, quality, detail, "
               "attempt_id, response_id, assisted, exercise_id, review) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)")
        if response_id:
            sql += " ON CONFLICT(learner_id, response_id) WHERE response_id IS NOT NULL DO NOTHING"
        with self._lock:
            cur = self._conn.execute(sql, (
                learner_id, course_id, session_id, time.time(), kind, None if correct is None else int(correct),
                quality, (detail or "")[:300], attempt_id, response_id, int(assisted), exercise_id, review))
            self._conn.commit()
            return int(cur.lastrowid), bool(cur.rowcount)

    def video_notes(self, learner, course):
        return self._rows("SELECT sid,note,position FROM video_notes WHERE learner_id=? AND course_id=? "
                          "ORDER BY updated DESC", (learner, course))

    def save_video_note(self, learner, course, sid, note, position):
        self._exec("INSERT OR REPLACE INTO video_notes VALUES (?,?,?,?,?,?)",
                   (learner, course, sid, note, position, time.time()))

    def publish_lab_plan(self, course, revision, steps):
        # Save the last issued round atomically. A pending old question stays in its own cohort.
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO lab_plans(course_id,revision,cutoff,steps) "
                "SELECT ?,?,COALESCE((SELECT MAX(id) FROM lab_rounds),0),? "
                "WHERE (SELECT COALESCE(MAX(revision),0) FROM lab_plans WHERE course_id=?)=?",
                (course, revision + 1, json.dumps(steps, ensure_ascii=False), course, revision))
            return bool(cur.rowcount)

    def lab_plan(self, course, revision=None):
        rows = self._rows("SELECT revision,cutoff,steps FROM lab_plans WHERE course_id=? "
                          "AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1",
                          (course, revision, revision))
        if not rows:
            return {"revision": 0, "cutoff": 0, "steps": []}
        plan = rows[0]
        plan["steps"] = json.loads(plan["steps"])
        return plan

    def lab_observations(self, course, plan, learner=None):
        if not plan["steps"]:
            return []
        scope = "AND learner_id=?" if learner is not None else ""
        args = (course, plan["cutoff"], course, plan["revision"] + 1)
        return self._rows(
            "SELECT learner_id,kind,inverse,correct,id,issued_at,answered_at,binding,bridge FROM lab_rounds WHERE course_id=? AND id>? "
            "AND id<=COALESCE((SELECT cutoff FROM lab_plans WHERE course_id=? AND revision=?), "
            "9223372036854775807) AND correct IS NOT NULL " + scope + " ORDER BY id",
            args + ((learner,) if learner is not None else ()))

    def lab_rounds(self, learner, course, kind=None, inverse=False):
        scope = " AND kind=? AND inverse=?" if kind else ""
        args = (learner, course, kind, inverse) if kind else (learner, course)
        return self._rows("SELECT * FROM lab_rounds WHERE learner_id=? AND course_id=?" + scope +
                          " ORDER BY id DESC LIMIT 8", args)

    def lab_results(self, learner, course):
        # Keep unresolved topics even after their rounds leave the recent list.
        return self._rows(
            "SELECT r.*, totals.attempts, totals.hits, totals.mistake FROM lab_rounds r JOIN "
            "(SELECT MAX(id) latest, COUNT(*) attempts, SUM(correct) hits, "
            "MAX(CASE WHEN correct=0 THEN id END) mistake FROM lab_rounds "
            "WHERE learner_id=? AND course_id=? AND response IS NOT NULL GROUP BY kind,inverse,binding) totals "
            "ON r.id=totals.latest ORDER BY r.id DESC", (learner, course))

    def lab_timeline(self, learner, course):
        return self._rows(
            "SELECT id,kind,inverse,correct,binding,issued_at,answered_at,bridge FROM lab_rounds "
            "WHERE learner_id=? AND course_id=? ORDER BY id", (learner, course))

    def open_lab(self, learner, course, kind, inverse, config, binding=None, bridge=None):
        self._exec("INSERT OR IGNORE INTO lab_rounds(learner_id,course_id,kind,inverse,config,binding,issued_at,bridge) "
                   "VALUES(?,?,?,?,?,?,?,?)", (learner, course, kind, inverse, json.dumps(config), binding,
                                               time.time(), json.dumps(bridge) if bridge else None))
        return self.lab_rounds(learner, course, kind, inverse)[0]

    def lab_round(self, learner, round_id):
        rows = self._rows("SELECT * FROM lab_rounds WHERE learner_id=? AND id=?", (learner, round_id))
        return rows[0] if rows else None

    def finish_lab(self, learner, round_id, response, correct):
        self._exec("UPDATE lab_rounds SET response=?, correct=?, answered_at=? "
                   "WHERE learner_id=? AND id=? AND response IS NULL",
                   (response, correct, time.time(), learner, round_id))
        return self.lab_round(learner, round_id)

    def transfer_history(self, learner, course):
        result = {}
        for row in self._rows("SELECT * FROM transfer_attempts WHERE learner_id=? AND course_id=? ORDER BY id",
                              (learner, course)):
            result.setdefault(row["version"], []).append(row)
        return result

    def issue_transfer(self, learner, course, card, question):
        key = learner, card["event"], len(card["attempts"])
        self._exec("INSERT OR IGNORE INTO transfer_attempts (learner_id,event_id,round,course_id,version,data) "
                   "VALUES (?,?,?,?,?,?)", (*key, course, card["version"], json.dumps(question, ensure_ascii=False)))
        return self._rows("SELECT * FROM transfer_attempts WHERE learner_id=? AND event_id=? AND round=?", key)[0]

    def answer_transfer(self, learner, attempt, choice, day):
        query = "SELECT * FROM transfer_attempts WHERE learner_id=? AND id=?"
        args = learner, attempt
        rows = self._rows(query, args)
        if not rows:
            return None
        data = json.loads(rows[0]["data"])
        if not 0 <= choice < len(data["options"]):
            raise ValueError("invalid option")
        self._exec("UPDATE transfer_attempts SET choice=?, correct=?, answered=? "
                   "WHERE learner_id=? AND id=? AND answered IS NULL", (choice, choice == data["answer"], day, *args))
        return self._rows(query, args)[0]

    def save_note(self, learner, course, session, kind, ref, data, *, once=False):
        action = "IGNORE" if once else "REPLACE"
        self._exec(f"INSERT OR {action} INTO study_notes VALUES (?,?,?,?,?,?,?)",
                   (learner, course, session, kind, str(ref), json.dumps(data, ensure_ascii=False), time.time()))

    def notes(self, learner, kind=None, ref=None):
        params = (learner,)
        scope = ""
        if kind:
            scope = " AND kind=? AND ref=?"
            params += (kind, str(ref))
        rows = self._rows("SELECT course_id, session_id, kind, ref, data, updated FROM study_notes "
                          "WHERE learner_id=?" + scope + " ORDER BY updated DESC LIMIT 50", params)
        return [dict(row, data=json.loads(row["data"])) for row in rows]

    def mistake(self, learner, event_id):
        rows = self._rows("SELECT * FROM learner_events_v2 WHERE learner_id=? AND id=? AND correct=0 "
                          "AND exercise_id IS NOT NULL", (learner, event_id))
        return rows[0] if rows else None

    def exercise_events(self, course_id: str, learner_id: str,
                        item: Optional[tuple] = None) -> List[Dict[str, Any]]:
        scope = "AND session_id=? AND exercise_id=? " if item else ""
        return self._rows("SELECT id, session_id, exercise_id, ts, correct, assisted, response_id "
                          "FROM learner_events_v2 WHERE learner_id=? AND course_id=? "
                          "AND exercise_id IS NOT NULL " + scope + "ORDER BY id",
                          (learner_id, course_id) + (item or ()))

    def learner_events(self, course_id: str, session_id: Optional[str] = None, limit: int = 500,
                       learner_id: str = "") -> List[Dict[str, Any]]:
        if session_id:
            return self._rows("SELECT * FROM learner_events_v2 WHERE learner_id=? AND course_id=? AND session_id=? "
                              "ORDER BY id LIMIT ?", (learner_id, course_id, session_id, limit))
        return self._rows("SELECT * FROM learner_events_v2 WHERE learner_id=? AND course_id=? ORDER BY id LIMIT ?",
                          (learner_id, course_id, limit))

    def events_after(self, course_id: str, session_id: str, learner_id: str, after_id: int = 0) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM learner_events_v2 WHERE learner_id=? AND course_id=? AND session_id=? "
                          "AND id>? ORDER BY id", (learner_id, course_id, session_id, after_id))

    def upsert_learner(self, course_id: str, session_id: str, scores: Dict[str, float], events: int,
                       wrong_streak: int, note: str, learner_id: str = "") -> None:
        self._exec("INSERT OR REPLACE INTO learner_v2 (learner_id, course_id, session_id, memory, comprehension, "
                   "structure, application, events, wrong_streak, note, updated, folded_through, needs_review) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (learner_id, course_id, session_id, scores.get("memory"), scores.get("comprehension"),
                    scores.get("structure"), scores.get("application"), events, wrong_streak, note[:300], time.time(),
                    scores.get("folded_through", 0), int(scores.get("needs_review", 0))))

    def learner(self, course_id: str, session_id: str, learner_id: str = "") -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM learner_v2 WHERE learner_id=? AND course_id=? AND session_id=?",
                          (learner_id, course_id, session_id))
        return rows[0] if rows else None

    def learners(self, course_id: str, learner_id: str = "") -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM learner_v2 WHERE learner_id=? AND course_id=? ORDER BY session_id",
                          (learner_id, course_id))

    def profile(self, course_id: str, learner_id: str = "") -> Dict[str, Any]:
        rows = self._rows("SELECT * FROM learner_profile_v2 WHERE learner_id=? AND course_id=?", (learner_id, course_id))
        return rows[0] if rows else {"course_id": course_id, "level": None, "pace": 1.0, "skips": 0,
                                     "gates_ok": 0, "gates_total": 0, "updated": None}

    def set_profile(self, course_id: str, **fields) -> Dict[str, Any]:
        learner_id = fields.pop("learner_id", "")
        cur = self.profile(course_id, learner_id)
        cur.update({k: v for k, v in fields.items() if k in ("level", "pace", "skips", "gates_ok", "gates_total")})
        self._exec("INSERT OR REPLACE INTO learner_profile_v2 VALUES (?,?,?,?,?,?,?,?)",
                   (learner_id, course_id, cur.get("level"), cur.get("pace") or 1.0, cur.get("skips") or 0,
                    cur.get("gates_ok") or 0, cur.get("gates_total") or 0, time.time()))
        return self.profile(course_id, learner_id)


log = logging.getLogger("db")

_DBS: Dict[str, DB] = {}


def get_db(output_root: Optional[str] = None) -> DB:
    from src.envs import output_root as env_output_root
    root = os.path.abspath(output_root or env_output_root())
    path = os.path.join(root, "lumen.db")
    if not os.path.isfile(path) and os.path.isfile(os.path.join(root, "hk.db")):
        path = os.path.join(root, "hk.db")   # pre-rename single-box data stays readable
    if path not in _DBS:
        _DBS[path] = DB(path)
    return _DBS[path]
