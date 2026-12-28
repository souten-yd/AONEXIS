"""「自動」の LLM の依頼を、空いている手元の機械へも分けること（models_mgmt/auto_spread.py）。

目的:
(1) この機械のモデルが空いていればこの機械。埋まっているか読み込んでいなければ、起きている手元の機械の読み込み済みのモデルへ
(2) 会話や作業の続きは、同じ機械へ。並んで動く別の作業は、別の機械へ分かれる
(3) 名指し・手で決めた割り当て・「1 台で」・ほかの機械から回ってきた依頼は、分けない
(4) 外の機械・寝ている機械・依頼の収まらないモデル・道具や画像を扱えないモデルへは回さない
(5) アプリの中の会話や下ごしらえも同じに分かれ、守る資料の会話が「外部」と取り違えられない
(6) 埋まっているかは、作り物でない本物の数え方で、どのスレッドからも分かる。同時に来た依頼も 1 台に固まらない
根拠: 2026-12-28 利用者「一通りの機能を柔軟に分散して効率よく実行したい。自動で分散する方法と、手動で設定できる方法を持って」。docs/distributed-work.md。
対象: file:backend/app/models_mgmt/auto_spread.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/node_router.py, api:POST /api/v1/llm/v1/chat/completions
評価: 模擬の推論 PC（本物の HTTP）と、この機械の LLM の空きを切り替える作り物で、行き先を見る。
"""
from __future__ import annotations

import asyncio

import pytest

from app.models_mgmt import auto_spread, gateway, llm_admission, local_llm, node_router, nodes, parallel_slots, runtime_provider, swap_scheduler, usage_placement
from app.placement import store
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture（登録と状態の片付け）
from tests.test_pc_llm_from_mac import _here, _join, _send, _sleep, no_local_models, peers  # noqa: F401 - fixture


@pytest.fixture()
def pair(monkeypatch, peers):  # noqa: F811
    """この機械の LLM（空きを free で変える）と、起きている推論 PC。"""
    _here(monkeypatch)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)          # 模擬の推論 PC は loopback にいるが、別の機械として扱う
    auto_spread.reset()
    free = {"loaded": True, "free": 1}
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: node_router.Candidate(
        nodes.LOCAL_ID, None, free["loaded"], free["free"], 0.0, False, 0.0, True))
    peer = peers()
    _join(peer)
    yield free, peer
    auto_spread.reset()
    if (store.data_dir() / "placement.json").exists():
        store.put("llm", store.Setting())


def _ask(text="こんにちは", *more, **extra):
    return {"model": "auto", "messages": [{"role": "system", "content": "指示"}, {"role": "user", "content": text}, *more], **extra}


def _goes(payload, plan=None, asked="auto", usage="assistant"):
    found = auto_spread.widen(payload, plan, asked=asked, usage=usage)
    places = [c.id for c in found] if found else ["local"]
    swap_scheduler.arrived(places[0])                 # 決めた行き先で動き始めた
    return places


def test_a_free_machine_here_comes_first_and_a_full_one_spreads(pair):
    free, _peer = pair
    assert _goes(_ask("a")) == ["local"]
    free["free"] = 0
    assert _goes(_ask("b")) == ["pc", "local"]                    # 相手がだめなら、この機械で順番を待つ
    free.update(free=1, loaded=False)
    assert _goes(_ask("c")) == ["pc", "local"]                    # 読み込むより、読み込み済みの方が早い


def test_the_next_turn_goes_to_the_same_machine(pair):
    """並んだ 2 つの作業が、この機械と推論 PC に分かれ、続きの依頼で行き来しない（読み込んだ文脈を捨てない）。"""
    free, _peer = pair
    more = ({"role": "assistant", "content": "はい"}, {"role": "user", "content": "続き"})
    assert _goes(_ask("作業 1")) == ["local"]
    free["free"] = 0
    assert _goes(_ask("作業 2")) == ["pc", "local"]
    free["free"] = 1
    assert _goes(_ask("作業 2", *more)) == ["pc", "local"] and _goes(_ask("作業 1", *more)) == ["local"]


