"""公開の URL のファイルを 1 つ保存する共通の関数と、それを使う所（ファイル画面・チャットの save_file・http.download・Knowledge の URL）。

目的:
- 途中切れ・上限超過・取り消し・失敗のどれでも、書きかけも空のファイルも残さない。同じ名前があれば上書きしない。
- 名前は Content-Disposition（日本語の書き方も）→ URL → 種類の順に決め、フォルダの外へは出ない。
- 実行できる物と、ログイン画面などの HTML を、名前や種類の申告が何であっても保存しない。
- 相手が遅くても、いくつ並べても、会話などほかの Job とサーバーの応答を止めない（2026-12-26 の評価で見つけた）。URL の鍵を記録に残さない。
- ファイル画面の保存は、書き込みの権限と場所の検査を通り、取り消せて、他人の物は見えない。チャットの保存は会話の添付と同じ形で残る。
根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」
対象: feature:web-egress, feature:files, feature:knowledge, api:POST /api/v1/files/url-saves, api:GET /api/v1/files/url-saves, api:POST /api/v1/files/url-saves/{job_id}/cancel, api:GET /api/v1/chat/conversations/{conv_id}/attachments/{attachment_id}, file:backend/app/web_collector/save.py, file:backend/app/files/url_save.py, file:backend/app/workflows/chat_tools.py
評価: 相手はこの PC の試験サーバーだけ（外へは出ない）。保存先のフォルダに残った物を、隠しファイルまで数える。
"""
from __future__ import annotations

import asyncio
import gzip
import http.server
import json
import logging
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
from app.web_collector import egress, fetch, robots, save
from app.workflows import chat_tools, nodes
from tests.conftest import CSRF_HEADERS, _sandbox
from tests.test_ingest_stage1 import _text_pdf
from tests.test_web_robots_setting import login_as

PDF = _text_pdf(["Rated voltage is 200 volts."])
SAVES = "/api/v1/files/url-saves"


class Files(http.server.BaseHTTPRequestHandler):
    """パス → (状態, ヘッダー, 本文)。本文の後ろに続きがあると言って切る（size）・黙る（hold）・1 バイトずつ送る（drip）形も選べる。"""
    routes: dict = {}
    hits: list = []
    go = threading.Event()

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        status, headers, body = self.routes.get(self.path, (404, {}, b""))
        headers = dict(headers)
        size, hold, drip = headers.pop("size", len(body)), headers.pop("hold", False), headers.pop("drip", False)
        try:
            self.send_response(status)
            for key, value in {"Content-Type": "application/octet-stream", "Content-Length": str(size), **headers}.items():
                if value is not None:
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            while drip and not self.go.wait(0.1):
                self.wfile.write(b"x")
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


def test_a_peer_that_drips_is_cut_off(site, tmp_path, monkeypatch):
    """目的: 0.1 秒ごとに 1 バイトだけ送り続ける相手（途切れないので、応答の待ち時間の上限には当たらない）を止め、何も残さないこと。
    十分に届いている相手は、長くかかっても止めないこと。評価: 決まりの秒数を短くして測る。"""
    Files.routes |= {"/drip.pdf": (200, {"size": 100_000, "drip": True}, b"%PDF-1.4\n"), "/ok.pdf": (200, {}, PDF + b"x" * 1_000_000)}
    monkeypatch.setattr(save, "SLOW_S", 1)
    started = time.monotonic()
    with pytest.raises(save.SaveError, match="相手が遅すぎます") as error:
        get(site + "/drip.pdf", tmp_path, timeout=0.5)
    assert error.value.status == "timeout" and 0.9 < time.monotonic() - started < 4 and left(tmp_path) == []

    def slowly(*_a):
        time.sleep(0.4)
    assert get(site + "/ok.pdf", tmp_path, timeout=0.5, progress=slowly).size > 1_000_000


