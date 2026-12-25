"""反復Deep Research、GitHub構造解析、CTX profileの回帰テスト。"""
import asyncio
import json

import pytest


def run(coro):
    return asyncio.run(coro)


def test_deep_research_runs_multiple_rounds_and_source_portfolio():
    from app.workflows.deep_research import run_deep_research

    assessments = 0
    specialized_calls: list[str] = []
    progress: list[tuple[str, int]] = []
    metrics = []

    def record(phase, label, round_number, details):
        progress.append((phase, round_number))
        if "research_progress" in details:
            metrics.append(details["research_progress"])

    async def complete(messages, *, max_tokens, response_format=None):
        nonlocal assessments
        schema_name = (response_format or {}).get("name")
        if schema_name == "deep_research_plan":
            return json.dumps({
                "objective": "対象を構造まで評価", "sub_questions": ["仕組み", "実装", "反証", "統合"],
                "search_queries": ["topic architecture", "topic evidence"],
                "evaluation_criteria": ["一次情報", "反証"],
                "source_types": ["web", "academic", "patent", "market"],
            })
        if schema_name == "deep_research_assessment":
            assessments += 1
            return json.dumps({
                "answers": [{"question": n, "status": "covered", "refs": [1, 2, 3, 4]} for n in range(1, 2 if assessments == 1 else 5)],
                "gaps": ["追加実装"] if assessments == 1 else [], "contradictions": [],
                "next_queries": ["topic implementation details"] if assessments == 1 else [],
            })
        return (
            "## 分析\n\n事実を複数資料で確認した。[1][2][3]\n\n"
            "構造と実装を比較した。[4][5][6]\n\n統合可能性と制約を評価した。[7][8]"
            "\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
        )

    async def web(query, limit):
        return [
            {"title": f"Web {query} {i}", "url": f"https://web{i}.test/{query.replace(' ', '-')}", "snippet": "web evidence " * 80}
            for i in range(limit)
        ]

    async def academic(query, limit):
        return [
            {"title": f"Paper {query} {i}", "url": f"https://doi.org/10.1/{i}-{query.replace(' ', '-')}", "snippet": "paper evidence " * 80}
            for i in range(limit)
        ]

    async def specialized(kind, query, limit):
        specialized_calls.append(kind)
        return [
            {"title": f"{kind} {query} {i}", "url": f"https://{kind}{i}.test/item", "snippet": f"{kind} evidence " * 80}
            for i in range(limit)
        ]

    async def fetch(url, limit):
        return (f"full page {url} " * 300)[:limit]

    result = run(run_deep_research(
        "topic", complete=complete, web_search=web, academic_search=academic,
        specialized_search=specialized, page_fetch=fetch,
        progress=record,
    ))
    assert result["research"]["rounds"] == 2
    assert result["research"]["sources_discovered"] >= 20
    assert result["research"]["coverage"]["coverage_score"] == 100
    assert {"patent", "market"}.issubset(set(specialized_calls))
    assert ("coverage", 1) in progress and ("coverage", 2) in progress
    assert result["research"]["citation_metrics"]["invalid_citations"] == []
    assert result["research"]["citation_metrics"]["completed_sections"] == 6
    assert {"stage": "strategy", "completed": 1, "total": 1, "unit": "steps"} in metrics
    budgets = [m for m in metrics if m.get("unit") == "search_calls"]
    assert budgets and all(0 <= m["completed"] <= m["total"] == 37 for m in budgets)
    assert {"stage": "analysis", "completed": 6, "total": 6, "unit": "sections"} in metrics
    assert all(set(m) <= {"stage", "completed", "total", "unit"} for m in metrics)


