"""AI の早見表（GET /api/v1/models/ai-map・app/models_mgmt/ai_map.py）。

目的: 作業ごとに「いま頼むと、どこの何で動くか」が、本番の選び方のとおりに出ること。読むだけで、起動・通信・起こすことをしないこと。秘密が混ざらないこと。
評価: 機械・モデル・割り当て・クラウドの設定を作り物で置き、行と場所の形を確かめる。機械への通信・起こす・モデルの起動は、呼んだら落ちる物に替える。
対象: feature:ai-gateway, api:GET /api/v1/models/ai-map, file:backend/app/models_mgmt/ai_map.py
根拠: 2027-01-02 利用者「サマリーとして表形式で設定事項をまとめるよう依頼しているができているか」（docs/design-ai-map.md）。自動の行き先を書き写すと本番とずれる、
開くだけで寝ている機械が起きる、鍵やアカウントの名前が出る、変える所が開かない、を落とす。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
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
    """「自動」は、いま選ばれるモデルの名前・文脈・並列まで出す。行き先は本番の選び方（node_router.look）の答えで、用途を渡して聞く。"""
    talk = _rows()["assistant"]
    assert (talk["mode"], talk["chosen"], talk["now"]["model"], talk["now"]["place"]) == ("auto", None, "m-here", "local")
    assert {one["label"]: one["value"] for one in talk["details"]} == {"考えるレベル": "高", "文脈": "131K", "並列": "2"}
    asked = []
    world.up("infer")
    monkeypatch.setattr(node_router, "look", lambda model, usage, **_: asked.append(usage) or (node_router.Outlook(world.nodes_[0], "m-far") if usage == "assistant" else node_router.Outlook(None, "m-here")))
    rows = _rows()
    assert (rows["assistant"]["now"]["model"], rows["assistant"]["now"]["place"], rows["assistant"]["now"]["ok"]) == ("m-far", "infer", True) and rows["workflow"]["now"]["place"] == "local"
    assert {"assistant", "research", "nexarch", "news", "noesis", "workflow", "other"} <= set(asked)


def test_sleeping_machine_says_whether_it_wakes_or_is_replaced(world):
    """寝ている機械を指定した行は、起こして使う決まりなら困りごとにせず、起こさない機械なら「この機械で動く」と言って印を付ける。"""
    world.place("assistant", "infer", "m-far")
    world.down("infer")
    talk = _rows()["assistant"]
    assert talk["now"] == {"model": "m-far", "place": "infer", "reason": "推論機: 応答がありません（休んでいるか、電源が切れています）。使うと起こします（最大 120 秒）", "ok": True} and talk["warn"] is None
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
    assert (place["state"], place["note"]) == ("unreachable", "ゲーム中です") and set(place) == {"id", "name", "type", "role", "state", "note", "can_wake", *ai_map.NO_MOOD}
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
    row = _rows()["assistant"]          # 読み込んでいない間は、空いている機械が先に受ける。この機械は、その次
    assert (row["now"]["place"], row["now"]["model"], row["now"]["ok"], row["warn"]) == ("game", "m-game", True, None) and "ゲーム機 で動きます" in row["now"]["reason"]
    assert row["fallback"] == [away[0], {"model": "m-here", "place": "local", "usable": True}]
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [dict(HERE)])
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: dict(HERE))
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
        db.add(User(username="ai-map-viewer", password_hash=hash_password("viewer-pass-9988"), role_id=role.id))
        db.commit()
    other = TestClient(client.app)
    assert other.post("/api/v1/auth/login", json={"username": "ai-map-viewer", "password": "viewer-pass-9988"}, headers={"X-Requested-With": "ControlDeck"}).status_code == 200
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
            found[face[1]] = f"{category} › {'くわしく › ' if 'detail: true' in line else ''}{face[2]}"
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
    assert row["now"]["reason"] == "推論機が使えない間は、検索の順のまま出します" and row["now"]["ok"] is None          # まだ一度も確かめていない
    world.down("infer")
    assert _rows()["rerank:chat"]["now"]["ok"] is False
    world.up("infer")
    assert _rows()["rerank:chat"]["now"] == {"model": "rr", "place": "infer", "reason": "", "ok": True}


def _sent(model: str, usage: str, background: bool = False) -> str:
    """ゲートウェイと同じ順（plan_with_wake → widen）で決めた行き先。送らない・起こさない。"""
    from contextvars import copy_context

    from app.models_mgmt import auto_spread

    async def go() -> str:
        node_router.mark_background(None, usage)
        if background:
            node_router.unattended()
        try:
            plan = await node_router.plan_with_wake(model, "chat", False, "", usage=usage, asked=model)
        except HTTPException as exc:
            return f"断る {exc.status_code}"
        plan = auto_spread.widen({"model": model, "messages": [{"role": "user", "content": "x"}]}, plan, asked=model, usage=usage)
        return "local" if plan is None else plan[0].id

    return copy_context().run(asyncio.run, go())


PLACES = {"起きている": "up", "眠っている": "down", "まだ確かめていない": ""}


@pytest.mark.parametrize("loaded", [True, False])
@pytest.mark.parametrize("state", PLACES)
@pytest.mark.parametrize("usage", ["assistant", "news", "noesis"])
@pytest.mark.parametrize("last", ["", "auto", "refuse"])
def test_table_says_the_place_the_gateway_sends_to(world, monkeypatch, usage, state, loaded, last):
    """割り当て（無し・次へ・断る）× 機械の様子 × この機械が読み込み済みか で、表の「いま使う物」と、本番の順で決めた行き先が同じ。起こせない機械で比べる。"""
    from app.models_mgmt import auto_spread

    monkeypatch.setattr(nodes, "is_hand", lambda node: True)
    monkeypatch.setattr(nodes, "fact_of", lambda node, model: {"ctx": 65_536, "tools": True})
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [{**HERE, "loaded": loaded}])
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: {**HERE, "loaded": loaded})
    world.nodes_[0]["power"] = {"wake": "none"}
    if PLACES[state]:
        getattr(world, PLACES[state])("infer")
    world.up("game")
    nodes.state("game").loaded = ["m-game"]
    if last:
        world.place(usage, "infer", "m-far", last)
    auto_spread.reset()
    now, sent = _rows()[usage]["now"], _sent("auto", usage)
    auto_spread.reset()
    assert now["ok"] is False if sent.startswith("断る") else now["place"] == sent, (now, sent)
    assert not last or state != "まだ確かめていない" or now["ok"] is None and "まだ確かめていません" in now["reason"]


def test_work_without_a_person_does_not_wake_or_stand_in(world, monkeypatch):
    """ニュース・Noesis・予定で始まるワークフローは、眠っている機械を起こさない。名指しのモデルが使えなければ、この機械で代わりに答えず動かない（本番は 503）。
    人が始めたワークフローは、同じ割り当てで起こして使う。"""
    for usage in ("news", "noesis", "workflow"):
        world.place(usage, "infer", "m-far")
    world.down("infer")
    rows = _rows()
    for ident in ("news", "noesis", "workflow:unattended"):
        assert rows[ident]["now"]["place"] == "local" and "起こさない" in rows[ident]["now"]["reason"] and rows[ident]["warn"]["kind"] == "asleep"
    assert _sent("auto", "news") == _sent("auto", "workflow", background=True) == "local"
    assert rows["workflow"]["now"]["place"] == "infer" and "使うと起こします" in rows["workflow"]["now"]["reason"]
    world.placement.clear()
    world.nodes_[0]["power"] = {"wake": "none"}
    _news_models(monkeypatch, digest_model="m-far")
    row = _rows()["news_digest_daily"]
    assert row["now"]["model"] is None and row["now"]["ok"] is False and "次の回に回します" in row["now"]["reason"] and _sent("m-far", "news") == "断る 503"


def _news_models(monkeypatch, **models) -> dict:
    from app.news import settings as news

    held = news.load()
    held["llm"].update(models)
    monkeypatch.setattr(news, "load", lambda: held)
    return held


def test_conditions_are_checked(world, monkeypatch):
    """「ゲーム中でない」「空きあり」を付けた機械は、合わない間は使わない。困りごとには数えず、理由に条件の名前を書く。ホームが使う destination も同じ答え。"""
    from app.models_mgmt import machine_ledger

    world.up("infer")
    world.place("assistant", "infer", "m-far")
    world.placement["assistant"]["chain"][0]["when"] = ["no_game", "free_slot"]
    passed = [True]
    monkeypatch.setattr(machine_ledger, "check", lambda condition, ledger: (passed[0], ""))
    assert _rows()["assistant"]["now"]["place"] == "infer" and node_router.destination("auto", "assistant")[0]["id"] == "infer"
    passed[0] = False
    row = _rows()["assistant"]
    assert row["now"]["place"] == _sent("auto", "assistant") == "local" and row["warn"] is None and "条件（" in row["now"]["reason"]
    assert node_router.destination("auto", "assistant") is None


def test_noesis_jobs_use_the_models_of_digest_and_gist(world, monkeypatch):
    """Noesis の仕事は、まとめ用・一言要約用のモデルで動く（hub_jobs）。片方でもクラウドなら、外へ出る行として見せる。引き受けない種類は数えない。"""
    world.cloud_["egress"]["news"] = True
    held = _news_models(monkeypatch, digest_model="auto", gist_model=PAID)
    held["hub"]["jobs"].update(enabled=True, kinds=["summarize_hq", "extract_retry"])
    row = _rows()["noesis_jobs"]
    assert (row["now"]["place"], row["outside"]) == ("openrouter", "always") and {one["label"] for one in row["details"]} == {"質の高い要約", "取り出し"}
    held["hub"]["jobs"]["kinds"] = ["summarize_hq"]
    row = _rows()["noesis_jobs"]
    assert row["now"]["place"] == "local" and row["outside"] != "always"


def test_paid_agents_that_are_only_for_special_work_are_not_the_next_choice(world, monkeypatch):
    """特別な能力が要る仕事でだけ呼ぶ担い手（only_if_needed）は、次の候補に出さず、詳しい中身にだけ書く。候補は、仕事を始めるときの列（usable_chain）と同じ。"""
    from app.commander import team_roles

    monkeypatch.setattr(accounts, "can_open", lambda cli, account: True)
    monkeypatch.setattr(commander_settings, "default_roles", lambda: None)
    rows, kept = _rows(), 0
    for index, role in enumerate(team_roles.new_team_roles()):
        row, spare = rows[f"nexarch:role:{index}"], [one for one in team_roles.chain(role) if one.get("only_if_needed")]
        usable = {one["cli"] for one in team_roles.usable_chain(role)}
        kept += len(spare)
        for one in spare:
            assert one["cli"] in usable or one["cli"] not in {item["place"] for item in row["fallback"]}
            assert any(detail["label"] == "その能力が要るときだけ" for detail in row["details"])
    assert kept


def test_reading_follows_the_model_that_really_reads(world, monkeypatch):
    """資料の読み取りは、本番が画像に使うモデル（vision.analyze）を出す。表専用のモデルは、表だけと分かる形で添える。"""
    from app.models_mgmt import ai_gateway

    def target(capability):
        if capability in gone:
            raise ai_gateway.AITargetUnavailable("無い")
        return ai_gateway.AITarget(base_url="", model={"vision.analyze": "m-eye", "vision.table": "m-table"}[capability])

    gone: set[str] = set()
    monkeypatch.setattr(ai_gateway, "glance", target)
    row = _rows()["reading"]
    assert row["now"]["model"] == "m-eye" and {"label": "表の読み取り", "value": "m-table"} in row["details"]
    gone.add("vision.analyze")
    assert _rows()["reading"]["now"]["model"] == "m-table" and "表だけ" in _rows()["reading"]["now"]["reason"]
    gone.add("vision.table")
    row = _rows()["reading"]
    assert row["now"]["model"] is None and row["now"]["ok"] is False and row["warn"]["kind"] == "no_model"


def test_speech_and_small_models_say_when_they_are_not_installed(world, monkeypatch):
    """聞き取りは、実際に使うエンジン（控えを含む）を出す。入っていない読み上げ・ニュース用の小さいモデルは、動くと言わない。"""
    from app.news import cpu_llm
    from app.speech import irodori, irodori_native, supertonic
    from app.workflows import asr

    chosen = asr.engine_order
    monkeypatch.setattr(asr, "engine_order", lambda *a: ["haas"])
    row = _rows()["asr"]
    assert row["now"]["ok"] is True and row["now"]["model"] and callable(chosen)
    monkeypatch.setattr(asr, "engine_order", lambda *a: [])
    assert _rows()["asr"]["now"]["ok"] is False and _rows()["asr"]["warn"]["kind"] == "no_model"
    for engine in (supertonic, irodori, irodori_native):
        monkeypatch.setattr(engine, "ready", lambda: False)
    monkeypatch.setattr(cpu_llm, "check_ready", lambda: (False, "入っていません"))
    rows = _rows()
    for ident in ("tts", "news_prep"):
        assert (rows[ident]["now"]["model"], rows[ident]["now"]["ok"]) == (None, False), ident


def test_rows_that_follow_say_when_the_parent_cannot_run(world):
    """「会話に従う」行は、従う先が動かせないとき、場所があっても ok: false。困りごとは親の行だけが持つ。"""
    world.place("opencode", "infer", "m-far", last="refuse")
    world.nodes_[0]["power"] = {"wake": "none"}
    world.down("infer")
    rows = _rows()
    follow = [row for row in rows.values() if row["mode"] == "inherit" and row["id"].startswith("opencode")]
    assert follow and all(row["now"]["place"] == "infer" and row["now"]["ok"] is False for row in follow)
    assert all("ok" in row["now"] for row in rows.values() if row["now"])


@pytest.mark.parametrize("broken", ["role", "addon", "labels", "runpod", "machines", "accounts"])
def test_one_broken_piece_marks_only_itself(world, monkeypatch, broken):
    """設定の 1 つが壊れていても、残りの行は出る。読めなかった行・まとまり・元の設定には印が付く（黙って消さない）。"""
    from app.addons import registry
    from app.home import machines
    from app.models_mgmt import runpod

    def fail(*_a, **_k):
        raise ValueError("壊れた")

    good = {"id": "ok", "name": "良い", "enabled": True, "host_capabilities": ["ai.inference"]}
    monkeypatch.setattr(registry, "list_addons", lambda: [good, *([{"id": "ng", "name": "壊れ", "enabled": True, "host_capabilities": [None, "gpu"]}] if broken == "addon" else [])])
    target = {"role": (commander_settings, "default_roles"), "labels": (ai_map, "_account_name"), "runpod": (runpod, "settings"), "machines": (machines, "roles"), "accounts": (accounts, "accounts_root")}
    if broken in target:
        monkeypatch.setattr(*target[broken], fail)
    out = ai_map.collect()
    rows = _all(out)
    assert {group["id"] for group in out["groups"]} == {"talk", "team", "research", "news", "make", "rest"} and not rows["assistant"].get("error") and "addon:ok" in rows
    marks = [row["id"] for row in rows.values() if row.get("error")] + [group["id"] for group in out["groups"] if group.get("error")] + out.get("errors", [])
    assert marks
    if broken == "addon":
        assert marks == ["addon:ng"] and rows["addon:ng"]["warn"]


@pytest.mark.parametrize("name, text", [("nodes", {"nodes": [{"id": "x"}, "文字", {"id": 3}, {"id": "y", "name": 5, "models": "m"}]}), ("nodes", {"nodes": "文字"}), ("cloud", {"providers": "文字", "egress": 3}),
                                        ("cloud", {"providers": {"openrouter": "文字"}}), ("standby", {"peer": "文字", "settings": [], "last_copy": 3})])
def test_settings_of_another_shape_do_not_fail_the_page(client, admin_client, tmp_path, monkeypatch, name, text):
    """欠けた・形の違う設定のファイルでも、早見表もホームも 500 にならない。"""
    from app.home import summary
    from app.standby import role

    target = {"nodes": (nodes, "_path"), "cloud": (cloud, "_path"), "standby": (role, "path")}[name]
    file = tmp_path / "broken.json"
    file.write_text(json.dumps(text, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(*target, lambda: file)
    summary.reset()
    assert admin_client.get("/api/v1/models/ai-map").status_code == 200
    said = admin_client.get("/api/v1/home/summary")
    assert said.status_code == 200 and "machines" in said.json()["sections"] and "machines" not in said.json().get("errors", [])
    summary.reset()


def test_looking_leaves_no_trace(world, monkeypatch):
    """見るだけの関数（node_router.look）は、振り分けの記録・続きの会話の行き先・使用中の印を残さず、この依頼の印（背景・代わり）も元へ戻す。"""
    from app.models_mgmt import auto_spread, swap_scheduler

    monkeypatch.setattr(nodes, "is_hand", lambda node: True)
    monkeypatch.setattr(nodes, "fact_of", lambda node, model: {"ctx": 65_536, "tools": True})
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [{**HERE, "loaded": False}])
    monkeypatch.setattr(swap_scheduler, "expect", lambda place: pytest.fail("使用中に数えた"))
    world.down("infer")          # 確かめていない機械も本番では候補に入るので、1 台に決めておく
    world.up("game")
    nodes.state("game").loaded = ["m-game"]
    world.place("research", "infer", "m-far", last="refuse")
    auto_spread.reset()
    before = list(node_router._decisions)
    assert node_router.look("auto", "assistant").node["id"] == "game" and node_router.look("auto", "research", background=True) is not None
    _rows()
    assert list(node_router._decisions) == before and not auto_spread._threads
    assert (node_router._background.get(), node_router._stands.get(), node_router._looking.get()) == (False, False, False)


def _sent_by_gateway(model: str, usage: str, monkeypatch, *, background: bool, api: bool) -> tuple[str, str]:
    """gateway_chat と同じ順（will_stand → expect_stand → plan_with_wake → widen、MachineDown なら stand_in）で決めた (決まり方, 機械)。起こす所で止めて、だれを起こすかを返す。"""
    from contextvars import copy_context
    from types import SimpleNamespace

    from app.models_mgmt import auto_spread

    class Woke(Exception):
        pass

    async def wake(node, *_a, **_k):
        raise Woke(node["id"])

    def place(cands) -> str:
        return cands[0].id if cands and cands[0].node is not None else "local"

    async def go() -> tuple[str, str]:
        node_router.mark_background(None, usage)
        if background:
            node_router.unattended()
        request = SimpleNamespace(headers={} if api else {"x-llm-usage": usage}, state=SimpleNamespace(), client=None)
        node_router.expect_stand(node_router.will_stand(request, model, usage), "")
        payload = {"model": gateway.settle_auto(model), "messages": []}
        try:
            plan = await node_router.plan_with_wake(payload["model"], "chat", False, "", usage=usage, asked=model)
            return "", place(auto_spread.widen(payload, plan, asked=model, usage=usage))
        except Woke as woke:
            return "wake", str(woke)
        except node_router.MachineDown:
            try:
                stood = node_router.stand_in(request, payload, asked=model, usage=usage)
            except HTTPException:
                return "refuse", ""
            return ("stand", place(stood[1])) if stood else ("refuse", "")
        except HTTPException:
            return "refuse", ""

    monkeypatch.setattr(node_router, "_wake", wake)
    return copy_context().run(asyncio.run, go())


@pytest.mark.parametrize("usage, background, api", [("assistant", False, False), ("research", False, False), ("news", False, False), ("workflow", True, False), ("other", False, True)])
def test_look_follows_the_order_of_the_gateway(world, monkeypatch, usage, background, api):
    """node_router.look は、ゲートウェイの順の写しではなく同じ部品を呼ぶが、並べる順は 2 か所にある。片方だけ変えたら落ちるように、機械の様子 × 起こせるか × 読み込み × 割り当ての最後の手段
    （無し・次へ・待つ・断る・この機械）× 条件 × 名指し の全部で、だれが・どう受けるかを比べる。起こす・代わり・断るが、どれも実際に出ていることも確かめる。"""
    from itertools import product

    from app.models_mgmt import auto_spread

    monkeypatch.setattr(nodes, "is_hand", lambda node: True)
    monkeypatch.setattr(nodes, "fact_of", lambda node, model: {"ctx": 65_536, "tools": True})
    monkeypatch.setattr(nodes, "is_wakeable", lambda node: node["power"].get("wake") == "wol" and nodes.state(node["id"]).healthy is False)
    here, seen, wrong = dict(HERE), set(), []
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: [dict(here)])
    monkeypatch.setattr(gateway, "resolve_instance", lambda *_a, **_k: dict(here))
    for state, wakes, loaded, last, when, model, game in product(("up", "down"), (True, False), (True, False), ("", "auto", "wait", "refuse", "local"), (False, True), ("auto", "m-far", "m-here"), ("up", "busy")):
        if when and not last or wakes and state == "up":
            continue
        nodes._states.clear(), world.placement.clear(), auto_spread.reset()
        world.nodes_[0]["power"], here["loaded"] = WAKE if wakes else {"wake": "none"}, loaded
        getattr(world, state)("infer")
        world.up("game")
        nodes.state("game").loaded, nodes.state("game").busy = ["m-game"], game == "busy"
        if last:
            world.place(usage, "infer", "m-far", last)
            world.placement[usage]["chain"][0]["when"] = ["free_slot"] if when else []
        look = node_router.look(model, usage, background=background, api=api)
        mine = (look.how, "" if look.how == "refuse" else look.node["id"] if look.node else "local")
        auto_spread.reset()
        sent = _sent_by_gateway(model, usage, monkeypatch, background=background, api=api)
        seen.add(mine[0])
        if mine != sent:
            wrong.append(({"state": state, "wakes": wakes, "loaded": loaded, "last": last, "when": when, "model": model, "game": game}, mine, sent))
    assert not wrong, (len(wrong), wrong[:3])
    quiet = background or usage in node_router.BACKGROUND_USAGES
    assert {"", "refuse"} <= seen and ("wake" in seen) is not quiet and (quiet or api or "stand" in seen), seen
