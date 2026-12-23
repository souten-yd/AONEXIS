"""DeepResearch の文章の質と数値の根拠（2026-12-03・利用者「根拠がない数値は載せたくない・文章の質を高めてほしい」）。

- 品質の物差し（report_metrics）: 重複率・出典の印の壊れ・根拠の無い数値の数（目標 0）・出典つきの文の割合・条件つき数値の割合・長さあたりの固有の事実。
- 重複の統合（dedupe_report）: 同じ事実（数値と単位が同じで語の重なりが高い）は最初の 1 か所に残し、後の言い換えは消す（出典の印は残す側へ足す）。
- 根拠の無い数値を外す（strip_numbers）: 文に数値だけがある文は消し、段落が崩れるなら LLM で書き直す。書き直しは決定論の検査にかけ、
  新しい数値が増えていない・外す数値が残っていない・出典の印が増えていないことを確かめる。通らなければ文ごと消す。
- 最後の編集（edit_sections）: 重複・出典の印・単位・条件・結論と根拠の対応・長さのチェックリストで章ごとに整える（同じ検査つき）。
LLM は注入された complete（手元のモデル）だけ。
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.workflows import research_numbers as rn

Complete = Callable[..., Awaitable[str]]

_CITE = re.compile(r"\[(\d{1,3})\]")
_STRAY = re.compile(r"\[R[A-Za-z]\d{0,3}\]|\[R\d{1,3}\]")
_SUMMARY_HEAD = re.compile(r"サマリー|要約|結論|まとめ|summary|conclusion", re.I)
_LIST_EMPTY = re.compile(r"^\s*(?:[-*•]|\d+[.)])?\s*$")
_CONDITION = re.compile(r"周波数|厚[さみ]|測定|試料|条件|帯域|方式|規格|ASTM|IEEE|IEC|MIL-|frequency|thickness|method|band|[kMG]?Hz|GHz|µm|μm|nm", re.I)
UNGROUNDED = ("not_found", "unverifiable")   # 照合して根拠が見つからなかったもの（本文から外す対象）
UNCHECKED = "not_checked"                      # 時間の予算で照合しなかったもの（外さず「未照合」と出す。12/04 B0）
SMALL = {float(n) for n in range(0, 11)}   # 箇条の番号・「3 つ」のような小さい整数は数値の増減に数えない

# 節ごとの担当範囲（統合の前に決めて、同じ事実を複数の章で書かせない）
SECTION_SCOPE = {
    "エグゼクティブサマリー": "結論を 3〜6 行で。数値は最重要の 3 つまで（条件つき）。詳細は書かず「（→ 主要分析）」と参照する。",
    "調査範囲と方法": "検索範囲・資料の種類・評価方法・取得の限界だけ。調査結果の数値は書かない。",
    "主要分析": "事実と数値の詳細を持つ唯一の章。各数値は条件（材料・厚み・周波数・測定法）と出典を同じ文に書く。",
    "構造・機能・統合評価": "設計・構造・統合の観点だけ。主要分析にある数値は繰り返さず、必要なら「主要分析の〇〇」と参照する。",
    "矛盾と不確実性": "資料間の食い違い・未確認事項・推論だけ。確認済みの事実を再掲しない。",
    "限界・不確かな点・反対の見方": "資料の限界・食い違い・未確認事項・推論と、結論に反対する見方（反対側の出典つき）。確認済みの事実を再掲しない。",
    "洞察（比較・因果）": "比較から言えること・原因と結果・条件による結論の変化。事実の羅列・数値の再掲はしない。",
    "結論と次の行動": "優先順位つきの推奨・実施案・検証方法。根拠の数値を再掲せず、どの分析に基づくかを参照で示す。",
}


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


def dedupe_report(report: str) -> tuple[str, list[dict]]:
    """同じ事実の重複を 1 か所にまとめる。消した文の出典の印は残す文へ足す。返り値は (整えた文, 消した文の一覧)。"""
    pairs = find_duplicates(fact_sentences(report))
    if not pairs:
        return report, []
    edits: list[tuple[int, int, str]] = []
    extra: dict[int, list[int]] = {}
    for kept, dup in pairs:
        edits.append((dup["at"], dup["end"], ""))
        missing = [n for n in dup["cited"] if n not in kept["cited"] and n not in extra.get(kept["end"], [])]
        if missing:
            extra.setdefault(kept["end"], []).extend(missing)
    for end, nums in extra.items():
        edits.append((end, end, "".join(f"[{n}]" for n in nums)))
    out = report
    for start, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        out = out[:start] + new + out[end:]
    out = "\n".join(line for line in out.split("\n") if not (_LIST_EMPTY.match(line) and line.strip())).replace("\n\n\n", "\n\n")
    out = re.sub(r"[ 　]+([。．、])", r"\1", out)
    return out, [{"section": d["section"], "text": d["clean"][:120], "kept_section": k["section"]} for k, d in pairs]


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
    時間切れで見終わっていないもの（not_checked・追加の検索や再照合の途中）は含めない（外す・再検索の対象にしない）。unchecked_numeric で別に数える。"""
    return [c for c in claims if c.get("verdict") in UNGROUNDED and not _cut_by_time(c) and is_evidence_number(c["text"])]


