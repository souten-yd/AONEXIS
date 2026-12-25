"""Deep Research の文章の質の物差しと、数値の根拠（2026-12-03・利用者「根拠がない数値は載せたくない・文章の質を高めてほしい」）。LLM は使わない。

- 品質の物差し（report_metrics）: 重複率・出典の印の壊れ・根拠の無い数値の数（目標 0）・出典つきの文の割合・条件つき数値の割合・長さあたりの固有の事実。
- 根拠が要る数値かの決まり（is_evidence_number）と、その数値を含む主張の数え方。
"""
from __future__ import annotations

import re
from typing import Any

from app.workflows import research_numbers as rn


_CITE = re.compile(r"\[(\d{1,3})\]")
_STRAY = re.compile(r"\[R[A-Za-z]\d{0,3}\]|\[R\d{1,3}\]")
_SUMMARY_HEAD = re.compile(r"サマリー|要約|結論|まとめ|summary|conclusion", re.I)
_CONDITION = re.compile(r"周波数|厚[さみ]|測定|試料|条件|帯域|方式|規格|ASTM|IEEE|IEC|MIL-|frequency|thickness|method|band|[kMG]?Hz|GHz|µm|μm|nm", re.I)
UNGROUNDED = ("not_found", "unverifiable")   # 照合して根拠が見つからなかったもの（本文から外す対象）
UNCHECKED = "not_checked"                      # 時間の予算で照合しなかったもの（外さず「未照合」と出す。12/04 B0）


# ---- 文の取り出し ---------------------------------------------------------------------------------------
def fact_sentences(report: str) -> list[dict]:
    """本文の文（見出し・表・コード・「検証の結果」以降は除く）。各文は at/end（レポート中の位置）・section・clean（印を除いた文）を持つ。"""
    from app.knowledge import research
    from app.workflows.claim_check import _terms

    out: list[dict] = []
    section, pos, in_code = "", 0, False
    for line in report.splitlines(keepends=True):
        body = line.rstrip("\n")
        start = pos
        pos += len(line)
        stripped = body.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not stripped or stripped.startswith(("|", ">")):
            continue
        if stripped.startswith("#"):
            section = stripped.lstrip("# ").strip()
            if section == "検証の結果":
                break
            continue
        for at, sent in research.sentence_spans(body):
            clean = _CITE.sub("", _STRAY.sub("", sent)).strip(" 　-*#>")
            if len(clean) < 20:
                continue
            nums = frozenset(f"{x:g}" for x in rn.numbers_in(clean))
            quants = rn.extract_quantities(clean)
            out.append({"at": start + at, "end": start + at + len(sent), "line": start, "section": section, "text": sent, "clean": clean,
                        "cited": [int(n) for n in _CITE.findall(sent)], "nums": nums,
                        "qsig": frozenset((q.dimension, float(f"{q.si:.4g}")) for q in quants), "quants": quants, "terms": _terms(clean)})
    return out


def _same_fact(a: dict, b: dict) -> bool:
    from app.workflows.research_verify import DUP_DICE_BY_NUMBERS, DUP_DICE_MANY

    if a["nums"] != b["nums"] or a["qsig"] != b["qsig"] or not a["terms"] or not b["terms"]:
        return False
    thr = 0.8 if not a["nums"] else DUP_DICE_BY_NUMBERS.get(len(a["nums"]), DUP_DICE_MANY)
    return 2 * len(a["terms"] & b["terms"]) / (len(a["terms"]) + len(b["terms"])) >= thr


def find_duplicates(sents: list[dict]) -> list[tuple[dict, dict]]:
    """(残す文, 消す文) の組。サマリー・結論の章は比べない（要点の再掲は正当）。"""
    buckets: dict[tuple, list[dict]] = {}
    pairs: list[tuple[dict, dict]] = []
    for s in sents:
        if _SUMMARY_HEAD.search(s["section"]):
            continue
        group = buckets.setdefault((s["nums"], s["qsig"]), [])
        for kept in group:
            if _same_fact(kept, s):
                pairs.append((kept, s))
                break
        else:
            group.append(s)
    return pairs


