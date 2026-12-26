"""1 ページの取得の締め切り・つながらない IP・本文の抽出・PDF・ロボット確認の判定。

目的:
- `collect(timeout=…)` が、リダイレクト・PDF・ブラウザを含む 1 ページ全体の締め切りとして働くこと。
- つながらない IP があっても待たず、しかも**検査済みの IP だけ**へつなぎ、使わない接続を必ず閉じること。
- 本文の行を落とさないこと。普通のページをロボット確認と誤らず、確認のページを本文として通さないこと。
- 壊れた・暗号化された・長い PDF で落ちず、元の道へ戻ること。解析の子プロセスを残さないこと。

根拠: 2026-12-25 の実測（docs/PLAN-web-collector.md §8）。3 秒の設定で 12 秒かかる・本文が 20 字になる・確認のページを本文として
通す・PDF 14 件で 8 秒、のそれぞれを直した。
対象: file:backend/app/web_collector/fetch.py, file:backend/app/web_collector/egress.py, file:backend/app/web_collector/extract.py, file:backend/app/web_collector/worker.py
評価: 外へは出ない（相手はローカルの試験サーバーか、差し替えた接続）。時間は、決めた締め切りから大きく外れないこと（混んだ機械でも落ちない幅）で見る。
"""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import httpcore
import pytest

from app.security import offline
from app.web_collector import data_api, egress, extract, fetch, worker
from tests.test_ingest_stage1 import _text_pdf

LOOPS = [pytest.param(None, id="asyncio")]
try:
    import uvloop

    LOOPS.append(pytest.param(uvloop.new_event_loop, id="uvloop"))      # 本番の uvicorn が使う
except ImportError:
    pass


# ---- つながらない IP ----

class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, address: str) -> None:
        self.address, self.closed = address, False

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.closed = True


class _Net:
    """接続の代わり。plan: アドレス → (つながるまでの秒, 結果)。結果は "ok" / "refused" / "stubborn"（取り消しても 0.3 秒は動く）。"""

    def __init__(self, plan: dict) -> None:
        self.plan, self.tried, self.streams, self.cancelled = plan, [], [], []

    async def connect_tcp(self, address, port, **_kw):
        self.tried.append(address)
        seconds, result = self.plan[address]
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            self.cancelled.append(address)
            if result != "stubborn":
                raise
            await asyncio.sleep(0.3)
        if result == "refused":
            raise httpcore.ConnectError("refused")
        self.streams.append(_Stream(address))
        return self.streams[-1]


def _backend(plan: dict, addresses: list[str]) -> egress.GuardedBackend:
    backend = egress.GuardedBackend(egress.Policy(resolver_override={"site.test": addresses}))
    backend._inner = _Net(plan)
    return backend


def _run(loop, coro):
    async def then_settle():
        try:
            return await coro
        finally:
            await asyncio.sleep(0.4)            # サーバーの event loop は動き続ける（使わない接続の片付けを終わらせる）

    with asyncio.Runner(loop_factory=loop) as runner:
        return runner.run(then_settle())


@pytest.mark.parametrize("loop", LOOPS)
def test_a_dead_address_does_not_hold_up_the_connection(loop):
    """目的: 応答しない IP が先頭にあっても、少し後に次を試して、そちらを使うこと。
    評価: 1 秒かからずにつながり、応答しない側は取り消される。すぐ断られたときは、ずらす時間も待たない。"""
    backend = _backend({"8.8.8.8": (30, "ok"), "8.8.4.4": (0.01, "ok")}, ["8.8.8.8", "8.8.4.4"])
    started = time.monotonic()
    won = _run(loop, backend.connect_tcp("site.test", 443, timeout=30))
    assert won.address == "8.8.4.4" and not won.closed and time.monotonic() - started < 1.4
    assert backend._inner.cancelled == ["8.8.8.8"] and backend._inner.streams == [won]

    backend = _backend({a: (0, "refused") for a in ("8.8.8.8", "1.1.1.1", "9.9.9.9")} | {"8.8.4.4": (0, "ok")},
                       ["8.8.8.8", "1.1.1.1", "9.9.9.9", "8.8.4.4"])
    started = time.monotonic()
    assert _run(loop, backend.connect_tcp("site.test", 443)).address == "8.8.4.4"
    assert time.monotonic() - started < 0.4 + egress.STAGGER_S * 2

    backend = _backend({"8.8.8.8": (0, "refused"), "8.8.4.4": (0.01, "refused")}, ["8.8.8.8", "8.8.4.4"])
    with pytest.raises(httpcore.ConnectError, match="refused"):
        _run(loop, backend.connect_tcp("site.test", 443))