def test_deep_report_continues_sections_cut_by_output_limit():
    from app.workflows.deep_research import DeepAssessment, DeepPlan, _synthesize

    calls = []

    async def complete(messages, *, max_tokens, response_format=None):
        calls.append((messages[-1]["content"], max_tokens))
        if "直前の章が出力上限" in messages[-1]["content"]:
            return "後半まで完結した。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
        return "## 章\n\n前半で出力上限に達した。[1]"

    report, metrics = run(_synthesize(
        "網羅調査", DeepPlan(
            objective="完全な報告", sub_questions=["構造", "実装"], search_queries=["query", "query detail"],
            evaluation_criteria=["完全性"], source_types=["web"],
        ), [{"title": "一次資料", "url": "https://example.test", "source": "web", "snippet": "evidence"}],
        DeepAssessment(sufficient=True, coverage_score=100), [], complete,
        max_context_chars=12000, max_report_tokens=32768,
    ))
    assert report.count("後半まで完結した") == 6
    assert metrics["completed_sections"] == 6
    assert metrics["possibly_truncated_sections"] == []
    assert any("直前の章が出力上限" in prompt for prompt, _ in calls)


def test_code_structure_indexes_functions_variables_routes_and_integrations():
    from app.workflows.code_structure import repository_structure_summary

    summary = repository_structure_summary([
        {"meta": {"path": "backend/app/router.py"}, "snippet": """
from fastapi import APIRouter
router = APIRouter()
LIMIT = 10
class Service: pass
@router.get('/items')
async def list_items(db, limit=LIMIT):
    return load_items(db, limit)
"""},
        {"meta": {"path": "frontend/src/api.ts"}, "snippet": """
import { client } from './client';
export interface Item { id: number }
export const loadItems = async () => client.get('/items');
"""},
    ])
    assert "async list_items(db, limit)" in summary
    assert "LIMIT" in summary and "router.get" in summary
    assert "loadItems()" in summary and "./client" in summary and "Item" in summary


