"""公開の URL のファイルを 1 つ保存する共通の関数と、それを使う所（ファイル画面・チャットの save_file・http.download・Knowledge の URL）。

目的:
- 途中切れ・上限超過・取り消し・失敗のどれでも、書きかけも空のファイルも残さない。同じ名前があれば上書きしない。
- 名前は Content-Disposition（日本語の書き方も）→ URL → 種類の順に決め、フォルダの外へは出ない。
- 実行できる物と、ログイン画面などの HTML を、名前や種類の申告が何であっても保存しない。
- ファイル画面の保存は、書き込みの権限と場所の検査を通り、取り消せて、他人の物は見えない。チャットの保存は会話の添付と同じ形で残る。
根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」
対象: feature:web-egress, feature:files, feature:knowledge, api:POST /api/v1/files/url-saves, api:GET /api/v1/files/url-saves, api:POST /api/v1/files/url-saves/{job_id}/cancel, api:GET /api/v1/chat/conversations/{conv_id}/attachments/{attachment_id}, file:backend/app/web_collector/save.py, file:backend/app/files/url_save.py, file:backend/app/workflows/chat_tools.py
評価: 相手はこの PC の試験サーバーだけ（外へは出ない）。保存先のフォルダに残った物を、隠しファイルまで数える。
"""
from __future__ import annotations

import asyncio
import http.server
import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from app.config import data_dir
from app.security import offline
from app.web_collector import egress, robots, save
from app.workflows import chat_tools, nodes
from tests.conftest import CSRF_HEADERS, _sandbox
from tests.test_ingest_stage1 import _text_pdf
from tests.test_web_robots_setting import login_as

PDF = _text_pdf(["Rated voltage is 200 volts."])
SAVES = "/api/v1/files/url-saves"


class Files(http.server.BaseHTTPRequestHandler):
    """パス → (状態, ヘッダー, 本文)。本文の後ろに続きがあると言って切る・少しずつ送る形も選べる。"""
    routes: dict = {}
    hits: list = []
    go = threading.Event()

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        status, headers, body = self.routes.get(self.path, (404, {}, b""))
        headers = dict(headers)
        size, hold = headers.pop("size", len(body)), headers.pop("hold", False)
        try:
            self.send_response(status)
            for key, value in {"Content-Type": "application/octet-stream", "Content-Length": str(size), **headers}.items():
                if value is not None:
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            if hold:
                self.go.wait(20)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


@pytest.fixture()
def site(monkeypatch):
    Files.routes, Files.hits = {}, []
    Files.go.clear()
    robots._cache.clear()  # noqa: SLF001
    robots._settings_path().unlink(missing_ok=True)  # noqa: SLF001
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    policy = egress.Policy(ports=frozenset({port}), allow_networks=("127.0.0.1/32",), resolver_override={"files.test": ["127.0.0.1"]})
    monkeypatch.setattr(egress, "DEFAULT_POLICY", policy)
    monkeypatch.setattr(egress, "configured_lan_policy", lambda: policy)
    yield f"http://files.test:{port}"
    Files.go.set()
    httpd.shutdown()
    robots._cache.clear()  # noqa: SLF001
    robots._settings_path().unlink(missing_ok=True)  # noqa: SLF001


def get(url, folder, **kw):
    return asyncio.run(save.save_url(url, folder, **{"max_bytes": 5_000_000, "timeout": 10, **kw}))


