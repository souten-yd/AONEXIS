"""明示した Deep Research の主検索台帳上限を守る回帰試験。

目的: 内部アダプターとワークフローを通して正の上限が方式の既定値で増えず、1 回を資料の収集に使う。
評価: 模擬プロバイダー・模擬ACLと秘密スコープで計画・実行・検証台帳を照合する。外部通信・実機・真の回答精度は対象外。
対象: file:backend/app/workflows/chat_router.py, file:backend/app/workflows/deep_research.py
根拠: 2026-12-23/24 の再現。通常のチャット画面と計画確認前後の合算、別段・HTTP 合計は別契約。
2026-12-25: 調べ方 5 つを、深さ 2 段 × 形 3 つに置き換えた（docs/design-research-renewal.md）。数の指定なしのときの回数は表（research_budget）の値。
外へ出られない範囲（秘密・守る資料）は手元だけの表。上限を超えないことの検査は前と同じで、弱めていない。
2026-12-25: 検索は「集める」段だけになり（検証の追加検索をやめた）、台帳の回数と実際に頼んだ回数が、どの組でも同じになった。
"""
import asyncio
from contextlib import nullcontext

import pytest
from fastapi import HTTPException

from app.knowledge import access_gate
from app.models_mgmt import parallel_slots, runtime_provider
from app.models_mgmt import runtime_policy as rp
from app.security.offline import confidential_scope, in_confidential_scope
from app.workflows import engine, nodes, rag
from app.workflows import chat_router as cr
from app.workflows import deep_research as dr
from app.workflows import research_budget as b
from app.workflows import research_keys as rk
from app.workflows import research_verify as rv
from tests.research_fakes import OUTLINE, FakeLlm, page_text

CHOICES = list(b.TABLE)      # (深さ, 形) の 6 通り


def stub(monkeypatch):

    async def prepare(*a):
        return {}

    async def restore(*a):
        return {'restore_reason': 'synthetic'}
    monkeypatch.setattr(
        rp, 'get_policy',
        lambda: rp.RuntimePolicy(deep_research=rp.DeepResearchSettings(auto_from_context=False)),
    )
    monkeypatch.setattr(rp, 'prepare_deep_research_context', prepare)
    monkeypatch.setattr(rp, 'restore_deep_research_context', restore)
    monkeypatch.setattr(runtime_provider, 'resolve_target', lambda b, m: (b, m))
    monkeypatch.setattr(engine, '_load_secrets', lambda: {})
    monkeypatch.setattr(parallel_slots, 'free_slots', lambda *a: 1)
    monkeypatch.setattr(rk, 'flag', lambda k: False)
    monkeypatch.setattr(rk, 'limits', lambda: {k: v[2] for k, v in rk.LIMITS.items()})
    # Simulate the protected-collection gate, not its persisted authorization policy.
    monkeypatch.setattr(access_gate, 'is_protected_collection', lambda name: name == 'synthetic-protected')
    monkeypatch.setattr(access_gate, 'require_local_for', lambda *a: None)

    # No live callbacks, including the model.
    async def forbidden(*a, **k):
        raise AssertionError('unexpected I/O')

    monkeypatch.setattr(cr, '_llm', forbidden)
    monkeypatch.setattr(cr, '_web_results', forbidden)
    monkeypatch.setattr(cr, '_page_acquisition', forbidden)
    monkeypatch.setattr(cr.ext, 'federated', forbidden)
    monkeypatch.setattr(cr.ext, 'search', forbidden)
    actual = dr.run_deep_research
    got = []

    async def observe(q, **kw):
        got.append({k: kw[k] for k in ('max_search_calls', 'requested_source_types', 'compare_allowed')})
        got[-1]['secret'] = in_confidential_scope()
        return await actual(q, **kw)

    monkeypatch.setattr(dr, 'run_deep_research', observe)
    return got


def answered_by(monkeypatch, llm):
    """チャットの LLM の入口を、偽物に替える。"""
    async def model(messages, *a, **kw):
        return await llm(messages, max_tokens=kw.get('max_tokens', 0), response_format=kw.get('response_format'))

    monkeypatch.setattr(cr, '_llm', model)


