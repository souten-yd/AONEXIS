"""アイドルの待ちの自動延長（P2。models_mgmt/llm_trace.effective_idle_minutes と 2 つのアイドル解放ループ）。

目的: ① 降ろした同じモデルを 15 分以内に読み直すことが 2 回続いたら、そのモデルのアイドルの待ちが伸びる（2 倍・3 倍・上限 90 分）
      ② 読み直されなくなれば元の待ちへ戻る ③ 設定を切れば今までどおり固定 ④ サーバーモード中は伸ばさない
      ⑤ 伸びた待ちの間でも、載せ替え・Add-on への貸し出し（release_for_addon・release_for）はそのモデルを降ろせる（邪魔しない）
根拠: 設計書 docs/design-llm-route-optimization.md の P2。本番の記録で、アイドル解放 63 回のうち 28 回が 5 分以内に読み直され、
  Strata の読み込みは 1 回 72 秒。待ちを伸ばしても、載せ替えはアイドルの待ちではなく要求・貸し出しの側で降ろすので邪魔にならない。
対象: feature:models, route:llm-local-llama, file:backend/app/models_mgmt/llm_trace.py
"""
from __future__ import annotations

import asyncio

import pytest

from app.models_mgmt import large_model_lifecycle as lml
from app.models_mgmt import llm_trace
from app.models_mgmt.runtime_policy import RuntimePolicy


@pytest.fixture(autouse=True)
def _history(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_trace, "_history_path", lambda: tmp_path / "idle-shadow.json")
    monkeypatch.setattr(llm_trace, "_history", None)
    monkeypatch.setattr(llm_trace, "_pending_reread", {})
    monkeypatch.setattr("app.server_mode.service.read_state", lambda: {})


def _quick_rereads(alias: str, count: int, t0: float = 1_000_000.0) -> float:
    """解放 → 10 分後に読み直し、を count 回。最後の読み直しの時刻を返す。"""
    now = t0
    for _ in range(count):
        llm_trace.idle_release("radiance", alias, 30, now)
        llm_trace._note_model_call(alias, now + 600)           # noqa: SLF001
        now += 3000
    return now


def test_wait_grows_with_consecutive_quick_rereads_and_is_capped():
    policy = RuntimePolicy(idle_unload_minutes=30)
    assert llm_trace.effective_idle_minutes("A", policy) == 30
    _quick_rereads("A", 1)
    assert llm_trace.effective_idle_minutes("A", policy) == 30          # 1 回ではまだ伸ばさない
    _quick_rereads("B", 2)
    assert llm_trace.effective_idle_minutes("B", policy) == 60          # 2 回続いたら 2 倍
    _quick_rereads("C", 3)
    assert llm_trace.effective_idle_minutes("C", policy) == 90          # 3 回で 3 倍（= 上限 90）
    capped = RuntimePolicy(idle_unload_minutes=40, idle_extend_max_minutes=90)
    assert llm_trace.effective_idle_minutes("C", capped) == 90          # 120 は上限で切る
    long_base = RuntimePolicy(idle_unload_minutes=120, idle_extend_max_minutes=90)
    assert llm_trace.effective_idle_minutes("C", long_base) == 120      # 利用者の待ちが上限より長ければ短くしない


def test_wait_returns_to_base_when_the_model_is_no_longer_reread():
    policy = RuntimePolicy(idle_unload_minutes=30)
    now = _quick_rereads("D", 2)
    assert llm_trace.effective_idle_minutes("D", policy) == 60
    llm_trace.idle_release("radiance", "D", 60, now)                    # 伸ばした待ちの後に降ろした
    assert llm_trace.effective_idle_minutes("D", policy) == 30          # まだ読み直されていない → 連続が切れて元へ
    llm_trace._note_model_call("D", now + 4000)                         # noqa: SLF001 - 1 時間後（15 分の外）
    assert llm_trace.effective_idle_minutes("D", policy) == 30