def left(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# ---- 何も残さない・上書きしない ----

def test_a_pdf_is_saved_and_a_second_one_gets_a_number(site, tmp_path):
    """目的: 中身がそのまま保存され、同じ名前は上書きせず番号が付くこと。並べて保存しても、互いを壊さないこと。"""
    Files.routes["/docs/spec.pdf"] = (200, {"Content-Type": "application/pdf"}, PDF)
    Files.routes["/docs/spec.pdf?token=x"] = Files.routes["/docs/spec.pdf"]
    got = get(site + "/docs/spec.pdf?token=x", tmp_path)
    assert got.path == tmp_path / "spec.pdf" and got.path.read_bytes() == PDF and got.size == len(PDF)
    (tmp_path / "spec.pdf").write_bytes(b"mine")

    async def many():
        return await asyncio.gather(*(save.save_url(site + "/docs/spec.pdf", tmp_path, max_bytes=5_000_000) for _ in range(4)))
    names = {saved.path.name for saved in asyncio.run(many())}
    assert names == {f"spec ({n}).pdf" for n in range(2, 6)} and (tmp_path / "spec.pdf").read_bytes() == b"mine"
    assert all((tmp_path / name).read_bytes() == PDF for name in names) and len(left(tmp_path)) == 5


@pytest.mark.parametrize("answer,kw,status", [
    ((200, {"size": len(PDF) + 5000}, PDF), {}, "http_error"),                              # 途中で切れた
    ((200, {"size": 10_000_000}, PDF), {}, "too_large"),                                    # はじめから大きすぎると分かる
    ((200, {"Content-Length": None, "Connection": "close"}, PDF + b"x" * 9000), {"max_bytes": 5000}, "too_large"),   # 大きさを言わない
    ((200, {"size": len(PDF) + 5000, "hold": True}, PDF), {"timeout": 0.5}, "timeout"),     # 途中で黙る
    ((200, {}, b""), {}, "empty"), ((404, {}, b""), {}, "http_error"),
    ((401, {}, PDF), {}, "blocked"), ((403, {}, PDF), {}, "blocked"), ((429, {}, PDF), {}, "blocked"),
], ids=["途中切れ", "申告が上限超え", "受けて上限超え", "途中で黙る", "空", "404", "401", "403", "429"])
def test_a_failed_download_leaves_nothing(site, tmp_path, answer, kw, status):
    """目的: どの失敗でも、書きかけも空のファイルも残らないこと。401・403・429 は回避せず、1 回で止まること。"""
    Files.routes["/a.pdf"] = answer
    with pytest.raises(save.SaveError) as error:
        get(site + "/a.pdf", tmp_path, **kw)
    assert error.value.status == status and left(tmp_path) == [] and Files.hits.count("/a.pdf") == 1
    assert status != "blocked" or "回避しません" in str(error.value)


def test_cancelling_leaves_nothing(site, tmp_path):
    """目的: 受け取っている途中で取り消しても、書きかけが残らないこと。"""
    Files.routes["/big.pdf"] = (200, {"size": 4_000_000, "hold": True}, PDF + b"x" * 300_000)

    async def scenario():
        seen = asyncio.Event()
        task = asyncio.create_task(save.save_url(site + "/big.pdf", tmp_path, max_bytes=5_000_000, progress=lambda *_a: seen.set()))
        await asyncio.wait_for(seen.wait(), 10)
        assert len(left(tmp_path)) == 1                # 対照: 途中では隠しファイルがある
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert left(tmp_path) == []


def test_the_server_keeps_answering_while_a_file_is_written(site, tmp_path, monkeypatch):
    """目的: 遅いディスクへ書いている間も、event loop が止まらないこと。評価: 書き込み 1 回に 0.2 秒かかるようにし、その間も 10ms の刻みが進む。"""
    Files.routes["/a.pdf"] = (200, {}, PDF + b"x" * 600_000)
    real = Path.open

    def slow(self, *args, **kw):
        stream = real(self, *args, **kw)
        if self.suffix != ".part":
            return stream

        class Slow:
            def write(self, chunk):
                time.sleep(0.2)
                return stream.write(chunk)

            def close(self):
                stream.close()
        return Slow()
    monkeypatch.setattr(Path, "open", slow)

    async def scenario():
        gaps, last = [], time.monotonic()
        task = asyncio.create_task(save.save_url(site + "/a.pdf", tmp_path, max_bytes=5_000_000))
        while not task.done():
            await asyncio.sleep(0.01)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()
        await task
        return max(gaps)
    assert asyncio.run(scenario()) < 0.15


# ---- 名前 ----

@pytest.mark.parametrize("disposition,url,media,body,expected", [
    (f"attachment; filename=\"old.pdf\"; filename*=UTF-8''{quote('資料 1.pdf')}", "/x", "application/pdf", PDF, "資料 1.pdf"),
    ('attachment; filename="../../etc/pass wd.pdf"', "/x", "application/pdf", PDF, "pass wd.pdf"),
    ("attachment; filename=report", "/x", "application/pdf", PDF, "report.pdf"),
    ("", "/a/%E8%B3%87%E6%96%99.pdf", "application/pdf", PDF, "資料.pdf"),
    ("", "/pdf/2401.01234", "application/pdf", PDF, "2401.01234.pdf"),
    ("", "/download.php", "application/pdf", PDF, "download.pdf"),
    ("", "/", "application/pdf", PDF, "download.pdf"),
    ("", "/data", "text/csv", "型番,電圧\n".encode(), "data.csv"),
    ("", "/x.bin", "image/png", b"\x89PNG\r\n\x1a\n" + b"\0" * 40, "x.bin.png"),
    ("", "/book", "application/epub+zip", b"PK\x03\x04" + b"\0" * 26 + b"mimetypeapplication/epub+zip", "book.epub"),
    ("", "/src.tar.gz", "application/gzip", b"\x1f\x8b\x08" + b"\0" * 20, "src.tar.gz"),
])
def test_names_come_from_the_header_then_the_url_then_the_type(disposition, url, media, body, expected):
    """目的: 保存する名前の決め方（Content-Disposition → URL → 種類）と、中身に合う拡張子を付けること。フォルダの部分は落とすこと。"""
    headers = httpx.Headers({"content-type": media, **({"content-disposition": disposition} if disposition else {})})
    assert save.file_name(headers, "http://files.test" + url, body) == expected


def test_long_and_shift_jis_names_are_usable(site, tmp_path):
    """目的: 長い日本語の名前（1 つ 255 バイトの上限を超える）でも保存でき、Shift_JIS で書かれた古い名前も読めること。"""
    long = quote("長" * 200 + ".pdf")
    Files.routes[f"/{long}"] = (200, {}, PDF)
    got = get(f"{site}/{long}", tmp_path)
    assert got.path.suffix == ".pdf" and len(got.path.name.encode()) < 200
    raw = httpx.Headers([(b"content-disposition", "attachment; filename=\"規格書.pdf\"".encode("cp932"))])
    assert save.file_name(raw, "http://files.test/x", PDF) == "規格書.pdf"


# ---- 保存しない物 ----

LOGIN = b"<!DOCTYPE html><html><head><title>Login</title></head><body><form><input type=password></form></body></html>"


@pytest.mark.parametrize("name,media,body", [
    ("setup.exe", "application/octet-stream", b"MZ\x90\x00" + b"\0" * 60), ("setup.pdf", "application/pdf", b"MZ\x90\x00" + b"\0" * 60),
    ("app.dmg", "application/x-apple-diskimage", b"\0" * 64), ("app.pkg", "application/octet-stream", b"xar!" + b"\0" * 60),
    ("install.sh", "text/plain", b"echo hi\n"), ("install.txt", "text/plain", b"#!/bin/sh\necho hi\n"), ("run.bat", "text/plain", b"echo"),
    ("lib.jar", "application/java-archive", b"PK\x03\x04" + b"\0" * 60), ("tool", "application/octet-stream", b"\x7fELF" + b"\0" * 60),
    ("macro.xlsm", "application/octet-stream", b"PK\x03\x04" + b"\0" * 60), ("mystery", "application/octet-stream", b"\x01\x02\x03" + b"\0" * 60),
    ("paper.pdf", "application/pdf", LOGIN), ("paper.pdf", "text/html", b"Please sign in"), ("data.csv", "text/csv", LOGIN),
    ("notes.txt", "text/plain", b"abc\x00\x01def"),
])
def test_programs_and_login_pages_are_not_saved(site, tmp_path, name, media, body):
    """目的: 名前か中身のどちらかが実行できる物・HTML・分からない物なら、保存せずに理由を言うこと。"""
    Files.routes[f"/{name}"] = (200, {"Content-Type": media}, body)
    with pytest.raises(save.SaveError) as error:
        get(f"{site}/{name}", tmp_path)
    assert error.value.status == "unsupported" and "保存しません" in str(error.value) and left(tmp_path) == []


def test_refused_sites_internal_addresses_and_confidential_chats(site, tmp_path):
    """目的: robots.txt の関所（送られた先も）・内部のアドレス・秘密の会話の決まりが、保存でも同じであること。"""
    Files.routes |= {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /no/"), "/no/a.pdf": (200, {}, PDF),
                     "/go": (302, {"Location": "/no/a.pdf"}, b""), "/in": (302, {"Location": "http://169.254.169.254/a.pdf"}, b"")}
    for path in ("/no/a.pdf", "/go"):
        with pytest.raises(save.SaveError, match="断っています") as error:
            get(site + path, tmp_path)
        assert error.value.status == "robots_denied" and robots.HOW_TO_ALLOW in str(error.value)
    assert "/no/a.pdf" not in Files.hits
    robots.set_read_disallowed(True)
    assert get(site + "/go", tmp_path).path.name == "a.pdf"
    for url in (site + "/in", "http://192.168.1.10/a.pdf"):
        with pytest.raises(egress.EgressRejected):
            get(url, tmp_path)
    Files.hits.clear()
    with offline.confidential_scope(), pytest.raises(offline.ExternalResearchBlocked):
        get(site + "/no/a.pdf", tmp_path)
    assert Files.hits == [] and left(tmp_path) == ["a.pdf"]
    for bad in ("ftp://files.test/a.pdf", "file:///etc/hosts", "http://[", ""):
        with pytest.raises(save.SaveError):
            get(bad, tmp_path)


# ---- Workflow の http.download ----

def test_the_download_node_keeps_the_old_file_when_it_fails(site, tmp_path, monkeypatch):
    """目的: 保存先のパスと上書き・種類を問わないことは今までどおりで、失敗したときに前のファイルを壊さず、書きかけも残さないこと。
    根拠: 以前は保存先を開いてから書いていて、途中で切れると前のファイルが消え、欠けた物が残った。"""
    dest = tmp_path / "out.exe"
    dest.write_bytes(b"old")
    dest.chmod(0o600)
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: dest)
    Files.routes |= {"/cut": (200, {"size": 5000}, b"new"), "/ok": (200, {}, b"MZnew"), "/empty": (200, {}, b"")}

    def node(path):
        return asyncio.run(nodes.node_http_download({"url": site + path, "path": "x"}, {}))
    with pytest.raises(nodes.NodeError, match="ダウンロード失敗"):
        node("/cut")
    assert dest.read_bytes() == b"old" and left(tmp_path) == ["out.exe"]
    assert node("/ok") == {"path": str(dest), "bytes": 5, "url": site + "/ok"}
    assert dest.read_bytes() == b"MZnew" and dest.stat().st_mode & 0o777 == 0o600
    assert node("/empty")["bytes"] == 0 and dest.read_bytes() == b""
    link = tmp_path / "link"
    link.symlink_to(dest)
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: link)
    node("/ok")
    assert link.is_symlink() and dest.read_bytes() == b"MZnew"        # リンクは残し、指している先へ書く（今までと同じ）


