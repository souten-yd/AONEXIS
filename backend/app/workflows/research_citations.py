"""DeepResearch の引用の正しさの物差しと、書いた後の出典の付け直し（2026-12-04）。

外部調査（ALCE・FACT・post-hoc citation）の考え方を、照合の結果の再利用だけで実装する。LLM の呼び出しは増やさない・決まりだけで動く。
- 引用の精度（citation precision）: 文に付いた引用 [n] のうち、その文の主張を支えているもの（照合で supported・partially_supported）の割合。
  引用 [n] の判定は、その文の主張の照合で出典 n に対して出た判定（claim["per_source"]）を使う。n が主張の引用先に入らず照合していないものは数えない。
- 引用の再現（citation recall）: 文の主張を支える資料（照合で supported になった出典）がある文のうち、その資料が引用されている文の割合。
- 付け直し（post-hoc citation）: 支えていない引用 [n]（照合が not_found・contradicted と判定）は外し、支える資料が他にあればそれへ付け替える。
  引用の無い文・支える資料が引用に入っていない文には、照合で supported だった資料の印を足す。照合していない文には付けない（推測で付けない）。
"""
from __future__ import annotations

import re
from typing import Any

SUPPORTING = ("supported", "partially_supported")   # 引用が文を支えるとみなす判定
REFUTING = ("not_found", "contradicted")             # 引用が文を支えていないとみなす判定（LLM が判定したときだけ）
_CITE = re.compile(r"\[(\d{1,3})\]")
MAX_ADD = 2   # 1 文へ足す出典の上限
JUDGED = ("llm", "match")   # 判定を信じる出所: LLM の照合・根拠の文だけで言い切れるかの決まり（research_match）


def claim_support(c: dict) -> dict[int, bool | None]:
    """主張の判定から、出典 n ごとの「支える（True）・支えない（False）・分からない（None）」。
    per_source（出典ごとの判定）があればそれ。無い古い記録は ref（最も支えた出典）と全体の判定から読む。照合の判定だけ信じる（by が JUDGED 以外は None）。"""
    out: dict[int, bool | None] = {}
    if c.get("by") not in JUDGED:
        return out
    per = c.get("per_source")
    if per:
        for k, v in per.items():
            out[int(k)] = True if v in SUPPORTING else False if v in REFUTING else None
        return out
    verdict, ref = c.get("verdict"), c.get("ref")
    if verdict in SUPPORTING and ref:
        out[int(ref)] = True
    elif verdict in REFUTING:
        for n in c.get("cited") or []:
            out[int(n)] = False
    return out


def strict_support(c: dict) -> set[int]:
    """主張を支える（verdict が supported で、出典の本文に引用が在った）出典の番号。付け直しの候補。部分的な支持は含めない。"""
    if c.get("by") not in JUDGED or c.get("verdict") != "supported" or "fabricated_quote" in (c.get("flags") or []):
        return set()
    per = c.get("per_source")
    if per:
        return {int(k) for k, v in per.items() if v == "supported"}
    return {int(c["ref"])} if c.get("ref") else set()


def attribute(sents: list[dict], claims: list[dict]) -> dict[int, list[dict]]:
    """主張 → 本文の文（sid の一致を先に、無ければ数値と語の重なりで探す）。返り値は 文の番号 → 主張の一覧。照合していない主張（not_checked）は除く。"""
    from app.knowledge import research
    from app.workflows import research_quality as rq

    by_sid: dict[str, int] = {}
    for i, s in enumerate(sents):
        by_sid.setdefault(research.claim_id(s["text"]), i)
    index = {id(s): i for i, s in enumerate(sents)}
    out: dict[int, list[dict]] = {}
    for c in claims:
        if c.get("verdict") == "not_checked":
            continue
        i = by_sid.get(c.get("sid") or "")
        if i is None:
            s = rq._locate(sents, c["text"], rq.quantity_values(c["text"]))
            i = index[id(s)] if s is not None else None
        if i is not None:
            out.setdefault(i, []).append(c)
    return out


