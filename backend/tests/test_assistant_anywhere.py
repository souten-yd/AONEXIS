"""選んだモデルの機械（推論 PC）が使えなくても、AI アシスタントが答えること。起こせるなら起こし、重い仕事は裏で起こして分けること。

目的:
(1) 名指しのモデルの機械が落ちている・切にしてある・起きない・つながらないとき、この機械の既定のモデルで答え、そのことを見出しと来歴で伝える（黙って替えない）
(2) 落ちていると分かっている機械へは、つなぎに行かない（待たせない）
(3) 起こしている間は「この機械で今すぐ答える」で抜けられ、起こす処理は続く
(4) 替えない場面: 設定「断る」・用途の割り当ての「待つ」「断る」・名乗らない外からの API（既定）・ほかの機械から回ってきた依頼・この機械のモデルに収まらない・画像を読めない
(5) 「自動」の会話は起こさない。人が頼んだ重い仕事で、この機械では足りないときだけ、眠っている機械を裏で起こし、起きたら読み込んでいないモデルも使う。
    背景の仕事・人が始めていないワークフロー・起こすのに失敗した直後・ゲーム中の機械では起こさない
根拠: 2027-01-01 利用者「推論 PC が落ちていても AI アシスタントが使えるようにして。推論 PC が起きている場合や起こせる場合には起こして分散処理させたい」。
  直す前は、(1) が 503・409 で終わり、(5) は起きている機械の読み込み済みのモデルにしか分けなかった（この試験を直す前のコードで流して確かめた）。
対象: feature:ai-gateway, api:POST /api/v1/llm/v1/chat/completions, api:POST /api/v1/chat/answer-here, api:PUT /api/v1/placement/{kind},
  file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/auto_spread.py, file:backend/app/models_mgmt/gateway.py,
  file:backend/app/models_mgmt/model_wait.py, file:backend/app/workflows/chat_persist.py, file:backend/app/placement/store.py
評価: 模擬の推論 PC（本物の HTTP）を止める・起こす。この機械の LLM は、受け入れの入口（llm_admission.admit）で「ここまで来た」と分かる作り物にして、行き先と見出しを見る。
  本物の 2 台での通しは ~/ControlDeck/lend-test/real-anywhere.py。
"""
from __future__ import annotations

import asyncio
import time
import types

import pytest
from fastapi import HTTPException

from app.models_mgmt import auto_spread, gateway, llm_admission, model_wait, node_only, node_router, node_wake, nodes, runtime_provider, usage_placement, vram_gate
from app.placement import store
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture（登録と状態の片付け）
from tests.test_pc_llm_from_mac import AUTO_WAKE, _here, _join, _send, _sleep, _waker, no_local_models, peers  # noqa: F401 - fixture

CHAT = {"X-Control-Deck-Client": "assistant"}          # AI アシスタントの会話の名乗り
HERE = 418                                             # この機械の LLM の入口まで来た印（作り物）


@pytest.fixture()
def mac(monkeypatch):
    """この機械に LLM（mac-main）がある形。入口まで来たら、状態 418 と、頼まれたモデルの名前を返す。"""
    _here(monkeypatch, ctx=8192)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)          # 模擬の推論 PC は loopback にいるが、別の機械として扱う

    async def admit(alias, *_a, **_k):
        raise HTTPException(status_code=HERE, detail=alias)

    monkeypatch.setattr(llm_admission, "admit", admit)
    auto_spread.reset()
    node_router.reset()
    yield
    auto_spread.reset()
    if (store.data_dir() / "placement.json").exists():
        store.put("llm", store.Setting())


def _stood(response) -> tuple[int, str, str]:
    return response.status_code, str(response.json().get("detail")), response.headers.get(node_router.STAND_IN_HEADER, "")


# ---- (1)(2) 使えない機械のモデルを名指しした会話 ----