# ---- ファイル画面 ----

def _wait(client, job_id, *states):
    for _ in range(400):
        row = next((r for r in client.get(SAVES).json() if r["id"] == job_id), None)
        if row is not None and row["status"] in states:
            return row
        time.sleep(0.025)
    raise AssertionError(f"{states} になりません: {row}")


@pytest.fixture()
def folder(monkeypatch):
    """保存先のフォルダ。「サーバーの停止中」の印は切にする（本体を閉じる試験の後に流すと残っていて、取り消しが「停止による中断」と扱われる。
    test_knowledge_ingest_resume と同じ）。"""
    from app.jobs import service as jobs

    monkeypatch.setattr(jobs, "_shutdown_started", False)
    path = Path(str(_sandbox)) / f"url-{uuid.uuid4().hex[:8]}"
    path.mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_saving_from_the_files_screen(admin_client, site, folder):
    """目的: 開いているフォルダへ保存でき、進みと結果が一覧に出て、URL の鍵（query）が一覧にも監査にも残らないこと。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    Files.routes["/spec.pdf?key=himitsu"] = (200, {}, PDF)
    made = admin_client.post(SAVES, json={"url": site + "/spec.pdf?key=himitsu", "directory": str(folder)}, headers=CSRF_HEADERS)
    assert made.status_code == 201, made.text
    row = _wait(admin_client, made.json()["job_id"], "succeeded", "failed")
    assert row["status"] == "succeeded" and row["name"] == "spec.pdf" and row["source"] == site + "/spec.pdf", row
    assert left(folder) == ["spec.pdf"] and (folder / "spec.pdf").read_bytes() == PDF
    assert "himitsu" not in admin_client.get(SAVES).text
    with SessionLocal() as db:
        log = db.execute(select(AuditLog).where(AuditLog.action == "files.save_url").order_by(AuditLog.id.desc())).scalars().first()
        assert "/spec.pdf" in log.metadata_json and "himitsu" not in log.metadata_json


def test_a_running_save_can_be_cancelled_and_leaves_nothing(admin_client, site, folder):
    """目的: 受け取り中に進みが見え、取り消すと一覧から消え、フォルダに何も残らないこと。終わった物は取り消せないこと。"""
    Files.routes["/big.zip"] = (200, {"size": 3_000_000, "hold": True}, b"PK\x03\x04" + b"\0" * 900_000)
    job = admin_client.post(SAVES, json={"url": site + "/big.zip", "directory": str(folder)}, headers=CSRF_HEADERS).json()["job_id"]
    for _ in range(400):
        row = next((r for r in admin_client.get(SAVES).json() if r["id"] == job), {})
        if row.get("completed"):
            break
        time.sleep(0.025)
    assert row["total"] == 3_000_000 and 0 < row["completed"] < 3_000_000
    assert admin_client.post(f"{SAVES}/{job}/cancel", headers=CSRF_HEADERS).status_code == 200
    for _ in range(200):
        if not left(folder):
            break
        time.sleep(0.025)
    assert left(folder) == [] and [r for r in admin_client.get(SAVES).json() if r["id"] == job] == []
    assert admin_client.post(f"{SAVES}/{job}/cancel", headers=CSRF_HEADERS).status_code in (404, 409)


def test_a_failure_shows_the_reason_and_how_to_change_it(admin_client, site, folder):
    """目的: 断られたサイト・実行ファイル・内部のアドレスの理由が、そのまま画面で読める文になること（例外の名前を出さない）。"""
    Files.routes |= {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /no/"), "/x.exe": (200, {}, b"MZ")}
    for url, words in ((site + "/no/a.pdf", robots.HOW_TO_ALLOW), (site + "/x.exe", "実行できるファイル"), (f"http://10.0.0.5:{site.rpartition(':')[2]}/a.pdf", "内部のアドレス")):
        job = admin_client.post(SAVES, json={"url": url, "directory": str(folder)}, headers=CSRF_HEADERS).json()["job_id"]
        row = _wait(admin_client, job, "failed", "succeeded")
        assert row["status"] == "failed" and words in row["error"] and "Error" not in row["error"] and "Rejected" not in row["error"], row
    assert left(folder) == []


def test_places_urls_and_people_that_are_not_allowed(admin_client, client, site, folder):
    """目的: 許可の外のフォルダ・ファイルを指すパス・おかしな URL は、Job を作る前に断ること。書き込めない人は使えず、他人の保存は見えも止められもしないこと。"""
    from app.jobs import service as jobs

    (folder / "f.txt").write_text("x")
    for directory, code in (("/etc", 403), (str(folder / "none"), 404), (str(folder / "f.txt"), 409)):
        answer = admin_client.post(SAVES, json={"url": site + "/a.pdf", "directory": directory}, headers=CSRF_HEADERS)
        assert answer.status_code == code, (directory, answer.text)
    for url in ("ftp://files.test/a", "file:///etc/hosts", "http://user:pw@files.test/a.pdf", "javascript:alert(1)"):
        assert admin_client.post(SAVES, json={"url": url, "directory": str(folder)}, headers=CSRF_HEADERS).status_code == 422
    assert Files.hits == []

    Files.routes["/big.zip"] = (200, {"size": 3_000_000, "hold": True}, b"PK\x03\x04" + b"\0" * 900_000)
    job = admin_client.post(SAVES, json={"url": site + "/big.zip", "directory": str(folder)}, headers=CSRF_HEADERS).json()["job_id"]
    login_as(client, "operator")          # files.edit はあるが、別の人
    assert job not in [r["id"] for r in client.get(SAVES).json()]
    assert client.post(f"{SAVES}/{job}/cancel", headers=CSRF_HEADERS).status_code == 404
    login_as(client, "viewer")
    assert client.get(SAVES).status_code == 403
    assert client.post(SAVES, json={"url": site + "/a.pdf", "directory": str(folder)}, headers=CSRF_HEADERS).status_code == 403
    client.cookies.clear()
    assert jobs.get(job).status in ("queued", "running")
    jobs.cancel(job)


# ---- チャットの save_file ----

@pytest.fixture()
def chat(monkeypatch):
    """会話の資料の登録（埋め込み）だけ差し替える。保存した物は、会話の添付の置き場に本当に書く。"""
    from app.workflows import chat_attachments

    registered = []

    async def register(conv_id, text, name, **_kw):
        registered.append((name, text))
        return {"added_chunks": 1}
    monkeypatch.setattr(chat_attachments, "_register_chat_document", register)
    conv = f"save-{uuid.uuid4().hex[:12]}"

    def ask(url):
        return asyncio.run(chat_tools.run_save_file({"id": "1", "name": "save_file", "arguments": json.dumps({"url": url})}, conv_id=conv))
    yield conv, ask, registered
    shutil.rmtree(data_dir() / "chat-uploads" / conv, ignore_errors=True)


def test_the_chat_tool_keeps_the_original_pdf(site, chat, admin_client):
    """目的: PDF が原本のまま会話に残り、本人が原本を開けること（ほかの人・でたらめな ID は 404）。文字の文書も添付と同じ形で残ること。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Conversation, User
    from app.workflows import pdf_import

    conv, ask, registered = chat
    Files.routes |= {"/spec.pdf": (200, {"Content-Type": "application/pdf"}, PDF),
                     "/list.csv": (200, {"Content-Type": "text/csv"}, "型番,電圧\nA,200\n".encode("cp932"))}
    text, record = ask(site + "/spec.pdf")
    saved = pdf_import.saved(data_dir() / "chat-uploads" / conv / "documents")
    assert [item["name"] for item in saved] == ["spec.pdf"] and record == {"name": "save_file", "url": site + "/spec.pdf", "file": "spec.pdf", "bytes": len(PDF)}
    link = f"/api/v1/chat/conversations/{conv}/attachments/{saved[0]['id']}"
    assert link in text and "200 volts" in registered[0][1]
    assert "保存しました" in ask(site + "/list.csv")[0] and registered[1] == ("list.csv", "型番,電圧\nA,200\n")
    assert not list((data_dir() / "tmp").glob("save-file-*"))

    with SessionLocal() as db:
        owner = db.execute(select(User).where(User.username == "admin")).scalar_one()
        db.add(Conversation(id=conv, owner_user_id=owner.id, title="t"))
        db.commit()
    try:
        answer = admin_client.get(link)
        assert answer.status_code == 200 and answer.content == PDF and "attachment" in answer.headers["content-disposition"]
        assert admin_client.get(link[:-16] + "0" * 16).status_code == 404
        login_as(admin_client, "operator")
        assert admin_client.get(link).status_code == 404
    finally:
        admin_client.cookies.clear()
        with SessionLocal() as db:
            db.delete(db.get(Conversation, conv))
            db.commit()