def test_what_was_decided_by_hand_is_never_spread(pair):
    free, _peer = pair
    free["free"] = 0
    assert _goes(_ask(), asked="mac-main") == ["local"]                         # 名指し
    usage_placement.set_chain("assistant", [], "local")
    assert _goes(_ask()) == ["local"] and _goes(_ask(), usage="nexarch") == ["pc", "local"]
    store.put("llm", store.Setting(spread="one"))
    assert _goes(_ask("d"), usage="nexarch") == ["local"]


def test_only_a_machine_that_can_answer_is_used(pair):
    free, peer = pair
    free["free"] = 0
    assert _goes(_ask("長い" * 60_000)) == ["local"]                             # 文脈に収まらない
    assert _goes(_ask("t", tools=[{"type": "function"}])) == ["local"]           # 道具を使えると言っていない
    nodes.state("pc").slots_busy_remote = 99
    assert _goes(_ask("混んでいる")) == ["local"]
    nodes.state("pc").slots_busy_remote = 0
    assert _goes(_ask("e")) == ["pc", "local"]
    _sleep(peer)
    assert _goes(_ask("f")) == ["local"]


def test_a_machine_outside_is_never_used(monkeypatch, peers):  # noqa: F811
    _here(monkeypatch)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: node_router.Candidate(nodes.LOCAL_ID, None, True, 0, 0.0, False, 0.0, True))
    _join(peers(), trust="external")
    assert _goes(_ask()) == ["local"]


def test_requests_really_go_there_and_stay_when_relayed(pair, admin_client):
    """評価: ゲートウェイへの本物の要求が推論 PC の読み込み済みのモデルで答え、ほかの機械から回ってきた依頼は送り返さない。"""
    free, peer = pair
    free["free"] = 0
    done = _send(admin_client, model="auto")
    assert done.status_code == 200 and "from pc-main" in done.text and peer.sent[-1][0]["x-control-deck-relay"] == "1"
    count = len(peer.sent)
    with pytest.raises(KeyError, match="llama.cpp"):               # この機械の中の LLM へ進んだ（作り物なので、そこで止まる）
        _send(admin_client, {node_router.RELAY_HEADER: "1"}, model="auto")
    assert len(peer.sent) == count


def test_calls_inside_the_app_spread_and_stay_in_hand(pair):
    free, _peer = pair
    base = gateway.base_url()
    assert not gateway.is_gateway_url(gateway.resolve_internal_target(base, "auto")[0])
    free["free"] = 0
    assert gateway.resolve_internal_target(base, "auto") == (base, "auto")
    assert usage_placement.stays_in_hand("auto")
    assert not gateway.is_gateway_url(gateway.resolve_internal_target(base, "mac-main")[0])


@pytest.fixture()
def really(monkeypatch, peers):  # noqa: F811
    """この機械の LLM は枠 1 つで読み込み済み。空きは作り物にせず、本物の数え方で見る。"""
    _here(monkeypatch)
    row = {**local_llm.llm_instances()[0], "loaded": True}
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [row])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [row])
    monkeypatch.setattr(local_llm, "instance_for_port", lambda port: row if port == row["port"] else None)
    monkeypatch.setattr("app.models_mgmt.parallel_slots.slots_of", lambda item: 1)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)
    auto_spread.reset()
    _join(peers())
    yield row
    auto_spread.reset()


def _from_a_thread(text):
    """ゲートウェイと同じ呼び方（イベントループの外のスレッド）。"""
    return asyncio.to_thread(_goes, _ask(text))


@pytest.mark.parametrize("admission", [False, True])
def test_a_generation_in_the_app_counts_as_busy(really, monkeypatch, admission):
    """評価: アプリの中の会話が 1 つ動いている間、次の依頼は推論 PC へ。終われば、この機械へ戻る。並ばせる設定が切でも同じ。
    根拠: 2026-12-28 の評価で、空きを別のスレッドから読んで例外を握り、いつも空いている扱いになり、混んでも 1 件も回らなかった。"""
    policy = llm_admission._policy()
    monkeypatch.setattr(llm_admission, "_policy", lambda: policy.model_copy(update={"internal_admission": admission}))
    if admission:
        async def admit(alias, *_a, **_k):
            ticket = await swap_scheduler.acquire(alias)
            return type("Admitted", (), {"release": staticmethod(lambda: asyncio.sleep(0, ticket.release()))})()
        monkeypatch.setattr(llm_admission, "admit", admit)

    async def play():
        assert await _from_a_thread("前") == ["local"]
        async with llm_admission.internal(really["base_url"]):
            assert await _from_a_thread("中") == ["pc", "local"]
            assert gateway.resolve_internal_target(gateway.base_url(), "auto") == (gateway.base_url(), "auto")
        assert await _from_a_thread("後") == ["local"]

    asyncio.run(play())