@pytest.mark.parametrize("step", ["_open", "_place"])
def test_cancelling_during_a_disk_operation_leaves_nothing(site, tmp_path, monkeypatch, step):
    """目的: 開く・名前を決めて置く途中（別スレッド）で取り消しとすれ違っても、終わるのを待って戻し、物を残さないこと。
    評価: その操作を終えた直後に 0.3 秒止め、その間に 2 回取り消す。"""
    Files.routes["/a.pdf"] = (200, {}, PDF)
    real, reached = getattr(save, step), threading.Event()

    def slow(*args):
        done = real(*args)
        reached.set()
        time.sleep(0.3)
        return done
    monkeypatch.setattr(save, step, slow)

    async def scenario():
        task = asyncio.create_task(save.save_url(site + "/a.pdf", tmp_path, max_bytes=5_000_000))
        await asyncio.to_thread(reached.wait, 10)
        assert len(left(tmp_path)) == 1                # 対照: もう物はできている
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert left(tmp_path) == []


def test_many_files_of_the_same_name_do_not_stop_the_server(site, tmp_path, monkeypatch):
    """目的: 同じ名前が 900 個あるフォルダでも、名前を探す間に event loop が止まらず、置き場所の確認は使う名前の 1 回だけであること。
    許可の外を指すリンクが同じ名前で置いてあっても、上書きも失敗もせず、次の番号になること。"""
    Files.routes["/a.pdf"] = (200, {}, PDF)
    (tmp_path / "a.pdf").symlink_to("/nonexistent/outside")
    for n in range(2, 900):
        (tmp_path / f"a ({n}).pdf").touch()
    real, asked = save._place, []  # noqa: SLF001
    monkeypatch.setattr(save, "_place", lambda *args: (time.sleep(0.3), real(*args))[1])

    async def scenario():
        gaps, last = [], time.monotonic()
        task = asyncio.create_task(save.save_url(site + "/a.pdf", tmp_path, max_bytes=5_000_000, approve=asked.append))
        while not task.done():
            await asyncio.sleep(0.01)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()
        return max(gaps), await task
    gap, got = asyncio.run(scenario())
    assert gap < 0.15 and got.path.name == "a (900).pdf" and asked == [got.path] and (tmp_path / "a.pdf").is_symlink()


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
    ("attachment; filename*=idna''%ff.pdf", "/spec.pdf", "application/pdf", PDF, "spec.pdf"),
])
def test_names_come_from_the_header_then_the_url_then_the_type(disposition, url, media, body, expected):
    """目的: 保存する名前の決め方（Content-Disposition → URL → 種類）と、中身に合う拡張子を付けること。フォルダの部分は落とすこと。"""
    headers = httpx.Headers({"content-type": media, **({"content-disposition": disposition} if disposition else {})})
    assert save.file_name(headers, "http://files.test" + url, body) == expected


def test_a_file_unpacked_on_the_way_is_named_for_what_it_is(site, tmp_path):
    """目的: `.gz` のファイルを、サーバーが通信の圧縮（Content-Encoding: gzip）として送ると、受け取る途中で展開される。
    中身に合わせて、名前からも .gz を外すこと（以前は src.tar.tar になり、表は断られた）。"""
    tar = b"\0" * 257 + b"ustar" + b"\0" * 5000
    for name, body, expected in (("src.tar.gz", tar, "src.tar"), ("src.tgz", tar, "src (2).tar"), ("list.csv.gz", b"a,b\n1,2\n", "list.csv"),
                                 ("spec.pdf", PDF, "spec.pdf")):
        Files.routes[f"/{name}"] = (200, {"Content-Encoding": "gzip"}, gzip.compress(body))
        got = get(f"{site}/{name}", tmp_path)
        assert got.path.name == expected and got.path.read_bytes() == body
    (tmp_path / "in.sh.gz").touch()
    Files.routes["/in.sh.gz"] = (200, {"Content-Encoding": "gzip"}, gzip.compress(b"echo hi"))
    with pytest.raises(save.SaveError, match="実行できるファイル"):
        get(site + "/in.sh.gz", tmp_path)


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
    # 中に PDF の印を隠した実行ファイル（Windows・Linux・macOS・スクリプト）
    *((f"hidden{n}.pdf", "application/pdf", sign + b"\0" * 60 + b"%PDF-1.4" + b"\0" * 5000)
      for n, sign in enumerate((b"MZ\x90\x00", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"#!/bin/sh\n"))),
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


