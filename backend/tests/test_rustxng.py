"""RustXNG（SearXNG と同じ形で答える検索エンジン）の導入・設定・検索。

目的:
- 導入: 版と SHA-256 の合う実行ファイルだけが置かれ、合わなければ何も残らないこと。
- 設定: 「検索サイトの結果の画面も読む」は既定で切。管理者だけが変えられ、変えたら TOML が書き直され、動いていれば起動し直すこと。
- 検索: 選んだときだけ RustXNG へ聞き、名前が出典とエラーに出て、切の設定を検索の側から素通りできないこと。

根拠: 2026-12-25 利用者「SearXNGよりRustXNGの方がいいとかあるか？評価して。」「画面を読む機能を設定できるようにし、規定OfFとしておいて」。
  結果の画面の自動取得を規約で禁じているサイトがある（docs/research-rustxng.md）。何も選んでいない利用者の動きは変えない
  （そちらは test_macos_ai・test_offline_research・test_searxng_helper が同じ期待値のまま見る）。
対象: file:backend/app/features/rustxng.py, file:backend/app/workflows/searxng.py, file:backend/app/workflows/research_tools.py,
  file:scripts/setup-rustxng.sh, api:PUT /api/v1/features/rustxng/settings
評価: 本物の RustXNG は使わない（取得していない）。偽の実行ファイルと手元の HTTP サーバーで、置かれた物・渡した設定・届いた問い合わせを見る。
"""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.features import registry, rustxng
from app.workflows import research_tools, searxng
from tests.conftest import CSRF_HEADERS
from tests.machine import needs

REPO = Path(__file__).resolve().parents[2]
SETUP = REPO / "scripts" / "setup-rustxng.sh"
SHA = {
    "aarch64-apple-darwin": "1f24e1f917931ede11799668408db34c689402a8fc5cbfa2a15350f98a5e4092",
    "x86_64-apple-darwin": "8a63dbeaef836ec21a933cad7af45b925c9f5060e05f1a92c1705f7c588b072d",
    "x86_64-unknown-linux-musl": "d1e711404fc03f0cbdbfd7c6f2b6090614655132fbc660a6fdfa6607700623c1",
    "aarch64-unknown-linux-gnu": "02b0ff2d680d6be9ebf836608f79a6531fddf2353d9d8f8c30d2e5f9547afeff",
}


