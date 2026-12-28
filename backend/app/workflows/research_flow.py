"""調査の 1 本の流れ（設計: docs/design-research-renewal.md §2.2）。

計画 → 集める → 見つける → もう一度集める → 書く・確かめる → まとめる、を順に呼ぶだけの部品。中身は、それぞれの部品が持つ:
research_outline（計画）・research_sources（どこを探すか）・research_gather（流れ作業で集める）・research_discover（足りない観点と新しい言葉）・
research_broad（観点ごとに書く）・research_check（根拠の文と照らす）・research_compare（表）・research_concepts（つながりの図）。
表・図も、ここで集めて選んだ資料の文だけから組む（自分では検索しない）。

- 通信は、渡された関数と、出口の検査を通る検索の部品だけを使う。秘密の会話・守る資料では、呼び出し側が手元の情報源だけを渡す。
- どの段の失敗でも、そこまでに集めた資料で報告を書く。失敗した検索・時間切れは、報告の冒頭と記録に残す。
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from app.workflows import research_broad as rbroad
from app.workflows import research_budget as rbud
from app.workflows import research_compare as rcmp
from app.workflows import research_concepts as rcon
from app.workflows import research_discover as rdis
from app.workflows import research_gather as rg
from app.workflows import research_outline as ro
from app.workflows import research_shape as rshape
from app.workflows import research_sources as rs

logger = logging.getLogger("control_deck.deep_research")

SOURCE_TYPES = ("web", "academic", "github", "patent", "market", "direct", "rag", "local_code", "knowledge")
NEXT_PAGES = 0.75          # 2 周目に読むページの数（1 周目に対する割合）
REPOSITORIES = 2           # 構造まで見る GitHub のリポジトリの数（問いが名指しした物は 3 つまで）
WORDS_TITLE = "新しく見えてきたこと"
WORD_ROWS = 1               # 新しい言葉 1 つにつき、載せる行の数（それが何かを言う 1 行。値の話は、観点の一覧に載る）
WORD_SOURCES = 4           # 新しい言葉 1 つにつき、書く段へ渡す資料の数
FEW = 6                       # 1 つの観点に渡す資料の数の下限
ROWS = 2                      # 1 件の資料から書き出す行の数。1 行ずつだと、詳しい資料の中身（事例の理由と数値）がほとんど載らなかった（2026-12-25 実測）
MANY = 12               # 問い全体の検索で見つけた資料は、これより少ない観点を先に選んで渡す（1 観点の一覧は 12 行まで）
LOCAL_NEAR, LOCAL_ROWS = 6, 2      # 手元だけの調べで、1 つの観点に渡す資料の数と、1 件から書き出す行の数
RANK_BASE = 5      # 検索の順位を足し合わせるときの、1 位と 2 位の差のつけ方（小さいほど 1 位を重く見る）
URL_RE = re.compile(r"https?://[^\s<>()\]\[\"'ぁ-ん、。「」（）]+")      # 空白なしで続く「…を読んで」は含めない


class Meter:
    """LLM の呼び出しと段の進みを数え、画面へ知らせる。"""

    def __init__(self, progress: Any, started: float) -> None:
        self.progress, self.started, self.ledger = progress, started, None
        self.calls = self.active = self.most = 0
        self.roles: dict[str, int] = {}
        self.stages: list[dict] = []

    def count(self, role: str, complete: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
        from app.models_mgmt.thinking import strip_thinking

        async def call(*args: Any, **kwargs: Any) -> str:
            self.calls += 1
            self.active += 1
            self.roles[role] = self.roles.get(role, 0) + 1
            self.most = max(self.most, self.active)
            try:
                return strip_thinking(await complete(*args, **kwargs), json_reply=bool(kwargs.get("response_format")))
            finally:
                self.active -= 1
        return call

    def emit(self, phase: str, label: str, round_number: int = 0, **details: Any) -> None:
        from app.workflows.deep_research import _research_progress

        self.stages.append({"phase": phase, "t": round(time.monotonic() - self.started, 1), "llm_calls": self.calls})
        if self.progress:
            metric = _research_progress(phase, self.ledger, details)
            self.progress(phase, label, round_number, {**details, "llm_calls": self.calls, **({"research_progress": metric} if metric is not None else {})})


async def run(query: str, *, flow: rbud.Budget, complete: Any, web_search: Any, page_fetch: Any, specialized_search: Any = None,
              progress: Any = None, source_types: list[str] | None = None, initial_sources: list[dict] | None = None, max_evidence_chars: int = 90_000,
              llm_parallel: int = 1, verify: bool = True, verify_parallel: Any = None, plan_only: bool = False, plan_override: dict | None = None,
              plan_fallback: str = "", assumptions: list[str] | None = None, compare_allowed: bool = True,
              search_notes: list[str] | None = None, web_room: tuple[int, int] | None = None, resolve_oa: Any = None,
              primary_requested: bool = False) -> dict:
    """引数と戻り値の意味は deep_research.run_deep_research と同じ。flow は量（research_budget）で、呼び出し側が明示した数を反映した物。"""
    from app.workflows import deep_research as dr
    from app.workflows.research_source_quality import apply_quality, mark_single_source
    from app.workflows.research_verify import BudgetLedger

    started = time.monotonic()
    meter = Meter(progress, started)
    emit = meter.emit
    clock = rbroad.Clock(started, flow.limit_s - flow.shape_s if flow.limit_s else 0)
    shape_clock = rbroad.Clock(started, flow.limit_s)      # 表・図の段は、そのために空けた時間まで使う
    c_search = clock.wrap(meter.count("search", complete), rbroad.COLLECT_PART)
    c_shape = shape_clock.wrap(meter.count("shape", complete), 1.0)
    c_write, c_verify = meter.count("write", complete), meter.count("verify", complete)
    room = web_room or rs.WEB_ROOM
    ledger = meter.ledger = BudgetLedger(flow.calls)
    allowed = list(dict.fromkeys(t for t in source_types or () if t in SOURCE_TYPES)) or ["web", "academic", "github", "direct"]
    local = set(allowed) <= set(rs.LOCAL)      # 手元の資料・専用の台帳だけの調べ
    outside = not set(allowed) <= set(rs.OWN)      # 検索語が、この機械の外へ出る調べ

    # ---- 計画 ----
    emit("plan", "調査計画を作成中")
    fixed = [" ".join(str(a).split())[:200] for a in assumptions or [] if str(a).strip()][:5]      # 利用者が確かめた前提
    if plan_override:
        plan = dr.DeepPlan.model_validate(plan_override)
        outline = ro.from_plan(query, plan.model_dump())
    else:
        outline = await ro.make_outline(query, c_search, premises=fixed or None)
        plan = dr.DeepPlan.model_validate({**outline.plan_fields(allowed), "shape": rcmp.guess_shape(query)})
        plan_fallback = outline.fallback
    if plan_fallback:
        emit("plan_fallback", f"調査の計画を作れなかったため、固定の検索語で調べます（{plan_fallback}）", plan_fallback=plan_fallback)
    suggested = rbud.suggest(flow.shape, plan.shape, query)
    budget_record = rbud.record(flow, suggested)
    emit("style", f"調査: {rbud.LEVEL_TEXT[flow.level][0]}", style={k: budget_record[k] for k in ("level", "shape", "suggested")})
    emit("plan_ready", f"{len(outline.aspects)}個の観点を計画", details=plan.model_dump())
    if plan_only:      # 計画の確認: ここで止めて計画を返す。続きは plan_override で再開する
        return {"mode": "deep_plan", "plan": plan.model_dump(), "plan_fallback": plan_fallback, "sources": [], "budget": budget_record,
                "llm": {"calls": meter.calls, "by_role": meter.roles},
                **({"legacy_primary": True} if primary_requested else {})}

    # ---- 集める・見つける ----
    found: list[rdis.Discovery] = []
    frame: rcmp.Scope | None = None      # 表の対象と項目
    async with rg.Gatherer(rs.searcher(web_search, specialized_search, outline), page_fetch, clock=clock, part=rbroad.COLLECT_PART, emit=emit,
                           allow=ledger.take, papers=flow.papers, pool=flow.pool, resolve=resolve_oa) as gather:
        gather.add(initial_sources or [], rs.Ask("provided", query))
        gather.add([{"title": url, "url": url} for url in URL_RE.findall(query)], rs.Ask("direct", "direct URL"))
        asks = rs.first_asks(outline, allowed, room[0])
        await gather.collect(asks, pages=flow.fetch)
        asked = {a.aspect for a in asks if a.source == "web" or "web" not in allowed}      # 自分の検索語で引いた観点
        stop = "max_rounds"
        primary_extra = 0
        primary_retry = False
        for _ in range(1, max(1, flow.rounds)):
            emit("discover", "足りない観点と、問いに無かった大事な言葉を探しています", len(gather.rounds), pages=len(gather.texts))
            # 次の検索語は外へ出る。手元の資料（会話の資料・ナレッジ・コード）にある名前が混ざらないよう、外へ探しに行く調べでは、公開の資料だけを見て作る
            public = [s for s in gather.sources if not (outside and s["own"])]
            # LLM が読んでいる間に、名指しされた・見つかった GitHub の中身を見ておく
            seen, frame, _repos = await asyncio.gather(rdis.discover(outline, public, c_search, asked=gather.queries),
                                                       _frame(query, flow, public, c_search, frame), _repositories(query, outline, gather, allowed, clock))
            if local:      # 新しい言葉は、独立した複数のサイトに出ることで選ぶ。手元の資料だけでは、ただの部品の名前が並ぶ（実測）
                seen.words = []
            found.append(seen)
            emit("discovered", _discovered(seen), len(gather.rounds), words=[w.term for w in seen.words], gaps=[g["name"] for g in seen.gaps])
            unasked = [(a.query, i) for i, a in enumerate(outline.aspects) if i not in asked]
            again = [] if local or len(gather.rounds) > 1 else ro.in_own_words(outline, gather.queries)[:room[1] // 2]
            wanted = seen.wanted([u for u in unasked if u[1] not in {i for _, i in again}])
            if again:      # 残りの枠は、まだ引いていない観点と新しい言葉で分ける
                wanted = [*again, *_turns([w for w in wanted if w[1] >= 0], [w for w in wanted if w[1] < 0])]
            if frame and compare_allowed:      # 表の足りない所を、検索の本数の枠の半分まで（表を頼まれているので、まだ引いていない観点より後にはしない）
                wanted = _turns(rcmp.missing(frame, public, max(1, room[1] // 2)), wanted)
            asks = rs.next_asks(outline, wanted, allowed, gather.queries, room[1])
            # The discovery model's empty gaps do not attest original sources.
            # Only explicit public primary intent can use spare bounded searches.
            # The extra queries are plan-derived and pass the existing provider,
            # ledger, round and collection deadline gates.
            extra_room = min(rs.PRIMARY_EXTRA_TOTAL - primary_extra, rs.PRIMARY_EXTRA_ROUND, room[1], ledger.left())
            if primary_requested and outside and not local and (not asks or primary_retry):
                extra = rs.primary_asks(outline, allowed, gather.searches, room=extra_room)
                if extra:
                    asks = extra
                    primary_extra += len(extra)
            asked |= {a.aspect for a in asks}
            if clock.over(rbroad.COLLECT_PART):
                stop = "time_limit"
                break
            if not asks or ledger.left() <= 0:
                stop = "search_budget" if asks else "no_new_queries"
                break
            last = await gather.collect(asks, pages=max(1, round(flow.fetch * NEXT_PAGES)))
            primary_retry = not last.new and not last.failed
            if primary_retry:
                remaining = min(rs.PRIMARY_EXTRA_TOTAL - primary_extra, rs.PRIMARY_EXTRA_ROUND, room[1], ledger.left())
                if primary_requested and outside and not local and remaining > 0 and rs.primary_asks(outline, allowed, gather.searches, room=remaining):
                    continue  # bounded by flow.rounds; a duplicate is not proof of sufficiency
                stop = "no_new_sources"
                break
        await gather.settle()
    limits = [*([f"調査の計画を作れず、固定の検索語で調べた（{plan_fallback}）"] if plan_fallback else []), *gather.limits, *dict.fromkeys(search_notes or ())]
    limits += [f"新しい言葉を探せなかった（{d.failed}）" for d in found if d.failed]
    limits += ["検索の回数の上限に達したため、残りの検索語は調べていない"] if stop == "search_budget" else []
    usable = [s for s in gather.sources if s["snippet"].strip()]
    if not usable:
        raise RuntimeError("Deep Researchで根拠を取得できませんでした" + _why_empty(gather.searches))
    web = [s for s in gather.searches if s["provider"] == "web"]
    web_failed = [s for s in web if s["failed"]]

    # ---- 書く・確かめる ----
    quality = apply_quality(usable)
    selected = _nearest(usable)[:flow.sources or 36] if local else dr._select_evidence(usable, max_sources=flow.sources or 36)
    words = _words(found)
    rounds = len(gather.rounds)
    emit("synthesize", f"{len(selected)}件の根拠からレポートを統合", rounds)
    lanes = max(1, verify_parallel() if callable(verify_parallel) else (verify_parallel or llm_parallel))
    checker = None
    if verify:
        from app.workflows import research_keys
        from app.workflows.research_check import Checker

        cap = 60.0 * research_keys.limits()["verify_minutes"]
        checker = Checker(selected, c_verify, parallel=lanes, budget_s=clock.within(min(cap, flow.verify_s or cap)),
                          emit=lambda phase, label, **d: emit(phase, label, rounds, **d))
    gaps = [g["name"] for g in (found[-1].gaps if found else [])]
    assessment = dr.DeepAssessment(gaps=gaps)
    report, metrics = await rbroad.write(
        query, plan, selected, assessment, limits, c_write, clock=clock, full_chars=flow.full_chars, max_context_chars=max_evidence_chars,
        failed_queries=[s["query"] for s in web_failed], llm_parallel=llm_parallel, checker=checker, groups=group(outline, selected, words, local=local),
        section_progress=lambda done, total: emit("synthesize_sections", "レポートの章を作成", rounds, sections_done=done, sections_total=total),
        section_missing=lambda done, total, items: emit("synthesize_missing", "書けなかった章: " + "、".join(m["title"] for m in items), rounds,
                                                        sections_done=done, sections_total=total, sections_missing=[m["title"] for m in items]),
        section_ready=lambda title, text: emit("section_ready", f"「{title}」を書きました", rounds, title=title, text=text))

    # ---- 形 ---- 照合の仕上げの前に作る。値・関係も同じ照合に通し、「検証の結果」に数える
    from app.workflows.research_check import Checker

    judge = checker or Checker(selected, c_verify, parallel=lanes)
    if flow.limit_s:      # 本流の照合の時間を使い切っていても、形のために空けた時間を使う
        judge.budget_s, judge.left = None, shape_clock.left
    if frame and len(frame.things) < 2 and any(s["own"] for s in gather.sources):      # 公開の資料だけでは対象が決まらなかった。もう外へは探しに行かないので、手元の資料も見て決め直す
        frame = None
    frame = await _frame(query, flow, gather.sources, c_shape, frame)
    try:
        table, comparison, compare_record = await _table(query, flow, plan, suggested, frame, judge, c_shape, emit, rounds)
        picture, graph, dig_record = await _graph(query, flow, suggested, outline, words, judge, c_shape, emit, rounds)
    finally:
        judge.stop()
    verification = None
    if checker:
        emit("verify_claims", "主張を引用先の本文と照合", rounds)
        report, selected, verification = await _verified(checker, report, metrics, ledger)
    apply_quality(selected)
    report, single = mark_single_source(report, selected)
    report = rshape.place(report, table or picture)
    report = _notices(report, clock.hit or shape_clock.hit, flow, metrics, plan, plan_fallback, len(web), len(web_failed))
    if primary_requested:
        report = "> 一次資料の優先指定は引き継ぎました。観点ごとに一次資料が根拠になっているかは未確認です。一次資料による充足は確認できていません。\n\n" + report
    emit("verify", f"引用coverage {metrics['citation_coverage'] * 100:.0f}% · 出典の支え "
         f"{metrics.get('supported_ratio', 1.0) * 100:.0f}%（弱い主張 {metrics.get('weak_claims', 0)}件）", rounds, metrics=metrics)
    return {
        "mode": "deep", "report": report, "sources": selected, "sub_questions": plan.sub_questions, "comparison": comparison, "dig_graph": graph,
        "research": {
            "rounds": rounds, "search_calls": ledger.used, "sources_discovered": len(gather.sources), "sources_selected": len(selected),
            "repositories_inspected": sum(s["source"].startswith("GitHub:") for s in gather.sources),
            "coverage": assessment.model_dump(), "citation_metrics": metrics, "coverage_limits": limits[:30],
            "searches": {"web": {"total": len(web), "failed": len(web_failed)}}, "plan": plan.model_dump(), "plan_fallback": plan_fallback,
            "verification": verification, "search_budget": ledger.snapshot(), "single_source": single, "source_quality": quality,
            "discovery": {"words": [vars(w) for w in words], "rounds": [d.record() for d in found]},
            "gather": [dataclasses.asdict(r) for r in gather.rounds],
            "intent": {"adopted": plan.intent} if plan.intent else None, "compare": compare_record, "dig": dig_record, "budget": budget_record,
            # 意図の記録だけ。公式 URL・種別などで一次資料の到達を認定しない。
            **({"primary_intent": {"status": "unverified"}} if primary_requested else {}),
            "stop": {"reason": stop}, "llm": {"calls": meter.calls, "max_concurrent": meter.most, "parallel": llm_parallel, "by_role": meter.roles},
            "stage_log": meter.stages[:120], "elapsed_s": round(time.monotonic() - started, 1),
        },
    }


# ---- 集める ----

async def _repositories(query: str, outline: ro.Outline, gather: rg.Gatherer, allowed: list[str], clock: rbroad.Clock) -> None:
    """GitHub のリポジトリの中身。問いが名指しした物と、技術の問いで見つかった物だけを見る。"""
    if "github" not in allowed:
        return
    from app.workflows.github_research import extract_repositories, inspect_repository

    named = extract_repositories([query], 3)
    known = {s["url"] for s in gather.sources if s["source"].startswith("GitHub:")}
    seen = extract_repositories([s["url"] for s in gather.sources if not s["own"]], REPOSITORIES) if "tech" in outline.kinds else []
    repos = [r for r in dict.fromkeys([*named, *seen]) if not any(f"/{r[0]}/{r[1]}".casefold() in u.casefold() for u in known)][:3]
    if not repos:
        return
    if gather.emit:
        gather.emit("github", f"GitHubリポジトリ {len(repos)}件の構造を解析", len(gather.rounds))
    for repo, result in zip(repos, await clock.gather([inspect_repository(*repo, query) for repo in repos], rbroad.COLLECT_PART)):
        if isinstance(result, BaseException):
            gather.limits.append(f"GitHub「{repo[0]}/{repo[1]}」: {'時間の上限' if isinstance(result, asyncio.TimeoutError) else type(result).__name__}")
            continue
        gather.limits += [str(e) for e in result.get("errors", [])]
        pages: dict[str, dict] = {}      # 同じ URL の物（概要・構造・索引）は 1 件にまとめる
        for item in result.get("sources", []):
            page = pages.setdefault(item["url"], {**item, "source": f"GitHub: {repo[0]}/{repo[1]}", "snippet": ""})
            page["snippet"] = f"{page['snippet']}\n\n{item.get('snippet') or ''}".strip()
        gather.add(list(pages.values()) if repo in named else list(pages.values())[:1], rs.Ask("github", query), len(gather.rounds))


def _discovered(seen: rdis.Discovery) -> str:
    if seen.failed:
        return "新しい言葉を探せなかったため、足りない観点だけを調べ足します"
    return "見つけた言葉: " + "・".join(w.term for w in seen.words) if seen.words else "足りない観点を調べ足します"


def _words(found: list[rdis.Discovery]) -> list[rdis.Word]:
    out: dict[str, rdis.Word] = {}
    for word in (w for d in found for w in d.words):
        out.setdefault(word.term.casefold(), word)
    return list(out.values())


def _why_empty(searches: list[dict]) -> str:
    """1 件も集まらなかった理由。検索が断られただけのときに「資料が無い」と読ませない。"""
    web = [s for s in searches if s["provider"] == "web"]
    name, asked = ("Web 検索", web) if web else ("検索", searches)
    lost = [s for s in asked if s["failed"]]
    if not lost or len(lost) < len(asked):
        return ""
    if all(s["failed"] == rg.LATE for s in lost):
        return f"（時間の上限までに、{name}が 1 本も返りませんでした）"
    return f"（{name} {len(lost)} 本が全部断られた・失敗しました）"


# ---- 書く ----

def _nearest(sources: list[dict], aspect: int | None = None) -> list[dict]:
    """手元の資料を、検索での順位の良い順に並べる。何本もの検索で上に来た物ほど先。aspect を渡すと、その観点の検索と問い全体の検索だけで比べる。
    （手元には「サイトごとの上限」や「どの検索が先に返ったか」は意味が無い。最初の検索の順だけで選ぶと、話題そのもののファイルが落ちた: 2026-12-25 実測）"""
    def worth(source: dict) -> float:
        ranks = source.get("ranks") or {}
        return sum(1 / (RANK_BASE + r) for a, r in ranks.items() if aspect is None or a in (aspect, -1))

    return sorted(sources, key=lambda s: (aspect is None and s.get("round") != 0, -worth(s)))      # 利用者が渡した資料（周 0）は必ず残す


def group(outline: ro.Outline, sources: list[dict], words: list[rdis.Word], local: bool = False) -> list[rbroad.Group]:
    """観点ごとの資料の番号（1 始まり）と、新しい言葉の章。観点の検索で見つけた資料はそこへ、問い全体の検索の資料は語の重なる観点へ。
    資料の無い観点も残す（報告に「見つからなかった」と書く）。"""
    from app.workflows.claim_check import _terms

    of_word = {w.query: i for i, w in enumerate(words)}
    terms = [_terms(f"{a.name} {a.query}") for a in outline.aspects]
    groups: list[list[int]] = [[] for _ in outline.aspects]
    about: list[list[int]] = [[] for _ in words]
    rest = []
    for n, source in enumerate(sources, 1):
        if (at := of_word.get(source.get("query"))) is not None:
            about[at].append(n)
        elif 0 <= (aspect := source.get("aspect", -1)) < len(groups):
            groups[aspect].append(n)
        else:
            rest.append(n)
    for n in rest:
        own = _terms(f"{sources[n - 1].get('title', '')} {sources[n - 1].get('query', '')}")
        groups[max(range(len(groups)), key=lambda i: (len(groups[i]) < MANY, len(own & terms[i]), -len(groups[i])))].append(n)      # 1 観点に偏ると、そこだけ長く待つ
    have = [_terms(f"{s.get('title', '')} {s.get('snippet', '')}") for s in sources]
    spread = Counter(term for own in have for term in own)
    worth = [[sum(1 / spread[term] for term in t & own) for own in have] for t in terms]
    near = [sorted(range(1, len(sources) + 1), key=lambda n: (-w[n - 1], n)) for w in worth]
    # 半分を超える資料に出てくる語（問いの対象の名前など）は、観点に近い手がかりにならない
    close = [[n for n in order if any(spread[term] * 2 <= len(sources) for term in t & have[n - 1])] for t, order in zip(terms, near)]
    if local:      # 手元の資料は少なく長い。観点ごとに近い物を選び、同じ資料を何度でも使う
        number = {id(s): n for n, s in enumerate(sources, 1)}
        out = [rbroad.Group(a.name, sorted(number[id(s)] for s in _nearest(sources, i)[:LOCAL_NEAR]), each=LOCAL_ROWS, hint=a.query) for i, a in enumerate(outline.aspects)]
    else:          # 資料が足りない観点には、ほかの観点で集めた近い資料も渡す（関係が無ければ、書き手が「なし」と書く）
        out = [rbroad.Group(a.name, g + [n for n in more if n not in g][:max(0, FEW - len(g))], each=ROWS, hint=a.query) for a, g, more in zip(outline.aspects, groups, close)]
    keys = {s.get("key"): n for n, s in enumerate(sources, 1)}
    for at, word in enumerate(words):      # その言葉を見つけた元の資料も渡す
        roots = [keys[k] for k in word.sources if k in keys]
        about[at] = list(dict.fromkeys([*roots[:2], *about[at]]))[:WORD_SOURCES]
    numbers = list(dict.fromkeys(n for g in about for n in g))
    if numbers:
        names = "、".join(w.term for w in words)
        out.append(rbroad.Group(WORDS_TITLE, numbers, f"問いには出てこなかった言葉（{names}）の説明。1 つの言葉に 1 項目で、「言葉: それが何で、問いにどう関わるか」の形",
                                most=len(words) * WORD_ROWS + 1, chapter=lambda claims, line: _word_chapter(words, claims, line), trim=lambda rows: _word_rows(words, rows)))
    return out


def _word_rows(words: list[rdis.Word], rows: list[rbroad.Row]) -> list[rbroad.Row]:
    """新しい言葉の章に載せる行。言葉 1 つに WORD_ROWS 行まで。どの言葉も出てこない行は載せない。
    上限が無いと、「ビットマップヒープスキャン」の章に、ほぼ同じ文が 7 行並んだ（2026-12-25）。"""
    told: dict[str, int] = {}
    kept: list[rbroad.Row] = []
    for row in rows:
        if (word := _told_of(words, row[0])) and told.setdefault(word.term, 0) < WORD_ROWS:
            told[word.term] += 1
            kept.append(row)
    return kept


def _told_of(words: list[rdis.Word], text: str) -> rdis.Word | None:
    """文が説明している言葉。「特区民泊: 旅館業法の特例で…」は、旅館業法ではなく特区民泊の説明。"""
    head = re.split(r"[:：]", text, maxsplit=1)[0]
    return next((w for part in (head, text) for w in words if _names(w).search(part)), None)


def _word_chapter(words: list[rdis.Word], claims: list[dict], line: Callable[[dict], str]) -> str:
    """新しい言葉の章。言葉ごとに、それが何かを言う行を並べる。どの言葉も出てこない文は載せない。根拠の文で説明できなかった言葉は、名前だけを挙げる。"""
    told: dict[str, list[str]] = {w.term: [] for w in words}
    for claim in claims:
        if word := _told_of(words, claim["text"]):
            told[word.term].append(line(claim))
    rest = [term for term, rows in told.items() if not rows]
    return "\n\n".join(filter(None, [
        "> 問いにも計画にも無く、集めた資料の複数のサイトに出てきた言葉です。", "\n".join(row for rows in told.values() for row in rows),
        *([f"> 見かけたが、根拠の文で説明できなかった言葉: {'、'.join(rest)}"] if rest else [])]))


def _names(word: rdis.Word) -> re.Pattern[str]:
    """文の中でその言葉を見つける型。「Expert Choice (EC)」は、括弧の外の名前でも中の略でもよい。"""
    names = [n.strip() for n in re.split(r"[（()）]", word.term) if len(n.strip()) > 1] or [word.term]
    return re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])" for n in names), re.I)


async def _verified(checker: Any, report: str, metrics: dict, ledger: Any) -> tuple[str, list[dict], dict]:
    """照合を仕上げる。(報告, 資料, 記録)。照合の失敗で調査全体を落とさない。ただし未検証であることを残す。"""
    try:
        out = await checker.finish(report, missing_sections=metrics["missing_sections"], ledger=ledger)
    except Exception as exc:  # noqa: BLE001
        logger.exception("照合の仕上げに失敗しました")
        return report + "\n\n> 検証の段が失敗したため、このレポートは検証されていません。", checker.shelf.sources, {"status": "unverified", "error": type(exc).__name__}
    record = {
        "status": out["gate"]["status"], "blockers": out["gate"]["blockers"], "warnings": out["gate"]["warnings"], "claims_checked": len(out["claims"]),
        **{k: out[k] for k in ("counts", "stats", "health", "citation_issues", "budget", "internal_conflicts", "removed_numbers", "quality", "citation_audit",
                               "unit_suspects")},
        "new_sources": 0,
        # 全部の主張を残す（sid=元の文の ID・ref=最も支えた出典の番号。保存の主張と ID で結ぶ）
        "claims": [{k: c.get(k) for k in ("id", "sid", "at", "ref", "text", "cited", "verdict", "facets", "quote", "reasons", "flags", "derivation",
                                          "by", "dup_of", "per_source")} for c in out["claims"]],
    }
    if out.get("citation_stage"):
        record["citation_stage"] = out["citation_stage"]
    metrics["verification_status"] = record["status"]
    return out["report"], out["sources"], record


# ---- 形 ----

def _turns(first: list[Any], second: list[Any]) -> list[Any]:
    """2 つの並びを、交互に 1 つへ。"""
    return [x for i in range(max(len(first), len(second))) for x in (*first[i:i + 1], *second[i:i + 1])]


async def _frame(query: str, flow: rbud.Budget, sources: list[dict], complete: Any, known: rcmp.Scope | None) -> rcmp.Scope | None:
    """表の対象と項目。1 回だけ決める。表を選んでいなければ何もしない。"""
    return known or (await rcmp.scope(query, sources, complete, flow.entities) if flow.shape == "table" and flow.entities else None)


async def _table(query: str, flow: rbud.Budget, plan: Any, suggested: str, frame: rcmp.Scope | None, checker: Any, complete: Any, emit: Any,
                 rounds: int) -> tuple[str, dict | None, dict]:
    """表の段。(章, 表, 記録)。利用者が形に「表」を選んだときだけ動かし、ほかは勧めるだけ。"""
    record: dict = {"plan_shape": plan.shape, "ran": False}
    if frame is None:
        if suggested == "table":
            emit("compare_suggest", "複数の対象を並べて比べる問いです。結果の形を「表」にして調べ直すと、項目をそろえた表にできます", rounds)
        return "", None, record
    record["scope"] = frame.record()
    if len(frame.things) < 2 or not frame.items:
        return "", None, {**record, "skipped_reason": "no_entities"}
    emit("compare_cells", f"表を作っています（{len(frame.things)} 対象 × {len(frame.items)} 項目）", rounds)
    try:
        table = await rcmp.fill(query, frame, checker, complete)
        advice = await rcmp.advise(query, table, checker, complete) if table else ""
    except Exception as exc:  # noqa: BLE001  表の段の失敗で調査全体を落とさない
        logger.exception("表を作れませんでした")
        return "", None, {**record, "skipped_reason": f"error:{type(exc).__name__}"}
    if not table:
        return "", None, {**record, "skipped_reason": "no_evidence"}
    record.update(ran=True, skipped_reason="", stats=table["stats"])
    return f"## {rcmp.SECTION}\n\n{rcmp.render_markdown(table)}" + (f"\n\n### 用途別のおすすめ\n\n{advice}" if advice else ""), table, record


async def _graph(query: str, flow: rbud.Budget, suggested: str, outline: ro.Outline, words: list[rdis.Word], checker: Any, complete: Any, emit: Any,
                 rounds: int) -> tuple[str, dict | None, dict | None]:
    """つながりの図の段。(章, 図, 記録)。"""
    if flow.shape != "graph":
        if suggested == "graph":
            emit("dig_suggest", "仕組み・原理を問う問いです。結果の形を「つながりの図」にして調べ直すと、鍵の概念とそのつながりを図にできます", rounds)
        return "", None, None
    emit("dig_links", "資料の文から、言葉どうしのつながりを拾っています", rounds)
    try:
        graph = await rcon.build(query, checker, complete, words=[w.term for w in words], phrases=outline.phrases, most=flow.concepts)
    except Exception as exc:  # noqa: BLE001  図の段の失敗で調査全体を落とさない
        logger.exception("つながりの図を作れませんでした")
        return "", None, rcon.record(None, f"error:{type(exc).__name__}")
    return f"## {rcon.SECTION}\n\n{rcon.render_markdown(graph)}" if graph else "", graph, rcon.record(graph, "no_evidence")


# ---- 知らせ ----

def _notices(report: str, cut: bool, flow: rbud.Budget, metrics: dict, plan: Any, plan_fallback: str, web: int, web_failed: int) -> str:
    """途中でやめた所・失敗した所・置いた前提は、報告の冒頭で知らせる。"""
    rows = []
    if plan_fallback:
        rows.append(f"> 調査の計画を作れなかったため、固定の検索語で調べました（{' '.join(plan_fallback.split())}）。")
    if plan.intent.get("assumptions"):
        rows.append(ro.assumptions_section(plan.intent))
    if metrics["missing_sections"]:
        rows.append(f"> 書けなかった章: {'、'.join(m['title'] for m in metrics['missing_sections'])}。この報告はその章の内容を欠いています。"
                    "もう一度調べ直すか、別のモデルで試してください。")
    if web_failed:
        rows.append(f"> Web 検索 {web} 本中 {web_failed} 本が断られた・失敗したため、資料が少ない可能性があります。")
    if cut:
        rows.append(f"> 時間の上限（{flow.limit_s / 60:g} 分）に収めるため、途中でやめた所があります。そこまでに集めた資料と、書けた所・照合できた所までの報告です。")
    return "\n\n".join([*rows, report])
