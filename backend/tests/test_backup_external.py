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

import base64
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import external_drive
from app.database import backup
from app.standby import manifest
from tests.conftest import only_in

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
    backup._save(last={"ok": True, "good_at": noon - 86400, "at": noon - 86400}, set_at=noon - 86400)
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
    backup._save(drill={"ok": False, "at": night - 86400})
    assert backup.due(night) == "drill"                                        # 落ちた練習は、次の写しの後にもう一度
    backup._save(drill={"ok": False, "at": night - 1800})
    assert backup.due(night) == ""                                             # 写しがまだなら、続けて叩かない


def test_a_failed_scheduled_copy_notifies_and_does_not_raise(home, monkeypatch):
    backup.set_phrase()
    told = []
    monkeypatch.setattr(backup, "_notify", lambda title, body: told.append((title, body)))
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: False)
    result = backup.tick()
    assert result["ran"] == "run" and result["ok"] is False
    assert len(told) == 1 and "外付け" in told[0][1]


# ---- 2026-12-31 の別の組の評価で見つかった欠陥（根拠はどれも同じ。直す前は落ちる）

def _blocks(home) -> list:
    return sorted((path for path in home.drive.rglob("blocks/*/*") if path.is_file()), key=lambda path: (-path.stat().st_size, path.name))


def test_a_cut_off_block_is_written_again_without_being_told(home):
    """目的: 途中で切れた塊（0 バイト・半分）を、名前があるだけで使い回して「成功」と記録し続けない。
    評価: 変わっていないファイルの塊と、変わったファイルが指す塊の両方を切り詰め、次の回の後に全部戻せる事を見る。対象: backup._whole・_run。"""
    backup.set_phrase()
    backup.run()
    root, key = backup.store_root(), backup._key()
    names = {row[0]: backup._split(row[5]) for row in backup.read_copy(root, key, backup.copies(root)[0])[1]}
    backup._block_path(root, names[f"chat-uploads/{SECRET_NAME}/a.bin"][-1]).write_bytes(b"")          # 変わっていないファイル
    last = backup._block_path(root, names["control-deck.db"][-1])
    last.write_bytes(last.read_bytes()[:100])
    with closing(sqlite3.connect(home.data / "control-deck.db")) as db:                                # 最後の塊は変わらない書き方
        db.execute("UPDATE t SET body = ? WHERE id = 1", (os.urandom(3000),))
        db.commit()
    assert backup.run()["new_bytes"] > 0
    backup.restore_to(root, key, home.tmp / "back")
    assert (home.tmp / "back/data/chat-uploads" / SECRET_NAME / "a.bin").read_bytes() == SECRET_TEXT * 40_000


def test_the_drill_throws_away_broken_blocks_and_the_next_copy_repairs_them(home, monkeypatch):
    """目的: 大きさが同じまま壊れた塊（ディスクの劣化）を、毎月見つけるだけで終わらせず、次の回に直す。
    評価: 2 つの塊の 1 ビットを変え、練習が個数つきで落ち、塊が無くなり、次の回が書き直して、予定がもう一度練習を選び、合格する事を見る。
      外付けが抜けただけのときは、塊を捨てない。対象: backup._unreadable・_discard・drill・due。"""
    backup.set_phrase()
    backup.run()
    broken = _blocks(home)[:2]
    for block in broken:
        body = bytearray(block.read_bytes())
        body[500] ^= 1
        block.write_bytes(body)
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: False)
    with pytest.raises(backup.BackupError):
        backup._discard(home.drive / "AONEXIS/backups" / broken[0].parents[2].name, [block.name for block in broken])
    monkeypatch.setattr(external_drive, "mounted", lambda _drive: True)
    assert all(block.exists() for block in broken)
    with pytest.raises(backup.BackupError, match="2 個が、壊れている"):
        backup.drill()
    assert not any(block.exists() for block in broken)
    time.sleep(1.1)
    assert backup.run()["new_bytes"] > 0 and all(block.exists() for block in broken)
    assert backup.due() == "drill"
    assert backup.drill()["ok"] is True and backup.due() == ""


def test_the_drill_accepts_a_copy_made_after_the_key_was_replaced(home):
    """目的: 役の交代でこの機械の鍵が替わった後、戻せる写しに毎月「鍵が違います」と言わない。どの鍵でも開けない写しは、今までどおり見つける。
    評価: 鍵を 2 回替え（前の鍵は secret-previous.key に 1 行ずつ残る）、写しと練習が合格する事と、前の鍵が写しに無ければ落ちる事を見る。対象: backup._drill_key。"""
    from cryptography.fernet import Fernet

    backup.set_phrase()
    first = backup.keystore.unseal(backup.settings()["key"])
    old, older = Fernet.generate_key(), Fernet.generate_key()
    backup._save(key=Fernet(older).encrypt(first.encode()).decode())
    head = lambda **keys: {"keys": {name: base64.b64encode(value).decode() for name, value in keys.items()}}  # noqa: E731
    now = Fernet.generate_key()
    assert backup._drill_key(head(**{"secret.key": now, "secret-previous.key": old + b"\n" + older + b"\n"})) is True
    assert backup._drill_key(head(**{"secret.key": now, "secret-previous.key": old})) is False