@pytest.mark.parametrize("loop", LOOPS)
def test_connections_that_are_not_used_are_closed(loop):
    """目的: 競争に負けた接続と、つながった直後に呼び出し側が取り消した接続を残さないこと。
    評価: 2 つともつながったとき、使わない側だけが閉じる。締め切りで取り消したときは、後からつながった物も全部閉じる。"""
    backend = _backend({"8.8.8.8": (5, "stubborn"), "8.8.4.4": (0.05, "ok")}, ["8.8.8.8", "8.8.4.4"])      # 負荷が高くても、勝つ側が入れ替わらない差
    won = _run(loop, backend.connect_tcp("site.test", 443))
    assert won.address == "8.8.4.4" and {s.address: s.closed for s in backend._inner.streams} == {"8.8.4.4": False, "8.8.8.8": True}

    backend = _backend({"8.8.8.8": (30, "stubborn"), "8.8.4.4": (30, "stubborn")}, ["8.8.8.8", "8.8.4.4"])

    async def cancelled_from_outside():
        async with asyncio.timeout(egress.STAGGER_S + 0.1):
            await backend.connect_tcp("site.test", 443)

    with pytest.raises(TimeoutError):
        _run(loop, cancelled_from_outside())
    assert len(backend._inner.streams) == 2 and all(s.closed for s in backend._inner.streams) and not egress._dropping


@pytest.mark.parametrize("loop", LOOPS)
def test_only_checked_addresses_are_raced(loop):
    """目的: 並べて試すようにしても、内部アドレスの遮断・DNS の差し替え対策・秘密の会話の停止を弱めないこと。
    評価: 内部の IP が 1 つでも混ざる・許可しないポート・オフライン調査では 1 つもつなぎに行かず、試す先は検査した IP だけ。"""
    for addresses in (["8.8.8.8", "10.0.0.1"], ["169.254.169.254"], ["8.8.8.8", "::1"], ["100.64.0.1", "8.8.8.8"]):
        backend = _backend({}, addresses)
        with pytest.raises(egress.EgressRejected):
            _run(loop, backend.connect_tcp("site.test", 443))
        assert backend._inner.tried == []
    backend = _backend({"8.8.8.8": (0, "ok")}, ["8.8.8.8"])
    with pytest.raises(egress.EgressRejected, match="ポート"):
        _run(loop, backend.connect_tcp("site.test", 22))
    with offline.confidential_scope(), pytest.raises(offline.ExternalResearchBlocked):
        _run(loop, backend.connect_tcp("site.test", 443))
    assert backend._inner.tried == []
    _run(loop, backend.connect_tcp("site.test", 443))
    assert backend._inner.tried == ["8.8.8.8"]


# ---- 1 ページ全体の締め切り ----

