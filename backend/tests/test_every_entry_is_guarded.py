"""外から届く全部の入口が、だれか分からない相手を断る。

目的: 認証を付け忘れた入口（HTTP・WebSocket）を、足したその日に見つける。ログインを要らないことにしている入口は、理由と返事をここに書いた物だけ。
根拠: 2026-12-23 安全の点検。約 1,000 の入口を 1 つずつ見て漏れは無かったが、付け忘れを止める試験が無かった。
対象: file:backend/app/main.py, file:backend/app/security/deps.py, file:backend/app/addons/proxy.py, file:backend/app/project_lab/webview.py
評価: 組み上がった本体から入口を全部取り出し、本当に要求を送る（1 件でも一覧に無い入口が 401 以外を返せば不合格）。
"""
from __future__ import annotations

import re

import pytest
from starlette.websockets import WebSocketDisconnect

from tests.conftest import CSRF_HEADERS

API = "/api/v1"
# ログインを要らない入口: (道の始まり, 返してよい番号, 理由)。ここに足すときは、だれでも呼べて困らない理由を書く。
OPEN = (
    ("/openapi.json", {200}, "口の一覧。中身は公開のソースと同じ"),
    ("/", {200, 404}, "画面の入れ物。中身の API は 401 になる"),
    (f"{API}/health", {200}, "生きているかだけ"),
    (f"{API}/meta", {200}, "画面の名前と、ログインしているかだけ"),
    (f"{API}/auth/login", {422}, "ログインそのもの。回数の制限がある"),
    (f"{API}/auth/logout", {200}, "自分の Cookie を消すだけ"),
    (f"{API}/auth/login/passkey/options", {200, 400, 404, 422}, "パスキーのログインの始まり"),
    (f"{API}/auth/login/passkey/verify", {400, 401, 422}, "パスキーのログインそのもの"),
    (f"{API}/companion/device/pair", {403}, "機器の組み付け。画面で出した 6 桁の番号が要り、回数の制限がある"),
    (f"{API}/addon-runtime/token/introspect", {200}, "鍵が有効かだけ。無効なら active は false（下で確かめる）"),
)
# Cookie ではなく、別の鍵で守る入口。鍵が無い・違うときは必ず断る。
OTHER_KEYS = {
    f"{API}/llm/": "API キー",
    f"{API}/hooks/": "道に入る長い鍵",
    f"{API}/companion/device/": "機器の鍵",
    f"{API}/addon-runtime/": "Add-on の短い鍵",
    f"{API}/addons/agent-mcp/": "司令塔・担い手の鍵",
    f"{API}/commander/leader-mcp/": "司令塔の鍵",
    f"{API}/project-lab/preview/": "道に入る短い鍵",
    "/project-view/": "道に入る短い鍵（または Cookie）",
    "/addon-frame/": "Add-on の枠の短い鍵",
}
REFUSED = {401, 403, 404}
SCREENS = "/{full_path:path}"
# 本文の形の検査が先に来る入口には、形の合う本文を送って、鍵の検査まで進ませる
BODIES = {f"{API}/commander/leader-mcp/call": {"name": "x"}, f"{API}/addons/agent-mcp/call": {"name": "x"}, f"{API}/companion/device/pair": {"code": "000000"}}
# 役割を問わず、ログインしていれば変えてよい物（自分の設定と、入口の中で Add-on ごとの権限を確かめる物）。
# それ以外の変える入口は、どの権限が要るかを宣言する。
LOGIN_ONLY = {
    f"{API}/auth/": "自分のパスワード・2 段階認証・セッション・パスキー",
    f"{API}/notification-settings": "自分の通知",
    f"{API}/push/": "自分の端末への通知",
    f"{API}/home-notices/": "自分のホームのお知らせ",
    f"{API}/news/": "自分のニュースの好み・読んだ印。取り直しと翻訳",
    f"{API}/addons/{{addon_id}}/": "Add-on の宣言ごとの権限を、入口の中で確かめる",
}
KEYS = {"no key": {}, "wrong key": {"Authorization": "Bearer wrong"}}


def _entries() -> list:
    from app.main import app

    def flat(items):
        for item in items:
            if type(item).__name__ == "_IncludedRouter":
                yield from flat(item.effective_candidates())
            elif getattr(item, "path_regex", None) is not None or getattr(item, "original_route", None) is not None:
                yield item

    # 画面の受け皿と部品の置き場（frontend/dist があるときだけ付く）は、API ではなく画面のファイルを返す。中身の API はこの試験の対象
    return [route for route in flat(app.routes) if getattr(route, "path", "") != SCREENS and type(route).__name__ != "Mount"]