class Server(http.server.ThreadingHTTPServer):
    """手元の HTTP サーバー。answers の道に答え、届いた要求を asked に残す。"""

    def __init__(self, answers: dict[str, tuple[int, bytes]]):
        self.answers, self.asked = answers, []
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parts = urlsplit(self.path)
        if parts.path != "/healthz":
            self.server.asked.append((parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}))
        status, body = self.server.answers.get(parts.path, (404, b""))
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def serve():
    servers = []

    def start(answers):
        servers.append(Server(answers))
        return servers[-1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def home(monkeypatch, tmp_path):
    """導入済みの RustXNG（実行ファイルは無い）。設定の置き場も試験用に分ける。"""
    place = tmp_path / "rustxng"
    place.mkdir()
    (place / "run.sh").write_text("#!/bin/sh\n")
    (place / "VERSION").write_text("1.4.1\n")
    monkeypatch.setitem(registry.FEATURES["rustxng"], "install_dir", str(place))
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    return place


def config(home: Path) -> dict:
    return tomllib.loads((home / "rustxng.toml").read_text(encoding="utf-8"))


# ---- 導入 ----


def test_setup_pins_the_official_version_and_hashes():
    """目的: 取りに行く版・場所・SHA-256 が、確かめた値から黙って変わらないこと。対象: setup-rustxng.sh・registry の pinned。
    評価: 4 つの機種の値が一致し、環境変数で取得元を変えられず、RustXNG の自分自身の更新（--update）を呼ばない。"""
    text = SETUP.read_text(encoding="utf-8")
    assert dict(re.findall(r"TARGET=(\S+);\s+SHA256=([0-9a-f]{64})", text)) == SHA
    assert 'RELEASE="https://github.com/RustXNG/RustXNG/releases/download"' in text
    assert f'VERSION="{registry.FEATURES["rustxng"]["pinned"]}"' in text
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "--update" not in code and not re.search(r"\$\{(RUSTXNG|SEARXNG)\w*:?-", code)


@pytest.fixture()
def installer(client, serve, tmp_path):
    """取得元と SHA-256 だけを手元のサーバーと偽の実行ファイルに書き換えた、導入スクリプトの写し。
    本物のスクリプトには、取得元を差し替える口を作らない（書き換えるのは写しだけ）。"""
    program = (f"#!{sys.executable}\nimport json, os, sys\n"
               "print(json.dumps([sys.argv[1:], os.getcwd(), sorted(k for k in os.environ if 'XNG' in k)]))\n").encode()
    server = serve({})
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "backend").symlink_to(REPO / "backend")
    (repo / "scripts" / "lib_paths.sh").write_text((REPO / "scripts" / "lib_paths.sh").read_text(encoding="utf-8"), encoding="utf-8")
    text = SETUP.read_text(encoding="utf-8")
    for old, new in (("https://github.com/RustXNG/RustXNG/releases/download", server.url), ("--proto '=https'", "--proto '=http'"),
                     *((sha, hashlib.sha256(program).hexdigest()) for sha in SHA.values())):
        assert old in text
        text = text.replace(old, new)
    (repo / "scripts" / "setup-rustxng.sh").write_text(text, encoding="utf-8")
    place = tmp_path / "home" / ".local" / "share" / "rustxng"
    env = {**os.environ, "HOME": str(tmp_path / "home"), "CONTROL_DECK_VENV": sys.prefix, "SEARXNG_PORT": "1", "RUSTXNG_IDLE_TIMEOUT": "1"}

    def run(body: bytes | None = program):
        server.answers.update({f"/v1.4.1/rustxng-v1.4.1-{target}": (200, body) if body is not None else (404, b"") for target in SHA})
        return subprocess.run(["bash", str(repo / "scripts" / "setup-rustxng.sh")], capture_output=True, text=True, env=env, timeout=120, check=False)

    run.server, run.place, run.env, run.program = server, place, env, program
    return run


def _registered() -> list:
    from app.database import SessionLocal
    from app.models import ManagedApplication

    with SessionLocal() as db:
        return [a for a in db.query(ManagedApplication).all() if a.name == "RustXNG"]


@needs("curl")
@pytest.mark.parametrize("body", [b"tampered", b"", None], ids=["tampered", "empty", "missing"])
def test_setup_leaves_nothing_when_the_file_does_not_match(installer, body):
    """目的: すり替わった物・途中で切れた物・無かった物を、置きも動かしもしないこと。評価: 失敗で終わり、導入先は空、登録もされない。"""
    result = installer(body)
    assert result.returncode != 0 and "導入していません" in result.stderr
    assert list(installer.place.iterdir()) == [] and _registered() == []


@needs("curl")
def test_setup_installs_once_and_registers(installer, monkeypatch):
    """目的: 合う物は置かれ、既定の設定（画面を読まない・この機械からだけ）で登録され、2 度目は取りに行かないこと。
    評価: 取得は 1 回。起動用の台本は --config だけを渡し、設定を上書きしうる環境変数を外す。"""
    from app.database import SessionLocal

    first, again = installer(), installer(b"another")
    try:
        assert first.returncode == 0 and again.returncode == 0, first.stderr + again.stderr
        assert len(installer.server.asked) == 1
        assert (installer.place / "rustxng").read_bytes() == installer.program and os.access(installer.place / "rustxng", os.X_OK)
        assert sorted(p.name for p in installer.place.iterdir()) == ["VERSION", "run.sh", "rustxng", "rustxng.toml"]
        assert config(installer.place) == {"use_default_settings": True, "server": {"bind_address": "127.0.0.1", "port": 29483}}
        app, = _registered()
        assert (app.script_path, app.web_port, app.auto_start) == (str(installer.place / "run.sh"), 29483, False)
        started = subprocess.run(["bash", str(installer.place / "run.sh")], capture_output=True, text=True, env=installer.env, timeout=30, check=True)
        assert json.loads(started.stdout) == [["--config", str(installer.place / "rustxng.toml")], os.path.realpath(installer.place), []]
        monkeypatch.setitem(registry.FEATURES["rustxng"], "install_dir", str(installer.place))
        state = registry.status("rustxng")
        assert state["installed"] and state["version"] == state["pinned"] == "1.4.1"
    finally:
        with SessionLocal() as db:
            for row in _registered():
                db.delete(db.merge(row))
            db.commit()


