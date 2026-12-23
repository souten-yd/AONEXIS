"""情報の伝達ルートの地図（backend/app/route_map.py）がコードの実際と食い違わないこと。

目的: 新しい AI・道具・通知・外部への出口・tmux への送り込みを足したのに地図へ書き忘れると落とし、
docs/ROUTE-MAP.md が地図のデータと一致していることを守る。地図に無いルートを足すと関門で落ちる。
根拠: 2026-11-27 利用者「情報伝達のルートを調査して明確にし、新たに AI を追加したり機能を開発する際は
そのルートマップを保守する方法で開発を進めれば迷わないのではないか」。
"""
import re
from pathlib import Path

import pytest

import app.route_map as route_map

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "backend" / "app"
FIX = "backend/app/route_map.py に足して ./deck.sh route-map で docs/ROUTE-MAP.md を作り直してください"


def _missing(kind: str, names) -> str:
    return f"地図に無いルートがあります: {kind} {sorted(names)}。{FIX}"


def _sources() -> dict[str, str]:
    return {p.relative_to(REPO).as_posix(): p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(APP.rglob("*.py")) if p != APP / "route_map.py"}


def _callers_of(pattern: str) -> set[str]:
    regex = re.compile(pattern)
    return {path for path, text in _sources().items() if regex.search(text)}


def _owners(channel: str) -> set[str]:
    return {path for route in route_map.ROUTES if route.channel == channel for path in route.owner}


def test_map_data_is_well_formed():
    assert route_map.validate() == []


def test_owner_files_exist_and_ids_are_unique():
    ids = [route.id for route in route_map.ROUTES]
    assert len(ids) == len(set(ids)), f"id が重なっています: {sorted({i for i in ids if ids.count(i) > 1})}"
    gone = [f"{route.id}: {path}" for route in route_map.ROUTES for path in route.owner if not (REPO / path).is_file()]
    assert not gone, f"owner のファイルがありません（移動・削除したら地図を直す）: {gone}"


def test_every_gateway_caller_is_on_the_map():
    from app.models_mgmt import cloud

    mapped = {name for route in route_map.ROUTES for name in route.callers}
    assert not set(cloud.CALLERS) - mapped, _missing("ゲートウェイの呼び出し元", set(cloud.CALLERS) - mapped)
    assert not mapped - set(cloud.CALLERS), f"地図にだけある呼び出し元です（コードから消えた？）: {sorted(mapped - set(cloud.CALLERS))}"


def test_every_mcp_tool_is_on_the_map():
    from app.addons import agent_mcp

    actual = {value for name, value in vars(agent_mcp).items()
              if name.endswith("_TOOL") and isinstance(value, str) and value.startswith("control_deck.")}
    mapped = {name for route in route_map.ROUTES for name in route.tools}
    assert actual, "MCP の道具の定数が見つかりません（agent_mcp.py の *_TOOL の命名が変わった？）"
    assert not actual - mapped, _missing("MCP の道具", actual - mapped)
    assert not mapped - actual, f"地図にだけある道具です: {sorted(mapped - actual)}"


def test_sandbox_allowed_tools_are_known_tools():
    from app.maintenance import sandbox_gateway

    mapped = {name for route in route_map.ROUTES for name in route.tools}
    assert not set(sandbox_gateway.MCP_ALLOWED_TOOLS) - mapped, _missing("箱から呼べる道具", set(sandbox_gateway.MCP_ALLOWED_TOOLS) - mapped)


def test_every_notification_kind_is_on_the_map():
    from app.alerts import events

    actual = {kind.id for kind in events.KINDS}
    mapped = {name for route in route_map.ROUTES for name in route.kinds}
    assert not actual - mapped, _missing("通知の種類", actual - mapped)
    assert not mapped - actual, f"地図にだけある通知の種類です: {sorted(mapped - actual)}"


def test_every_external_egress_file_is_an_egress_owner():
    callers = _callers_of(r"(?<!def )\bensure_external_allowed\(") | _callers_of(r"\bguarded_(client|transport)\(")
    callers -= {"backend/app/security/offline.py"}
    missing = callers - _owners("egress")
    assert not missing, _missing("外部への出口（ensure_external_allowed・guarded_client を使うファイル）", missing)


