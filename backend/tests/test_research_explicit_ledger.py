"""明示した Deep Research の主検索台帳上限を守る回帰試験。

目的: 内部アダプターとワークフローを通して正の上限が方式の既定値で増えず、1 回を資料の収集に使う。
評価: 模擬プロバイダー・模擬ACLと秘密スコープで計画・実行・検証台帳を照合する。外部通信・実機・真の回答精度は対象外。
対象: file:backend/app/workflows/chat_router.py, file:backend/app/workflows/deep_research.py
根拠: 2026-12-23/24 の再現。通常のチャット画面と計画確認前後の合算、別段・HTTP 合計は別契約。
"""
import asyncio
import json
import re
from contextlib import nullcontext

import pytest
from fastapi import HTTPException

from app.knowledge import access_gate
from app.models_mgmt import parallel_slots, runtime_provider
from app.models_mgmt import runtime_policy as rp
from app.security.offline import confidential_scope, in_confidential_scope
from app.workflows import engine, nodes, rag, research_links
from app.workflows import chat_router as cr
from app.workflows import deep_research as dr
from app.workflows import research_budget as b
from app.workflows import research_keys as rk
from app.workflows import research_verify as rv
from tests.test_research_broad import Llm, PLAN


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
    monkeypatch.setattr(cr, '_page_text', forbidden)
    monkeypatch.setattr(cr.ext, 'federated', forbidden)
    monkeypatch.setattr(cr.ext, 'search', forbidden)
    actual = dr.run_deep_research
    got = []

    async def observe(q, **kw):
        got.append({k: kw[k] for k in ('max_search_calls', 'requested_source_types', 'compare_allowed')})
        got[-1]['explicit'] = kw.get('explicit_search_limit', None)
        got[-1]['secret'] = in_confidential_scope()
        return await actual(q, **kw, verify_time_budget_s=120)

    monkeypatch.setattr(dr, 'run_deep_research', observe)
    return got


@pytest.mark.parametrize('scope', ['public', 'secret', 'protected'])
@pytest.mark.parametrize('style', ['survey', 'broad', 'compare', 'dig', 'primary'])
@pytest.mark.parametrize('cap', [0, 1, 4, 24, 40])
def test_route_plan(monkeypatch, scope, style, cap):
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
        depth='standard',
        style=style,
        rag_collection='synthetic-protected' if scope == 'protected' else '',
        **kw,
    )
    with confidential_scope() if scope == 'secret' else nullcontext():
        res = asyncio.run(cr._deep_search(body))
    p = got[0]
    assert p['secret'] == (scope != 'public')
    assert p['compare_allowed'] == (scope == 'public')
    assert p['requested_source_types'] == (['web', 'academic', 'rag'] if scope == 'public' else ['rag'])
    assert p['max_search_calls'] == (cap or 24)
    assert p['explicit'] == bool(cap)
    actual = res['budget']['after']['calls']
    expected = b.apply(style if scope == 'public' else 'survey', 3, cap or 24, 36, 120)['calls']
    assert actual == (min(expected, cap) if cap else expected)
    print(scope, style, cap, '=>', actual)