def test_automatic_updates_do_not_fetch_it(monkeypatch):
    """目的: 取りに行くのは利用者が押したときだけであること。対象: 毎日の自動更新の対象。評価: 版を固定した機能は外れ、ほかは残る。"""
    from app.features import auto_update

    base = {"installed": True, "managed": True, "error": "", "kind": "managed-script"}
    monkeypatch.setattr(registry, "list_features", lambda: [{**base, "id": "searxng", "pinned": ""}, {**base, "id": "rustxng", "pinned": "1.4.1"}])
    assert [item["id"] for item in auto_update.targets()] == ["searxng"]


# ---- 設定 ----


@pytest.mark.parametrize("stored", [None, "{broken", "[]", '{"rustxng": "on"}', '{"rustxng": {"read_pages": "false", "window": 1}}', b"\xff\xfe"],
                         ids=["none", "broken", "list", "text", "wrong-types", "not-utf8"])
def test_reading_pages_is_off_unless_clearly_on(home, stored):
    """目的: 何も選んでいない・設定が読めない・形が違うときは、画面を読まないこと。評価: 窓口は SearXNG、TOML に検索元の指定が無い。"""
    if stored is not None:
        path = registry._state_path()      # noqa: SLF001
        path.write_bytes(stored if isinstance(stored, bytes) else stored.encode())
    assert rustxng.settings() == {"window": "searxng", "read_pages": False}
    assert searxng.chosen() is searxng.SEARXNG
    rustxng.write_config()
    assert "engines" not in config(home)


@pytest.fixture()
def service(home, monkeypatch):
    """起動・停止の代わりに記録する。alive で動いているかを切り替える。"""
    calls = []

    class State:
        alive, stop_error, start_error = True, None, None
        pid, started = 101, "old"

    async def alive(url):
        return State.alive

    def stop(window):
        calls.append("stop")
        if State.stop_error is None:
            State.alive = False
        return State.stop_error

    def start(window):
        window.prepare()
        calls.append(("start", [e["name"] for e in config(home).get("engines", [])]))
        if State.start_error is None:
            State.alive = True
            State.pid += 1
            State.started = "new"
        return State.start_error

    def manager(window):
        return ({"status":"RUNNING","pid":State.pid,"started_at":State.started}
                if State.alive else {"status":"STOPPED","pid":None,"started_at":None})
    monkeypatch.setattr(searxng, "_managed_status", manager)
    monkeypatch.setattr(searxng, "_alive", alive)
    monkeypatch.setattr(searxng, "_stop_registered_app", stop)
    monkeypatch.setattr(searxng, "_start_registered_app", start)

    async def ready(url):
        return None

    monkeypatch.setattr(searxng, "_wait_alive", ready)
    State.calls = calls
    return State


PAGES = ["yahoo japan", "bing", "mojeek"]