def test_every_tmux_injection_file_is_a_tmux_owner():
    callers = _callers_of(r"(?<!def )\binject_input\(")
    missing = callers - _owners("tmux")
    assert not missing, _missing("tmux への送り込み（inject_input を呼ぶファイル）", missing)


def test_route_map_doc_matches_the_data():
    doc = route_map.DOC
    assert doc.is_file(), f"docs/ROUTE-MAP.md がありません。./deck.sh route-map で作ってください"
    assert doc.read_text(encoding="utf-8") == route_map.render(), \
        "docs/ROUTE-MAP.md が backend/app/route_map.py と食い違っています。./deck.sh route-map で作り直してください"


# ---------------------------------------------------------------- 妥当性検証（app/route_verify.py）
# 目的: 地図がコードの実際と合っているか（実在・逆向き・守りの裏付け・地図の外の出口）を関門にし、
# 既知の不合格（KNOWN_GAPS）以外が出たら落とす。根拠: 2026-11-29 利用者「ルートマップに妥当性検証を」。
from app import route_verify  # noqa: E402


def test_route_verify_has_no_new_failures():
    findings = route_verify.verify()
    new = route_verify.failures(findings)
    assert not new, "地図とコードが合っていません（./deck.sh route-verify）:\n" + "\n".join(
        f"- {f.target} {f.check}: {f.detail} {f.evidence}" for f in new)


def test_known_gaps_state_reason_issue_and_risk():
    for key, gap in route_verify.KNOWN_GAPS.items():
        assert gap.reason and gap.issue and gap.risk in ("高", "中", "低"), key


def _fake_repo(tmp_path, files: dict[str, str]):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _route(route_id="r1", channel="api", guards=("auth",), owner=("backend/app/x.py",)):
    return route_map.Route(route_id, "user", "backend", channel, "x", tuple(guards), tuple(owner), "ui")


def test_verify_detects_a_missing_owner_file(tmp_path):
    root = _fake_repo(tmp_path, {"backend/app/__init__.py": ""})
    found = route_verify.check_owners([_route(owner=("backend/app/missing.py",))], root)
    assert [f.ok for f in found] == [False]


def test_verify_detects_an_unbacked_guard_claim_and_accepts_a_backed_one(tmp_path):
    root = _fake_repo(tmp_path, {"backend/app/x.py": "def f():\n    return 1\n",
                                 "backend/app/y.py": "def f(user=Depends(require_permission('a'))):\n    return 1\n"})
    bad = route_verify.check_guards([_route(owner=("backend/app/x.py",))], root)
    good = route_verify.check_guards([_route(owner=("backend/app/y.py",))], root)
    assert [f.ok for f in bad] == [False] and "裏付けられない" in bad[0].detail
    assert [f.ok for f in good] == [True] and good[0].evidence == "backend/app/y.py:1"


def test_verify_ignores_a_marker_that_is_only_in_a_comment(tmp_path):
    root = _fake_repo(tmp_path, {"backend/app/x.py": "# require_permission は後で足す\nx = 1\n"})
    assert [f.ok for f in route_verify.check_guards([_route()], root)] == [False]


def test_ssrf_claim_requires_destination_not_just_offline_policy(tmp_path):
    root = _fake_repo(tmp_path, {
        "backend/app/x.py": "def allow():\n    ensure_external_allowed('job')\n",
        "backend/app/y.py": "def client():\n    return guarded_client()\n",
    })
    # No HTTP operation here: this is a synthetic test of the map evidence.
    offline_only, destination = route_verify.check_guards([
        _route("policy", guards=("ssrf_guard",)),
        _route("destination", guards=("ssrf_guard",), owner=("backend/app/y.py",)),
    ], root)
    assert not offline_only.ok
    assert destination.ok


