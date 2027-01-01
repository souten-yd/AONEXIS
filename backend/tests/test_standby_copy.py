"""目的: 控えへの写し（standby/snapshot.py が作り、standby/incoming.py が受ける）が、中身を 1 バイトも違えず、変わった分だけを送り、途中で切れても続きから進むこと。
評価: 2 回目は変わった塊だけを頼む。同じファイルは前の世代と同じ実体を指す。止まった後は残りだけを頼む。書き込み中の SQLite も一貫した写しになる。写している間に変わったファイルは作り直す。
壊れた塊・壊れた DB・一覧に無い道は受けない。全部を確かめるまで「使える写し」にならない。残すのは 2 世代。
対象: feature:standby, file:backend/app/standby/snapshot.py, file:backend/app/standby/incoming.py
根拠: 2026-12-28 の依頼「途中で切れても続きから。全部の SHA-256 と quick_check が合ってから使える写しにする。2 世代残す」。docs/design-standby.md。
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from contextlib import closing

import pytest

from app.addons.lending import LendError
from app.standby import incoming, manifest, role, snapshot
from app.standby.snapshot import BLOCK, Changed, Snapshot

VIDEO = "chat-uploads/a/動画　1\u202f.bin"               # 全角の空白と、Mac の画面の写しの名前に入る空白


@pytest.fixture
def two(tmp_path, monkeypatch):
    """送る側（mac）と受ける側（pc）のデータ。1 つのプロセスなので、use で切り替える。"""
    where = {"at": tmp_path / "mac"}
    for module in (manifest, role, snapshot, incoming):
        monkeypatch.setattr(module, "data_dir", lambda: where["at"] / "data")
    monkeypatch.setattr(manifest, "codedev_dir", lambda: where["at"] / "CodeDEV")
    monkeypatch.setattr(manifest, "main_db", lambda: where["at"] / "data/control-deck.db")
    monkeypatch.setattr(manifest, "problem", lambda: "")
    monkeypatch.setattr(snapshot, "FREE_MARGIN", 0)
    monkeypatch.setattr("app.standby.facts", lambda: {"version": "v", "schema": "s", "key": "k", "epoch": 1, "name": "司令塔"})
    for name in ("mac", "pc"):
        (tmp_path / name / "data").mkdir(parents=True)
        (tmp_path / name / "CodeDEV").mkdir()

    class Two:
        mac, pc = tmp_path / "mac", tmp_path / "pc"

        def use(self, name: str) -> None:
            where["at"] = tmp_path / name

    two = Two()
    with closing(sqlite3.connect(two.mac / "data/control-deck.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body BLOB)")
        db.executemany("INSERT INTO t (body) VALUES (?)", [(os.urandom(4000),) for _ in range(1500)])
        db.commit()
    (two.mac / "data" / VIDEO).parent.mkdir(parents=True)
    (two.mac / "data" / VIDEO).write_bytes(os.urandom(3 * BLOCK + 7))
    (two.mac / "CodeDEV/app/.git/refs").mkdir(parents=True)
    (two.mac / "CodeDEV/app/空.txt").write_bytes(b"")
    (two.mac / "CodeDEV/app/run.sh").write_text("#!/bin/sh\n")
    (two.mac / "CodeDEV/app/run.sh").chmod(0o755)
    return two


async def receive(two, made: Snapshot, *, stop_after: int | None = None, finish: bool = True) -> tuple[incoming.Incoming, int]:
    """made を控えへ送る。stop_after 塊を送ったら止める（受ける側が落ちた形）。"""
    two.use("mac")
    lines = b"".join(made.lines())

    async def stream():
        for at in range(0, len(lines), 1000):                      # 行の途中で切れて届く
            yield lines[at:at + 1000]

    head, items = await incoming.read_manifest(stream())
    two.use("pc")
    copy, sent = incoming.begin(head, items), 0
    await copy.settled(20)
    while copy.state == "receiving" and (wanted := copy.missing(2)):
        two.use("mac")
        data = made.pack(wanted)
        two.use("pc")
        copy.put(data)
        copy.put(data)                                             # 返事が失われて送り直した分は、捨てるだけ
        sent += len(wanted)
        if stop_after is not None and sent >= stop_after:
            return copy, sent
    if copy.state == "receiving" and finish:
        incoming.finish(copy.id)
        await copy.settled(20)
    return copy, sent


def send(two, **options) -> tuple[incoming.Incoming, int]:
    two.use("mac")
    with Snapshot() as made:
        made.build()
        return asyncio.run(receive(two, made, **options))


def files(copy: incoming.Copy) -> dict[str, bytes]:
    root = copy.folder / "files"
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_first_copy_is_exact_and_the_next_sends_only_changes(two):
    """初めは全部、2 回目は変わった塊だけ。変わらないファイルは前の世代と同じ実体。3 回目で一番古い世代が消える。"""
    copy, sent = send(two)
    assert copy.state == "ready" and sent >= 9, copy.error
    first = copy.copy
    assert files(first)[VIDEO] == (two.mac / "data" / VIDEO).read_bytes() and first.file("@projects/app/.git/refs").is_dir() and files(first)["@projects/app/空.txt"] == b""
    assert first.file("@projects/app/run.sh").stat().st_mode & 0o777 == 0o755 and first.file(VIDEO).stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(two.mac / "data/control-deck.db")) as db:
        db.execute("UPDATE t SET body = ? WHERE id = 700", (os.urandom(4000),))
        db.commit()
        rows = db.execute("SELECT id, body FROM t").fetchall()
    second, sent = send(two)
    assert second.state == "ready" and 1 <= sent <= 3                               # 変わったページの塊と、先頭の塊だけ
    with closing(sqlite3.connect(second.copy.file("control-deck.db"))) as db:
        assert db.execute("SELECT id, body FROM t").fetchall() == rows
    assert second.copy.file(VIDEO).samefile(first.file(VIDEO)) and not second.copy.file("control-deck.db").samefile(first.file("control-deck.db"))
    third, sent = send(two)
    assert third.state == "ready" and sent == 0
    assert [copy.id for copy in incoming.copies()] == [third.copy.id, second.copy.id] and not first.folder.exists()
    assert not (two.mac / "data/standby/out").exists() or not list((two.mac / "data/standby/out").iterdir())


def test_unchanged_databases_are_not_copied_again(two, monkeypatch):
    """変わっていない DB は、写しも作らない（毎回 GB 単位を書かない）。頼まれたときだけ作る。"""
    send(two)
    two.use("mac")
    calls = []
    real = Snapshot._copy_db
    monkeypatch.setattr(Snapshot, "_copy_db", lambda self, file, number: (calls.append(file.name), real(self, file, number))[1])
    with Snapshot() as made:
        made.build()
        assert calls == []
        block = next(item for item in made.items if item.path == "control-deck.db").blocks[:32]
        assert snapshot.digest(made.read(block)) == block and calls == ["control-deck.db"]


def test_an_interrupted_copy_continues_from_what_arrived(two):
    """受ける側が落ちても、届いた塊は残り、次は残りだけを頼む。途中の写しは「使える写し」に出ない。"""
    _, total = send(two)
    (two.mac / "data" / VIDEO).write_bytes(os.urandom(5 * BLOCK))
    _, sent = send(two, stop_after=2)
    assert sent == 2 and len(incoming.copies()) == 1
    incoming.reset_for_tests()                                                      # 起動し直した
    copy, rest = send(two)
    assert copy.state == "ready" and rest == 3 and files(copy.copy)[VIDEO] == (two.mac / "data" / VIDEO).read_bytes()


def test_blocks_already_on_this_machine_are_used(two):
    """同じ道の同じ中身がこの機械にあれば、頼まない（戻すとき、司令塔の元の中身を使う）。"""
    (two.pc / "data/chat-uploads/a").mkdir(parents=True)
    (two.pc / "data" / VIDEO).write_bytes((two.mac / "data" / VIDEO).read_bytes()[:2 * BLOCK] + b"x")
    copy, _ = send(two)
    assert copy.state == "ready" and copy.received < sum(item.size for item in copy.items) - 2 * BLOCK + 1


def test_a_file_that_changes_while_sending_is_copied_aside(two):
    """書き込みが続くファイルは、目録と違うことに気づいて作り直し、次は手元へ写した物を送る。"""
    log = two.mac / "data/cloud-usage.jsonl"
    log.write_text("1\n")
    with Snapshot() as made:
        made.build()
        block = next(item for item in made.items if item.path == log.name).blocks
        log.write_text("2\n")
        with pytest.raises(Changed):
            made.read(block)
        made.build()
        block = next(item for item in made.items if item.path == log.name).blocks
        log.write_text("3\n")
        assert made.read(block) == b"2\n"


def test_a_list_rebuilt_while_sending_starts_a_new_copy(two):
    """目的: 送っている途中で目録を作り直しても、写しが最後まで届く。
    評価: 途中まで送った後にファイルが変わる → 作り直した目録は新しい受け取りになり、届いていた塊は送り直さず、中身は変わった後の物になる。
    根拠: 2027-01-01 実機の初めの写し（4.3 GB・46 秒）で、間に設定が 1 つ書き換わり、受ける側が前の目録の塊を頼んで KeyError で止まった。"""
    log = two.mac / "data/cloud-usage.jsonl"
    log.write_text("1\n")
    two.use("mac")
    with Snapshot() as made:
        first = made.build().id
        half, sent = asyncio.run(receive(two, made, stop_after=4))
        assert half.state == "receiving" and sent == 4
        log.write_text("22\n")
        two.use("mac")
        assert made.build().id != first
        copy, again = asyncio.run(receive(two, made))
        assert copy is not half and copy.state == "ready", copy.error
        assert again <= len({block for item in made.items for block in item.hashes()}) - sent + 1       # 変わった 1 つのほかは、届いた分を使う
        assert files(copy.copy)[log.name] == b"22\n"


def test_a_database_being_written_gives_a_consistent_copy(two):
    """書きかけ（-wal）のある DB も、確定した所までの一貫した写しになる。"""
    with closing(sqlite3.connect(two.mac / "data/control-deck.db")) as db:
        db.execute("INSERT INTO t (body) VALUES ('確定')")
        db.commit()
        db.execute("INSERT INTO t (body) VALUES ('まだ')")
        copy, _ = send(two)
    with closing(sqlite3.connect(copy.copy.file("control-deck.db"))) as db:
        assert [row[0] for row in db.execute("SELECT body FROM t ORDER BY id DESC LIMIT 1")] == ["確定"]


def test_broken_contents_never_become_a_usable_copy(two):
    """壊れた塊は受けない。届いた後で壊れたファイル・壊れた DB は、確かめで見つけて使わない。"""
    two.use("mac")
    with Snapshot() as made:
        made.build()
        data = bytearray(made.pack([made.items[0].blocks[:32]]))
        data[-1] ^= 1
        with pytest.raises(LendError, match="壊れています"):
            list(snapshot.unpack(bytes(data)))
        with pytest.raises(LendError, match="壊れています"):
            list(snapshot.unpack(bytes(data[:-5])))
    copy, _ = send(two, finish=False)
    victim = two.pc / "data/standby/incoming/files" / VIDEO
    body = bytearray(victim.read_bytes())
    body[0] ^= 1                                   # 中身は乱数。決まった字へ書き換えると、256 回に 1 回は元と同じになる
    victim.write_bytes(body)
    copy.run(copy.check)
    assert copy.state == "failed" and "合いません" in copy.error and incoming.copies() == []

    incoming.reset_for_tests()
    with (two.mac / "data/control-deck.db").open("r+b") as raw:                     # 元の DB がもう壊れている
        raw.seek(4096 * 3)
        raw.write(os.urandom(4096 * 4))
    copy, _ = send(two)
    assert copy.state == "failed" and incoming.copies() == []


@pytest.mark.parametrize("line", [
    '["../x",0,384,0,""]', '["nodes.json",0,384,0,""]', '["secret.key",0,384,0,""]', '["chat-uploads/a",5,384,0,""]', '["chat-uploads/a",-1,384,0,""]', "{}", "[1]", '["chat-uploads/a",0,384,0,"zz"]',
])
def test_a_manifest_outside_the_rules_is_refused(line):
    """目録の形が違う・写す物の一覧に無い道は、置く前に断る。"""
    async def stream():
        yield b'{"id":"a","files":1}\n' + line.encode() + b"\n"

    with pytest.raises(LendError) as refused:
        asyncio.run(incoming.read_manifest(stream()))
    assert refused.value.code == "invalid_manifest"


def test_projects_in_a_copy_without_projects_are_refused():
    """「プロジェクトは入っていない」と言う目録にプロジェクトの道があれば、断る（入れ替えのときに、置き去りになる）。"""
    async def stream(projects: bool):
        yield f'{{"id":"a","files":1,"projects":{str(projects).lower()}}}\n["@projects/a",0,384,0,""]\n'.encode()

    assert len(asyncio.run(incoming.read_manifest(stream(True)))[1]) == 1
    with pytest.raises(LendError) as refused:
        asyncio.run(incoming.read_manifest(stream(False)))
    assert refused.value.code == "invalid_manifest"


def test_a_cut_manifest_is_refused():
    """途中で切れた目録は、足りないと分かって断る（ファイルが消えたのと取り違えない）。"""
    async def stream():
        yield b'{"id":"a","files":2}\n["chat-uploads/a",0,384,0,""]\n'

    with pytest.raises(LendError, match="途中で切れて"):
        asyncio.run(incoming.read_manifest(stream()))


def test_a_full_disk_stops_before_writing(two, monkeypatch):
    """空きが足りなければ、送る前に理由を出す。前の写しは残る。"""
    send(two)
    (two.mac / "data" / VIDEO).write_bytes(os.urandom(2 * BLOCK))
    two.use("mac")
    with Snapshot() as made:
        made.build()
        monkeypatch.setattr(snapshot, "FREE_MARGIN", 1 << 60)
        copy, _ = asyncio.run(receive(two, made))
    assert copy.state == "failed" and "空き容量" in copy.error and len(incoming.copies()) == 1


def test_names_that_differ_only_in_case_keep_one(two, monkeypatch):
    """大文字と小文字を区別しないディスク（Mac）では、片方だけを置き、写せなかった数に数える。"""
    monkeypatch.setattr(incoming, "_same_name_folds", lambda: True)
    items = [snapshot.Item("@projects/a/README", 0, 0o600, 0, b""), snapshot.Item("@projects/a/readme", 0, 0o600, 0, b"")]
    two.use("pc")
    copy = incoming.Incoming({"id": "x", "files": 2}, items)
    copy.run(copy.plan)
    assert [item.path for item in copy.items] == ["@projects/a/README"] and copy.head["skipped"] == 1 and copy.state == "receiving"


def test_time_of_receipt_decides_the_newest(two):
    """同じ秒に 2 つ届いても、後から届いた方を新しい写しとして使う。"""
    for _ in range(3):
        copy, _ = send(two)
        assert incoming.copies()[0].id == copy.copy.id
    assert time.time() - incoming.copies()[0].head["received_at"] < 60