def test_a_chat_naming_a_down_machine_is_answered_here(mac, peers, admin_client):
    """評価: 起こせない推論 PC を止めて会話を送ると、この機械の mac-main の入口へ来て、見出しが「pc;down」。つなぎに行かず、すぐ決まる。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    before, started = len(peer.sent), time.monotonic()
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down")
    assert len(peer.sent) == before and time.monotonic() - started < 3
    assert node_router.decisions()[-1]["stand_in"] == "mac-main"
    assert "推論 PC が使えないので" in node_router.stand_in_note("pc", "down", "mac-main") and "mac-main" in node_router.stand_in_note("pc", "down", "mac-main")


def test_a_machine_turned_off_in_the_settings_is_also_answered_here(mac, peers, admin_client):
    """評価: 切にしてある機械のモデル（直す前は 409「切にしてある機械の物です」）も、この機械で答える。"""
    _join(peers())
    nodes.update("pc", {"enabled": False})
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down")


def test_a_machine_that_dies_before_the_first_byte_is_answered_here(mac, peers, admin_client):
    """評価: 起きていると思っていた機械が、送ってみたらつながらない（健康確認の合間に落ちた）ときも、この機械で答える。次の依頼は、つなぎに行かない。"""
    peer = peers()
    _join(peer)
    peer.close()
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down")
    assert not nodes.is_available(nodes.get("pc"))


def test_a_gaming_machine_says_so(mac, peers, admin_client):
    """評価: ゲーム中の機械は使わず、理由が「gaming」になる。"""
    _join(peers())
    nodes.report_busy(nodes.get("pc"), "gaming")
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;gaming")
    assert "ゲーム中" in node_router.stand_in_note("pc", "gaming", "mac-main")


@pytest.mark.parametrize("stream", [False, True])
def test_a_model_that_fails_to_start_is_not_called_a_down_machine(mac, peers, admin_client, stream):
    """目的: 推論 PC は起きていて、選んだモデルの起動だけが失敗したとき、「機械が使えない」と書かない。
    評価: 503 を返す機械の代わりにこの機械が答え、理由が「model」になる（続けて送って、外している間に当たった依頼も）。切にした機械は「down」。対象: node_router.stand_in・stand_in_note。
    根拠: 2027-01-01、起きている推論 PC を「使えない」と出し、原因がモデルの側だと分からなかった。"""
    peer = peers()
    _join(peer)
    peer.status = 503
    for _ in range(2):                                    # 2 回目は、外している間なので推論 PC へは送らない
        assert _stood(_send(admin_client, CHAT, stream=stream)) == (HERE, "mac-main", "pc;model") and len(peer.sent) >= 1
    assert node_router.stand_in_note("pc", "model", "mac-main") == f"推論 PC で選んだモデルを使えなかったので、{nodes.self_name()}の mac-main で答えました"
    nodes.update("pc", {"enabled": False})                # 断られた後に切にした機械は「選んだモデルを使えなかった」ではない（頼んでいない）
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down")


def test_the_next_turn_tries_the_chosen_model_first(mac, peers, admin_client):
    """評価: 機械が戻ったら、同じ名指しの次の依頼は、また推論 PC が答える（会話の選択を書き換えない）。"""
    peer = peers()
    _join(peer)
    port = peer.port
    _sleep(peer)
    assert _send(admin_client, CHAT).status_code == HERE
    back = peers(port)
    asyncio.run(nodes.probe(nodes.get("pc")))
    answered = _send(admin_client, CHAT)
    assert answered.status_code == 200 and back.sent[-1][1]["model"] == "pc-main" and node_router.STAND_IN_HEADER not in answered.headers


# ---- この機械も載せられないとき: 起きている手元の別の機械 ----

GIB = vram_gate.GIB


def _game(peers):
    """起きている 3 台目（ゲーム PC）。モデルは game-main（読み込み済み）だけ。"""
    game = peers()
    game.rows = [{"id": "game-main", "object": "model", "owned_by": "control-deck", "runtime": "llama.cpp", "vision": False, "loaded": True, "ctx": 65536}]
    game.node_models = None
    _join(game, node_id="game", name="ゲーム PC")
    return game


@pytest.fixture()
def tight(monkeypatch):
    """この機械のモデルは、メモリーが足りず今は載らない（空き 10.9 GiB・必要 15.5 GiB。2027-01-01 の実機の値）。"""
    monkeypatch.setattr(vram_gate, "shortfall", lambda instance: vram_gate.Room(False, free=int(10.9 * GIB), need=int(15.5 * GIB)))


def test_when_this_machine_has_no_memory_another_awake_machine_answers(mac, tight, peers, admin_client):
    """評価: 推論 PC が落ちていて、この機械のモデルもメモリー不足で載らないと分かっているとき、待たずに、起きているゲーム PC の読み込み済みのモデルが答える。
    返事と見出しで、だれの代わりにだれが答えたかが分かる。空きが足りるときは、今までどおりこの機械（別の機械へは送らない）。"""
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    started = time.monotonic()
    answer = _send(admin_client, CHAT)
    assert answer.status_code == 200 and answer.json()["choices"][0]["message"]["content"] == "from game-main", answer.text
    assert answer.headers[node_router.STAND_IN_HEADER] == "pc;down" and answer.headers[runtime_provider.ANSWERED_BY] == "game"
    assert time.monotonic() - started < 3 and game.sent[-1][1]["model"] == "game-main"
    assert node_router.decisions()[-2]["stand_in"] == "game-main" and "4.6 GiB" in node_router.decisions()[-2]["reason"]
    assert node_router.stand_in_note("pc", "down", "game-main", "ゲーム PC") == "推論 PC が使えないので、ゲーム PC の game-main で答えました"


def test_with_enough_memory_this_machine_still_answers_first(mac, peers, admin_client, monkeypatch):
    """評価: 空きが足りる（または、もう載っている）なら、順番どおりこの機械が答え、起きている別の機械へは送らない。"""
    monkeypatch.setattr(vram_gate, "shortfall", lambda instance: None)
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and not game.sent


def test_a_gaming_or_dead_machine_is_not_used_and_this_machine_waits_as_before(mac, tight, peers, admin_client):
    """評価: 別の機械がゲーム中なら送らない。送ってみたらつながらない機械は飛ばす。回す先が無くなったら、今までどおりこの機械の入口（空きを待つ道）へ来る。
    「1 台で動かす」の設定のときも、別の機械へは回さない。"""
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    nodes.state("game").busy = True
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and not game.sent
    nodes.state("game").busy = False
    store.put("llm", store.Setting(spread="one"))
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and not game.sent
    store.put("llm", store.Setting())
    game.close()                                    # 健康確認の合間に落ちた
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down")


def test_when_nothing_can_answer_the_reason_names_each_machine(mac, tight, peers, admin_client, monkeypatch):
    """評価: 推論 PC は応答なし・ゲーム PC はゲーム中・この機械は空きを待ち切れなかったとき、失敗の文に、どの機械がなぜ使えないかと、
    この機械にあと何 GiB 要るかが入る。"""
    async def admit(alias, *_a, **_k):
        raise HTTPException(status_code=503, detail="メモリーが足りません（空き 10.9 GiB・必要 15.5 GiB）")

    monkeypatch.setattr(llm_admission, "admit", admit)
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    nodes.state("game").busy = True
    answer = _send(admin_client, CHAT)
    detail = answer.json()["detail"]
    assert answer.status_code == 503 and not game.sent
    assert "推論 PC（応答がありません）" in detail and "ゲーム PC（ゲーム中）" in detail and "mac-main は、メモリーがあと約 4.6 GiB 足りません" in detail, detail
    assert detail.count("。") <= 2


def test_a_chat_too_long_for_this_machine_goes_to_a_machine_that_fits(mac, peers, admin_client):
    """評価: この機械のモデル（窓 8192）に収まらない会話も、収まる窓を持つ起きている別の機械があれば、そこが答える（無ければ、今までどおり理由を出して断る）。"""
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    answer = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **CHAT},
                               json={"model": "pc-main", "messages": [{"role": "user", "content": "長い文。" * 6000}]})
    assert answer.status_code == 200 and answer.json()["choices"][0]["message"]["content"] == "from game-main", answer.text


# ---- (4) 替えない場面 ----

def test_who_is_not_switched(mac, peers, admin_client):
    """評価: 名乗らない API は既定で 503 のまま、設定 here_api で替える。設定「断る」・割り当ての「待つ」・回ってきた依頼は替えない。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    assert _send(admin_client).status_code == 503                                        # 外からの OpenAI 互換の口（名乗りなし）
    store.put("llm", store.Setting(unavailable="here_api"))
    assert _stood(_send(admin_client)) == (HERE, "mac-main", "pc;down")
    store.put("llm", store.Setting(unavailable="refuse"))
    assert _send(admin_client, CHAT).status_code == 503
    store.put("llm", store.Setting())
    usage_placement.set_chain("assistant", [{"node": "pc", "model": "pc-main", "when": []}], "wait")
    assert _send(admin_client, CHAT).status_code == 503 and not node_router.stands_in("assistant") and node_router.stands_in("research") is False
    usage_placement.set_chain("assistant", [], "auto")
    assert _send(admin_client, {**CHAT, "X-Control-Deck-Relay": "1"}).status_code == 404      # ほかの機械から回ってきた依頼は、頼まれたモデルだけ


