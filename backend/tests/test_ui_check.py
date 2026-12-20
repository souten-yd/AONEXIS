"""画面の機械検査の道具 control_deck.ui_check（LLM を使わない台本）。

目的:
- 入力の守り: 手元（localhost / 127.0.0.1 / [::1]）以外・ControlDeck 本体のポート・認証情報つき URL・範囲外の幅を断ること。
  ページが出す外への要求は route で遮ること。
- 検査の各項目（横スクロール・はみ出し・小さい押せる要素・切れた文字・重なり・console・失敗した要求・alt・ダークのコントラスト）が、
  わざと壊した見本（fixtures/ui_check/bad.html）で見つかり、問題のない見本（good.html）では 1 件も出ない（取りこぼしと誤検知）。
- 親の LLM へ返す本文が短いこと（上位 5 件・数行）。報告（kind ui_verify）の形に合い、画面写真が取り込まれること。
- 道具の出し分け（設定で切れる）。旧 ui-verifier の廃止（子の定義・設定・Playwright MCP の配線が残っていないこと・旧設定の値が残っても壊れないこと）。
根拠: 2026-12-20 利用者「UI verifier はめちゃ時間がかかっている・スクショだけだとツールで取れそう」。本番の ui-verifier は 93 分以上終わらなかった
（1 手ごとに会話全体を読み直す）。測定は ~/ControlDeck-評価/ui-check-20261220/。
対象: file:backend/app/integrations/opencode/ui_check.py, file:backend/app/addons/agent_mcp.py, file:backend/app/integrations/opencode/provider.py
"""
import asyncio
import functools
import http.server
import json
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.integrations.opencode import provider, reports, ui_check

FIXTURES = Path(__file__).parent / "fixtures" / "ui_check"
CHROME = bool(provider._browser_executable())  # noqa: SLF001
needs_chrome = pytest.mark.skipif(not CHROME, reason="Chrome が無い")


@pytest.fixture(scope="module")
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIXTURES))
    handler.log_message = lambda *a, **k: None   # type: ignore[method-assign]
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module")
def runs(server, tmp_path_factory):
    out = tmp_path_factory.mktemp("shots")

    async def go():
        bad = await ui_check.run({"url": f"{server}/bad.html"}, out / "bad", blocked_ports={8765})
        good = await ui_check.run({"url": f"{server}/good.html"}, out / "good", blocked_ports={8765})
        return bad, good

    bad, good = asyncio.run(go())
    return {"bad": bad, "good": good, "out": out}


# ---- 入力の守り ----
@pytest.mark.parametrize("url", [
    "http://example.com/", "https://evil.test:8443/", "http://192.168.1.5:3000/", "file:///etc/passwd",
    "http://127.0.0.1.evil.test/", "ftp://127.0.0.1/", "http://user:pw@127.0.0.1:3000/", "", None, 5,
    "http://127.0.0.1:8765/", "http://localhost:8765/login", "http://[::1]:8765/",
])
def test_urls_outside_loopback_or_controldeck_are_refused(url):
    with pytest.raises(ui_check.UiCheckRefused):
        ui_check.check_url(url, {8765})


@pytest.mark.parametrize("url", ["http://127.0.0.1:5173/", "http://localhost:3000/a?b=1", "https://127.0.0.1:18765/", "http://[::1]:8080/"])
def test_loopback_dev_servers_pass(url):
    assert ui_check.check_url(url, {8765}) == url