def _screens_are_built() -> bool:
    from app.main import app

    return any(getattr(route, "path", "") == SCREENS for route in app.routes)


def _http() -> list[tuple[str, str]]:
    return sorted({(method, r.path) for r in _entries() for method in (getattr(r, "methods", None) or ()) if method not in ("HEAD", "OPTIONS")})


def _sockets() -> list[str]:
    """WebSocket の入口の全部。router を載せた先の始まり（/api/v1）まで含む道を取る（元の道だけだと、無い入口を叩いて「断った」と数える）。"""
    return sorted({route.path for route in _socket_routes()})


def _socket_routes() -> list:
    return [getattr(route, "starlette_route", None) or route for route in _entries() if not getattr(route, "methods", None)]


def _fill(path: str, value: str = "1") -> str:
    return re.sub(r"\{[^}]+\}", value, path.replace("{addon_id}", "sample-addon"))      # 名前の形の検査で断られた物を数えない


@pytest.fixture(autouse=True)
def with_optional_entries():
    """設定で足される入口（OpenCode と、その道具の口）も載せて調べる。試験の設定では切れているので、載っていないと見落とす。"""
    from app.addons.agent_mcp import router as agent_mcp
    from app.integrations.opencode.router import router as opencode
    from app.main import app

    before = list(app.router.routes)
    for router in (agent_mcp, opencode):
        app.include_router(router, prefix=API)
    added = app.router.routes[len(before):]
    app.router.routes[:] = [*added, *before]            # 画面の入れ物（何でも受ける道）より先に
    yield
    app.router.routes[:] = before


@pytest.fixture()
def unlimited(monkeypatch):
    """回数の制限や、鍵をまだ作っていないことで断られた物を「守られている」と数えない。"""
    from app.companion import service as companion
    from app.main import api_rate_limiter
    from app.models_mgmt import gateway

    monkeypatch.setattr(type(api_rate_limiter), "check", lambda *_args, **_kwargs: (True, 0))
    monkeypatch.setattr(gateway, "get_api_key", lambda: "right")
    monkeypatch.setattr(companion, "_fail", lambda: None)            # 番号の誤りを数えて、ほかの試験の組み付けを止めない


NO_ENTRY = -404


def _allowed(path: str) -> set[int]:
    for place, codes, _why in OPEN:
        if path == place:
            return codes
    return REFUSED if path.startswith(tuple(OTHER_KEYS)) else {401}


def _ask(client, method: str, path: str, headers: dict[str, str]) -> int:
    answer = client.request(method, _fill(path), headers={"X-Control-Deck-Addon-ID": "sample-addon", **headers}, json=BODIES.get(path),
                            follow_redirects=False)
    if answer.status_code == 404 and "json" in answer.headers.get("content-type", "") and answer.json().get("detail") == "Not Found":
        return NO_ENTRY             # 入口に届いていない。「断った」と数えない
    return answer.status_code


@pytest.mark.parametrize("key", KEYS)
def test_every_http_entry_refuses_a_stranger(client, unlimited, key):
    entries = _http()
    assert len(entries) > 900 and any("/opencode/" in p for _m, p in entries)
    client.cookies.clear()
    answers = {(m, p): _ask(client, m, p, {**CSRF_HEADERS, **KEYS[key]}) for m, p in entries}
    leaks = [f"{m} {p} {code}" for (m, p), code in answers.items() if code not in _allowed(p)]
    assert not leaks, "\n".join(leaks)
    paths = {p for _m, p in entries}
    missing = [place for place, _codes, _why in OPEN if place not in paths]
    assert missing == (["/"] if _screens_are_built() else [])                                      # もう無い入口を許したままにしない
    assert client.post(f"{API}/addon-runtime/token/introspect", headers=KEYS[key]).json() == {"active": False}
    assert [place for place in OTHER_KEYS if not any(p.startswith(place) for p in paths)] == []


def test_every_change_needs_the_screen_header_or_another_key(admin_client, unlimited):
    """ログイン中のブラウザへ、別のサイトから要求を出させても何も変わらない。

    Cookie で動く入口は専用の header が無ければ 403。header を求めない入口は、管理者の Cookie が付いていても鍵が無ければ断る。"""
    wrong = []
    for method, path in _http():
        if method == "GET" or not path.startswith("/api/"):
            continue
        code = _ask(admin_client, method, path, {})
        if code != 403 and not (path.startswith(tuple(OTHER_KEYS)) and code in _allowed(path)):
            wrong.append(f"{method} {path} {code}")
    assert not wrong, "\n".join(wrong)
    assert admin_client.get(f"{API}/auth/me").status_code == 200