def test_ssrf_guard_cannot_use_imports_docstrings_or_llm_policy(tmp_path):
    root = _fake_repo(tmp_path, {
        "backend/app/x.py": (
            '"""Use guarded_client() here, someday."""\n'
            'from app.xhelper import guarded_client\n'
            'from app.runtime import check_destination\n'
            'def request():\n    return check_destination(None)\n'
        ),
        "backend/app/xhelper.py": "def guarded_client():\n    return pinned_client()\n",
    })
    ssrf, policy = route_verify.check_guards([
        _route("ssrf", guards=("ssrf_guard",)), _route("policy", guards=("destination_policy",)),
    ], root)
    assert not ssrf.ok
    assert policy.ok and policy.evidence == "backend/app/x.py:5"


def test_reviewed_provider_policy_evidence_is_not_a_generic_egress_guard(tmp_path):
    exact = "backend/app/models_mgmt/runtime_provider.py"
    root = _fake_repo(tmp_path, {
        exact: (
            "def post_json(req):\n    check_destination(req)\n    return httpx.AsyncClient(follow_redirects=False)\n"
            "def other(req):\n    check_destination(req)\n    return httpx.AsyncClient(follow_redirects=False)\n"
            "class FakeAdapter:\n    def _stream_impl(self, req):\n        check_destination(req)\n"
            "        return httpx.AsyncClient(follow_redirects=False)\n"
        ),
        "backend/app/x.py": "def post_json(req):\n    check_destination(req)\n    return httpx.AsyncClient(follow_redirects=False)\n",
    })
    assert {f for f, _, _ in route_verify.unguarded_calls(root / exact, root)} == {"other", "_stream_impl"}
    assert [f for f, _, _ in route_verify.unguarded_calls(root / "backend/app/x.py", root)] == ["post_json"]


def test_node_ssrf_map_evidence_is_an_actual_call_site():
    route = next(route for route in route_map.ROUTES if route.id == "llm-node-egress")
    found = next(f for f in route_verify.check_guards([route], REPO) if f.check == "guard:ssrf_guard")
    filename, raw_line = found.evidence.rsplit(":", 1)
    assert found.ok and filename == "backend/app/models_mgmt/nodes.py"
    line = (REPO / filename).read_text().splitlines()[int(raw_line) - 1]
    assert re.search(r"\b(guarded_client|guarded_transport)\s*\(", line)


def test_verify_finds_a_guard_through_an_imported_module(tmp_path):
    root = _fake_repo(tmp_path, {"backend/app/x.py": "from app import helper\n",
                                 "backend/app/helper.py": "def g():\n    resolve(\n"})
    found = route_verify.check_guards([_route(guards=("path_check",))], root)
    assert [f.ok for f in found] == [True]


def test_verify_detects_an_egress_outside_the_map_and_accepts_allowed_or_guarded(tmp_path):
    root = _fake_repo(tmp_path, {
        "backend/app/leak.py": "import httpx\nasync def f():\n    async with httpx.AsyncClient() as c:\n        await c.get('https://example.com')\n",
        "backend/app/inner.py": "import httpx\ndef f():\n    httpx.Client()\n",
        "backend/app/safe.py": "import httpx\nfrom app.security.offline import guarded_client\ndef f():\n    guarded_client()\n    httpx.Client()\n",
        "backend/app/words.py": "requests = []\nrequests.append(1)\n",
    })
    found = route_verify.check_egress([_route(channel="api")], root, allowed={"backend/app/inner.py": "内部だけ"})
    by = {f.target: f for f in found}
    assert not by["backend/app/leak.py"].ok and by["backend/app/leak.py"].check == "egress_outside_map"
    assert by["backend/app/inner.py"].ok
    # guarded_client を使うが egress の owner でない → 地図に足し忘れ
    assert not by["backend/app/safe.py"].ok and by["backend/app/safe.py"].check == "guard_user_is_egress_owner"
    assert "backend/app/words.py" not in by  # 名前が requests なだけの変数は出口ではない


def test_verify_still_checks_calls_of_an_egress_owner(tmp_path):
    root = _fake_repo(tmp_path, {"backend/app/o.py": "import httpx\ndef f():\n    httpx.Client()\n"})
    found = route_verify.check_egress([_route(channel="egress", owner=("backend/app/o.py",))], root)
    assert [f.check for f in found] == ["egress_call_unguarded"]  # owner でも、検査を通らない呼び出しは出口として不合格


