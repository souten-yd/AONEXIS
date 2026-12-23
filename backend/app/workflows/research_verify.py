"""DeepResearch の検証の段: 取得した情報が正しいこと・比較条件が揃っていること・結論が成り立つことを確かめる。

外部評価（2026-12-03）の「推奨の処理の段」②〜⑧のうち P0 を作る。検索・収集・体系化は作り直さず、その後ろに足す。
  ② 事実の構造化（主張の原子＋数値＋単位＋測定条件＋出典〔ref・位置・原文の引用〕。引用は本文に在るものだけ残す）
  ③ 複合主張の原子化 → 主張ごとの根拠の判定（7 値）と、別々に持つ 4 つの値（支持度・出典の信頼性・技術的正確性・適用可能性）
  ④ 数値の検証（決定論。research_numbers）
  ⑤ 矛盾と不足の検出 → 予約した検索の予算での追加検索
  ⑥ 確認済みの事実と推論を分けて書く（contradicted は直すか削る）
  ⑧ 最終の品質の関門（重大な誤りがあれば確定せず「要確認」で返す）
判定の形（7 値・4 つの別の値）は feat/research-evidence の調査の保存と同じにする。LLM は注入された complete（手元のモデル）だけ。
"""
from __future__ import annotations

import asyncio
import collections
import copy
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.workflows import research_numbers as rn
from app.workflows.claim_check import _terms

Complete = Callable[..., Awaitable[str]]
Embed = Callable[[list[str]], Awaitable[list[list[float]]]]

VERDICTS = ("supported", "partially_supported", "contradicted", "derived", "inferred", "not_found", "unverifiable")
# 7 値に入らない明示の値: 検証の時間の予算を超えて LLM の照合まで進まなかった主張。「判定の無い主張が黙って残らない」ための印
NOT_CHECKED = "not_checked"
ALL_VERDICTS = VERDICTS + (NOT_CHECKED,)
# LLM で照合する時間の予算（秒）。件数ではなく時間で区切る（設定 research:limits の verify_minutes で変える）。
# 実測（2026-12-03・51,287 字・主張 1,056 件・ローカル LLM 同時 4・1 呼び出し平均 5 秒）: 引用の無い主張（約 230 件）は LLM 無しで決まり、重複 80 件は写し、
# 同じ出典の短い主張は 8 件ずつ 1 回で判定しても、残り約 790 件の照合に約 18 分かかった（15 分では 186 件が残る）。既定は 20 分。
# 普通の長さ（18,000 字・主張 349 件）は照合に約 9 分で未検証 0（実測）。超えたら重要度の低い順に not_checked で記録する
VERIFY_TIME_BUDGET_S = 1200.0
# 追加検索の後の再照合の時間: 最初の照合の残り。使い切っていても、探した資料を 1 件も見ずに終わらないよう予算のこの割合までは使う
# （2026-12-23 Mac の実測: 上限が無く、最初の照合 182 秒の後の再照合に 358 秒かかった）
RECHECK_MIN_SHARE = 0.25
BATCH_SIZE = 8        # 同じ出典を引く短い主張を 1 回の呼び出しでまとめて判定する件数
BATCH_MAX_CHARS = 1800  # 1 回の呼び出しに入れる主張の文字数の合計の上限（長い主張・引用先が複数の主張も出典ごとのバッチに入れる。12/04 B0）
WIDE_MIN_PRIORITY = 2   # 広い切り出しの再判定は claim_priority がこの値以上（数値・比較・結論）の主張だけ。一般の説明文は 1 回の判定で止める（12/04 B0）
# 重複とみなす語の重なり（Dice）。数値と単位が同じ主張どうしで、数値が多いほど（具体的なほど）緩く、数値が無い主張は厳しく
DUP_DICE_BY_NUMBERS = {0: 0.9, 1: 0.7, 2: 0.5}
DUP_DICE_MANY = 0.38
CONFIRMED = ("supported", "derived")
FACETS = ("support", "source_reliability", "technical_accuracy", "applicability")  # 一つの一致率にまとめない
_SUPPORT_SCORE = {"supported": 1.0, "derived": 1.0, "partially_supported": 0.5, "inferred": 0.4}

# ---- 検索の予算（評価の勧め: 全体 5・定量 7・原著と規格 4・不足の補完 5・矛盾と反証 3 = 24）----------------------
BUDGET_WEIGHTS = {"overview": 4, "quantitative": 6, "origin": 3, "gap_fill": 9, "contradiction": 2}   # 12/03: 根拠の無い数値の再検索を厚く（旧 5・7・4・5・3）
COLLECT_STAGES = ("overview", "quantitative", "origin")
VERIFY_STAGES = ("gap_fill", "contradiction")