@pytest.mark.parametrize('scope', ['public', 'secret', 'protected'])
@pytest.mark.parametrize('style', ['survey', 'broad', 'compare', 'dig', 'primary'])
@pytest.mark.parametrize('cap', [1, 4])
def test_route_dispatch(monkeypatch, scope, style, cap):
    got = stub(monkeypatch)
    hits = []
    plan = dict(
        objective='Synthetic public topic',
        sub_questions=['A', 'B'],
        search_queries=[
            'synthetic alpine', 'synthetic birch', 'synthetic cedar',
            'synthetic fir', 'synthetic spruce', 'synthetic willow',
        ],
        source_types=['web', 'academic', 'rag'],
    )

    async def model(*a, **k):
        return json.dumps(plan)

    async def web(body, q, n, *a):
        assert scope == 'public'
        hits.append(('web', q))
        return []

    async def academic(q, n, *a):
        assert scope == 'public'
        hits.append(('academic', q))
        return {'results': []}

    async def rag_search(name, q, n, **kw):
        assert name == 'synthetic-protected' or name == 'synthetic-local'
        hits.append(('rag', q))
        return {'matches': []}

    async def embed(*a, **k):
        return []

    monkeypatch.setattr(cr, '_llm', model)
    monkeypatch.setattr(cr, '_web_results', web)
    monkeypatch.setattr(cr.ext, 'federated', academic)
    monkeypatch.setattr(rag, 'collection_exists', lambda name: True)
    monkeypatch.setattr(rag, 'search', rag_search)
    monkeypatch.setattr(rag, '_embed_batched', embed)
    monkeypatch.setattr(rag, '_merged', lambda *a: {})
    monkeypatch.setattr(rk, 'flag', lambda k: k == 'dr_search')
    b = cr.SearchBody(
        query='Synthetic public topic',
        mode='deep',
        base_url='http://127.0.0.1:9/v1',
        model='synthetic',
        source_types=['web', 'academic', 'rag'],
        max_search_calls=cap,
        depth='standard',
        style=style,
        rag_collection='synthetic-protected' if scope == 'protected' else 'synthetic-local',
    )
    with confidential_scope() if scope == 'secret' else nullcontext():
        with pytest.raises(HTTPException) as e:
            asyncio.run(cr._deep_search(b))
    assert e.value.status_code == 502 and '根拠を取得できませんでした' in e.value.detail
    assert got[0]['explicit'] is True
    assert 0 < len(hits) <= cap
    if cap == 1:
        assert hits[0][1] != 'Synthetic public topic'
    if scope != 'public':
        assert all((t == 'rag' for t, q in hits))
    print('dispatch', scope, style, cap, '=>', len(hits), hits[0] if hits else None)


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
    monkeypatch.setattr(rk, 'limits', lambda: {**{k: v[2] for k, v in rk.LIMITS.items()}, 'dr_style': 4})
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
    assert p['max_search_calls'] == (cap or 24)
    assert p['compare_allowed'] and p['requested_source_types'] == ['web']
    assert p['explicit'] == bool(cap)
    assert result['budget']['after']['calls'] == (min(28, cap) if cap else 28)
    assert result['research_ref'] == 'synthetic-ref'
    print('workflow', cap, '=>', result['budget']['after']['calls'])