# ---- 品質の物差し ---------------------------------------------------------------------------------------
def _locate(sents: list[dict], text: str, nums: set[str]) -> dict | None:
    """主張の文が、レポートのどの文か（数値が全部入っていて、語の重なりが最大・0.5 以上）。"""
    from app.workflows.claim_check import _terms

    terms = _terms(_CITE.sub("", text))
    best, score = None, 0.5
    for s in sents:
        if nums and not nums <= s["nums"]:
            continue
        if not s["terms"] or not terms:
            continue
        d = 2 * len(s["terms"] & terms) / (len(s["terms"]) + len(terms))
        if d >= score:
            best, score = s, d
    return best


_ABSENCE = re.compile(r"確認でき(?:て)?いない|見当たら|データ不足|不足し|限定的|不明|未確認|示されていない|報告が(?:ない|少)|根拠.{0,6}(?:ない|不十分)")
_BAND_DIMS = {"frequency"}
_PROPOSAL = re.compile(r"基準とする|合格基準|判定基準|を目標|目標値|設計目標|実施案|試作し|とすることを提案|許容(?:値|範囲)を.{0,6}とする")


def is_evidence_number(text: str) -> bool:
    """根拠が要る数値か。周波数だけの文（測定の帯域の説明）・「確認できていない」など不在を述べる文・提案する基準値や目標値の数値は対象にしない。"""
    clean = _CITE.sub("", text)
    quants = rn.extract_quantities(clean)
    if not quants or _ABSENCE.search(clean) or _PROPOSAL.search(clean):   # 提案する基準値・目標値はレポートが決める値で、世の中の事実ではない
        return False
    return any(q.dimension not in _BAND_DIMS for q in quants)


def ungrounded_numeric(claims: list[dict]) -> list[dict]:
    """根拠の無い数値を含む主張（根拠が要る数値があり、照合して判定が not_found・unverifiable。写しは代表と同じ扱いで全部数える）。
    時間切れで見終わっていないもの（not_checked）は含めない。unchecked_numeric で別に数える。"""
    return [c for c in claims if c.get("verdict") in UNGROUNDED and is_evidence_number(c["text"])]


def unchecked_numeric(claims: list[dict]) -> list[dict]:
    """時間の予算で照合が終わらなかった、根拠が要る数値を含む主張。本文には残し、検証の結果に「未照合」と出す。"""
    return [c for c in claims if c.get("verdict") == UNCHECKED and is_evidence_number(c["text"])]


def report_metrics(report: str, source_count: int, claims: list[dict] | None = None) -> dict:
    """品質の物差し。claims（検証の結果）があれば「根拠の無い数値の数」も出す。"""
    sents = fact_sentences(report)
    n = max(1, len(sents))
    dups = find_duplicates(sents)
    letters = len(_STRAY.findall(report))
    out_of_range = sum(1 for m in _CITE.findall(report) if not 1 <= int(m) <= source_count)
    numeric = [s for s in sents if s["quants"]]
    conditioned = [s for s in numeric if len({q.dimension for q in s["quants"]}) >= 2 or _CONDITION.search(s["clean"])]
    chars = len(report)
    out: dict[str, Any] = {
        "chars": chars, "sentences": len(sents), "duplicate_sentences": len(dups), "duplicate_rate": round(len(dups) / n, 3),
        "broken_citation_marks": letters + out_of_range, "stray_letter_marks": letters, "out_of_range_marks": out_of_range,
        "cited_sentence_ratio": round(sum(1 for s in sents if s["cited"]) / n, 3),
        "numeric_sentences": len(numeric),
        "conditioned_number_ratio": round(len(conditioned) / len(numeric), 3) if numeric else None,
        "unique_facts_per_1000_chars": round((len(sents) - len(dups)) / max(1, chars) * 1000, 2),
    }
    if claims is not None:
        left = 0
        for c in ungrounded_numeric(claims):
            if _locate(sents, c["text"], quantity_values(c["text"])):
                left += 1
        out["ungrounded_numbers"] = left
        out["unchecked_numbers"] = sum(1 for c in unchecked_numeric(claims) if _locate(sents, c["text"], quantity_values(c["text"])))
        from app.workflows import research_citations as rc

        out.update(rc.citation_scores(sents, claims))   # 引用の精度・再現（ALCE）。照合の結果の再利用だけ
    return out


def quantity_values(text: str) -> set[str]:
    """単位つきの数値の値（小さい整数も含む）。主張の文がレポートのどの文かを探すときに使う。"""
    return {f"{q.value:g}" for q in rn.extract_quantities(_CITE.sub("", text))}