def allocate_budget(total: int, *, verify: bool = True) -> dict[str, int]:
    """従来の配分を最大剰余法で求め、増枠分は収集に割り当てる。"""
    if not verify or total < 10:
        pool = {k: 0 for k in BUDGET_WEIGHTS}
        pool["overview"] = max(0, total)
        return pool
    weight = sum(BUDGET_WEIGHTS.values())
    # 詳細48・徹底72では従来の24・36回分の検証枠を維持。24回以下は従来通り。
    base = min(total, max(weight, total // 2))
    raw = {k: base * v / weight for k, v in BUDGET_WEIGHTS.items()}
    out = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - out[k], reverse=True)[: base - sum(out.values())]:
        out[k] += 1
    out["overview"] += total - base  # 収集3段で共有
    return out


class BudgetLedger:
    """検索の回数の台帳。収集の段は互いに貸し借りできるが、検証の段（不足の補完・矛盾と反証）の予約には手を付けない。"""

    def __init__(self, total: int, *, verify: bool = True) -> None:
        self.total = total
        self.alloc = allocate_budget(total, verify=verify)
        self.used = {k: 0 for k in BUDGET_WEIGHTS}

    def left(self, stage: str) -> int:
        if stage in VERIFY_STAGES:
            return self.alloc[stage] - self.used[stage]
        pool = sum(self.alloc[s] for s in COLLECT_STAGES)
        return pool - sum(self.used[s] for s in COLLECT_STAGES)

    def take(self, stage: str) -> bool:
        if self.left(stage) <= 0:
            return False
        self.used[stage] += 1
        return True

    @property
    def total_used(self) -> int:
        return sum(self.used.values())

    def snapshot(self) -> dict:
        return {"total": self.total, "allocated": dict(self.alloc), "used": dict(self.used)}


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


# ---- LLM の呼び出し --------------------------------------------------------------------------------------
def _json(text: str) -> dict:
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\{\[]", text):
        try:
            value, _ = decoder.raw_decode(text[m.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
        if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):   # バッチは配列だけを返すこともある
            return {"results": value}
    raise ValueError("JSON なし")


ATOM_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["claims"], "properties": {"claims": {
    "type": "array", "maxItems": 12, "items": {"type": "object", "additionalProperties": False, "required": ["text", "cited"],
    "properties": {"text": {"type": "string", "maxLength": 400}, "cited": {"type": "array", "items": {"type": "integer"}}}}}}}
JUDGE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdict", "quote", "missing_conditions", "reason"],
                "properties": {"verdict": {"type": "string", "enum": ["supported", "partially_supported", "contradicted", "inferred", "not_found"]},
                               "quote": {"type": "string", "maxLength": 500},
                               "missing_conditions": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
                               "reason": {"type": "string", "maxLength": 300}}}


# 照合の返事の枠。OpenRouter の DeepSeek は思考を切れず、思考で 1,000 トークン以上を使うことがある。2026-12-19 の実測: 700 では
# 実際の主張・出典 8 件のうち 3 件が空の返事（finish=length）になり、やり直しも同じ枠で空になって LLM なしの判定へ落ちた（4000 でも 1 件が空）。
# 枠は上限であり、使った分だけの費用・時間（手元のモデルは思考を切るので影響しない）
JUDGE_TOKENS = 8000
BATCH_BASE_TOKENS = 8000


async def _ask(complete: Complete, system: str, user: str, name: str, schema: dict, max_tokens: int = JUDGE_TOKENS) -> dict:
    raw = await complete([{"role": "system", "content": system}, {"role": "user", "content": user}], max_tokens=max_tokens,
                         response_format={"type": "json_schema", "name": name, "schema": schema, "strict": True})
    return _json(raw)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def quote_in(quote: str, text: str) -> bool:
    """引用が本文に在るか（空白と大文字小文字を無視した部分一致）。架空の引用の検知。"""
    q = _norm(quote)
    return len(q) >= 8 and q in _norm(text)


# ---- ③ 複合主張の原子化 ------------------------------------------------------------------------------------
_CITE = re.compile(r"\[(\d{1,3})\]")


def _fallback_atoms(paragraph: str) -> list[dict]:
    """文ごとの原子。句点の後ろの引用の印（「…である。[1]」）は前の文のものとして付ける（保存の側の文の分け方と同じ）。"""
    from app.knowledge import research

    atoms = []
    for sentence in (s for line in paragraph.splitlines() for _, s in research.sentence_spans(line)):
        cited = [int(n) for n in _CITE.findall(sentence)]
        text = _CITE.sub("", sentence).strip(" 　-*#>")
        if len(text) >= 12:
            atoms.append({"text": text, "cited": cited})
    return atoms


def _sentence_id_for(atom_text: str, sentences: list[tuple[int, str]]) -> tuple[str, int]:
    """原子（文の一部・言い換えでもよい）が元にした文を、同じ段落の文から選ぶ。包含を先に、なければ語の重なりが最大のもの。
    返り値は（保存の主張と同じ指紋の ID, その文の位置）。文が無ければ ("", -1)。"""
    from app.knowledge import research

    if not sentences:
        return "", -1
    own = _norm(_CITE.sub("", atom_text))
    for at, sent in sentences:
        whole = _norm(_CITE.sub("", sent))
        if own and own in whole:
            return research.claim_id(sent), at
    terms, nums = _terms(atom_text), set(rn.numbers_in(_CITE.sub("", atom_text)))

    def score(item: tuple[int, str]) -> float:   # 語の重なり（Dice）＋ 数値の一致（数が合う文を優先）
        sent_terms = _terms(item[1])
        dice = 2 * len(sent_terms & terms) / max(1, len(sent_terms) + len(terms))
        return dice + (0.5 * len(nums & set(rn.numbers_in(_CITE.sub("", item[1])))) / len(nums) if nums else 0.0)

    best = max(sentences, key=score)
    return research.claim_id(best[1]), best[0]


# 比較の言い方（_COMPARE より広い。照合の順番の点には使わず、照合する文を選ぶときだけ使う）
_KEY_COMPARE = re.compile(r"より.{0,20}(?:多|少な|長|短|速|遅|早|安|高|低|大き|小さ|強|弱|優|劣)|最も|もっとも|一番|最大|最小|最高|最低|に対して|と違")


def key_sentences(report: str) -> tuple[str, dict]:
    """数値・比較・結論の文だけを残し、ほかを同じ長さの空白にした報告（文の位置と ID は変わらない）と、件数。
    「次に掘る所」の問いと、出典の無い「分からない事」は、主張ではないので数えない。"""
    from app.workflows import research_quality as rq

    kept = skipped = lead_end = 0
    out = re.sub(r"[^\n]", " ", report)
    for s in rq.fact_sentences(report):
        if s["section"] == "次に掘る所" or (s["section"] == "分からない事" and not s["cited"]):
            continue
        if "結論" in s["section"]:
            lead_end = max(lead_end, s["end"])
        if s["nums"] or _COMPARE.search(s["clean"]) or _KEY_COMPARE.search(s["clean"]) or "結論" in s["section"]:
            kept += 1
            out = out[:s["at"]] + report[s["at"]:s["end"]] + out[s["end"]:]
        else:
            skipped += 1
    return out, {"sentences": kept, "unchecked_sentences": skipped, "lead_end": lead_end}


async def atomize(report: str, complete: Complete | None, gate: asyncio.Semaphore, limit: int | None = None) -> list[dict]:
    """レポートの文を、1 つの事実ずつの主張へ分ける。LLM が使えない・壊れたときは文の分割。
    各原子は sid（元の文の ID。knowledge/research.claim_id と同じ指紋）と at（レポート中の文の位置）を持ち、保存した主張と ID で結ぶ。
    limit は無し（既定）= 打ち切らない。件数が多いときの扱いは verify_report の check_limit（超えた分は not_checked で記録）。"""
    from app.knowledge import research

    paragraphs, offset = [], 0
    for chunk in re.split(r"(\n\s*\n)", report):
        if len(chunk.strip()) >= 20 and not chunk.lstrip().startswith("#") and not re.fullmatch(r"\n\s*\n", chunk):
            paragraphs.append((offset + len(chunk) - len(chunk.lstrip()), chunk))
        offset += len(chunk)

    async def one(start: int, par: str) -> list[dict]:
        base = _fallback_atoms(par)
        sentences = [(start + at, sent) for at, sent in research.sentence_spans(par)]
        if complete is not None and base:
            compound = any(len(rn.extract_quantities(a["text"])) >= 2 or len(a["text"]) > 90 for a in base)
            if compound:
                try:
                    async with gate:
                        data = await _ask(complete, "あなたは主張を原子化する器です。",
                                          "次の段落を、1 つの事実（1 つの数値とその条件を含めて 1 つ）ずつの主張に分けてください。"
                                          "意味を足さず、数値・単位・条件（厚み・周波数・測定法・試料）は主張の中に残し、元の[番号]は cited に整数で入れます。"
                                          "指定 JSON だけを返す。\n\n" + par, "claim_atoms", ATOM_SCHEMA)
                    atoms = [{"text": str(a["text"]).strip(), "cited": [int(x) for x in a.get("cited", [])]}
                             for a in data.get("claims", []) if len(str(a.get("text", "")).strip()) >= 8]
                    # 数値が落ちた原子化は信用しない（元の数値が全部残っていること）
                    before = {x for x in rn.numbers_in(_CITE.sub("", par))}
                    after = {x for a in atoms for x in rn.numbers_in(a["text"])}
                    if atoms and before <= after | {float(n) for n in range(0, 4)}:
                        base = atoms
                except Exception:
                    pass
        for a in base:
            a["sid"], a["at"] = _sentence_id_for(a["text"], sentences)
        return base

    results = await asyncio.gather(*(one(st, p) for st, p in paragraphs))
    claims = [a for group in results for a in group]
    # 数値か引用のあるものを先に（予算が足りないとき、LLM の照合はこの順で使う）
    claims.sort(key=lambda a: (not a["cited"], not rn.extract_quantities(a["text"])))
    if limit is not None:
        claims = claims[:limit]
    for i, a in enumerate(claims, 1):
        a["id"] = f"c{i}"
    return claims


# ---- ② 事実の取り出し（決定論だけ。評価の道具 research_verify_eval が使う。LLM で全資料から取り出す段は、結果を読む所が無いので 2026-12-23 にやめた）----
def facts_deterministic(source_no: int, text: str) -> list[dict]:
    """LLM なしの事実の取り出し: 数値＋単位を含む文を、同じ文の厚み・周波数とともに保存（引用はその文そのもの）。"""
    out = []
    for sent in rn.split_sentences(text):
        qs = rn.extract_quantities(sent)
        targets = [q for q in qs if q.dimension in ("decibel", "sheet_resistance", "conductivity", "pressure", "thermal_conductivity", "percent")]
        if not targets:
            continue
        cond = {}
        for q in qs:
            if q.dimension == "length" and "thickness" not in cond:
                cond["thickness"] = q.text
            if q.dimension == "frequency" and "frequency" not in cond:
                cond["frequency"] = q.text
        m = re.search(r"ASTM\s*D?\s*\d+|IEEE\s*\d+|ISO\s*\d+|waveguide|coaxial|four-?probe", sent, re.I)
        if m:
            cond["method"] = m.group(0)
        for q in targets[:3]:
            out.append({"claim": sent[:300], "value": q.text.split()[0], "unit": q.unit, "si": q.si, "conditions": cond,
                        "source": {"ref": source_no, "locator": f"offset {text.find(sent)}", "quote": sent[:400]}})
    return out[:12]


# ---- ③ 根拠の判定: 候補の取り出し ---------------------------------------------------------------------------
def _cos(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


async def candidate_passages(claim: str, source_text: str, embed: Embed | None = None, k: int = 3, max_chars: int = 2400,
                             window: int = 1, head: int = 0) -> list[str]:
    """主張の語・数値で本文を広めに切り出す（前後 1 文を含む）。日英で語が重ならないときは埋め込みの近さ、それも無ければ冒頭。
    枠（max_chars）には点の高い文から入れ、残りに前後の文を入れて、最後に文書の順へ並べる（文書の順に並べてから末尾を切ると、
    後ろにある最も関連する文が落ちる。2026-12-23 の評価）。"""
    sents = rn.split_sentences(source_text) or [source_text]
    own = _terms(claim)
    nums = {f"{x:g}" for x in rn.numbers_in(claim) if x >= 10 or x != int(x)}
    scores = []
    for s in sents:
        t = _terms(s)
        lex = len(own & t) / max(1, len(own)) if own else 0.0
        bonus = 0.5 * sum(1 for n in nums if n in s.replace(",", "")) / max(1, len(nums)) if nums else 0.0
        scores.append(lex + bonus)
    if embed is not None and sents:
        try:
            vecs = await embed([claim] + sents[:200])
            for i, v in enumerate(vecs[1:]):
                scores[i] += _cos(vecs[0], v)
        except Exception:
            pass
    order = sorted(range(len(sents)), key=lambda i: scores[i], reverse=True)
    best = [i for i in order[:k] if scores[i] > 0]
    if not best:
        return [source_text[:max_chars]]
    lead = source_text[:head] + " … " if head and min(max(0, i - window) for i in best) > 0 else ""  # 要旨・冒頭は常に付ける（結論が冒頭にある論文が多い）
    room = max_chars - len(lead)
    picked: dict[int, str] = {}
    around = [j for i in best for step in range(1, window + 1) for j in (i - step, i + step) if 0 <= j < len(sents)]
    for j in dict.fromkeys([*best, *around]):
        if len(sents[j]) <= room:
            picked[j] = sents[j]
        elif not picked:      # いちばん関連する文が枠より長い: 合う所の周りを切り出す
            picked[j] = _cut_around(sents[j], own, nums, room)
        else:
            continue
        room -= len(picked[j]) + 1
    return [(lead + " ".join(picked[j] for j in sorted(picked)))[:max_chars]]


def _cut_around(sentence: str, terms: set[str], nums: set[str], size: int) -> str:
    """長い 1 文から、語と数値がいちばん多く出てくる size 字を切り出す。"""
    low = sentence.lower()
    step = max(1, size // 4)
    starts = range(0, max(1, len(sentence) - size + step), step)
    at = max(starts, key=lambda i: sum(t in low[i:i + size] for t in terms) + 2 * sum(n in low[i:i + size].replace(",", "") for n in nums))
    return sentence[at:at + size]


# ---- ④ 数値・式の決定論の判定 ------------------------------------------------------------------------------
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


# ---- ③ 主張ごとの判定 ------------------------------------------------------------------------------------
JUDGE_SYSTEM = (
    "あなたは厳格な根拠検証器（NLI）です。主張が引用先の本文から含意されるかだけを判定する。日本語と英語は意味で照合する。"
    "supported=本文に主張の内容（数値・条件）が明記。partially_supported=一部だけ・条件や数値が違う/欠ける。"
    "contradicted=本文が主張と食い違う。inferred=本文から推論はできるが明記は無い。not_found=本文に無い。"
    "quote は本文からの一字一句の引用（無ければ空）。判定の原則: 言い換え・要約・日英の言い換え・単位や桁の表記の違い（丸め・µm と μm など）は、"
    "意味と数値が本文と合えば supported。例: 「層の間で波が散乱する」と本文の \"waves are scattered between the layers\" は supported。"
    "数値や条件が本文と食い違う（本文 30 dB・主張 50 dB など）なら contradicted。主張の一部だけ本文にあり残りが無いなら partially_supported。本文のどこにも無ければ not_found。"
    "本文に無いことを推測で supported にしない。"
)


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


_CJK_ANY = re.compile(r"[぀-ヿ㐀-鿿]")


async def _to_english(text: str, complete: Complete | None, gate: asyncio.Semaphore) -> str:
    """日本語の主張を英語へ（数値・単位・固有名詞はそのまま）。英語や LLM なしは空。"""
    if complete is None or not _CJK_ANY.search(text):
        return ""
    try:
        async with gate:
            out = await complete([{"role": "system", "content": "You are a precise technical translator."}, {"role": "user", "content":
                "Translate into English. Keep every number, unit, symbol and proper noun exactly. Output only the translation.\n\n" + text}],
                max_tokens=3000)
        return out.strip()[:600]
    except Exception:
        return ""


_RANK = {"supported": 5, "partially_supported": 4, "contradicted": 3, "inferred": 2, "not_found": 1}
BATCH_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["results"], "properties": {"results": {
    "type": "array", "maxItems": 12, "items": {"type": "object", "additionalProperties": False,
    "required": ["id", "verdict", "quote", "missing_conditions", "reason"],
    "properties": {"id": {"type": "integer"},
                   "verdict": {"type": "string", "enum": ["supported", "partially_supported", "contradicted", "inferred", "not_found"]},
                   "quote": {"type": "string", "maxLength": 500},
                   "missing_conditions": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
                   "reason": {"type": "string", "maxLength": 300}}}}}}
BATCH_SYSTEM = JUDGE_SYSTEM + "複数の主張が番号つきで渡される。主張ごとに独立に判定し、他の主張の内容を混ぜない。results に全部の番号の判定を入れる。"
FALLBACK_NOTE = "（LLM の呼び出しか JSON が失敗したため LLM なしの判定に落ちた）"


async def _ask_retry(complete: Complete, system: str, user: str, name: str, schema: dict, max_tokens: int = JUDGE_TOKENS) -> dict:
    """LLM の 1 回の失敗（通信・壊れた JSON）は 1 回だけやり直す。2 回続けて失敗したら例外（呼び出し側が fallback の印を付ける）。
    やり直しは返事の枠を 2 倍にする（思考を切れないモデルは、思考で枠を使い切って空の返事になる。同じ枠で繰り返しても同じく空になる）。"""
    try:
        return await _ask(complete, system, user, name, schema, max_tokens)
    except Exception:
        return await _ask(complete, system, user, name, schema, max_tokens * 2)


async def _nli(claim: dict, english: str, passages: str, full: str, complete: Complete | None, gate: asyncio.Semaphore):
    """返り値は (判定, 引用, 理由, 欠けた条件, LLM の失敗で LLM なしの判定に落ちたか)。"""
    text = claim["text"]
    if complete is None:
        v, r = _heuristic(claim, passages, full)
        return v, "", r, [], False
    try:
        async with gate:
            data = await _ask_retry(complete, JUDGE_SYSTEM,
                                    f"引用先の本文（抜粋）:\n{passages}\n\n"   # 本文を先に置く（同じ出典の続きの呼び出しでプレフィックスを使い回せる）
                                    f"主張:\n{text}\n" + (f"（英訳: {english}）\n" if english else "") + "\n指定 JSON だけを返す。", "claim_judge", JUDGE_SCHEMA, JUDGE_TOKENS)
        v = data.get("verdict") if data.get("verdict") in ("supported", "partially_supported", "contradicted", "inferred", "not_found") else "not_found"
        return v, str(data.get("quote", "")), str(data.get("reason", "")), list(data.get("missing_conditions") or []), False
    except Exception:
        v, r = _heuristic(claim, passages, full)
        return v, "", r + FALLBACK_NOTE, [], True


def _postcheck(text: str, verdict: str, quote: str, reason: str, source_text: str, flags: list[str]) -> tuple[str, str, str]:
    """LLM の判定の後始末: 架空の引用は格下げ、supported は数値を本文と照らす（丸め・表記の違いは許す）。"""
    if quote and not quote_in(quote, source_text):
        if "fabricated_quote" not in flags:
            flags.append("fabricated_quote")   # 引用が本文に無い = 架空の引用
        quote = ""
        if verdict in ("supported", "contradicted"):
            verdict = "partially_supported" if verdict == "supported" else "not_found"
            reason += "（引用が本文に無いため格下げ）"
    if verdict == "supported":
        qs = [q for q in rn.extract_quantities(text) if q.dimension not in ("percent",)]
        flat = source_text.replace(",", "")
        if qs and not all(rn.values_match(q, source_text, 0.03) or f"{q.value:g}" in flat for q in qs):
            verdict, reason = "partially_supported", reason + "（主張の数値が本文の値と一致しない）"
    return verdict, quote, reason


def _explain(verdict: str, reason: str, tried: list[tuple[int, str, int]]) -> str:
    """理由が空のまま残さない。どの出典の本文（何字）を見て、何が無かったかを書く。"""
    if reason.strip():
        return reason.strip()
    seen = "・".join(f"[{n}]「{title[:40]}」（{size} 字）" for n, title, size in tried[:4]) or "引用先"
    if verdict == "not_found":
        return f"出典 {seen} の本文を照合したが、主張の数値・語に当たる記述が見当たらなかった"
    return f"出典 {seen} の本文を照合した判定（LLM は理由を返さなかった）"


def _prejudge(claim: dict, sources: list[dict], search_all: bool = False) -> tuple[dict, dict[int, str] | None]:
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
    pool = valid if valid else ([] if not search_all else list(range(1, len(sources) + 1)))
    if not pool:
        res["verdict"] = "not_found"
        res["reasons"].append("引用先の出典の印が付いていない文のため、照合する先が無い" if not claim["cited"]
                              else "有効な引用先が無い（出典の番号が範囲外）")
        return res, None
    usable = {n: str(sources[n - 1].get("snippet") or "") for n in pool}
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


async def _judge_pair(claim: dict, english: str, n: int, t: str, complete: Complete | None, gate: asyncio.Semaphore,
                      embed: Embed | None, flags: list[str]) -> tuple[dict, bool]:
    """1 つの主張を 1 つの出典 n（本文 t）に照合する（切り出し → NLI → 弱い判定は広い切り出しで再判定）。返り値 (候補, LLM 失敗で落ちたか)。"""
    text = claim["text"]
    retrieval = f"{text} {english}"
    short = t if len(t) <= 3500 else (await candidate_passages(retrieval, t, embed))[0]
    verdict, quote, reason, miss, fb = await _nli(claim, english, short, t, complete, gate)
    if (verdict in ("not_found", "partially_supported", "inferred") and complete is not None
            and claim_priority(claim) >= WIDE_MIN_PRIORITY):
        # 食い違い・弱い判定は、広い切り出し（段落単位・前後 2 文・冒頭の要旨つき）で再判定して強い方を採る。数値・比較・結論の主張だけ
        wide = t if len(t) <= 9000 else (await candidate_passages(retrieval, t, embed, k=6, max_chars=8000, window=2, head=1500))[0]
        if wide != short:
            v2, q2, r2, m2, fb2 = await _nli(claim, english, wide, t, complete, gate)
            fb = fb or fb2
            if _RANK[v2] > _RANK[verdict] or (v2 == "contradicted" and verdict == "not_found"):
                verdict, quote, reason, miss = v2, q2, r2 + "（広い切り出しで再判定）", m2
    verdict, quote, reason = _postcheck(text, verdict, quote, reason, t, flags)
    return {"verdict": verdict, "quote": quote, "reason": reason, "miss": miss}, fb


def _tried(sources: list[dict], usable: dict[int, str]) -> list[tuple[int, str, int]]:
    return [(n, str(sources[n - 1].get("title") or ""), len(t)) for n, t in usable.items()]


async def _judge_single(res: dict, claim: dict, usable: dict[int, str], sources: list[dict], complete: Complete | None,
                        gate: asyncio.Semaphore, embed: Embed | None) -> dict:
    """1 件ずつの照合（英訳して、引用先ごとに _judge_pair）。LLM なし・単独の judge_claim・バッチの失敗の後始末に使う。"""
    best_no = None
    best: dict[str, Any] = {"verdict": "not_found", "quote": "", "reason": ""}
    fell_back = False
    per: dict[int, str] = {}
    english = await _to_english(claim["text"], complete, gate)  # 日英の意味の照合: 主張を英語にして語の一致でも切り出す
    for n, t in usable.items():
        cand, fb = await _judge_pair(claim, english, n, t, complete, gate, embed, res["flags"])
        per[n] = cand["verdict"]
        fell_back = fell_back or fb
        if _RANK[cand["verdict"]] > _RANK[best["verdict"]]:
            best, best_no = cand, n
    return _finish(res, best, best_no, _tried(sources, usable), fell_back and complete is not None, per)


async def _judge_batch(items: list[tuple[dict, dict]], n: int, sources: list[dict], complete: Complete, gate: asyncio.Semaphore,
                       embed: Embed | None) -> list[dict | None]:
    """出典 n を引く複数の主張（同じ文の原子を含む）を 1 回の呼び出しで判定する。返り値は items と同じ順の候補（判定が返らなかった主張・
    呼び出しの失敗は None。呼び出し側が 1 件ずつの判定へ回す）。prompt は「本文 → 主張」の順（同じ出典の続きでプレフィックスを使い回せる）。"""
    t = str(sources[n - 1].get("snippet") or "")
    texts = [c["text"] for _, c in items]
    joined = " ".join(texts)
    english = await _to_english(joined, complete, gate) if len(t) > 6000 else ""   # 英訳はバッチ（同じ文・段落の主張）ごとに 1 回

    async def passage(wide: bool) -> str:
        if len(t) <= (9000 if wide else 6000):
            return t
        parts: list[str] = []
        for text in texts:
            kw = dict(k=6, max_chars=4000, window=2, head=1500) if wide else dict(k=3, max_chars=2400)
            got = (await candidate_passages(f"{text} {english}", t, embed, **kw))[0]
            if got not in parts:
                parts.append(got)
        return " … ".join(parts)[:9000]

    async def ask(sub: list[tuple[dict, dict]], body: str) -> dict[int, dict]:
        listing = "\n".join(f"{i}. {c['text']}" for i, (_, c) in enumerate(sub, 1))
        async with gate:
            data = await _ask_retry(complete, BATCH_SYSTEM,
                                    f"引用先の本文（抜粋）:\n{body}\n\n主張（番号つき）:\n{listing}\n" + (f"（英訳: {english}）\n" if english else "") +
                                    "\n全部の番号の判定を results に入れた指定 JSON だけを返す。",
                                    "claim_judge_batch", BATCH_SCHEMA, BATCH_BASE_TOKENS + 320 * len(sub))
        out = {}
        for row in data.get("results") or []:
            try:
                i = int(row.get("id"))
            except (TypeError, ValueError):
                continue
            if 1 <= i <= len(sub) and i not in out:
                v = row.get("verdict") if row.get("verdict") in _RANK else "not_found"
                out[i] = {"verdict": v, "quote": str(row.get("quote", "")), "reason": str(row.get("reason", "")),
                          "miss": list(row.get("missing_conditions") or [])}
        return out

    try:
        got = await ask(items, await passage(False))
    except Exception:
        return [None] * len(items)
    # 弱い判定（not_found・partially_supported・inferred）は、数値・比較・結論の主張だけ、広い切り出しで 1 回だけ再判定して強い方を採る
    weak = [i for i in range(1, len(items) + 1) if i in got and got[i]["verdict"] in ("not_found", "partially_supported", "inferred")
            and claim_priority(items[i - 1][1]) >= WIDE_MIN_PRIORITY]
    wide_body = await passage(True) if weak else ""
    if weak and wide_body != await passage(False):
        try:
            again = await ask([items[i - 1] for i in weak], wide_body)
            for j, i in enumerate(weak, 1):
                if j in again and (_RANK[again[j]["verdict"]] > _RANK[got[i]["verdict"]]
                                   or (again[j]["verdict"] == "contradicted" and got[i]["verdict"] == "not_found")):
                    got[i] = {**again[j], "reason": again[j]["reason"] + "（広い切り出しで再判定）"}
        except Exception:
            pass
    out: list[dict | None] = []
    for i, (res, claim) in enumerate(items, 1):
        row = got.get(i)
        if row is None:
            out.append(None)
            continue
        verdict, quote, reason = _postcheck(claim["text"], row["verdict"], row["quote"], row["reason"], t, res["flags"])
        out.append({"verdict": verdict, "quote": quote, "reason": reason, "miss": row["miss"]})
    return out


async def judge_claim(claim: dict, sources: list[dict], complete: Complete | None, gate: asyncio.Semaphore,
                      embed: Embed | None = None, search_all: bool = False, llm: bool = True) -> dict:
    """llm=False は決定論の検査（数値・物理式・式で導ける・引用先が無い）までで止め、LLM の照合が要る主張は not_checked にする。"""
    res, usable = _prejudge(claim, sources, search_all)
    if usable is None:
        return res
    if not llm:
        return _skip(res, None)
    return await _judge_single(res, claim, usable, sources, complete, gate, embed)


# ---- 重複のまとめ・重要度・バッチ・時間の予算 -----------------------------------------------------------------
_COMPARE = re.compile(r"比べ|比較|より(?:も)?(?:高|低|大|小|優|劣|薄|厚)|上回|下回|倍|優れ|劣る|vs\.?|versus|higher|lower|exceed", re.I)
_CONCLUDE = re.compile(r"推奨|べき|必要|結論|採用|選定|設計|優先|望まし|最適|recommend|should|must", re.I)
_STRAY_MARK = re.compile(r"\[R[A-Za-z]\d{0,3}\]|\[R\d{1,3}\]")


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


def group_duplicates(atoms: list[dict]) -> tuple[list[dict], dict[str, str]]:
    """同じ・ほぼ同じ主張を 1 つにまとめる。数値と単位が同じで、語の重なり（Dice）が高く、引用先が同じ（どちらかが無しでもよい）もの。
    返り値は (代表の主張の一覧〔元の順〕, 重複の id → 代表の id)。代表は引用先を持つもの（無ければ最初）。"""
    clusters: dict[tuple, list[list[tuple[dict, set[str], frozenset]]]] = {}
    for a in atoms:
        clean = _STRAY_MARK.sub("", _CITE.sub("", a["text"]))
        nums = frozenset(f"{x:g}" for x in rn.numbers_in(clean))
        qsig = frozenset((q.dimension, float(f"{q.si:.4g}")) for q in rn.extract_quantities(clean))
        key = (nums, qsig)
        terms, cited = _terms(clean), frozenset(a["cited"])
        thr = DUP_DICE_BY_NUMBERS.get(len(nums), DUP_DICE_MANY)
        for group in clusters.setdefault(key, []):
            _, t0, c0 = group[0]
            if (cited == c0 or not cited or not c0) and t0 and terms and 2 * len(t0 & terms) / (len(t0) + len(terms)) >= thr:
                group.append((a, terms, cited))
                break
        else:
            clusters[key].append([(a, terms, cited)])
    dup_of: dict[str, str] = {}
    rep_ids: set[str] = set()
    for groups in clusters.values():
        for group in groups:
            rep = max(group, key=lambda g: (len(g[0]["cited"]) > 0, -group.index(g)))[0]
            rep_ids.add(rep["id"])
            for member, _, _ in group:
                if member["id"] != rep["id"]:
                    dup_of[member["id"]] = rep["id"]
    return [a for a in atoms if a["id"] in rep_ids], dup_of


def _copy_verdict(rep: dict, claim: dict) -> dict:
    """代表の判定を、重複の主張へ写す（元の主張の id を dup_of に記録）。"""
    out = copy.deepcopy(rep)
    for k in ("id", "sid", "at", "text", "cited"):
        if k in claim:
            out[k] = claim[k]
    out["dup_of"] = rep["id"]
    out["reasons"] = [f"同じ主張 {rep['id']} の判定を写した（数値・単位が同じで語の重なりが高い）"] + [r for r in rep["reasons"] if r]
    return out


async def judge_all(atoms: list[dict], sources: list[dict], complete: Complete | None, gate: asyncio.Semaphore, embed: Embed | None = None,
                    *, parallel: int = 1, time_budget_s: float | None = VERIFY_TIME_BUDGET_S, check_limit: int | None = None,
                    stats: dict | None = None, hard_stop: bool = False) -> list[dict]:
    """全部の主張を判定する。重複は 1 回だけ照合して写し、同じ出典の短い主張はバッチで判定し、重要度の高い順に時間の予算まで進める。
    予算を超えた残りは not_checked（決定論の検査は全件で済ませてある）。返り値は atoms と同じ順。
    hard_stop=True なら、予算の時点で返事待ちの照合もやめて not_checked にする（既定は、始めた照合の返事を待つ）。"""
    st = stats if stats is not None else {}
    st.update(atoms=len(atoms), duplicates=0, batches=0, batch_items=0, singles=0, batch_fallback_singles=0, skipped=0)
    reps, dup_of = group_duplicates(atoms)
    st["duplicates"] = len(dup_of)
    results: dict[str, dict] = {}
    pending: list[tuple[dict, dict, dict[int, str]]] = []
    for a in reps:
        res, usable = _prejudge(a, sources)
        if usable is None:
            results[a["id"]] = res
        else:
            pending.append((res, a, usable))
    jobs: list[dict] = []
    acc: dict[str, dict] = {}   # 引用先が複数の主張は、出典ごとの判定の候補を集めて最良を採る
    if complete is None:   # LLM なしは安いので全部（判定は語・数値の一致）
        jobs = [{"prio": 0, "source": 0, "kind": "single", "items": [(r, a, u)]} for r, a, u in pending]
    else:
        by_source: dict[int, list[tuple[dict, dict]]] = {}
        for r, a, u in pending:
            acc[a["id"]] = {"res": r, "usable": u, "left": len(u), "best": {"verdict": "not_found", "quote": "", "reason": ""},
                            "best_no": None, "fb": False, "skipped": False, "per": {}}
            for n in u:
                by_source.setdefault(n, []).append((r, a))
        for n, group in by_source.items():
            # 出典ごとに、同じ文（sid）の原子を続けて 1 回の呼び出しへ（文は重要度の高い順）。長い主張・引用先が複数の主張もここへ入れる
            by_sid: dict[str, list[tuple[dict, dict]]] = {}
            for r, a in group:
                by_sid.setdefault(a.get("sid") or a["id"], []).append((r, a))
            chunk: list[tuple[dict, dict]] = []
            chars = 0

            def flush() -> None:
                nonlocal chunk, chars
                if chunk:
                    jobs.append({"prio": max(claim_priority(a) for _, a in chunk), "source": n, "kind": "batch", "items": chunk})
                chunk, chars = [], 0
            for sg in sorted(by_sid.values(), key=lambda g: -max(claim_priority(a) for _, a in g)):
                for r, a in sorted(sg, key=lambda x: -claim_priority(x[1])):
                    if chunk and (len(chunk) >= BATCH_SIZE or chars + len(a["text"]) > BATCH_MAX_CHARS):
                        flush()
                    chunk.append((r, a))
                    chars += len(a["text"])
            flush()
    # 同じ出典の仕事を続けて流す（プレフィックスの再利用）。出典の順は、その出典の仕事の最高の重要度が高い順
    source_prio: dict[int, int] = {}
    for j in jobs:
        source_prio[j["source"]] = max(source_prio.get(j["source"], -1), j["prio"])
    jobs.sort(key=lambda j: (-source_prio[j["source"]], j["source"], -j["prio"]))
    queue = collections.deque(jobs)
    started = time.monotonic()
    counted: set[str] = set()

    def settle(cid: str) -> None:
        e = acc[cid]
        if e["left"] > 0:
            return
        if e["skipped"] and e["best"]["verdict"] not in ("supported", "contradicted"):
            results[cid] = _skip(e["res"], time_budget_s)   # 一部の出典しか照合できず、強い判定が無い: 照合したことにしない
            st["skipped"] += 1
        else:
            results[cid] = _finish(e["res"], e["best"], e["best_no"], _tried(sources, e["usable"]), e["fb"] and complete is not None, e["per"])

    def offer(cid: str, n: int, cand: dict, fb: bool) -> None:
        e = acc[cid]
        e["left"] -= 1
        e["fb"] = e["fb"] or fb
        e["per"][n] = cand["verdict"]
        if _RANK[cand["verdict"]] > _RANK[e["best"]["verdict"]]:
            e["best"], e["best_no"] = cand, n
        settle(cid)

    def give_up(cid: str) -> None:
        acc[cid]["left"] -= 1
        acc[cid]["skipped"] = True
        settle(cid)

    async def worker() -> None:
        while queue:
            job = queue.popleft()
            new = [it for it in job["items"] if it[-1]["id"] not in counted] if job["kind"] == "batch" else job["items"]
            over = (time_budget_s is not None and time.monotonic() - started > time_budget_s) or (
                check_limit is not None and len(counted) >= check_limit and bool(new))
            if over:
                if job["kind"] == "batch":
                    for _, a in job["items"]:
                        give_up(a["id"])
                else:
                    for r, a, _ in job["items"]:
                        results[a["id"]] = _skip(r, time_budget_s)
                        st["skipped"] += 1
                continue
            if job["kind"] == "single":
                counted.update(a["id"] for _, a, _ in job["items"])
                for r, a, u in job["items"]:
                    st["singles"] += 1
                    results[a["id"]] = await _judge_single(r, a, u, sources, complete, gate, embed)
                continue
            n = job["source"]
            counted.update(a["id"] for _, a in job["items"])
            st["batches"] += 1
            st["batch_items"] += len(job["items"])
            cands = await _judge_batch(job["items"], n, sources, complete, gate, embed)
            for (r, a), cand in zip(job["items"], cands):
                if cand is not None:
                    offer(a["id"], n, cand, False)
                    continue
                st["batch_fallback_singles"] += 1   # 判定が返らなかった（この出典との）組だけ 1 件ずつ
                st["singles"] += 1
                english = await _to_english(a["text"], complete, gate)
                cand, fb = await _judge_pair(a, english, n, str(sources[n - 1].get("snippet") or ""), complete, gate, embed, r["flags"])
                offer(a["id"], n, cand, fb)

    workers = [asyncio.ensure_future(worker()) for _ in range(max(1, parallel))]
    try:
        if hard_stop and time_budget_s is not None:
            await asyncio.wait(workers, timeout=time_budget_s)
            if late := [w for w in workers if not w.done()]:
                for w in late:
                    w.cancel()
                await asyncio.gather(*late, return_exceptions=True)
                for cid in [cid for cid, e in acc.items() if e["left"] > 0]:
                    acc[cid].update(left=0, skipped=True)
                    settle(cid)
        await asyncio.gather(*(w for w in workers if not w.cancelled()))
    finally:
        for w in workers:
            w.cancel()
    st["seconds"] = round(time.monotonic() - started, 1)
    by_id = {a["id"]: a for a in atoms}
    for dup, rep in dup_of.items():
        results[dup] = _copy_verdict(results[rep], by_id[dup])
    return [results[a["id"]] for a in atoms]


# ---- 出典の番号の崩れ ----------------------------------------------------------------------------------------
def citation_issues(report: str, source_count: int) -> dict:
    """英字の印（[RD]・[RA]・[R12]）と、範囲外の番号（[0]・[100]）を数える。生成側の誤り。"""
    letters = _STRAY_MARK.findall(report)
    out_of_range = [int(n) for n in _CITE.findall(report) if not 1 <= int(n) <= source_count]
    return {"total": len(letters) + len(out_of_range), "letter": len(letters), "out_of_range": len(out_of_range),
            "examples": sorted(set(letters))[:6] + [f"[{n}]" for n in sorted(set(out_of_range))[:4]]}


def sanitize_citations(report: str) -> tuple[str, int]:
    """生成側で混じる英字の出典の印を直す: [R12] は [12] へ、[RD] のような番号の無い印は消す（番号が分からない）。返り値は (直した文, 直した数)。"""
    n = 0

    def number(m: re.Match) -> str:
        nonlocal n
        n += 1
        return f"[{m.group(1)}]"

    out = re.sub(r"\[R(\d{1,3})\]", number, report)

    def drop(_m: re.Match) -> str:
        nonlocal n
        n += 1
        return ""

    out = re.sub(r"\[R[A-Za-z]\d{0,3}\]", drop, out)
    return out, n


# ---- ⑧ 最終の品質の関門 ------------------------------------------------------------------------------------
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
                 health: dict | None = None, citation: dict | None = None, not_checked: int = 0, recheck_not_checked: int = 0, followup_cut: int = 0,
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
    if recheck_not_checked:
        extra.append({"kind": "recheck_not_checked", "detail": f"{recheck_not_checked} 件は、追加で見つけた資料との再照合が時間の上限で終わらず未照合"})
    if followup_cut:
        extra.append({"kind": "followup_time_limit", "detail": f"{followup_cut} 件は、根拠を探す追加の検索が時間の上限で終わらなかった"})
    if health and health["fallback"]:
        extra.append({"kind": "llm_fallback", "detail": f"LLM の失敗で LLM なしの判定に落ちた主張 {health['fallback']} 件（by=fallback。判定は粗い）"})
    if citation and citation["total"]:
        extra.append({"kind": "broken_citations", "detail": f"出典の番号が壊れている {citation['total']} 件"
                      f"（英字の印 {citation['letter']}・範囲外 {citation['out_of_range']}。例 {' '.join(citation['examples'][:5])}）"})
    for c in fixed[:20]:
        extra.append({"kind": "contradicted_fixed", "id": c["id"], "detail": c["text"][:120] + "（誤りと判定・直すか削った）"})
    return {"status": status or ("needs_review" if uniq else "passed"), "blockers": uniq[:30], "warnings": extra + warnings}


INFRA_BLOCKERS = ("llm_fallback_many",)     # 内容の誤りではなく、検証の道具（LLM の呼び出し）の失敗が多いことを示す blocker
MISSING_BLOCKERS = ("missing_sections",)    # 内容の誤りではなく、章が欠けていることを示す blocker（冒頭の知らせは deep_research が章の題つきで書く）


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


# ---- ⑤⑥ 追加検索・書き分け・全体 --------------------------------------------------------------------------
def _followup_query(claim: dict, kind: str) -> str:
    base = re.sub(r"\s+", " ", claim["text"])[:140]
    if kind == "contradiction":
        return f"{base} erratum OR correction OR contradicts"
    return f"{base} measurement conditions thickness frequency original paper"


_DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>\])]+")