def test_every_change_names_the_permission_it_needs():
    """ログインしているだけの利用者（閲覧だけの役割を含む）が変えられる入口は、理由を書いた物だけ。"""
    def names(dependant) -> set[str]:
        return {getattr(d.call, "__qualname__", "") for d in dependant.dependencies} | {n for d in dependant.dependencies for n in names(d)}

    undeclared, used = [], set()
    for route in _entries():
        if not (getattr(route, "methods", None) or set()) & {"POST", "PUT", "PATCH", "DELETE"} or getattr(route, "dependant", None) is None:
            continue
        found = names(route.dependant)
        if "get_current_user" not in found or any(n.startswith("require_permission") for n in found):
            continue
        place = next((p for p in LOGIN_ONLY if route.path.startswith(p)), None)
        used.add(place)
        if place is None:
            undeclared.append(route.path)
    assert undeclared == []
    assert used == set(LOGIN_ONLY)


def _open(client, path: str, value: str = "1", **kwargs) -> int | None:
    """つないでみる。開いたら None、断られたら閉じる番号。入口が無いと 1000 で閉じるので、断られた数には入れない。"""
    opened = False
    try:
        with client.websocket_connect(_fill(path, value), **kwargs):
            opened = True
    except WebSocketDisconnect as closed:       # 開いたあとこちらが切ったことを、例外で知らせる入口もある
        if not opened:
            return NO_ENTRY if closed.code == 1000 else closed.code
    return None


def test_every_websocket_refuses_a_stranger_before_it_opens(client, unlimited):
    sockets = _sockets()
    assert len(sockets) >= 13 and all(sockets)
    client.cookies.clear()
    assert {path: code for path in sockets if (code := _open(client, path)) in (None, NO_ENTRY)} == {}


def test_every_cookie_websocket_refuses_another_site(admin_client, unlimited):
    """別のサイトの画面から、ログイン中の Cookie でつながせない（WebSocket には専用の header が付けられないので、Origin で見る）。"""
    origin = {"headers": {"origin": "https://attacker.example"}}
    assert {path: code for path in _sockets() if (code := _open(admin_client, path, **origin)) in (None, NO_ENTRY)} == {}


# ログイン中でも、つなぐ相手が無い（id が実在しない）ので断る入口と、その番号。ここに無い入口は、つながらなければならない
NOT_THERE = {
    "/addon-frame/{addon_id}/{path:path}": 4404,
    "/project-view/r/{run_id}/{token}/__cd/live": 4404,
    "/project-view/r/{run_id}/{token}/{path:path}": 4404,
    "/project-view/w/{name}/{token}/{path:path}": 4404,
    f"{API}/addon-runtime/{{addon_id}}/devices/relay/{{relay_id}}": 4403,          # Add-on の短い鍵で守る
    f"{API}/apps/{{app_id}}/logs/stream": 4404,
    f"{API}/remote/connections/{{connection_id}}/tunnel": 4404,
    f"{API}/terminals/{{session_id}}/connect": 4400,                               # 画面の番号（clientInstanceId）が要る
}


def test_every_websocket_opens_for_someone_who_is_signed_in(admin_client, unlimited):
    """目的: 関所や権限を router に付けたとき、その下の WebSocket が内部の誤りで開かなくなるのを見つける。
    根拠: 2026-12-23 の評価。会話の添付の関所（Request を取る依存）を付けた router の /chat/build が、ログイン中でも必ず落ちた。断ることだけを
    見る試験は「落ちた」を「断った」と数えて見逃した。評価: 開くか、NOT_THERE に書いた番号で断る。例外は 1 件でも不合格。"""
    results = {}
    for path in _sockets():
        try:
            results[path] = _open(admin_client, path, "987654321")         # ほかの試験が作った物に当たらない id
        except Exception as exc:  # noqa: BLE001
            results[path] = f"{type(exc).__name__}: {exc}"
    assert {path: code for path, code in results.items() if code is not None} == NOT_THERE


def test_no_websocket_is_under_a_dependency_that_needs_an_http_request():
    """同じ事を、作りの側から全数で見る。WebSocket の入口に付いた依存（入れ子も）が Request を取るなら、必ず落ちる。"""
    def takes_request(dependant) -> bool:
        return bool(dependant.request_param_name) or any(takes_request(inner) for inner in dependant.dependencies)

    sockets = _socket_routes()
    wrong = [route.path for route in sockets if takes_request(route.dependant)]
    assert len(sockets) >= 13 and wrong == []
