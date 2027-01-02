"""司令塔（Mac）の会話・コード・Nexarch・調査を、推論 PC の AONEXIS の LLM で動かすときの決まり。

目的:
(1) 眠っている PC のモデルが一覧に残り（起こせる機械だけ）、使うと起こす。「自動」は眠っている機械を起こさない
(2) PC のゲートウェイの一覧に混ざる auto・外部（cloud:・RunPod）・ほかの機械の物を、その PC が持つモデルと取り違えない。
    司令塔からの中継は、相手の先の外部モデルへ出ない印と、用途・優先度・資料の区分を運ぶ
(3) PC のモデルの文脈の長さと画像を読めるかが司令塔へ伝わり、眠っている間・再起動の後も残る
(4) PC で動かす用途のために、この機械の LLM を読み込まない
(5) 会話で名指ししたモデルを、黙って別のモデルへ替えない
根拠: 2026-12-28 利用者「Mac で開始した AI アシスタントの作業も、推論 PC の LLM を利用したい」。docs/design-three-machines.md。
対象: feature:ai-gateway, api:GET /api/v1/workflows/model-choices, api:POST /api/v1/llm/v1/chat/completions,
  file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/node_status.py
評価: 模擬の AONEXIS（一覧・/node・中継の見出しの記録）を別のポートに立て、実際の httpx で中継する。
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import HTTPException

from app.models_mgmt import gateway, local_llm, node_router, node_wake, nodes, usage_placement
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture（登録と状態の片付け）
from tests.test_node_wake import POWER

AUTO_WAKE = {**POWER, "auto_wake": True}


class Peer:
    """模擬の推論 PC（フルの AONEXIS のゲートウェイ）。中継で届いた見出しと本文を覚える。"""

    def __init__(self, port: int = 0):
        self.rows = [
            {"id": "auto", "object": "model", "owned_by": "control-deck", "runtime": "auto"},
            {"id": "pc-main", "object": "model", "owned_by": "control-deck", "runtime": "llama.cpp", "vision": True, "loaded": True, "ctx": 65536},
            {"id": "pc-small", "object": "model", "owned_by": "control-deck", "runtime": "llama.cpp", "vision": False, "loaded": False, "ctx": 8192},
            {"id": "pc-side", "object": "model", "owned_by": "side", "runtime": "node:side", "vision": False, "loaded": True, "node": "side", "here": True},
            {"id": "other-machine", "object": "model", "owned_by": "game", "runtime": "node:game", "vision": False, "node": "game"},
            {"id": "pod-model", "object": "model", "owned_by": "pod", "runtime": "node:pod", "node": "pod", "provider": "runpod", "external": True},
            {"id": "cloud:openrouter/big", "object": "model", "owned_by": "openrouter", "runtime": "cloud", "external": True}]
        self.node_models = [{"id": "pc-main", "kind": "vlm", "loaded": True, "context_length": 65536},
                            {"id": "pc-small", "kind": "chat", "loaded": False, "context_length": 8192},
                            {"id": "pc-side", "kind": "chat", "loaded": True, "context_length": None},
                            {"id": "pc-embed", "kind": "embedding", "loaded": True, "context_length": 2048}]
        self.sent: list[tuple[dict, dict]] = []
        self.status = 200                       # 200 以外: 機械は起きているが、モデルの起動などに失敗して断る
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                if self.path == "/v1/models":
                    return self._json(200, {"object": "list", "data": outer.rows})
                if self.path == "/v1/node" and outer.node_models is not None:
                    return self._json(200, {"schema": "controldeck-node/1", "node": {"id": "pc", "name": "pc", "kind": "controldeck"},
                                            "busy": False, "server": {"loaded": ["pc-main", "pc-side", "pc-embed"],
                                                                      "available": [m["id"] for m in outer.node_models], "slots": {"total": 2, "in_use": 0}},
                                            "models": outer.node_models})
                self._json(404, {})

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                outer.sent.append(({k.lower(): v for k, v in self.headers.items()}, body))
                if outer.status != 200:
                    return self._json(outer.status, {"detail": "モデル pc-main の起動に失敗しました"})
                self._json(200, {"choices": [{"message": {"content": f"from {body.get('model')}"}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def no_local_models(monkeypatch, mocks):  # noqa: F811
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])
    node_wake.reset()
    yield
    nodes.put_raw_setting("usage_placement", None)
    node_wake.reset()


@pytest.fixture()
def peers():
    made: list[Peer] = []

    def make(port: int = 0) -> Peer:
        made.append(Peer(port))
        return made[-1]

    yield make
    for peer in made:
        try:
            peer.close()
        except OSError:
            pass


def _join(peer, *, power=None, on_demand=True, node_id="pc", name="推論 PC", trust="home_lan"):
    nodes.create(name=name, base_url=peer.url, api_key="k", on_demand=on_demand, trust=trust, trust_ack=trust == "home_lan", power=power, node_id=node_id)
    asyncio.run(nodes.probe(nodes.get(node_id)))
    return nodes.get(node_id)


def _sleep(peer, node_id="pc"):
    peer.close()
    asyncio.run(nodes.probe(nodes.get(node_id)))


def _choices(secret=False):
    from app.workflows.router import build_model_choices

    body = asyncio.run(build_model_choices(secret))
    return {m["id"]: m for g in body["groups"] if g["id"] == "local" for m in g["models"]}


def _here(monkeypatch, alias="mac-main", ctx=262144):
    """この機械にも LLM がある形。起こされたら woken に残る。"""
    row = {"alias": alias, "runtime": "llama.cpp", "role": "llm", "port": 18099, "loaded": False, "ctx_size": ctx, "base_url": "http://127.0.0.1:18099/v1"}
    woken: list[str] = []

    async def ready(name, **_):
        woken.append(name)
        return True

    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [row])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [row])
    monkeypatch.setattr(local_llm, "ensure_ready", ready)
    monkeypatch.setattr("app.models_mgmt.weights.usable", lambda item: True)
    return woken


def _waker(monkeypatch, revive):
    """起こす手段の作り物。呼ばれた回数を数え、revive で立て直す。"""
    calls: list[str] = []

    async def wake(node, **_):
        calls.append(node["id"])
        if revive is None:
            return {"ok": False, "error": "起きません", "waited_s": 1.0}
        revive()
        await nodes.probe(nodes.get(node["id"]))
        return {"ok": True, "error": "", "waited_s": 1.0}

    monkeypatch.setattr(node_wake, "wake", wake)
    return calls


# ---- (1) 眠っている PC ----

def test_sleeping_pc_stays_in_the_lists_but_auto_does_not_pick_it(peers, admin_client):
    """目的: 眠っている PC のモデルが一覧から消えない。評価: 会話・ゲートウェイの一覧に状態つきで残り、「自動」は選ばない。
    対象: nodes.hand_models・gateway_models・model_choice.groups。根拠: 使うと起こせるのに、消えると選べない。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    listed = _choices()
    assert "pc-main" in listed and "使うと起こします" in listed["pc-main"]["hint"] and "推論 PC" in listed["pc-main"]["hint"]
    assert "起こします" in listed["pc-main"]["hint"]
    assert nodes.hand_models() == [] and gateway.settle_auto("auto") == "auto"
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    rows = admin_client.get("/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {key}"}).json()["data"]
    assert next(r for r in rows if r["id"] == "pc-main")["state"] == "asleep"