def test_plan_defaults_and_limits():
    planned = ui_check.plan({"url": "http://127.0.0.1:3000/"}, {8765})
    assert planned["combos"] == [(320, "light"), (390, "light"), (768, "light"), (1280, "light"), (1280, "dark"), (390, "dark")]
    assert ui_check.plan({"url": "http://127.0.0.1:3000/", "dark_widths": []}, {8765})["combos"][-1] == (1280, "light")
    for bad in ({}, {"url": "http://127.0.0.1:3000/", "widths": [50]}, {"url": "http://127.0.0.1:3000/", "widths": ["320"]},
                {"url": "http://127.0.0.1:3000/", "widths": [320, 321, 322, 323, 324, 325, 326]},
                {"url": "http://127.0.0.1:3000/", "widths": [], "dark_widths": []},
                {"url": "http://127.0.0.1:3000/", "nope": 1},
                {"urls": [f"http://127.0.0.1:{3000 + i}/" for i in range(ui_check.MAX_URLS + 1)]}):
        with pytest.raises(ui_check.UiCheckRefused):
            ui_check.plan(bad, {8765})
    many = ui_check.plan({"url": "http://127.0.0.1:3000/", "urls": ["http://127.0.0.1:3000/", "http://127.0.0.1:3001/"]}, {8765})
    assert many["urls"] == ["http://127.0.0.1:3000/", "http://127.0.0.1:3001/"]


def test_router_aborts_external_requests_and_the_controldeck_port():
    class _Req:
        def __init__(self, url):
            self.url = url

    class _Route:
        def __init__(self, url):
            self.request, self.did = _Req(url), None

        async def continue_(self):
            self.did = "continue"

        async def abort(self, reason):
            self.did = "abort"

    blocked: set[str] = set()
    handler = ui_check._router({8765}, blocked)  # noqa: SLF001

    async def go():
        out = {}
        for url in ("http://127.0.0.1:3000/a.js", "data:text/plain,x", "http://example.com/x.js",
                    "http://127.0.0.1:8765/api/v1/me", "https://cdn.example.org/f.woff2"):
            route = _Route(url)
            await handler(route)
            out[url] = route.did
        return out

    did = asyncio.run(go())
    assert [v for v in did.values()] == ["continue", "continue", "abort", "abort", "abort"]
    assert len(blocked) == 3


# ---- 検査の各項目（見本のページで。取りこぼしと誤検知） ----
@needs_chrome
def test_every_planted_problem_is_found_in_the_bad_page(runs):
    agg = runs["bad"]["agg"]
    kinds = {f["kind"] for f in agg["findings"]}
    assert {"hscroll", "offscreen", "tap", "clipped", "overlap", "noalt", "contrast", "console", "request"} <= kinds, kinds
    by_kind = {f["kind"]: f for f in agg["findings"]}
    assert by_kind["hscroll"]["combos"] == ["320", "390", "390D"]            # 768 以上では出ない
    assert "wide" in by_kind["offscreen"]["location"]
    assert "tiny" in by_kind["tap"]["location"] and set(by_kind["tap"]["combos"]) <= {"320", "390", "768", "390D"}
    assert "1280" not in by_kind["tap"]["combos"] and "1280D" not in by_kind["tap"]["combos"]   # 押せる大きさは指の幅だけ
    assert "div.clip" in by_kind["clipped"]["location"]
    assert "span.a" in by_kind["overlap"]["location"] and "span.b" in by_kind["overlap"]["location"]
    assert set(by_kind["contrast"]["combos"]) <= {"1280D", "390D"} and "lowc" in by_kind["contrast"]["location"] + str(
        [f["location"] for f in agg["findings"] if f["kind"] == "contrast"])
    assert "missing.json" in by_kind["request"]["detail"] and by_kind["request"]["severity"] == "minor"
    assert agg["verdict"] == "fail"
    assert runs["bad"]["screenshots"] == 6


@needs_chrome
def test_correct_ellipsis_big_buttons_inline_links_and_alt_are_not_flagged(runs):
    good = runs["good"]
    assert good["agg"]["findings"] == [], good["agg"]["findings"]
    assert good["agg"]["verdict"] == "pass"
    bad_locations = " ".join(f["location"] for f in runs["bad"]["agg"]["findings"])
    assert "div.ell" not in bad_locations and "button 十分" not in bad_locations     # 見本の正しい書き方は問題にしない


@needs_chrome
def test_screenshots_are_written_with_width_and_theme_in_the_name(runs):
    names = sorted(p.name for p in (runs["out"] / "bad").iterdir())
    assert names == sorted(["w320-light.png", "w390-light.png", "w768-light.png", "w1280-light.png", "w1280-dark.png", "w390-dark.png"])
    assert all(p.stat().st_size > 1000 for p in (runs["out"] / "bad").iterdir())


