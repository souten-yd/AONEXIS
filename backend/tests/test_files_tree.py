"""目的: ファイルかフォルダ 1 つを丸ごと渡す・受け取る部品（files/tree.py）が、同じ中身を届け、見せない場所・リンク・外を指す道を通さず、
  途中で切れた物を本当の名前で置かないこと。
評価: 本物のフォルダを Pack で読み、receive で置いて、中身・日時・実行の印を見くらべる。届く側の試験は、tarfile で作った偽の中身を渡す。
  どの断りでも、入れ先に下の名前の物が残っていないことを見る。
対象: feature:files, file:backend/app/files/tree.py, file:backend/app/web_collector/save.py
根拠: 2026-12-28 利用者「推論PCのデータを読み出し・保存し、シームレスにつながっているように」。約束は docs/one-desk.md「機械の間の写し」。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import tarfile
import threading
import unicodedata

import pytest

from app.files import archives, tree
from app.files import service as files
from tests.conftest import _sandbox
from tests.machine import mac_only


@pytest.fixture
def place():
    """許した置き場の中の、写す元（from）と入れ先（to）。"""
    base = _sandbox / "tree"
    shutil.rmtree(base, ignore_errors=True)
    (base / "from").mkdir(parents=True)
    (base / "to").mkdir()
    yield base
    shutil.rmtree(base, ignore_errors=True)


def project(place):
    top = place / "from" / "研究　メモ"                       # 全角の空白もふつうの名前
    (top / "空のフォルダ").mkdir(parents=True)
    (top / "src").mkdir()
    (top / "src" / "run.sh").write_text("#!/bin/sh\n")
    (top / "src" / "run.sh").chmod(0o755)
    (top / "src" / "zero").write_bytes(b"")
    (top / ("長い名前" * 20 + ".txt")).write_text("長")
    (top / "data.bin").write_bytes(os.urandom(3 * 1024 * 1024 + 17))
    os.utime(top / "data.bin", (1_700_000_000, 1_700_000_000))
    os.utime(top / "src", (1_600_000_000, 1_600_000_000))
    return top


def sent(path) -> bytes:
    pack = tree.Pack(str(path))
    try:
        return pack.read(pack.size, 0)
    finally:
        pack.close()


def fake(*members, name="届いた物", folder=True, count=None, size=None, **card) -> io.BytesIO:
    """members は (名前, 中身 か None〔フォルダ〕 か [tar の種類])。案内の数と大きさは、言わなければ合わせる。"""
    rows, total = [], 0
    for label, content in members:
        info = tarfile.TarInfo(label)
        data = content if isinstance(content, bytes) else b""
        if content is None:
            info.type = tarfile.DIRTYPE
        elif not isinstance(content, bytes):
            info.type, info.linkname = content[0], "/etc/passwd"
        info.size = len(data)
        total += len(data)
        rows.append((info, data))
    folders = sum(content is None for _, content in members)
    note = json.dumps({"name": name, "folder": folder, "files": (len(members) if count is None else count) - folders, "folders": folders,
                       "bytes": total if size is None else size, "skipped": [], "skipped_count": 0, **card}).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        head = tarfile.TarInfo("card.json")
        head.size = len(note)
        tar.addfile(head, io.BytesIO(note))
        for info, data in rows:
            tar.addfile(info, io.BytesIO(data))
    out.seek(0)
    return out


def refused(place, stream, *, match) -> None:
    with pytest.raises(files.FileAccessError, match=match):
        tree.receive(stream, place / "to", "t")
    assert list((place / "to").iterdir()) == []


# ---------------------------------------------------------------- 渡す → 受け取る
def test_a_folder_arrives_as_it_was(place):
    """中身・日時・実行の印・空のフォルダが、そのまま届く。元は残る。"""
    top = project(place)
    result = tree.receive(io.BytesIO(sent(top)), place / "to", "t")
    made = place / "to" / "研究　メモ"
    assert result["path"] == str(made) and (result["files"], result["folders"], result["skipped_count"]) == (4, 3, 0)
    assert result["bytes"] == sum(one.stat().st_size for one in top.rglob("*") if one.is_file())
    for one in top.rglob("*"):
        there = made / one.relative_to(top)
        assert there.is_dir() == one.is_dir() and (one.is_dir() or there.read_bytes() == one.read_bytes()), one
    assert (made / "data.bin").stat().st_mtime == 1_700_000_000 and (made / "src").stat().st_mtime == 1_600_000_000
    assert os.access(made / "src" / "run.sh", os.X_OK) and not os.access(made / "data.bin", os.X_OK)
    assert [one.name for one in (place / "to").iterdir()] == ["研究　メモ"]


def test_it_reads_the_same_from_any_position(place):
    """どこから・どの長さで読んでも同じ続きになる（切れても続きから送れる）。ふつうの tar としても読める。"""
    pack = tree.Pack(str(project(place)))
    whole = pack.read(pack.size + 100, 0)
    assert len(whole) == pack.size and len(whole) % 512 == 0
    for step in (1000, 70_001):
        assert b"".join(pack.read(step, at) for at in range(0, pack.size, step)) == whole
    assert tree.Pack(str(place / "from" / "研究　メモ")).tag == pack.tag
    with tarfile.open(fileobj=io.BytesIO(whole)) as tar:
        assert tar.getnames()[:3] == ["card.json", "data", "data/data.bin"]
    pack.close()


def test_the_same_name_gets_a_number_instead_of_overwriting(place):
    one = place / "from" / "結果.tar.gz"
    one.write_bytes(b"new")
    (place / "to" / "結果.tar.gz").write_bytes(b"old")
    names = [os.path.basename(tree.receive(io.BytesIO(sent(one)), place / "to", "t")["path"]) for _ in range(2)]
    assert names == ["結果 (2).tar.gz", "結果 (3).tar.gz"] and (place / "to" / "結果.tar.gz").read_bytes() == b"old"
    folder = place / "from" / "v1.2"
    folder.mkdir()
    (place / "to" / "v1.2").symlink_to("/nowhere")                      # どこかを指すリンクも、使われている名前
    assert tree.receive(io.BytesIO(sent(folder)), place / "to", "t")["path"].endswith("/v1.2 (2)")


def test_links_and_special_files_are_left_out_and_reported(place):
    top = place / "from" / "p"
    (top / "sub").mkdir(parents=True)
    (top / "ok").write_text("ok")
    (top / "sub" / "secret").symlink_to("/etc/passwd")
    (top / "outside").symlink_to("/etc")
    os.mkfifo(top / "pipe")
    (top / "a\\b").write_text("x")
    (top / f"{tree.BOX}9").mkdir()
    result = tree.receive(io.BytesIO(sent(top)), place / "to", "t")
    assert sorted(row["path"] for row in result["skipped"]) == sorted(["sub/secret", "outside", "pipe", "a\\b", f"{tree.BOX}9"]) and result["skipped_count"] == 5
    assert {row["path"]: row["why"] for row in result["skipped"]}["outside"] == "リンクです"
    assert sorted(one.name for one in (place / "to" / "p").rglob("*")) == ["ok", "sub"]
    (place / "from" / "link").symlink_to("/etc/passwd")
    with pytest.raises(files.FileAccessError):
        tree.Pack(str(place / "from" / "link"))


def test_unreadable_files_are_reported_not_silently_lost(place):
    top = place / "from" / "p"
    (top / "closed").mkdir(parents=True)
    (top / "closed" / "x").write_text("x")
    (top / "mine").write_text("x")
    (top / "mine").chmod(0)
    (top / "closed").chmod(0)
    try:
        pack = tree.Pack(str(top))
    finally:
        (top / "closed").chmod(0o700)
    assert {row["path"]: row["why"] for row in pack.card["skipped"]} == {"mine": "読めません", "closed": "読めません"}


# ---------------------------------------------------------------- 見せない場所
def test_hidden_places_are_neither_sent_nor_written(place, monkeypatch, tmp_path):
    """Files が断る場所は、名指しでも、中に含むフォルダでも渡さない。書けない名前では置かない。"""
    home = place / "from" / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id").write_text("key")
    monkeypatch.setattr(files.Path, "home", classmethod(lambda cls: home))
    for path in (home, home / ".ssh", home / ".ssh" / "id", "/etc", tmp_path, place / "from" / ".." / ".." / ".."):
        with pytest.raises(files.FileAccessError):
            tree.Pack(str(path))
    with pytest.raises(files.FileAccessError):
        tree.destination(str(home / ".ssh"))
    with pytest.raises(files.FileAccessError):                          # 起動の設定の名前で、置き場へ入れる
        tree.receive(fake(("data", b"evil"), name=".zshrc", folder=False), home, "t")
    with pytest.raises(files.FileAccessError):                          # フォルダごと入れて、中に書けない物を作る
        tree.receive(fake(("data", None), ("data/systemd", None), name=".config"), home, "t")
    assert sorted(one.name for one in home.iterdir()) == [".ssh"]


def parts(place):
    """作り直せる部品の入ったプロジェクト。"""
    top = place / "from" / "app"
    for name in ("src/main.py", "node_modules/pkg/index.js", "web/node_modules/pkg/index.js", ".venv/bin/python", "engine/target/debug/app", "dist/app.js",
                 "src/__pycache__/main.pyc", ".git/config"):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text(name)
    (top / "engine/target/CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55")
    (top / "venv").write_text("同じ名前のファイル")
    (top / "link").symlink_to(top / "node_modules")
    return top


def test_rebuildable_parts_are_left_out_without_being_read(place, monkeypatch):
    """目的: 除くと言われたら、作り直せる部品のフォルダは、送る側で中を一覧も開きもせずに除き、何を除いたかを伝える。
    評価: 除くフォルダの中を見たら失敗にする。作り直せると言い切れない dist と、同じ名前のファイルは残る。言わなければ、全部をそのまま写す。"""
    top = parts(place)
    whole = tree.receive(io.BytesIO(sent(top)), place / "to", "0" * 32)
    assert whole["rebuilt"] == [] and (place / "to" / "app" / "node_modules" / "pkg" / "index.js").is_file()

    real_list, real_open = os.listdir, os.open
    inside = re.compile(r"/(node_modules|\.venv|target|__pycache__)(/(?!CACHEDIR\.TAG)|$)")

    def watch(real):
        def call(path, *args, **kw):
            assert not (str(path).startswith(str(top)) and inside.search(str(path))), path
            return real(path, *args, **kw)
        return call

    with monkeypatch.context() as patch:
        patch.setattr(os, "listdir", watch(real_list))
        patch.setattr(os, "open", watch(real_open))
        pack = tree.Pack(str(top), skip_rebuilt=True)
        data = pack.read(pack.size, 0)
        pack.close()
    made = tree.receive(io.BytesIO(data), place / "to", "1" * 32)
    arrived = place / "to" / "app (2)"
    assert {str(one.relative_to(arrived)) for one in arrived.rglob("*") if one.is_file()} == {"src/main.py", "dist/app.js", ".git/config", "venv"}
    assert sorted(made["rebuilt"]) == [".venv", "__pycache__", "node_modules", "target"]
    assert [row["path"] for row in made["skipped"]] == ["link"]              # リンクは、除いた部品とは別に、写せなかった物として伝える


def test_the_chosen_folder_itself_is_always_sent(place):
    """目的: 選んだフォルダそのものの名前が node_modules でも、空にはしない。"""
    top = place / "from" / "node_modules"
    (top / "pkg").mkdir(parents=True)
    (top / "pkg" / "a.js").write_text("a")
    pack = tree.Pack(str(top), skip_rebuilt=True)
    pack.close()
    assert pack.card["files"] == 1 and pack.card["rebuilt"] == []


def test_the_list_of_left_out_parts_is_not_trusted(place):
    """目的: 届いた案内の「除いた部品」は、文字の名前だけを、決まった数まで受ける。"""
    for told, kept in (("node_modules", []), ([1, None, "a\nb", "target"], ["target"]), (["x"] * 1000, ["x"] * tree.KEEP_REBUILT)):
        made = tree.receive(fake(("data", None), rebuilt=told), place / "to", "0" * 32)
        assert made["rebuilt"] == kept


# ---------------------------------------------------------------- 届いた物を信じない
@pytest.mark.parametrize("members", [
    [("data", None), ("data/../../evil", b"x")],
    [("data", None), ("/data/evil", b"x")],
    [("data", None), ("other/evil", b"x")],
    [("data", None), ("data/no-parent/evil", b"x")],
    [("data", None), ("data/link", [tarfile.SYMTYPE])],
    [("data", None), ("data/hard", [tarfile.LNKTYPE])],
    [("data", None), ("data/pipe", [tarfile.FIFOTYPE])],
    [("data", None), ("data/device", [tarfile.CHRTYPE])],
    [("data", [tarfile.SYMTYPE])],
    [("data/evil", b"x")],
    [("data", b"x")],                                                   # 案内はフォルダと言っている
])
def test_paths_that_leave_the_box_and_links_are_refused(place, members):
    refused(place, fake(*members), match="形が違います|許可されない")


@pytest.mark.parametrize("name", ["../evil", "a/b", "..", "", "a\\b", "a\nb", 3])
def test_the_name_in_the_card_is_only_a_name(place, name):
    refused(place, fake(("data", b"x"), name=name, folder=False), match="形が違います")


def test_a_cut_or_padded_stream_never_gets_the_real_name(place):
    whole = sent(project(place))
    for length in (0, 100, 5000, len(whole) // 2, len(whole) - 3 * 1024 * 1024):
        refused(place, io.BytesIO(whole[:length]), match="途中で切れて|形が違います")
    refused(place, fake(("data", None), ("data/a", b"x"), count=3), match="途中で切れて")
    refused(place, fake(("data", None), ("data/a", b"xyz"), size=2), match="形が違います")
    refused(place, fake(("data", None), ("data/a", b"x"), ("data/b", b"x"), count=2), match="形が違います")


def test_a_header_that_lies_about_its_length_does_not_fill_the_memory(place, monkeypatch):
    monkeypatch.setattr(tree, "HEAD_LIMIT", 2 * tree.READ)
    huge = tarfile.TarInfo("x")
    huge.type, huge.size = tarfile.XHDTYPE, 1 << 40

    class Endless:
        def __init__(self):
            self.data, self.given = fake(("data", None)).getvalue()[:-tarfile.RECORDSIZE] + huge.tobuf(), 0

        def read(self, size):
            self.given += size
            assert self.given < 8 * tree.READ
            out, self.data = self.data[:size], self.data[size:]
            return out.ljust(size, b"0")

    refused(place, Endless(), match="形が違います")


def test_size_count_and_free_space_are_checked_before_writing(place, monkeypatch):
    refused(place, fake(("data", b"x"), folder=False, size=10**15), match="GB まで")
    refused(place, fake(("data", b"x"), folder=False, count=10**7), match="個まで")
    top = project(place)
    whole = sent(top)
    monkeypatch.setattr(archives.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(10**12, 10**12, 65 * 1024 * 1024))
    refused(place, io.BytesIO(whole), match="空き容量")
    monkeypatch.setattr(archives, "_MAX_ENTRIES", 3)
    with pytest.raises(tree.TreeError, match="3 個まで"):
        tree.Pack(str(top))


def test_one_file_only_for_an_attachment(place):
    box = place / "to"
    with pytest.raises(tree.TreeError, match="フォルダは選べません"):
        tree.unpack(fake(("data", None)), box, one_file=1024 * 1024)
    with pytest.raises(tree.TreeError, match="大きすぎます（1 MB まで）"):
        tree.unpack(fake(("data", b"x" * (1024 * 1024 + 1)), folder=False), box, one_file=1024 * 1024)
    assert tree.unpack(fake(("data", b"x"), folder=False, name="a.txt"), box, one_file=1024 * 1024)["name"] == "a.txt" and (box / "data").read_bytes() == b"x"


# ---------------------------------------------------------------- 写している間・名前の違い
def test_a_file_that_changed_while_reading_stops_the_copy(place):
    top = project(place)
    pack = tree.Pack(str(top))
    with (top / "data.bin").open("ab") as log:                          # 書き足されただけ（ログ）なら、見たときの長さまで届く
        log.write(b"more")
    assert tree.receive(io.BytesIO(pack.read(pack.size, 0)), place / "to", "t")["files"] == 4
    assert (place / "to" / "研究　メモ" / "data.bin").stat().st_size == 3 * 1024 * 1024 + 17
    before = tree.Pack(str(top))
    assert before.tag != pack.tag
    data = (top / "data.bin").read_bytes()
    for change in (lambda: (top / "data.bin").write_bytes(b"short"), lambda: (top / "data.bin").write_bytes(data[::-1]), (top / "data.bin").unlink):
        change()
        with pytest.raises(tree.Changed, match="data.bin"):
            before.read(before.size, 0)
        before.close()


def test_closing_while_another_thread_reads_neither_waits_nor_leaks(place, monkeypatch):
    """やめたとき、読んでいる途中の fd を横から閉じない（番号が使い回され、別のファイルを閉じ得る）。待たずに戻り、読み終えた所で閉じる。"""
    (place / "a").write_bytes(b"x" * 5000)
    pack = tree.Pack(str(place / "a"))
    reading, go, seen, real = threading.Event(), threading.Event(), [], os.pread

    def slow(fd, size, offset):
        reading.set()
        assert go.wait(5)
        seen.append(real(fd, size, offset))
        return seen[-1]
    monkeypatch.setattr(tree.os, "pread", slow)
    reader = threading.Thread(target=pack.read, args=(pack.size, 0))
    reader.start()
    assert reading.wait(5)
    held = pack._held[1]
    pack.close()
    os.fstat(held)                                                       # まだ開いている
    go.set()
    reader.join(5)
    assert seen == [b"x" * 5000] and pack._held == (-1, -1)
    with pytest.raises(OSError):
        os.fstat(held)


def test_names_that_become_the_same_here_are_reported(place):
    """Linux では別の名前の物（大文字と小文字・濁点の書き方）が、区別しない機械では重なる。先の物を残し、後の物は飛ばしたと残す。"""
    parts, apart = (unicodedata.normalize(form, "が.txt") for form in ("NFC", "NFD"))
    stream = fake(("data", None), ("data/README", b"1"), ("data/readme", b"2"), (f"data/{parts}", b"3"), (f"data/{apart}", b"4"),
                  ("data/Sub", None), ("data/Sub/a", b"5"), ("data/sub", None), ("data/sub/deep", None), ("data/sub/deep/b", b"x" * 100), ("data/z", b"6"))
    result = tree.receive(stream, place / "to", "t")
    made = place / "to" / "届いた物"
    (place / "Probe").write_text("")
    if (place / "pROBE").exists():
        assert [row["path"] for row in result["skipped"]] == ["readme", apart, "sub"] and "大文字と小文字" in result["skipped"][0]["why"]
        assert (made / "README").read_bytes() == b"1" and (made / parts).read_bytes() == b"3" and [one.name for one in (made / "Sub").iterdir()] == ["a"]
    else:
        assert result["skipped_count"] == 0 and len(list(made.iterdir())) == 7
    assert (made / "z").read_bytes() == b"6"


def test_a_name_this_machine_cannot_hold_is_skipped(place):
    result = tree.receive(fake(("data", None), ("data/" + "あ" * 300, b"1"), ("data/ok", b"2")), place / "to", "t")
    assert result["skipped_count"] == 1 and result["skipped"][0]["why"] == "この機械では使えない名前です" and (place / "to" / "届いた物" / "ok").exists()


@mac_only("濁点を分けた名前を、同じ名前とみなすのは APFS")
def test_the_mac_sends_names_as_they_are_typed(place):
    top = place / "from" / unicodedata.normalize("NFD", "データ")
    top.mkdir()
    (top / unicodedata.normalize("NFD", "ガイド.txt")).write_text("x")
    pack = tree.Pack(str(top))
    with tarfile.open(fileobj=io.BytesIO(pack.read(pack.size, 0))) as tar:
        assert tar.getnames()[-1] == "data/" + unicodedata.normalize("NFC", "ガイド.txt") and pack.card["name"] == unicodedata.normalize("NFC", "データ")


def test_find_looks_in_names_and_text_and_stops(place):
    top = place / "from" / "p"
    (top / "node_modules").mkdir(parents=True)
    (top / "node_modules" / "x.js").write_text("needle")
    (top / "a.py").write_text("one\nthe NEEDLE is here\n" + "needle\n" * 9)
    (top / "Needle.bin").write_bytes(b"\0needle")
    (top / "link").symlink_to("/etc/passwd")
    out = tree.find(str(top), "needle")
    assert [(os.path.basename(row["path"]), [line["line"] for line in row["lines"]]) for row in out["found"]] == [("Needle.bin", []), ("a.py", [2, 3, 4])]
    assert out["found"][1]["lines"][0]["text"] == "the NEEDLE is here" and out["cut"] is False
    assert tree.find(str(top), "root")["found"] == []                   # リンクの先は読まない
    assert tree.find(str(top), "e", limit=1)["cut"] is True