def test_a_request_that_does_not_fit_here_is_refused_with_the_reason(mac, peers, admin_client):
    """評価: この機械のモデル（窓 8192）に収まらない会話・画像を読めないモデルへは替えず、理由と次に出来ることを返す。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]

    def send(content):
        return admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **CHAT},
                                 json={"model": "pc-main", "messages": [{"role": "user", "content": content}]})

    long = send("あ" * 40000)
    assert long.status_code == 503 and "長すぎます" in long.text and "新しい会話" in long.text and node_router.STAND_IN_HEADER not in long.headers
    gateway_sees = gateway.instance_sees_images
    try:
        gateway.instance_sees_images = lambda instance: False
        picture = send([{"type": "text", "text": "これは何"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}])
    finally:
        gateway.instance_sees_images = gateway_sees
    assert picture.status_code == 503 and "画像を読めません" in picture.text


def test_a_protected_request_stays_in_hand(mac, peers, admin_client, monkeypatch):
    """評価: 守る資料の印の付いた依頼も、この機械で答える（手元）。この機械にモデルが無ければ、クラウドへ逃がさず 503 のまま。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    assert _stood(_send(admin_client, {**CHAT, "X-Control-Deck-Confidential": "1"})) == (HERE, "mac-main", "pc;down")
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])
    refused = _send(admin_client, {**CHAT, "X-Control-Deck-Confidential": "1"})
    assert refused.status_code == 503 and "クラウドへは回しません" in refused.text


# ---- (3) 起こす・待たずに答える ----