def test_github_adapter_reads_tree_key_files_and_static_index(monkeypatch):
    from app.workflows import github_research as gh

    tree = [
        {"path": "README.md", "type": "blob", "size": 100},
        {"path": "pyproject.toml", "type": "blob", "size": 100},
        {"path": "src/main.py", "type": "blob", "size": 200},
        {"path": "tests/test_main.py", "type": "blob", "size": 200},
        {"path": ".github/workflows/ci.yml", "type": "blob", "size": 100},
    ]

    class Response:
        def __init__(self, status_code=200, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload
            self.text = text

        def json(self):
            return self._payload

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get(self, url, **kwargs):
            if url.endswith("/repos/acme/project"):
                return Response(payload={"default_branch": "main", "html_url": "https://github.com/acme/project", "description": "demo", "language": "Python"})
            if "/git/trees/" in url:
                return Response(payload={"tree": tree, "truncated": False})
            if url.endswith("src/main.py"):
                return Response(text="LIMIT = 5\ndef run(value):\n    return value\n")
            return Response(text="fixture")

    monkeypatch.setattr(gh.httpx, "AsyncClient", Client)
    result = run(gh.inspect_repository("acme", "project", "architecture", max_files=12))
    titles = [source["title"] for source in result["sources"]]
    assert result["files_selected"] == 5
    assert any("src/main.py" in title for title in titles)
    assert any("tests/test_main.py" in title for title in titles)
    assert any(".github/workflows/ci.yml" in title for title in titles)
    static = next(source for source in result["sources"] if source["source"] == "GitHub static analysis")
    assert "run(value)" in static["snippet"] and "LIMIT" in static["snippet"]


def test_deep_context_profile_ignores_removed_ollama(monkeypatch):
    """目的: 撤去した Ollama の宛先（127.0.0.1:11434）や、古い状態（runtime=ollama）が残っていても、Deep Research が落ちず何も変えないこと。
    根拠: Ollama のランタイムを撤去した（2026-12-19）。古い設定・実行途中の状態が残っていても、管理外の宛先として素通しにする。"""
    from app.models_mgmt import llama, runtime_policy

    monkeypatch.setattr(llama, "instance_for_port", lambda port: None)
    result = run(runtime_policy.prepare_deep_research_context("http://127.0.0.1:11434/v1", "m"))
    assert result["applied"] is False and result["changed"] is False
    restored = run(runtime_policy.restore_deep_research_context({"changed": True, "runtime": "ollama", "model": "m"}))
    assert restored["restored"] is False


def test_deep_context_profile_resizes_managed_llamacpp(monkeypatch):
    from app.models_mgmt import llama, runtime_policy

    changes: list[int] = []
    monkeypatch.setattr(llama, "list_instances", lambda: [{
        "alias": "m", "port": 8080, "ctx_size": 32768,
        "deep_research_ctx_size": 262144, "loaded": True,
    }])
    monkeypatch.setattr(llama, "save_instance", lambda alias, patch: changes.append(patch["ctx_size"]))
    monkeypatch.setattr(llama, "start_instance", lambda alias: (True, ""))

    async def healthy(alias): return {"ok": True}
    monkeypatch.setattr(llama, "health", healthy)
    result = run(runtime_policy.prepare_deep_research_context("http://127.0.0.1:8080/v1", "m"))
    assert result["applied"] is True and result["runtime"] == "llama.cpp"
    assert changes == [262144]
    restored = run(runtime_policy.restore_deep_research_context(result))
    assert restored["restored"] is True
    assert changes == [262144, 32768]


def test_requested_local_sources_skip_web_search():
    from app.workflows.deep_research import run_deep_research

    web_calls = 0
    assessments = 0

    async def complete(messages, *, max_tokens, response_format=None):
        nonlocal assessments
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({
                "objective": "local code", "sub_questions": ["structure", "tests"],
                "search_queries": ["local architecture", "local tests"],
                "evaluation_criteria": ["implementation"], "source_types": ["web"],
            })
        if name == "deep_research_assessment":
            assessments += 1
            return json.dumps({
                "answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 2 if assessments < 2 else 5)],
                "gaps": [], "contradictions": [],
                "next_queries": ["local integration", "local risks"],
            })
        return "根拠に基づく分析。[1][2]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def web(query, limit):
        nonlocal web_calls
        web_calls += 1
        return []

    async def specialized(kind, query, limit):
        assert kind == "local_code"
        return [{
            "title": f"{query}-{index}", "source": "Local code", "snippet": "code evidence " * 80,
        } for index in range(limit)]

    async def empty(query, limit):
        return []

    result = run(run_deep_research(
        "inspect local", complete=complete, web_search=web, academic_search=empty,
        specialized_search=specialized, page_fetch=lambda url, limit: empty(url, limit),
        requested_source_types=["local_code"], max_report_tokens=8192,
    ))
    assert web_calls == 0
    assert result["research"]["plan"]["source_types"] == ["local_code"]
    assert result["research"]["sources_selected"] >= 4


def test_sources_without_urls_deduplicate_by_title_not_root_path():
    from app.workflows.deep_research import _normalize_source, _source_key

    first = _normalize_source({"title": "local: app.py", "url": ""}, "Local code", "query")
    second = _normalize_source({"title": "local: test_app.py", "url": ""}, "Local code", "query")
    assert _source_key(first) != _source_key(second)
    assert _source_key(first) != "/"


def test_local_project_adapter_excludes_secrets_dependencies_and_symlinks(tmp_path, monkeypatch):
    from app.files import service as files
    from app.workflows.local_research import inspect_local_project

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("TOKEN = 'public-placeholder'\ndef run():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_main.py").write_text("def test_run():\n    assert True\n")
    (tmp_path / ".env").write_text("SECRET=must-not-appear")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "large.js").write_text("ignored")
    (tmp_path / "linked.py").symlink_to(tmp_path / "src" / "main.py")
    monkeypatch.setattr(files, "resolve", lambda path: tmp_path.resolve())

    result = inspect_local_project(str(tmp_path), "run tests")
    combined = "\n".join(str(source.get("snippet") or "") for source in result["sources"])
    titles = "\n".join(str(source.get("title") or "") for source in result["sources"])
    assert "run()" in combined and "test_run" in combined
    assert "must-not-appear" not in combined
    assert ".env" not in titles and "node_modules" not in combined and "linked.py" not in titles
    assert ".pytest_cache" not in titles


