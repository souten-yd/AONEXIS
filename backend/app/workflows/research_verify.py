"""Deep Research の照合の部品: 判定の値・LLM を使わない判定・報告の関門・保存への書き出し。

照合の順番（どの文を、いつ、何と照らすか）は research_check が持ち、ここの部品を呼ぶ。
- 判定は 7 値と、別々に持つ 4 つの値（支持度・出典の信頼性・技術的正確性・適用可能性）。形は調査の保存（knowledge/research.py）と同じにする。
- 決まりで分かる誤り（数値・物理式・出典の番号）は、LLM に聞かずに判定する（数値は research_numbers）。
- 重大な誤りが残れば、報告を確定せず「要確認」で返す（quality_gate）。
- BudgetLedger は、1 本の調査で頼んだ検索の回数を数える。
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.workflows import research_numbers as rn
from app.workflows.claim_check import _terms


VERDICTS = ("supported", "partially_supported", "contradicted", "derived", "inferred", "not_found", "unverifiable")
# 7 値に入らない明示の値: 検証の時間の予算を超えて LLM の照合まで進まなかった主張。「判定の無い主張が黙って残らない」ための印
NOT_CHECKED = "not_checked"
ALL_VERDICTS = VERDICTS + (NOT_CHECKED,)
# 重複とみなす語の重なり（Dice）。数値と単位が同じ主張どうしで、数値が多いほど（具体的なほど）緩く、数値が無い主張は厳しく
DUP_DICE_BY_NUMBERS = {0: 0.9, 1: 0.7, 2: 0.5}
DUP_DICE_MANY = 0.38
_SUPPORT_SCORE = {"supported": 1.0, "derived": 1.0, "partially_supported": 0.5, "inferred": 0.4}


class BudgetLedger:
    """検索の回数の台帳。頼む前に take() し、False なら頼まない。"""

    def __init__(self, total: int) -> None:
        self.total, self.used = total, 0

    def left(self) -> int:
        return self.total - self.used

    def take(self) -> bool:
        if self.left() <= 0:
            return False
        self.used += 1
        return True

    def snapshot(self) -> dict:
        """報告の記録（research.search_budget）。回数は集める段の 1 つだけ。"""
        return {"total": self.total, "allocated": {"overview": self.total}, "used": {"overview": self.used}}


# ---- 出典の信頼性の階層 ------------------------------------------------------------------------------------
_TIER_RULES = (
    ("standard", re.compile(r"\b(iso|iec|ieee|astm|jis|ansi|mil-std|en)\b[\s-]*\d|standards?\.|/std/", re.I)),
    ("paper", re.compile(r"doi\.org|arxiv|sciencedirect|springer|mdpi|nature\.com|wiley|acs\.org|pubmed|ieeexplore|iopscience|semantic ?scholar|openalex|journal", re.I)),
    ("vendor", re.compile(r"datasheet|data sheet|application note|\.co\.jp|\.com/products|technical (?:note|paper)|white ?paper", re.I)),
    ("blog", re.compile(r"blog|medium\.com|qiita|note\.com|reddit|wikipedia|stackexchange|forum|zenn", re.I)),
)
TIER_SCORE = {"standard": 1.0, "paper": 0.9, "vendor": 0.5, "blog": 0.3, "unknown": 0.4}


def source_tier(source: dict) -> str:
    if str(source.get("source") or "").startswith("academic"):
        return "paper"
    hay = f"{source.get('url', '')} {source.get('title', '')}"
    for tier, rule in _TIER_RULES:
        if rule.search(hay):
            return tier
    return "unknown"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


_CITE = re.compile(r"\[(\d{1,3})\]")


# ---- 数値・式の決まりの判定 ------------------------------------------------------------------------------
def derive_check(text: str) -> dict | None:
    """式で導ける主張なら derived の根拠を返す（銅の吸収損失・反射損失→反射率）。合わなければ None。"""
    qs = rn.extract_quantities(text)
    if rn._CU.search(text) and rn._ABSORPTION.search(text):
        lengths = [q for q in qs if q.dimension == "length"]
        freqs = [q for q in qs if q.dimension == "frequency"]
        dbs = [q for q in qs if q.dimension == "decibel"]
        if lengths and freqs and dbs:
            calc = rn.absorption_loss_db(lengths[0].si, freqs[0].si)
            if abs(dbs[0].value - calc) / calc <= 0.2:
                return {"formula": "SE_A≈8.686 t/δ, δ=sqrt(1/(π f μ σ))", "value": round(calc, 1), "unit": "dB"}
    if rn._REFLECTION_LOSS.search(text) and re.search(r"反射率|reflectance|電力反射", text):
        pcts = [q for q in qs if q.dimension == "percent"]
        dbs = [q for q in qs if q.dimension == "decibel"]
        if pcts and dbs:
            r = rn.reflectance_from_loss_db(dbs[0].value) * 100
            if abs(pcts[0].value - r) <= 3:
                return {"formula": "R = 1 - 10^(-SE_R/10)", "value": round(r, 1), "unit": "%"}
    return None


def _missing_condition(text: str) -> list[str]:
    """遮蔽効果などの dB の主張で、周波数・厚みが主張の中に無ければ条件の欠け。"""
    qs = rn.extract_quantities(text)
    if not any(q.dimension == "decibel" for q in qs) or re.search(r"反射率|比|倍", text) and not re.search(r"SE|遮蔽|shielding", text, re.I):
        return []
    miss = []
    if not any(q.dimension == "frequency" for q in qs) and not re.search(r"X-?band|Ku-?band|Ka-?band|帯", text, re.I):
        miss.append("frequency")
    if not any(q.dimension == "length" for q in qs):
        miss.append("thickness")
    return miss


# ---- 主張ごとの判定 ------------------------------------------------------------------------------------


def _heuristic(claim: dict, passages: str, full: str) -> tuple[str, str]:
    qs = [q for q in rn.extract_quantities(claim["text"])]
    own = _terms(claim["text"])
    overlap = len(own & _terms(passages)) / max(1, len(own)) if own else 0.0
    matched = [rn.values_match(q, full) for q in qs]
    if qs and all(matched) and overlap >= 0.1:
        return "supported", "数値が一致（LLM なしの判定）"
    if qs and any(matched):
        return "partially_supported", "一部の数値だけ一致（LLM なしの判定）"
    if not qs and overlap >= 0.3:
        return "partially_supported", "語の重なりのみ（LLM なしの判定）"
    return "not_found", "引用先に該当が見当たらない（LLM なしの判定）"


_RANK = {"supported": 5, "partially_supported": 4, "contradicted": 3, "inferred": 2, "not_found": 1}
FALLBACK_NOTE = "（LLM の呼び出しか JSON が失敗したため LLM なしの判定に落ちた）"


def _explain(verdict: str, reason: str, tried: list[tuple[int, str, int]]) -> str:
    """理由が空のまま残さない。どの出典の本文（何字）を見て、何が無かったかを書く。"""
    if reason.strip():
        return reason.strip()
    seen = "・".join(f"[{n}]「{title[:40]}」（{size} 字）" for n, title, size in tried[:4]) or "引用先"
    if verdict == "not_found":
        return f"出典 {seen} の本文を照合したが、主張の数値・語に当たる記述が見当たらなかった"
    return f"出典 {seen} の本文を照合した判定（LLM は理由を返さなかった）"


def _prejudge(claim: dict, sources: list[dict]) -> tuple[dict, dict[int, str] | None]:
    """LLM を使わずに決まる所まで進める。返り値 (res, usable)。usable が None なら res は決定済み
    （数値の誤り・式で導ける・引用先が無い・本文が無い）。usable があれば LLM の照合が要る（出典番号→本文）。
    決定論の検査（数値・物理式）はここで必ず走るので、後で時間切れの not_checked になる主張にも効く。"""
    text = claim["text"]
    res: dict[str, Any] = {"id": claim["id"], "sid": claim.get("sid", ""), "at": claim.get("at", -1), "text": text, "cited": claim["cited"],
                           "verdict": "not_found", "quote": "", "quote_ok": True, "reasons": [], "findings": [], "flags": [], "ref": None,
                           "by": "rule"}
    valid = [n for n in claim["cited"] if 1 <= n <= len(sources)]
    bad = [n for n in claim["cited"] if not 1 <= n <= len(sources)]
    if bad:
        res["flags"].append("invalid_citation")
        res["reasons"].append(f"存在しない出典 {bad}")
    findings = rn.check_sentence(text)
    res["findings"] = [f.as_dict() for f in findings]
    derived = derive_check(text)
    tier_scores = [TIER_SCORE[source_tier(sources[n - 1])] for n in valid]
    res["facets"] = {"support": 0.0, "source_reliability": max(tier_scores) if tier_scores else 0.0,
                     "source_tier": source_tier(sources[valid[0] - 1]) if valid else "none",
                     "technical_accuracy": "unchecked", "applicability": "ok"}
    missing = _missing_condition(text)
    if missing:
        res["facets"]["applicability"] = "conditions_missing"
        res["missing_conditions"] = missing
    if any(f.severity == "major" for f in findings):
        res["verdict"] = "contradicted"
        res["facets"]["technical_accuracy"] = "error"
        res["reasons"] += [f.message for f in findings if f.severity == "major"]
        return res, None
    if derived:
        res["verdict"] = "derived"
        res["facets"].update(support=1.0, technical_accuracy="ok")
        res["derivation"] = derived
        return res, None
    if findings or rn.extract_quantities(text):
        res["facets"]["technical_accuracy"] = "ok" if not findings else "unchecked"
    if not valid:
        res["verdict"] = "not_found"
        res["reasons"].append("引用先の出典の印が付いていない文のため、照合する先が無い" if not claim["cited"]
                              else "有効な引用先が無い（出典の番号が範囲外）")
        return res, None
    usable = {n: str(sources[n - 1].get("snippet") or "") for n in valid}
    usable = {n: t for n, t in usable.items() if len(t) >= 80}
    if not usable:
        res["verdict"] = "unverifiable"
        res["reasons"].append("引用先の本文が取得できていない（要旨だけ）")
        return res, None
    return res, usable


def _skip(res: dict, budget_s: float | None) -> dict:
    res["verdict"] = NOT_CHECKED
    res["by"] = "none"
    res["reasons"].append((f"検証の時間の予算（{budget_s / 60:g} 分）を超えたため、" if budget_s else "検証の予算を超えたため、")
                          + "引用先の本文との照合をしていない（数値・物理式の決定論の検査は済み）")
    return res


def _finish(res: dict, best: dict, best_no: int | None, tried: list[tuple[int, str, int]], fallback: bool,
            per_source: dict[int, str] | None = None) -> dict:
    if per_source:   # 引用先ごとの判定（引用の正しさの物差し用・LLM の呼び出しは増やさない。research_citations）
        res["per_source"] = {str(n): v for n, v in per_source.items()}
    res.update(verdict=best["verdict"], quote=best["quote"], ref=None if best["verdict"] == "not_found" else best_no,
               by="fallback" if fallback else "llm")
    res["reasons"].append(_explain(best["verdict"], best["reason"], tried))
    if best.get("miss"):
        res["missing_conditions"] = sorted(set(res.get("missing_conditions", []) + best["miss"]))
        res["facets"]["applicability"] = "conditions_missing"
    res["facets"]["support"] = _SUPPORT_SCORE.get(best["verdict"], 0.0)
    if best["verdict"] == "contradicted":
        res["facets"]["technical_accuracy"] = "error"
    return res


def _tried(sources: list[dict], usable: dict[int, str]) -> list[tuple[int, str, int]]:
    return [(n, str(sources[n - 1].get("title") or ""), len(t)) for n, t in usable.items()]


# ---- 重要度 ----------------------------------------------------------------------------------------------
_COMPARE = re.compile(r"比べ|比較|より(?:も)?(?:高|低|大|小|優|劣|薄|厚)|上回|下回|倍|優れ|劣る|vs\.?|versus|higher|lower|exceed", re.I)
_CONCLUDE = re.compile(r"推奨|べき|必要|結論|採用|選定|設計|優先|望まし|最適|recommend|should|must", re.I)
STRAY_MARK = re.compile(r"\[R[A-Za-z]\d{0,3}\]|\[R\d{1,3}\]")


def claim_priority(claim: dict) -> int:
    """検証の優先度（大きいほど先）。数値・比較・結論・設計への推奨を先に。"""
    text = _CITE.sub("", claim["text"])
    score = 0
    if rn.extract_quantities(text):
        score += 4
    elif re.search(r"\d", text):
        score += 1
    if _COMPARE.search(text):
        score += 2
    if _CONCLUDE.search(text):
        score += 2
    if claim.get("cited"):
        score += 1
    if claim.get("lead"):      # 冒頭の結論（いちばん読まれる所）
        score += 8
    return score


# ---- 出典の番号の崩れ ----------------------------------------------------------------------------------------
def citation_issues(report: str, source_count: int, removed: list[str] | None = None) -> dict:
    """英字の印（[RD]・[RA]・[R12]）と、範囲外の番号（[0]・[100]）を数える。生成側の誤り。removed は、本文から先に消した英字の印。"""
    letters = [*(removed or []), *STRAY_MARK.findall(report)]
    out_of_range = [int(n) for n in _CITE.findall(report) if not 1 <= int(n) <= source_count]
    return {"total": len(letters) + len(out_of_range), "letter": len(letters), "out_of_range": len(out_of_range),
            "examples": sorted(set(letters))[:6] + [f"[{n}]" for n in sorted(set(out_of_range))[:4]]}


# ---- 最終の品質の関門 ------------------------------------------------------------------------------------
CONTRADICTED_MANY = 5      # 誤りと判定して直した・削った主張がこの件数以上なら、レポート全体の確認を求める（blocker）
FALLBACK_BLOCK_RATIO = 0.2  # LLM の失敗で LLM なしの判定に落ちた主張の割合がこれ以上なら blocker


def llm_health(claims: list[dict]) -> dict:
    """LLM の照合が要った主張（重複の写しを除く）のうち、成功・失敗（LLM なしの判定に落ちた）の件数。"""
    own = [c for c in claims if not c.get("dup_of")]
    ok = sum(1 for c in own if c.get("by") == "llm")
    failed = sum(1 for c in own if c.get("by") == "fallback")
    return {"llm_ok": ok, "fallback": failed, "needed": ok + failed,
            "fallback_all": sum(1 for c in claims if c.get("by") == "fallback")}


def quality_gate(claims: list[dict], inconsistencies: list[dict], report_findings: list[dict], *, fixed: list[dict] | None = None,
                 health: dict | None = None, citation: dict | None = None, not_checked: int = 0,
                 missing_sections: list[dict] | None = None) -> dict:
    """重大な誤りがあれば確定しない。blockers は人に返す理由、warnings は直せなかった不足。
    claims = レポートに残っている主張。fixed = 誤りと判定して直した・削った主張（決定論も LLM も）。
    health = llm_health の結果（LLM の失敗の件数）。citation = citation_issues の結果。missing_sections = 書けなかった章（題と理由）。"""
    blockers: list[dict] = []
    for m in missing_sections or []:
        blockers.append({"kind": "missing_sections", "detail": f"「{m['title']}」の章を書けませんでした（{m['reason']}）"})
    doubtful: list[dict] = []      # 決まりの検査が疑わしいと見たが、読み違えかもしれないもの（severity=minor）。止めずに知らせる
    for item in inconsistencies:
        (doubtful if item.get("severity") == "minor" else blockers).append({"kind": "numeric_conflict", "detail": f"同じ比が {item['values']} 倍と書かれている"})
    for c in claims:
        if c["verdict"] == "contradicted":
            blockers.append({"kind": "contradicted", "id": c["id"], "detail": c["text"][:120]})
        if "fabricated_quote" in c["flags"] or "invalid_citation" in c["flags"]:
            blockers.append({"kind": "fabricated_citation", "id": c["id"], "detail": c["text"][:120]})
    for f in report_findings:
        (doubtful if f.get("severity") == "minor" else blockers).append({"kind": f["kind"], "detail": f["message"]})
    fixed = fixed or []
    if len(fixed) >= CONTRADICTED_MANY:
        blockers.append({"kind": "contradicted_many", "detail": f"誤りと判定した主張が {len(fixed)} 件（直すか削った）。レポート全体の数値と結論を確かめてください"})
    status = None
    if health and health["fallback"]:
        detail = f"LLM の呼び出しか JSON が失敗して LLM なしの判定に落ちた主張が {health['fallback']} 件（LLM の照合が要った {health['needed']} 件中）"
        if health["llm_ok"] == 0:
            status = "unverified"
            blockers.append({"kind": "llm_all_failed", "detail": "LLM の照合が全部失敗した。判定は LLM なしの語・数値の一致だけで、検証できていない。" + detail})
        elif health["fallback"] / health["needed"] >= FALLBACK_BLOCK_RATIO:
            blockers.append({"kind": "llm_fallback_many", "detail": detail})
    seen = set()
    uniq = []
    for b in blockers:
        key = (b["kind"], b.get("detail"))
        if key not in seen:
            seen.add(key)
            uniq.append(b)
    gaps = [c for c in claims if c["verdict"] in ("not_found", "unverifiable") or c["facets"]["applicability"] == "conditions_missing"]
    warnings = [{"kind": c["verdict"] if c["verdict"] != "supported" else "conditions_missing", "id": c["id"], "detail": c["text"][:120]} for c in gaps[:30]]
    extra: list[dict] = [{**d, "detail": d["detail"] + "（組み合わせの読み違えかもしれないので、原文で確かめてください）"} for d in doubtful]
    if not_checked:
        extra.append({"kind": NOT_CHECKED, "detail": f"{not_checked} 件は検証の時間の予算を超えたため未検証"})
    if health and health["fallback"]:
        extra.append({"kind": "llm_fallback", "detail": f"LLM の失敗で LLM なしの判定に落ちた主張 {health['fallback']} 件（by=fallback。判定は粗い）"})
    if citation and citation["total"]:
        extra.append({"kind": "broken_citations", "detail": f"出典の番号が壊れている {citation['total']} 件"
                      f"（英字の印 {citation['letter']}・範囲外 {citation['out_of_range']}。例 {' '.join(citation['examples'][:5])}）"})
    for c in fixed[:20]:
        extra.append({"kind": "contradicted_fixed", "id": c["id"], "detail": c["text"][:120] + "（誤りと判定・直すか削った）"})
    return {"status": status or ("needs_review" if uniq else "passed"), "blockers": uniq[:30], "warnings": extra + warnings}


INFRA_BLOCKERS = ("llm_fallback_many",)     # 内容の誤りではなく、検証の道具（LLM の呼び出し）の失敗が多いことを示す blocker
MISSING_BLOCKERS = ("missing_sections",)    # 内容の誤りではなく、章が欠けていることを示す blocker（冒頭の知らせは research_flow が章の題つきで書く）


def review_banner(blockers: list[dict]) -> str:
    """報告の冒頭の「要確認」の文。内容の誤りの疑い（誤りと判定・架空の引用・数値の食い違いなど）があるときだけ「重大な誤りの疑い」と書く。
    blocker が検証の道具の失敗（INFRA_BLOCKERS）だけなら、誤りが見つかったとは書かず、判定が粗い主張がある旨を書く（2026-12-19: 3 問とも
    blocker は LLM の失敗の多さだけだったのに、冒頭は「重大な誤りの疑い」になった）。"""
    blockers = [b for b in blockers if b["kind"] not in MISSING_BLOCKERS]
    if not blockers:
        return ""
    if any(b["kind"] not in INFRA_BLOCKERS for b in blockers):
        return "> 要確認: 検証で重大な誤りの疑いが残っています。末尾の「要確認」を確かめるまで結論として使わないでください。\n\n"
    return ("> 要確認: 検証の LLM の呼び出しが一部失敗し、その主張は語・数値の一致だけの粗い判定のままです（誤りが見つかったわけではありません）。"
            "末尾の「要確認」の件数を見て、重要な主張は出典で確かめてください。\n\n")


def verdict_counts(claims: list[dict]) -> dict:
    out = {v: 0 for v in ALL_VERDICTS}
    for c in claims:
        out[c["verdict"]] += 1
    return out


# ---- 調査の保存（knowledge/research.py・#891）への書き出し ---------------------------------------------------
# #891 の claims[].verdict は {label（7 値の小文字か not_checked）, scores（4 軸の 0〜1）, note, by, at}。
# 保存の主張と検証の原子は ID で結ぶ: 主張の id（research.claim_id＝文の指紋）= 原子の sid（元の文の指紋）。
# 文字列の近さ（包含・語の重なり）は sid を持たない古い検証の結果を読むときだけ使う。どちらにも結び付かない主張は not_checked で記録する。
_WORST_FIRST = ("contradicted", "not_found", "unverifiable", NOT_CHECKED, "partially_supported", "inferred", "derived", "supported")
VERDICT_BY = "deep_research_verify"
LEGACY_OVERLAP = 0.7


def evidence_verdict(claims: list[dict]) -> dict:
    """検証した主張（原子）を 1 つの保存用の判定へ。複数の原子なら一番悪い判定を採り、scores は最小値（甘く見ない）。
    not_checked の原子は scores に入れない（支持度 0 と読まれないように）。"""
    label = min((c["verdict"] for c in claims), key=_WORST_FIRST.index)
    axes: dict[str, list[float]] = {"support": [], "source_reliability": [], "technical_accuracy": [], "applicability": []}
    for c in claims:
        if c["verdict"] == NOT_CHECKED:
            continue
        f = c["facets"]
        axes["support"].append(float(f.get("support", 0.0)))
        axes["source_reliability"].append(float(f.get("source_reliability", 0.0)))
        if f.get("technical_accuracy") in ("ok", "error"):
            axes["technical_accuracy"].append(1.0 if f["technical_accuracy"] == "ok" else 0.0)
        axes["applicability"].append({"ok": 1.0, "conditions_missing": 0.5}.get(f.get("applicability"), 1.0))
    notes = [r for c in claims for r in c.get("reasons", []) if r][:3]
    return {"label": label, "scores": {k: min(v) for k, v in axes.items() if v}, "note": "；".join(notes)[:900], "by": VERDICT_BY}


def _checks(link: str, atoms: list[dict], evidence_ids: Callable[[dict], list[str]]) -> dict:
    return {"link": link, "total": len(atoms),
            "atoms": [{"id": a["id"], "text": a["text"], "label": a["verdict"], "quote": a.get("quote") or "", "evidence": evidence_ids(a)}
                      for a in atoms[:8]]}


def verdicts_for_saved(saved_claims: list[dict], claims: list[dict], evidence_by_label: dict[str, str] | None = None,
                       source_labels: list[str] | None = None, reason: str = "") -> tuple[list[dict], dict]:
    """保存された主張へ、検証の原子を ID（主張の id = 原子の sid）で結んで判定を作る。全ての保存した主張に判定か not_checked が付く。
    sid の無い原子（古い検証の結果）だけ、文の包含か語の重なり 0.7 で結ぶ。返り値は (判定の一覧, 結び付きの内訳)。"""
    from app.knowledge import research

    by_sid: dict[str, list[dict]] = {}
    legacy = [c for c in claims if not c.get("sid")]
    for c in claims:
        if c.get("sid"):
            by_sid.setdefault(c["sid"], []).append(c)
    ev_labels = evidence_by_label or {}

    def evidence_ids(atom: dict) -> list[str]:
        out = []
        for n in ([atom["ref"]] if atom.get("ref") else atom.get("cited") or []):
            if source_labels and isinstance(n, int) and 1 <= n <= len(source_labels):
                eid = ev_labels.get(str(source_labels[n - 1]).upper())
                if eid and eid not in out:
                    out.append(eid)
        return out

    out, stat = [], {"by_id": 0, "by_text": 0, "not_checked": 0, "saved": len(saved_claims), "atoms": len(claims)}
    for saved in saved_claims:
        text = str(saved.get("text", ""))
        cid = saved.get("id") or research.claim_id(text)
        hit, link = by_sid.get(cid, []), "id"
        if not hit and legacy:
            whole, terms = _norm(_CITE.sub("", text)), _terms(text)
            hit = [c for c in legacy if (_norm(c["text"]) and _norm(c["text"]) in whole)
                   or (terms and len(_terms(c["text"]) & terms) / max(1, len(_terms(c["text"]))) >= LEGACY_OVERLAP)]
            link = "text"
        if hit:
            stat["by_id" if link == "id" else "by_text"] += 1
            out.append({"id": cid, **evidence_verdict(hit), "checks": _checks(link, hit, evidence_ids)})
        else:   # 結び付かない主張も黙って残さない
            stat["not_checked"] += 1
            out.append({"id": cid, "label": NOT_CHECKED, "scores": {}, "by": VERDICT_BY, "checks": {"link": "none", "total": 0, "atoms": []},
                        "note": reason or "検証の対象にならなかった文（短い・見出し・原子化で外れた）。照合していない"})
    return out, stat


def write_verdicts(ref: str, claims: list[dict], source_labels: list[str] | None = None, reason: str = "") -> dict:
    """検証の結果を、保存した調査（ref）の主張へ書く。research.set_verdicts を呼ぶだけ（保存の形・検査は research.py が持つ）。
    source_labels = レポートの出典番号 n（1 始まり）に対応する会話内の出典の ID（R3 など）。原子から根拠（evidence の id）への結び付きに使う。
    claims が空でも、保存した主張はすべて not_checked で記録する（reason に理由）。"""
    from app.knowledge import research

    got = research.get(ref)
    saved = got.get("claims") or []
    if not saved:
        return {"ref": ref, "written": 0, "by_id": 0, "by_text": 0, "not_checked": 0, "saved": 0, "atoms": len(claims)}
    by_label = {str(e.get("label") or "").upper(): e["id"] for e in got.get("evidence") or [] if e.get("id") and e.get("label")}
    verdicts, stat = verdicts_for_saved(saved, claims, by_label, source_labels, reason)
    result = research.set_verdicts(ref, verdicts)
    return {**result, "written": len(verdicts), **stat}


def save_verified_research(*, conversation_id: str, question: str, answer: str, web_sources: list[dict], verification: dict | None,
                           confidential: bool, created_by: str = "assistant") -> dict | None:
    """Deep の結果の保存の入口（チャットも MCP の精密調査もここ）。research.from_chat で根拠ごと保存し、検証の段が動いたなら判定を主張へ書く。
    保存しない（設定が切・根拠なし）なら None。検証が動いたのに主張へ結び付かなかった分は not_checked で記録される（write_verdicts）。"""
    from app.knowledge import research

    saved = research.from_chat(conversation_id=conversation_id, question=question, answer=answer, web_sources=web_sources, tool_log=[],
                               confidential=confidential, created_by=created_by, kind="deep")
    if not saved or not saved.get("ref"):
        return None
    if verification is None:   # 検証を切っていた（verify=False）。判定は付けない（未判定のまま）
        return {"ref": saved["ref"], "written": 0}
    labels = [str(s.get("reference_id") or "") for s in web_sources]
    claims = verification.get("claims") or []
    reason = "" if claims else "検証の段が動かなかった（失敗か対象なし）ため照合していない"
    return write_verdicts(saved["ref"], claims, labels, reason)


def save_deep_result(question: str, result: dict, *, created_by: str, local_sources: bool) -> dict | None:
    """会話の外（MCP の精密調査・ワークフローのノード）で走らせた Deep の結果を、会話の調査と同じ入口で保存する。
    守る資料に触れうるローカルの情報源（local_sources=True: RAG・ナレッジ・手元のコード）を使ったときは保存しない（別の保存の道は作らない）。失敗は握る。"""
    if local_sources:
        return None
    try:
        sources = [{"reference_id": f"R{i}", "title": str(item.get("title") or ""), "url": str(item.get("url") or ""),
                    "excerpt_preview": str(item.get("snippet") or "")[:1200]} for i, item in enumerate(result.get("sources") or [], 1)]
        answer = str(result.get("report") or "")
        for index in range(len(sources), 0, -1):   # 調査の内部の連番 [n] を、保存の根拠の印 [R..] に直す
            answer = answer.replace(f"[{index}]", f"[R{index}]")
        return save_verified_research(conversation_id="", question=question, answer=answer, web_sources=sources,
                                      verification=(result.get("research") or {}).get("verification"), confidential=False,
                                      created_by=created_by)
    except Exception:
        import logging

        logging.getLogger(__name__).warning("Deep の結果の保存に失敗しました（結果には影響しません）", exc_info=True)
        return None