def test_a_sleeping_machine_is_woken_and_a_failed_wake_is_answered_here(mac, peers, admin_client, monkeypatch):
    """評価: 「寝ていたら自動で起こす」が入なら起こして推論 PC が答える。起きなければ、この機械で答える。背景の依頼では起こさず、代わりにもしない（次の回に回す）。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    port = peer.port
    _sleep(peer)
    calls = _waker(monkeypatch, None)
    quiet = _stood(_send(admin_client, {**CHAT, "X-LLM-Priority": "background"}))          # 背景の仕事は起こさず、代わりにもしない（次の回に回す）
    assert quiet[0] == 503 and "次の回に回します" in quiet[1] and calls == []
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and calls == ["pc"]
    calls = _waker(monkeypatch, lambda: peers(port))
    assert _send(admin_client, CHAT).status_code == 200 and calls == ["pc"]


def test_answer_here_leaves_the_wait_and_the_wake_goes_on(mac, peers, admin_client, monkeypatch):
    """評価: 起こしている途中で POST /chat/answer-here を押すと、待っている依頼がこの機械で答え（理由 skipped）、起こす処理は取り消されない。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    state = {"started": 0, "finished": 0}

    async def wake(node, **_):
        state["started"] += 1
        await asyncio.shield(asyncio.sleep(0.6))            # 本物と同じく、待つ側が抜けても続く
        state["finished"] += 1
        return {"ok": False, "error": "起きません", "waited_s": 0.6}

    monkeypatch.setattr(node_wake, "wake", wake)
    # 押せるのは、自分の会話の、いま作っている返事だけ。返事の id が無い・他人の物・作り終えた物では何も抜けない
    press = lambda **body: admin_client.post("/api/v1/chat/answer-here", headers=CSRF_HEADERS, json={"node": "pc", **body}).status_code  # noqa: E731
    assert (press(), press(message="no-such-reply")) == (422, 404)

    async def play():
        request = types.SimpleNamespace(headers={"x-control-deck-client": "assistant"}, state=types.SimpleNamespace())
        assert node_router.will_stand(request, "pc-main", "assistant")
        node_router.expect_stand(True, "t0")
        pressed: list[int] = []
        asyncio.get_running_loop().call_later(0.1, lambda: pressed.extend([node_router.answer_here("pc", ""), node_router.answer_here("pc", "t0"), node_router.answer_here("pc", "t0")]))
        with pytest.raises(HTTPException):
            await node_router.plan_with_wake("pc-main", "chat", False, usage="assistant")       # ゲートウェイと同じく、依頼の task の中で待つ
        assert pressed == [0, 1, 0]          # 回の分からない押下では、何も抜けない
        instance, others = node_router.stand_in(request, {"messages": []}, asked="pc-main")
        assert not others
        return instance["alias"], request.state.stood_in, state["finished"]

    started = time.monotonic()
    assert asyncio.run(play()) == ("mac-main", "pc;skipped", 0) and time.monotonic() - started < 0.5 and state["started"] == 1
    assert "待たずに" in node_router.stand_in_note("pc", "skipped", "mac-main")