def test_keys_in_urls_do_not_reach_the_log(site, tmp_path, caplog):
    """目的: 本体の記録の設定（INFO）で、取りに行った URL の query（鍵・署名）と user:pass@ が、転送先の分も失敗の分も記録に出ないこと。
    根拠: httpx は INFO で URL を丸ごと書く。"""
    import app.main  # noqa: F401 - 記録の設定は本体の読み込みで決まる

    Files.routes |= {"/spec.pdf?key=himitsu": (302, {"Location": "/cdn/spec.pdf?X-Amz-Signature=himitsu"}, b""),
                     "/cdn/spec.pdf?X-Amz-Signature=himitsu": (200, {}, PDF), "/page?key=himitsu": (200, {"Content-Type": "text/html"}, b"<html><p>x</p></html>")}
    with caplog.at_level(logging.INFO):
        logging.getLogger("control_deck").info("対照")
        get(site + "/spec.pdf?key=himitsu", tmp_path)
        with pytest.raises(save.SaveError):
            get(site + "/none.pdf?key=himitsu", tmp_path)
        assert asyncio.run(fetch.collect(site.replace("//", "//himitsu:himitsu@") + "/page?key=himitsu"))["http_status"] == 200
        with pytest.raises(nodes.NodeError) as error:
            asyncio.run(nodes.node_http_download({"url": "http://down.test:1/a?key=himitsu", "path": str(tmp_path / "x")}, {}))
    assert "対照" in caplog.text and "himitsu" not in caplog.text and "himitsu" not in str(error.value)
    assert logging.getLogger("httpx").level == logging.getLogger("httpcore").level == logging.WARNING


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


def _start(client, url, folder) -> str:
    return client.post(SAVES, json={"url": url, "directory": str(folder)}, headers=CSRF_HEADERS).json()["job_id"]


def test_slow_saves_do_not_keep_a_conversation_waiting(admin_client, site, folder):
    """目的: 遅い相手からの保存をいくつ頼んでも、動くのは 2 件までで、残りは共通の Job の枠を持たずに待ち、会話の Job がすぐ始まること。
    1 件やめると、待っていた次が動くこと。根拠: 共通の枠は 4 つで、4 件の保存が全部を使うと、会話が始まらなかった。"""
    from app.jobs import service as jobs

    Files.routes["/big.zip"] = (200, {"size": 3_000_000, "hold": True}, b"PK\x03\x04" + b"\0" * 900_000)
    ids = [_start(admin_client, site + "/big.zip", folder) for _ in range(6)]

    def states():
        return [jobs.get(i).status for i in ids]
    assert states() == ["running"] * 2 + ["queued"] * 4
    ran = threading.Event()

    async def talk(_job):
        ran.set()
        return {}

    async def ask():
        return jobs.create("chat.completion", "会話", talk)
    admin_client.portal.call(ask)
    assert ran.wait(2)
    assert admin_client.post(f"{SAVES}/{ids[0]}/cancel", headers=CSRF_HEADERS).status_code == 200
    for _ in range(200):
        if states()[2] == "running":
            break
        time.sleep(0.025)
    assert states()[1:] == ["running"] * 2 + ["queued"] * 3
    for i in ids[1:]:
        admin_client.post(f"{SAVES}/{i}/cancel", headers=CSRF_HEADERS)
    for _ in range(200):
        if not left(folder) and set(states()) == {"canceled"}:
            break
        time.sleep(0.025)
    assert left(folder) == [] and set(states()) == {"canceled"}