def test_the_setting_rewrites_the_config_and_restarts(admin_client, home, service):
    """目的: 入切がすぐ効くこと。評価: 動いていれば止めてから新しい設定で起動し、止まっていれば止まったまま。
    入にしても、サイトの側が自動の問い合わせを断っている検索元（DuckDuckGo・Brave・Yandex・Qwant）は有効にならない。"""
    def put(**patch):
        return admin_client.put("/api/v1/features/rustxng/settings", json=patch, headers=CSRF_HEADERS)

    assert put(read_pages=True).json() == {"window": "searxng", "read_pages": True}
    assert service.calls == ["stop", ("start", PAGES)]
    assert config(home)["engines"] == [{"name": name, "disabled": False} for name in PAGES]
    assert put(window="rustxng").json() == {"window": "rustxng", "read_pages": True}
    assert len(service.calls) == 2                      # 窓口を選ぶだけなら起動し直さない
    service.alive = False
    assert put(read_pages=False).json() == {"window": "rustxng", "read_pages": False}
    assert service.calls[2:] == ["stop"] and "engines" not in config(home)
    card = next(f for f in admin_client.get("/api/v1/features").json() if f["id"] == "rustxng")
    assert card["rustxng"] == {"window": "rustxng", "read_pages": False} and card["category"] == "search"


def test_a_failed_restart_is_reported_and_never_keeps_the_old_config_running(admin_client, home, service, monkeypatch):
    """目的: 切にしたのに前の設定のまま動き続けることを、黙って見過ごさないこと。
    評価: 止められない・設定を書けないときは 422 で理由を返し、書けないときは起動しない。設定そのものは切で残る。"""
    rustxng.save({"read_pages": True})
    service.stop_error = "RustXNG の停止に失敗: busy"
    r = admin_client.put("/api/v1/features/rustxng/settings", json={"read_pages": False}, headers=CSRF_HEADERS)
    assert r.status_code == 422 and "busy" in r.json()["detail"]
    assert rustxng.settings()["read_pages"] is False and service.calls == ["stop"]
    assert rustxng.pending()


def test_it_does_not_start_when_the_config_cannot_be_written(client, home, monkeypatch):
    """目的: 設定を書けないとき、前の設定（画面を読む）のまま起動しないこと。対象: _start_registered_app。評価: OS に起動を頼まず、理由を返す。"""
    from app.applications import systemd
    from app.database import SessionLocal

    def refuse():
        raise OSError("read-only")

    monkeypatch.setattr(searxng.RUSTXNG, "prepare", refuse)
    monkeypatch.setattr(systemd, "start", lambda name: pytest.fail("前の設定のまま起動しようとした"))
    rustxng.register()
    try:
        assert "read-only" in searxng._start_registered_app(searxng.RUSTXNG)      # noqa: SLF001
    finally:
        with SessionLocal() as db:
            for row in _registered():
                db.delete(db.merge(row))
            db.commit()


def test_only_administrators_can_change_it(admin_client, home, service):
    """目的: 規約に関わる設定を、管理者だけが変えられること。評価: ほかの役割は 403。知らない項目・真偽でない値・未導入の窓口は 422 で、設定は変わらない。断った変更も監査に残る。"""
    from app.database import SessionLocal
    from app.models import AuditLog, Role, User
    from app.security.passwords import hash_password

    def put(body):
        return admin_client.put("/api/v1/features/rustxng/settings", json=body, headers=CSRF_HEADERS).status_code

    assert [put(body) for body in ({}, {"read_pages": "true"}, {"read_pages": True, "engines": ["qwant"]}, {"window": "duckduckgo"})] == [422] * 4
    (home / "run.sh").unlink()
    assert put({"window": "rustxng"}) == 422
    with SessionLocal() as db:
        last = db.query(AuditLog).filter(AuditLog.action == "feature.rustxng_settings").order_by(AuditLog.id.desc()).first()
        assert last.result != "success" and json.loads(last.metadata_json)["saved"] == {"window": "searxng", "read_pages": False}
        role = db.query(Role).filter(Role.name == "operator").one()
        db.add(User(username="rustxng-operator", password_hash=hash_password("rustxng-operator-9"), role_id=role.id))
        db.commit()
    admin_client.post("/api/v1/auth/login", json={"username": "rustxng-operator", "password": "rustxng-operator-9"}, headers=CSRF_HEADERS)
    assert put({"read_pages": True}) == 403
    assert rustxng.settings() == {"window": "searxng", "read_pages": False} and service.calls == []