def test_local_files_are_chosen_by_what_they_say(tmp_path, monkeypatch):
    """目的: 手元のコードの調査で、問いの答えが書いてあるファイルの、その箇所を読むこと。
    根拠: 名前だけで選んでいたので、日本語の問いでは関係の無い試験を読み、照合した主張 39 件中 24 件が根拠なしだった（2026-12-25 実測）。
    対象: local_research._best_files・_excerpt。評価: 名前に手がかりの無いファイルが先頭に来る。長いファイルは後ろにある該当の行が入り、字数の上限を超えない。"""
    from app.files import service as files
    from app.workflows import local_research

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("def main():\n    return 1\n")
    (tmp_path / "app" / "z.py").write_text("# 関係の無い行\n" * 3000 + "# 秘密の会話では、通信の直前で止める\n" + "# 続き\n" * 500)
    for i in range(20):
        (tmp_path / "app" / f"server{i}.py").write_text("# 画面から来た要求を返す\n" * 5)
    monkeypatch.setattr(files, "resolve", lambda path: tmp_path.resolve())
    own = [s for s in local_research.inspect_local_project(str(tmp_path), "秘密の会話から通信までの守り", max_files=3)["sources"] if s["source"] == "Local code"]
    assert own[0]["meta"]["path"] == "app/z.py" and "通信の直前で止める" in own[0]["snippet"] and len(own[0]["snippet"]) <= local_research.EXCERPT_CHARS


def test_local_files_leave_room_for_the_code_itself():
    """目的: 設計書や試験の言葉がよく合っても、実装そのものを読むこと。根拠: 前の設計書に残る値を、今の動きとして答えた（2026-12-25）。
    対象: local_research._kind。評価: 文書・試験・実装を場所の名前で見分ける。"""
    from app.workflows.local_research import _kind

    assert [_kind(name) for name in ("docs/PLAN.md", "backend/tests/test_a.py", "frontend/e2e/a.spec.ts", "src/a.test.ts", "backend/app/latest.py", "app/contest/x.py")] == [
        "doc", "test", "test", "test", "code", "code"]


def test_workflow_deep_node_uses_shared_assistant_engine(monkeypatch):
    from app.workflows import chat_router
    from app.workflows.nodes import node_deep_research

    captured = {}

    async def shared(body, progress=None):
        captured["body"] = body
        if progress:
            progress("round", "探索中", 1, {})
        return {
            "mode": "deep", "report": "shared report", "sources": [{"title": "source"}],
            "sub_questions": ["q"], "research": {"rounds": 2},
        }

    monkeypatch.setattr(chat_router, "_deep_search", shared)
    result = run(node_deep_research({
        "topic": "{{trigger.topic}}", "depth": "exhaustive",
        "sources": "web,github,local", "project_path": "/allowed/project",
        "llm_model": "model-x", "max_search_calls": 30,
    }, {"trigger": {"output": {"topic": "統合を調査"}}}))
    body = captured["body"]
    assert body.query == "統合を調査" and (body.level, body.shape) == ("thorough", "auto")      # 保存済みの depth を読み替える
    assert body.source_types == ["web", "github", "local_code"]
    assert body.max_search_calls == 30 and body.model == "model-x"
    assert result["report"] == "shared report" and result["count"] == 1