def _cut_by_time(claim: dict) -> bool:
    """元の引用先では見つからず、ほかの資料での確かめが時間の上限で終わっていない（根拠が無いとは決められない）。"""
    return claim.get("recheck") == UNCHECKED or bool(claim.get("followup_cut"))


def unchecked_numeric(claims: list[dict]) -> list[dict]:
    """時間の予算で照合が終わらなかった、根拠が要る数値を含む主張。本文には残し、検証の結果に「未照合」と出す。"""
    return [c for c in claims if (c.get("verdict") == UNCHECKED or c.get("verdict") in UNGROUNDED and _cut_by_time(c)) and is_evidence_number(c["text"])]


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


# ---- 数値の検査（書き直しの合格条件）-----------------------------------------------------------------------
def quantity_values(text: str) -> set[str]:
    """単位つきの数値の値（小さい整数も含む）。主張の文がレポートのどの文かを探すとき・外す数値の検査に使う。"""
    return {f"{q.value:g}" for q in rn.extract_quantities(_CITE.sub("", text))}


def number_set(text: str) -> set[float]:
    return {x for x in rn.numbers_in(_CITE.sub("", text)) if x not in SMALL}


def check_rewrite(old: str, new: str, removed_only: set[float]) -> list[str]:
    """書き直しの検査。返り値は問題の一覧（空なら合格）。新しい数値が増えていない・外す数値が残っていない・出典の印が増えていない・短すぎない。"""
    problems = []
    added = number_set(new) - number_set(old)
    if added:
        problems.append(f"新しい数値が増えた: {sorted(added)[:5]}")
    kept = {x for x in rn.numbers_in(_CITE.sub("", new))} & removed_only   # 外す数値は小さい整数も含めて残さない
    if kept:
        problems.append(f"外す数値が残っている: {sorted(kept)[:5]}")
    if not set(_CITE.findall(new)) <= set(_CITE.findall(old)):
        problems.append("出典の印が増えた")
    if _STRAY.search(new) and not _STRAY.search(old):
        problems.append("壊れた出典の印が増えた")
    if len(new.strip()) < 0.3 * len(old.strip()):
        problems.append("短くなりすぎた")
    return problems


TEXT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["text"], "properties": {"text": {"type": "string"}}}


async def _ask_text(complete: Complete, system: str, user: str, max_tokens: int) -> str:
    """本文を {"text": ...} の JSON で受ける（構造化出力は思考を切るので、長い思考で出力が空になるのを避けられる）。"""
    import json

    raw = await complete([{"role": "system", "content": system}, {"role": "user", "content": user}], max_tokens=max_tokens,
                         response_format={"type": "json_schema", "name": "rewritten_text", "schema": TEXT_SCHEMA, "strict": True})
    try:
        return str(json.loads(raw).get("text", "")).strip()
    except (ValueError, AttributeError):
        return ""


REWRITE_SYSTEM = ("あなたは技術レポートの編集者です。根拠の無い数値を段落から外し、文が崩れないように書き直します。"
                  "新しい数値・新しい事実・新しい出典の印は足さない。残す数値と出典の印はそのまま。")