def test_disabled_flag_and_server_mode_keep_the_fixed_wait(monkeypatch):
    _quick_rereads("E", 3)
    assert llm_trace.effective_idle_minutes("E", RuntimePolicy(idle_adaptive_extend=False)) == 30
    monkeypatch.setattr("app.server_mode.service.read_state", lambda: {"enabled": True})
    assert llm_trace.effective_idle_minutes("E", RuntimePolicy()) == 30


def _lifecycle(monkeypatch, alias, last, stopped, clients=False):
    monkeypatch.setattr(lml, "_loaded_models", lambda: [("radiance", {"alias": alias, "port": 0})])
    monkeypatch.setattr(lml, "last_used", lambda runtime, a: last)
    monkeypatch.setattr(lml, "_client_connected", lambda port: clients)
    monkeypatch.setattr(lml, "container_modules", lambda: {"radiance": type("M", (), {
        "stop_instance": staticmethod(lambda a: (stopped.append(a) or True, ""))})})


def test_idle_unload_holds_an_extended_model_but_releases_a_normal_one(monkeypatch):
    now = 5_000_000.0
    _quick_rereads("F", 2, t0=now - 20_000)
    monkeypatch.setattr("app.models_mgmt.runtime_policy.get_policy",
                        lambda: RuntimePolicy(idle_unload_enabled=True, idle_unload_minutes=30))
    stopped: list[str] = []
    _lifecycle(monkeypatch, "F", now - 40 * 60, stopped)                # 40 分アイドル（基本 30 分は超え、延長 60 分には届かない）
    assert asyncio.run(lml.idle_unload_once(now=now)) == [] and stopped == []
    _lifecycle(monkeypatch, "F", now - 61 * 60, stopped)                # 延長の 60 分を超えたら降ろす
    assert asyncio.run(lml.idle_unload_once(now=now)) == ["radiance:F"]
    stopped.clear()
    _lifecycle(monkeypatch, "G", now - 40 * 60, stopped)                # 履歴の無いモデルは今までどおり 30 分
    assert asyncio.run(lml.idle_unload_once(now=now)) == ["radiance:G"]


def test_extended_wait_does_not_block_addon_lending_or_a_switch(monkeypatch):
    """載せたまま待っているモデルでも、Add-on の貸し出し・別モデルの載せ替えは今までどおり降ろせる。"""
    from app.models_mgmt import maya_s, strata_gateway

    _quick_rereads("H", 3)
    stopped: list[str] = []
    loaded = [("radiance", {"alias": "H", "port": 0})]
    monkeypatch.setattr(lml, "_loaded_models", lambda: loaded)
    monkeypatch.setattr(lml, "_client_connected", lambda port: False)
    monkeypatch.setattr(lml, "container_modules", lambda: {"radiance": type("M", (), {
        "stop_instance": staticmethod(lambda a: (stopped.append(a) or True, "")),
        "installed": staticmethod(lambda: True),
        "list_instances": staticmethod(lambda: [{"alias": "H", "loaded": True}])})})
    pairs, reason = asyncio.run(lml.release_for_addon())               # Add-on が GPU を借りる
    assert reason == "" and pairs == [("radiance", "H")] and stopped == ["H"]

    stopped.clear()
    monkeypatch.setattr(maya_s, "installed", lambda: False)
    monkeypatch.setattr(strata_gateway, "list_instances", lambda: [])
    monkeypatch.setattr("app.models_mgmt.strata.installed", lambda: False)

    async def _no_helpers():
        return []
    monkeypatch.setattr(lml, "release_gpu_helpers", _no_helpers)
    monkeypatch.setattr("app.models_mgmt.llama.release_loaded_llms", lambda: _no_helpers())
    asyncio.run(lml.release_for("strata", keep="X"))                   # 別のモデルの載せ替え
    assert stopped == ["H"]