def test_the_wait_line_offers_the_button_only_when_it_can_be_answered_here(mac, peers, monkeypatch):
    """評価: 起こしている間の段に、残りの目安と、待っている機械の id（画面のボタン用）が付く。この機械で答えない決まりなら付かない。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    nodes.remember("pc", "wake_seconds", 40)
    _sleep(peer)
    monkeypatch.setattr(node_wake, "is_waking", lambda node_id: node_id == "pc")
    monkeypatch.setitem(node_wake._started, "pc", time.monotonic() - 12)  # noqa: SLF001

    async def line():
        usage_placement.assume("assistant")
        return await model_wait.current(gateway.base_url(), "pc-main")

    state = asyncio.run(line())
    assert state == {"phase": "loading", "detail": "推論 PC を起こしています（あと約 30 秒）", "waking": "pc"}
    store.put("llm", store.Setting(unavailable="refuse"))
    assert "waking" not in asyncio.run(line())


# ---- 来歴 ----

def test_the_answer_carries_the_note(mac, peers):
    """評価: 見出し（すぐ答えたとき）と注釈の行（待たせた後）のどちらからも、代わりに答えた印が来歴の 1 行になる。別の機械が答えた回には付かない。"""
    from app.workflows import chat_persist

    _join(peers())
    request = runtime_provider.RuntimeChatRequest(base_url=gateway.base_url(), model="pc-main", messages=[])
    response = types.SimpleNamespace(headers={node_router.STAND_IN_HEADER: "pc;down"})
    runtime_provider._note_answer(request, response)  # noqa: SLF001
    request.answered_model = "mac-main"
    answered = chat_persist._answered(request, "pc-main")  # noqa: SLF001
    assert answered["away"] is False and answered["note"] == f"推論 PC が使えないので、{nodes.self_name()}の mac-main で答えました"
    request.answered_by, request.answered_model = "game", "game-main"          # この機械も載せられず、起きている別の機械が答えた回: 実際に答えた機械とモデルの名前
    nodes.create(name="ゲーム PC", base_url="http://127.0.0.1:9/v1", api_key="k", trust="home_lan", trust_ack=True, node_id="game")
    answered = chat_persist._answered(request, "pc-main")  # noqa: SLF001
    assert answered["away"] is True and answered["machine"] == "ゲーム PC" and answered["note"] == "推論 PC が使えないので、ゲーム PC の game-main で答えました"
    request.answered_by, request.stood_in = "pc", ""
    assert "note" not in chat_persist._answered(request, "pc-main")  # noqa: SLF001


def test_a_held_answer_tells_who_answered_in_a_comment_line(monkeypatch):
    """評価: 頭を先に返した（待たせた）答えは、答えた機械と代わりに答えた印を、流れの注釈の行で伝える。
    根拠: 起こすのを待つと 45 秒を超え、見出しはもう返した後になる（直す前は、別の機械が答えても「この機械」と記録していた）。"""
    from fastapi.responses import StreamingResponse

    from tests.test_gateway_hold import _Request

    async def gate(*_a, **_k):
        return None

    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(gateway, "_gate", gate)
    monkeypatch.setattr(gateway, "HOLD_AFTER_SEC", 0.0)
    monkeypatch.setattr(gateway, "HOLD_EVERY_SEC", 0.02)

    async def inner(request):
        await asyncio.sleep(0.05)
        request.state.stood_in = "pc;down"

        async def rows():
            yield b'data: {"x": 1}\n\n'
        return StreamingResponse(rows())

    monkeypatch.setattr(gateway, "_gateway_chat", inner)
    request = _Request()
    request.state = types.SimpleNamespace()
    body = asyncio.run(_read_all(request))
    assert b": answered - pc;down\n\n" in body and body.endswith(b'data: {"x": 1}\n\n')


async def _read_all(request):
    from tests.test_gateway_hold import _read

    return await _read(await gateway.gateway_chat(request))


# ---- (5) 自動で分ける ----

@pytest.fixture()
def busy_mac(mac, monkeypatch, peers):
    """この機械の枠が埋まっていて、推論 PC（自動で起こす設定）は眠っている。起こしを始めたら started に残る。"""
    free = {"loaded": True, "free": 0}
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: node_router.Candidate(
        nodes.LOCAL_ID, None, free["loaded"], free["free"], 0.0, False, 0.0, True))
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    port = peer.port
    _sleep(peer)
    started: list[str] = []
    monkeypatch.setattr(node_wake, "start", lambda node, **_: started.append(node["id"]))
    return free, started, lambda: peers(port)


def _reach(usage, background=False, text="調べて"):
    payload = {"model": "auto", "messages": [{"role": "user", "content": text}]}

    async def go():
        node_router.mark_background(types.SimpleNamespace(headers={"x-llm-priority": "background"} if background else {}), usage)
        plan = await auto_spread.reach(payload, None, asked="auto", usage=usage)
        return [c.id for c in plan] if plan else ["local"]

    return asyncio.run(go())


def test_heavy_work_wakes_a_sleeping_machine_in_the_background(busy_mac):
    """評価: 調査の依頼で、この機械が埋まっていると、眠っている推論 PC を起こし始め、依頼そのものは待たずにこの機械で進む。"""
    _free, started, _revive = busy_mac
    assert _reach("research") == ["local"] and started == ["pc"]
    assert auto_spread.crowded("auto", "research")                      # アプリの中の生成も、起こす入口（ゲートウェイ）を通る


def test_chat_and_background_work_do_not_wake(busy_mac, monkeypatch):
    """評価: 会話・背景の印・人が始めていないワークフロー・起こすのに失敗した直後・この機械が空いているとき、は起こさない。"""
    free, started, _revive = busy_mac
    assert _reach("assistant") == ["local"] and _reach("research", background=True) == ["local"] and _reach("news") == ["local"]

    async def scheduled():
        token = node_router.unattended()
        try:
            assert gateway.client_headers(gateway.base_url(), "workflows")["x-llm-priority"] == "background"
            return await auto_spread.reach({"model": "auto", "messages": []}, None, asked="auto", usage="workflow")
        finally:
            token.var.reset(token)

    assert asyncio.run(scheduled()) is None and "x-llm-priority" not in gateway.client_headers(gateway.base_url(), "workflows")
    monkeypatch.setattr(node_wake, "backing_off", lambda node_id: True)
    assert _reach("research") == ["local"]
    monkeypatch.setattr(node_wake, "backing_off", lambda node_id: False)
    auto_spread.reset()                                                  # 上で数えた「行き先を決めたばかりの依頼」を忘れる
    free["free"] = 1
    assert _reach("research") == ["local"] and started == []
    store.put("llm", store.Setting(spread="one"))                        # 「1 台で」なら分けない・起こさない
    free["free"] = 0
    assert _reach("research") == ["local"] and started == []


def test_unattended_triggers_are_the_ones_nobody_started_by_hand():
    """評価: 予約・出来事・仕組みが始めた実行だけが「人が待っていない」。手で始めた実行・試し・やり直し・webhook（外の相手が待つことがある）は入らない。"""
    from app.workflows import engine

    assert {"schedule", "event", "system"} == set(engine.UNATTENDED_TRIGGERS)
    # webhook は、呼んだ人・外の相手が答えを待つことがあるので、予約と分けて、起こしてよい側に置く
    assert not {"manual", "test", "runner", "chat-gen", "retry", "resume", "node_test", "webhook"} & set(engine.UNATTENDED_TRIGGERS)


def test_a_woken_machine_is_used_even_before_its_model_is_loaded(busy_mac):
    """評価: 起きた推論 PC の、まだ読み込んでいないモデル（pc-small 以外は窓が足りる）へ、重い仕事だけが回る。会話は今までどおり回らない。"""
    _free, _started, revive = busy_mac
    revive()
    asyncio.run(nodes.probe(nodes.get("pc")))
    nodes.state("pc").loaded = type(nodes.state("pc").loaded)()          # 起きたばかりで、まだ何も読み込んでいない
    assert not any(nodes.has_loaded(nodes.get("pc"), m) for m in nodes.get("pc")["models"])
    assert _reach("assistant") == ["local"]
    assert _reach("research") == ["pc", "local"]


# ---- 設定 ----

def test_the_setting_is_one_value_and_survives_other_changes(mac, admin_client):
    """評価: 設定 › まかせ方 › くわしく › 仕事の配り方の AI の行に「選んだ機械が使えないとき」が出て、変えられ、「混んだら分けるか」を変えても消えない。"""
    def llm():
        return next(k for k in admin_client.get("/api/v1/placement").json()["kinds"] if k["kind"] == "llm")

    def written() -> int:            # 監査の記録。同じ DB の別の試験の分が混ざるので、増えた数で見る
        from app.database import SessionLocal
        from app.models import AuditLog

        with SessionLocal() as db:
            return db.query(AuditLog).filter(AuditLog.action == "placement.change", AuditLog.resource_id == "llm").count()

    before = written()
    assert llm()["setting"]["unavailable"] == "here" and llm()["unavailables"] == ["here", "here_api", "refuse"]
    changed = admin_client.put("/api/v1/placement/llm", headers=CSRF_HEADERS, json={"mode": "auto", "spread": "auto", "unavailable": "refuse"})
    assert changed.status_code == 200 and llm()["setting"]["unavailable"] == "refuse" and not node_router.stands_in("assistant")
    admin_client.put("/api/v1/placement/llm", headers=CSRF_HEADERS, json={"mode": "auto", "spread": "one", "unavailable": "refuse"})
    assert store.get("llm") == store.Setting(spread="one", unavailable="refuse")
    assert admin_client.put("/api/v1/placement/llm", headers=CSRF_HEADERS, json={"mode": "auto", "unavailable": "sometimes"}).status_code == 422
    assert written() == before + 2


# ---- 別の組の評価（2027-01-01）で見つかった穴 ----

def test_old_screen_put_keeps_refuse(mac, admin_client):
    """前の版の画面（unavailable を送らない）が「混んだら分けるか」を変えても、「断る」が「この機械で答える」に戻らないこと。"""
    assert admin_client.put("/api/v1/placement/llm", headers=CSRF_HEADERS, json={"mode": "auto", "spread": "auto", "unavailable": "refuse"}).status_code == 200
    assert admin_client.put("/api/v1/placement/llm", headers=CSRF_HEADERS, json={"mode": "auto", "spread": "one"}).status_code == 200
    assert store.get("llm").unavailable == "refuse"
    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:      # 監査の記録を数える別の試験（test_placement）へ、この試験の行を残さない
        db.query(AuditLog).filter(AuditLog.action == "placement.change", AuditLog.resource_id == "llm").delete()
        db.commit()


def _slow_wake(monkeypatch, seconds=3.0):
    state = {"waits": 0}

    async def wake(node, **_):
        state["waits"] += 1
        await asyncio.shield(asyncio.sleep(seconds))
        return {"ok": False, "error": "起きません", "waited_s": seconds}

    monkeypatch.setattr(node_wake, "wake", wake)
    return state


def test_one_press_is_enough_with_a_placement_chain(mac, peers, monkeypatch):
    """用途の割り当て（会話 → 推論 PC、最後は自動）があるとき、「今すぐ答える」1 回で抜けること。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    usage_placement.set_chain("assistant", [{"node": "pc", "model": "pc-main", "when": []}], "auto")
    state = _slow_wake(monkeypatch)

    async def play():
        node_router.expect_stand(True, "t1")
        asyncio.get_running_loop().call_later(0.1, lambda: node_router.answer_here("pc", "t1"))
        started = time.monotonic()
        try:
            await asyncio.wait_for(node_router.plan_with_wake("pc-main", "chat", False, usage="assistant"), 1.5)
        except HTTPException:
            return "left", time.monotonic() - started
        except asyncio.TimeoutError:
            return "still waiting", time.monotonic() - started
        return "planned", time.monotonic() - started

    try:
        result = asyncio.run(play())
    finally:
        usage_placement.set_chain("assistant", [], "auto")
    assert (result[0], state["waits"]) == ("left", 1), (result, state)


