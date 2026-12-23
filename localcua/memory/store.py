"""Long-term memory in SQLite: what the agent did, and what it learned.

* episodes / steps: every run, step by step, tagged with the app and site.
* knowledge: what carries over between runs, scoped to an app ("Notes"), a site
  ("mail.google.com") or "general":
    - playbook: a reusable procedure for a kind of task
    - fact: something true about your setup ("Jira lives at acme.atlassian.net")
    - lesson: a mistake not to repeat, often from your correction
  Each item counts how often runs that used it succeeded or failed (your
  thumbs up / down), and items that keep failing stop being recalled.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

KINDS = ("playbook", "fact", "lesson")

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT,
  task TEXT NOT NULL,
  model TEXT DEFAULT '',
  started_at REAL,
  ended_at REAL,
  status TEXT DEFAULT 'running',
  answer TEXT DEFAULT '',
  scopes TEXT DEFAULT '[]',
  steps INTEGER DEFAULT 0,
  rating INTEGER DEFAULT 0,
  correction TEXT DEFAULT '',
  learned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  episode_id INTEGER NOT NULL,
  idx INTEGER,
  tool TEXT,
  args TEXT,
  result TEXT,
  app TEXT DEFAULT '',
  url TEXT DEFAULT '',
  ts REAL
);
CREATE INDEX IF NOT EXISTS steps_episode ON steps(episode_id);
CREATE TABLE IF NOT EXISTS knowledge (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'general',
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  source TEXT DEFAULT 'agent',
  episode_id INTEGER,
  uses INTEGER DEFAULT 0,
  successes INTEGER DEFAULT 0,
  failures INTEGER DEFAULT 0,
  pinned INTEGER DEFAULT 0,
  disabled INTEGER DEFAULT 0,
  created_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS episode_knowledge (
  episode_id INTEGER NOT NULL,
  knowledge_id INTEGER NOT NULL,
  PRIMARY KEY (episode_id, knowledge_id)
);
CREATE TABLE IF NOT EXISTS traces (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task TEXT NOT NULL,
  task_norm TEXT NOT NULL,
  scopes TEXT DEFAULT '[]',
  steps TEXT NOT NULL,
  episode_id INTEGER,
  successes INTEGER DEFAULT 0,
  failures INTEGER DEFAULT 0,
  disabled INTEGER DEFAULT 0,
  created_at REAL,
  last_used REAL
);
CREATE TABLE IF NOT EXISTS episode_traces (
  episode_id INTEGER NOT NULL,
  trace_id INTEGER NOT NULL,
  PRIMARY KEY (episode_id, trace_id)
);
CREATE TABLE IF NOT EXISTS decision_stats (
  decider TEXT PRIMARY KEY,
  proposals INTEGER DEFAULT 0,
  executed INTEGER DEFAULT 0,
  errors INTEGER DEFAULT 0,
  total_ms INTEGER DEFAULT 0,
  input_tokens INTEGER DEFAULT 0
);
"""

# A replay trace that misses its expected control this often is retired.
TRACE_MAX_FAILURES = 3

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
  title, body, scope, content='knowledge', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS knowledge_ai AFTER INSERT ON knowledge BEGIN
  INSERT INTO knowledge_fts(rowid, title, body, scope) VALUES (new.id, new.title, new.body, new.scope);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_ad AFTER DELETE ON knowledge BEGIN
  INSERT INTO knowledge_fts(knowledge_fts, rowid, title, body, scope)
  VALUES ('delete', old.id, old.title, old.body, old.scope);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_au AFTER UPDATE OF title, body, scope ON knowledge BEGIN
  INSERT INTO knowledge_fts(knowledge_fts, rowid, title, body, scope)
  VALUES ('delete', old.id, old.title, old.body, old.scope);
  INSERT INTO knowledge_fts(rowid, title, body, scope) VALUES (new.id, new.title, new.body, new.scope);