def test_slow_knowledge_urls_do_not_keep_a_conversation_waiting(admin_client, site, folder, monkeypatch):
    """目的: 少しずつ届く相手からの Knowledge の URL 取り込みと、ファイル画面の保存を一緒に頼んでも、共通の枠が 1 つ残り、会話の Job がすぐ始まること。
    原本の取得は全体の締め切りで止まり、理由が出て、一時の写しも残らないこと。"""
    from app.jobs import service as jobs
    from app.knowledge import upload
    from app.workflows import rag

    from app.knowledge import store
    collection = "fixture-url-slow"
    store.create_collection(collection)
    monkeypatch.setattr(upload, "URL_DEADLINE_S", 2)
    Files.routes |= {"/slow.pdf": (200, {"size": 30_000_000, "drip": True, "Content-Type": "application/pdf"}, PDF + b"\0" * 70_000),
                     "/big.zip": (200, {"size": 3_000_000, "hold": True}, b"PK\x03\x04" + b"\0" * 900_000)}
    ids = [admin_client.post(f"/api/v1/knowledge/collections/{collection}/ingest-jobs", json={"url": site + "/slow.pdf"}, headers=CSRF_HEADERS).json()["job_id"] for _ in range(4)]
    saves = [_start(admin_client, site + "/big.zip", folder) for _ in range(2)]
    assert [jobs.get(i).status for i in ids + saves] == ["running"] * 2 + ["queued"] * 2 + ["running", "queued"]
    ran = threading.Event()

    async def talk(_job):
        ran.set()
        return {}

    async def ask():
        return jobs.create("chat.completion", "会話", talk)
    admin_client.portal.call(ask)
    assert ran.wait(1.5)
    for i in saves:
        admin_client.post(f"{SAVES}/{i}/cancel", headers=CSRF_HEADERS)
    for _ in range(400):
        if {jobs.get(i).status for i in ids} == {"failed"}:
            break
        time.sleep(0.025)
    assert all(jobs.get(i).status == "failed" and "終わらないため、やめました" in jobs.get(i).error for i in ids), [jobs.get(i).error for i in ids]
    assert not upload.root().exists() or left(upload.root()) == []


def test_a_save_cut_by_a_restart_is_shown_until_it_is_closed(admin_client, client, site, folder, monkeypatch):
    """目的: 再起動で途切れ、続きも始められなかった保存が、一覧から黙って消えず「中断しました」と出て、閉じると消えること。
    続きの Job ができた物・これから続きを始める物は、二重に出さない。1 日を過ぎた物は出さない（時差のある地域でも同じ）。ほかの人は消せない。"""
    import datetime as dt

    from app.config import get_config
    from app.database import SessionLocal
    from app.files import url_save
    from app.jobs import service as jobs
    from app.models import Job as Row, User, utcnow

    made = {}
    with SessionLocal() as db:
        owner = db.query(User).filter(User.username == "admin").one().id
        for name, error, hours in (("lost", "再開できませんでした: ValueError", 0), ("gone", "バックエンド再起動により中断されました", 20), ("old", "同上", 30),
                                   ("moved", "再起動のあと Job x で続きから再開しました", 0), ("soon", "サーバーの停止により中断しました", 0)):
            made[name] = uuid.uuid4().hex[:12]
            db.add(Row(id=made[name], kind=url_save.KIND, title=f"URL から保存: {site}/{name}.pdf", status="interrupted", error=error,
                       owner_user_id=owner, finished_at=utcnow() - dt.timedelta(hours=hours)))
        db.commit()
    record = jobs._resume_dir() / f"{made['soon']}.json"  # noqa: SLF001
    record.write_text("{}")

    def shown():
        return {row["source"].rpartition("/")[2]: row for row in admin_client.get(SAVES).json() if row["id"] in made.values()}
    try:
        rows = shown()
        assert set(rows) == {"lost.pdf", "gone.pdf"} and {row["status"] for row in rows.values()} == {"interrupted"}
        assert all(row["error"] == "中断しました。もう一度始めてください" for row in rows.values())
        monkeypatch.setattr(get_config().jobs, "auto_resume", False)       # 自動で続けない設定なら、待っても続きは始まらない
        assert set(shown()) == {"lost.pdf", "gone.pdf", "soon.pdf"}
        assert admin_client.post(f"{SAVES}/{made['lost']}/cancel", headers=CSRF_HEADERS).status_code == 200
        assert set(shown()) == {"gone.pdf", "soon.pdf"}
        login_as(client, "operator")
        assert client.post(f"{SAVES}/{made['gone']}/cancel", headers=CSRF_HEADERS).status_code == 404
    finally:
        client.cookies.clear()
        record.unlink(missing_ok=True)
        with SessionLocal() as db:
            db.query(Row).filter(Row.id.in_(made.values())).delete()
            db.commit()