def test_pc_that_cannot_be_woken_leaves_the_lists(peers):
    """目的: 起こせない・外れている機械の物は今までどおり出さない。評価: 起こす設定が無い機械・切にした機械で一覧が空。
    対象: nodes.hand_models。根拠: 選んでも動かない物を並べない。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    assert "pc-main" not in _choices()
    nodes.update("pc", {"power": AUTO_WAKE, "enabled": False})
    assert "pc-main" not in _choices()


def test_first_failure_is_not_a_gap(peers, monkeypatch):
    """目的: 応答が途切れた直後（まだ「眠っている」と決まっていない間）も一覧に残り、頼めば起こす。評価: 1 回目の失敗のあとに要求を出す。
    対象: node_router.plan_with_wake。根拠: 眠った直後の 1 分は、消えて 503 になっていた。"""
    # This case drives the first failing probe explicitly. A session TestClient
    # can already have the periodic probe loop running on another event loop.
    # Pause that scheduled pass only for this fixture; direct probe calls remain
    # real. A fresh node ID also avoids a prior in-flight pass for "pc".
    async def no_periodic_probe():
        pass

    monkeypatch.setattr(nodes, "probe_all", no_periodic_probe)
    node_id = "pc-first-failure"
    peer = peers()
    _join(peer, power=AUTO_WAKE, on_demand=False, node_id=node_id)
    port = peer.port
    _sleep(peer, node_id=node_id)
    assert nodes.state(node_id).fails == 1
    assert nodes.view(nodes.get(node_id))["status"] == "cooldown" and "pc-main" in _choices()
    calls = _waker(monkeypatch, lambda: peers(port))
    plan = asyncio.run(node_router.plan_with_wake("pc-main", "chat", False))
    assert calls == [node_id] and [c.id for c in plan] == [node_id]


def test_placement_wakes_the_pc_before_falling_back(peers, monkeypatch):
    """目的: 用途の割り当てが PC を指していれば、眠っていても起こして使う。起きなければこの機械へ。評価: 起こす手段を差し替えて行き先を見る。
    対象: node_router.plan_with_wake。根拠: 「優先」でも起こさずこの機械の LLM を読み込んでいた。"""
    _here(monkeypatch)
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    port = peer.port
    _sleep(peer)
    calls = _waker(monkeypatch, None)
    assert [c.id for c in asyncio.run(node_router.plan_with_wake("auto", "chat", False, usage="assistant"))] == ["local"] and calls == ["pc"]
    calls = _waker(monkeypatch, lambda: peers(port))
    assert asyncio.run(node_router.plan_with_wake("auto", "chat", False, usage="noesis")) is None and calls == []       # 指していない用途では起こさない
    assert asyncio.run(node_router.plan_with_wake("auto", "chat", False, usage="assistant"))[0].id == "pc" and calls == ["pc"]


def test_wait_message_names_the_machine_being_woken(peers, monkeypatch):
    """目的: 起こしている間、会話に「推論 PC を起こしています」と出る。評価: 起こしている印を立てて段を読む。
    対象: model_wait.current。根拠: 手元のモデルの段（プリフィル中）を出していた。"""
    from app.models_mgmt import model_wait

    peer = peers()
    _join(peer, power=AUTO_WAKE)
    assert asyncio.run(model_wait.current(gateway.base_url(), "pc-main"))["phase"] == "prefill"
    assert "推論 PC" in asyncio.run(model_wait.current(gateway.base_url(), "pc-small"))["detail"]       # まだ読み込んでいない
    _sleep(peer)
    monkeypatch.setattr(node_wake, "is_waking", lambda node_id: node_id == "pc")
    state = asyncio.run(model_wait.current(gateway.base_url(), "pc-main"))
    assert state["phase"] == "loading" and "推論 PC を起こしています" in state["detail"]


# ---- (2) 一覧の取り違えと、中継の印 ----

def test_only_models_of_that_pc_are_remembered(peers):
    """目的: PC の先の外部モデル・ほかの機械の物・埋め込みを、PC の会話のモデルと取り違えない。評価: 混ざった一覧を読ませる。
    対象: nodes.probe。根拠: 守る資料が、手元と思い込んだ PC の先の外部モデルへ出る。"""
    node = _join(peers())
    assert node["models"] == ["pc-main", "pc-side", "pc-small"]


def test_agent_list_is_not_trusted_while_aonexis_is_silent(peers, monkeypatch):
    """目的: 代理だけが生きていて、後ろの AONEXIS が応えない間、代理が覚えていた一覧（外部の印が落ちている）を「PC の物」と数えない。
    評価: /node が読めない確認の後も、前に確かめたモデルのまま（減らず・増えず）かを見る。
    対象: nodes.probe。根拠: 2 台と代理の通しで、PC の先の外部モデルが手元の物として並んだ（守る依頼の行き先に入る）。"""
    real = nodes.parse_status
    monkeypatch.setattr(nodes, "parse_status", lambda body: {**real(body), **({"busy": False, "info": {"agent_version": "1", "upstream": "controldeck"}} if isinstance(body, dict) and "data" in body else {})})
    peer = peers()
    peer.rows = [{"id": r["id"], "object": "model", "owned_by": "pc"} for r in peer.rows]
    node = _join(peer)
    known = sorted(nodes.get("pc")["models"])
    peer.node_models = []                  # 後ろの AONEXIS が「自分のモデルは無い」と答えたら、一覧に残る名前（外部の物）も数えない
    assert asyncio.run(nodes.probe(node))["models"] == []
    peer.node_models = [{"id": m, "kind": "chat"} for m in known]
    asyncio.run(nodes.probe(node))
    peer.node_models = None
    assert sorted(asyncio.run(nodes.probe(node))["models"]) == sorted(nodes.get("pc")["models"]) == known and "pod-model" not in known


def test_agent_in_front_of_aonexis_hides_the_marks(peers, monkeypatch):
    """目的: 代理（印を落とした一覧を返す）を挟んでも取り違えない。評価: 印の無い一覧と /status を返させ、/node を正とするかを見る。
    対象: nodes.probe。根拠: 代理は cloud: だけを外し、auto・RunPod・ほかの機械の物が混ざる。"""
    peer = peers()
    peer.rows = [{"id": r["id"], "object": "model", "owned_by": "pc", "loaded": False} for r in peer.rows if not r["id"].startswith("cloud:")]
    monkeypatch.setattr(nodes, "parse_status", (lambda real: lambda body: {**real(body), **({"busy": False, "info": {"agent_version": "1", "upstream": "controldeck"},
                        "available": [r["id"] for r in peer.rows]} if isinstance(body, dict) and "schema" not in body and "data" not in body else {})})(nodes.parse_status))
    monkeypatch.setattr("app.models_mgmt.node_ops.after_probe", lambda *a, **k: asyncio.sleep(0))
    assert _join(peer)["models"] == ["pc-main", "pc-side", "pc-small"]


def _send(admin_client, headers=None, model="pc-main", stream=False):
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    return admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **(headers or {})},
                             json={"model": model, "messages": [{"role": "user", "content": "こんにちは"}], **({"stream": True} if stream else {})})


def test_relay_carries_protection_usage_and_priority(peers, admin_client):
    """目的: 手元の機械への中継に、外部へ出さない印と用途・優先度・資料の区分が載る。外の機械へは内部の見出しを送らない。評価: 届いた見出しを見る。
    対象: node_router._relay。根拠: 鍵のほかは何も載っておらず、相手の PC が外部モデルへ回しても止まらなかった。"""
    peer = peers()
    _join(peer)
    assert _send(admin_client, {"X-LLM-Usage": "opencode", "X-LLM-Priority": "background", "X-Control-Deck-Data-Class": "secret"}).status_code == 200
    seen = peer.sent[-1][0]
    assert seen["x-control-deck-confidential"] == "1" and seen["x-llm-usage"] == "opencode" and seen["x-llm-priority"] == "background"
    assert seen["x-control-deck-data-class"] == "secret" and seen["x-control-deck-relay"] == "1"
    assert _send(admin_client).status_code == 200 and peer.sent[-1][0]["x-control-deck-confidential"] == "1"       # 印の無い会話でも、手元と見せた以上は外へ出さない
    outside = peers()
    outside.rows = [{"id": "ext-model", "object": "model"}]
    outside.node_models = []
    _join(outside, node_id="ext", name="よその機械", trust="external")
    assert _send(admin_client, {"X-LLM-Usage": "opencode"}, model="ext-model").status_code == 200
    assert not [k for k in outside.sent[-1][0] if k.startswith(("x-control-deck", "x-llm"))]


def test_relayed_request_stays_on_this_machine(peers, admin_client):
    """目的: ほかの機械から回ってきた依頼を、さらに別の機械へ回さない・別のモデルに替えない。評価: 中継の印つきで、割り当て・無い名前・外部モデルを頼む。
    対象: gateway._gateway_chat。根拠: 2 台が互いを登録すると、依頼が往復し続ける。"""
    peer = peers()
    _join(peer)
    usage_placement.set_placement("assistant", "only", "pc", "pc-main")
    relay = {"X-Control-Deck-Relay": "1", "X-Control-Deck-Confidential": "1", "X-LLM-Usage": "assistant"}
    refused = _send(admin_client, relay, model="gone-model")
    assert refused.status_code == 404 and "gone-model" in refused.text and peer.sent == []
    assert _send(admin_client, relay, model="cloud:openrouter/big").status_code == 403
    assert _send(admin_client, relay).status_code == 200 and len(peer.sent) == 1          # この機械の中（loopback）の実行環境は使う


# ---- (3) 文脈の長さと画像 ----

def test_window_and_vision_follow_the_pc_model(peers):
    """目的: 会話の圧縮・OpenCode の上限・画像の可否が、PC のモデルの値で決まる。評価: PC を止めて状態を消した後も同じ値を返す。
    対象: compaction.window_for・opencode provider._model_limits・gateway.target_sees_images。根拠: 分からないと圧縮されず、溢れてから断られる。"""
    from app.integrations.opencode import provider
    from app.models_mgmt import compaction

    peer = peers()
    _join(peer, power=AUTO_WAKE)
    for _ in range(2):
        assert compaction.window_for(gateway.base_url(), "pc-main") == 65536 and compaction.window_for(gateway.base_url(), "pc-small") == 8192
        assert provider._model_limits("controldeck/pc-main")["context"] == 65536  # noqa: SLF001
        assert gateway.target_sees_images(gateway.base_url(), "pc-main")[0] is True and gateway.target_sees_images(gateway.base_url(), "pc-small")[0] is False
        _sleep(peer)
        nodes.reset()              # 司令塔の再起動と同じ（状態はメモリだけ）


def test_window_follows_the_placement(peers, monkeypatch):
    """目的: 用途の割り当てで行き先が変わる時も、行き先のモデルの窓で決まる。評価: この機械の広い窓と PC の狭い窓を比べる。
    対象: node_router.destination・compaction.window_for。根拠: 広い方で決めると、PC で溢れる。"""
    from app.integrations.opencode import provider
    from app.models_mgmt import compaction

    _here(monkeypatch)
    _join(peers())
    assert compaction.window_for(gateway.base_url(), "auto", usage="assistant") in (0, 262144)
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-small")
    assert compaction.window_for(gateway.base_url(), "auto", usage="assistant") == 8192
    assert provider._model_limits("auto")["context"] == 8192  # noqa: SLF001


def test_gateway_tells_window_and_vision(admin_client, monkeypatch):
    """目的: 貸す側の一覧に、1 要求で使える窓と画像の可否が出る。評価: 並列で窓を分ける設定で割った値になる。
    対象: gateway_models・node_status.models_section。根拠: ctx（代理の約束の名前）を返していなかった。"""
    from app.models_mgmt import node_status

    row = {"alias": "m", "runtime": "llama.cpp", "role": "llm", "port": 1, "ctx_size": 32768, "n_parallel": 4, "kv_unified": False, "mmproj_path": "/x"}
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [row])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [row])
    monkeypatch.setattr("app.models_mgmt.weights.usable", lambda item: True)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    rows = admin_client.get("/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {key}"}).json()["data"]
    assert next(r for r in rows if r["id"] == "m") | {"ctx": 8192, "vision": True} == next(r for r in rows if r["id"] == "m")
    assert node_status.models_section()[0]["context_length"] == 8192 and node_status.models_section()[0]["kind"] == "vlm"


# ---- (4) この機械の LLM を読み込まない ----

def test_warming_does_not_load_the_local_model(peers, monkeypatch):
    """目的: PC で動かす用途の下ごしらえで、この機械の LLM を読み込まない。評価: 割り当て・PC だけのモデルの両方で、起こす処理が呼ばれない。
    対象: local_llm.ensure_ready_by_base_url。根拠: コードの回のたびに OpenCode の設定のモデル（auto）を手元で起こしていた。"""
    woken = _here(monkeypatch)
    _join(peers())
    base = gateway.base_url()
    assert asyncio.run(local_llm.ensure_ready_by_base_url(base, model="pc-main")) is False and woken == []
    assert asyncio.run(local_llm.ensure_ready_by_base_url(base, model="auto", usage="opencode")) is True and woken == ["mac-main"]
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    assert asyncio.run(local_llm.ensure_ready_by_base_url(base, model="auto", usage="opencode")) is False and woken == ["mac-main"]


@pytest.mark.parametrize("module,usage", [("app.workflows.chat_router", "assistant"), ("app.workflows.chat_persist", "assistant"), ("app.memory.service", "research"),
                                          ("app.workflows.rag_graph", "research"), ("app.patents.service", "research"), ("app.integrations.opencode.provider", "opencode")])
def test_small_generations_follow_the_family(peers, monkeypatch, module, usage):
    """目的: 題名・要約・記憶・特許などの小さな生成も、会話の割り当てに従って PC へ行く。評価: それぞれの module の名で行き先を解く。
    対象: gateway.resolve_internal_target・usage_placement（親子）。根拠: 1 つでも漏れると、Mac の LLM が読み込まれる。"""
    _here(monkeypatch)
    _join(peers())
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    scope: dict = {"__name__": module, "gateway": gateway, "usage_placement": usage_placement}
    exec("def go():\n    return usage_placement.current_usage(), gateway.resolve_internal_target(gateway.base_url(), 'auto')", scope)  # noqa: S102 - 呼び出し元の module 名だけを変える
    assert scope["go"]() == (usage, (gateway.base_url(), "auto"))


def test_memory_and_secret_chats_use_the_pc_not_the_local_model(peers, monkeypatch):
    """目的: 記憶の取り出し・鍵の会話が、手元の PC のモデルを「外部」とみなしてこの機械の LLM へ替えない。外部の機械が割り当てに入れば手元に数えない。
    評価: 名指しと割り当ての両方で行き先と区分を見る。別の thread で解いても同じか。
    対象: offline.local_target・caller_tier.tier_of_target・chat_local。根拠: PC のモデルで会話するたびに、記憶の取り出しが Mac の LLM を読み込んでいた。"""
    from app.security import caller_tier

    _here(monkeypatch)
    _join(peers())
    base = gateway.base_url()
    assert caller_tier.local_target(base, "pc-main") == caller_tier.require_local_choice(base, "pc-main") == (base, "pc-main")
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")

    async def secret_chat():
        usage_placement.assume("assistant")
        target = await asyncio.to_thread(caller_tier.require_local_choice, base, "auto")
        return target, await asyncio.to_thread(caller_tier.serving, *target), await asyncio.to_thread(caller_tier.local_target, base, "auto")

    assert asyncio.run(secret_chat()) == ((base, "auto"), True, (base, "auto"))
    outside = peers()
    outside.rows, outside.node_models = [{"id": "ext-model", "object": "model"}], []
    _join(outside, node_id="ext", name="よその機械", trust="external")
    usage_placement.set_chain("assistant", [{"node": "pc", "model": "pc-main"}, {"node": "ext", "model": "ext-model"}], "auto")
    with usage_placement.usage_scope("assistant"):
        assert caller_tier.tier_of_target(base, "auto") == caller_tier.EXTERNAL
        assert caller_tier.tier_of_target(base, "ext-model") == caller_tier.EXTERNAL


def test_server_side_work_uses_the_research_row(peers):
    """目的: 知識・特許などサーバー内の処理が、Add-on ではなく調査の割り当てに従う。評価: 用途の決め方だけを見る。
    対象: addon_runtime.ai._usage_of。根拠: 全部 addon に数えられ、「調査を PC で」と決めても Mac の LLM で動いていた。"""
    from types import SimpleNamespace

    from app.addon_runtime import ai

    scope: dict = {"__name__": "app.patents.service", "ai": ai, "request": SimpleNamespace()}
    exec("def go():\n    return ai._usage_of(request)", scope)  # noqa: S102 - 呼び出し元の module 名だけを変える
    assert scope["go"]() == "research"
    assert ai._usage_of(SimpleNamespace(path_params={"addon_id": "media-forge"})) == "addon:media-forge" and ai._usage_of(SimpleNamespace()) == "addon"  # noqa: SLF001


# ---- 道具・画像・ほかの一覧 ----

def test_chat_tools_work_on_the_pc_model_when_it_says_so(peers):
    """目的: PC のモデルの会話でも、Mac の道具（Web 検索・知識・スキル）を渡す。評価: 申告がある物だけ渡す。
    対象: chat_tools.available・node_router.tools_ready。根拠: ゲートウェイを通る会話は、道具が全部切れていた。"""
    from app.models_mgmt.runtime_provider import provider_for_base_url
    from app.workflows import chat_tools

    peer = peers()
    peer.rows[1]["tools"] = True
    _join(peer)
    base = gateway.base_url()
    assert chat_tools.available(provider_for_base_url(base), base, "pc-main") is True and chat_tools.available(provider_for_base_url(base), base, "pc-small") is False


def test_picture_goes_to_a_machine_that_can_read_it(peers, monkeypatch):
    """目的: 割り当て先のモデルが画像を読めない時、画像つきの依頼はこの機械へ回す。評価: 本文に画像がある時と無い時で行き先を比べる。
    対象: node_router.dispatch・gateway.target_sees_images。根拠: 一式を PC へ向けると、書類の画像の読み取りまで読めないモデルへ行く。"""
    from types import SimpleNamespace

    _here(monkeypatch)
    peer = peers()
    _join(peer)
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-small")

    def ask(content):
        async def go():
            plan = await node_router.plan_with_wake("auto", "chat", False, usage="assistant")
            return await node_router.dispatch(SimpleNamespace(headers={}, state=SimpleNamespace()), {"model": "auto", "messages": [{"role": "user", "content": content}]}, plan, confidential=False)
        return asyncio.run(go())

    assert ask([{"type": "image_url", "image_url": {"url": "data:,"}}]) is None and peer.sent == []
    assert ask("文だけ").status_code == 200 and peer.sent[-1][1]["model"] == "pc-small"


def test_code_and_nexarch_offer_the_pc_models(peers, monkeypatch):
    """目的: コードと Nexarch でも、手元の PC のモデルを選べる（どの機械で動くか分かる・外部と取り違えない）。評価: 一覧と、会話のサーバーの作り直しの判定を見る。
    対象: child_models.choices・commander.models・provider.offered_models・chat_server.stale。根拠: Nexarch の一覧に無く、コードでは「外部」と出ていた。"""
    from app.commander import models as nexarch
    from app.integrations.opencode import chat_server, child_models, provider

    _here(monkeypatch)
    before = provider.offered_models()
    _join(peers())
    assert {c["alias"]: (c["machine"], c["tier"]) for c in child_models.choices()}["pc-main"] == ("推論 PC", "local")
    assert child_models._tier("opencode-go/glm-5.3") == child_models._tier("cloud:openrouter/x") == "external"  # noqa: SLF001
    assert ("pc-main", "pc-main（推論 PC）") in [(m["id"], m["label"]) for m in nexarch._opencode_models("default")[0]]  # noqa: SLF001
    server = chat_server.Server(key="k", port=1, password="", unit="", config="", project="", permission_file="", started_at=0, last_used=0, app_version=chat_server.app_version(), models=before)
    assert chat_server.stale(server) is True
    server.models = provider.offered_models()
    assert chat_server.stale(server) is False and "pc-main (65536)" in server.models


def test_choices_say_which_machine_runs(peers, monkeypatch):
    """目的: 会話のモデルの選択に、どの機械で動くかが出る。評価: 割り当ての前後で、PC のモデル・この機械のモデル・自動の一言を見る。
    対象: model_choice.place_hint。根拠: 全部「ローカル」と出て、PC で動くのか Mac で動くのか分からなかった。"""
    _here(monkeypatch)
    _join(peers())
    listed = _choices()
    assert listed["pc-main"]["hint"] == "推論 PC・外へ出ません・無料" and listed["mac-main"]["hint"] == "ローカル・外へ出ません・無料"
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    listed = _choices()
    assert "推論 PC の pc-main で動きます" in listed["mac-main"]["hint"] and "推論 PC の pc-main で動きます" in listed["auto"]["hint"]
    assert listed["pc-small"]["hint"] == "推論 PC・外へ出ません・無料"


def test_choices_name_the_machine_and_leave_out_what_cannot_run(peers, monkeypatch):
    """目的: 一覧の 1 つずつに、動く機械の名前が付く。選んでも動かない物は選べない。評価: PC の物・この機械の物の machine と、PC が眠っていて
    自動で起こさない設定のときの off・「自動」の有無を見る。対象: model_choice.place_of・build_model_choices。
    根拠: 2026-12-28 利用者「推論 PC で作ったプロジェクトの開発に、Mac の推論の力を当てたい」。どの機械の AI かが名前で分からず、
    動く物が無い間の「自動」は 404 になっていた。"""
    import asyncio

    from app.workflows.router import build_model_choices

    peer = peers()
    _join(peer, power={**AUTO_WAKE, "auto_wake": False})
    whole = asyncio.run(build_model_choices(False))
    assert whole["machine"] == nodes.DEFAULT_SELF_NAME and whole["auto"] == "pc-main"
    listed = _choices()
    assert (listed["auto"]["machine"], listed["pc-main"]["machine"]) == ("推論 PC", "推論 PC") and "off" not in listed["pc-main"]
    _sleep(peer)
    _sleep(peer)
    listed = _choices()
    assert listed["pc-main"].get("off") is True and "自動で起こす設定が切" in listed["pc-main"]["hint"], "理由を添えて、選べなくする"
    assert "auto" not in listed
    _here(monkeypatch)
    listed = _choices()
    assert listed["mac-main"]["machine"] == "" and "off" not in listed["mac-main"] and listed["auto"]["machine"] == ""


# ---- (5) 名指ししたモデルを替えない ----

def test_auto_does_not_claim_a_placement_that_is_not_set(peers):
    """目的: 割り当てをしていないのに「用途の割り当てで動きます」と出さない。評価: この機械に LLM が無く「自動」が PC のモデルになる形で、割り当ての前と後の一言を比べる。
    対象: model_choice.place_hint。根拠: 「自動」の行き先だけを見ていて、利用者がしていない設定のせいに見えた。"""
    from app.integrations.opencode import model_choice

    _join(peers())
    assert model_choice.place_hint("auto", {}) == ""
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    assert model_choice.place_hint("auto", {}) == "用途の割り当てで、推論 PC の pc-main で動きます"


def test_named_pc_model_is_not_replaced(peers, monkeypatch):
    """目的: 会話で選んだ PC のモデルが、用途の割り当てや機械の切り離しで黙って替わらない。評価: 割り当てと違う名前・切にした機械の名前で頼む。
    対象: node_router._plan_placed・gateway.resolve_instance。根拠: 無い名前は、黙ってこの機械の既定のモデルになっていた。"""
    _here(monkeypatch)
    _join(peers())
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    plan = asyncio.run(node_router.plan_with_wake("pc-small", "chat", False, usage="assistant"))
    assert [(c.id, c.model or "pc-small") for c in plan][0] == ("pc", "pc-small")
    assert asyncio.run(node_router.plan_with_wake("mac-main", "chat", False, usage="assistant"))[0].model == "pc-main"     # この機械のモデルは割り当てに従う
    usage_placement.set_placement("assistant", "auto")
    nodes.update("pc", {"enabled": False})
    with pytest.raises(HTTPException) as exc:
        gateway.resolve_internal_target(gateway.base_url(), "pc-small")
    assert "推論 PC" in exc.value.detail and "pc-small" in exc.value.detail


def test_lost_connection_wakes_once_when_nothing_else_is_left(peers, monkeypatch, admin_client):
    """目的: 送り始める前に、相手が眠っていたと分かった時は、起こして 1 回だけ送り直す。評価: 確認の後に止めた機械へ頼む。
    対象: node_router.dispatch。根拠: 確認の間隔（30 秒）の間に眠ると、起こさず 503 になっていた。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    port = peer.port
    peer.close()
    back: list[Peer] = []
    calls = _waker(monkeypatch, lambda: back.append(peers(port)))
    assert _send(admin_client).status_code == 200 and calls == ["pc"] and len(back[0].sent) == 1


