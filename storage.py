"""Durable SQLite store with migration support for the earlier bot's DB."""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from vk_core import Photo

UTC = timezone.utc


@contextmanager
def connection(path: str) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    try:
        with db:
            yield db
    finally:
        db.close()


class Store:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with connection(self.path) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
            CREATE TABLE IF NOT EXISTS users(
              user_id INTEGER PRIMARY KEY,
              paused INTEGER NOT NULL DEFAULT 0,
              delivery_blocked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS subscriptions(
              user_id INTEGER NOT NULL,
              tag TEXT NOT NULL,
              started_at INTEGER NOT NULL,
              archive_enabled INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(user_id, tag)
            );
            CREATE TABLE IF NOT EXISTS sent(
              user_id INTEGER NOT NULL,
              photo_key TEXT NOT NULL,
              tag TEXT NOT NULL,
              sent_at INTEGER NOT NULL,
              PRIMARY KEY(user_id, photo_key)
            );
            CREATE INDEX IF NOT EXISTS sent_user_time ON sent(user_id,sent_at);
            CREATE TABLE IF NOT EXISTS archives(
              tag TEXT PRIMARY KEY,
              created_at INTEGER NOT NULL,
              requested_through INTEGER NOT NULL,
              start_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scan_windows(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              tag TEXT NOT NULL,
              method TEXT NOT NULL,
              start_ts INTEGER NOT NULL,
              end_ts INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'pending',
              attempts INTEGER NOT NULL DEFAULT 0,
              error TEXT NOT NULL DEFAULT '',
              UNIQUE(tag,method,start_ts,end_ts)
            );
            CREATE INDEX IF NOT EXISTS scan_work ON scan_windows(status, start_ts, id);
            CREATE TABLE IF NOT EXISTS photos(
              tag TEXT NOT NULL,
              photo_key TEXT NOT NULL,
              owner_id INTEGER NOT NULL,
              photo_id INTEGER NOT NULL,
              photo_date INTEGER NOT NULL,
              source_url TEXT NOT NULL,
              access_key TEXT NOT NULL DEFAULT '',
              first_seen_at INTEGER NOT NULL,
              PRIMARY KEY(tag,photo_key)
            );
            CREATE INDEX IF NOT EXISTS photos_tag_date ON photos(tag,photo_date);
            CREATE TABLE IF NOT EXISTS monitor_state(
              tag TEXT PRIMARY KEY,
              last_success INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outbox(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              tag TEXT NOT NULL,
              random_id INTEGER NOT NULL,
              mode TEXT NOT NULL DEFAULT 'attachment',
              status TEXT NOT NULL DEFAULT 'pending',
              created_at INTEGER NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0,
              next_retry INTEGER NOT NULL DEFAULT 0,
              error TEXT NOT NULL DEFAULT '',
              UNIQUE(user_id,random_id)
            );
            CREATE TABLE IF NOT EXISTS outbox_items(
              outbox_id INTEGER NOT NULL,
              photo_key TEXT NOT NULL,
              PRIMARY KEY(outbox_id,photo_key)
            );
            CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(status,next_retry,id);
            """)
            # Add new columns without destroying v1 sent/subscriptions tables.
            for table, column, definition in (
                ("users", "delivery_blocked", "INTEGER NOT NULL DEFAULT 0"),
                ("subscriptions", "archive_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ):
                found = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
                if column not in found:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            con.execute("UPDATE scan_windows SET status='pending' WHERE status='running'")

    def subscribe(self, uid: int, tag: str, *, archive: bool, max_tags: int,
                  archive_from: int = 0) -> str:
        now = int(time.time())
        with connection(self.path) as con:
            con.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (uid,))
            old = con.execute("SELECT archive_enabled FROM subscriptions WHERE user_id=? AND tag=?",
                              (uid, tag)).fetchone()
            if old is None:
                count = con.execute("SELECT COUNT(*) FROM subscriptions WHERE user_id=?", (uid,)).fetchone()[0]
                if count >= max_tags:
                    return "max"
                con.execute("INSERT INTO subscriptions(user_id,tag,started_at,archive_enabled) VALUES(?,?,?,?)",
                            (uid, tag, now, int(archive)))
                action = "added"
            else:
                if archive and not old["archive_enabled"]:
                    con.execute("UPDATE subscriptions SET archive_enabled=1 WHERE user_id=? AND tag=?", (uid,tag))
                    action = "upgraded"
                else:
                    action = "exists"
            if archive:
                self._init_archive(con, tag, archive_from, now)
            return action

    @staticmethod
    def _init_archive(con: sqlite3.Connection, tag: str, start: int, now: int) -> None:
        existing = con.execute("SELECT 1 FROM archives WHERE tag=?", (tag,)).fetchone()
        if existing:
            return
        con.execute("INSERT INTO archives(tag,created_at,requested_through,start_at) VALUES(?,?,?,?)",
                    (tag, now, now, start))
        first = datetime.fromtimestamp(start, UTC)
        current = first
        while current.timestamp() < now:
            next_year = datetime(current.year + 1, 1, 1, tzinfo=UTC)
            end = min(int(next_year.timestamp()), now)
            for method in ("photos.search", "newsfeed.search"):
                con.execute("""INSERT OR IGNORE INTO scan_windows(tag,method,start_ts,end_ts,status)
                            VALUES(?,?,?,?,'pending')""", (tag,method,int(current.timestamp()),end))
            current = datetime.fromtimestamp(end, UTC)

    def unsubscribe(self, uid: int, tag: str) -> bool:
        with connection(self.path) as con:
            result = con.execute("DELETE FROM subscriptions WHERE user_id=? AND tag=?", (uid,tag))
            # Purge unsent outbox to respect unsubscribe; keep historical sent dedup.
            pending = con.execute("SELECT id FROM outbox WHERE user_id=? AND tag=? AND status='pending'",
                                  (uid,tag)).fetchall()
            for row in pending:
                con.execute("DELETE FROM outbox_items WHERE outbox_id=?", (row["id"],))
            con.execute("DELETE FROM outbox WHERE user_id=? AND tag=? AND status='pending'", (uid,tag))
            return result.rowcount > 0

    def list_subscriptions(self, uid: int) -> list[tuple[str,bool]]:
        with connection(self.path) as con:
            return [(r["tag"], bool(r["archive_enabled"])) for r in con.execute(
                "SELECT tag,archive_enabled FROM subscriptions WHERE user_id=? ORDER BY tag", (uid,))]

    def pause(self, uid: int, paused: bool) -> None:
        with connection(self.path) as con:
            con.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (uid,))
            con.execute("UPDATE users SET paused=? WHERE user_id=?", (int(paused),uid))

    def subscribe_status(self, uid: int, tag: str) -> dict | None:
        with connection(self.path) as con:
            s=con.execute("SELECT * FROM subscriptions WHERE user_id=? AND tag=?",(uid,tag)).fetchone()
            return dict(s) if s else None

    def all_tags(self) -> list[str]:
        with connection(self.path) as con:
            return [r[0] for r in con.execute("SELECT DISTINCT tag FROM subscriptions ORDER BY tag")]

    def has_subscribers(self, tag: str) -> bool:
        with connection(self.path) as con:
            return con.execute("SELECT 1 FROM subscriptions WHERE tag=? LIMIT 1",(tag,)).fetchone() is not None

    def next_window(self) -> dict | None:
        with connection(self.path) as con:
            # Ignore completed scans for hashtags without subscribers.
            row = con.execute("""SELECT w.* FROM scan_windows w
              WHERE w.status='pending' AND EXISTS
              (SELECT 1 FROM subscriptions s WHERE s.tag=w.tag)
              ORDER BY w.start_ts,w.id LIMIT 1""").fetchone()
            if not row:
                return None
            con.execute("UPDATE scan_windows SET status='running',attempts=attempts+1 WHERE id=?",(row["id"],))
            return dict(row)

    def save_photos(self, tag: str, photos: list[Photo]) -> None:
        now = int(time.time())
        with connection(self.path) as con:
            for p in photos:
                con.execute("""INSERT INTO photos(tag,photo_key,owner_id,photo_id,photo_date,
                  source_url,access_key,first_seen_at) VALUES(?,?,?,?,?,?,?,?)
                  ON CONFLICT(tag,photo_key) DO UPDATE SET
                  source_url=CASE WHEN excluded.source_url LIKE 'https://vk.com/wall%'
                    THEN excluded.source_url ELSE photos.source_url END,
                  access_key=CASE WHEN excluded.access_key != '' THEN excluded.access_key
                    ELSE photos.access_key END,
                  photo_date=CASE WHEN photos.photo_date=0 THEN excluded.photo_date
                    ELSE photos.photo_date END
                """,(tag,p.key,p.owner_id,p.photo_id,p.date,p.source_url,p.access_key,now))

    def finish_window(self, window_id: int, ok: bool, reason: str,
                      min_seconds: int) -> str:
        with connection(self.path) as con:
            w=con.execute("SELECT * FROM scan_windows WHERE id=?",(window_id,)).fetchone()
            if not w: return "missing"
            if ok:
                con.execute("UPDATE scan_windows SET status='done',error='' WHERE id=?",(window_id,))
                return "done"
            start,end=int(w["start_ts"]),int(w["end_ts"])
            if end-start >= min_seconds*2:
                pivot = start + (end-start)//2
                for a,b in ((start,pivot),(pivot,end)):
                    con.execute("""INSERT OR IGNORE INTO scan_windows
                      (tag,method,start_ts,end_ts,status) VALUES(?,?,?,?,'pending')""",
                      (w["tag"],w["method"],a,b))
                con.execute("UPDATE scan_windows SET status='split',error=? WHERE id=?",(reason[:220],window_id))
                return "split"
            con.execute("UPDATE scan_windows SET status='partial',error=? WHERE id=?", (reason[:220],window_id))
            return "partial"

    def fail_window(self, window_id: int, reason: str, *, fatal: bool) -> None:
        with connection(self.path) as con:
            w=con.execute("SELECT attempts FROM scan_windows WHERE id=?", (window_id,)).fetchone()
            if not w: return
            status='blocked' if fatal else ('partial' if w["attempts"] >= 3 else 'pending')
            con.execute("UPDATE scan_windows SET status=?,error=? WHERE id=?",
                        (status,reason[:220],window_id))

    def block_method(self, tag: str, method: str, reason: str) -> None:
        """Fail closed on an unsupported/forbidden API method; don't hammer it yearly."""
        with connection(self.path) as con:
            con.execute("""UPDATE scan_windows SET status='blocked',error=?
               WHERE tag=? AND method=? AND status IN ('pending','running')""",
               (reason[:220],tag,method))

    def retry_window_failures(self, tag: str) -> int:
        with connection(self.path) as con:
            c=con.execute("""UPDATE scan_windows SET status='pending',attempts=0,error=''
                         WHERE tag=? AND status IN ('blocked','partial')""",(tag,))
            return c.rowcount

    def archive_status(self, uid: int, tag: str) -> dict:
        with connection(self.path) as con:
            s=con.execute("SELECT * FROM subscriptions WHERE user_id=? AND tag=?",(uid,tag)).fetchone()
            agg=con.execute("""SELECT COUNT(*) AS found, MIN(NULLIF(photo_date,0)) AS earliest
                          FROM photos WHERE tag=?""", (tag,)).fetchone()
            windows={r["status"]:r["n"] for r in con.execute(
                "SELECT status,COUNT(*) AS n FROM scan_windows WHERE tag=? GROUP BY status",(tag,))}
            pending=con.execute("""SELECT COUNT(*) FROM photos p WHERE p.tag=?
                AND NOT EXISTS(SELECT 1 FROM sent z WHERE z.user_id=? AND z.photo_key=p.photo_key)
                AND NOT EXISTS(SELECT 1 FROM outbox_items i JOIN outbox o ON o.id=i.outbox_id
                   WHERE o.user_id=? AND o.status='pending' AND i.photo_key=p.photo_key)
                AND EXISTS(SELECT 1 FROM subscriptions sb WHERE sb.user_id=? AND sb.tag=p.tag
                            AND (sb.archive_enabled=1 OR p.photo_date>=sb.started_at))""",(tag,uid,uid,uid)).fetchone()[0]
            sent=con.execute("SELECT COUNT(*) FROM sent WHERE user_id=? AND tag=?",(uid,tag)).fetchone()[0]
            last=con.execute("SELECT last_success FROM monitor_state WHERE tag=?",(tag,)).fetchone()
            archive=con.execute("SELECT * FROM archives WHERE tag=?",(tag,)).fetchone()
            fails=con.execute("""SELECT method,start_ts,end_ts,error FROM scan_windows
                  WHERE tag=? AND status IN('partial','blocked') ORDER BY start_ts LIMIT 2""",(tag,)).fetchall()
            return {"subscribed": bool(s), "archive_enabled": bool(s["archive_enabled"]) if s else False,
                    "found": agg["found"],"earliest":agg["earliest"],"windows":windows,
                    "pending":pending,"sent":sent,"last_monitor":last[0] if last else None,
                    "archive":dict(archive) if archive else None,"failures":[dict(x) for x in fails]}

    def last_monitor(self, tag: str) -> int | None:
        with connection(self.path) as con:
            r=con.execute("SELECT last_success FROM monitor_state WHERE tag=?",(tag,)).fetchone()
            return r[0] if r else None

    def mark_monitor(self, tag: str, completed_through: int) -> None:
        with connection(self.path) as con:
            con.execute("""INSERT INTO monitor_state(tag,last_success) VALUES(?,?)
                     ON CONFLICT(tag) DO UPDATE SET last_success=MAX(last_success,excluded.last_success)""",
                     (tag,completed_through))

    def daily_count(self, uid: int) -> int:
        day=int(time.time()//86400*86400)
        with connection(self.path) as con:
            return con.execute("SELECT COUNT(*) FROM sent WHERE user_id=? AND sent_at>=?",(uid,day)).fetchone()[0]

    def available_users(self) -> list[int]:
        with connection(self.path) as con:
            return [r[0] for r in con.execute("""SELECT u.user_id FROM users u
                WHERE u.paused=0 AND u.delivery_blocked=0 AND
                (EXISTS(SELECT 1 FROM subscriptions s WHERE s.user_id=u.user_id) OR
                 EXISTS(SELECT 1 FROM outbox o WHERE o.user_id=u.user_id AND o.status='pending'))
                ORDER BY u.user_id""")]

    def queue_manual(self, uid: int, tag: str, photos: list[Photo], limit: int) -> int:
        """A one-shot user-initiated search; no subscription or new-post notifications."""
        self.save_photos(tag, photos)
        with connection(self.path) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)",(uid,))
            selected=[]
            for p in photos:
                if len(selected)>=limit: break
                sent=con.execute("SELECT 1 FROM sent WHERE user_id=? AND photo_key=?",(uid,p.key)).fetchone()
                reserved=con.execute("""SELECT 1 FROM outbox_items oi JOIN outbox o ON o.id=oi.outbox_id
                          WHERE o.user_id=? AND oi.photo_key=? AND o.status='pending'""",(uid,p.key)).fetchone()
                if not sent and not reserved and p.key not in selected:
                    selected.append(p.key)
            if not selected:
                return 0
            rnd=secrets.randbelow(2**31-1)+1
            cur=con.execute("""INSERT INTO outbox(user_id,tag,random_id,created_at)
                            VALUES(?,?,?,?)""",(uid,tag,rnd,int(time.time())))
            for key in selected:
                con.execute("INSERT INTO outbox_items(outbox_id,photo_key) VALUES(?,?)",(cur.lastrowid,key))
            return len(selected)

    def prepare_batch(self, uid: int, limit: int) -> int | None:
        """Atomically reserve eligible unsent photos, preferring oldest archive first."""
        now=int(time.time())
        with connection(self.path) as con:
            con.execute("BEGIN IMMEDIATE")
            outstanding=con.execute("SELECT id FROM outbox WHERE user_id=? AND status='pending'",(uid,)).fetchone()
            if outstanding:
                return outstanding[0]
            rows=con.execute("""SELECT p.photo_key,p.tag FROM photos p
             JOIN subscriptions s ON s.tag=p.tag AND s.user_id=?
             WHERE (s.archive_enabled=1 OR p.photo_date>=s.started_at)
             AND NOT EXISTS(SELECT 1 FROM sent t WHERE t.user_id=s.user_id AND t.photo_key=p.photo_key)
             AND NOT EXISTS(SELECT 1 FROM outbox_items oi JOIN outbox o ON o.id=oi.outbox_id
               WHERE o.user_id=s.user_id AND o.status='pending' AND oi.photo_key=p.photo_key)
             ORDER BY p.photo_date,p.photo_key LIMIT ?""",(uid,limit)).fetchall()
            if not rows:
                return None
            # Keep a message's photos under a single hashtag and no duplicate keys.
            tag=rows[0]["tag"]
            keys=list(dict.fromkeys(r["photo_key"] for r in rows if r["tag"]==tag))
            if not keys:
                return None
            rnd=secrets.randbelow(2**31-1)+1
            cur=con.execute("""INSERT INTO outbox(user_id,tag,random_id,created_at)
                            VALUES(?,?,?,?)""",(uid,tag,rnd,now))
            batch_id=cur.lastrowid
            for key in keys:
                con.execute("INSERT INTO outbox_items(outbox_id,photo_key) VALUES(?,?)",(batch_id,key))
            return int(batch_id)

    def load_batch(self, batch_id: int) -> dict | None:
        with connection(self.path) as con:
            b=con.execute("SELECT * FROM outbox WHERE id=?",(batch_id,)).fetchone()
            if not b: return None
            rows=con.execute("""SELECT p.* FROM outbox_items i
              JOIN photos p ON p.photo_key=i.photo_key AND p.tag=?
              WHERE i.outbox_id=? ORDER BY p.photo_date,p.photo_key""",(b["tag"],batch_id)).fetchall()
            return {**dict(b),"photos":[dict(x) for x in rows]}

    def next_due_batch(self, uid: int | None = None) -> int | None:
        with connection(self.path) as con:
            args=[int(time.time())]
            where=""
            if uid is not None:
                where=" AND o.user_id=?"
                args.append(uid)
            row=con.execute("""SELECT o.id FROM outbox o JOIN users u ON u.user_id=o.user_id
              WHERE o.status='pending' AND o.next_retry<=? AND u.paused=0
                AND u.delivery_blocked=0 """+where+" ORDER BY o.created_at,o.id LIMIT 1",args).fetchone()
            return int(row[0]) if row else None

    def set_batch_mode(self, batch_id: int, mode: str) -> None:
        with connection(self.path) as con:
            con.execute("UPDATE outbox SET mode=? WHERE id=? AND status='pending'",(mode,batch_id))

    def mark_batch_sent(self, batch_id: int) -> None:
        now=int(time.time())
        with connection(self.path) as con:
            con.execute("BEGIN IMMEDIATE")
            b=con.execute("SELECT * FROM outbox WHERE id=? AND status='pending'",(batch_id,)).fetchone()
            if not b: return
            keys=con.execute("SELECT photo_key FROM outbox_items WHERE outbox_id=?",(batch_id,)).fetchall()
            for r in keys:
                con.execute("INSERT OR IGNORE INTO sent(user_id,photo_key,tag,sent_at) VALUES(?,?,?,?)",
                            (b["user_id"],r["photo_key"],b["tag"],now))
            con.execute("UPDATE outbox SET status='sent',error='' WHERE id=?",(batch_id,))

    def retry_batch(self, batch_id: int, error: str, retry_after: int, *, block_user: bool=False) -> None:
        with connection(self.path) as con:
            con.execute("""UPDATE outbox SET attempts=attempts+1, next_retry=?,error=?
                        WHERE id=? AND status='pending'""",(int(time.time())+retry_after,error[:220],batch_id))
            if block_user:
                uid=con.execute("SELECT user_id FROM outbox WHERE id=?",(batch_id,)).fetchone()
                if uid:
                    con.execute("UPDATE users SET delivery_blocked=1 WHERE user_id=?",(uid[0],))

    def reset_delivery_block(self, uid: int) -> None:
        with connection(self.path) as con:
            con.execute("UPDATE users SET delivery_blocked=0 WHERE user_id=?",(uid,))