def test_a_folder_swapped_while_receiving_is_not_followed(admin_client, site, folder, tmp_path, monkeypatch):
    """目的: 受け取っている間に、保存先のフォルダが許可の外へのリンクに替わったら、保存せず、外の場所を理由の文に出さないこと。"""
    Files.routes["/spec.pdf"] = (200, {}, PDF)
    place, sub = folder / "sub", tmp_path / "outside"
    place.mkdir()
    real = save._place  # noqa: SLF001

    def swapped(*args):
        place.rename(sub)
        place.symlink_to(sub)
        return real(*args)
    monkeypatch.setattr(save, "_place", swapped)
    row = _wait(admin_client, _start(admin_client, site + "/spec.pdf", place), "succeeded", "failed")
    assert row["status"] == "failed" and "使える場所の外" in row["error"] and str(tmp_path) not in row["error"] and left(sub) == []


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


@pytest.mark.parametrize("media,encoding", [
    ("text/csv; charset=EUC-JP", "euc-jp"), ("text/csv; charset=\"Shift_JIS\"", "cp932"), ("text/csv; charset=utf-16", "utf-16"), ("text/csv", "utf-16"),
    ("text/csv", "euc-jp"), ("text/csv", "iso-2022-jp"), ("text/csv", "cp932"), ("text/csv", "utf-8-sig")])
def test_text_is_registered_readable(site, chat, media, encoding):
    """目的: 応答の申告・先頭の印・中身から文字コードを決め、文字化けしたまま「保存しました」と言わないこと。"""
    _conv, ask, registered = chat
    words = "型番と電圧の表,値\n電源の部品です,200\n"
    Files.routes["/hyou.csv"] = (200, {"Content-Type": media}, words.encode(encoding))
    assert "保存しました" in ask(site + "/hyou.csv")[0] and registered == [("hyou.csv", words)]


@pytest.mark.parametrize("words,encoding", [
    ("容量,型番,電圧\n10,ABC,200\n20,DEF,400\n", "euc-jp"), ("品名,単価\n" + "GaN,120\n" * 200, "euc-jp"), ("ケーブル,コネクタ\n1,2\n", "euc-jp"), ("都道府県,市区町村,人口\n", "euc-jp"),
    ("ﾔﾏﾀﾞ ﾀﾛｳ\n", "cp932"), ("ｶﾅ,1\n", "cp932"), ("ﾃﾞｰﾀﾍﾞｰｽ,ﾌﾟﾘﾝﾀ\n", "cp932"), ("ｺﾉ ﾃﾞﾝｷｭｳﾊ 100V ﾃﾞ ﾂｶｲﾏｽ\n", "cp932"), ("品名,ｹｰﾌﾞﾙ\n電源ﾕﾆｯﾄ,ﾊﾟｿｺﾝの電源\n", "cp932")])
def test_short_tables_without_a_declared_charset_are_told_apart(site, chat, words, encoding):
    """目的: 漢字だけの EUC-JP の表が、半角カナの並びに化けたまま「保存しました」にならず、Shift_JIS の半角カナの普通の文も壊さないこと。"""
    _conv, ask, registered = chat
    Files.routes["/hyou.csv"] = (200, {"Content-Type": "text/csv"}, words.encode(encoding))
    assert "保存しました" in ask(site + "/hyou.csv")[0] and registered == [("hyou.csv", words)]


