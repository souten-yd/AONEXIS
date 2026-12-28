"""目的: 交代・戻すの入れ替え（standby/swap.py）が、どこで止まっても、次の起動で「元のまま」か「全部入れ替わった」のどちらか 1 つに決まること。
評価: 支度の途中・名前の変更の 1 つ 1 つ・初めての起動の途中・元へ戻す途中の全部で止め、起動し直した後の中身を、元か新しい方と 1 バイトずつ比べる。書きかけ（-wal）を失わない。
鍵は次の鍵へ替わり、前の鍵で封じた機械ごとの設定も開ける。作り直せるフォルダは新しい Project Lab へ引き継ぐ。
対象: feature:standby, file:backend/app/standby/swap.py, file:backend/app/security/crypto.py
根拠: 2026-12-28 の依頼「どの手順の間で落ちても、起動時に元へ戻るか先へ進むかが 1 通りに決まる事」。docs/design-standby.md の「交代」。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.security import crypto
from app.knowledge import access_gate, store
from app.standby import incoming, manifest, role, swap
from app.standby.snapshot import Item, blocks_of

HERE, THERE = Fernet.generate_key(), Fernet.generate_key()


class Killed(BaseException):
    """kill -9 の代わり。後始末の except（OSError・Exception）を通らない。"""


def make_db(path: Path, mark: str, users: dict[int, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        db.execute("CREATE TABLE mark (value TEXT)")
        db.executemany("INSERT INTO users VALUES (?, ?)", users.items())
        db.execute("INSERT INTO mark VALUES (?)", (mark,))
        db.commit()


def write_and_die(path: Path, mark: str) -> None:
    """書いた直後に kill -9 された形にする（書き込みは -wal だけにあり、本体にはまだ無い）。"""
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("INSERT INTO mark VALUES (?)", (mark,))
        db.commit()
        left = {side: Path(f"{path}{side}").read_bytes() for side in ("", "-wal")}
    for side, body in left.items():
        Path(f"{path}{side}").write_bytes(body)


def marks(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT value FROM mark")]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """控えのデータ一式（この機械の物）と、司令塔から届いた使える写し 1 つ。"""
    data, projects = tmp_path / "data", tmp_path / "CodeDEV"
    for module in (manifest, role, swap, crypto, incoming):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    for module in (manifest, swap):
        monkeypatch.setattr(module, "codedev_dir", lambda: projects)
    monkeypatch.setattr(manifest, "main_db", lambda: data / "control-deck.db")
    # Local epoch belongs to the synthetic box, never the actual application.
    monkeypatch.setattr(access_gate, "override_path", lambda: data / "knowledge/access_rules.json")
    monkeypatch.setattr("app.standby.snapshot.FREE_MARGIN", 0)
    crypto._fernet_material.cache_clear()
    make_db(data / "control-deck.db", "控え", {1: "other", 2: "owner"})
    make_db(data / "knowledge/general.sqlite3", "控えの知識", {})
    (data / "secret.key").write_bytes(HERE)
    for name, text in {"data/chat-uploads/here/a.txt": "控えの添付", "data/knowledge-storage.json": "{}", "data/nodes.json": "控えの機械", "CodeDEV/both/main.py": "控え", "CodeDEV/both/node_modules/x/i.js": "x",
                       "CodeDEV/only-here/a": "控えだけ"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (projects / "both" / "link").symlink_to("main.py")
    (projects / "outside").symlink_to(tmp_path)
    (data / "addon-lending").mkdir()
    (data / "addon-lending/borrowers.json").write_text(json.dumps({"borrowers": [{"id": "b", "approved_by": 2}, {"id": "c", "approved_by": 1}]}))
    role.update(role="standby", peer={"permit_id": "p", "name": "司令塔"})
    (data / "standby").mkdir(exist_ok=True)
    (data / swap.PERMITS).write_text(json.dumps({"peers": [{"id": "p", "approved_by": 2}]}))
    swap.peer_key().write_bytes(THERE)

    copy = data / "standby/copies/20261228-000000-aaaa"
    make_db(copy / "files/control-deck.db", "司令塔", {7: "owner"})
    make_db(copy / "files/knowledge/patents.sqlite3", "司令塔の特許", {})
    for name, text in {"chat-uploads/there/b.txt": "司令塔の添付", "@projects/both/main.py": "司令塔", "@projects/new/.git/HEAD": "ref"}.items():
        (copy / "files" / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / "files" / name).write_text(text)
    items = [Item("@projects/new/.git/refs/", 0, 0o755, 0, b"")]
    for file in sorted((copy / "files").rglob("*")):
        if file.is_file():
            items.append(Item(file.relative_to(copy / "files").as_posix(), file.stat().st_size, 0o600, 1_700_000_000, blocks_of(file)))
    (copy / "items").write_text("".join(item.line() + "\n" for item in items))
    (copy / "copy.json").write_text(json.dumps({"id": "aaaa", "made_at": 5.0, "bytes": 1, "epoch": 1, "name": "司令塔", "key": crypto.key_id(THERE), "home": "mac"}))
    yield tmp_path
    crypto._fernet_material.cache_clear()


def tree(root: Path) -> dict[str, bytes]:
    """User data only; omit standby records, local Knowledge activation epoch, and empty SQLite sidecars."""
    found = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder, name)
            rel = path.relative_to(root).as_posix()
            if not rel.startswith(("data/standby/", "CodeDEV/.aonexis-standby/")) and not rel.endswith("-shm") and rel != "data/knowledge/access_rules.asset-epoch":
                body = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
                if body or not rel.endswith("-wal"):
                    found[rel] = body
    return found


def prepare() -> None:
    swap.prepare(incoming.copies()[0], epoch=2, say=lambda _message: None, actor=2)


def assert_new(box: Path) -> None:
    data, projects = box / "data", box / "CodeDEV"
    assert marks(data / "control-deck.db") == ["司令塔"] and marks(data / "knowledge/patents.sqlite3") == ["司令塔の特許"]
    assert not (data / "knowledge/general.sqlite3").exists() and not (data / "knowledge-storage.json").exists() and not (data / "chat-uploads/here").exists()
    assert (data / "chat-uploads/there/b.txt").read_text() == "司令塔の添付" and (data / "nodes.json").read_text() == "控えの機械"
    assert (data / "secret.key").read_bytes() == THERE and (data / "secret.key").stat().st_mode & 0o777 == 0o600
    assert (projects / "both/main.py").read_text() == "司令塔" and (projects / "new/.git/refs").is_dir() and not (projects / "only-here").exists() and (projects / "outside").is_symlink()
    state = role.load()
    assert (state["role"], state["epoch"], state["home"]) == ("active", 2, "mac") and state["peer"]["name"] == "司令塔" and not role.owns_machine_rows()
    assert [row["approved_by"] for row in json.loads((data / "addon-lending/borrowers.json").read_text())["borrowers"]] == [7, 0]      # 同じ名前の人へ。居なければ貸さない
    assert json.loads((data / swap.PERMITS).read_text())["peers"][0]["approved_by"] == 7


def test_swap_puts_the_copy_in_place_and_keeps_the_old_data(box):
    """最後まで進めば写しの中身になり、元の物は残り、機械ごとの物は変わらない。"""
    sealed = crypto.encrypt_text("機械ごとの鍵")
    with closing(sqlite3.connect(box / "data/control-deck.db")) as open_db:      # まだ本体へ戻していない書き込み（-wal）
        open_db.execute("PRAGMA wal_autocheckpoint=0")
        open_db.execute("INSERT INTO mark VALUES ('書きかけ')")
        open_db.commit()
        before = tree(box)
        prepare()
        assert tree(box) == before                                                # 支度では、いまのデータに触らない
        swap.arm()
        swap.at_startup()
    assert_new(box)
    swap.started()
    assert swap.last()["result"] == "done" and swap.state() == {}
    kept = swap.kept()[0]
    assert marks(swap.kept_folder(kept["name"]) / "control-deck.db") == ["控え", "書きかけ"] and kept["from"] == "司令塔" and kept["bytes"] > 0
    crypto._fernet_material.cache_clear()                                         # 起動し直した
    assert crypto.current_key() == THERE and crypto.decrypt_text(sealed) == "機械ごとの鍵" and (box / "data" / crypto.PREVIOUS_KEYS).read_bytes().strip() == HERE
    assert (box / "CodeDEV/both/node_modules/x/i.js").exists() and os.readlink(box / "CodeDEV/both/link") == "main.py"
    swap.drop_kept(kept["name"])
    assert swap.kept() == [] and not list((box / "CodeDEV/.aonexis-standby/kept").glob("*"))


def test_unarmed_preparation_is_thrown_away(box):
    """押し切る前に止まったら、起動し直しても元のまま。支度の残りは消える。"""
    before = tree(box)
    prepare()
    swap.at_startup()
    assert tree(box) == before and swap.state() == {} and not (box / "data/standby/next").exists()
    (box / "data/standby/next/chat-uploads").mkdir(parents=True)                  # 並べている途中（記録を書く前）で落ちた
    swap.at_startup()
    assert tree(box) == before and not (box / "data/standby/next").exists()


def _count(monkeypatch, stop_at: int) -> list[str]:
    """名前の変更と記録のたびに数え、stop_at 回目の直前で止める。"""
    done: list[str] = []
    for name in ("_move", "_write"):
        real = getattr(swap, name)

        def counted(*args, real=real, name=name):
            if len(done) == stop_at:
                raise Killed
            done.append(name)
            return real(*args)

        monkeypatch.setattr(swap, name, counted)
    return done


def _each_stop(box: Path, monkeypatch, start, check) -> int:
    """start の中の全部の手順の間で 1 回ずつ止め、起動し直して check する。"""
    saved = box.parent / f"{box.name}-saved"
    shutil.copytree(box, saved, symlinks=True)
    for stop in range(200):
        shutil.rmtree(box)
        shutil.copytree(saved, box, symlinks=True)
        with monkeypatch.context() as patch:
            _count(patch, stop)
            try:
                start()
            except Killed:
                pass
            else:
                return stop
        swap.at_startup()
        check()
    raise AssertionError("手順が終わらない")


def test_every_stop_while_placing_goes_forward(box, monkeypatch):
    """置いている途中のどこで止まっても、起動し直せば全部が入れ替わる。"""
    prepare()
    swap.arm()
    count = _each_stop(box, monkeypatch, swap.at_startup, lambda: assert_new(box) if swap.state().get("step") == "started" else pytest.fail("先へ進んでいない"))
    assert count > 15


def test_every_stop_while_returning_goes_back(box, monkeypatch):
    """初めての起動が終わる前に止まったら元へ戻る。戻す途中のどこで止まっても、元の中身と 1 バイトも違わない。"""
    write_and_die(box / "data/control-deck.db", "書きかけ")
    prepare()
    before = tree(box)
    assert before["data/control-deck.db-wal"]
    swap.arm()
    swap.at_startup()
    make_db(box / "data/knowledge/general.sqlite3", "初めての起動が作った空の知識", {})
    write_and_die(box / "data/control-deck.db", "初めての起動の書き込み")

    def back() -> None:
        assert tree(box) == before and swap.state() == {} and swap.last()["result"] == "returned" and role.load()["role"] == "standby"
        assert not (box / "data/standby/next").exists()

    assert _each_stop(box, monkeypatch, swap.at_startup, back) > 15
    back()


def test_a_failure_to_move_returns_to_the_old_data(box, monkeypatch):
    """ファイルを動かせない（空きが無い・権限）ときは、その場で元へ戻して起動する。"""
    before = tree(box)
    prepare()
    swap.arm()
    real, seen = swap._move, []

    def fails(source: Path, target: Path) -> None:
        seen.append(source)
        if len(seen) == 6:
            raise PermissionError("書けない")
        real(source, target)

    monkeypatch.setattr(swap, "_move", fails)
    swap.at_startup()
    assert tree(box) == before and swap.last()["result"] == "returned"


def test_a_broken_copy_is_refused_before_anything_moves(box):
    """写しが壊れている・鍵が合わないときは、いまのデータに触る前に断る。"""
    before = tree(box)
    swap.peer_key().write_bytes(Fernet.generate_key())
    with pytest.raises(Exception, match="開く鍵"):
        prepare()
    swap.peer_key().write_bytes(THERE)
    file = incoming.copies()[0].file("chat-uploads/there/b.txt")
    file.write_text("壊れた")
    with pytest.raises(Exception, match="合いません"):
        prepare()
    assert tree(box) == before and swap.state() == {}


def test_many_stops_in_a_row_still_return_to_the_old_data(box, monkeypatch):
    """置いている途中で 2 回落ち、初めての起動でも落ちたとき。書きかけ（-wal）が残っていても、元の中身へ戻る。"""
    write_and_die(box / "data/control-deck.db", "書きかけ")
    prepare()
    swap.arm()
    for stop in (3, 5):
        with monkeypatch.context() as patch:
            _count(patch, stop)
            with pytest.raises(Killed):
                swap.at_startup()
    swap.at_startup()
    write_and_die(box / "data/control-deck.db", "初めての起動")
    swap.at_startup()
    assert marks(box / "data/control-deck.db") == ["控え", "書きかけ"]


def test_knowledge_epoch_changes_only_on_actual_activation_and_return(box):
    """Normal standby transfer invalidates an old processing scope without editing the archive."""
    first = access_gate.asset_policy_snapshot()
    prepare()
    swap.at_startup()    # unarmed staging is never activation
    assert access_gate.asset_policy_snapshot() == first
    prepare()
    swap.arm()
    swap.at_startup()
    active = access_gate.asset_policy_snapshot()
    assert active[0] != first[0] and active[1] == first[1]
    with pytest.raises(store.KnowledgeError, match="資料の規則が変わった"):
        access_gate.verify_asset_policy(first, active)
    assert_new(box)
    # Returning user data is another activation, even for identical source rows.
    swap.at_startup()
    returned = access_gate.asset_policy_snapshot()
    assert len({first[0], active[0], returned[0]}) == 3
    assert returned[1] == first[1]
    access_gate.verify_asset_policy(returned, returned)
    assert marks(box / "data/knowledge/general.sqlite3") == ["控えの知識"]
    assert swap.last()["result"] == "returned"


def test_knowledge_activation_epoch_is_machine_local(box):
    """The fence never becomes part of a transferable snapshot or old-user-data archive."""
    access_gate.asset_policy_snapshot()
    assert manifest.classify("knowledge/access_rules.asset-epoch").kind == "own"
    prepare()
    swap.arm()
    assert not any(entry["path"] == "knowledge/access_rules.asset-epoch" for entry in swap._entries())


def test_knowledge_epoch_persists_after_completed_activation(box):
    """Successful activation retires prior scopes but ordinary restart keeps the new epoch."""
    initial = access_gate.asset_policy_snapshot()
    prepare()
    swap.arm()
    swap.at_startup()
    active = access_gate.asset_policy_snapshot()
    assert active[0] != initial[0]
    swap.started()
    swap.at_startup()
    assert access_gate.asset_policy_snapshot() == active
    assert_new(box)


def test_knowledge_epoch_write_failure_does_not_activate(box, monkeypatch):
    """Do not move a prepared dataset unless the activation fence can be persisted."""
    initial = access_gate.asset_policy_snapshot()
    before = tree(box)
    prepare()
    swap.arm()

    def disk_problem():
        raise store.KnowledgeError("資料の規則の版を更新できません")

    monkeypatch.setattr(access_gate, "invalidate_for_storage_activation", disk_problem)
    with pytest.raises(store.KnowledgeError, match="版を更新できません"):
        swap.at_startup()
    assert tree(box) == before and swap.state()["step"] == "armed"
    assert access_gate.asset_policy_snapshot() == initial