class _Slow(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        name, _, rest = self.path[1:].partition("/")
        try:
            if name == "hop":                                   # 0.3 秒ごとに次へ送る
                time.sleep(0.3)
                self.send_response(302)
                self.send_header("Location", f"/hop/{int(rest) + 1}" if int(rest) < 4 else "/page")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if name not in PAGES:                               # /robots.txt。どのページも読む前に見る決まりになった（2026-12-26）
                self.send_error(404)
                return
            body = PAGES[name]
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf" if body.startswith(b"%PDF") else "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            for i in range(0, len(body), 20 if name == "drip" else len(body)):
                self.wfile.write(body[i:i + (20 if name == "drip" else len(body))])
                if name == "drip":                              # 少しずつ送る（読みの時間切れには当たらない）
                    self.wfile.flush()
                    time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


PROSE = "窒化ガリウムのスイッチング素子は速く切り替わるため、ゲートの配線を短くする必要がある。"
PAGES = {
    "page": f"<html><head><title>題</title></head><body><p>{PROSE * 20}</p></body></html>".encode(),
    "drip": b"<html><body>" + b"<p>slow</p>" * 400 + b"</body></html>",
    "spa": b"<html><body><div id=root></div><noscript>You need to enable JavaScript to run this app.</noscript>"
           b"<script src=/static/js/main.js></script></body></html>",
    "pdf": _text_pdf(["Rated voltage is 200 volts."]),
}


@pytest.fixture()
def site():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    policy = egress.Policy(ports=frozenset({port}), allow_networks=("127.0.0.1/32",), resolver_override={"site.test": ["127.0.0.1"]})

    def collect(path, **kw):
        started = time.monotonic()
        page = asyncio.run(fetch.collect(f"http://site.test:{port}/{path}", policy=policy, **kw))
        return page, time.monotonic() - started

    yield collect
    httpd.shutdown()


def test_the_timeout_covers_the_whole_page(site, monkeypatch):
    """目的: 少しずつ届くページ・リダイレクトの連続・読むのに長くかかる PDF のどれでも、timeout 秒で返ること。
    根拠: 以前は 1 回の読みごとの上限で、3 秒の設定で 12 秒かかった。
    評価: どれも status が timeout で、0.8 秒の設定から大きく遅れない。締め切りに余裕があれば、同じ道で本文が取れる。"""
    assert site("hop/0", timeout=20)[0]["status"] == "success"        # 0.3 秒 × 5 回

    async def stuck(*_a, **_kw):
        await asyncio.sleep(30)

    for path in ("drip", "hop/0", "pdf"):
        if path == "pdf":
            monkeypatch.setattr(extract, "pdf_text", stuck)
        page, seconds = site(path, timeout=0.8)
        assert page["status"] == "timeout" and "0.8 秒" in page["error"] and 0.7 < seconds < 2.5, (path, page["status"], seconds)
        assert page["markdown"] == ""


def test_a_late_browser_returns_the_static_page(site, monkeypatch):
    """目的: ブラウザの描画が締め切りに間に合わなくても、もう取れている静的な結果を捨てず、Chrome の片付けも待たないこと。
    評価: 静的な取得の status のまま、警告付きで締め切りに返る。片付けは裏で最後まで終わる。
    残り時間が足りないときは、Chrome を起動もしない。"""
    from app.web_collector import browser, robots

    calls = []

    async def render(url, **_kw):
        calls.append("start")
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(1.0)
            calls.append("cleaned")

    async def ok(*_a, **_kw):
        return True, ""

    monkeypatch.setattr(browser, "is_enabled", lambda: True)
    monkeypatch.setattr(browser, "render", render)
    monkeypatch.setattr(robots, "check", ok)
    page, _ = site("spa", timeout=3, render="auto")
    assert calls == [] and any("時間が残っていません" in w for w in page["warnings"])

    monkeypatch.setattr(fetch, "RENDER_MIN_S", 0)
    real = fetch.collect

    async def then_keep_running(*args, **kw):                   # サーバーの event loop は、返した後も動き続ける
        started = time.monotonic()
        page = await real(*args, **kw)
        seconds, before = time.monotonic() - started, list(calls)
        await asyncio.sleep(1.5)
        return {**page, "seconds": seconds, "before": before}

    monkeypatch.setattr(fetch, "collect", then_keep_running)
    page, _ = site("spa", timeout=1.5, render="auto")
    assert page["http_status"] == 200 and any("間に合わず" in w for w in page["warnings"]) and "_html" not in page
    assert page["seconds"] < 2.3 and page["before"] == ["start"] and calls == ["start", "cleaned"]


def test_waiting_for_our_own_turn_does_not_use_up_the_timeout(monkeypatch):
    """目的: Google Patents を 10 秒おきに取る順番待ちで、後ろのページが時間切れにならないこと。
    根拠: 番号で 20 件まで続けて取り込む（knowledge/sources.py）。待つのはこちらの決めで、相手が遅いのではない。
    評価: 締め切りより長く順番を待っても、取れた結果が返る。"""
    async def fake(url, *, wait, **_kw):
        await wait(0.6)
        return {"status": "success", "title": "US1", "markdown": "claims", "links": [], "language": "en", "metadata": {},
                "warnings": [], "extractor": "data_api:google_patent"}

    monkeypatch.setattr(data_api, "fetch", fake)
    assert asyncio.run(fetch.collect("https://patents.google.com/patent/US1/en", timeout=0.3))["status"] == "success"


def test_a_cancelled_reading_leaves_no_child_process(tmp_path, monkeypatch):
    """目的: 締め切りで取り消された解析の子プロセスを、裏で動かし続けないこと（次のページが待たされ、CPU も使い続ける）。
    評価: 取り消した後すぐに子が終わり、次の要求は新しい子で答えが返る。別の event loop からも同じ worker を使える。"""
    script = tmp_path / "worker.py"
    script.write_text("import json, sys, time\n"
                      "for line in sys.stdin:\n"
                      "    d = json.loads(line)\n"
                      "    time.sleep(d.get('sleep', 0))\n"
                      "    print(json.dumps({'id': d['id'], 'ok': True}), flush=True)\n")
    monkeypatch.setattr(extract, "WORKER", script)
    w = extract._Worker()

    async def cancelled():
        async with asyncio.timeout(0.8):
            await w.run(Path(sys.executable), {"sleep": 60})

    assert asyncio.run(w.run(Path(sys.executable), {}))["ok"]
    child = w.proc
    with pytest.raises(TimeoutError):
        asyncio.run(cancelled())
    assert child.wait(timeout=5) != 0
    assert asyncio.run(w.run(Path(sys.executable), {}))["ok"] and w.proc.pid != child.pid
    asyncio.run(w.stop())


# ---- 本文 ----

def _read(html: str, url: str = "https://example.test/a") -> dict:
    return asyncio.run(extract.extract(html, url))


@pytest.fixture(autouse=True)
def _without_the_feature(monkeypatch):
    monkeypatch.setattr(extract, "worker_python", lambda: None)


@pytest.mark.parametrize("html,expected", [
    (f"<html><body><form action=/s><h1>学位論文</h1><p>{PROSE * 12}</p><input name=q><button>検索</button></form></body></html>", PROSE),
    (f"<html><body><header><h1>告知</h1><p>{PROSE * 12}</p></header><p>短い</p></body></html>", PROSE),
    (f'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE html><html><body><p>{PROSE}</p></body></html>', PROSE),
    ("<html><body><p>最初の<br>改行</p><p>一つの\n段落</p></body></html>", "一つの 段落"),
    ("<html><body><table><tr><td>電圧<td>200 V<tr><td>電流<td>5 A</table></body></html>", "| 電流 | 5 A |"),
    ("<html><body><pre><code>def f(x):\n    return x</code></pre></body></html>", "```\ndef f(x):\n    return x\n```"),
], ids=["form", "header", "xml宣言", "段落の中の改行", "閉じない表", "コード"])
def test_the_body_is_not_lost(html, expected):
    """目的: 本文が form・header の中にあるページ、XML 宣言の付いたページ、古い書き方の表・コードで、本文を落とさないこと。
    根拠: 北海道大学の学位論文のページが 20 字になった（form の中）。`<?xml encoding=…?>` で抽出が例外になった。
    評価: 期待する文字列が、Markdown の形で残る。"""
    out = _read(html)
    assert expected in out["markdown"], out["markdown"]
    assert "検索" not in out["markdown"] and not re.search("[\x00-\x08\x0e-\x1f]", out["markdown"])


def test_page_frames_are_still_removed():
    """目的: 本文を落とさないようにしても、本文が十分あるページのヘッダー・メニューの行は混ぜないこと。"""
    out = _read(f"<html><body><header>会社の案内</header><nav>製品</nav><main><p>{PROSE * 12}</p></main><footer>著作権</footer></body></html>")
    assert PROSE in out["markdown"] and not re.search("会社の案内|製品|著作権", out["markdown"])


def test_lost_paragraphs_are_put_back_in_place():
    """目的: resiliparse の「本文だけ」が落とした文章の塊を、元の位置に戻し、リンクの一覧は戻さないこと。
    評価: 部品が無くても確かめられるように、結果をつなぐ関数だけを見る。"""
    menu = "\n".join(f"\x01リンク{i}\x02" for i in range(9))
    whole = f"題\n{PROSE}\n{menu}\n中ほど\n{PROSE[::-1]}\n終わり"
    assert worker._with_lost_prose("題\n中ほど\n終わり", whole).splitlines() == ["題", "中ほど", PROSE[::-1], "終わり"]


def test_list_pages_are_told_from_articles():
    """目的: 記事の一覧・サイトの入口（文字の大半がリンク）を「本文だけ」に絞らず、見出しの一覧を残すこと。
    根拠: 伏せた採点で、ニュースの一覧 1 ページの見出し 10 行を全部落とした。評価: 見分ける関数（部品が無くても動く）で見る。"""
    headlines = "\n".join(f"\x01{PROSE[:30]}{i}\x02\n12月{i}日" for i in range(1, 9))
    article = f"{PROSE}\n\x01関連する記事\x02\n{PROSE}"
    assert worker._linked(headlines) >= worker.LIST_LINKS > worker._linked(article)


@pytest.mark.parametrize("html,url,date", [
    ('<script type="application/ld+json">{"datePublished": "2026-05-18T03:47:54Z", "dateModified": "2026-12-15"}</script>', "", "2026-05-18"),
    ('<meta content="2024/12/27" name="citation_date">', "", "2024-12-27"),
    ('<meta property="article:modified_time" content="Thu Dec 10 2026 06:27:30 GMT+0000">', "", "2026-12-10"),
    ("<p>公開日：2023年8月9日</p>", "", "2023-08-09"),
    ("<h1>Title</h1><p>October 18, 2026</p>", "", "2026-10-18"),
    ("<p>本文</p>", "https://example.test/blog/2026/09/14/post", "2026-09-14"),
    ("".join(f"<p>公開日: 2026/12/{d}</p>" for d in (21, 22, 23)), "", ""),        # 一覧のページ
    ('<meta name="date" content="2026-13-45">', "", ""),
    ('<meta name="date" content="2199-01-01">', "", ""),
], ids=["JSON-LD", "論文", "更新日だけ", "本文の公開日", "題名の下", "URL", "一覧", "ありえない日", "先の日"])
def test_dates_come_from_what_the_page_says(html, url, date):
    """目的: 日付を、ページが名乗る場所だけから決まりで取り、決まらないときは付けないこと（推し量った日付は、無いより悪い）。
    根拠: 以前の部品は、RFC 9114 に 1997 年、総務省の入口に 2009 年を付けていた。"""
    assert _read(f"<html><head><title>t</title></head><body>{html}</body></html>", url or "https://example.test/a")["metadata"].get("date", "") == date


def test_an_old_feature_environment_is_not_used(tmp_path, monkeypatch):
    """目的: 前の版（Trafilatura）で導入した専用 venv が残っていても、resiliparse が無ければ使わず、本体の Python で読めること。"""
    from app.features import registry

    monkeypatch.undo()
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path)
    venv = registry._feature_root("web-extract") / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(sys.executable)
    (venv / "lib/python3.12/site-packages/trafilatura").mkdir(parents=True)
    assert extract.worker_python() is None
    assert PROSE in _read(f"<p>{PROSE}</p>")["markdown"]
    (venv / "lib/python3.12/site-packages/resiliparse").mkdir()
    assert extract.worker_python() == venv / "bin" / "python"