def pay_no_attention_to_vectors(monkeypatch):
    async def embed(*a, **k):
        return []

    monkeypatch.setattr(rag, '_embed_batched', embed)
    monkeypatch.setattr(rag, '_merged', lambda *a: {})


@pytest.mark.parametrize('scope', ['public', 'secret', 'protected'])
@pytest.mark.parametrize('choice', CHOICES, ids='-'.join)
@pytest.mark.parametrize('cap', [0, 1, 4, 24, 40])
def test_route_plan(monkeypatch, scope, choice, cap):
    got = stub(monkeypatch)
    kw = {'max_search_calls': cap} if cap else {}
    plan = dict(
        objective='Public synthetic topic',
        sub_questions=['A', 'B'],
        search_queries=['synthetic q1', 'synthetic q2'],
        source_types=['web', 'academic', 'rag'],
    )
    body = cr.SearchBody(
        query='Public synthetic topic',
        mode='deep',
        base_url='http://127.0.0.1:9/v1',
        model='synthetic',
        source_types=['web', 'academic', 'rag'],
        plan_override=plan,
        plan_only=True,
        level=choice[0],
        shape=choice[1],
        rag_collection='synthetic-protected' if scope == 'protected' else '',
        **kw,
    )
    with confidential_scope() if scope == 'secret' else nullcontext():
        res = asyncio.run(cr._deep_search(body))
    p = got[0]
    assert p['secret'] == (scope != 'public')
    assert p['compare_allowed'] == (scope == 'public')
    assert p['requested_source_types'] == (['web', 'academic', 'rag'] if scope == 'public' else ['rag'])
    assert p['max_search_calls'] == cap
    table = b.TABLE[choice] if scope == 'public' else b.LOCAL[choice[0]]
    assert res['budget']['after']['calls'] == (cap or table.calls)
    assert res['budget']['local'] == (scope != 'public')


@pytest.mark.parametrize('scope', ['public', 'secret', 'protected'])
@pytest.mark.parametrize('choice', CHOICES, ids='-'.join)
@pytest.mark.parametrize('cap', [1, 4])
def test_route_dispatch(monkeypatch, scope, choice, cap):
    """1 件も見つからない調べでも、頼む回数は上限まで。秘密・守る資料では手元の資料にだけ聞く。1 回だけなら、問い全体の検索語に使う。"""
    got = stub(monkeypatch)
    hits = []

    async def web(body, q, n, *a):
        assert scope == 'public'
        hits.append(('web', q))
        return []

    async def papers(source, q, n, **kw):
        assert scope == 'public'
        hits.append((source, q))
        return []

    async def rag_search(name, q, n, **kw):
        assert name == 'synthetic-protected' or name == 'synthetic-local'
        hits.append(('rag', q))
        return {'matches': []}

    answered_by(monkeypatch, FakeLlm(outline={'kinds': ['academic', 'tech']}))
    monkeypatch.setattr(cr, '_web_results', web)
    monkeypatch.setattr(cr.ext, 'search', papers)
    monkeypatch.setattr(rag, 'collection_exists', lambda name: True)
    monkeypatch.setattr(rag, 'search', rag_search)
    pay_no_attention_to_vectors(monkeypatch)
    body = cr.SearchBody(
        query='Synthetic public topic',
        mode='deep',
        base_url='http://127.0.0.1:9/v1',
        model='synthetic',
        source_types=['web', 'academic', 'rag'],
        max_search_calls=cap,
        level=choice[0],
        shape=choice[1],
        rag_collection='synthetic-protected' if scope == 'protected' else 'synthetic-local',
    )
    with confidential_scope() if scope == 'secret' else nullcontext():
        with pytest.raises(HTTPException) as e:
            asyncio.run(cr._deep_search(body))
    assert e.value.status_code == 502 and '根拠を取得できませんでした' in e.value.detail
    assert got[0]['max_search_calls'] == cap
    assert 0 < len(hits) <= cap
    if cap == 1:
        assert hits[0][1] == (OUTLINE['ja'][0] if scope == 'public' else body.query)      # 手元の資料へは、問いの文そのもので聞く
    if scope != 'public':
        assert all((t == 'rag' for t, q in hits))