def test_text_that_cannot_be_read_or_kept_whole_is_said_so(site, chat):
    """目的: 読めない文字が多ければ保存を断り、上限で切ったら、切ったことと全体の長さを言うこと。半角カナの表は文字化けと取り違えない。"""
    from app.workflows import chat_attachments

    _conv, ask, registered = chat
    limit = chat_attachments.MAX_TEXT_CHARS
    kana = "ｶﾌﾞｼｷｶﾞｲｼｬ､ﾀﾛｳ,100\nﾔﾏﾀﾞ ﾊﾅｺ,200\n"
    Files.routes |= {"/bad.txt": (200, {"Content-Type": "text/plain"}, "型番と電圧の表".encode("utf-16-le")), "/long.txt": (200, {"Content-Type": "text/plain"}, b"abcd\n" * (limit // 5 + 100)),
                     "/kana.csv": (200, {"Content-Type": "text/csv"}, kana.encode("cp932"))}
    Files.routes["/cn.csv"] = (200, {"Content-Type": "text/csv"}, "中文内容测试，说明书\n".encode("gb18030"))       # 半角カナの並びとして読めてしまっていた
    for name in ("bad.txt", "cn.csv"):
        text, record = ask(f"{site}/{name}")
        assert record["error"] == "unreadable" and "読めない文字" in text and registered == []
    text, _ = ask(site + "/long.txt")
    assert "先頭の" in text and f"{limit:,}" in text and f"{limit + 500:,}" in text and len(registered[0][1]) == limit
    text, _ = ask(site + "/kana.csv")
    assert "先頭の" not in text and registered[1] == ("kana.csv", kana)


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
        pdfs.append((collection, path.name, path.read_bytes(), kw["title"], kw["url"], kw["ext_id"]))
        return {"doc_id": 1, "added_chunks": 3}

    async def ingest_text(name, text, source, *_a, **_kw):
        texts.append((text, source))
        return {"added_chunks": 1}
    monkeypatch.setattr(register, "ingest_file", ingest_file)
    monkeypatch.setattr(knowledge_router, "_ingest", ingest_text)
    from app.knowledge import store
    collection = "fixture-url-pdf"
    store.create_collection(collection)
    Files.routes |= {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /no/"),
                     "/get?id=1": (302, {"Location": "/cdn/spec.pdf?sig=himitsu"}, b""), "/cdn/spec.pdf?sig=himitsu": (200, {"Content-Type": "application/pdf"}, PDF),
                     "/page": (200, {"Content-Type": "text/html; charset=utf-8"}, ("<html><title>題</title><p>" + "本文です。" * 60 + "</p></html>").encode())}

    def ingest(path):
        job = admin_client.post(f"/api/v1/knowledge/collections/{collection}/ingest-jobs", json={"url": site + path, "source": ""}, headers=CSRF_HEADERS).json()["job_id"]
        for _ in range(400):
            if jobs.get(job).status not in ("queued", "running"):
                return jobs.get(job)
            time.sleep(0.025)
        raise AssertionError("終わりません")
    done = ingest("/get?id=1")
    assert done.status == "succeeded" and done.result["added_chunks"] == 3, done.error
    assert pdfs == [(collection, "document.pdf", PDF, site + "/", site + "/", __import__("app.knowledge.url_origin", fromlist=["authorize"]).authorize(site + "/get?id=1", collection, 0).origin.ext_id)] and texts == []      # 出典は渡した URL（移動先の鍵は残さない）
    Files.hits.clear()
    assert ingest("/page").status == "succeeded" and "本文です" in texts[0][0] and len(pdfs) == 1
    assert Files.hits == ["/page"]            # 普通のページは 1 回だけ取る（PDF かどうかを見るために、2 回取りに行かない）
    refused = admin_client.post(f"/api/v1/knowledge/collections/{collection}/ingest-jobs", json={"url": site + "/no/a.pdf", "source": ""}, headers=CSRF_HEADERS)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "robots_denied"       # 断られたサイトは、始める前に（画面が設定を変える道を出せる形で）返す
    assert not upload.root().exists() or left(upload.root()) == []


def test_knowledge_credential_url_is_rejected_before_fetch(admin_client, site, monkeypatch):
    from app.workflows import rag
    monkeypatch.setattr(rag, "collection_exists", lambda name: True)
    for route in ("documents", "ingest-jobs"):
        for suffix in ("/doc?token=SECRET", "/doc?api_key=SECRET"):
            Files.hits.clear()
            response = admin_client.post(f"/api/v1/knowledge/collections/c/{route}",
                                         json={"url": site + suffix}, headers=CSRF_HEADERS)
            assert response.status_code == 422
            assert "SECRET" not in response.text and Files.hits == []