@pytest.mark.parametrize("call", [
    "httpx.get(u)", "httpx.stream('GET', u)", "httpx.HTTPTransport()", "socket.create_connection(u)", "asyncio.open_connection(u)",
    "websockets.connect(u)", "smtplib.SMTP(u)", "http.client.HTTPSConnection(u)", "urllib.request.urlretrieve(u)", "snapshot_download(u)",
    "requests.head(u)"])
def test_verify_sees_every_way_of_calling_out(tmp_path, call):
    """client を作らない一回きりの呼び出しも、出口として数える（2026-12-23 まで数えず、素の httpx.stream でのモデルの取得を見逃していた）。"""
    root = _fake_repo(tmp_path, {"backend/app/o.py": f"def f(u):\n    {call}\n"})
    found = route_verify.check_egress([_route(channel="egress", owner=("backend/app/o.py",))], root)
    assert [f.check for f in found] == ["egress_call_unguarded"]


def test_verify_detects_names_that_vanished_or_are_missing_from_the_map():
    routes = [dataclasses_replace(_route(), tools=("control_deck.gone",), kinds=("k",))]
    found = route_verify.check_name_sets(routes, {"tools": {"control_deck.new"}, "kinds": {"k"}})
    checks = {(f.check, f.ok) for f in found}
    assert ("mcp_tool_exists", False) in checks and ("mcp_tool_on_map", False) in checks and ("notify_kind_exists", True) in checks


def dataclasses_replace(route, **kwargs):
    import dataclasses
    return dataclasses.replace(route, **kwargs)


def test_known_gaps_do_not_fail_but_stale_ones_do():
    gap = route_verify.Gap("理由", "課題", "低")
    still = route_verify._apply_known([route_verify.Finding("a", "c", False, "d")], {("a", "c"): gap})
    assert route_verify.failures(still) == [] and still[0].known
    stale = route_verify._apply_known([route_verify.Finding("a", "c", True, "d")], {("a", "c"): gap})
    assert len(route_verify.failures(stale)) == 1  # 直ったのに KNOWN_GAPS に残っている


def test_func_calls_is_function_scoped():
    source = "def a():\n    guarded_client()\n\ndef b():\n    return 1\n"
    assert route_verify.func_calls(source, "a", ("guarded_client",))
    assert not route_verify.func_calls(source, "b", ("guarded_client",))


def test_unguarded_routes_are_listed_not_failed():
    assert route_verify.unguarded([_route(guards=())]) == ["r1"]


def test_verify_checks_each_call_even_in_an_egress_owner(tmp_path):
    # 目的: egress の owner であることを理由に、出口の検査を通らない呼び出しを許さない（呼び出し＝それを含む関数ごと）
    root = _fake_repo(tmp_path, {"backend/app/o.py": (
        "import httpx\nfrom app.security.offline import guarded_client\n"
        "def safe():\n    guarded_client()\n    httpx.Client()\n"
        "def raw():\n    httpx.AsyncClient()\n"
        "def inner():\n    httpx.Client()\n")})
    route = _route(channel="egress", guards=("ssrf_guard",), owner=("backend/app/o.py",))
    by = {f.target: f for f in route_verify.check_egress([route], root, allowed_calls={"backend/app/o.py::inner": "内部だけ"})}
    assert "backend/app/o.py::safe" not in by
    assert not by["backend/app/o.py::raw"].ok and by["backend/app/o.py::raw"].check == "egress_call_unguarded"
    assert by["backend/app/o.py::inner"].ok


def test_verify_flags_an_egress_route_without_ssrf_guard_or_approval():
    found = route_verify.check_egress_claims([_route("e1", channel="egress", guards=("confidential",)),
                                              _route("e2", channel="egress", guards=("approval",)),
                                              _route("a1", channel="api", guards=())])
    assert [f.target for f in found] == ["e1"]


def test_no_exact_duplicate_routes():
    """同じ src・dst・channel・carries の完全な重複を作らない（同じ機能に別のルートを作らない決まり）。
    同じ元・先・道でも、流れるものが違えば別のルート。同じなら既存のルートへ callers・owner として足す。
    根拠: 2026-11-29 利用者「同じ機能なのに別のルートが発生しないようにすること」。"""
    seen: dict[tuple[str, str, str, str], str] = {}
    duplicates = []
    for route in route_map.ROUTES:
        key = (route.src, route.dst, route.channel, route.carries.strip())
        if key in seen:
            duplicates.append(f"{seen[key]} と {route.id}")
        seen.setdefault(key, route.id)
    assert not duplicates, f"同じ元・先・道・流れるものの重複ルートです。1 本にまとめてください: {duplicates}"