# ---- 検索 ----


HITS = [{"title": "題", "url": "https://example.com/a", "content": "要約", "img_src": "https://example.com/a.png", "thumbnail_src": "https://example.com/t.png"}]


@pytest.fixture()
def window(home, serve, monkeypatch):
    """窓口に RustXNG を選び、手元のサーバーを RustXNG に見立てる。"""
    server = serve({"/healthz": (200, b"OK"), "/search": (200, json.dumps({"results": HITS}).encode())})
    monkeypatch.setattr(rustxng, "PORT", urlsplit(server.url).port)
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (time.time() + 3600, server.url))
    monkeypatch.setattr(searxng, "registered", lambda which=searxng.SEARXNG: which is searxng.RUSTXNG)
    rustxng.save({"window": "rustxng"})
    return server


def search(query="調べ物", **kwargs):
    return asyncio.run(research_tools.engine_search("searxng", query, 5, **kwargs))


def test_the_chosen_window_answers_and_is_named(window):
    """目的: 選んだ窓口へ、SearXNG と同じ形で聞き、出典に実際の名前が付くこと。対象: engine_search・画像の検索。評価: 届いた問い合わせと結果。"""
    assert search(categories="general,science,news", time_range="week", pageno=2) == [
        {"title": "題", "url": "https://example.com/a", "snippet": "要約", "source": "RustXNG"}]
    assert window.asked == [("/search", {"q": "調べ物", "format": "json", "categories": "general,science,news", "time_range": "week", "pageno": "2"})]
    image, = search(categories="images", retain_image_metadata=True)
    assert image["image_url"] == HITS[0]["img_src"] and image["image_thumbnail_url"] == HITS[0]["thumbnail_src"] and image["source"] == "RustXNG"


def test_the_off_setting_cannot_be_bypassed_from_a_search(window):
    """目的: 画面を読まない設定を、検索元の名指し（engines・検索の語の !bing）で素通りさせないこと。
    根拠: SearXNG と同じ形では、名指しは既定で無効の検索元も動かす。
    評価: engines の名指しは理由つきで断り、語の頭の ! は外す。文の中の ! は残す。URL で RustXNG を指しても同じ。"""
    with pytest.raises(research_tools.SearchEngineError, match="名指し"):
        search(engines="bing")
    search("!bing  !!g !important println! a!b", categories="general,science,news")
    rustxng.save({"window": "searxng"})
    search("!yjp 天気", searxng_url=window.url + "/")
    assert [query for _, query in window.asked] == [
        {"q": "bing  g important println! a!b", "format": "json", "categories": "general,science,news"}, {"q": "yjp 天気", "format": "json"}]


def test_a_site_filter_keeps_only_that_site(window):
    """目的: site: で場所を絞る検索（官公庁の資料・特許の番号探し・掲示板）に、頼んでいない場所の結果を混ぜないこと。
    根拠: RustXNG v1.4.1 の実物は site: を読まず、「site:python.org asyncio」に別のサイトの「Site」の項目を返した（2026-12-26）。
    評価: site: は送らず、そのホスト（下のホストを含む）と道にある結果だけを、件数の上限より先に選ぶ。似た名前のホストは入れない。無ければ 0 件。"""
    urls = ["https://example.com/a", "https://notgo.jp/a", "https://www.mhlw.go.jp/x", "https://go.jp.example.com/", "https://GO.jp/y",
            "https://patents.google.com/patent/JP1", "https://patents.google.com/advanced", "https://example.org/", "mailto:a@go.jp"]
    window.answers["/search"] = (200, json.dumps({"results": [{"title": "題", "url": url} for url in urls]}).encode())

    def found(query):
        return [hit["url"] for hit in search(query)]

    assert found("帯状疱疹 site:go.jp") == ["https://www.mhlw.go.jp/x", "https://GO.jp/y"]
    assert found("site:patents.google.com/patent 電池 正極") == ["https://patents.google.com/patent/JP1"]
    assert found("site:example.net 電池") == []
    assert len(found("website:go.jp とは")) == 5          # 語の途中は、場所の指定ではない
    with pytest.raises(research_tools.SearchEngineError, match="探す言葉"):
        search("site:go.jp")
    assert [query["q"] for _, query in window.asked] == ["帯状疱疹", "電池 正極", "電池", "website:go.jp とは"]


