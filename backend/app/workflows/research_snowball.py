"""Deep Research 段 2b: 引用のたどり（後方・前方の snowballing）と飽和の判定（設定 dr_snowball・既定 切）。

出典: Imozuru（MaryCache・MIT・github.com/MaryCache/imozuru）の考え方のみ（コードは写していない）。
評価: ~/ControlDeck-評価/DeepResearch-物差し/2026-12-06-Imozuru-分析.md §4。計画: docs/PLAN-deepresearch-product-level.md。

- 検索で得た学術の上位資料（DOI あり・質×関連の上位 SEEDS 件）から、OpenAlex で後方（参考文献）・前方（被引用）を各 PER_SIDE 件（1 ホップ）。
- 既知（URL・DOI・題名）を除き、research_relevance の関連判定を必ず通す。通った上位 MAX_ADD 件だけ資料に加える（LLM は増えない）。
- 飽和: 2 回目以降の実行で、候補のうち既知の割合が SATURATION 以上なら、取得済みの新規候補だけを審査して以後は実行しない。
- 守る資料・秘密の会話・外部調査の禁止では常に切（DOI・題名を OpenAlex へ送らない）。呼び出し側（deep_research）が検査する。
- OpenAlex の失敗で調査全体は落とさない（skipped_reason に残す）。
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any

SEEDS = 5               # たどりの起点にする上位資料の数
PER_SIDE = 10           # 起点ごとの後方・前方の件数
MAX_ADD = 6             # 1 回の調査で加える資料の上限
SATURATION = 0.7        # 候補のうち既知の割合がこれ以上なら飽和（Imozuru の仮の目安・測りながら調整）
MIN_RELEVANCE = 0.3     # 関連（0〜1・起点の資料と一緒に正規化）がこれ未満の候補は捨てる
PARALLEL = 3

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>?#]+", re.I)
Links = Callable[[str, int], Awaitable[dict[str, list[dict]]]]


# Provisional operator settings for opt-in citation search; unchanged when off.
# A seed expansion uses at most three OpenAlex requests. Limits are per job.
POLICY_LIMITS = {
    "dr_snowball_rounds": (1, 8, 3),
    "dr_snowball_seeds": (1, 12, 8),
    "dr_snowball_per_side": (3, 50, 25),
    "dr_snowball_add": (1, 40, 12),
    "dr_snowball_seed_budget": (1, 40, 15),
    "dr_snowball_seconds": (10, 180, 60),
}


@dataclass(frozen=True)
class Policy:
    rounds: int
    seeds: int
    per_side: int
    max_add: int
    seed_budget: int
    seconds: int


def policy_from_limits(limits: dict) -> Policy:
    return Policy(*(max(lo, min(hi, int(limits.get(key, default))))
                    for key, (lo, hi, default) in POLICY_LIMITS.items()))


def doi_of(source: dict) -> str:
    """資料の DOI（URL か meta.doi から。小文字・末尾の記号を除く）。無ければ空。"""
    meta = source.get("meta") if isinstance(source.get("meta"), dict) else {}
    for text in (source.get("url"), meta.get("doi")):
        m = DOI_RE.search(str(text or ""))
        if m:
            return m.group(0).rstrip(".,;)").lower()
    return ""


def canonical_public_doi(source: dict) -> str:
    """A DOI embedded in an unrelated link is not a seed in calibrated mode."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(str(source.get("url") or ""))
        if u.scheme != "https" or u.netloc != "doi.org" or u.query or u.fragment:
            return ""
        candidate = u.path.removeprefix("/")
        return candidate.lower() if DOI_RE.fullmatch(candidate) else ""
    except ValueError:
        return ""


def _title_key(title: str) -> str:
    return re.sub(r"\W+", "", str(title or "").casefold())[:200]


def is_eligible(query_is_academic: bool, academic_enabled: bool, sources: list[dict]) -> bool:
    """動かす条件: 学術の問い（学術系が有効）か、DOI つきの資料がある。"""
    return (query_is_academic and academic_enabled) or any(doi_of(s) for s in sources)


def new_state() -> dict[str, Any]:
    return {"ran": False, "runs": 0, "added": 0, "backward": 0, "forward": 0, "saturated": False, "skipped_reason": "",
            "overlap": None, "relevance_method": None, "seeded": set()}