# ---- この機械に LLM が無いとき・途中で切れたとき（2 台の通しと、隔離なしの Mac で見つけた物） ----

def test_auto_follows_the_placement_even_without_a_local_model(peers, monkeypatch):
    """目的: この機械に登録したモデルが無くても、「自動」が用途の割り当てに従う。評価: 「自動」が先に別の機械のモデル名へ読み替わる形で、行き先と順番を見る。
    対象: node_router._plan_placed（asked）・gateway.resolve_internal_target。根拠: 読み替えた名前が「名指し」に見えて割り当てを飛び越え、推論 PC ではない機械で動いた。"""
    first, pc = peers(), peers()
    first.rows, first.node_models = [{"id": "first-model", "object": "model"}], []
    _join(first, node_id="first", name="先に登録した機械")
    _join(pc)
    base = gateway.base_url()
    assert gateway.resolve_internal_target(base, "auto") == (base, "first-model")          # 割り当て無し: 今までどおり
    usage_placement.set_placement("assistant", "prefer", "pc", "pc-main")
    with usage_placement.usage_scope("assistant"):
        assert gateway.resolve_internal_target(base, "auto") == (base, "auto")
        assert node_router.destination("auto")[1] == "pc-main" and node_router.destination("first-model")[1] == "first-model"
    settled = gateway.settle_auto("auto")
    plan = asyncio.run(node_router.plan_with_wake(settled, "chat", False, usage="assistant", asked="auto"))
    assert [(c.id, c.model) for c in plan][0] == ("pc", "pc-main") and plan[1].id == "first"         # だめなら、読み替えた先へ