@needs_chrome
def test_unreachable_page_is_partial_not_a_false_pass(tmp_path):
    out = asyncio.run(ui_check.run({"url": "http://127.0.0.1:9/", "widths": [390], "dark_widths": []}, tmp_path, blocked_ports={8765}))
    assert out["agg"]["verdict"] == "partial" and out["agg"]["unverified"] and out["screenshots"] == 0


@needs_chrome
def test_wait_for_missing_selector_is_reported_as_unverified(server, tmp_path, monkeypatch):
    monkeypatch.setattr(ui_check, "WAIT_TIMEOUT_MS", 300)
    out = asyncio.run(ui_check.run({"url": f"{server}/good.html", "widths": [390], "dark_widths": [], "wait_for": "#nothing"},
                                   tmp_path, blocked_ports={8765}))
    assert out["agg"]["verdict"] == "partial" and "#nothing" in out["agg"]["unverified"][0]


@needs_chrome
def test_multiple_pages_get_page_prefixed_screenshots(server, tmp_path):
    out = asyncio.run(ui_check.run({"urls": [f"{server}/good.html", f"{server}/bad.html"], "widths": [390], "dark_widths": []},
                                   tmp_path, blocked_ports={8765}))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p1-w390-light.png", "p2-w390-light.png"]
    assert out["agg"]["verdict"] == "fail" and all(f["location"].startswith("[2]") or f["kind"] in ("console", "request")
                                                   for f in out["agg"]["findings"])


# ---- 出力の短さ・報告の形 ----
@needs_chrome
def test_text_returned_to_the_parent_is_short_and_the_report_has_everything(runs, tmp_path, monkeypatch):
    done = runs["bad"]
    short = ui_check.short_result(done["agg"], report_id="abc", screenshots=done["screenshots"], elapsed=done["elapsed"])
    assert len(short["top_findings"]) == ui_check.TOP and "more" in short
    assert len(json.dumps(short, ensure_ascii=False)) < 2600
    severities = [f["severity"] for f in short["top_findings"]]
    assert severities == sorted(severities, key=lambda s: ui_check.SEVERITY_ORDER[s])        # 重い順

    body = reports.ReportBody.model_validate(ui_check.report_body(done["agg"], urls=["http://127.0.0.1:1/"], title="", elapsed=done["elapsed"]))
    assert body.kind == "ui_verify" and body.verdict == "fail" and len(body.findings) == len(done["agg"]["findings"])
    assert len(body.checks) == 6 and {c.theme for c in body.checks} == {"light", "dark"}

    monkeypatch.setattr(reports, "data_dir", lambda: tmp_path)
    record = reports.save(body, owner_user_id=1, session="s", images_from=runs["out"] / "bad")
    assert record["missing_images"] == []
    assert len(list((tmp_path / "integrations" / "opencode" / "reports" / record["id"] / "images").iterdir())) == 6


def test_aggregate_merges_same_problem_across_widths_and_ranks_by_severity():
    def combo(width, theme="light", **found):
        return {"width": width, "theme": theme, "page": "", "screenshot": f"w{width}-{theme}.png", "found": found,
                "console": [], "failed": [], "page_errors": []}

    agg = ui_check.aggregate([
        combo(320, tap=[{"hint": "button.x", "w": 20, "h": 20}], hscroll={"scrollWidth": 400, "innerWidth": 320}),
        combo(390, tap=[{"hint": "button.x", "w": 20, "h": 20}]),
        combo(1280, "dark", contrast=[{"hint": "p.y", "count": 3, "ratio": 2.0, "need": 4.5, "fg": [1, 1, 1], "bg": [2, 2, 2]}]),
    ])
    assert [f["kind"] for f in agg["findings"]] == ["hscroll", "contrast", "tap"]
    assert agg["findings"][2]["combos"] == ["320", "390"]
    assert agg["verdict"] == "fail"
    assert ui_check.aggregate([combo(320)])["verdict"] == "pass"
    only_minor = ui_check.aggregate([combo(320, tap=[{"hint": "b", "w": 1, "h": 1}])])
    assert only_minor["verdict"] == "pass"       # 軽微だけなら通す（fail は major 以上）