def test_the_chat_tool_explains_what_it_cannot_save(site, chat, monkeypatch):
    """目的: 断られた・扱えない種類・大きすぎる・壊れた PDF のどれも、理由の文としてモデルへ返り（例外で会話を止めない）、何も残さないこと。"""
    from app.workflows import chat_attachments

    conv, ask, registered = chat
    monkeypatch.setattr(chat_attachments, "MAX_ATTACHMENT_BYTES", 100_000)
    Files.routes |= {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /no/"),
                     "/p.png": (200, {}, b"\x89PNG\r\n\x1a\n" + b"\0" * 40), "/big.pdf": (200, {}, PDF + b"x" * 200_000),
                     "/broken.pdf": (200, {}, b"%PDF-1.7\nbroken"), "/login.pdf": (200, {}, LOGIN)}
    for path, error, words in (("/no/a.pdf", "robots_denied", robots.HOW_TO_ALLOW), ("/p.png", "unsupported", ".png"), ("/big.pdf", "too_large", "上限"),
                               ("/broken.pdf", "unreadable", "読み取れません"), ("/login.pdf", "unsupported", "Web ページ"), ("/none.pdf", "http_error", "404")):
        text, record = ask(site + path)
        assert record["error"] == error and words in text and "保存できませんでした" in text, (path, text, record)
    for url in ("http://169.254.169.254/a.pdf", "http://[", ""):
        assert ask(url)[1]["error"] == "security_rejected"
    Files.hits.clear()
    with offline.confidential_scope():
        text, record = ask(site + "/big.pdf")
    assert record["error"] == "blocked" and "秘密の会話" in text and Files.hits == []
    assert registered == [] and not list((data_dir() / "tmp").glob("save-file-*")) and not left(data_dir() / "chat-uploads" / conv)