def test_code_turn_uses_the_node_model_the_conversation_uses(peers, monkeypatch):
    """目的: この機械に LLM が無く、ノードのモデルで会話しているコードの回が、そのモデルで動く。評価: 選んだ印（explicit）が無い送り方と、OpenCode の既定の有無で比べる。
    対象: model_choice.conversation_model・resolve_code_model・provider のモデルの一覧。根拠: 既定の「自動」で送り、転送先が無いと 404 で失敗した（1 回だけの実行は通る）。"""
    from app.integrations.opencode import model_choice, provider

    peer = peers()
    peer.rows, peer.node_models = [{"id": "far-model", "object": "model", "ctx": 32768}], []
    nodes.create(name="よその機械", node_id="far", base_url=peer.url, trust="external")
    asyncio.run(nodes.probe(nodes.get("far")))
    base = gateway.base_url()
    assert provider.get_settings()["model"] == "auto"               # 初期値が、もう無いモデルの名前だった
    ask = dict(explicit=False, secret=False, zen_ok=False, llm_ok=True)
    assert model_choice.resolve_code_model("far-model", default="", **ask).ref == "controldeck/far-model"
    assert model_choice.resolve_code_model("far-model", default="controldeck/auto", **ask).ref == "controldeck/far-model"
    assert model_choice.resolve_code_model("far-model", default="controldeck/mac-main", **ask).ref == "controldeck/mac-main"          # 既定を選んであれば、それを使う
    listed = provider._config_payload("t", base, "auto", owner_user_id=None, project_id=None, with_local_models=True)["provider"]["controldeck"]["models"]  # noqa: SLF001
    assert listed["far-model"]["limit"]["context"] == 32768 and "far-model" in " ".join(provider.offered_models())
    # 「自動」は、手元と確かめていない機械へは流れない（名指しか、用途の割り当てでだけ使う）
    assert gateway.settle_auto("auto") == "auto"
    with pytest.raises(HTTPException) as refused:
        gateway.resolve_internal_target(base, "auto")
    assert refused.value.status_code == 404
    usage_placement.set_placement("assistant", "prefer", "far", "far-model")
    with usage_placement.usage_scope("assistant"):
        assert node_router.destination("auto")[1] == "far-model"
    with pytest.raises(HTTPException) as secret:                       # 守る依頼は、割り当てがあっても断る
        asyncio.run(node_router.plan_with_wake("auto", "chat", True, usage="assistant"))
        node_router.plan_sync("far-model", "chat", True)
    assert secret.value.status_code in (403, 503)


