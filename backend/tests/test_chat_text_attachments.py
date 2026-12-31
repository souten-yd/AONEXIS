"""テキストの添付が、黙って途中で切れずに AI へ届くこと。

目的: 添付した HTML・CSV などを、開発モードでは全文のファイルとして作業フォルダへ置いて場所と総量を伝え、普通の会話では切ったら総量を書く。
評価: 置いたファイルが元のバイト列と同じ・依頼の文にパスと文字数と行数・冒頭だけの時は「全 N 文字のうち先頭 M 文字」・同名や書き換え後に上書きしない・リンクをたどらない。
対象: api:POST /api/v1/chat/conversations/{conv_id}/attachments, file:backend/app/workflows/chat_attachments.py, file:backend/app/workflows/pdf_import.py
根拠: 2026-12-31 開発モードで 90 KB の index.html を添付すると、AI が「本文は途中まで・ワークスペースにも無い」と答えて進まなかった。
"""
from __future__ import annotations

import re
import stat

import pytest

from tests.conftest import CSRF_HEADERS
from tests.test_opencode_chat_timeline import _fake_opencode, _wait_done

pytestmark = pytest.mark.usefixtures("registered_default_model")


def _html(size: int = 90_000) -> bytes:
    rows = "".join(f"<li>項目 {n}</li>\r\n" for n in range(size // 12))
    return f"<!doctype html>\r\n<ul>\r\n{rows}</ul>\r\n<!-- END_OF_FILE -->\r\n".encode("utf-8-sig")


def _conversation(admin_client, monkeypatch) -> str:
    import app.workflows.chat_persist as cp

    async def register(conv_id, text, source):
        return {"added_chunks": 1}

    monkeypatch.setattr(cp, "register_chat_document", register)
    return admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]


def _upload(admin_client, conv_id: str, name: str, data: bytes) -> dict:
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/attachments", headers=CSRF_HEADERS,
                          files={"file": (name, data, "text/plain")})
    assert r.status_code == 201, r.text
    return r.json()


def _paths(note: str) -> list[str]:
    return re.findall(r"^- .+?: `([^`]+)` — 全", note, re.MULTILINE)


def test_code_turn_gets_the_whole_file_and_later_sessions_still_find_it(admin_client, monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    _fake_opencode(monkeypatch, tmp_path, [])       # session_exists は False（毎回、新しいセッション）
    project = tmp_path / "project"
    project.mkdir()
    turns: list[str] = []

    async def resolve(name="", path=""):
        return project

    async def turn(srv, sid, text, *, on_text, **_kw):
        turns.append(text)
        await on_text("読みました。")
        return {"status": "succeeded", "error": ""}

    monkeypatch.setattr(chat_server, "resolve_project", resolve)
    monkeypatch.setattr(chat_server, "run_turn", turn)
    conv_id = _conversation(admin_client, monkeypatch)
    data = _html()
    uploaded = _upload(admin_client, conv_id, "index.html", data)
    for text, attachments in (("直して", [uploaded["id"]]), ("続けて", [])):
        r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send", headers=CSRF_HEADERS,
                              json={"content": text, "mode": "code", "model": "test", "code_project": "demo",
                                    "attachments": attachments})
        final = _wait_done(admin_client, conv_id, r.json()["assistant_message_id"])
        assert final["status"] == "completed", final["error"]

    first, later = turns
    [relative] = _paths(first)
    assert relative.startswith(".controldeck/attachments/") and relative.endswith("/index.html")
    placed = project / relative
    assert placed.read_bytes() == data and not placed.is_symlink()      # 元のバイト列（BOM・CRLF も）
    # 箱の中の AI は作業フォルダの中の、誰でも読めるファイルを読む
    assert placed.resolve().is_relative_to(project.resolve()) and placed.stat().st_mode & stat.S_IRGRP
    total = len(data.decode("utf-8-sig"))
    assert f"全 {total:,} 文字・{len(data.decode('utf-8-sig').splitlines()):,} 行" in first
    head = re.search(rf"全 {total:,} 文字のうち先頭 ([\d,]+) 文字。続きは `{re.escape(relative)}`", first)
    assert head and int(head[1].replace(",", "")) < total and "END_OF_FILE" not in first
    # 添付を選び直していない回（新しいセッション）でも場所が分かる。本文は貼り直さない
    assert f"- index.html: `{relative}`" in later and "項目 1</li>" not in later