def test_route_map_api_requires_admin_and_matches_the_data(admin_client):
    from fastapi.testclient import TestClient

    from app.main import app

    anonymous = TestClient(app)
    assert anonymous.get("/api/v1/route-map").status_code in (401, 403)

    response = admin_client.get("/api/v1/route-map")
    assert response.status_code == 200, response.text
    data = response.json()
    assert {n["id"] for n in data["nodes"]} == {n.id for n in route_map.NODES}
    assert [r["id"] for r in data["routes"]] == [r.id for r in route_map.ROUTES]
    assert len(data["routes"]) == len(route_map.ROUTES)
    first = data["routes"][0]
    assert set(first) == {"id", "src", "dst", "channel", "carries", "guards", "owner", "area", "notes", "callers", "tools", "kinds"}
    assert [c["id"] for c in data["channels"]] == list(route_map.CHANNELS)
    assert {g["id"] for g in data["guards"]} == set(route_map.GUARDS)
    assert {a["id"] for a in data["areas"]} == set(route_map.AREAS)
    # 守りの無いルートと、同じ元・先・道の組は、データから導いた値と一致する
    assert data["unguarded"] == [r.id for r in route_map.ROUTES if not r.guards]
    for group in data["shared"]:
        assert len(group["routes"]) > 1
        assert all(any(r["id"] == rid and (r["src"], r["dst"], r["channel"]) == (group["src"], group["dst"], group["channel"])
                       for r in data["routes"]) for rid in group["routes"])
    # 地図に鍵の値は入っていない（鍵・トークンらしい文字列が応答に無い）
    import re

    assert not re.search(r"(sk-[A-Za-z0-9]{10,}|hf_[A-Za-z0-9]{10,}|Bearer [A-Za-z0-9]{12,})", response.text)
    # 鍵が効く所は、guards から導いた値と一致する（画面に手で写さない）
    lock = {r["id"]: r for r in data["lock"]["routes"]}
    assert {g["id"] for g in data["lock"]["guards"]} == set(route_map.LOCK_GUARDS)
    assert {r["id"] for r in data["lock"]["roles"]} == set(route_map.LOCK_ROLES)
    assert [g["id"] for g in data["lock"]["gates"]] == [g.id for g in route_map.LOCK_GATES]
    by_id = {r.id: r for r in route_map.ROUTES}
    assert {rid for rid, r in lock.items() if r["guards"]} == {r.id for r in route_map.ROUTES if set(r.guards) & set(route_map.LOCK_GUARDS)}
    assert all(r["role"] in route_map.LOCK_ROLES for r in lock.values())
    assert all(set(r["guards"]) <= set(by_id[rid].guards) for rid, r in lock.items())


def test_map_apis_deny_authenticated_viewer_without_settings_permission(client):
    """目的: ルート地図と機能地図を一般閲覧者に公開しない。根拠: 管理地図の settings.manage 境界。"""
    from secrets import token_urlsafe

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models import Role, User
    from app.security.passwords import hash_password
    from tests.conftest import CSRF_HEADERS, SessionLocal

    password = token_urlsafe(20)
    with SessionLocal() as db:
        role = db.scalar(select(Role).where(Role.name == "viewer"))
        assert role is not None
        db.add(User(username="route-map-review-viewer", password_hash=hash_password(password),
                    role_id=role.id))
        db.commit()
    viewer = TestClient(app)
    assert viewer.post("/api/v1/auth/login", json={"username": "route-map-review-viewer",
                       "password": password}, headers=CSRF_HEADERS).status_code == 200
    for path in ("/api/v1/route-map", "/api/v1/feature-map"):
        response = viewer.get(path)
        assert response.status_code == 403
        assert response.json()["detail"] == "権限がありません: settings.manage"


