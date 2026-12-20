"""技能の台帳の JSON は、同時に書いても落ちない。

目的: 2 つの要求が同じ名前の一時ファイル（ledger-cache.json.tmp）を使い、片方の os.replace が
FileNotFoundError で 500 になっていた（2026-12-20 本番）。書き手ごとに一時ファイルを分ける。
"""
from __future__ import annotations

import json
import threading

from app.skills import ledger


def test_concurrent_writes_do_not_fail_and_leave_no_tmp(tmp_path):
    path = tmp_path / "ledger-cache.json"
    errors: list[BaseException] = []

    def write(n: int) -> None:
        try:
            for i in range(50):
                ledger._write_json(path, {"n": n, "i": i})  # noqa: SLF001
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert json.loads(path.read_text(encoding="utf-8"))["i"] == 49
    assert [p.name for p in tmp_path.iterdir()] == ["ledger-cache.json"]