@pytest.mark.parametrize('cap', [0, 1, 4, 24, 40])
def test_workflow_entry(monkeypatch, cap):
    got = stub(monkeypatch)
    original = dr.run_deep_research

    async def plan_only(q, **kwargs):
        # Exercise the real workflow entry and shared engine, but plan without traffic.
        kwargs.update(
            plan_only=True,
            plan_override=dict(
                objective=q,
                sub_questions=['A', 'B'],
                search_queries=['synthetic q1', 'synthetic q2'],
                source_types=['web'],
            ),
        )
        return await original(q, **kwargs)

    monkeypatch.setattr(dr, 'run_deep_research', plan_only)
    monkeypatch.setattr(rv, 'save_deep_result', lambda *a, **k: {'ref': 'synthetic-ref'})
    result = asyncio.run(nodes.node_deep_research(
        {
            'topic': '{{trigger.topic}}',
            'depth': 'standard',
            'sources': 'web',
            'max_search_calls': cap,
            'llm_base_url': 'http://127.0.0.1:9/v1',
            'llm_model': 'synthetic',
        },
        {'trigger': {'output': {'topic': 'Synthetic workflow'}}},
    ))
    p = got[0]
    assert p['max_search_calls'] == cap
    assert p['compare_allowed'] and p['requested_source_types'] == ['web']
    assert result['budget']['after']['calls'] == (cap or b.TABLE['standard', 'auto'].calls)
    assert result['research_ref'] == 'synthetic-ref'


@pytest.mark.parametrize('choice', CHOICES, ids='-'.join)
@pytest.mark.parametrize('cap', [1, 4, 12, 24])
def test_full_report(monkeypatch, choice, cap):
    """報告まで通す。集める段で実際に頼んだ回数・台帳・記録が同じで、上限を超えない。根拠の無い主張だけの報告でも、照合の段は検索を足さない。"""
    got = stub(monkeypatch)
    hits, events = [], []
    phase = 'collect'

    def source(q, provider):
        i = len(hits)
        url = f'https://example-{provider}-{i}.test/article'
        return {'title': f'ヒートポンプ heat pump water heater {provider} {i}', 'url': url, 'source': provider, 'snippet': page_text(url)}

    async def web(body, q, n, *a):
        assert not in_confidential_scope()
        hits.append((phase, 'web', q))
        return [source(q, 'web')]

    async def papers(kind, q, n, **kw):
        assert not in_confidential_scope()
        hits.append((phase, kind, q))
        return [source(q, kind)]

    async def federated(q, n, *a):
        hits.append((phase, 'federated', q))
        return {'results': [source(q, 'academic')]}

    async def page(url, n):
        return page_text(url)

    answered_by(monkeypatch, FakeLlm(outline={'kinds': ['academic', 'tech']}, verdict=lambda claim: 'N'))
    monkeypatch.setattr(cr, '_web_results', web)
    monkeypatch.setattr(cr, '_page_acquisition', page)
    monkeypatch.setattr(cr.ext, 'search', papers)
    monkeypatch.setattr(cr.ext, 'federated', federated)      # 図の段だけが使う
    pay_no_attention_to_vectors(monkeypatch)

    def progress(p, label, i, d):
        nonlocal phase
        if p == 'synthesize':
            phase = 'write'
        events.append(p)

    body = cr.SearchBody(
        query='Synthetic material survey',
        mode='deep',
        base_url='http://127.0.0.1:9/v1',
        model='synthetic',
        source_types=['web', 'academic'],
        max_search_calls=cap,
        level=choice[0],
        shape=choice[1],
    )
    result = asyncio.run(cr._deep_search(body, progress))
    research = result['research']
    ledger = research['search_budget']
    collected = [x for x in hits if x[0] == 'collect']
    assert result['report'] and result['sources'] and 'verify_claims' in events and research['verification']['status'] != 'unverified'
    assert got[0]['max_search_calls'] == cap
    assert 0 < len(collected) == research['search_calls'] == sum(ledger['used'].values()) <= cap == ledger['total']
    if choice == ('standard', 'auto'):      # 表・図の段が無ければ、書き始めてから検索しない
        assert len(hits) == len(collected)