END;
"""

STOPWORDS = set(
    """a an and are as at be but by can do does for from get go has have how i if in into is it
    its me my of on or please should so than that the then there these this to up use was we what
    when where which who will with you your open find make new show tell want need let using via
    about all any some just also""".split()
)

# Items whose failures exceed successes by this much are no longer recalled.
DEMOTE_MARGIN = 2


def keywords(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]{2,}", text.lower())
    out: list[str] = []
    for w in words:
        w = w.strip("._-")
        if len(w) >= 3 and w not in STOPWORDS and w not in out:
            out.append(w)
    return out[:24]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def task_similarity(a: str, b: str) -> float:
    """1.0 for the same request (ignoring case/spacing/punctuation), else keyword Jaccard."""
    na = re.sub(r"[^\w\s]", "", _norm(a))
    nb = re.sub(r"[^\w\s]", "", _norm(b))
    if na and na == nb:
        return 1.0
    ka, kb = set(keywords(a)), set(keywords(b))
    if not ka or not kb:
        return 0.0
    return round(len(ka & kb) / len(ka | kb), 3) * 0.99  # never quite "identical"


def scope_matches(item_scope: str, scopes: Iterable[str]) -> bool:
    s = _norm(item_scope)
    for sc in scopes:
        c = _norm(sc)
        if not c:
            continue
        if s == c or (("." in s) and (c.endswith("." + s) or s.endswith("." + c))):
            return True
    return False


class MemoryStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        try:
            self.db.executescript(FTS_SCHEMA)
            self.has_fts = True
        except sqlite3.OperationalError:
            self.has_fts = False
        self.db.commit()

    # -- episodes -----------------------------------------------------------
    def start_episode(self, task: str, chat_id: str = "", model: str = "") -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO episodes(chat_id, task, model, started_at) VALUES (?,?,?,?)",
                (chat_id, task, model, time.time()),
            )
            self.db.commit()
            return int(cur.lastrowid)

    def add_step(self, episode_id: int, idx: int, tool: str, args: dict, result: str,
                 app: str = "", url: str = "") -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO steps(episode_id, idx, tool, args, result, app, url, ts) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (episode_id, idx, tool, json.dumps(args, ensure_ascii=False)[:4000],
                 (result or "")[:2000], app, url, time.time()),
            )
            self.db.commit()

    def finish_episode(self, episode_id: int, status: str, answer: str, scopes: list[str],
                       steps: int) -> None:
        with self._lock:
            self.db.execute(
                "UPDATE episodes SET status=?, answer=?, scopes=?, steps=?, ended_at=? WHERE id=?",
                (status, answer, json.dumps(sorted(set(scopes))), steps, time.time(), episode_id),
            )
            self.db.commit()

    def get_episode(self, episode_id: int) -> Optional[dict]:
        with self._lock:
            row = self.db.execute("SELECT * FROM episodes WHERE id=?", (episode_id,)).fetchone()
            if not row:
                return None
            ep = dict(row)
            ep["scopes"] = json.loads(ep["scopes"] or "[]")
            ep["steps_detail"] = [
                {**dict(r), "args": json.loads(r["args"] or "{}")}
                for r in self.db.execute(
                    "SELECT idx, tool, args, result, app, url FROM steps WHERE episode_id=? ORDER BY idx, id",
                    (episode_id,))
            ]
            ep["knowledge_used"] = [
                r[0] for r in self.db.execute(
                    "SELECT knowledge_id FROM episode_knowledge WHERE episode_id=?", (episode_id,))
            ]
            return ep

    def list_episodes(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, task, status, answer, scopes, steps, rating, learned, started_at, ended_at "
                "FROM episodes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["scopes"] = json.loads(d["scopes"] or "[]")
            out.append(d)
        return out

    def set_learned(self, episode_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE episodes SET learned=1 WHERE id=?", (episode_id,))
            self.db.commit()

    def rate_episode(self, episode_id: int, rating: int, correction: str = "") -> None:
        """Record 👍 (+1) / 👎 (-1) and credit or blame the knowledge the run used."""
        rating = 1 if rating > 0 else -1 if rating < 0 else 0
        with self._lock:
            row = self.db.execute("SELECT rating FROM episodes WHERE id=?", (episode_id,)).fetchone()
            if not row:
                raise KeyError(episode_id)
            prev = int(row["rating"] or 0)
            self.db.execute("UPDATE episodes SET rating=?, correction=? WHERE id=?",
                            (rating, correction, episode_id))
            ids = [r[0] for r in self.db.execute(
                "SELECT knowledge_id FROM episode_knowledge WHERE episode_id=?", (episode_id,))]
            for kid in ids:
                # undo the previous verdict, apply the new one
                if prev > 0:
                    self.db.execute("UPDATE knowledge SET successes=MAX(successes-1,0) WHERE id=?", (kid,))
                elif prev < 0:
                    self.db.execute("UPDATE knowledge SET failures=MAX(failures-1,0) WHERE id=?", (kid,))
                if rating > 0:
                    self.db.execute("UPDATE knowledge SET successes=successes+1 WHERE id=?", (kid,))
                elif rating < 0:
                    self.db.execute("UPDATE knowledge SET failures=failures+1 WHERE id=?", (kid,))
            # A playbook distilled from a run you rejected should not be reused.
            if rating < 0:
                self.db.execute(
                    "UPDATE knowledge SET disabled=1 WHERE episode_id=? AND kind='playbook'",
                    (episode_id,))
            elif prev < 0 and rating > 0:
                self.db.execute(
                    "UPDATE knowledge SET disabled=0 WHERE episode_id=? AND kind='playbook'",
                    (episode_id,))
            # Same bookkeeping for replay traces used by, or recorded from, this run.
            for (tid,) in self.db.execute(
                    "SELECT trace_id FROM episode_traces WHERE episode_id=?", (episode_id,)).fetchall():
                if prev > 0:
                    self.db.execute("UPDATE traces SET successes=MAX(successes-1,0) WHERE id=?", (tid,))
                elif prev < 0:
                    self.db.execute("UPDATE traces SET failures=MAX(failures-1,0) WHERE id=?", (tid,))
                if rating > 0:
                    self.db.execute("UPDATE traces SET successes=successes+1 WHERE id=?", (tid,))
                elif rating < 0:
                    self.db.execute("UPDATE traces SET failures=failures+1 WHERE id=?", (tid,))
            if rating < 0:
                self.db.execute("UPDATE traces SET disabled=1 WHERE episode_id=?", (episode_id,))
            elif prev < 0 and rating > 0:
                self.db.execute("UPDATE traces SET disabled=0 WHERE episode_id=?", (episode_id,))
            self.db.commit()

    # -- knowledge ---------------------------------------------------------
    def add_knowledge(self, kind: str, scope: str, title: str, body: str,
                      source: str = "agent", episode_id: Optional[int] = None,
                      pinned: bool = False) -> int:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        scope = (scope or "general").strip() or "general"
        title = title.strip()[:160] or body.strip()[:80]
        body = body.strip()
        now = time.time()
        with self._lock:
            existing = self.db.execute(
                "SELECT id, body FROM knowledge WHERE kind=? AND lower(scope)=lower(?) "
                "AND lower(title)=lower(?)", (kind, scope, title)).fetchone()
            if existing:
                if kind != "playbook" and _norm(existing["body"]) == _norm(body):
                    return int(existing["id"])
                self.db.execute(
                    "UPDATE knowledge SET body=?, source=?, episode_id=COALESCE(?, episode_id), "
                    "disabled=0, updated_at=? WHERE id=?",
                    (body, source, episode_id, now, existing["id"]))
                self.db.commit()
                return int(existing["id"])
            cur = self.db.execute(
                "INSERT INTO knowledge(kind, scope, title, body, source, episode_id, pinned, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (kind, scope, title, body, source, episode_id, int(pinned), now, now))
            self.db.commit()
            return int(cur.lastrowid)

    def update_knowledge(self, kid: int, **fields) -> None:
        allowed = {"kind", "scope", "title", "body", "pinned", "disabled"}
        sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not sets:
            return
        if "kind" in sets and sets["kind"] not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        for flag in ("pinned", "disabled"):
            if flag in sets:
                sets[flag] = int(bool(sets[flag]))
        cols = ", ".join(f"{k}=?" for k in sets)
        with self._lock:
            self.db.execute(f"UPDATE knowledge SET {cols}, updated_at=? WHERE id=?",
                            (*sets.values(), time.time(), kid))
            self.db.commit()

    def delete_knowledge(self, kid: int) -> None:
        with self._lock:
            self.db.execute("DELETE FROM knowledge WHERE id=?", (kid,))
            self.db.execute("DELETE FROM episode_knowledge WHERE knowledge_id=?", (kid,))
            self.db.commit()

    def get_knowledge(self, kid: int) -> Optional[dict]:
        with self._lock:
            row = self.db.execute("SELECT * FROM knowledge WHERE id=?", (kid,)).fetchone()
        return dict(row) if row else None

    def list_knowledge(self, kind: Optional[str] = None, query: str = "",
                       limit: int = 500) -> list[dict]:
        sql = "SELECT * FROM knowledge"
        where, params = [], []
        if kind:
            where.append("kind=?")
            params.append(kind)
        if query:
            where.append("(title LIKE ? OR body LIKE ? OR scope LIKE ?)")
            params += [f"%{query}%"] * 3
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY scope COLLATE NOCASE, kind, updated_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, params)]

    def stats(self) -> dict:
        with self._lock:
            k = {r[0]: r[1] for r in self.db.execute(
                "SELECT kind, COUNT(*) FROM knowledge WHERE disabled=0 GROUP BY kind")}
            e = self.db.execute(
                "SELECT COUNT(*), SUM(rating>0), SUM(rating<0) FROM episodes").fetchone()
        return {"knowledge": k, "episodes": e[0] or 0, "thumbs_up": e[1] or 0,
                "thumbs_down": e[2] or 0}

    # -- recall ------------------------------------------------------------
    def _usable(self, row: sqlite3.Row | dict) -> bool:
        return not row["disabled"] and (row["failures"] - row["successes"]) <= DEMOTE_MARGIN

    def for_scopes(self, scopes: Iterable[str], exclude: Iterable[int] = (),
                   limit: int = 6) -> list[dict]:
        scopes = [s for s in scopes if s]
        if not scopes:
            return []
        excluded = set(exclude)
        with self._lock:
            rows = self.db.execute("SELECT * FROM knowledge WHERE disabled=0").fetchall()
        hits = [dict(r) for r in rows
                if r["id"] not in excluded and self._usable(r) and scope_matches(r["scope"], scopes)]
        hits.sort(key=lambda r: (-r["pinned"], -(r["successes"] - r["failures"]),
                                 {"lesson": 0, "playbook": 1, "fact": 2}[r["kind"]],
                                 -r["updated_at"]))
        return hits[:limit]

    def site_guide(self, domain: str) -> Optional[dict]:
        """The rules a scouting run wrote for this website, if any (disabled ones count too,
        so a guide you switched off is not silently written again)."""
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM knowledge WHERE source='recce' AND lower(scope)=lower(?) "
                "ORDER BY updated_at DESC LIMIT 1", (domain,)).fetchone()
        return dict(row) if row else None

    def search(self, text: str, exclude: Iterable[int] = (), limit: int = 6) -> list[dict]:
        words = keywords(text)
        if not words:
            return []
        excluded = set(exclude)
        with self._lock:
            if self.has_fts:
                q = " OR ".join(f'"{w}"' for w in words)
                rows = self.db.execute(
                    "SELECT k.* FROM knowledge_fts f JOIN knowledge k ON k.id = f.rowid "
                    "WHERE knowledge_fts MATCH ? AND k.disabled=0 ORDER BY bm25(knowledge_fts) "
                    "LIMIT ?", (q, limit * 3)).fetchall()
            else:
                clause = " OR ".join("(title LIKE ? OR body LIKE ? OR scope LIKE ?)" for _ in words)
                params = [p for w in words for p in (f"%{w}%",) * 3]
                rows = self.db.execute(
                    f"SELECT * FROM knowledge WHERE disabled=0 AND ({clause}) LIMIT ?",
                    (*params, limit * 3)).fetchall()
        out = [dict(r) for r in rows if r["id"] not in excluded and self._usable(r)]
        return out[:limit]

    def recall(self, task: str, scopes: Iterable[str], max_chars: int = 3000,
               exclude: Iterable[int] = ()) -> list[dict]:
        """Pinned items, then items for the current app/site, then items matching the task."""
        excluded = set(exclude)
        with self._lock:
            pinned = [dict(r) for r in self.db.execute(
                "SELECT * FROM knowledge WHERE pinned=1 AND disabled=0")]
        picked: list[dict] = []
        seen: set[int] = set(excluded)
        for item in pinned + self.search(task, excluded, limit=8) + self.for_scopes(scopes, excluded):
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            picked.append(item)
        out, used = [], 0
        for item in picked:
            cost = len(item["title"]) + len(item["body"]) + 30
            if used + cost > max_chars and out:
                continue
            out.append(item)
            used += cost
        return out

    # -- replay traces ---------------------------------------------------------
    def save_trace(self, task: str, scopes: list[str], steps: list[dict], episode_id: int) -> int:
        """Store the replayable steps of a run. The same request keeps one trace, newest wins."""
        norm = _norm(task)
        now = time.time()
        with self._lock:
            row = self.db.execute("SELECT id FROM traces WHERE task_norm=?", (norm,)).fetchone()
            if row:
                tid = int(row["id"])
                self.db.execute(
                    "UPDATE traces SET task=?, scopes=?, steps=?, episode_id=?, failures=0, disabled=0, "
                    "created_at=? WHERE id=?",
                    (task, json.dumps(sorted(set(scopes))), json.dumps(steps), episode_id, now, tid))
            else:
                tid = int(self.db.execute(
                    "INSERT INTO traces(task, task_norm, scopes, steps, episode_id, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (task, norm, json.dumps(sorted(set(scopes))), json.dumps(steps), episode_id, now),
                ).lastrowid)
            self.db.execute("INSERT OR IGNORE INTO episode_traces(episode_id, trace_id) VALUES (?,?)",
                            (episode_id, tid))
            # A thumbs-up given before the trace existed still counts.
            rating = self.db.execute("SELECT rating FROM episodes WHERE id=?", (episode_id,)).fetchone()
            if rating and rating["rating"] > 0:
                self.db.execute("UPDATE traces SET successes=MAX(successes, 1) WHERE id=?", (tid,))
            self.db.commit()
            return tid

    def _trace(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["steps"] = json.loads(d["steps"] or "[]")
        d["scopes"] = json.loads(d["scopes"] or "[]")
        d["trusted"] = d["successes"] > 0
        return d

    def find_traces(self, task: str) -> list[dict]:
        """Candidate traces for this request, best first: every trace recorded for the
        identical request, plus trusted traces (a run you rated 👍, or a replay of it that
        you rated 👍). The replay decider decides whether a trusted one really fits."""
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM traces WHERE disabled=0 AND failures < ?", (TRACE_MAX_FAILURES,)).fetchall()
        out = []
        for r in rows:
            t = self._trace(r)
            t["similarity"] = task_similarity(task, t["task"])
            if t["similarity"] >= 1.0 or t["trusted"]:
                out.append(t)
        out.sort(key=lambda t: (-t["similarity"], -t["trusted"], -t["successes"], -(t["created_at"] or 0)))
        return out

    def link_trace(self, episode_id: int, trace_id: int) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO episode_traces(episode_id, trace_id) VALUES (?,?)",
                            (episode_id, trace_id))
            self.db.execute("UPDATE traces SET last_used=? WHERE id=?", (time.time(), trace_id))
            self.db.commit()

    def trace_missed(self, trace_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE traces SET failures=failures+1 WHERE id=?", (trace_id,))
            self.db.commit()

    def list_traces(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM traces ORDER BY created_at DESC").fetchall()
        return [self._trace(r) for r in rows]

    def delete_trace(self, trace_id: int) -> None:
        with self._lock:
            self.db.execute("DELETE FROM traces WHERE id=?", (trace_id,))
            self.db.execute("DELETE FROM episode_traces WHERE trace_id=?", (trace_id,))
            self.db.commit()

    # -- decision statistics ------------------------------------------------------
    def log_decision(self, decider: str, executed: bool = False, error: bool = False,
                     ms: int = 0, input_tokens: int = 0) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO decision_stats(decider) VALUES (?)", (decider,))
            self.db.execute(
                "UPDATE decision_stats SET proposals=proposals+?, executed=executed+?, errors=errors+?, "
                "total_ms=total_ms+?, input_tokens=input_tokens+? WHERE decider=?",
                (0 if error else 1, int(executed), int(error), int(ms), int(input_tokens), decider))
            self.db.commit()

    def decision_stats(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM decision_stats ORDER BY decider")]

    def mark_used(self, episode_id: int, ids: Iterable[int]) -> None:
        ids = list(ids)
        if not ids:
            return
        with self._lock:
            for kid in ids:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO episode_knowledge(episode_id, knowledge_id) VALUES (?,?)",
                    (episode_id, kid))
                if cur.rowcount:
                    self.db.execute("UPDATE knowledge SET uses=uses+1 WHERE id=?", (kid,))
            self.db.commit()


def format_knowledge(items: list[dict]) -> str:
    """Render recalled memory for the prompt, grouped by scope."""
    if not items:
        return ""
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(it["scope"], []).append(it)
    lines = []
    for scope, its in groups.items():
        lines.append(f"## {scope}")
        for it in its:
            if it["kind"] == "playbook":
                lines.append(f"- Playbook: {it['title']}\n" + "\n".join(
                    "    " + ln for ln in it["body"].splitlines() if ln.strip()))
            elif it["kind"] == "lesson":
                lines.append(f"- Lesson: {it['body']}")
            elif "\n" in it["body"].strip():  # a site guide: one rule per line
                lines.append(f"- {it['title']}\n" + "\n".join(
                    "    " + ln.strip() for ln in it["body"].splitlines() if ln.strip()))
            else:
                lines.append(f"- {it['body']}")
    return "\n".join(lines)