# ---- ロボット確認 ----

@pytest.mark.parametrize("html,challenge", [
    (f"<title>研究所</title><script src=https://www.google.com/recaptcha/api.js></script><p>{PROSE * 6}</p>", False),
    (f"<title>記事</title><p>{PROSE * 6}</p><script src=/cdn-cgi/challenge-platform/scripts/jsd/main.js></script>", False),
    (f"<title>reCAPTCHA の仕組み</title><p>{PROSE * 40} Just a moment と表示される。</p>", False),
    ("<title>Verifying your browser | OpenReview</title><p>Verifying your browser before accessing openreview.net.</p>", True),
    ("<title>Just a moment...</title><script>window._cf_chl_opt={}</script>", True),
    ("<title>確認</title><p>あなたがボットでないことを確認しています！</p>", True),
    ("<title>pubmed</title><p>Cookies must be enabled to view this page.</p>", True),
    ("<title></title><div class=g-recaptcha></div>", True),
], ids=["reCAPTCHA付きの普通のページ", "Cloudflare付きの普通のページ", "ロボット確認の解説", "OpenReview", "Cloudflare", "Anubis", "Cookie", "部品だけ"])
def test_robot_checks_are_told_from_ordinary_pages(site, html, challenge):
    """目的: 部品の名前だけで普通のページを捨てず、確認のページは本文として通さないこと（どちらも回避はしない）。
    根拠: 産業技術総合研究所のページ（reCAPTCHA の script）を捨て、OpenReview の確認のページを本文として渡していた。"""
    PAGES["check"] = f"<html><head>{html}</head></html>".encode()
    page, _ = site("check")
    assert page["status"] == ("captcha" if challenge else "success"), page
    assert bool(page["markdown"]) is not challenge