def _sentence_status(s: dict, group: list[dict]) -> tuple[dict[int, str], set[int]]:
    """文の引用ごとの状態（supported・unsupported・unknown）と、文の主張を支える出典の集合。"""
    status: dict[int, str] = {}
    sup = [claim_support(c) for c in group]
    for n in s["cited"]:
        votes = [m[n] for m in sup if n in m]
        status[n] = "supported" if any(v is True for v in votes) else "unsupported" if votes and all(v is False for v in votes) else "unknown"
    evidence: set[int] = set()
    for c in group:
        evidence |= strict_support(c)
    return status, evidence


def citation_scores(sents: list[dict], claims: list[dict]) -> dict[str, Any]:
    """引用の精度・再現（ALCE の考え方）。分母が 0 なら None。"""
    grouped = attribute(sents, claims)
    judged = good = 0
    rec_den = rec_ok = 0
    for i, group in grouped.items():
        status, evidence = _sentence_status(sents[i], group)
        for n, st in status.items():
            if st != "unknown":
                judged += 1
                good += st == "supported"
        if evidence:
            rec_den += 1
            rec_ok += bool(evidence & set(sents[i]["cited"]))
    return {"citation_precision": round(good / judged, 3) if judged else None, "citations_judged": judged, "citations_supported": good,
            "citation_recall": round(rec_ok / rec_den, 3) if rec_den else None, "recall_sentences": rec_den, "recall_hit": rec_ok}


def fix_citations(report: str, claims: list[dict], source_count: int, *, drop: bool = True, add: bool = True, drop_sole: bool = False) -> tuple[str, dict]:
    """支えていない引用を外し（支える資料が他にあれば付け替え）、引用の無い文・支える資料が引用に入っていない文へ、照合で supported の資料を足す。
    drop_sole=False（既定）は、外すと文の引用が全部無くなり付け替える先も無い引用は残す（記録の unsupported_kept に数える）。
    根拠が見つからなかった判定が手元のモデルの取りこぼしのこともあり、出典の無い文を増やさないため。True なら全部外す。
    返り値は (直した本文, 記録)。記録は 前後の物差し・外した数・足した数・付け替えた文の数・変更の一覧。"""
    from app.workflows import research_quality as rq

    sents = rq.fact_sentences(report)
    before = citation_scores(sents, claims)
    grouped = attribute(sents, claims)
    edits: list[tuple[int, int, str]] = []
    changes: list[dict] = []
    removed = added = swapped = emptied = kept = 0
    for i, group in grouped.items():
        s = sents[i]
        status, evidence = _sentence_status(s, group)
        drop_ns = [n for n, st in status.items() if st == "unsupported"] if drop else []
        keep = [n for n in s["cited"] if n not in drop_ns]
        new_cited = list(keep)
        if add and evidence and not (evidence & set(keep)):
            ref_first = sorted(evidence, key=lambda n: (n not in {int(c["ref"]) for c in group if c.get("ref")}, n))
            new_cited += [n for n in ref_first if n not in new_cited and 1 <= n <= source_count][:MAX_ADD]
        gain = [n for n in new_cited if n not in s["cited"]]
        if drop_ns and not new_cited and not drop_sole:
            kept += len(drop_ns)
            drop_ns = []
        if not drop_ns and not gain:
            continue
        body = s["text"]
        for n in drop_ns:
            body = body.replace(f"[{n}]", "")
        body = body.rstrip() + "".join(f"[{n}]" for n in gain) if gain else body
        edits.append((s["at"], s["end"], body))
        removed += len(drop_ns)
        added += len(gain)
        swapped += bool(drop_ns and gain)
        emptied += bool(s["cited"] and not new_cited)
        changes.append({"text": s["clean"][:80], "removed": drop_ns, "added": gain})
    out = report
    for start, end, new in sorted(edits, key=lambda e: e[0], reverse=True):
        out = out[:start] + new + out[end:]
    after = citation_scores(rq.fact_sentences(out), claims) if edits else before
    return out, {"before": before, "after": after, "removed": removed, "added": added, "swapped_sentences": swapped,
                 "sentences_left_uncited": emptied, "unsupported_kept": kept, "changes": changes[:40]}