def test_claim_check_flags_sentences_their_sources_do_not_support():
    """引用先の本文に支えられていない文・出典に無い数値を見つける（2026-11-17: 引用は番号の形式しか見ていなかった）。"""
    from app.workflows.claim_check import check_claims, weak_claims_note

    sources = [
        {"title": "R9700 の仕様", "snippet": "Radeon AI PRO R9700 は 32GB の GDDR6 メモリを搭載し、消費電力は 300W である。"},
        {"title": "別の話題", "snippet": "東京の天気は晴れ。気温は 20 度。"},
    ]
    report = (
        "R9700 は 32GB の GDDR6 メモリを搭載している[1]。\n"
        "R9700 の消費電力は 450W に達する[1]。\n"            # 数値が出典に無い
        "量子コンピューターで暗号が破られた[2]。\n"            # 出典と無関係
        "引用の無い文はここでは数えない。"
    )
    result = check_claims(report, sources)
    assert result["claims_checked"] == 3 and result["weak_claims"] == 2
    reasons = {item["sentence"][:12]: item for item in result["weak"]}
    assert any(item["missing_numbers"] == ["450"] for item in result["weak"])
    assert any(item["support"] < 0.15 and item["cited"] == [2] for item in result["weak"])
    note = weak_claims_note(result)
    assert "根拠の確認が弱い主張" in note and "450" in note
    assert check_claims("", sources)["supported_ratio"] == 1.0
    assert reasons


def test_synthesize_rewrites_weak_claims_once_and_keeps_the_better_report():
    """弱い文があれば一度だけ直させ、弱い文が減ったときだけ採る。残りは末尾に並べる。"""
    from app.workflows.deep_research import DeepAssessment, DeepPlan, _synthesize

    prompts = []

    async def complete(messages, *, max_tokens, response_format=None):
        prompt = messages[-1]["content"]
        prompts.append(prompt)
        if "支えられていない文" in prompt:
            draft = prompt.split("レポート:\n", 1)[1].split("\n\n根拠:", 1)[0]
            return draft.replace("999W", "300W")
        return "R9700 は 32GB の GDDR6 メモリを搭載し、消費電力は 999W である[1]。\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    report, metrics = run(_synthesize(
        "R9700", DeepPlan(objective="仕様", sub_questions=["メモリ", "電力"], search_queries=["r9700 spec", "r9700 memory"],
                          evaluation_criteria=["正確"], source_types=["web"]),
        [{"title": "R9700 の仕様", "url": "https://example.test", "source": "web",
          "snippet": "Radeon AI PRO R9700 は 32GB の GDDR6 メモリを搭載し、消費電力は 300W である。"}],
        DeepAssessment(sufficient=True, coverage_score=100), [], complete,
        max_context_chars=12000, max_report_tokens=32768,
    ))
    assert sum("支えられていない文" in p for p in prompts) == 1
    assert "999W" not in report and metrics["claims_revised"] is True and metrics["weak_claims"] == 0


def test_synthesize_writes_sections_in_parallel_and_keeps_order():
    """目的: 章の執筆が llm_parallel 本まで同時に走り、結果は入れた順に並び、1 章の失敗で全体が止まらない。
    根拠: 2026-12-02 利用者「DeepResearch が並列で使える LLM を 1 並列でしか使っていない」。"""
    from app.workflows.deep_research import DeepAssessment, DeepPlan, _synthesize

    plan = DeepPlan(objective="o", sub_questions=["q1", "q2"], search_queries=["q1", "q2"], evaluation_criteria=["c"], source_types=["web"])
    sources = [{"title": f"s{i}", "url": f"https://x{i}.test", "snippet": "text " * 50, "source": "web", "kind": "page"} for i in range(6)]
    active = peak = 0
    failed_once = False

    async def complete(messages, *, max_tokens, response_format=None):
        nonlocal active, peak, failed_once
        user = messages[-1]["content"]
        if "全面改稿" in user or "支えられていない" in user:
            raise RuntimeError("skip revise")
        title = user.split("「## ", 1)[1].split("」", 1)[0]
        if title == "調査範囲と方法" and not failed_once:
            failed_once = True
            raise RuntimeError("一度だけ失敗")   # 再試行で通る
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02 if title != "エグゼクティブサマリー" else 0.08)   # 先頭の章を一番遅くして順序を試す
        active -= 1
        return f"## {title}\n\n事実を確認した。[1][2][3][4][5][6]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def go(parallel):
        nonlocal peak
        peak = 0
        report, metrics = await _synthesize("q", plan, sources, DeepAssessment(), [], complete, llm_parallel=parallel)
        return report, metrics, peak

    r1, m1, p1 = run(go(1))
    r3, m3, p3 = run(go(3))
    assert p1 == 1 and p3 == 3
    assert r1 == r3                                   # 並列でも結果の並びは同じ
    assert r3.index("## エグゼクティブサマリー") < r3.index("## 調査範囲と方法") < r3.index("## 結論と次の行動")
    assert m3["completed_sections"] == 6