@pytest.mark.parametrize("case", ["down", "http-500"])
def test_a_failure_names_the_window_and_does_not_switch(window, monkeypatch, case):
    """目的: RustXNG を選んだ Mac で、つながらないときに検索の語を黙って DuckDuckGo へ送らず、失敗に実際の窓口の名前が出ること。
    評価: どちらも「RustXNG」の失敗。調査の検索の本数も、DuckDuckGo だけのときの少ない数にしない。"""
    from app import platforms
    from app.platforms.macos import MacPlatform

    async def refuse(*args, **kwargs):
        pytest.fail("別の会社へ検索の語を送った")

    async def nothing(url, which):
        return None

    monkeypatch.setattr(platforms, "host", MacPlatform())
    monkeypatch.setattr(research_tools, "_duck_search", refuse)
    monkeypatch.setattr(searxng, "registered", lambda which=searxng.SEARXNG: False)
    monkeypatch.setattr(searxng, "ensure_running", nothing)
    if case == "down":
        monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (time.time() + 3600, "http://127.0.0.1:9"))
    window.answers["/search"] = (500, b"")
    with pytest.raises(research_tools.SearchEngineError, match="^RustXNG "):
        search()
    assert asyncio.run(research_tools.web_room("searxng")) is None


def test_the_name_reaches_the_sources_of_a_report(window):
    """目的: 出典の一覧に、実際に使った窓口の名前が出ること。対象: run_search_tool・research_intent。評価: RustXNG の結果だけに名前が付き、ほかは web。"""
    from app.workflows import research_intent

    registered = []

    async def register(raw):
        registered.extend(raw)
        return [{**item, "reference_id": "R1"} for item in raw]

    asyncio.run(research_tools.run_search_tool({"name": "web_search", "arguments": '{"query": "調べ物"}'}, max_chars=2000, register=register,
                                               searx=research_tools.searx_for({}, "", "")))
    assert {item["source"] for item in registered} == {"RustXNG"}

    async def searx(query, limit, time_range, pageno):
        return [{"title": "a", "url": "https://example.com/a", "snippet": "調べ物", "source": "RustXNG"},
                {"title": "b", "url": "https://example.com/b", "snippet": "調べ物"}]

    async def read(url, *args, **kwargs):
        return {"title": url, "url": url, "text": "調べ物の本文", "date": ""}

    async def ranker(query, texts, keep):
        return [1.0] * len(texts)

    intent = research_intent.Intent(goal="調べ物", aspects=[research_intent.Aspect("調べ物", ["調べ物"])], simple=True)
    found = asyncio.run(research_intent.investigate(intent, searx=searx, base_url="", model="", rounds=1, read=read, ranker=ranker, llm=None))
    assert {s["url"][-1]: s["source"] for s in found.sources()} == {"a": "RustXNG", "b": "web"}


def test_warmup_starts_the_chosen_window(admin_client, window, monkeypatch):
    """目的: 先読みの起動が、選んだ窓口に向くこと。評価: 返る URL と、起動を頼んだ窓口。"""
    asked = []

    async def ensure(url, which):
        asked.append((url, which.label))

    monkeypatch.setattr(searxng, "ensure_running", ensure)
    r = admin_client.post("/api/v1/chat/searxng-warmup", headers=CSRF_HEADERS)
    assert r.json()["url"] == window.url
    assert asked == [(window.url, "RustXNG")]