def test_setting_error_409_is_not_answered_as_machine_down(mac, peers, admin_client):
    """推論 PC は起きていて使える。設定の食い違い（この PC では動かさないモデル × 用途の割り当て「この PC」）の 409 を、「推論 PC が使えない」として替えないこと。"""
    peer = peers()
    _join(peer)
    node_only.set_flag("pc-main", True)
    usage_placement.set_chain("assistant", [], "local")
    try:
        assert nodes.is_available(nodes.get("pc"))
        got = _stood(_send(admin_client, CHAT))
    finally:
        usage_placement.set_chain("assistant", [], "auto")
        node_only.set_flag("pc-main", False)
    assert got[0] == 409, got


def test_background_named_request_stands_in(mac, peers, admin_client):
    """背景の仕事（X-LLM-Priority: background）が推論 PC のモデルを名指しし、PC が寝ているとき: この機械のモデルを起こして答えるか（記録）。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    got = _stood(_send(admin_client, {"X-Control-Deck-Client": "noesis", "X-LLM-Priority": "background"}))
    assert got[0] == 503 and "次の回に回します" in got[1] and not got[2], got


def test_heavy_wake_ignores_game_machine_flag(mac, peers, monkeypatch):
    """ゲームをする機械（node.games を名乗る）が眠っていて auto_wake が入のとき、重い仕事で裏から起こす候補に入るか（記録）。"""
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: node_router.Candidate(nodes.LOCAL_ID, None, True, 0, 0.0, False, 0.0, True))
    peer = peers()
    _join(peer, power=AUTO_WAKE, node_id="game", name="ゲーム PC")
    _sleep(peer, "game")
    nodes.remember("game", "games", True)
    found = auto_spread._asleep({"model": "auto", "messages": []}, "opencode")  # noqa: SLF001
    assert found is None, f"起こす候補: {found and found[0]['id']}"


def test_count_presses_with_a_placement_chain(mac, peers, monkeypatch):
    """用途の割り当てがあるとき、抜けるまでに何回押す必要があるか（記録）。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    usage_placement.set_chain("assistant", [{"node": "pc", "model": "pc-main", "when": []}], "auto")
    state = _slow_wake(monkeypatch, 5.0)
    presses = []

    async def play():
        node_router.expect_stand(True, "t2")

        async def press():
            while True:
                await asyncio.sleep(0.1)
                if node_router.answer_here("pc", "t2"):
                    presses.append(1)

        presser = asyncio.create_task(press())
        try:
            with pytest.raises(HTTPException):
                await asyncio.wait_for(node_router.plan_with_wake("pc-main", "chat", False, usage="assistant"), 4)
        finally:
            presser.cancel()

    try:
        asyncio.run(play())
    finally:
        usage_placement.set_chain("assistant", [], "auto")
    assert (len(presses), state["waits"]) == (1, 1), (len(presses), state["waits"])


