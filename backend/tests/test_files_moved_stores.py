"""目的: 設定で data の外へ移した守る資料と秘密（ナレッジの保存先・本体の DB・CLI のログイン）を、Files の全部の口が見せず、書かないこと。
  設定が変わったら、起動し直さなくても効くこと。置き場を正しく使う側（ナレッジ）と、隣の物は、今までどおり使えること。
評価: 本物の設定（knowledge-storage.json と環境変数）で置き場を移し、読む・書く・消す・写す・固める・探すの口を 1 つずつ呼んで、断りと、中身がそのままなことを見る。
対象: feature:files, file:backend/app/files/service.py, file:backend/app/knowledge/storage.py
根拠: 2026-12-28 の「機械の間の写し」の評価。ナレッジの置き場を許可ルートの中へ移すと、守る資料の原本が Files から読めた。
"""
from __future__ import annotations

import json
import os
import shutil

import pytest

from app.config import data_dir
from app.files import archives, tree
from app.files import service as files
from app.knowledge import storage, store
from app.platforms import host
from tests.conftest import _sandbox


@pytest.fixture
def base():
    folder = _sandbox / "moved"
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "disk").mkdir(parents=True)
    (folder / "out").mkdir()
    (folder / "disk" / "memo.txt").write_text("ふつうの資料")
    storage.config_path().unlink(missing_ok=True)
    yield folder
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    shutil.rmtree(folder, ignore_errors=True)
    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)


def move_to(root) -> None:
    """ナレッジの保存先を足して、原本の置き場にする（./deck.sh knowledge-storage add-target・place と同じ）。"""
    root.mkdir(parents=True, exist_ok=True)
    cfg = storage.load()
    cfg["targets"]["disk"] = {"path": str(root), "label": "", "id": ""}
    cfg["placement"]["originals"] = "disk"
    storage.save(cfg)
    storage.init_target("disk")


def original(text: bytes = "守る資料".encode()) -> str:
    store.create_collection("moved")
    return store.put_blob("general", text, "application/pdf", role="original")


def closed(act) -> None:
    with pytest.raises(files.FileAccessError):
        act()


def test_no_mouth_of_files_reaches_the_moved_store(base):
    """目的: 移した先の中・そのもの・それを含むフォルダを、どの口でも扱えない。評価: 全部の口を呼び、終わりに原本がナレッジから読めることも見る。"""
    root = base / "disk" / "kb"
    move_to(root)
    digest = original()
    blob = store.blob_path(digest)
    assert blob.is_relative_to(root.resolve())
    memo, out = base / "disk" / "memo.txt", base / "out"
    archives.create(str(memo), str(out / "a.zip"))
    for path in (blob, root / storage.MARKER, root / "README.txt"):
        for act in (files.resolve, files.read_text, files.resolve_tree, files.delete, archives.inspect, tree.Pack, lambda path: tree.look(path, 0, 1000)):
            closed(lambda: act(str(path)))
        closed(lambda: files.write_text(str(path), "x"))
        closed(lambda: files.copy(str(path), str(out)))
        closed(lambda: files.rename(str(path), "x"))
    for folder in (root, root / "blobs", base / "disk"):                   # 置き場を含むフォルダも、まとめては扱えない
        for act in (lambda: files.copy(str(folder), str(out)), lambda: files.move(str(folder), str(out)), lambda: files.rename(str(folder), "x"),
                    lambda: files.delete(str(folder)), lambda: files.move_to_trash(str(folder), 1),
                    lambda: archives.create(str(folder), str(out / "x.zip")), lambda: tree.Pack(str(folder))):
            closed(act)
    for act in (lambda: files.list_dir(str(root)), lambda: files.make_directory(str(root / "new")), lambda: files.write_text(str(root / "new.txt"), "x"),
                lambda: files.copy(str(memo), str(root)), lambda: files.move(str(memo), str(root)), lambda: files.create_upload(str(root), "x", 1, False, 1),
                lambda: archives.create(str(memo), str(root / "x.zip")), lambda: archives.extract(str(out / "a.zip"), str(root / "x")),
                lambda: tree.destination(str(root)), lambda: tree.find(str(root), "資料")):
        closed(act)
    assert [os.path.basename(row["path"]) for row in tree.find(str(base), "資料")["found"]] == ["memo.txt"]
    assert sorted(one.name for one in out.iterdir()) == ["a.zip"]
    assert store.blob_path(digest).read_text() == "守る資料"
    assert files.read_text(str(memo)) == "ふつうの資料" and files.copy(str(memo), str(out))


def test_other_ways_to_write_the_path_are_closed_too(base):
    """目的: `..`・リンク・大文字小文字の違う道でも届かない。"""
    root = base / "disk" / "kb"
    move_to(root)
    digest = original()
    inside = store.blob_path(digest).relative_to(root.resolve())
    (base / "link").symlink_to(root)
    (base / "file-link").symlink_to(root / inside)
    ways = [base / "out" / ".." / "disk" / "kb" / inside, base / "link" / inside, base / "file-link"]
    if host.folds_case:
        ways += [base / "disk" / "KB" / inside, base / "DISK" / "Kb" / inside]
    for path in ways:
        closed(lambda: files.read_text(str(path)))
        closed(lambda: files.write_text(str(path), "x"))
    closed(lambda: files.list_dir(str(base / "link")))
    assert store.blob_path(digest).read_text() == "守る資料"