def test_lock_routes_show_where_the_lock_stops_and_where_it_goes_local():
    """目的: 「鍵が効く所」の役割が地図のデータから正しく導かれること。クラウドへ出る道は stop（断る所）、
    ローカル専用の道は local、ゲートウェイからローカルのランタイムへ続く道は local_path で、外部へ出る道を local と見せない。
    根拠: 2026-11-29 利用者「ルートマップで鍵の場所を表示して」。鍵は守るデータへの唯一の入口で、鍵をかけた会話はローカル LLM だけ。"""
    assert not [p for p in route_map.validate() if "LOCK_GUARDS" in p]
    lock = route_map.lock_routes()
    by_id = {r.id: r for r in route_map.ROUTES}
    external = {r.dst for r in route_map.ROUTES if r.channel == "egress"}
    # ゲートウェイからクラウドへの道（本文の照合）と、runtime_provider の出口（check_destination）は「断る所」
    assert lock["llm-cloud"][0] == "stop" and "content_fingerprint" in lock["llm-cloud"][1]
    assert lock["llm-provider-egress"][0] == "stop"
    # 守るデータを使う内部の LLM 呼び出しはローカルだけ
    assert lock["llm-internal-features"][0] == "local"
    # ローカルのランタイムへ続く道が添えられ、どれも同じ機械の中だけ
    paths = [rid for rid, (role, _locks) in lock.items() if role == "local_path"]
    assert "llm-local-llama" in paths
    assert all("loopback" in by_id[rid].guards and by_id[rid].dst not in external for rid in paths)
    for rid, (role, locks) in lock.items():
        assert (role == "stop") == (by_id[rid].dst in external and bool(locks)), rid
        assert bool(locks) == (role != "local_path"), rid


def test_lock_gates_cover_the_lock_guards_and_exist_in_code():
    # 目的: 鍵の図の要約「鍵は 1 つ → 関所 5 つ」は route_map.LOCK_GATES から作る（手で画面に写さない）。
    #  関所の守りは GUARDS・LOCK_GUARDS と食い違わず、関所のファイルと目印がコードに実在し、関所は 5 つ（増減は意識して直す）
    gates = route_map.LOCK_GATES
    assert len(gates) == 5, "鍵の関所の数が変わった。画面の文言（鍵の関所 5 つ）・AGENTS.md・この試験を合わせて直す"
    assert len({g.id for g in gates}) == len(gates)
    used = {guard for g in gates for guard in g.guards}
    assert used == set(route_map.LOCK_GUARDS)
    assert used <= set(route_map.GUARDS)
    for gate in gates:
        texts = [(REPO / p).read_text(encoding="utf-8") for p in gate.owner]
        assert any(gate.marker in t for t in texts), f"{gate.id}: 目印 {gate.marker} が {gate.owner} に無い"
    locked_guards = {g for _, (_, locks) in route_map.lock_routes().items() for g in locks}
    assert locked_guards == set(route_map.LOCK_GUARDS)


def test_ensure_external_allowed_alone_does_not_count_as_destination_check(tmp_path):
    """目的: 素の httpx の呼び出しは、宛先の検査（guarded_* / pinned_* / check_destination）を同じ関数で通るときだけ「検査済み」。
    「秘密の会話では外へ出さない」関所（ensure_external_allowed）だけでは、内部アドレス・リダイレクトの検査にならない。
    根拠: 2026-12-01 まで ensure_external_allowed だけで通っていて、公開 API・SearXNG・外部プロバイダの 8 か所を見逃していた。"""
    from app import route_verify

    src = tmp_path / "backend" / "app" / "x.py"
    src.parent.mkdir(parents=True)
    src.write_text(
        "import httpx\n"
        "from app.security.offline import ensure_external_allowed\n"
        "from app.web_collector import egress\n"
        "async def only_gate():\n"
        "    ensure_external_allowed('x')\n"
        "    return httpx.AsyncClient()\n"
        "async def checked():\n"
        "    return httpx.AsyncClient(transport=egress.guarded_transport())\n",
        encoding="utf-8")
    names = [func for func, _line, _name in route_verify.unguarded_calls(src, tmp_path)]
    assert names == ["only_gate"]