def test_cut_midway_is_not_called_gaming(mac, peers, admin_client):
    """返事の途中で切れた（report_busy "aborted"。使えるときだけの機械）直後の送り直し: 理由を「ゲーム中」と言わないこと。"""
    _join(peers())
    nodes.report_busy(nodes.get("pc"), "aborted")
    got = _stood(_send(admin_client, CHAT))
    assert got == (HERE, "mac-main", "pc;down"), (got, nodes.state("pc").busy_reason)


def test_wait_line_while_this_machine_stands_in(mac, peers):
    """起こせない推論 PC が落ちていて、この機械が代わりに答える間（読み込み・プリフィル）の待ちの行に「推論 PC を起こしています」と出ないこと。"""
    from app.models_mgmt import model_wait

    peer = peers()
    _join(peer)                      # 起こす手段なし
    _sleep(peer)

    async def line():
        usage_placement.assume("assistant")
        return await model_wait.current(gateway.base_url(), "pc-main")

    state = asyncio.run(line())
    assert not (state and "起こしています" in state.get("detail", "")), state


def test_one_press_releases_only_the_pressed_turn(mac, peers, monkeypatch):
    """評価: 同じ機械を 2 つの会話が待っているとき、押した回（返事の id）の待ちだけが抜け、もう一方は待ち続ける。押した回の次の依頼（道具の往復）も待たない。"""
    peer = peers()
    _join(peer, power=AUTO_WAKE)
    _sleep(peer)
    state = _slow_wake(monkeypatch, 1.0)

    async def one(turn):
        node_router.expect_stand(True, turn)
        started = time.monotonic()
        with pytest.raises(HTTPException):
            await node_router.plan_with_wake("pc-main", "chat", False, usage="assistant")
        return time.monotonic() - started

    async def play():
        a, b = asyncio.create_task(one("turn-a")), asyncio.create_task(one("turn-b"))
        await asyncio.sleep(0.2)
        released = node_router.answer_here("pc", "turn-a"), node_router.answer_here("pc", "turn-x")
        first, second = await a, await b
        return released, first, second, await one("turn-a")

    released, a, b, again = asyncio.run(play())
    assert released == (1, 0) and a < 0.6 and b >= 0.9 and again < 0.3, (released, a, b, again)
    assert state["waits"] == 2


def _turn(turn: str) -> dict:
    """AONEXIS の中の依頼が付ける、回の印の見出し（署名つき）。"""
    node_router.mark_turn(turn)
    try:
        return node_router.turn_header()
    finally:
        node_router.mark_turn("")


def test_a_stand_in_during_tool_rounds_or_research_stays_in_the_record(mac, tight, peers, admin_client, monkeypatch):
    """評価: 回の印を付けた内部の依頼を代わりが答えると、その回の記録から来歴の 1 行を引ける（道具の往復の途中の 1 回だけ・Deep Research でも残せる）。
    記録は、実際に答えた機械とモデル（別の機械が答えたなら、その名前）。外の呼び手が見出しに他人の返事の id を書いても、その返事には付かない。
    印の無い OpenCode の依頼は、どの会話の物か分からないので、どこにも付かない。"""
    peer = peers()
    _join(peer)
    _sleep(peer)
    assert _stood(_send(admin_client, {**CHAT, **_turn("m1")}))[0] == HERE and node_router.stood("m1") is None      # 受け入れで失敗した回は「答えました」と書かない

    async def admit(alias, *_a, **_k):                    # 受け入れを通って、その先（KV の空き待ち）で 418 を返す作り物
        async def release():
            return None
        return types.SimpleNamespace(adapter=None, lease_id="", renew=None, ticket=None, swapped=False, release=release)

    async def stop(alias, port, payload):
        raise HTTPException(status_code=HERE, detail=alias)

    monkeypatch.setattr(llm_admission, "admit", admit)
    monkeypatch.setattr(gateway, "_admit", stop)
    assert _stood(_send(admin_client, {**CHAT, **_turn("m1")}))[0] == HERE
    found = node_router.stood("m1")
    assert found["note"] == f"推論 PC が使えないので、{nodes.self_name()}の mac-main で答えました" and found["model"] == "mac-main" and found["away"] is False
    assert _stood(_send(admin_client, {**CHAT, node_router.TURN_HEADER: "victim"}))[0] == HERE             # 署名の無い見出し
    assert _stood(_send(admin_client, {**CHAT, node_router.TURN_HEADER: _turn("m1")[node_router.TURN_HEADER].replace("m1.", "victim.")}))[0] == HERE
    assert _stood(_send(admin_client, {"X-Control-Deck-Client": "opencode"}))[0] == HERE
    assert node_router.stood("victim") is None and node_router.stood("") is None and len(node_router._stood) == 1  # noqa: SLF001
    game = _game(peers)                                           # この機械はメモリー不足: 起きているゲーム PC が答えた回
    assert _send(admin_client, {**CHAT, **_turn("m2")}).status_code == 200 and game.sent
    assert node_router.stood("m2") == {"machine": "ゲーム PC", "model": "game-main", "away": True, "auto": False,
                                       "note": "推論 PC が使えないので、ゲーム PC の game-main で答えました"}


