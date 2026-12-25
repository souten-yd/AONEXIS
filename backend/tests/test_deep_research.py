"""反復Deep Research、GitHub構造解析、CTX profileの回帰テスト。
2026-12-25: 章の続きを書かせる・弱い文を書き直させる・完結の印を数える試験は、その段がなくなったので消した（一覧の行ごとに根拠と照合する。test_research_check）。"""
import asyncio
import re

import pytest

from tests.research_fakes import ASPECTS, QUERIES, FakeLlm, FakeWeb, name_of, outside, page_text, research


def run(coro):
    return asyncio.run(coro)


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


def test_local_files_are_ranked_by_whole_words_of_the_question(tmp_path, monkeypatch):
    """目的: 手元のコードの調査で、問いの話題のファイルを読むこと。
    根拠: 問いを 2 字ずつに切り、「計画から」の「画か」「ら報」を珍しい語として重く数えていた。Deep Research の問いで遠隔操作や設定の画面のファイルを読んだ（2026-12-25 実測）。
    対象: local_research._words・_best_files。評価: 助詞をまたぐ切れ端は数えず、語のまとまりが合うファイルが先に来る。まとまりの無い問いでも選べる。"""
    from app.workflows import local_research

    assert local_research._words("Deep Research は、計画から報告までどう動くか") == {"deep", "research", "計画", "報告"}
    assert {"補助", "助金", "補助金額"} <= local_research._words("補助金額の決まり") and local_research._words("どうなっているか")
    (tmp_path / "remote.py").write_text("# 画から報を受け取り、で動く。画かと、ら報の一覧\n" * 9)
    (tmp_path / "steps.py").write_text("# 計画を立てて集め、最後に報告を書く\n")
    monkeypatch.setattr(local_research.files, "resolve", lambda path: tmp_path.resolve())
    own = [s["meta"]["path"] for s in local_research.inspect_local_project(str(tmp_path), "計画から報告までどう動くか", max_files=2)["sources"] if s["source"] == "Local code"]
    assert own[0] == "steps.py"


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
    from app.workflows.claim_check import check_claims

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
    assert check_claims("", sources)["supported_ratio"] == 1.0
    assert reasons


def _special(asked: list):
    """手元の資料と専用の台帳の偽物。"""
    async def search(kind, query, limit):
        asked.append(kind)
        return [{"title": f"{kind} {query} {i}", "url": "" if kind == "local_code" else f"https://{kind}{i}.test/{name_of(query)}", "source": kind, "snippet": page_text(f"{kind}{query}{i}")}
                for i in range(3)]
    return search


def test_deep_research_runs_multiple_rounds_and_source_portfolio():
    """目的: 足りない観点を 2 周目で調べ直し、選んだ情報源（特許・市場）にも聞く。画面の進み具合は、決めた鍵だけで段ごとの数を出す。"""
    asked: list[str] = []
    out = research(specialized_search=_special(asked), requested_source_types=["web", "patent", "market"], budget=None)
    metrics = [d["research_progress"] for _, _, d in out.events if "research_progress" in d]
    assert out.research["rounds"] == 2 and out.research["sources_discovered"] >= 20 and {"patent", "market"} == set(asked)
    assert {"stage": "strategy", "completed": 1, "total": 1, "unit": "steps"} in metrics
    budgets = [m for m in metrics if m.get("unit") == "search_calls"]
    assert budgets and all(0 <= m["completed"] <= m["total"] == out.research["search_budget"]["total"] for m in budgets)
    sections = [m for m in metrics if m["stage"] == "analysis" and m.get("unit") == "sections"]
    assert [m["completed"] for m in sections] == sorted(m["completed"] for m in sections) and sections[-1]["completed"] == sections[-1]["total"] == out.research["citation_metrics"]["section_count"]
    assert all(set(m) <= {"stage", "completed", "total", "unit"} for m in metrics)


