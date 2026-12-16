"""UNWIRED synthetic contract; adapters must supply authorized workflow identity."""
import sqlite3

SCHEMA = """CREATE TABLE IF NOT EXISTS supplement_claim (
    reply_key TEXT PRIMARY KEY,
    job_key TEXT NOT NULL,
    expires_ms INTEGER NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)),
    claimed INTEGER NOT NULL DEFAULT 0 CHECK(claimed IN (0,1))
)"""


def initialize(db: sqlite3.Connection) -> None:
    db.execute(SCHEMA)


def register(db: sqlite3.Connection, reply: str, job: str, expires_ms: int) -> None:
    """A later/retried job cannot reset the original reply's authorization."""
    db.execute("INSERT OR IGNORE INTO supplement_claim VALUES (?, ?, ?, 0, 0)",
               (reply, job, expires_ms))


def claim(db: sqlite3.Connection, reply: str, job: str, now_ms: int) -> bool:
    """Use its own transaction; report success only after durable commit."""
    if db.in_transaction or type(now_ms) is not int or now_ms < 0:
        return False
    try:
        with db:
            result = db.execute(
                """UPDATE supplement_claim SET claimed=1
                   WHERE reply_key=? AND job_key=? AND expires_ms>?
                     AND cancelled=0 AND claimed=0""", (reply, job, now_ms))
        return result.rowcount == 1
    except sqlite3.Error:
        return False


def cancel(db: sqlite3.Connection, reply: str, job: str) -> None:
    db.execute("UPDATE supplement_claim SET cancelled=1 WHERE reply_key=? AND job_key=?",
               (reply, job))