class LinkBatch(dict):
    """Only non-sensitive counters on the transport result, not source data."""
    http_attempts: int = 0
    provider_errors: int = 0
    truncated_backward: bool = False


def record(state: dict) -> dict:
    """research.snowball に載せる形（集合は載せない）。"""
    return {k: v for k, v in state.items() if k != "seeded"}


async def run_once(query: str, sources: list[dict], state: dict, *, links: Links, key_of: Callable[[dict], str],
                   embed=None, ranker=None, seeds: int = SEEDS, per_side: int = PER_SIDE, max_add: int = MAX_ADD,
                   saturation: float = SATURATION, min_relevance: float = MIN_RELEVANCE,
                   policy: Policy | None = None, eligible_keys: set[str] | None = None, source_slots: int = 120) -> list[dict]:
    """1 回のたどり。加える資料（正規化前の dict: title・snippet・url・meta）を返す。state を更新する。
    sources=今ある資料全部（既知の判定にも使う）・key_of=資料の同一性の key。失敗は skipped_reason に残して空を返す。"""
    from app.workflows import research_relevance as rr

    if state["saturated"] or state["skipped_reason"] == "openalex_failed":      # 飽和後・OpenAlex が全滅した後は動かさない
        return []
    if policy is not None:
        state["policy"] = asdict(policy)
        if state["runs"] >= policy.rounds:
            state["skipped_reason"] = "round_budget"
            return []
        seeds = min(policy.seeds, policy.seed_budget - state.get("seed_attempts", 0))
        if seeds <= 0:
            state["skipped_reason"] = "seed_budget"
            return []
        seconds_left = policy.seconds - state.get("fetch_seconds", 0.0)
        if seconds_left <= 0:
            state["skipped_reason"] = "time_budget"
            return []
        per_side, max_add = policy.per_side, policy.max_add
    max_add = min(max_add - state["added"], source_slots)
    if max_add <= 0:
        state["skipped_reason"] = "source_pool_capacity" if source_slots <= 0 else "max_added"
        return []
    known_keys: set[str] = set()
    for s in sources:
        known_keys |= {key_of(s), _title_key(s.get("title")), "doi:" + doi_of(s) if doi_of(s) else ""}
    known_keys.discard("")
    with_doi = []
    unique_dois = set()
    for s in sources:
        doi = canonical_public_doi(s) if policy is not None else doi_of(s)
        if doi and doi not in state["seeded"] and doi not in unique_dois and (eligible_keys is None or key_of(s) in eligible_keys):
            unique_dois.add(doi)
            with_doi.append(s)
    if not with_doi:
        state["skipped_reason"] = "no_new_seeds" if state["runs"] else "no_seeds"
        return []
    try:
        await rr.rank(query, with_doi, embed, ranker)
        seed_list = sorted(with_doi, key=lambda x: -rr.rank_key(x))[:seeds]
    except Exception:  # noqa: BLE001  関連判定の失敗で調査は止めない
        state["skipped_reason"] = "rank_failed"
        return []
    sem = asyncio.Semaphore(PARALLEL)

    async def fetch(seed: dict) -> dict[str, list[dict]] | None:
        async with sem:
            try:
                return await links(canonical_public_doi(seed) if policy is not None else doi_of(seed), per_side)
            except Exception:  # noqa: BLE001  OpenAlex の失敗（混雑・オフライン調査・404）は起点ごとに無視
                return None

    before = asyncio.get_running_loop().time()
    if policy is None:
        results = await asyncio.gather(*(fetch(s) for s in seed_list))
    else:
        jobs = [asyncio.create_task(fetch(s)) for s in seed_list]
        state["seed_attempts"] = state.get("seed_attempts", 0) + len(jobs)
        try:
            done, pending = await asyncio.wait(jobs, timeout=seconds_left)
            results = [task.result() if task in done else None for task in jobs]
            if pending:
                state["time_limited"] = True
        finally:
            for task in jobs:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        state["fetch_seconds"] = state.get("fetch_seconds", 0.0) + (asyncio.get_running_loop().time() - before)
    failures = sum(r is None for r in results)
    state["seed_failures"] = state.get("seed_failures", 0) + failures
    side_errors = sum(getattr(r, "provider_errors", 0) for r in results if r is not None)
    state["provider_side_errors"] = state.get("provider_side_errors", 0) + side_errors
    transport_measured = not failures and all(isinstance(r, LinkBatch) for r in results)
    if transport_measured and state.get("http_attempts_known", True):
        state["http_attempts"] = state.get("http_attempts", 0) + sum(r.http_attempts for r in results)
    else:
        state["http_attempts_known"] = False
        state["http_attempts"] = None
    for s, r in zip(seed_list, results):
        if r is not None:
            state["seeded"].add(canonical_public_doi(s) if policy is not None else doi_of(s))
    if all(r is None for r in results):
        state["skipped_reason"] = "time_budget" if state.get("time_limited") else "openalex_failed"
        return []
    state["ran"] = True
    state["runs"] += 1
    state["skipped_reason"] = ""
    candidates: list[dict] = []
    seen: set[str] = set()
    known = 0
    total = 0
    for result in results:
        for side in ("backward", "forward"):
            for item in (result or {}).get(side, [])[:per_side]:
                if not str(item.get("title") or "").strip():
                    continue
                state[side] += 1
                item = {**item, "meta": {**(item.get("meta") or {}), "snowball": side}}
                keys = {key_of(item), _title_key(item["title"])} | ({"doi:" + d} if (d := doi_of(item)) else set())
                keys.discard("")
                if keys & seen:          # この回の中の重複（複数の起点が同じ物を指す）は数えない
                    continue
                total += 1
                if keys & known_keys:
                    known += 1
                    seen |= keys
                    continue
                seen |= keys
                candidates.append(item)
    overlap = round(known / total, 3) if total else 0.0
    state["overlap"] = overlap
    state["unique_candidates"] = state.get("unique_candidates", 0) + total
    state["new_candidates"] = state.get("new_candidates", 0) + len(candidates)
    # High duplication is diagnostic only in calibrated mode. Index errors and
    # result truncation must not masquerade as evidence of saturation.
    if policy is None and state["runs"] >= 2 and total and overlap >= saturation:
        # The stop applies to future hops, not to new results already paid for.
        state["saturated"] = True
    def finish(added_count: int, relevant_count: int) -> None:
        if policy is None:
            return
        truncated = (any(getattr(r, "truncated_backward", False) for r in results)
                     or any(len((r or {}).get(side, [])) >= per_side for r in results for side in ("forward", "backward")))
        complete = not failures and not side_errors and not truncated
        # Zero eligible results across two successful non-empty rounds is a
        # marginal-yield signal, never proof no other sources exist.
        stale = (state.get("zero_gain_rounds", 0) + 1) if complete and total and not added_count else 0
        state["zero_gain_rounds"] = stale
        state["saturated"] = stale >= 2
        if state["saturated"]:
            state["skipped_reason"] = "zero_marginal_gain"
        state.setdefault("round_metrics", []).append({
            "seeds_attempted": len(seed_list), "failed_seeds": failures, "provider_side_errors": side_errors, "unique_candidates": total,
            "known_candidates": known, "new_candidates": len(candidates), "relevant_candidates": relevant_count,
            "added": added_count, "possibly_truncated": truncated,
        })

    if not candidates:
        finish(0, 0)
        return []
    # 関連判定: 起点の資料と一緒に正規化し（候補だけだと最下位が必ず 0・最上位が必ず 1 になる）、候補だけを閾値で絞る
    pool = [dict(c) for c in candidates]
    anchors = [dict(s) for s in seed_list]
    method = await rr.rank(query, pool + anchors, embed, ranker)
    state["relevance_method"] = method
    keep = [c for c in pool if c.get("relevance", 0) >= min_relevance]
    keep.sort(key=lambda x: -rr.rank_key(x))
    added = []
    for c in keep[:max_add]:
        original = candidates[pool.index(c)]
        added.append({**original, "meta": {**original["meta"], "relevance": c.get("relevance"), "quality": c.get("quality")}})
    state["added"] += len(added)
    finish(len(added), len(keep))
    return added