def test_the_chat_tool_is_offered_only_with_the_web_tools():
    """目的: save_file が read_page と同じ条件の一覧に並び、同じ条件の枝でだけ動くこと（秘密の会話では渡さない）。"""
    source = (Path(chat_tools.__file__).parent / "chat_persist.py").read_text(encoding="utf-8")
    line = next(x for x in source.splitlines() if "chat_tools.TOOL_SAVE_FILE" in x)
    assert "chat_tools.TOOL_READ_PAGE" in line and "if web_tool and not _offline.external_research_blocked() else []" in line
    assert 'elif call["name"] == chat_tools.SAVE_FILE and web_tool and not _offline.external_research_blocked():' in source


# ---- Knowledge の URL 取り込み ----

def test_a_pdf_url_goes_to_the_pdf_ingestion_with_the_original(admin_client, site, monkeypatch):
    """目的: Knowledge の URL 取り込みで、URL が PDF なら原本ごと既にある PDF の取り込みへ渡り、済めば一時の写しが消えること。
    普通のページは今までどおり文字の取り込みへ行き、断られたサイトは理由が出ること。"""
    from app.jobs import service as jobs
    from app.knowledge import upload
    from app.knowledge.reader import register
    from app.workflows import knowledge_router, rag

    pdfs, texts = [], []

    async def ingest_file(collection, path, **kw):
        pdfs.append((collection, path.name, path.read_bytes(), kw["title"], kw["url"]))
        return {"doc_id": 1, "added_chunks": 3}

    async def ingest_text(name, text, source, *_a, **_kw):
        texts.append((text, source))
        return {"added_chunks": 1}
    monkeypatch.setattr(register, "ingest_file", ingest_file)
    monkeypatch.setattr(knowledge_router, "_ingest", ingest_text)
    monkeypatch.setattr(rag, "collection_exists", lambda name: True)
    Files.routes |= {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /no/"),
                     "/get?id=1": (302, {"Location": "/cdn/spec.pdf?sig=himitsu"}, b""), "/cdn/spec.pdf?sig=himitsu": (200, {"Content-Type": "application/pdf"}, PDF),
                     "/page": (200, {"Content-Type": "text/html; charset=utf-8"}, ("<html><title>題</title><p>" + "本文です。" * 60 + "</p></html>").encode())}

    def ingest(path):
        job = admin_client.post("/api/v1/knowledge/collections/c/ingest-jobs", json={"url": site + path, "source": ""}, headers=CSRF_HEADERS).json()["job_id"]
        for _ in range(400):
            if jobs.get(job).status not in ("queued", "running"):
                return jobs.get(job)
            time.sleep(0.025)
        raise AssertionError("終わりません")
    done = ingest("/get?id=1")
    assert done.status == "succeeded" and done.result["added_chunks"] == 3, done.error
    assert pdfs == [("c", "spec.pdf", PDF, "", site + "/get?id=1")] and texts == []      # 出典は渡した URL（移動先の鍵は残さない）
    assert ingest("/page").status == "succeeded" and "本文です" in texts[0][0] and len(pdfs) == 1
    assert robots.HOW_TO_ALLOW in ingest("/no/a.pdf").error
    assert not upload.root().exists() or left(upload.root()) == []