@pytest.mark.parametrize(
    'style,cap,many',
    [(s, n, False) for s in ('survey', 'broad') for n in (1, 4, 12, 24)] + [('survey', 12, True)],
)
def test_full_report(monkeypatch, style, cap, many):
    got = stub(monkeypatch)
    events = []
    hits = []
    llmcalls = []
    fetch = []
    phase = 'collect'
    llm = Llm(line='{w}の機種は 44.8 dB の遮蔽を示した。[{n}]')

    async def model(messages, *args, **kw):
        name = (kw.get('response_format') or {}).get('name')
        llmcalls.append(name or llm.kind_of(messages, kw.get('response_format')))
        if name == 'deep_research_plan':
            return json.dumps({**PLAN, 'source_types': ['web', 'academic']})
        if name == 'claim_judge':
            return json.dumps(dict(verdict='not_found', quote='', missing_conditions=[], reason='synthetic unsupported'))
        if name == 'claim_judge_batch':
            p = messages[-1]['content']
            nums = re.findall('(?m)^(\\d+)\\. ', p.partition('全部の番号')[0])
            return json.dumps({'results': [
                dict(
                    id=int(n), verdict='not_found', quote='',
                    missing_conditions=[], reason='synthetic unsupported',
                )
                for n in nums
            ]})
        if llm.kind_of(messages, kw.get('response_format')) == 'chapter':
            t = messages[-1]['content'].split('「## ', 1)[1].split('」', 1)[0]
            lines = ['複合膜は 44.8 dB の遮蔽を示した。[1]']
            if many:
                lines = [
                    f'{name} は {value} dB の遮蔽を示した。[1]'
                    for name, value in zip(
                        ['青色膜', '緑色膜', '赤色膜', '白色膜', '黄色膜', '灰色膜', '黒色膜', '紫色膜'],
                        [44.8, 31.2, 55.5, 12.3, 22.2, 33.3, 66.6, 77.7],
                    )
                ]
            return f'## {t}\n\n' + '\n\n'.join(lines) + '\n' + dr.SECTION_COMPLETE
        return await llm(messages, max_tokens=kw.get('max_tokens', 1000), response_format=kw.get('response_format'))

    def source(q, provider):
        i = len(hits)
        return {
            'title': f'Synthetic {provider} evidence {i}',
            'url': f'https://example-{provider}-{i}.test/article',
            'snippet': 'Synthetic source about unrelated materials and their appearance. ' * 10,
        }

    async def web(body, q, n, *a):
        assert not in_confidential_scope()
        hits.append((phase, 'web', q))
        return [source(q, 'web')]

    async def acad(q, n, *a):
        assert not in_confidential_scope()
        hits.append((phase, 'academic', q))
        return {'results': [source(q, 'academic')]}

    async def page(url, n):
        fetch.append(url)
        return 'Synthetic source about unrelated materials and their appearance. ' * 100

    async def embed(*a, **k):
        return []

    async def links(urls):
        return {u: True for u in urls}

    monkeypatch.setattr(cr, '_llm', model)
    monkeypatch.setattr(cr, '_web_results', web)
    monkeypatch.setattr(cr.ext, 'federated', acad)
    monkeypatch.setattr(cr, '_page_text', page)

    async def no_oa(*a):
        return None
    # No external resolution; paper body acquisition is mocked separately.
    monkeypatch.setattr(cr.ext, 'oa_lookup', no_oa)
    monkeypatch.setattr(rag, '_embed_batched', embed)
    monkeypatch.setattr(rag, '_merged', lambda *a: {})
    monkeypatch.setattr(research_links, 'check_links', links)
    monkeypatch.setattr(rk, 'flag', lambda k: k == 'dr_search')

    def progress(p, l, i, d):
        nonlocal phase
        if p == 'verify_claims':
            phase = 'verify'
        events.append(p)

    b = cr.SearchBody(
        query='Synthetic material survey',
        mode='deep',
        base_url='http://127.0.0.1:9/v1',
        model='synthetic',
        source_types=['web', 'academic'],
        max_search_calls=cap,
        depth='standard',
        style=style,
        max_report_tokens=3072,
    )
    r = asyncio.run(cr._deep_search(b, progress))
    z = r['research']
    ledger = z['search_budget']
    v = z['verification']
    assert r['report'] and r['sources'] and ('verify_claims' in events)
    assert v and v['status'] != 'unverified', v
    used = sum(ledger['used'].values())
    collection = len([1 for p, *_ in hits if p == 'collect'])
    verification = len(hits) - collection
    assert used <= ledger['total'] and used == z['search_calls'], (used, z['search_calls'])
    assert got[0]['explicit'] is True
    assert used <= cap
    if many:
        assert used == 12 and collection == 7 and (verification == 10) and (len(hits) == 17)
    if style == 'broad':
        assert verification == 0
    print(json.dumps(dict(
        style=style,
        cap=cap,
        search_total=ledger['total'],
        logical_used=used,
        collection_callbacks=collection,
        verification_callbacks=verification,
        provider_callbacks=len(hits),
        verification_status=v['status'],
        claims=v.get('claims_checked'),
        sources=len(r['sources']),
        model_callbacks=len(llmcalls),
        body_attempts=len(fetch),
        ledger=ledger['used'],
    )))