def test_four_files_share_the_inline_room_and_all_are_placed(admin_client, monkeypatch, tmp_path):
    from app.workflows import chat_attachments as attachments

    conv_id = _conversation(admin_client, monkeypatch)
    files = {"big.html": _html(), "rows.csv": b"a,b\n" + b"1,2\n" * 9000, "small.json": b'{"ok": "SMALL_CANARY"}',
             "memo.md": "短いメモ MEMO_CANARY".encode()}
    ids = [_upload(admin_client, conv_id, name, data)["id"] for name, data in files.items()]
    note, placed = attachments._install_documents(conv_id, tmp_path, True, ids=ids, before_access=None, inline_chars=10_000)
    assert [item["name"] for item in placed] == list(files)
    for item, data in zip(placed, files.values()):
        assert (tmp_path / item["relative"]).read_bytes() == data
    assert len(_paths(note)) == 4 and "SMALL_CANARY" in note and "MEMO_CANARY" in note      # 小さいものは全文
    taken = [int(n.replace(",", "")) for n in re.findall(r"文字のうち先頭 ([\d,]+) 文字", note)]
    assert len(taken) == 2 and sum(taken) <= 10_000 and min(taken) > 4_000                    # 余りは大きいものへ
    assert (tmp_path / ".controldeck/attachments/.gitignore").read_text() == "*\n"


def test_same_name_and_edited_copies_are_never_overwritten(admin_client, monkeypatch, tmp_path):
    from app.workflows import chat_attachments as attachments

    conv_id = _conversation(admin_client, monkeypatch)
    one = _upload(admin_client, conv_id, "index.html", b"<p>first</p>")["id"]
    two = _upload(admin_client, conv_id, "index.html", b"<p>second</p>")["id"]

    def install(ids):
        return attachments._install_documents(conv_id, tmp_path, False, ids=ids, before_access=None)[1]

    a, b = install([one, two])
    assert a["relative"] != b["relative"]
    assert (tmp_path / a["relative"]).read_bytes() == b"<p>first</p>"
    assert (tmp_path / b["relative"]).read_bytes() == b"<p>second</p>"
    assert install([one])[0]["relative"] == a["relative"]                  # 同じ中身は置き直さない
    (tmp_path / a["relative"]).write_bytes(b"<p>edited by AI</p>")
    again = install([one])[0]
    assert again["relative"] != a["relative"] and (tmp_path / again["relative"]).read_bytes() == b"<p>first</p>"
    assert (tmp_path / a["relative"]).read_bytes() == b"<p>edited by AI</p>"


def test_links_and_path_tricks_stay_inside_the_project(admin_client, monkeypatch, tmp_path):
    from app.workflows import chat_attachments as attachments
    from app.workflows import pdf_import

    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    conv_id = _conversation(admin_client, monkeypatch)
    key = _upload(admin_client, conv_id, "a.txt", b"LINK_CANARY")["id"]
    (project / ".controldeck").symlink_to(outside)
    note, placed = attachments._install_documents(conv_id, project, True, ids=[key], before_access=None)
    assert placed == [] and list(outside.iterdir()) == []
    assert "置けませんでした" in note and "LINK_CANARY" in note               # 置けなくても依頼には本文を渡す
    assert pdf_import._file_name("../../etc/pa`ss\n.txt") == "pass.txt"
    assert pdf_import._file_name("..\\..") == "document.txt"
    long = pdf_import._file_name("長" * 300 + ".html")
    assert long.endswith(".html") and len(long.encode()) <= 200


def test_plain_chat_says_how_much_was_cut(admin_client, monkeypatch):
    from app.workflows import chat_attachments as attachments

    conv_id = _conversation(admin_client, monkeypatch)
    data = _html()
    key = _upload(admin_client, conv_id, "index.html", data)["id"]
    total = len(data.decode("utf-8-sig"))
    brief = attachments._document_brief(conv_id, 2_000, ids=[key])
    assert f"全 {total:,} 文字のうち先頭 2,000 文字だけ" in brief and "END_OF_FILE" not in brief
    whole = attachments._document_brief(conv_id, total, ids=[key])
    assert f"全文 {total:,} 文字" in whole and "END_OF_FILE" in whole


def test_upload_over_the_search_limit_says_so_and_keeps_the_whole_file(admin_client, monkeypatch, tmp_path):
    from app.workflows import chat_attachments as attachments

    monkeypatch.setattr(attachments, "MAX_TEXT_CHARS", 100)
    conv_id = _conversation(admin_client, monkeypatch)
    data = b"x" * 150 + b"TAIL"
    uploaded = _upload(admin_client, conv_id, "big.log", data)
    assert "154 文字" in uploaded["note"] and "先頭の 100 文字" in uploaded["note"]
    placed = attachments._install_documents(conv_id, tmp_path, True, ids=[uploaded["id"]], before_access=None)[1]
    assert (tmp_path / placed[0]["relative"]).read_bytes() == data