def test_a_link_as_the_store_hides_the_real_place(base):
    """目的: 保存先に選んだあとでリンクに替えても（別のディスクへ引っ越したとき）、リンクの先が見えない。"""
    root = base / "disk" / "kb"
    move_to(root)
    root.rename(base / "disk" / "real")
    root.symlink_to(base / "disk" / "real")
    closed(lambda: files.read_text(str(base / "disk" / "real" / storage.MARKER)))
    closed(lambda: files.delete(str(root)))


def test_a_change_of_the_setting_works_at_once(base):
    """目的: 起動し直さなくても、足した時から隠れ、外した時から見える。評価: 別のプロセス（deck.sh）が書いたのと同じに、ファイルだけを置き換える。"""
    root = base / "disk" / "later"
    root.mkdir()
    (root / "a.txt").write_text("a")
    upload = files.create_upload(str(root), "b.txt", 1, False, 1)["id"]
    files.append_upload(upload, 1, 0, b"b")
    trashed = files.move_to_trash(str(root / "a.txt"), 1)["id"]
    (root / "a.txt").write_text("a")
    assert files.read_text(str(root / "a.txt")) == "a"
    storage.config_path().write_text(json.dumps({"targets": {"disk": {"path": str(root)}}}))
    closed(lambda: files.read_text(str(root / "a.txt")))
    closed(lambda: files.complete_upload(upload, 1))              # 足す前に始めた物も、入らない
    closed(lambda: files.restore_trash(trashed, 1))
    files.cancel_upload(upload, 1)
    files.delete_trash(trashed, 1)
    storage.config_path().unlink()
    assert files.read_text(str(root / "a.txt")) == "a"


def test_a_shared_place_hides_only_what_belongs_to_the_store(base, monkeypatch):
    """目的: 許可ルートそのもの（NAS のマウント先など）を保存先にしたときは、置き場の物だけを隠し、隣の物は使える。"""
    root = base / "disk"
    monkeypatch.setattr(files, "allowed_roots", lambda: [root.resolve(), (base / "out").resolve()])
    move_to(root)
    digest = original()
    for name in ("general.sqlite3", "patents.sqlite3-wal", "news.sqlite3.moved-20261228-120000"):
        (root / name).write_text("x")
    (root / "backups").mkdir()
    for path in (store.blob_path(digest), root / storage.MARKER, root / "general.sqlite3", root / "patents.sqlite3-wal",
                 root / "news.sqlite3.moved-20261228-120000", root / "backups"):
        closed(lambda: files.resolve(str(path)))
    closed(lambda: files.write_text(str(root / "standards.sqlite3"), "x"))          # まだ無い DB を、先に作らせない
    closed(lambda: files.copy(str(root), str(base / "out")))
    assert files.read_text(str(root / "memo.txt")) == "ふつうの資料"
    files.make_directory(str(root / "写真"))
    assert {"memo.txt", "写真"} <= {row["name"] for row in files.list_dir(str(root))["entries"]}


def test_a_broken_setting_shows_nothing_and_says_why(admin_client, base):
    """目的: 保存先の設定を読めず、どこを隠すか分からないときは、見せない。評価: 口の答えが 403 で、理由が読める。"""
    for text in ("{", "[]", '{"targets": 1}'):
        storage.config_path().write_text(text)
        answer = admin_client.get("/api/v1/files/list", params={"path": str(base)})
        assert answer.status_code == 403 and "保存先の設定を読めない" in answer.json()["detail"], text


def test_the_main_database_and_logins_moved_by_the_environment(base, monkeypatch):
    """目的: 環境変数で data・ホームの外へ移した本体の DB と、Claude・Codex・gh のログインも見せない。"""
    places = {"db/aonexis.db": ("CONTROL_DECK_DB_URL", f"sqlite:///{base}/db/aonexis.db"), "claude/.credentials.json": ("CLAUDE_CONFIG_DIR", f"{base}/claude"),
              "codex/auth.json": ("CODEX_HOME", f"{base}/codex"), "gh/hosts.yml": ("GH_CONFIG_DIR", f"{base}/gh"),
              "xdg/gh/hosts.yml": ("XDG_CONFIG_HOME", f"{base}/xdg")}
    for name in (*places, "db/aonexis.db-wal", "db/memo.txt", "xdg/other.txt"):
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_text("x")
    assert files.read_text(str(base / "codex/auth.json")) == "x"
    for name, value in places.values():
        monkeypatch.setenv(name, value)
    for name in (*places, "db/aonexis.db-wal"):
        closed(lambda: files.read_text(str(base / name)))
        closed(lambda: files.copy(str((base / name).parent), str(base / "out")))
    assert files.read_text(str(base / "db/memo.txt")) == files.read_text(str(base / "xdg/other.txt")) == "x"


def test_the_box_and_the_teams_do_not_get_the_moved_store(base, monkeypatch):
    """目的: 同じ表を使う所（クラウドの CLI の箱・コンソールの作業フォルダ・チームに渡す資料）も、移した先を断る。"""
    from app.commander import team_attachments, teams, workdir
    from app.maintenance import cli_box

    root = base / "disk" / "kb"
    move_to(root)
    digest = original()
    monkeypatch.setattr(workdir, "roots", lambda: [base.resolve()])
    with pytest.raises(cli_box.BoxError):
        cli_box.guard([root], [])
    with pytest.raises(PermissionError):
        workdir.resolve_dir(str(root))
    with pytest.raises(teams.TeamError, match="資料に使えない場所"):
        team_attachments.classify([str(store.blob_path(digest))])
    cli_box.guard([base / "out"], [])
    assert workdir.resolve_dir(str(base / "out")) == (base / "out").resolve()