# ---- PDF ----

def _locked_pdf() -> bytes:
    """開くのにパスワードが要る PDF（鍵の値はでたらめなので、どのパスワードでも開かない）。"""
    data = _text_pdf(["Secret text"])
    key = hashlib.sha256(b"x").hexdigest()
    lock = f"/Encrypt << /Filter /Standard /V 1 /R 2 /P -4 /O <{key}> /U <{key}> >> /ID [<{key[:32]}> <{key[:32]}>]"
    return data.replace(b"/Root 1 0 R", f"/Root 1 0 R {lock}".encode())


def test_web_pdf_stops_at_the_limits():
    """目的: 長い PDF でも、文字かページの上限で止まること。評価: 上限より後ろのページが無い。"""
    many = _text_pdf([f"Page number {i} describes the rated voltage of the unit." for i in range(120)])
    text, reader = asyncio.run(fetch._pdf_text(many, 10_000_000))
    assert reader == "pypdfium2" and f"number {fetch.PDF_MAX_PAGES - 1} " in text and f"number {fetch.PDF_MAX_PAGES} " not in text
    text, _ = asyncio.run(fetch._pdf_text(many, 500))
    assert len(text) <= 500 and "number 0 " in text and "number 20 " not in text


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext が無い")
@pytest.mark.parametrize("data", [_locked_pdf(), b"%PDF-1.7\nbroken", _text_pdf([""]), _text_pdf(["cut"])[:200]],
                         ids=["暗号化", "壊れている", "文字が無い", "途中で切れた"])
