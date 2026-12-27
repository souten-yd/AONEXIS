"""「自動」の LLM の依頼を、空いている手元の機械へも分けること（models_mgmt/auto_spread.py）。

目的:
(1) この機械のモデルが空いていればこの機械。埋まっているか読み込んでいなければ、起きている手元の機械の読み込み済みのモデルへ
(2) 会話や作業の続きは、同じ機械へ。並んで動く別の作業は、別の機械へ分かれる
(3) 名指し・手で決めた割り当て・「1 台で」・ほかの機械から回ってきた依頼は、分けない
(4) 外の機械・寝ている機械・依頼の収まらないモデル・道具や画像を扱えないモデルへは回さない
(5) アプリの中の会話や下ごしらえも同じに分かれ、守る資料の会話が「外部」と取り違えられない
根拠: 2026-12-28 利用者「一通りの機能を柔軟に分散して効率よく実行したい。自動で分散する方法と、手動で設定できる方法を持って」。docs/distributed-work.md。
対象: file:backend/app/models_mgmt/auto_spread.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/node_router.py, api:POST /api/v1/llm/v1/chat/completions
評価: 模擬の推論 PC（本物の HTTP）と、この機械の LLM の空きを切り替える作り物で、行き先を見る。
"""
from __future__ import annotations

import pytest

from app.models_mgmt import auto_spread, gateway, node_router, nodes, usage_placement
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
    return [c.id for c in found] if found else ["local"]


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
