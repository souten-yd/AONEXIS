"""目的: 補足探索の永続単回予約を隔離 SQLite で検証。
対象: file:backend/app/workflows/research_gap_claim_prototype.py
"""
import concurrent.futures
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.workflows.research_gap_claim_prototype import cancel, claim, initialize, register


class Claims(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "scratch.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            initialize(self.db)
            register(self.db, "reply", "job", 200)

    def test_reconnect_retry_and_concurrent_workers_claim_only_once(self):
        def attempt(_):
            with sqlite3.connect(self.path) as worker:
                return claim(worker, "reply", "job", 100)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            self.assertEqual(sum(pool.map(attempt, range(12))), 1)
        with self.db:
            register(self.db, "reply", "replacement", 900)
        self.assertFalse(claim(self.db, "reply", "replacement", 120))
        self.assertFalse(claim(self.db, "reply", "job", 120))

    def test_cancel_expiry_foreign_and_invalid_time(self):
        self.assertFalse(claim(self.db, "reply", "other", 100))
        self.assertFalse(claim(self.db, "reply", "job", 200))
        self.assertFalse(claim(self.db, "reply", "job", True))
        with self.db:
            cancel(self.db, "reply", "job")
        self.assertFalse(claim(self.db, "reply", "job", 100))

    def test_ambiguous_db_and_nested_transaction_deny(self):
        self.db.execute("BEGIN")
        self.assertFalse(claim(self.db, "reply", "job", 100))
        self.db.rollback()
        with sqlite3.connect(":memory:") as missing_schema:
            self.assertFalse(claim(missing_schema, "reply", "job", 100))
