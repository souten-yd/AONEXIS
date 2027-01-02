"""AI の早見表（GET /api/v1/models/ai-map・app/models_mgmt/ai_map.py）。

目的: 作業ごとに「いま頼むと、どこの何で動くか」が、本番の選び方のとおりに出ること。読むだけで、起動・通信・起こすことをしないこと。秘密が混ざらないこと。
評価: 機械・モデル・割り当て・クラウドの設定を作り物で置き、行と場所の形を確かめる。機械への通信・起こす・モデルの起動は、呼んだら落ちる物に替える。
対象: feature:ai-gateway, api:GET /api/v1/models/ai-map, file:backend/app/models_mgmt/ai_map.py
根拠: 2027-01-02 利用者「サマリーとして表形式で設定事項をまとめるよう依頼しているができているか」（docs/design-ai-map.md）。自動の行き先を書き写すと本番とずれる、
開くだけで寝ている機械が起きる、鍵やアカウントの名前が出る、変える所が開かない、を落とす。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.commander import accounts
from app.commander import settings as commander_settings
from app.database import SessionLocal
from app.integrations.opencode import provider, zen
from app.models import Role, User
from app.models_mgmt import ai_map, cloud, gateway, local_llm, node_router, node_wake, nodes, usage_placement
from app.security.crypto import encrypt_text
from app.security.passwords import hash_password

REPO = Path(__file__).resolve().parents[2]
MAC, KEY, CLOUD_KEY = "02:00:00:aa:bb:cc", "secret-key-value", "sk-or-secret-value"
WAKE = {"wake": "wol", "mac_address": MAC, "broadcast": "192.0.2.255", "auto_wake": True}
HERE = {"alias": "m-here", "port": 9101, "runtime": "llama.cpp", "role": "llm", "loaded": True, "ctx_size": 131_072, "n_parallel": 2, "think": "high",
        "base_url": "http://127.0.0.1:9101/v1"}
PAID = "cloud:openrouter/vendor/big"


def _node(ident: str, name: str, **extra):
    return {"id": ident, "name": name, "base_url": f"http://192.0.2.{len(ident)}:8000/v1", "kind": "linux", "trust": "home_lan", "key": KEY, "models": ["m-far"], "enabled": True,
            "power": {"wake": "none"}, **extra}


@pytest.fixture()
def world(client, monkeypatch):
    """この機械のモデル 1 つ・起こせる推論の機械・ゲームの機械・OpenRouter。割り当ては無し。"""
    rows = [_node("infer", "推論機", power=WAKE), _node("game", "ゲーム機", games=True, models=["m-game"])]
    placed: dict = {}
    clouds = {"providers": {"openrouter": {"enabled": True, "key": encrypt_text(CLOUD_KEY), "key_hint": "alue", "models": ["vendor/big"], "monthly_budget_usd": 10}}, "egress": {"opencode": True}}
    monkeypatch.setattr(nodes, "list_nodes", lambda: rows)
    monkeypatch.setattr(nodes, "get", lambda ident: next((row for row in rows if row["id"] == ident), None))
    monkeypatch.setattr(nodes, "_states", {})
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [dict(HERE)])
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: dict(HERE))
    monkeypatch.setattr(usage_placement, "_read", lambda: placed)
    monkeypatch.setattr(cloud, "_read", lambda: clouds)
    monkeypatch.setattr(zen, "configured", lambda: False)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: cli.id in ("opencode", "claude", "codex"))
    monkeypatch.setattr(accounts, "can_open", lambda cli, account: cli != "codex")
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS, "model": "auto"})
    for name in ("http_client", "probe", "machine_alive"):
        monkeypatch.setattr(nodes, name, lambda *a, **k: pytest.fail("機械へ通信した"))
    for name in ("send", "wake", "start"):
        monkeypatch.setattr(node_wake, name, lambda *a, **k: pytest.fail("機械を起こした"))
    monkeypatch.setattr(local_llm, "ensure_ready_by_base_url", lambda *a, **k: pytest.fail("モデルを起動した"))

    class World:
        nodes_, placement, cloud_ = rows, placed, clouds

        @staticmethod
        def up(ident: str) -> None:
            nodes.state(ident).healthy = True

        @staticmethod
        def down(ident: str) -> None:
            nodes.state(ident).healthy = False

        @staticmethod
        def place(usage: str, node: str, model: str = "", last: str = "auto") -> None:
            placed[usage] = {"chain": [{"node": node, "model": model, "when": []}], "last": last}

    return World


def _all(out: dict) -> dict:
    return {row["id"]: row for row in ai_map.flat(out["groups"])}


def _rows() -> dict:
    return _all(ai_map.collect())


def test_every_group_is_built_and_counts_warnings(world):
    """6 つのまとまりのうち、拡張機能の無い「作る」以外が全部でき、warnings は困りごとのある行の数。id は重ならず、従う先の行は必ずある。"""
    out = ai_map.collect()
    rows = list(ai_map.flat(out["groups"]))
    ids = [row["id"] for row in rows]
    assert {group["id"] for group in out["groups"]} >= {"talk", "team", "research", "news", "rest"} and len(ids) == len(set(ids))
    assert out["warnings"] == sum(row["warn"] is not None for row in rows) and {row["inherit_from"] for row in rows if row["mode"] == "inherit"} <= set(ids)
    assert all((row["mode"] is None) == bool(row.get("rows")) for row in rows)
    here = next(place for place in out["places"] if place["id"] == "local")
    assert here["type"] == "machine" and here["name"] and {place["id"] for place in out["places"]} >= {"local", "infer", "game", "openrouter", "claude", "codex"}


def test_auto_goes_where_the_gateway_would_send_it(world, monkeypatch):
    """「自動」は、いま選ばれるモデルの名前・文脈・並列まで出す。行き先は本番の選び方（node_router.destination）の答えで、用途を渡して聞く。"""
    talk = _rows()["assistant"]
    assert (talk["mode"], talk["chosen"], talk["now"]["model"], talk["now"]["place"]) == ("auto", None, "m-here", "local")
    assert {one["label"]: one["value"] for one in talk["details"]} == {"考えるレベル": "高", "文脈": "131K", "並列": "2"}
    asked = []
    world.up("infer")
    monkeypatch.setattr(node_router, "destination", lambda model, usage="": asked.append(usage) or ((world.nodes_[0], "m-far") if usage == "assistant" else None))
    rows = _rows()
    assert rows["assistant"]["now"] == {"model": "m-far", "place": "infer", "reason": ""} and rows["workflow"]["now"]["place"] == "local"
    assert {"assistant", "research", "nexarch", "news", "noesis", "workflow", "other"} <= set(asked)


def test_sleeping_machine_says_whether_it_wakes_or_is_replaced(world):
    """寝ている機械を指定した行は、起こして使う決まりなら困りごとにせず、起こさない機械なら「この機械で動く」と言って印を付ける。"""
    world.place("assistant", "infer", "m-far")
    world.down("infer")
    talk = _rows()["assistant"]
    assert talk["now"] == {"model": "m-far", "place": "infer", "reason": "推論機 は眠っています。頼むと起こして使います"} and talk["warn"] is None
    assert talk["fallback"] == [{"model": "m-here", "place": "local", "usable": True}] and talk["chosen"] == {"model": "m-far", "place": "infer"}
    world.nodes_[0]["power"] = {**WAKE, "auto_wake": False}
    out = ai_map.collect()
    talk = _all(out)["assistant"]
    assert (talk["now"]["place"], talk["now"]["model"]) == ("local", "m-here") and "推論機" in talk["now"]["reason"] and talk["warn"]["kind"] == "asleep"
    place = next(one for one in out["places"] if one["id"] == "infer")
    assert (place["state"], place["can_wake"]) == ("asleep", True)
    world.place("assistant", "infer", "m-far", last="refuse")
    talk = _rows()["assistant"]
    assert talk["now"]["model"] is None and "断ります" in talk["now"]["reason"]


def test_children_follow_the_parent_row(world):
    """割り当ての無い用途は親の行に従い、困りごとは従う先の行にだけ出る（同じ 1 つの原因を何件にも数えない）。自分の割り当てがあれば指定になる。"""
    world.place("assistant", "game", "m-game")
    world.down("game")
    rows = _rows()
    assert rows["assistant"]["warn"]["kind"] == "unreachable"
    assert (rows["research"]["mode"], rows["research"]["inherit_from"], rows["research"]["warn"]) == ("inherit", "assistant", None)
    world.up("infer")
    world.place("research", "infer", "m-far")
    row = _rows()["research"]
    assert (row["mode"], row["inherit_from"], row["now"]["place"]) == ("fixed", None, "infer")


def test_same_usage_rows_follow_and_lost_machines_are_told(world):
    """同じ用途の中の作業（翻訳・ニュースの各作業）は、用途の割り当てに「従う」。登録を消した機械を指したままの割り当ては、困りごとに数える。"""
    world.up("infer")
    world.place("research", "infer", "m-far")
    world.place("news", "infer", "m-far")
    rows = _rows()
    assert (rows["translate"]["mode"], rows["translate"]["inherit_from"], rows["translate"]["now"]["place"], rows["translate"]["chosen"]) == ("inherit", "research", "infer", None)
    assert (rows["news_digest_daily"]["inherit_from"], rows["news_digest_daily"]["now"]["place"]) == ("news", "infer")
    world.place("workflow", "gone", "m-far")
    row = _rows()["workflow"]
    assert (row["now"]["place"], row["warn"]["kind"]) == ("local", "unreachable") and "登録がありません" in row["warn"]["text"]


def test_opencode_roles_and_cloud_limits(world, monkeypatch):
    """OpenCode は役ごとの子を持つ。外のモデルを選んだ役は、場所・上限・外へ出る印が付く。許可を外すと、未指定と同じに動くことと、その理由が出る。"""
    settings = {**provider.DEFAULT_SETTINGS, "model": "auto", "roles": {"plan": PAID}}
    monkeypatch.setattr(provider, "get_settings", lambda: settings)
    rows = _rows()
    plan = rows["opencode:plan"]
    assert (plan["mode"], plan["chosen"], plan["now"]["place"], plan["outside"], plan["limit"]) == ("fixed", {"model": "vendor/big", "place": "openrouter"}, "openrouter", "always", "月 10 ドル")
    assert (rows["opencode:build"]["mode"], rows["opencode:build"]["inherit_from"], rows["opencode:build"]["now"]["place"]) == ("inherit", "opencode", "local")
    assert rows["opencode:evaluate"]["inherit_from"] == "opencode:plan" and rows["opencode:evaluate"]["now"]["place"] == "openrouter"
    world.cloud_["egress"]["opencode"] = False
    plan = _rows()["opencode:plan"]
    assert plan["now"]["place"] == "local" and plan["chosen"]["place"] == "openrouter" and plan["warn"]["kind"] == "other"


def test_missing_key_login_and_model(world, monkeypatch):
    """鍵が無い・ログインしていない・登録の無いモデルは、それぞれの種類の印になり、場所の札もそう見える。"""
    world.cloud_["providers"]["openrouter"]["key"] = ""
    monkeypatch.setattr(commander_settings, "default_leader", lambda: {"kind": "headless", "cli": "codex", "account": "default", "model": "", "effort": ""})
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS, "model": "auto", "roles": {"plan": PAID, "build": "m-gone"}})
    out = ai_map.collect()
    rows, places = _all(out), {one["id"]: one["state"] for one in out["places"]}
    assert (rows["opencode:plan"]["warn"]["kind"], rows["opencode:build"]["warn"]["kind"], rows["nexarch:leader"]["warn"]["kind"]) == ("no_key", "no_model", "login")
    assert (places["openrouter"], places["codex"], places["claude"]) == ("no_key", "login", "ready")


def test_team_member_falls_to_the_next_usable_hand(world, monkeypatch):
    """役は、使える最初の担い手で動く。最初の担い手が使えなければ次へ移り、理由と印が付く。"""
    hands = {"name": "implement", "primary": {"kind": "headless", "cli": "codex", "account": "default", "model": "", "effort": "high"},
             "secondary": [{"kind": "headless", "cli": "claude", "account": "default", "model": "opus", "effort": ""}, {"kind": "headless", "cli": "opencode", "account": "default", "model": "", "effort": ""}], "count": 2}
    monkeypatch.setattr(commander_settings, "default_roles", lambda: [hands])
    row = _rows()["nexarch:role:0"]
    assert (row["label"], row["now"]["place"], row["now"]["model"], row["warn"]["kind"]) == ("実装", "claude", "opus", "login")
    assert row["fallback"] == [{"model": "m-here", "place": "local", "usable": True}] and row["outside"] == "always"


def test_switched_off_usage_is_a_warning_but_one_task_is_a_choice(world, monkeypatch):
    """用途を切ると印が付く。自動の作業を 1 つだけ切ってあるのは利用者の選択なので、切とだけ見せて数えない。"""
    from app.models_mgmt import llm_tasks

    monkeypatch.setattr(llm_tasks, "state", lambda: {"paused": False, "off": ["workflow"]})
    rows = _rows()
    assert rows["workflow"]["enabled"] is False and rows["workflow"]["warn"]["kind"] == "off"
    assert rows["news_gist"]["enabled"] is False and rows["news_gist"]["warn"] is None


def test_addon_rows_come_from_the_registry(world, monkeypatch):
    """拡張機能は登録から読む。AI を使う物は割り当て、使わない物は動かす機械だけを出す。AI も GPU も使わない物は出さない。"""
    from app.addons import registry

    monkeypatch.setattr(registry, "list_addons", lambda: [
        {"id": "story", "name": "物語の拡張", "machine": "", "enabled": True, "host_capabilities": ["ai.inference"]},
        {"id": "paint", "name": "絵の拡張", "machine": "game", "enabled": True, "host_capabilities": ["gpu.lease"]},
        {"id": "clock", "name": "時計の拡張", "machine": "", "enabled": True, "host_capabilities": ["jobs"]}])
    world.down("game")
    rows = _rows()
    assert (rows["addon:story"]["mode"], rows["addon:story"]["inherit_from"], rows["addon:story"]["now"]["model"]) == ("inherit", "addons", "m-here")
    assert rows["addon:paint"]["now"]["place"] == "game" and rows["addon:paint"]["warn"]["kind"] == "unreachable" and "addon:clock" not in rows


@pytest.mark.parametrize("last, where", [("auto", "local"), ("local", "local"), ("wait", "game"), ("refuse", "game")])
def test_a_machine_in_a_game_is_not_a_warning(world, monkeypatch, last, where):
    """ゲーム中の機械を選んだ行は、終われば使えるので困りごとに数えず、どうなるかを理由で言う。選んだモデルが無い・電源が切れているは、これまでどおり印が付く。"""
    from app.addons import registry
    from app.placement import pick

    held = nodes.state("game")
    held.healthy, held.busy, held.busy_reason = True, True, "gaming"
    world.place("assistant", "game", "m-game", last)
    monkeypatch.setattr(pick, "setting_of", lambda kind: pick.Setting(mode="fixed", machines=("game",)))
    monkeypatch.setattr(registry, "list_addons", lambda: [{"id": "paint", "name": "絵の拡張", "machine": "game", "enabled": True, "host_capabilities": ["gpu.lease"]}])
    monkeypatch.setattr(provider, "get_settings", lambda: {**provider.DEFAULT_SETTINGS, "model": "auto", "child_mode": "model", "child_model": "m-game"})
    out = ai_map.collect()
    rows, place = _all(out), next(one for one in out["places"] if one["id"] == "game")
    assert (place["state"], place["note"]) == ("unreachable", "ゲーム中です") and set(place) == {"id", "name", "type", "role", "state", "note", "can_wake"}
    assert rows["assistant"]["warn"] is None and rows["assistant"]["now"]["place"] == where and "ゲーム中" in rows["assistant"]["now"]["reason"]
    for ident in ("nexarch:team", "nexarch:check", "addon:paint"):
        assert rows[ident]["warn"] is None and "ゲーム中" in rows[ident]["now"]["reason"], ident
    assert rows["opencode:child"]["warn"] is None and rows["opencode:child"]["now"]["reason"]
    world.place("assistant", "game", "m-none", last)
    assert _rows()["assistant"]["warn"]["kind"] == "no_model"
    world.place("assistant", "game", "m-game", last)
    held.busy, held.healthy = False, False
    rows = _rows()
    assert {rows[ident]["warn"]["kind"] for ident in ("assistant", "nexarch:team", "addon:paint")} == {"unreachable"} and rows["opencode:child"]["warn"]


def test_auto_shows_where_it_spills_over(world, monkeypatch):
    """自動がこの機械で動く行は、埋まったときに回る手元の機械を次の候補に出す。受けられない機械は、モデルを言わず usable=false で後ろ。
    名指し・「1 台で」・外の機械では出さない。候補は、本番の分け方（auto_spread.widen）が実際に回す先と同じ。"""
    from app.models_mgmt import auto_spread

    monkeypatch.setattr(nodes, "is_hand", lambda node: node["trust"] == "home_lan")
    assert {one["usable"] for one in _rows()["assistant"]["fallback"]} == {None}          # まだ一度も確かめていない
    world.down("infer")
    world.down("game")
    away = [{"model": None, "place": "infer", "usable": False}, {"model": None, "place": "game", "usable": False}]
    assert _rows()["assistant"]["fallback"] == away
    world.up("game")
    nodes.state("game").loaded = ["m-game"]
    monkeypatch.setattr(nodes, "fact_of", lambda node, model: {"ctx": 65_536, "tools": True})
    row = _rows()["assistant"]
    assert row["now"]["place"] == "local" and row["fallback"] == [{"model": "m-game", "place": "game", "usable": True}, away[0]]
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [{**HERE, "loaded": False}])
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: {**HERE, "loaded": False})
    plan = auto_spread.widen({"model": "auto", "messages": [{"role": "user", "content": "x"}]}, None, asked="auto", usage="assistant")
    auto_spread.reset()
    assert (plan[0].id, plan[0].model) == ("game", "m-game")
    world.nodes_[0]["trust"] = "external"
    assert [one["place"] for one in _rows()["assistant"]["fallback"]] == ["game"]
    world.place("assistant", "local", last="local")
    assert _rows()["assistant"]["fallback"] == []
    world.placement.clear()
    monkeypatch.setattr(auto_spread, "enabled", lambda: False)
    assert _rows()["assistant"]["fallback"] == []


def test_places_tell_the_same_role_as_the_home(world, monkeypatch):
    """場所の役は、ホームの機械の区画と同じ。機械でない物は null。"""
    from app.home import machines
    from app.standby import role

    monkeypatch.setattr(role, "load", lambda: {**role.DEFAULT, "peer": {"node": "infer", "name": "推論機", "state": "approved"}})
    places = {one["id"]: one["role"] for one in ai_map.collect()["places"]}
    assert {ident: places[ident] for ident in ("local", "infer", "game")} == {"local": "command", "infer": "standby", "game": "gaming"} == {row["id"]: row["role"] for row in machines.collect([])["items"]}
    assert places["openrouter"] is None and places["claude"] is None


def test_builtin_team_roles_use_the_words_of_the_screen(world, monkeypatch):
    """組み込みの役は、チームの画面と同じ呼び名。利用者が付けた名前はそのまま。"""
    source = (REPO / "frontend/src/features/commander/LeaderTimeline.tsx").read_text(encoding="utf-8")
    assert dict(re.findall(r'(\w+): "([^"]+)"', re.search(r"const TIER_LABEL = \{(.+?)\}", source).group(1))) == ai_map.TIERS
    monkeypatch.setattr(commander_settings, "default_roles", lambda: [{"name": name, "primary": None, "secondary": [], "count": 1} for name in ("explore", "hard", "清書の係")])
    rows = _rows()
    assert [rows[f"nexarch:role:{index}"]["label"] for index in range(3)] == ["調べる", "難所", "清書の係"]


def test_opencode_is_looked_up_once_per_table_and_never_kept(world, monkeypatch):
    """OpenCode が入っているかは確かめるたびにプロセスが起きるので、1 回の表で 1 度だけ聞く。次の表では聞き直す（入れた・外した直後に古い様子を出さない）。"""
    asked, there = [], [True]
    monkeypatch.setattr(accounts, "is_installed", lambda cli: asked.append(cli.id) or (cli.id != "opencode" or there[0]))
    hand = {"kind": "headless", "cli": "opencode", "account": "default", "model": "", "effort": ""}
    monkeypatch.setattr(commander_settings, "default_roles", lambda: [{"name": "explore", "primary": hand, "secondary": [dict(hand, model="m-here")], "count": 1}])
    assert "opencode" in _rows() and asked.count("opencode") == 1
    there[0] = False
    assert "opencode" not in _rows() and asked.count("opencode") == 2


def test_no_secrets_and_only_admins(world, monkeypatch, tmp_path, client, admin_client):
    """鍵・MAC・宛先・アカウントのフォルダの名前を返さない。アカウントは付けた呼び名、無ければ番号。設定の権限が無い人には返さない。"""
    monkeypatch.setattr(accounts, "accounts_root", lambda: tmp_path)
    (tmp_path / "claude" / "taro-private").mkdir(parents=True)
    (tmp_path / "claude" / "second").mkdir()
    monkeypatch.setattr(accounts, "account_label", lambda cli, account: "仕事用" if account == "second" else "")
    text = admin_client.get("/api/v1/models/ai-map").text
    assert all(word not in text for word in (MAC, KEY, CLOUD_KEY, "192.0.2.", "taro-private", "127.0.0.1"))
    assert {"label": "アカウント", "value": "既定・仕事用・アカウント 3"} in _all(json.loads(text))["cli:claude"]["details"]
    with SessionLocal() as db:
        role = db.scalars(select(Role).where(Role.name == "viewer")).one()
        db.add(User(username="map-viewer", password_hash=hash_password("viewer-pass-9988"), role_id=role.id))
        db.commit()
    other = TestClient(client.app)
    assert other.post("/api/v1/auth/login", json={"username": "map-viewer", "password": "viewer-pass-9988"}, headers={"X-Requested-With": "ControlDeck"}).status_code == 200
    assert other.get("/api/v1/models/ai-map").status_code == 403


def test_edit_targets_exist_in_the_settings_registry(world):
    """「変える」で開く面と名前が、設定の目次（registry.ts）にあり、送り先の枠が画面のどこかにある。"""
    registry = (REPO / "frontend/src/features/settings/registry.ts").read_text(encoding="utf-8")
    category = ""
    found: dict[str, str] = {}
    for line in registry.splitlines():
        if head := re.match(r'  \{ id: "(\w+)", group: "\w+", label: "([^"]+)"', line):
            category = head[2]
            found[head[1]] = head[2]
        elif face := re.match(r'      \{ id: "(\w+)", label: "([^"]+)"', line):
            found[face[1]] = f"{category} › {face[2]}"
    assert {face: found.get(face) for face in ai_map.FACES} == ai_map.FACES
    screens = "".join(path.read_text(encoding="utf-8") for path in (REPO / "frontend/src").rglob("*.tsx"))
    for row in _rows().values():
        to = row["edit"]
        assert to["to"].removeprefix("/settings/") in ai_map.FACES and to["where"] == ai_map.FACES[to["to"].removeprefix("/settings/")]
        if to["anchor"]:
            name, value = re.fullmatch(r"(?:\[([\w-]+)=')?#?([\w:-]+)(?:'\])?", to["anchor"]).groups()
            made = {"data-usage-row": value in usage_placement.USAGE_IDS, "data-testid": value.removeprefix("ai-usage-") in usage_placement.USAGE_IDS and "`ai-usage-${u.id}`" in screens}
            assert f'"{value}"' in screens or made.get(name), to["anchor"]


def test_rerank_on_a_machine_that_cannot_be_reached_says_what_happens_instead(world, monkeypatch):
    """並べ替えを持つ機械が使えない間は、行き先はそのまま、理由に「検索の順のまま出します」（控えは無い。困りごとには数えない）。使えるようになれば理由は消える。"""
    from app.models_mgmt import llama
    from app.workflows import cpu_reranker

    world.nodes_[0]["infer_models"] = {"rr": {"role": "reranker"}}
    monkeypatch.setattr(cpu_reranker, "choose", lambda fast: "gpu")
    monkeypatch.setattr(llama, "find_role_instance", lambda role: None)
    monkeypatch.setattr(nodes, "is_hand", lambda node: True)
    row = _rows()["rerank:chat"]
    assert (row["now"]["place"], row["now"]["model"], row["warn"]) == ("infer", "rr", None)
    assert row["now"]["reason"] == "推論機が使えない間は、検索の順のまま出します"
    world.up("infer")
    assert _rows()["rerank:chat"]["now"] == {"model": "rr", "place": "infer", "reason": ""}
