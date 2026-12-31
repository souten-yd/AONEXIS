"""目的: 外付けへのバックアップ（database/backup.py）が、合言葉を決めるまで何も作らず、平文を外付けへ出さず、作った写しを合言葉だけで 1 バイトも違えずに戻せること。
評価: 合言葉が無い間は run が断り、外付けに何も出来ない。合言葉は決めた時の答えにだけ出て、設定・様子・外付けのどこにも残らない。
      外付けのどのファイルにも、元の中身・ファイル名が平文で入っていない。書き込み中の SQLite も一貫した写しになり、戻すと quick_check に通る。
      2 回目は変わった塊だけを書く。違う合言葉・1 バイト変えた塊・足りない塊は、理由つきで断る。戻す先が空でなければ断る。
      世代は毎日 7・毎週 4 で、指されなくなった塊だけが消える。外付けが見えない・選んでいないときは内蔵へ書かずに断る。
      戻す練習は本番の data を変えず、壊れた写しを見つける。予定（due）は、合言葉が無ければ動かず、失敗の直後に続けて叩かない。
対象: file:backend/app/database/backup.py, file:backend/app/monitoring/router.py, file:backend/app/maintenance/service.py
根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 3.2）と決定「外付けへの写しは、合言葉を利用者が決めるまで作らない。合言葉は 1 回だけ見せ、
      忘れたら写しは開けない。平文の写しは外付けへ出さない」。それまでのバックアップは手で作る平文の tar.gz だけで、定期・世代・検査・戻す練習が無かった。
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import external_drive
from app.database import backup
from app.standby import manifest

BLOCK = backup.BLOCK
SECRET_TEXT = b"KONO-NAKAMI-WA-HIMITSU-0123456789"
SECRET_NAME = "himitsu-no-namae"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """この機械の data と、外付けに見立てたフォルダ。"""
    data, drive = tmp_path / "data", tmp_path / "drive"
    data.mkdir()
    drive.mkdir()
    (tmp_path / "CodeDEV").mkdir()
    for module in (backup, manifest):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    monkeypatch.setattr(manifest, "codedev_dir", lambda: tmp_path / "CodeDEV")
    monkeypatch.setattr(manifest, "main_db", lambda: data / "control-deck.db")
    monkeypatch.setattr(manifest, "problem", lambda: "")
    monkeypatch.setattr(backup, "_drive", lambda: str(drive))
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: True)
    monkeypatch.setattr(backup, "SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})        # 試験を速く
    monkeypatch.setattr(backup, "_notify", lambda *_: None)
    with closing(sqlite3.connect(data / "control-deck.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body BLOB)")
        db.executemany("INSERT INTO t (body) VALUES (?)", [(os.urandom(3000),) for _ in range(1200)])
        db.commit()
    (data / "chat-uploads" / SECRET_NAME).mkdir(parents=True)
    (data / "chat-uploads" / SECRET_NAME / "a.bin").write_bytes(SECRET_TEXT * 40_000)          # 1.3 MB（2 塊）
    (data / "nodes.json").write_bytes(b'{"machines": ["' + SECRET_TEXT + b'"]}')              # この機械だけの物
    (data / "logs").mkdir()
    (data / "logs" / "app.log").write_bytes(SECRET_TEXT)                                       # 写さない物
    (tmp_path / "CodeDEV" / "app").mkdir()
    (tmp_path / "CodeDEV" / "app" / "run.sh").write_text("#!/bin/sh\n")
    (tmp_path / "CodeDEV" / "app" / "run.sh").chmod(0o755)

    class Home:
        pass

    home = Home()
    home.data, home.drive, home.tmp = data, drive, tmp_path
    return home


def _on_drive(home) -> list:
    return sorted(path for path in home.drive.rglob("*") if path.is_file())


def test_nothing_is_written_until_a_phrase_is_set(home):
    assert backup.due() == ""
    assert backup.status()["enabled"] is False
    with pytest.raises(backup.BackupError, match="合言葉"):
        backup.run()
    assert backup.tick() == {"ran": ""}
    assert _on_drive(home) == []


def test_the_phrase_is_shown_once_and_kept_nowhere(home):
    phrase = backup.set_phrase()
    assert len(phrase.replace("-", "")) == 32
    backup.run()
    for path in [home.data / "backup.json", *_on_drive(home)]:
        assert phrase.encode() not in path.read_bytes(), path
    assert phrase not in str(backup.status())
    assert "key" not in backup.status() and "salt" not in backup.status()
    with pytest.raises(backup.BackupError, match="12 字"):
        backup.set_phrase("mijikai")


def test_no_plain_content_or_names_reach_the_drive(home):
    backup.set_phrase("aikotoba wa nagai hou ga yoi")
    result = backup.run()
    assert result["files"] >= 4 and result["new_bytes"] > BLOCK
    files = _on_drive(home)
    assert len(files) > 3
    for path in files:
        body = path.read_bytes()
        assert SECRET_TEXT not in body and SECRET_NAME.encode() not in body and b"SQLite format 3" not in body, path
        assert SECRET_NAME not in str(path)


def test_restore_with_only_the_phrase_gives_back_every_byte(home):
    phrase = backup.set_phrase()
    with closing(sqlite3.connect(home.data / "control-deck.db")) as db:       # 書きかけ（-wal に残っている）も入る
        db.execute("INSERT INTO t (id, body) VALUES (99999, ?)", (b"saigo",))
        db.commit()
        backup.run()
    root = backup.store_root()
    backup.disable()                                                           # この機械の設定が無くても戻せる
    key = backup.open_store(root, phrase)
    found = backup.restore_to(root, key, home.tmp / "back")
    back = home.tmp / "back"
    assert (back / "data/chat-uploads" / SECRET_NAME / "a.bin").read_bytes() == SECRET_TEXT * 40_000
    assert (back / "data/nodes.json").read_bytes() == (home.data / "nodes.json").read_bytes()
    assert (back / "projects/app/run.sh").stat().st_mode & 0o777 == 0o755
    assert not (back / "data/logs").exists()
    assert found["databases"]["control-deck.db"]["check"] == "ok"
    with closing(sqlite3.connect(back / "data/control-deck.db")) as db:
        assert db.execute("SELECT count(*), max(id) FROM t").fetchone() == (1201, 99999)
    assert not (back / "data/control-deck.db-wal").exists()


def test_a_wrong_phrase_or_a_damaged_copy_is_refused_with_a_reason(home):
    backup.set_phrase("tadashii aikotoba desu")
    backup.run()
    root = backup.store_root()
    with pytest.raises(backup.BackupError, match="合言葉が違います"):
        backup.open_store(root, "chigau aikotoba desu")
    key = backup.open_store(root, "tadashii aikotoba desu")
    with pytest.raises(backup.BackupError, match="空ではありません"):
        backup.restore_to(root, key, home.data)
    block = max((path for path in (root / "blocks").rglob("*") if path.is_file()), key=lambda path: path.stat().st_size)
    body = bytearray(block.read_bytes())
    body[len(body) // 2] ^= 1
    block.write_bytes(body)
    with pytest.raises(backup.BackupError, match="開けません"):
        backup.restore_to(root, key, home.tmp / "back1")
    block.unlink()
    with pytest.raises(backup.BackupError, match="足りません"):
        backup.restore_to(root, key, home.tmp / "back2")
    with pytest.raises(backup.BackupError):                                    # 戻す練習も見つける
        backup.drill()
    assert backup.settings()["drill"]["ok"] is False


def test_the_second_copy_writes_only_what_changed(home):
    backup.set_phrase()
    first = backup.run()
    time.sleep(1.1)                                                            # 写しの名前は秒
    again = backup.run()
    assert again["new_bytes"] == 0 and again["copy"] != first["copy"]
    with closing(sqlite3.connect(home.data / "control-deck.db")) as db:
        db.execute("UPDATE t SET body = ? WHERE id = 7", (os.urandom(3000),))
        db.commit()
    time.sleep(1.1)
    third = backup.run()
    assert 0 < third["new_bytes"] <= 2 * BLOCK                                 # DB は 3.6 MB。変わった所の塊だけ
    assert backup.copies(backup.store_root()) == [third["copy"]]                # 同じ日の物は、新しい 1 つだけ残す


def test_generations_keep_seven_days_and_four_weeks(home):
    day = datetime(2026, 12, 28, 3, 0, 0)
    names = [(day - timedelta(days=n)).strftime("%Y%m%d-%H%M%S") for n in range(60)]
    names.append((day + timedelta(hours=5)).strftime("%Y%m%d-%H%M%S"))         # 同じ日の 2 つ目
    keep = backup.kept(names)
    assert len(keep) == 7 + 2                                                  # 4 週のうち、今週と先週の分は毎日の物と重なる（12/28 は月曜）
    assert {"20261220-030000", "20261213-030000"} <= keep
    assert names[-1] in keep and names[0] not in keep
    assert all(name in keep for name in names[1:7])


def test_prune_removes_old_copies_and_only_unreferenced_blocks(home, monkeypatch):
    backup.set_phrase()
    backup.run()
    root, key = backup.store_root(), backup._key()
    old = backup.copies(root)[0]
    (home.data / "chat-uploads" / SECRET_NAME / "a.bin").write_bytes(os.urandom(BLOCK + 5))
    monkeypatch.setattr(backup, "kept", lambda names: {max(names)})            # 新しい 1 つだけ残す
    time.sleep(1.1)
    backup.run()
    assert backup.copies(root) != [old] and len(backup.copies(root)) == 1
    before = sum(1 for path in (root / "blocks").rglob("*") if path.is_file())
    for path in (root / "blocks").rglob("*"):                                  # 1 時間より前に書いた事にする
        if path.is_file():
            os.utime(path, (time.time() - 7200,) * 2)
    backup.prune(root, key)
    after = sum(1 for path in (root / "blocks").rglob("*") if path.is_file())
    assert after == before - 2                                                 # 前の a.bin の 2 塊だけが消える
    backup.restore_to(root, key, home.tmp / "back")                            # 残った写しは、欠けずに戻せる


def test_no_drive_means_no_copy_and_nothing_on_the_internal_disk(home, monkeypatch):
    backup.set_phrase()
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: False)
    with pytest.raises(backup.BackupError, match="外付け"):
        backup.run()
    assert backup.settings()["last"]["ok"] is False and "外付け" in backup.status()["problem"]
    monkeypatch.setattr(backup, "_drive", lambda: "")
    with pytest.raises(backup.BackupError, match="内蔵へは作りません"):
        backup.run()
    assert _on_drive(home) == []
    assert not [path for path in home.data.rglob("*") if "backups" in path.parts]


def test_the_drill_opens_everything_and_leaves_the_live_data_alone(home):
    backup.set_phrase()
    backup.run()
    before = {path: path.stat().st_mtime_ns for path in home.data.rglob("*") if path.is_file() and path.name not in ("backup.json", "backup-seen.json")}
    result = backup.drill()
    assert result["ok"] and result["databases"] == 1 and result["rows"] == 1200 and result["blocks"] >= 5
    assert before == {path: path.stat().st_mtime_ns for path in before}
    assert not (home.data / "tmp").exists() or not any((home.data / "tmp").iterdir())
    assert backup.settings()["drill"]["copy"] == backup.settings()["last"]["copy"]


def test_the_schedule_waits_for_the_quiet_hours_and_does_not_hammer(home, monkeypatch):
    backup.set_phrase()
    night = datetime(2026, 12, 28, 3, 0).timestamp()
    noon = datetime(2026, 12, 28, 12, 0).timestamp()
    assert backup.due(night) == "run"                                          # まだ 1 つも無い
    backup._save(last={"ok": True, "good_at": noon - 86400, "at": noon - 86400})
    assert backup.due(noon) == ""                                              # 24 時間たったが、昼は待つ
    assert backup.due(night + 86400) == "run"
    assert backup.due(noon + 13 * 3600) == "run"                               # 36 時間を過ぎたら、時刻を待たない
    backup._save(last={"ok": False, "good_at": night - 2 * 86400, "at": night - 600, "error": "x"})
    assert backup.due(night) == ""                                             # 失敗の 10 分後には叩かない
    assert backup.due(night + 3600) == "run"
    backup._save(last={"ok": True, "good_at": night - 3600, "at": night - 3600}, set_at=night - 40 * 86400, drill={})
    assert backup.due(night) == "drill"                                        # 30 日たてば、戻す練習
    backup._save(drill={"ok": True, "at": night - 86400})
    assert backup.due(night) == ""


def test_a_failed_scheduled_copy_notifies_and_does_not_raise(home, monkeypatch):
    backup.set_phrase()
    told = []
    monkeypatch.setattr(backup, "_notify", lambda title, body: told.append((title, body)))
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: False)
    result = backup.tick()
    assert result["ran"] == "run" and result["ok"] is False
    assert len(told) == 1 and "外付け" in told[0][1]


def test_the_api_returns_the_phrase_once_and_needs_the_permission(home, admin_client, client):
    from tests.conftest import CSRF_HEADERS

    assert admin_client.get("/api/v1/system/backups").json()["enabled"] is False
    assert admin_client.post("/api/v1/system/backups/run", headers=CSRF_HEADERS).status_code == 409
    made = admin_client.post("/api/v1/system/backups/phrase", json={}, headers=CSRF_HEADERS)
    assert made.status_code == 200 and len(made.json()["phrase"]) == 39 and made.json()["enabled"] is True
    later = admin_client.get("/api/v1/system/backups").json()
    assert "phrase" not in later and made.json()["phrase"] not in str(later)
    job_id = admin_client.post("/api/v1/system/backups/run", headers=CSRF_HEADERS).json()["job_id"]
    for _ in range(200):
        job = admin_client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert job["status"] == "succeeded", job
    assert admin_client.get("/api/v1/system/backups").json()["last"]["ok"] is True and len(_on_drive(home)) > 3
    assert admin_client.post("/api/v1/system/backups/phrase", json={"phrase": "short"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.delete("/api/v1/system/backups", headers=CSRF_HEADERS).json()["enabled"] is False
    client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    assert client.get("/api/v1/system/backups").status_code == 401