def _clean_title(title: str) -> str:
    return re.split(r"\s[-|–—]\s", re.sub(r"\s+", " ", str(title or "")).strip())[0][:160]


def numeric_queries(claim: dict, sources: list[dict]) -> list[str]:
    """数値の再検索の狙いを絞った検索語（数値＋条件、出典の題名・DOI）。ふつうの gap_fill の汎用の語より当たりやすい。"""
    text = _CITE.sub("", claim["text"])
    quants = [q.text for q in rn.extract_quantities(text)][:2]
    plain = re.sub(r"\s+", " ", text)[:110]
    out = [f"{' '.join(quants)} {plain} measured"]
    for n in claim.get("cited", [])[:2]:
        if 1 <= n <= len(sources):
            src = sources[n - 1]
            doi = _DOI.search(f"{src.get('url', '')} {src.get('snippet', '')[:3000]}")
            title = _clean_title(src.get("title", ""))
            if doi:
                out.append(f"{doi.group(0).rstrip('.,;')} {' '.join(quants)}")
            elif title and len(title) > 12:
                out.append(f'"{title}" {" ".join(quants)}')
            break
    return list(dict.fromkeys(out))


def direct_urls(claim: dict, sources: list[dict]) -> list[str]:
    """引用先の本文が取れていないとき、その文献を直接探す URL（DOI の解決・Europe PMC・arXiv の題名検索）。"""
    from urllib.parse import quote

    urls = []
    for n in claim.get("cited", [])[:2]:
        if not 1 <= n <= len(sources):
            continue
        src = sources[n - 1]
        if len(str(src.get("snippet") or "")) >= 400:
            continue
        doi = _DOI.search(f"{src.get('url', '')} {src.get('snippet', '')}")
        title = _clean_title(src.get("title", ""))
        if doi:
            d = doi.group(0).rstrip(".,;")
            urls += [f"https://doi.org/{d}",
                     f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:{quote(d)}&format=json&resultType=core&pageSize=1"]
        if title and len(title) > 12:
            urls.append(f"http://export.arxiv.org/api/query?search_query=ti:{quote(chr(34) + title + chr(34))}&max_results=1")
        if src.get("url") and not str(src["url"]).startswith("http://export.arxiv"):
            urls.append(str(src["url"]))
    return list(dict.fromkeys(urls))


FOLLOWUP_PARALLEL = 3       # 追加の検索・取得を同時に走らせる数（検索元に断られないよう少なめ）
TRANSLATE_PART, SEARCH_PART = 1 / 3, 2 / 3      # 追加の検索の時間のうち、翻訳・検索を終える時点。残りは本文の取得に使う


class _TimeUp(Exception):
    """追加の検索の時間の上限に達した。"""


async def _search_more(claims: list[dict], sources: list[dict], numeric_ids: set[str], *, search: Callable[[str], Awaitable[list[dict]]],
                       fetch: Callable[[str], Awaitable[str]] | None, ledger: BudgetLedger, complete: Complete | None, gate: asyncio.Semaphore, limit_s: float | None) -> tuple[dict[str, list[dict]], dict]:
    """不足・矛盾の主張のために、資料を探して読む。戻り値は 主張の id → 見つけた資料（本文つき）と、記録。
    検索語と URL は 1 回だけ実行し、結果は同じものを求めた主張の全部に渡す（同じ文献を引く主張の 2 つ目が「見つからない」にならないように）。
    limit_s 秒で止める。時間で見終わらなかった主張には followup_cut を付ける（検索の回数の予算で探さなかった分は含めない）。"""
    started = time.monotonic()
    todo = [(c, "numeric") for c in sorted((c for c in claims if c["id"] in numeric_ids), key=lambda c: -claim_priority(c))]
    seen_sid: set[str] = set()
    same_sentence = []      # 同じ文の主張は 1 回の検索でまとめて探す（結果は後で写す）
    for claim, stage in list(todo):
        if claim.get("sid"):
            if claim["sid"] in seen_sid:
                todo.remove((claim, stage))
                same_sentence.append(claim)
            seen_sid.add(claim["sid"])
    numeric = [c for c, _ in todo]
    todo += [(c, "contradiction") for c in claims if c["verdict"] == "contradicted" and "numeric" not in c.get("flags", [])
             and not c["findings"] and not c.get("dup_of")]
    todo += [(c, "gap_fill") for c in claims if (c["verdict"] == "not_found" or c["facets"]["applicability"] == "conditions_missing")
             and not c.get("dup_of") and c["id"] not in numeric_ids]
    contra_todo = sum(1 for _, st in todo if st == "contradiction")
    slots = asyncio.Semaphore(FOLLOWUP_PARALLEL)
    query_found: dict[str, list[dict] | None] = {}      # 検索語 → 結果（None = 時間切れ・回数の予算切れで実行していない）
    pages: dict[str, str | None] = {}                    # URL → 本文（None = 時間切れ）
    found_by: dict[str, list[dict]] = {}
    cut_ids: set[str] = set()

    def room(part: float) -> float | None:      # 始めから limit_s × part 秒の時点までの残り
        return None if limit_s is None else limit_s * part - (time.monotonic() - started)

    async def timed(part: float, work: Callable[[], Awaitable[Any]]) -> Any:
        """room(part) だけ待つ。残りが無ければ始めずに _TimeUp。相手の側の時間切れ（TimeoutError）は、ふつうの失敗としてそのまま上げる。"""
        left = room(part)
        if left is not None and left <= 0:
            raise _TimeUp
        try:
            return await asyncio.wait_for(work(), left)
        except asyncio.TimeoutError:
            if left is None or room(part) > 0.01:
                raise
            raise _TimeUp from None

    def searches_left(stage: str) -> int:   # 数値: 不足の補完 → 収集の残り → 矛盾と反証の予約の余り（矛盾の主張の分は残す）
        if stage != "numeric":
            return ledger.left(stage)
        return max(0, ledger.left("gap_fill")) + max(0, ledger.left("quantitative")) + max(0, ledger.left("contradiction") - contra_todo)

    def take(stage: str) -> bool:
        if stage != "numeric":
            return ledger.take(stage)
        return ledger.take("gap_fill") or ledger.take("quantitative") or (ledger.left("contradiction") > contra_todo and ledger.take("contradiction"))

    async def run_queries(wanted: list[tuple[dict, str, str]], *, first: bool) -> None:
        late: set[str] = set()      # 時間が足りれば探せた検索語（回数の予算で探さなかった分は入れない）
        skipped = 0

        async def one(q: str, stage: str) -> None:
            nonlocal skipped
            async with slots:
                left = room(SEARCH_PART)
                if left is not None and left <= 0:
                    if searches_left(stage) > skipped:
                        skipped += 1
                        late.add(q)
                    return
                if not take(stage):
                    return
                try:
                    query_found[q] = (await timed(SEARCH_PART, lambda: search(q)))[:3]
                except _TimeUp:
                    late.add(q)
                except Exception:  # noqa: BLE001  1 つの検索の失敗で止めない
                    query_found[q] = []

        fresh = {q: stage for _, q, stage in reversed(wanted) if q not in query_found}
        query_found.update(dict.fromkeys(fresh))
        await asyncio.gather(*(one(q, fresh[q]) for q in dict.fromkeys(q for _, q, _ in wanted) if q in fresh))
        for claim, q, stage in wanted:
            if query_found[q] is not None:
                claim.setdefault("researched", []).append(q[:160])
                found_by.setdefault(claim["id"], []).extend(query_found[q] or [])
            elif first and q in late:
                cut_ids.add(claim["id"])

    async def read(urls: list[str]) -> None:
        async def one(url: str) -> None:
            async with slots:
                try:
                    pages[url] = str(await timed(1.0, lambda: fetch(url)) or "")[:12_000]
                except _TimeUp:
                    pages[url] = None
                except Exception:  # noqa: BLE001
                    pages[url] = ""
        await asyncio.gather(*(one(u) for u in dict.fromkeys(urls) if u not in pages))

    # 日本語の主張は英語でも探す（資料は英語が多い）。訳すのは、回数の予算で探せる分だけ
    async def english(claim: dict) -> str:
        try:
            return await timed(TRANSLATE_PART, lambda: _to_english(re.sub(r"\s+", " ", _CITE.sub("", claim["text"])), complete, gate))
        except (_TimeUp, asyncio.TimeoutError):
            return ""

    texts = await asyncio.gather(*(english(c) for c in numeric[: searches_left("numeric")]))
    queries: dict[str, list[str]] = {}
    for i, claim in enumerate(numeric):
        qs, en = numeric_queries(claim, sources), texts[i] if i < len(texts) else ""
        queries[claim["id"]] = ([f"{en[:200]} {' '.join(q.text for q in rn.extract_quantities(claim['text'])[:2])}".strip()] if en else qs[:1]) + qs[1:]
    # 1 周目: 主張ごとに最良の検索語を 1 本。2 周目: 数値の主張だけ、出典の題名・DOI の検索語
    await run_queries([(c, queries[c["id"]][0] if st == "numeric" else _followup_query(c, st), st) for c, st in todo], first=True)
    await run_queries([(c, q, "numeric") for c in numeric for q in queries[c["id"]][1:2]], first=False)

    if fetch is not None:
        # 出典の題名が分かるのに本文が無い: 文献を直接取る（検索の予算は使わない）
        direct = {c["id"]: direct_urls(c, sources)[:3] for c in numeric}
        await read([u for c in numeric for u in direct[c["id"]]])
        for claim in numeric:
            cited = next((sources[n - 1] for n in claim.get("cited") or [] if 1 <= n <= len(sources)), {})
            for url in direct[claim["id"]]:
                text = pages[url]
                if text is None:
                    cut_ids.add(claim["id"])
                elif len(text) >= 200:
                    claim.setdefault("researched", []).append(url[:160])
                    # 直接取った文献は、検索で見つけた物より先に見る（引用先そのもの）
                    found_by.setdefault(claim["id"], []).insert(0, {"title": _clean_title(cited.get("title", "")) or url, "url": url, "snippet": text, "source": "direct", "read": True})
    searched = {cid: found[:5] for cid, found in found_by.items() if found}
    # 引用先が同じ主張どうしでも分け合う（自分では何も見つからなかった主張だけ）
    by_source: dict[int, list[dict]] = {}
    for claim in numeric:
        for n in (claim.get("cited") or [])[:1]:
            if claim["id"] in searched:
                by_source.setdefault(n, searched[claim["id"]])
    for claim in numeric:
        shared = by_source.get(next(iter(claim.get("cited") or []), 0))
        if shared and claim["id"] not in searched:
            searched[claim["id"]] = shared
    if fetch is not None:      # 検索の抜粋だけの資料は、本文を読む
        short = [str(i["url"]) for found in searched.values() for i in found if i.get("url") and len(str(i.get("snippet") or "")) < 400]
        await read(short)
        for cid, found in searched.items():
            if any(pages.get(str(i.get("url")), "") is None for i in found):
                cut_ids.add(cid)
            searched[cid] = [{**i, "snippet": pages[str(i["url"])], "read": True} if pages.get(str(i.get("url"))) and not i.get("read") else i for i in found]
    for claim in same_sentence:
        rep = next(c for c in numeric if c["sid"] == claim["sid"])
        if rep["id"] in searched:
            searched[claim["id"]] = searched[rep["id"]]
        claim["researched"] = list(rep.get("researched", []))
        if rep["id"] in cut_ids:
            cut_ids.add(claim["id"])
    for claim in claims:
        if claim["id"] in cut_ids:
            claim["followup_cut"] = True
            claim["reasons"].append("根拠を探す追加の検索は、時間の上限のため最後まで終わっていない")
    return searched, {"claims": len(todo), "queries": sum(v is not None for v in query_found.values()), "pages": sum(v is not None for v in pages.values()),
                      "not_searched": len(cut_ids), "seconds": round(time.monotonic() - started, 1), "limit_s": None if limit_s is None else round(limit_s, 1)}


async def verify_report(
    report: str, sources: list[dict], *, complete: Complete | None, ledger: BudgetLedger | None = None,
    search: Callable[[str], Awaitable[list[dict]]] | None = None, fetch: Callable[[str], Awaitable[str]] | None = None,
    embed: Embed | None = None, parallel: int = 1, emit: Callable[..., None] | None = None,
    time_budget_s: float | None = VERIFY_TIME_BUDGET_S, check_limit: int | None = None, citation_fix: bool = True,
    citation_stage: bool = False, missing_sections: list[dict] | None = None, key_only: bool = False,
) -> dict:
    """検証の段の全体。key_only=True なら、数値・比較・結論の文だけを分解の前に選んで照合し、残りは「未照合」と数える。
    そのときは、照合の後の LLM の書き直しをしない（根拠の無い数値・誤りの文は決まりだけで外す）。sources は 1 始まりの番号の順（追加検索で見つけた資料は末尾へ足す）。返り値の report は書き分け済み。"""
    gate = asyncio.Semaphore(max(1, parallel))
    sources = list(sources)
    note = (lambda *a, **k: None) if emit is None else emit
    note("verify_atomize", "主張を 1 つの事実ずつに分けています")
    scope: dict | None = None
    if key_only:      # 一覧は 1 項目 1 事柄で書かせているので、LLM で分けず文のまま使う（分解だけで 30 秒かかり、58 文が 63 件になっただけだった）
        scoped, scope = key_sentences(report)
        atoms = await atomize(scoped, None, gate)
        for a in atoms:
            a["lead"] = 0 <= a["at"] < scope["lead_end"]
    else:
        atoms = await atomize(report, complete, gate)
    note("verify_judge", f"{len(atoms)} 件の主張を引用先の本文と照合しています", claims_done=0, claims_total=len(atoms))
    # 全部の原子を記録する（先頭の件数で切らない）。重複は 1 回だけ照合して写し、同じ出典の短い主張はバッチで判定する。
    # LLM の照合は重要度の高い順に time_budget_s（秒）まで・並列は parallel（モデルの空き枠）。残りは not_checked（決定論の検査は全件で済む）
    issues = citation_issues(report, len(sources))
    stats: dict = {}
    claims = await judge_all(atoms, sources, complete, gate, embed, parallel=parallel, time_budget_s=time_budget_s,
                             check_limit=check_limit, stats=stats, hard_stop=key_only)
    if scope is not None:
        stats["scope"] = scope
    counts = verdict_counts(claims)
    note("verify_judged", f"根拠の判定 {counts}（重複 {stats['duplicates']} 件は写し・バッチ {stats['batches']} 回）",
         claims_done=len(atoms)-counts[NOT_CHECKED], claims_total=len(atoms))

    # ⑤ 不足・矛盾・条件の欠けを、予約した予算で追加検索。根拠の無い数値（数値＋単位があり not_found・unverifiable・not_checked）を先に、
    #   数値と条件・出典の題名・DOI で狙いを絞って探す。予算は gap_fill を使い切ったら収集の段の残りを借りる。
    new_sources: list[dict] = []
    if search is not None and ledger is not None:
        from app.workflows import research_quality as rq

        numeric_ids = {c["id"] for c in rq.ungrounded_numeric(claims) if not c.get("dup_of")}
        follow_limit = None if time_budget_s is None else max(time_budget_s - stats["seconds"], time_budget_s * RECHECK_MIN_SHARE)
        searched, stats["followup"] = await _search_more(claims, sources, numeric_ids, search=search, fetch=fetch, ledger=ledger, complete=complete,
                                                         gate=gate, limit_s=follow_limit)
        # 見つけた資料に番号を付ける。元の出典と同じ URL で、前より長い本文が取れたときは、その出典の本文の後ろへ足す（番号は増やさない）。
        # 差し替えると、同意の案内だけの長いページなどで、支持済みの主張の根拠が消える
        number = {str(s.get("url")): n for n, s in enumerate(sources, 1) if s.get("url")}
        refreshed: set[int] = set()
        for item in (i for found in searched.values() for i in found if i.get("url")):
            n = number.get(str(item["url"]))
            if n is None:
                new_sources.append(item)
                number[str(item["url"])] = len(sources) + len(new_sources)
            elif n <= len(sources) and n not in refreshed and item.get("read") and len(str(item["snippet"])) > len(str(sources[n - 1].get("snippet") or "")):
                old = str(sources[n - 1].get("snippet") or "")
                sources[n - 1] = {**sources[n - 1], "snippet": item["snippet"] if old in str(item["snippet"]) else f"{old}\n\n{item['snippet']}"}
                refreshed.add(n)
        sources += [{k: v for k, v in s.items() if k != "read"} for s in new_sources]
        cut = stats["followup"]["not_searched"]
        if new_sources or cut:
            note("verify_research", "・".join(([f"追加検索で {len(new_sources)} 件の資料を足し、不足の主張を判定し直しています"] if new_sources else [])
                                             + ([f"追加の検索は時間の上限（{stats['followup']['limit_s']:g} 秒）で止め、{cut} 件の主張は最後まで探せなかった"] if cut else [])))
        # 各主張は、自分のために探した資料とだけ照合する。足した全部の資料と照合すると、全部を見終わるまで 1 件も決まらず、時間の上限で切ると
        # 全件が未照合になった（2026-12-23 実測: 9 件 × 24 資料・45 秒）
        cited_of = {c["id"]: set(c.get("cited") or []) for c in claims}
        own = {cid: list(dict.fromkeys(n for n in (number.get(str(i.get("url"))) for i in found) if n and (n in refreshed or n not in cited_of[cid])))
               for cid, found in searched.items()}
        if any(own.values()):
            redo = [c for c in claims if own.get(c["id"])]
            # 追加で見つけた資料への再判定も、出典ごとのバッチ（judge_all）で流す。主張 1 件ずつ・資料ごとの単独の判定にしない（12/04 B0）
            # 時間は最初の照合と合わせて time_budget_s まで（最低でも RECHECK_MIN_SHARE）。重要度の高い順に進み、時間切れの分は「未照合」と記録する
            limit = None if time_budget_s is None else max(time_budget_s - stats["seconds"] - stats["followup"]["seconds"], time_budget_s * RECHECK_MIN_SHARE)
            again_stats: dict = {}
            agains = await judge_all([{"id": o["id"], "sid": o.get("sid", ""), "at": o.get("at", -1), "text": o["text"], "cited": own[o["id"]]} for o in redo],
                                     sources, complete, gate, embed, parallel=parallel, time_budget_s=limit, stats=again_stats)
            late = 0
            for old, again in zip(redo, agains):
                if again["verdict"] == NOT_CHECKED:     # 元の引用先で確かめた結果は変えず、足した資料を見ていないことだけを残す
                    late += 1
                    old["recheck"] = NOT_CHECKED
                    old["reasons"].append("追加で見つけた資料との再照合は、時間の上限のため未照合")
                    continue
                if again["verdict"] not in ("not_found", "unverifiable"):
                    again["via_followup"] = True
                    again["researched"] = old.get("researched", [])
                    if old.get("per_source"):   # 元の引用先の判定も残す（引用の正しさの物差しは元の引用先で測る）
                        again["per_source"] = {**old["per_source"], **again.get("per_source", {})}
                    claims[claims.index(old)] = again
                    for i, c in enumerate(claims):   # 重複の写しも新しい判定へ揃える
                        if c.get("dup_of") == old["id"]:
                            claims[i] = _copy_verdict(again, c)
            stats["recheck"] = {"claims": len(redo), "not_checked": late, "seconds": again_stats["seconds"], "limit_s": None if limit is None else round(limit, 1)}
            note("verify_rechecked", f"追加の資料との再照合 {len(redo)} 件（{again_stats['seconds']:g} 秒" + (f"・時間の上限で未照合 {late} 件）" if late else "）"))
        stats["researched"] = sum(1 for c in claims if c.get("researched"))
        stats["rescued"] = sum(1 for c in claims if c.get("via_followup") and c["id"] in numeric_ids)
        stats["numeric_targets"] = len(numeric_ids)
        by_id = {c["id"]: c for c in claims}
        for i, c in enumerate(claims):   # 写しにも代表の探した記録と、時間の上限で見終わらなかった印を持たせる
            rep = by_id.get(c.get("dup_of"))
            for mark in ("recheck", "followup_cut"):
                if rep is not None and rep.get(mark):
                    claims[i][mark] = rep[mark]
            if rep is not None and rep.get("researched") and not c.get("researched"):
                claims[i]["researched"] = rep["researched"]
    return await _finalize(report, claims, sources, new_sources, None if key_only else complete, ledger, stats=stats, issues=issues, citation_fix=citation_fix,
                           citation_stage=citation_stage, gate_sem=gate, embed=embed, emit=emit, missing_sections=missing_sections)


async def _finalize(report: str, claims: list[dict], sources: list[dict], new_sources: list[dict],
                    complete: Complete | None, ledger: BudgetLedger | None, *, stats: dict | None = None,
                    issues: dict | None = None, citation_fix: bool = True, citation_stage: bool = False,
                    gate_sem: asyncio.Semaphore | None = None, embed: Embed | None = None, emit: Callable[..., None] | None = None,
                    missing_sections: list[dict] | None = None) -> dict:
    bad = [c for c in claims if c["verdict"] == "contradicted"]
    revised = False
    out = report
    if bad:
        listing = "\n".join(f"- {c['text']}（問題: {'; '.join(c['reasons'])[:240]}）" for c in bad[:20])
        if complete is not None:
            try:
                out2 = await complete([{"role": "system", "content": "あなたは技術レポートの校正者です。"}, {"role": "user", "content":
                    "次のレポートに、検証で誤りと判定した主張があります。下の主張だけを、問題の欄の計算結果・根拠に合わせて直すか、"
                    "直せないなら削ってください。根拠の正しい値で直すときは、その値の出典の[番号]を付ける。根拠に無い数値は書かない・新しい数値を足さない。"
                    "他の文・引用番号は変えず、レポート全体を返す。\n\n誤りの主張:\n" + listing + "\n\nレポート:\n" + report}],
                    max_tokens=16384)
                from app.workflows.deep_research import _unwrap

                out2 = _unwrap(out2)
                if len(out2) >= int(len(report) * 0.8):
                    out, revised = out2, True
            except Exception:
                pass
        # 直しきれなかった誤りの文は削る（誤りを確定した形で残さない）
        for c in bad:
            for sent in rn.split_sentences(out):
                if c["text"][:20] in _CITE.sub("", sent):
                    out = out.replace(sent, "")
    # 段 4（dr_citation）: 付け直し・外す・弱める・文言を合わせる。照合の結果に基づくものだけ（既定は切で、切のときは何も変わらない）。
    # 根拠の無い数値を外す前に走らせる（別の出典で支持されれば数値は外されない）
    citation_stage_record: dict | None = None
    if citation_stage:
        from app.workflows import research_citation_stage as rcs

        out, citation_stage_record = await rcs.run_stage(out, claims, sources, complete, gate_sem or asyncio.Semaphore(1), embed, emit=emit)
    # 根拠の無い数値を本文から外す（再検索でも根拠が見つからなかったもの）。書き直しで増えた根拠の無い数値も同じ扱い
    from app.workflows import research_quality as rq

    gate_llm = asyncio.Semaphore(4)
    # 外すのは照合して根拠が見つからなかったもの（not_found・unverifiable）だけ。時間切れ（最初の照合・追加の検索・再照合のどれでも）は本文に残し、「未照合」と結果に出す
    ungrounded = rq.ungrounded_numeric(claims)
    unchecked_numbers = rq.unchecked_numeric(claims)
    old_sent = {x["clean"] for x in rq.fact_sentences(report)}
    source_text = " ".join(str(x.get("snippet") or "") for x in sources)
    src_nums = {f"{n:g}" for n in rn.numbers_in(source_text)}
    introduced = [{"id": f"new{i}", "text": x["clean"], "verdict": "not_found", "reasons": ["修正で新しく入った数値で、資料に見当たらない"]}
                  for i, x in enumerate(rq.fact_sentences(out)) if x["clean"] not in old_sent and x["quants"]
                  and not all(f"{q.value:g}" in src_nums for q in x["quants"])] if out != report else []
    removed_numbers: list[dict] = []
    if ungrounded or introduced:
        out, removed_numbers = await rq.strip_numbers(out, ungrounded + introduced, complete, gate_llm)
        removed_ids = {r["id"] for r in removed_numbers}
        for c in claims:
            if c["id"] in removed_ids:
                c["removed"] = True
    # 引用の付け直し（照合の結果の再利用・LLM は使わない）: 支えていない引用を外し、支える資料へ付け替え、引用の無い文へ照合で supported の資料を足す
    from app.workflows import research_citations as rc

    citation_audit: dict = {}
    if citation_fix:
        out, citation_audit = rc.fix_citations(out, claims, len(sources))
    # 用語と単位の疑い（決まりだけ・数値は直さない）
    from app.workflows import research_units as ru

    unit_suspects = ru.unit_suspects(out, sources)
    # 直し後のレポートの再検査（決定論）
    report_findings = [f.as_dict() for s in rn.split_sentences(out) for f in rn.check_sentence(s) if f.severity in ("major", "minor")]
    inconsistencies = rn.find_inconsistencies(rn.split_sentences(out))
    plain = _CITE.sub("", out)
    remaining = [c for c in claims if c["verdict"] == "contradicted" and c["text"][:20] in plain]
    # 書き分け: 推論は推論と明示し、計算で導いたものは根拠を添える
    for c in claims:
        if c["verdict"] == "inferred" and c["text"] in out:
            out = out.replace(c["text"], c["text"] + "（推論）", 1)
        if c["verdict"] == "derived" and c["text"] in out and c.get("derivation"):
            d = c["derivation"]
            out = out.replace(c["text"], c["text"] + f"（計算: {d['formula']} = {d['value']} {d['unit']}）", 1)
    remaining_ids = {c["id"] for c in remaining}
    fixed = [c for c in bad if c["id"] not in remaining_ids]   # 誤りと判定して直した・削った主張（決定論も LLM も）。関門へ件数を渡す
    # 段 4: 根拠を確認できなかった主張は、本文を変えず別の一覧に残す（LLM の判定だけ。付け直せた・数値を外した主張は含めない）
    unsupported_claims = [{"id": c["id"], "text": c["text"], "verdict": c["verdict"], "cited": c.get("cited")}
                          for c in claims if citation_stage and c.get("by") == "llm" and c["verdict"] in ("not_found", "contradicted")
                          and not c.get("removed") and not c.get("dup_of") and c.get("citation_action") != "reattached"
                          and c["text"][:20] in _CITE.sub("", out)] if citation_stage else []
    health = llm_health(claims)
    gate = quality_gate(remaining, inconsistencies, report_findings, fixed=fixed, health=health, citation=issues,
                        not_checked=verdict_counts(claims)[NOT_CHECKED], recheck_not_checked=((stats or {}).get("recheck") or {}).get("not_checked", 0),
                        followup_cut=((stats or {}).get("followup") or {}).get("not_searched", 0),
                        missing_sections=missing_sections)
    counts = verdict_counts(claims)
    st = stats or {}
    block = ["", "## 検証の結果", "",
             f"主張 {len(claims)} 件を引用先の本文と照合した結果です。確認済みの事実（supported・derived）{counts['supported'] + counts['derived']} 件・"
             f"一部だけ支持 {counts['partially_supported']} 件・推論 {counts['inferred']} 件・根拠が見当たらない {counts['not_found']} 件・"
             f"本文未取得 {counts['unverifiable']} 件・誤りと判定 {counts['contradicted']} 件"
             + (f"・時間の予算超過で未検証 {counts[NOT_CHECKED]} 件" if counts[NOT_CHECKED] else "") + "。"
             + (f"同じ主張 {st['duplicates']} 件は 1 回の照合を写した。" if st.get("duplicates") else ""), ""]
    if st.get("scope"):
        total = st["scope"]["sentences"] + st["scope"]["unchecked_sentences"]
        place = lambda c: c["at"] if c.get("at", -1) >= 0 else c["id"]      # noqa: E731  1 つの文から分けた主張は 1 文と数える
        open_ = {place(c) for c in claims if c["verdict"] in (NOT_CHECKED, "unverifiable") or c.get("by") == "fallback"}      # fallback = LLM の失敗で、語の一致だけで見た主張
        checked = min(st["scope"]["sentences"], len({place(c) for c in claims} - open_))
        block += [f"全 {total} 文のうち、照合できたのは {checked} 文です。残り {total - checked} 文は未照合です（照合の対象にしない文 {st['scope']['unchecked_sentences']}・"
                  f"時間内に確かめられなかった文など {st['scope']['sentences'] - checked}。対象は数値・比較・結論の文だけ）。", ""]
    if health["fallback"]:
        block += [f"LLM の判定に失敗して LLM なしの判定になった主張が {health['fallback']} 件（LLM の照合が要った {health['needed']} 件中）あります。"
                  "その判定は語・数値の一致だけで粗いので、確認済みとして扱わないでください。", ""]
    if issues and issues["total"]:
        block += [f"出典の番号が壊れている箇所が {issues['total']} 件（英字の印 {issues['letter']}・範囲外 {issues['out_of_range']}）あります。", ""]
    if unchecked_numbers:
        block += [f"時間の予算内で引用先と照合できなかった数値を含む主張が {len(unchecked_numbers)} 件あります。本文には残していますが、"
                  "根拠は未照合です（未照合の数値として扱い、確認済みとは見なさないでください）。", ""]
    if (st.get("followup") or {}).get("not_searched"):
        block += [f"追加の検索は、時間の上限のため {st['followup']['claims']} 件の主張のうち {st['followup']['not_searched']} 件で最後まで終わっていません。"
                  "その主張の数値は、根拠が無いと決めずに本文に残し、未照合の数値に数えています。", ""]
    if (st.get("recheck") or {}).get("not_checked"):
        block += [f"追加の検索で見つけた資料との再照合は、時間の上限のため {st['recheck']['claims']} 件中 {st['recheck']['not_checked']} 件が未照合です。"
                  "その主張の判定は、元の引用先だけを見たものです。", ""]
    if removed_numbers:
        block += [f"### 外した数値（根拠が確認できなかったため本文から除いた {len(removed_numbers)} 件）", ""]
        for r in removed_numbers[:30]:
            tried = f"・探した検索語: {' / '.join(x[:60] for x in r['researched'][:2])}" if r["researched"] else "・再検索なし（予算または検索語なし）"
            block.append(f"- {', '.join(r['numbers'][:3]) or '数値'}: 「{r['text'][:70]}」（{r['verdict']}・{'段落を書き直し' if r['method'] == 'rewrite' else '文を削除'}{tried}）")
        block.append("")
    if citation_audit:
        b, a = citation_audit["before"], citation_audit["after"]

        def pct(v: float | None) -> str:
            return "—" if v is None else f"{v * 100:.0f}%"
        block += [f"引用の正しさ（照合の結果から数えた値）: 精度 {pct(b['citation_precision'])} → {pct(a['citation_precision'])}"
                  f"（照合した引用 {b['citations_judged']} 件中 支えるもの {b['citations_supported']} → {a['citations_supported']}）・"
                  f"再現 {pct(b['citation_recall'])} → {pct(a['citation_recall'])}（支える資料がある文 {a['recall_sentences']} 件中 引用済み {b['recall_hit']} → {a['recall_hit']}）。"
                  f"支えていない引用を {citation_audit['removed']} 件外し、照合で確認できた出典を {citation_audit['added']} 件付けた"
                  f"（外して付け替えた文 {citation_audit['swapped_sentences']}・引用が無くなった文 {citation_audit['sentences_left_uncited']}）。", ""]
    if unsupported_claims:
        block += [f"### 根拠を確認できなかった主張（本文は変えていません・{len(unsupported_claims)} 件）", "",
                  "照合で引用先にも別の出典にも根拠が見つからなかった主張です。本文には残していますが、確認済みとは見なさないでください。", ""]
        for u in unsupported_claims[:30]:
            block.append(f"- 「{u['text'][:90]}」（{'資料と食い違う' if u['verdict'] == 'contradicted' else '根拠が見当たらない'}・引用 {u['cited'] or '—'}）")
        block.append("")
    if unit_suspects:
        block += [f"### 単位・用語の疑い（決まりによる検査。数値は直していません・{len(unit_suspects)} 件）", ""]
        for u in unit_suspects[:20]:
            block.append(f"- [{u['kind']}] 「{u['sentence'][:60]}」: {u['detail']}")
        block.append("")
    inferred = [c for c in claims if c["verdict"] == "inferred"][:8]
    if inferred:
        block += ["推論として書いたもの（資料に明記が無い）:"] + [f"- {c['text']}" for c in inferred] + [""]
    if gate["status"] == "unverified":
        out = "> 未検証: LLM の照合が全部失敗したため、このレポートは検証できていません。\n\n" + out
    if gate["status"] in ("needs_review", "unverified"):
        block += ["### 要確認（このレポートは確定していません）", ""] + [f"- [{b['kind']}] {b['detail']}" for b in gate["blockers"][:10]] + [""]
        if gate["status"] == "needs_review":
            out = review_banner(gate["blockers"]) + out
    if gate["warnings"]:
        block += ["足りない根拠・条件:"] + [f"- {w['detail']}（{w['kind']}）" for w in gate["warnings"][:8]] + [""]
    out += "\n".join(block)
    return {"report": out, "claims": claims, "gate": gate, "counts": counts, "sources": sources,
            "new_sources": new_sources, "revised": revised, "budget": ledger.snapshot() if ledger else None,
            "internal_conflicts": inconsistencies, "stats": st, "health": health, "citation_issues": issues,
            "removed_numbers": removed_numbers, "unchecked_numbers": len(unchecked_numbers),
            "citation_audit": citation_audit, "citation_stage": citation_stage_record, "unsupported_claims": unsupported_claims, "unit_suspects": unit_suspects, "quality": rq.report_metrics(out.split("\n## 検証の結果")[0], len(sources), claims)}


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
    守る資料に触れうるローカルの情報源（local_sources=True: RAG・手元のコード）を使ったときは保存しない（別の保存の道は作らない）。失敗は握る。"""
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