# ---------------------------------------------------------------- loopback の LLM ランタイムへの呼び出しの網羅（2026-12-01 段 0）
# 目的: 地図に無い道から 127.0.0.1 の LLM ランタイム（llama・Strata・Maya・Radiance…）を叩く関数が増えるのを止める。
# 根拠: 設計書 docs/design-llm-route-optimization.md 第 1 節。route-verify は「loopback の LLM 呼び出しは検査の外」で、
# rag_graph・cpu_llm・retrieval_ai が地図から読み取れないまま残っていた。


def test_verify_flags_an_llm_call_outside_the_map_and_accepts_owners_and_allowed(tmp_path):
    app = tmp_path / "backend" / "app"
    app.mkdir(parents=True)
    (app / "stray.py").write_text("async def f(base):\n    return await client.post(f'{base}/chat/completions', json={})\n")
    (app / "mapped.py").write_text("from app.models_mgmt.runtime_provider import post_json\n")
    (app / "allowed.py").write_text("URL = '/v1/embeddings'\n")
    (app / "prose.py").write_text("DESC = 'embedding/rerank/LLM judgeを共通endpointで実行'\n")   # 説明文は経路ではない
    route = route_map.Route("llm-x", "user", "backend", "api", "x", ("auth",), ("backend/app/mapped.py",), "llm")
    found = route_verify.check_llm_calls([route], tmp_path, allowed={"backend/app/allowed.py": "別の道で守られる"})
    result = {f.target: f.ok for f in found}
    assert result == {"backend/app/stray.py": False, "backend/app/mapped.py": True, "backend/app/allowed.py": True}
    assert "LLM の経路" in next(f.detail for f in found if not f.ok)


def test_llm_runtime_callers_of_the_real_tree_are_all_mapped():
    findings = route_verify.check_llm_calls(route_map.ROUTES, route_verify.REPO)
    assert findings, "LLM を呼ぶファイルが 1 つも見つからない（検出の目印が壊れている）"
    bad = [f"{f.target}: {f.detail}" for f in findings if not f.ok]
    assert not bad, f"地図に無い LLM 呼び出しの道があります: {bad}"
    mapped = {f.target for f in findings if f.detail.startswith("地図の llm")}
    for path in ("backend/app/workflows/rag_graph.py", "backend/app/addon_runtime/retrieval_ai.py", "backend/app/news/cpu_llm.py"):
        assert path in mapped, f"{path} が地図の llm ルートの owner に無い"


def test_ai_residency_and_the_addon_ai_runtime_edge_are_on_the_map():
    by_id = {r.id: r for r in route_map.ROUTES}
    assert "backend/app/addon_runtime/ai_residency.py" in by_id["llm-addon-ai"].owner
    edge = by_id["llm-addon-ai-runtime"]
    assert (edge.src, edge.dst) == ("ai_gateway", "runtime_provider")
    assert by_id["llm-direct-local"].dst == "local_runtimes"


def test_knowledge_entrances_must_call_access_gate_by_syntax_not_by_word(tmp_path):
    """目的: 知識の入口が資料の関所（access_gate）を **呼んでいる**ことを構文木で確かめる。コメント・文字列に語があるだけでは合格にしない。
    根拠: 2026-12-20 利用者の決まり「判定は knowledge の関所 1 か所」。route_verify の旧い目印は部分文字列で、呼んでいなくても合格した。
    対象: file:backend/app/route_verify.py"""
    from app import route_verify as rv

    assert rv.calls_access_gate("from app.knowledge import access_gate\nx = access_gate.decide(doc, tier='local')\n", ("decide",))
    assert not rv.calls_access_gate("# access_gate.decide(doc)\ns = 'access_gate.decide(doc)'\n", ("decide",))
    assert not rv.calls_access_gate("access_gate.classify(doc)\n", ("decide",))
    path = tmp_path / "x.py"
    path.write_text("ctx.search_and_build('q', budget_chars=1)\nctx.search_and_build('q', consumer='cloud', budget_chars=1)\n", encoding="utf-8")
    assert [name for _, name in rv.entrance_calls_without_consumer(path)] == ["search_and_build"]
    assert [f for f in rv.check_knowledge_gate() if not f.ok] == []
