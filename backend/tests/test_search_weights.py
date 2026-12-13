"""串刺し検索の重み付け（knowledge/search_weights・unified_search の Params.recency / intent_weights）。

目的（根拠: 2026-12-13 利用者「検索の重み付けできないか？技術要素とか最新情報とか」「軽量な検索方法」。評価は ~/ControlDeck-評価/2026-12-13-第二の脳の手法/重みの評価.md）:
- A 新しさの減衰: 種類ごとの半減期で係数が下がり、床より下がらず、日付なし・減衰なしの種類は 1.0 のこと。
- B 問いの性格: 見本との近さから重みを出し、埋め込みが無い・見本が無い・決め手が弱いときは均等（係数なし）のこと。語の表を持たないこと。
- 既定は切: 切のとき順位も点も変わらず、入にすると点が変わること。
"""
from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from app.knowledge import search_weights as W, unified_search as U

TODAY = dt.date(2026, 12, 13)


def test_recency_halves_decays_to_floor_and_skips_undated_or_timeless():
    assert W.recency_factor("news", "2026-12-13", TODAY) == pytest.approx(1.0)
    half = W.recency_factor("news", "2026-09-14", TODAY)          # 半減期 90 日ちょうど → 床と 1 の中間
    assert half == pytest.approx(0.5 + 0.5 * 0.5, abs=0.01)
    assert W.recency_factor("news", "2000-01-01", TODAY) == pytest.approx(W.RECENCY_FLOOR, abs=0.001)
    assert W.recency_factor("news", "2000-01-01", TODAY) >= W.RECENCY_FLOOR
    assert W.recency_factor("news", "", TODAY) == 1.0 and W.recency_factor("news", "不明", TODAY) == 1.0
    for kind in ("lecture", "book", "standard", "benchmark", "code_ref"):
        assert W.recency_factor(kind, "1990-01-01", TODAY) == 1.0
    assert W.recency_factor("patent", "2026-01-01", TODAY) > W.recency_factor("news", "2026-01-01", TODAY)      # 特許は減るのが遅い
    assert W.recency_factor("news", "2026", TODAY) < 1.0                                                          # 年だけの日付も読める


def test_material_kind_reads_the_ident_not_the_wording():
    mk = lambda ident, typ="general": W.material_kind(U.Cand(ref="r", type=typ, row={"ident": ident}))
    assert mk("ocw:tudelft/x/1") == "lecture" and mk("simbench:foo") == "benchmark" and mk("simref:a/b:c") == "code_ref"
    assert mk("", "news") == "news" and mk("other:1") == "general"


def _vecs():
    # 5 性格を 5 本の直交する軸にした見本（見本の作り方に依らない確かめ）
    ex = {}
    for n, intent in enumerate(W.INTENTS):
        v = [0.0] * 5
        v[n] = 1.0
        ex[intent] = [v]
    return ex


def test_intent_weights_are_uniform_without_vector_exemplars_or_clear_winner(monkeypatch):
    monkeypatch.setattr(W, "_exemplar_vecs", {"m": _vecs()})
    assert W.intent_weights(None, "m") is None                      # 埋め込みが間に合わなかった
    assert W.intent_weights([1, 0, 0, 0, 0], "other-model") is None      # 見本が無い（別のモデル）
    assert W.intent_weights([1, 1, 1, 1, 1], "m") is None                # 決め手が弱い
    assert W.kind_factors(None) == {}
    w = W.intent_weights([1, 0, 0, 0, 0], "m", temperature=0.1)
    assert w and w["theory"] > 0.9 and sum(w.values()) == pytest.approx(1.0)


def test_kind_factors_follow_the_single_table_and_stay_in_range():
    w = {i: 0.0 for i in W.INTENTS} | {"latest": 1.0}
    f = W.kind_factors(w, strength=0.25)
    for k in W.INTENT_KINDS["latest"]:
        assert f[k] > 1.0
    for k in W.INTENT_KINDS["theory"]:
        assert f[k] < 1.0
    assert all(W.MIN_F <= v <= W.MAX_F for v in f.values())
    assert "patent" not in f                                       # 対応表に無い種類は触らない
    flat = W.kind_factors({i: 0.2 for i in W.INTENTS})
    assert all(v == pytest.approx(1.0) for v in flat.values())


def test_params_default_off_and_search_unchanged_when_off(monkeypatch):
    p = U.Params(q="x")
    assert p.recency is False and p.intent_weights is False
    assert U._cache_key(p) != U._cache_key(U.Params(q="x", recency=True)) != U._cache_key(U.Params(q="x", intent_weights=True))


def test_search_applies_recency_and_intent_only_when_on(monkeypatch):
    import shutil

    from app.config import data_dir
    from app.knowledge import context, federated, search_index, storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    search_index._state.update(checked=0.0, path="")
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)
    monkeypatch.setattr(federated, "enabled", lambda: False)
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    store.add_document("pub", [store.NewChunk("冷却ファンの説明")], title="冷却ファン", meta={"category": "patent", "pub_number": "US9A", "title": "冷却ファン", "pub_date": "2000-01-02", "claims": []}, sensitivity="public", identifiers=[])

    def run(**kw):
        return asyncio.run(U.search(U.Params(q="冷却ファン", rerank=False, translate=False, noesis=False, **kw), use_cache=False))

    base, off = run(), run(recency=False, intent_weights=False)
    assert base["items"][0]["score"] == off["items"][0]["score"]
    on = run(recency=True)                                         # 2000 年の特許は床へ近づく
    assert on["items"][0]["score"]["final"] < base["items"][0]["score"]["final"]
    # 埋め込みが無い（vector None）ときは intent_weights を入にしても点が変わらない
    assert run(intent_weights=True)["items"][0]["score"] == base["items"][0]["score"]