def test_a_protected_request_never_goes_to_a_machine_that_was_not_chosen(mac, tight, peers, admin_client, monkeypatch):
    """評価: 守る資料の印の依頼は、選んだ機械とこの機械まで。この機械がメモリー不足でも、起きているゲーム PC へは回さず、この機械の入口（空きを待つ道）へ来る。
    この機械では答えられない（会話が長すぎる）ときも回さず、理由を返す。"""
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    secret = {**CHAT, "X-Control-Deck-Confidential": "1"}
    assert _stood(_send(admin_client, secret)) == (HERE, "mac-main", "pc;down") and not game.sent
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    long = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **secret},
                             json={"model": "pc-main", "messages": [{"role": "user", "content": "長い文。" * 6000}]})
    assert long.status_code == 503 and "選んでいない機械へは回しません" in long.json()["detail"] and not game.sent, long.text


def test_an_unloaded_model_elsewhere_is_loaded_only_when_there_is_no_other_way(mac, tight, peers, admin_client):
    """評価: この機械が空きを待てば答えられる（メモリーだけが足りない）とき、別の機械のまだ読み込んでいないモデルは読み込ませず、この機械の入口へ来る。
    この機械では答えられない（会話が長すぎる）ときだけ、読み込ませてよい。"""
    peer, game = peers(), _game(peers)
    _join(peer)
    _sleep(peer)
    nodes.state("game").loaded = []
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and not game.sent
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    long = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **CHAT},
                             json={"model": "pc-main", "messages": [{"role": "user", "content": "長い文。" * 6000}]})
    assert long.status_code == 200 and game.sent[-1][1]["model"] == "game-main", long.text


def test_the_memory_check_counts_what_a_swap_would_free(monkeypatch):
    """評価: 空き 4 GiB・必要 15 GiB でも、載っているほかのモデル（12 GiB）を降ろせば入るなら、足りないとは言わない（今までの載せ替えの道へ）。
    降ろせる物が足りなければ足りないと言い、数えられなければ言い切らない。もう載っているモデルには何も言わない。"""
    from app.models_mgmt import llm_adapters, local_llm

    want = {"alias": "mac-main", "runtime": "mlx", "loaded": False}
    other = {"alias": "mac-code", "runtime": "mlx", "loaded": True}
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (4 * GIB, 24 * GIB))
    monkeypatch.setattr(vram_gate, "required_bytes", lambda runtime, instance, total: 15 * GIB)
    monkeypatch.setattr(llm_adapters, "gpu_footprint", lambda item, **_: 12 * GIB)
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [want, other])
    assert vram_gate.shortfall(want) is None and vram_gate.shortfall({**want, "loaded": True}) is None
    monkeypatch.setattr(llm_adapters, "gpu_footprint", lambda item, **_: 5 * GIB)
    short = vram_gate.shortfall(want)
    assert short is not None and (short.free, short.need) == (4 * GIB, 15 * GIB)
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [want])
    assert vram_gate.shortfall(want) is not None          # 降ろせる物が無い: ほかのアプリが使っている
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: 1 / 0)
    assert vram_gate.shortfall(want) is None


def test_a_chat_waiting_for_a_wake_is_folded_to_fit_this_machine_too(mac, peers):
    """評価: 起こして使う見込みの間も、会話を畳む窓は小さい方（この機械の 8192）。起きなかった・「今すぐ答える」を押した後に「長すぎます」で止めないため。"""
    from app.models_mgmt import compaction

    peer = peers()
    _join(peer, power=AUTO_WAKE)
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 65536
    _sleep(peer)
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 8192


def test_a_long_chat_is_folded_for_the_window_of_the_stand_in(mac, peers):
    """評価: 選んだ機械が使えず、起こす見込みも無いとき、会話の圧縮が見る窓は、代わりに答えるこの機械のモデルの窓（8192）。機械が使える間・起こして使う間は、そのモデルの窓（65536）。"""
    from app.models_mgmt import compaction

    peer = peers()
    _join(peer)
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 65536
    _sleep(peer)
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 8192
    nodes.update("pc", {"enabled": False})          # 「切」にした機械でも、代わりに答える窓で畳む
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 8192
    nodes.update("pc", {"enabled": True})
    _sleep(peer)
    store.put("llm", store.Setting(unavailable="refuse"))
    assert compaction.window_for(gateway.base_url(), "pc-main", "assistant") == 65536          # 代わりに答えない設定: 窓は選んだモデルのまま


def test_heavy_wakes_stop_at_the_daily_limit(mac, peers, monkeypatch):
    """評価: 重い仕事の裏起こしは、その機械を起こす 1 日の回数（どの道の頼みも数える 1 本）まで。"""
    from app.placement import wake
    from app.power import policy

    node = _join(peers(), power=AUTO_WAKE)

    def may(tried):
        nodes.remember(node["id"], "wake_tries", [{"at": time.time() - 60.0, "by": ""}] * tried)
        return wake.ask(nodes.get(node["id"]), wake.PERSON, wake.HEAVY)

    assert may(policy.DAILY_LIMIT - 1).ok and may(policy.DAILY_LIMIT).code == "limit"