def test_requested_local_sources_skip_web_search():
    """目的: 手元のコードだけを選んだら、計画の LLM が web と答えても Web を引かず、記録の情報源も手元のコードのまま。"""
    asked: list[str] = []
    out = research(web_search=outside, academic_search=outside, specialized_search=_special(asked), requested_source_types=["local_code"])
    assert set(asked) == {"local_code"} and out.research["plan"]["source_types"] == ["local_code"] and out.research["sources_selected"] >= 4


def test_writes_in_parallel_and_keeps_order():
    """目的: 書く・確かめる LLM が llm_parallel 本まで同時に走り、観点の並びは返ってきた順に左右されない。
    根拠: 2026-12-02 利用者「DeepResearch が並列で使える LLM を 1 並列でしか使っていない」。"""
    def go(parallel: int):
        class FirstIsSlow(FakeLlm):
            async def __call__(self, messages, **kwargs):
                await asyncio.sleep(0.1 if f"観点: {ASPECTS[0]}\n" in messages[-1]["content"] else 0.01)
                return await super().__call__(messages, **kwargs)

        # 資料は渡した物だけにする（検索の資料は、返ってきた順に番号が付く）
        given = [{"title": f"{q} の資料 {i}", "text": page_text(f"{q}{i}")} for i in range(3) for q in QUERIES]
        out = research(llm=FirstIsSlow(), llm_parallel=parallel, initial_sources=given, web=FakeWeb(count=0))
        return out.report, out.research["llm"]["max_concurrent"]

    (one, most_one), (three, most_three) = go(1), go(3)
    assert (most_one, most_three) == (1, 3) and one == three and [one.index(f"### {a}") for a in ASPECTS] == sorted(one.index(f"### {a}") for a in ASPECTS)


def test_letter_citation_marks_are_read_as_numbers_or_told():
    """目的: 実レポートに混じった英字の出典の印のうち、[R12] は番号として読んで [12] にする。どの資料も指さない [RD] は本文から消し、消した数を報告と記録に出す（黙って消さない）。
    根拠: 2026-12-03 実レポート（EMI 遮蔽）で [RD]・[RA]・[RE] が混じり「存在しない出典 [100]」の判定も出た。"""
    def marked(form: str):
        return lambda user: "\n".join(f"- {text}{form.format(n=n, s=s)}" for n, s, text in re.findall(r"(?m)^\[(\d+)\.(1)\] (.+)$", user))

    out = research(llm=FakeLlm(replies={"list": marked("[R{n}]")}))
    assert "[R" not in out.report and "[1]" in out.report and out.research["verification"]["citation_issues"]["total"] == 0
    out = research(llm=FakeLlm(replies={"list": marked("[RD][{n}.{s}]")}))
    letters = out.research["verification"]["citation_issues"]["letter"]
    assert letters > 0 and f"英字の印 {letters}" in out.report and "[RD]" not in out.report and "[1]" in out.report


@pytest.mark.parametrize("cap,verify", [(24, True), (72, True), (24, False)])
def test_search_calls_in_the_record_are_the_calls_that_were_made(cap, verify):
    out = research(max_search_calls=cap, verify=verify)
    record = out.research
    assert len(out.web.queries) == record["search_calls"] == record["search_budget"]["used"]["overview"] <= cap == record["search_budget"]["total"]
    assert set(QUERIES) <= set(out.web.queries)


def test_exhaustive_search_budget_and_custom_limit():
    from pydantic import ValidationError
    from app.workflows.chat_router import SearchBody
    from app.workflows.research_budget import TABLE, with_numbers
    from app.workflows.research_verify import BudgetLedger

    assert SearchBody(query="topic", max_search_calls=72).max_search_calls == 72
    with pytest.raises(ValidationError):
        SearchBody(query="topic", max_search_calls=73)
    assert with_numbers(TABLE["thorough", "auto"], calls=72).calls == 72
    for total in (0, 1, 24, 72):
        ledger = BudgetLedger(total)
        assert sum(ledger.take() for _ in range(80)) == total and ledger.snapshot()["used"] == {"overview": total}      # 使い切ったら断る