async def strip_numbers(report: str, targets: list[dict], complete: Complete | None, gate: asyncio.Semaphore) -> tuple[str, list[dict]]:
    """targets（text・id・verdict・reasons・researched）の数値を本文から外す。返り値は (直した文, 外した記録の一覧)。
    各記録は {id, text, numbers, method（rewrite/delete）, reason, researched}。レポートに見つからない主張は記録しない（もう無い）。"""
    sents = fact_sentences(report)
    by_line: dict[int, list[tuple[dict, dict]]] = {}
    for t in targets:
        s = _locate(sents, t["text"], quantity_values(t["text"]))
        if s is not None:
            by_line.setdefault(s["line"], []).append((t, s))
    if not by_line:
        return report, []
    lines_end = {}
    pos = 0
    for line in report.splitlines(keepends=True):
        lines_end[pos] = pos + len(line.rstrip("\n"))
        pos += len(line)
    removed: list[dict] = []

    async def one(line_start: int, items: list[tuple[dict, dict]]) -> tuple[int, int, str]:
        end = lines_end[line_start]
        old = report[line_start:end]
        # 同じ文を指す主張は 1 つにまとめる
        uniq = {s["at"]: (t, s) for t, s in items}
        removed_nums: set[float] = set()
        for _, s in uniq.values():
            removed_nums |= {float(v) for v in quantity_values(s["clean"])}
        keep_nums: set[float] = set()
        for s in sents:
            if s["line"] == line_start and s["at"] not in uniq:
                keep_nums |= set(rn.numbers_in(s["clean"]))
        removed_only = removed_nums - keep_nums
        new, method = None, "delete"
        if complete is not None:
            listing = "\n".join(f"- {s['clean']}（外す数値: {', '.join(q.text for q in s['quants']) or '数値'}）" for _, s in uniq.values())
            prompt = ("次の段落から、下の文の数値（根拠が確認できなかったもの）を外してください。\n"
                      "- 数値を外しても意味が通るように、その文だけを書き直す（数値の無い定性的な言い方にする・または文ごと削る）。\n"
                      "- 他の文・残す数値・[番号]の出典の印は変えない。新しい数値・事実・出典の印は足さない。\n"
                      "- 書き直した段落の本文だけを text に入れる（説明・前置き・引用符は付けない）。\n\n外す対象:\n" + listing + "\n\n段落:\n" + old)
            for attempt in range(2):
                try:
                    async with gate:
                        cand = await _ask_text(complete, REWRITE_SYSTEM, prompt, max(512, int(len(old) * 1.6)))
                except Exception:   # noqa: BLE001  LLM の失敗は文の削除へ落とす
                    break
                if cand and not check_rewrite(old, cand, removed_only):
                    new, method = cand, "rewrite"
                    break
                prompt += "\n\n（前の返事は、新しい数値が増えたか、外す数値が残っていたため不採用。数値を足さずもう一度。）"
        if new is None:
            new = old
            for _, s in sorted(uniq.values(), key=lambda p: p[1]["at"], reverse=True):
                new = new[:s["at"] - line_start] + new[s["end"] - line_start:]
            new = re.sub(r"[ 　]+([。．、])", r"\1", new)
            if _LIST_EMPTY.match(new):
                new = ""
        for t, s in items:
            removed.append({"id": t.get("id"), "text": s["clean"][:160], "numbers": [q.text for q in s["quants"]], "method": method,
                            "verdict": t.get("verdict"), "reason": (t.get("reasons") or [""])[-1][:200], "researched": t.get("researched") or []})
        return line_start, end, new

    edits = await asyncio.gather(*(one(ls, items) for ls, items in by_line.items()))
    out = report
    for start, end, new in sorted(edits, reverse=True):
        out = out[:start] + new + out[end:]
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out, removed


# ---- 最後の編集（章ごと）--------------------------------------------------------------------------------------
EDIT_SYSTEM = ("あなたは技術レポートの最終編集者です。次のチェックリストで章を整えます。内容は増やさない。\n"
               "1. 同じ事実・同じ数値の繰り返しを 1 か所にまとめる（言い換えの重複を消す）。\n"
               "2. 数値は条件（材料・厚み・周波数・測定法）と同じ文に書く。条件が文にあるのに数値から離れていれば寄せる。\n"
               "3. 単位を揃える（dB・µm・GHz など）。\n"
               "4. 資料で確認できた事実と、推論・提案を書き分ける（推論には「推論:」「〜と考えられる」を付ける）。\n"
               "5. 結論と根拠が対応する（結論の文に根拠の[番号]が付く）。\n"
               "6. 余計な前置き・水増しを削る。\n"
               "禁止: 新しい数値・新しい事実・新しい[番号]を足すこと。見出しの変更。")


async def edit_sections(report: str, complete: Complete | None, gate: asyncio.Semaphore) -> tuple[str, dict]:
    """章ごとに最後の編集をかける。検査（数値が増えない・出典の印が増えない・短くなりすぎない）に通った章だけ採る。"""
    if complete is None:
        return report, {"edited": 0, "rejected": 0, "sections": 0}
    parts = re.split(r"(?m)^(?=## )", report)
    stat = {"edited": 0, "rejected": 0, "sections": 0, "problems": []}

    async def one(part: str) -> str:
        head = part.splitlines()[0].lstrip("# ").strip() if part.startswith("## ") else ""
        if not head or len(part) < 400 or head == "検証の結果":
            return part
        stat["sections"] += 1
        try:
            async with gate:
                cand = await _ask_text(complete, EDIT_SYSTEM, "章（見出しの行から始めて、整えた章の本文を text に入れる）:\n" + part.strip(),
                                       max(1024, int(len(part) * 1.5)))
        except Exception:   # noqa: BLE001
            stat["rejected"] += 1
            return part
        problems = check_rewrite(part, cand, set())
        lost = set(_CITE.findall(part)) - set(_CITE.findall(cand))
        if lost:   # 編集で出典の印を落とさない（12/03 の評価で出典つきの文の割合が 0.68→0.53 に下がった）
            problems.append(f"出典の印が消えた: {sorted(lost, key=int)[:5]}")
        if not cand.startswith("## ") or len(cand) < 0.6 * len(part):
            problems.append("章の形が崩れた・短すぎる")
        if problems:
            stat["rejected"] += 1
            stat["problems"].append(f"{head}: {problems[0]}")
            return part
        stat["edited"] += 1
        return cand.rstrip() + "\n\n"

    done = await asyncio.gather(*(one(p) for p in parts))
    return "".join(done).strip() + "\n", stat