def test_interrupted_answer_is_an_error_not_a_finished_one(monkeypatch):
    """目的: 流し始めた後に別の機械が切れたら、「中断」と理由で終わる。評価: 途中までの文の後に中断の印が来る流れを読む。
    対象: runtime_provider._stream_lines・node_router._error_chunk。根拠: 中断の印を読み飛ばし、途中までの返事が「完了」になっていた。"""
    from app.models_mgmt import runtime_provider as rp

    body = b'data: {"choices":[{"index":0,"delta":{"content":"\xe9\x80\x94\xe4\xb8\xad"}}]}\n\n' + node_router._error_chunk("aborted")  # noqa: SLF001
    real = rp.httpx.AsyncClient
    monkeypatch.setattr(rp.httpx, "AsyncClient", lambda **k: real(transport=rp.httpx.MockTransport(lambda r: rp.httpx.Response(200, content=body, headers={"content-type": "text/event-stream"}))))
    got = []

    async def read():
        request = rp.RuntimeChatRequest(base_url="http://127.0.0.1:9/v1", model="pc-main", messages=[{"role": "user", "content": "x"}])
        async for chunk in rp.OpenAICompatibleRuntimeProvider()._stream_lines(request, {"model": "pc-main", "messages": request.messages}, asyncio.Event()):
            got.append(chunk.content)

    with pytest.raises(rp.RuntimeProviderError, match="中断・別の機械との接続が切れました"):
        asyncio.run(read())
    assert got == ["途中"]