def test_plain_leftovers_of_a_crash_are_swept_but_not_a_running_copy(home):
    """目的: 写しの途中で落ちたとき、平文の DB が内蔵に残り続けない。動いている写しの物は消さない。
    評価: 残り物を置き、動いている間（錠）は残り、終わっていれば手入れが消す事を見る。ほかの物の一時の置き場には触らない。
    対象: backup.sweep_work, file:backend/app/maintenance/service.py（LEFTOVERS）。"""
    from app.maintenance import service

    for name in ("backup-0123", "backup-drill-0123", "other"):
        (home.data / "tmp" / name).mkdir(parents=True)
        (home.data / "tmp" / name / "db").write_bytes(b"SQLite format 3\x00")
    with backup._lock:
        assert service.LEFTOVERS["backup_work"]() == 0
    assert service.LEFTOVERS["backup_work"]() == 2
    assert [path.name for path in (home.data / "tmp").iterdir()] == ["other"]


def test_a_full_drive_is_cleaned_first_and_the_kept_copies_stay(home, monkeypatch):
    """目的: 外付けが満杯になっても、いらない塊を片付けて自分で回復する。残すと決めた世代は減らさない。片付けても足りなければ、分かる文で止まる。
    評価: 置ける量に限りのある外付けを装い（書く所で ENOSPC）、前に落ちた回の塊で埋まった形から 1 回で写しが出来る事、前の日の写しが残って戻せる事、
      空きが作れないときは写しを消さずに落ちる事を見る。対象: backup._run（put）・prune。"""
    import errno

    limit = {"bytes": 1 << 60}
    real = backup._put

    def small_drive(path, data):
        if sum(item.stat().st_size for item in _on_drive(home)) + len(data) > limit["bytes"]:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        real(path, data)

    monkeypatch.setattr(backup, "_put", small_drive)
    backup.set_phrase()
    backup.run()
    root, key = backup.store_root(), backup._key()
    [first] = backup.copies(root)
    yesterday = (datetime.strptime(first, "%Y%m%d-%H%M%S") - timedelta(days=1)).strftime("%Y%m%d-%H%M%S")
    head = backup._open(key, (root / "copies" / f"{first}.copy").read_bytes(), first.encode())
    (root / "copies" / f"{yesterday}.copy").write_bytes(backup._seal(key, head, yesterday.encode()))
    (root / "copies" / f"{first}.copy").unlink()
    for number in range(4):                                                    # 前に落ちた回の塊
        name = f"{number:064x}"
        real(backup._block_path(root, name), os.urandom(BLOCK))
    limit["bytes"] = sum(item.stat().st_size for item in _on_drive(home)) + 1000
    (home.data / "chat-uploads" / SECRET_NAME / "b.bin").write_bytes(os.urandom(2 * BLOCK + 9))
    made = backup.run()
    assert set(backup.copies(root)) == {yesterday, made["copy"]}
    backup.restore_to(root, key, home.tmp / "new")
    backup.restore_to(root, key, home.tmp / "old", name=yesterday)
    limit["bytes"] = sum(item.stat().st_size for item in _on_drive(home)) + 1000
    (home.data / "chat-uploads" / SECRET_NAME / "c.bin").write_bytes(os.urandom(2 * BLOCK))
    with pytest.raises(backup.BackupError, match="いっぱい"):
        backup.run()
    assert set(backup.copies(root)) == {yesterday, made["copy"]} and "いっぱい" in backup.settings()["last"]["error"]
    backup.restore_to(root, key, home.tmp / "again")


def test_a_clock_that_went_back_does_not_stop_the_schedule_or_drop_the_new_copy(home, monkeypatch):
    """目的: 時計が進んでいた間の記録で、時計が追いつくまで写しも練習も止まらない。戻った後に作った写しが「古い物」として先に消えない。
    評価: 記録と写しの名前を 29 日先にし、予定が動く事と、次の写しがいちばん新しい名前になって残る事を見る。対象: backup.due・_copy_name。"""
    backup.set_phrase()
    now, real = time.time(), time.time
    only_in(monkeypatch, backup, "time", time=lambda: now + 29 * 86400)
    ahead = backup.run()["copy"]
    only_in(monkeypatch, backup, "time", time=real)
    noon = datetime.now().replace(hour=12, minute=0).timestamp()
    assert backup.due(noon) == "run"
    made = backup.run()["copy"]
    assert made > ahead and backup.copies(backup.store_root())[0] == made
    backup._save(drill={"ok": True, "at": now + 29 * 86400})
    assert backup.due() == "drill"


def test_the_plain_copy_goes_to_ram_where_there_is_room(home, monkeypatch, tmp_path):
    """目的: 変わった DB の平文の写しを、入るなら RAM に作り、内蔵への書き込みを減らす（Linux）。入らなければ data の中。どちらも後に残さない。外付けには置かない。
    評価: RAM の置き場と空きを差し替え、選ぶ場所と、写しの後に何も残らない事を見る。対象: backup._work_dir。"""
    from app.platforms.base import Memory

    ram = tmp_path / "ram"
    ram.mkdir()
    free = {"v": 64 << 30}
    monkeypatch.setattr(type(backup.host), "ram_dir", ram)
    monkeypatch.setattr(type(backup.host), "memory", lambda _self: Memory(total=free["v"], available=free["v"]))
    assert backup._work_dir(1 << 20).parent == ram / "control-deck"
    assert backup._work_dir(20 << 30).parent == home.data / "tmp"
    backup.set_phrase()
    backup.run()
    assert (ram / "control-deck").is_dir() and not any((ram / "control-deck").iterdir())
    assert not (home.data / "tmp").exists()
    free["v"] = 1 << 20
    assert backup._work_dir(1 << 20).parent == home.data / "tmp"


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