def test_synthesize_never_leaves_letter_citation_marks():
    """目的: 実レポートに混じった [RD]・[RA]・[R12] のような英字の出典の印を、生成の後処理で直す（[n] の数字だけにする）。
    評価: 統合の指示に英字を作らない決まりが入り、[R12] は [12]・番号の無い [RD] は消え、件数が metrics に残る。
    根拠: 2026-12-03 実レポート（EMI 遮蔽）で [RD]・[RA]・[RE] が混じり「存在しない出典 [100]」の判定も出た。"""
    from app.workflows.deep_research import DeepAssessment, DeepPlan, _synthesize

    prompts = []

    async def complete(messages, *, max_tokens, response_format=None):
        prompts.append(messages[0]["content"])
        return "## 章\n\n[RD]の薄膜は厚み 15 µm である[RD]。別の値は 81.5 dB である[R1]。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    report, metrics = run(_synthesize(
        "q", DeepPlan(objective="o", sub_questions=["a", "b"], search_queries=["q", "q2"], evaluation_criteria=["c"], source_types=["web"]),
        [{"title": "一次資料", "url": "https://example.test", "source": "web", "snippet": "evidence"}],
        DeepAssessment(sufficient=True, coverage_score=100), [], complete, max_context_chars=12000, max_report_tokens=32768,
    ))
    assert "[RD]" not in report and "[R1]" not in report and "[1]" in report
    assert metrics["stray_citation_marks"] == 18 and "英字を混ぜた印は作らない" in prompts[0]


def test_search_budget_preserves_followup_and_reports_actual_collection():
    from app.workflows.deep_research import run_deep_research

    async def simulate(**kwargs):
        calls = []

        def queries(n: int) -> list[str]:
            return [f"topic {n} item {i}" for i in range(6)]

        async def search(q, limit):
            calls.append(q)
            return [{"url": f"https://example.org/{len(calls)}", "title": q, "snippet": "example evidence " * 30}]

        async def fetch(url, limit):
            return "example evidence " * 50

        async def complete(messages, *, max_tokens, response_format=None):
            if (response_format or {}).get("name") == "deep_research_assessment":
                return json.dumps({"answers": [], "gaps": ["more"],
                                   "contradictions": [], "next_queries": queries(len(calls))})
            return "根拠の説明です。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

        result = await run_deep_research(
            "topic", complete=complete, web_search=search, academic_search=search, page_fetch=fetch,
            plan_override={"objective": "topic", "sub_questions": ["a", "b"], "search_queries": queries(0),
                           "source_types": ["web", "academic"]}, **kwargs)
        research = result["research"]
        assert len(calls) == research["search_calls"]
        return research

    old = run(simulate(max_search_calls=24))
    assert old["rounds"] == 2 and old["search_calls"] == 13
    assert any("探索で13回使用、検証用に11回確保、合計上限24回" in s for s in old["coverage_limits"])
    deep = run(simulate())
    assert deep["rounds"] == 4 and deep["search_calls"] == 36
    assert deep["search_budget"]["total"] == 48 and deep["stop"]["reason"] == "max_rounds"
    unverified = run(simulate(max_search_calls=24, verify=False))
    assert unverified["search_calls"] == 24 and unverified["search_budget"]["allocated"]["gap_fill"] == 0