# ---- 道具の出し分け・呼び出し ----
def test_tool_is_listed_only_when_enabled_and_chrome_exists(monkeypatch):
    from app.addons import agent_mcp

    monkeypatch.setattr(ui_check, "_chrome", lambda: "/usr/bin/google-chrome")
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    tool = agent_mcp._ui_check_tool()  # noqa: SLF001
    assert tool and tool["name"] == "control_deck.ui_check" and "steps" in json.dumps(tool["inputSchema"])
    assert "url" in json.dumps(tool["inputSchema"])
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS, "ui_check": False})
    assert agent_mcp._ui_check_tool() is None  # noqa: SLF001
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    monkeypatch.setattr(ui_check, "_chrome", lambda: "")
    assert agent_mcp._ui_check_tool() is None  # noqa: SLF001


def test_call_with_an_external_url_is_422_before_any_browser_starts(monkeypatch):
    from app.addons import agent_mcp

    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    monkeypatch.setattr(ui_check, "_run_browser", None, raising=False)

    class _User:
        id = 1

    with pytest.raises(HTTPException) as caught:
        asyncio.run(agent_mcp._run_ui_check({"url": "http://example.com/"}, _User(), {"sub": "opencode:s1"}, None, None))  # noqa: SLF001
    assert caught.value.status_code == 422


@needs_chrome
def test_call_saves_a_report_and_audits(server, tmp_path, monkeypatch):
    from app.addons import agent_mcp

    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS})
    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path / "integration")
    monkeypatch.setattr(reports, "data_dir", lambda: tmp_path / "data")
    seen = []
    monkeypatch.setattr(agent_mcp.audit, "record", lambda *a, **k: seen.append((a[1], k["metadata"])))

    class _User:
        id = 3

    out = asyncio.run(agent_mcp._run_ui_check({"url": f"{server}/bad.html", "widths": [320], "dark_widths": []},  # noqa: SLF001
                                              _User(), {"sub": "opencode:sess9"}, None, None))
    assert out["verdict"] == "fail" and out["report_id"] and seen[0][0] == "opencode.ui_check"
    record = reports.get(out["report_id"], owner_user_id=3)
    assert record["session"] == "sess9" and record["missing_images"] == [] and record["kind"] == "ui_verify"


@needs_chrome
def test_steps_reach_a_state_before_the_checks_and_failed_steps_are_unverified(server, tmp_path):
    base = {"url": f"{server}/steps.html", "widths": [390], "dark_widths": []}
    plain = asyncio.run(ui_check.run(base, tmp_path / "a", blocked_ports={8765}))
    assert plain["agg"]["findings"] == []                                   # 開く前は問題が無い
    opened = asyncio.run(ui_check.run({**base, "steps": [{"action": "click", "selector": "#open"},
                                                         {"action": "fill", "selector": "#name", "value": "x"},
                                                         {"action": "wait", "selector": "#late"}]}, tmp_path / "b", blocked_ports={8765}))
    assert {"hscroll", "offscreen"} <= {f["kind"] for f in opened["agg"]["findings"]}   # 手順のあとの状態を検査した
    broken = asyncio.run(ui_check.run({**base, "steps": [{"action": "click", "selector": "#nothing"}]}, tmp_path / "c", blocked_ports={8765}))
    assert broken["agg"]["verdict"] == "partial" and "手順 1" in broken["agg"]["unverified"][0]


@pytest.mark.parametrize("steps", [[{"action": "eval", "selector": "x"}], [{"action": "click"}], [{"action": "press"}],
                                   [{"action": "click", "selector": "a", "js": "1"}], "x", [{"action": "wait", "selector": "a"}] * 13])
def test_bad_steps_are_refused(steps):
    with pytest.raises(ui_check.UiCheckRefused):
        ui_check.plan({"url": "http://127.0.0.1:3000/", "steps": steps}, {8765})