def test_requests_at_the_same_moment_do_not_pile_up(really):
    """評価: 動き始める前の依頼も埋まっていると見る。枠 1 のこの機械と枠 2 の推論 PC へ、同時に 4 つ来たら 1・2 に分かれ、4 つ目はここで待つ。"""
    first = [auto_spread.widen(_ask(f"同時 {n}"), None, asked="auto", usage="assistant") for n in range(4)]
    assert [found[0].id if found else "local" for found in first] == ["local", "pc", "pc", "local"]


def test_looking_does_not_count(really):
    """評価: 待ちの表示や「手元のモデルか」の確かめが何度読んでも、行き先には数えない。本当に送る所だけが数える。
    根拠: 2026-12-28 の評価（表示を読むたびに 1 件と数え、空いているのに推論 PC へ回った）。"""
    base = gateway.base_url()
    for _ in range(5):
        assert not auto_spread.crowded("auto", "assistant") and not gateway.is_gateway_url(runtime_provider.resolve_target(base, "auto")[0])
    assert swap_scheduler.expected(nodes.LOCAL_ID) == 0
    assert not gateway.is_gateway_url(runtime_provider.sending_target(base, "auto")[0]) and swap_scheduler.expected(nodes.LOCAL_ID) == 1
    assert auto_spread.crowded("auto", "assistant") and runtime_provider.sending_target(base, "auto") == (base, "auto")          # 2 つ目は、もう埋まっている
    runtime_provider.sending_target(base, "mac-main")
    assert swap_scheduler.expected(nodes.LOCAL_ID) == 1                                                                         # 名指しは数えない


def test_parallel_work_counts_the_other_machine(really, monkeypatch):
    """評価: 調査などが同時に流す本数は、「自動」ならこの機械の枠と推論 PC の空き枠の合計。名指し・1 台で・この機械だけなら、この機械の枠だけ。
    宛先がまだ「自動」のまま（この機械が混んでいる）でも同じに数える。根拠: 2026-12-28 の評価（宛先からモデルを引けず、いちばん効いてほしいときに 1 本ずつだった）。"""
    base = gateway.base_url()
    assert parallel_slots.resolve_instance(base, "auto")["alias"] == really["alias"] and parallel_slots.background_parallel(base, "auto") == 3
    assert parallel_slots.free_slots(base, "auto") == 3 and parallel_slots.free_slots(base, "auto", override=2) == 2
    assert parallel_slots.free_slots(base, "mac-main") == 1 and parallel_slots.free_slots(really["base_url"], "auto") == 1
    store.put("llm", store.Setting(spread="one"))
    assert parallel_slots.free_slots(base, "auto") == 1
    store.put("llm", store.Setting())


def test_choosing_a_machine_by_hand_also_wakes_it(pair):
    """評価: 用途に機械を選ぶと、その機械の「寝ていたら自動で起こす」も入る。後から切ったら、選び直すまで切のまま。
    根拠: 2026-12-28 の評価で、「使うときに起こします」と言う画面で選んだのに、寝ている間の会話が失敗した。"""
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"}})
    wakes = lambda: nodes.view(nodes.get("pc"))["power"]["auto_wake"]  # noqa: E731
    assert not wakes()
    usage_placement.set_chain("other", [{"node": "pc", "model": "", "when": []}], "wait")
    assert wakes()
    nodes.update("pc", {"power": {"auto_wake": False}})
    usage_placement.set_chain("other", [{"node": "pc", "model": "", "when": []}], "auto")
    assert not wakes()