def test_exhaustive_search_budget_and_custom_limit():
    import pytest
    from pydantic import ValidationError
    from app.workflows.chat_router import SearchBody
    from app.workflows.research_budget import TABLE, with_numbers
    from app.workflows.research_verify import BudgetLedger

    assert SearchBody(query="topic", max_search_calls=72).max_search_calls == 72
    with pytest.raises(ValidationError):
        SearchBody(query="topic", max_search_calls=73)
    assert with_numbers(TABLE["thorough", "auto"], calls=72).calls == 72
    for total in range(73):
        ledger = BudgetLedger(total)
        assert sum(ledger.alloc.values()) == total
        if 24 <= total <= 48:
            assert ledger.left("overview") == total - 11
            assert ledger.left("gap_fill") == 9 and ledger.left("contradiction") == 2
    assert BudgetLedger(72).left("overview") >= 55  # 下見 + 6周分
    assert BudgetLedger(72).left("gap_fill") == 13
    assert BudgetLedger(72).left("contradiction") == 3


def test_synthesis_progress_does_not_count_truncated_drafts_as_complete():
    from app.workflows.deep_research import DeepAssessment, DeepPlan, _synthesize

    async def incomplete(*_args, **_kwargs):
        return "## 章\n\n出力継続が必要です。[1]"

    observed = []
    _, metrics = run(_synthesize(
        "synthetic truncated", DeepPlan(objective="test", sub_questions=["a", "b"], search_queries=["q", "q2"]),
        [{"title": "Public frozen source", "url": "https://example.test", "source": "web", "snippet": "synthetic evidence"}],
        DeepAssessment(), [], incomplete, edit_pass=False, max_report_tokens=3072,
        section_progress=lambda n, d: observed.append((n, d)),
    ))
    assert observed == [(0, 6)] and metrics["completed_sections"] == 0


def test_synthesis_progress_requires_body_and_standalone_final_marker_without_changing_report():
    from app.workflows.deep_research import DeepAssessment, DeepPlan, SECTION_COMPLETE, _has_body, _synthesize

    for output, progress_count in [
        (SECTION_COMPLETE, 0),
        ("## 章\n\n" + SECTION_COMPLETE, 0),
        (SECTION_COMPLETE + "\n\n本文。[1]", 0),
        ("前半。[1]\n\n" + SECTION_COMPLETE + "\n\n後半。[1]", 0),
        ("本文。[1] " + SECTION_COMPLETE, 0),
        ("## 章\n\n本文。[1]\n" + SECTION_COMPLETE + "\n\n", 6),
    ]:
        async def complete(*_args, **_kwargs):
            return output

        observed = []
        write = _synthesize(
            "synthetic completion", DeepPlan(objective="test", sub_questions=["a", "b"], search_queries=["q", "q2"]),
            [{"title": "Public frozen source", "url": "https://example.test", "source": "web", "snippet": "synthetic evidence"}],
            DeepAssessment(), [], complete, edit_pass=False, max_report_tokens=3072,
            section_progress=lambda n, d: observed.append((n, d)),
        )
        if not _has_body(output):      # 完結の印だけで本文が無い章は「書けなかった章」（2026-12-23）。全部がそうなら調査は失敗
            with pytest.raises(RuntimeError):
                run(write)
            assert observed == [(0, 6)]
            continue
        report, legacy = run(write)
        assert observed == [(n, 6) for n in range(progress_count + 1)], output
        assert legacy["completed_sections"] == 6  # Legacy synthesis and its report are intentionally unchanged.
        assert SECTION_COMPLETE not in report or legacy["revised"]