def test_unreadable_pdfs_do_not_break_the_page(site, data):
    """目的: 読めない PDF で例外を出さず、元の道（pdf_ingest）も試してから「読めない」と返すこと。その後の PDF は読めること。"""
    PAGES["bad"] = data
    page, _ = site("bad")
    assert page["status"] == "empty" and page["markdown"] == ""
    page, _ = site("pdf")
    assert page["status"] == "success" and "200 volts" in page["markdown"] and page["extractor"] == "pypdfium2"


def test_the_old_reader_is_used_when_the_new_one_fails_or_for_imports(site, monkeypatch):
    """目的: 新しい読みが失敗したら pdf_ingest で読み直すこと。知識への取り込み（表の桁をそろえる）は、はじめから pdf_ingest を使うこと。"""
    from app.knowledge import pdf_ingest
    from app.workflows import scrape_tools

    async def old(content, **_kw):
        return "表の桁をそろえた文字", 1

    async def broken(*_a, **_kw):
        raise RuntimeError("worker が終了しました")

    monkeypatch.setattr(pdf_ingest, "extract_text", old)
    assert site("pdf")[0]["extractor"] == "pypdfium2"
    page, _ = site("pdf", pdf_layout=True)
    assert page["markdown"] == "表の桁をそろえた文字" and page["extractor"] == "pdftotext"
    monkeypatch.setattr(extract, "pdf_text", broken)
    assert site("pdf")[0]["markdown"] == "表の桁をそろえた文字"
    asked = {}

    async def collect(url, **kw):
        asked.update(kw)
        return fetch._page(url, "success", markdown="x")

    monkeypatch.setattr(fetch, "collect", collect)
    asyncio.run(scrape_tools.fetch_document("https://example.test/a.pdf"))
    assert asked["pdf_layout"] is True
