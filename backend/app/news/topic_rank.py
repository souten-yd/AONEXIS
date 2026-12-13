"""話題の「おすすめ」（2026-12-13 利用者「読むべきニュースを抽出してほしい」）。LLM は使わない。
Noesis の重要度の上位 CANDIDATES 件（GET /events/ranking?sort=importance。出どころ・伸び・一次情報・新しさの点）を受け取り、2 つに分けて返す（各行の section）:
- **あなたに**（section="you"）: 関心との近さ（出来事の題・要約の埋め込みと、関心の文の各行・読んだ記録のコサインの最大）が閾値 you_min 以上のものだけ。件数は可変・上限 LIMIT。
  「要らない」の行のほうが近いものは外す。同じ話の重複を除き（MMR）・分野の偏りを抑えて選ぶ。関心に合う記事が少ない日は少なく（0 件も）出し、無理に埋めない。
- **世の中の大きな話題**（section="big"）: 関心に関係なく重要度の上位 BIG 件（「あなたに」と同じ話は除く）。
各行に「なぜ今これか」の 1 行（点の内訳から作るテンプレート。例「12 社が報道・24 時間で +18・関心: ローカル LLM」。関心の見出しはその出来事に最も近い関心の行）を付ける。語の表で切り替えない（関心との近さは埋め込みだけ）。

- 関心の文には「要らない: ○○」の行も書ける（要らない行のほうが近い出来事は「あなたに」から外し、近さに応じて点も下げる。書式は設定の文の約束で、語の表ではない）。
- 関心 = ①利用者が書く関心の文（設定 news prefs taste.interest_text）の埋め込み ＋ ②読んだ出来事（開いたもの。topic-reads.json）の減衰平均。②は記録が増えるほど効く（READ_FULL 件で最大 READ_SHARE）。
- 埋め込みは手元の既存の埋め込みモデル（rag.embed。ループバックだけ）。出来事ごと（題・要約の hash）に覚える。使えないとき・関心が無いときは「あなたに」は 0 件で、「大きな話題」だけ重要度＋MMR（文字 2 つ組の近さ）で出す。
- 個人の値（関心の文・読んだ題）は外へ出さない: Noesis へ送るのは出来事の id と表示・開いたの印だけ（POST /events/seen）。
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import OrderedDict
from typing import Awaitable, Callable, NamedTuple

import numpy as np

from app.config import data_dir
from app.news import noesis_view, prefs

logger = logging.getLogger("control_deck.news.topic_rank")

LIMIT = 20                  # 「あなたに」の 1 日の上限（おすすめは続きを出さない）
BIG = 5                     # 「世の中の大きな話題」の件数
CANDIDATES = 200            # Noesis から受け取る重要度の上位の数
# 調整できる値は**この表だけ**（評価は ControlDeck-評価/2026-12-13-読むべきニュースの抽出）
TUNE = {
    "rel_floor": 0.15,       # 関心が最も遠い候補でも重要度の何割を残すか（点 = 重要度 × (floor + (1−floor) × 関心の近さ 0〜1)）
    "mmr_lambda": 0.7,      # MMR: λ × 点 − (1−λ) × 似ている度
    "sim_base": 0.55,       # 埋め込みのコサインの「無関係の底」（bge-m3 では無関係でも 0.55 前後）。これ以下は似ていない（0）とする
    "dup_sim": 0.8,         # 似ている度（0〜1）がこれ以上の候補は、選んだものと同じ話として落とす（足りなければ戻す）
    "field_cap": 0.4,       # 1 つの分野が上限の何割まで（足りなければ越える）
    "neg_weight": 1.0,      # 「要らない」との近さ（0〜1）× これ だけ点を割り引く（1 を超えると 0）。外す判定は neg_margin
    "you_min": 0.74,        # 「あなたに」に入る、関心との近さ（関心の各行・関心のベクトルとのコサインの最大）の下限。bge-m3 の値（sim_base と同じく埋め込みモデルに依る）
    "vec_off": 0.04,        # 関心のベクトル（文全体＋読んだ記録）とのコサインから引く値（関心の各行との近さと並べるため）
    "neg_margin": -0.04,     # 要らない行との近さが、関心との近さ + これ を超えたら「あなたに」から外す
    "read_half_days": 14.0, # 読んだ出来事の重みが半分になる日数
    "read_full": 30,        # 読んだ記録がこの件数で、関心の文に対して最大の割合（read_share）まで効く
    "read_share": 0.5,
}
READS_MAX = 300
SEG_MAX = 16
VEC_CACHE_MAX = 4000

Embed = Callable[[list[str]], Awaitable[list[np.ndarray] | None]]
_lock = threading.Lock()
_vecs: "OrderedDict[str, np.ndarray]" = OrderedDict()


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


async def rag_embed(texts: list[str]) -> list[np.ndarray] | None:
    """既存の埋め込み（rag.embed・context.query_vector と同じ設定）。使えなければ None。"""
    from app.workflows import rag

    cfg = rag._merged({})  # noqa: SLF001
    try:
        out: list[np.ndarray] = []
        for i in range(0, len(texts), 64):
            out += await rag.embed(texts[i:i + 64], cfg["embed_base_url"], cfg["embed_model"], "")
        return out
    except Exception:  # noqa: BLE001 - 埋め込みが止まっていても重要度で出す
        logger.info("埋め込みが使えないため、おすすめは重要度と MMR だけで出します")
        return None


async def vectors(texts: list[str], embed: Embed) -> list[np.ndarray] | None:
    """テキストごとの単位ベクトル。覚えているものは再計算しない。1 つでも得られなければ None。"""
    keys = [str(hash(t)) for t in texts]
    with _lock:
        have = {k: _vecs[k] for k in keys if k in _vecs}
    need = list(dict.fromkeys(t for t, k in zip(texts, keys) if k not in have))
    if need:
        got = await embed(need)
        if got is None or len(got) != len(need):
            return None
        with _lock:
            for t, v in zip(need, got):
                _vecs[str(hash(t))] = _unit(np.asarray(v, dtype=np.float32))
                _vecs.move_to_end(str(hash(t)))
            while len(_vecs) > VEC_CACHE_MAX:
                _vecs.popitem(last=False)
            have = {k: _vecs[k] for k in keys if k in _vecs}
    return [have[k] for k in keys]


def row_text(row: dict) -> str:
    return " ".join(f"{row.get('title') or ''} {row.get('summary') or ''}".split())[:400]


# ---- 読んだ記録（開いた出来事。題・要約だけを手元に持つ） ----

def _reads_path():
    return data_dir() / "news" / "topic-reads.json"


def load_reads() -> list[dict]:
    try:
        raw = json.loads(_reads_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in raw if isinstance(r, dict) and r.get("text") and r.get("at")] if isinstance(raw, list) else []


def add_read(event_id: int, text: str, at: float | None = None) -> None:
    text = " ".join(str(text or "").split())[:400]
    if not text:
        return
    with _lock:
        rows = [r for r in load_reads() if r.get("id") != event_id]
        rows.append({"id": int(event_id), "text": text, "at": at or time.time()})
        path = _reads_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows[-READS_MAX:], ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


_NEG_LINE = re.compile(r"^\s*(?:要らない|いらない|不要|除外)\s*[:：]\s*(.*)$")


def split_interest(text: str) -> tuple[str, list[str]]:
    """関心の文 → (読みたいことの文, 要らないものの区切り)。「要らない: ○○」で始まる行が要らないもの（括弧の外の「・」「、」で区切る）。"""
    want, neg = [], []
    for line in (text or "").splitlines():
        m = _NEG_LINE.match(line)
        if m:
            neg += _split_top(m.group(1), "、。;；・")
        else:
            want.append(line)
    return "\n".join(want).strip(), neg[:12]


def _split_top(text: str, seps: str) -> list[str]:
    """括弧（（）()）の外の seps で区切る。2 字未満の区切りは捨てる。"""
    out, cur, depth = [], "", 0
    for ch in text or "":
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        if depth == 0 and ch in seps:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [p.strip() for p in out if len(p.strip()) >= 2]


def interest_segments(text: str) -> list[str]:
    """関心の文を区切りに分ける（関心の近さと「なぜ今これか」の「関心: ○○」の候補）。**1 行が 1 区切り**。
    行の中に括弧の外の「、」があれば、その節も区切りに足す（1 行に 2 つの関心を書いた行の見出しを合わせるため）。
    1 行しか無いときは、括弧の外の「、」「。」で切るだけ。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) <= 1:
        return [p for p in _split_top(" ".join(lines), "、。;；") if len(p) >= 2][:SEG_MAX]
    out: list[str] = []
    for ln in lines:
        out.append(ln)
        clauses = _split_top(ln, "、。;；")
        if len(clauses) > 1:
            out += [c for c in clauses if len(c) >= 4]
    return out[:SEG_MAX]


def segment_label(seg: str, width: int = 18) -> str:
    """関心の 1 行の見出し。括弧の前を、「・」の区切りごとに width 字まで（最初の 1 つは必ず）。"""
    head = re.split(r"[（(]", seg)[0].strip() or seg
    out = ""
    for part in re.split(r"[・]", head):
        nxt = f"{out}・{part}" if out else part
        if out and len(nxt) > width:
            break
        out = nxt
    return out[:width + 6]


class Interest(NamedTuple):
    vec: np.ndarray | None                 # 関心のベクトル（関心の文＋読んだ記録）
    segs: list[tuple[str, np.ndarray]]     # 関心の区切り（「関心: ○○」の候補）
    reads: int                             # 効かせた読んだ記録の数
    neg: list[np.ndarray]                  # 要らないもののベクトル


async def interest(text: str, reads: list[dict], embed: Embed, now: float | None = None) -> Interest:
    """関心の文も読んだ記録も無ければ Interest(None, [], 0, [])。"""
    now = now or time.time()
    want, negs = split_interest(text)
    segs = interest_segments(want)
    texts = ([want] if want else []) + segs + [r["text"] for r in reads] + negs
    if not texts:
        return Interest(None, [], 0, [])
    vecs = await vectors(texts, embed)
    if vecs is None:
        return Interest(None, [], 0, [])
    i = 0
    base = None
    if want:
        base, i = vecs[0], 1
    seg_v = [(segment_label(s), vecs[i + k]) for k, s in enumerate(segs)]
    i += len(segs)
    read_vecs = vecs[i:i + len(reads)]
    neg_v = list(vecs[i + len(reads):])
    mean = None
    if read_vecs:
        w = np.array([0.5 ** (max(0.0, now - float(r["at"])) / 86400 / TUNE["read_half_days"]) for r in reads], dtype=np.float32)
        mean = _unit(sum(wi * v for wi, v in zip(w, read_vecs)))
    if base is None:
        return Interest(mean, seg_v, len(reads), neg_v)
    if mean is None:
        return Interest(base, seg_v, 0, neg_v)
    share = TUNE["read_share"] * min(1.0, len(reads) / TUNE["read_full"])
    return Interest(_unit((1 - share) * base + share * mean), seg_v, len(reads), neg_v)


# ---- 選ぶ（純粋な関数。評価の道具も同じものを呼ぶ） ----

def _bigrams(text: str) -> set[str]:
    t = re.sub(r"\s+", "", (text or "").lower())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _sim(i: int, j: int, vecs: list[np.ndarray] | None, grams: list[set[str]]) -> float:
    """似ている度 0〜1。埋め込みがあればコサイン（無関係の底 sim_base を 0 に）、無ければ文字 2 つ組の Jaccard。"""
    if vecs is not None:
        c = float(np.dot(vecs[i], vecs[j]))
        return max(0.0, (c - TUNE["sim_base"]) / (1 - TUNE["sim_base"]))
    a, b = grams[i], grams[j]
    return len(a & b) / len(a | b) if a and b else 0.0


def why_line(row: dict, label: str = "") -> str:
    """「なぜ今これか」の 1 行（点の内訳から。LLM は使わない）。"""
    parts = row.get("parts") or {}
    bits = [f"{row['n_sources']} 社が報道"]
    d = int(row.get("n_24h") or 0) - int(row.get("n_prev_24h") or 0)
    if d > 0:
        bits.append(f"24 時間で +{d}")
    if parts.get("primary"):
        bits.append("一次情報あり")
    if parts.get("new"):
        bits.append("新しく出てきた物")
    elif parts.get("hot"):
        bits.append("急上昇の物")
    if label:
        bits.append(f"関心: {label}")
    return "・".join(bits)


def rerank(rows: list[dict], vecs: list[np.ndarray] | None, interest_vec: np.ndarray | None, segs: list[tuple[str, np.ndarray]], limit: int = LIMIT, tune: dict | None = None,
           neg: list[np.ndarray] | None = None) -> list[dict]:
    """rows（Noesis の importance の並び。importance・parts・field・title・summary を持つ）→ 「あなたに」（section=you・最大 limit 件）＋「大きな話題」（section=big・BIG 件）。score・why を付けて。"""
    global TUNE
    saved = TUNE
    if tune:
        TUNE = {**TUNE, **tune}
    try:
        return _rerank(rows, vecs, interest_vec, segs, limit, neg or [])
    finally:
        TUNE = saved


def _near(v: np.ndarray, vs: list[np.ndarray]) -> tuple[float, int]:
    """v に最も近いもののコサインと、その番号（vs が空なら (-1, -1)）。"""
    if not vs:
        return -1.0, -1
    c = [float(np.dot(v, x)) for x in vs]
    k = int(np.argmax(c))
    return c[k], k


def _rerank(rows, vecs, interest_vec, segs, limit, neg):
    if not rows:
        return []
    top = max(float(r.get("importance") or 0.0) for r in rows) or 1.0
    imp = [float(r.get("importance") or 0.0) / top for r in rows]
    grams = [_bigrams(r.get("title", "") + r.get("title_original", "")) for r in rows]
    has_fit = vecs is not None and (interest_vec is not None or bool(segs))
    fit: list[float | None] = [None] * len(rows)       # 関心との近さ = 関心の各行・関心のベクトルとのコサインの最大
    best_seg = [-1] * len(rows)                         # 最も近い関心の行
    if has_fit:
        for i, v in enumerate(vecs):
            sc, k = _near(v, [sv for _, sv in segs])
            best_seg[i] = k
            if interest_vec is not None:
                sc = max(sc, float(np.dot(v, interest_vec)) - TUNE["vec_off"])
            fit[i] = sc
    out_of_you: set[int] = set()
    score = list(imp)
    if has_fit:
        lo, hi = min(fit), max(fit)      # type: ignore[type-var]
        floor = TUNE["rel_floor"]
        for i in range(len(rows)):
            rel = (fit[i] - lo) / (hi - lo) if hi - lo > 1e-6 else 0.5      # type: ignore[operator]
            score[i] = imp[i] * (floor + (1 - floor) * rel)
            near = _near(vecs[i], neg)[0] if neg else -1.0
            if near > fit[i] + TUNE["neg_margin"]:                               # 要らない行のほうが近い → 「あなたに」へは入れない
                out_of_you.add(i)
            if neg:      # 点も割り引く（無関係の底 sim_base を 0 に）
                score[i] *= max(0.0, 1.0 - TUNE["neg_weight"] * max(0.0, (near - TUNE["sim_base"]) / (1 - TUNE["sim_base"])))
    best = max(score) or 1.0
    norm = [s / best for s in score]
    cap = max(1, math.ceil(TUNE["field_cap"] * limit))
    # 「あなたに」: 関心との近さが閾値以上のものだけ（足りなければ少なく・0 件でもよい）
    allowed = [i for i in range(len(rows)) if has_fit and fit[i] >= TUNE["you_min"] and i not in out_of_you]      # type: ignore[operator]
    chosen: list[int] = []
    per_field: dict[str, int] = {}
    left = set(allowed)
    lam = TUNE["mmr_lambda"]
    while left and len(chosen) < limit:
        def value(i: int) -> float:
            pen = max((_sim(i, j, vecs, grams) for j in chosen), default=0.0)
            return lam * norm[i] - (1 - lam) * pen

        fresh = [i for i in left if all(_sim(i, j, vecs, grams) < TUNE["dup_sim"] for j in chosen)]      # 同じ話は落とす
        if not fresh:
            break
        pool = [i for i in fresh if per_field.get((rows[i].get("field") or {}).get("id", ""), 0) < cap] or fresh      # 偏りは抑える（足りなければ越える）
        pick = max(pool, key=lambda i: (value(i), norm[i], -i))
        chosen.append(pick)
        left.discard(pick)
        fid = (rows[pick].get("field") or {}).get("id", "")
        per_field[fid] = per_field.get(fid, 0) + 1
    # 「世の中の大きな話題」: 関心に関係なく重要度の上位（「あなたに」と同じ話は除く）
    big: list[int] = []
    for i in sorted(range(len(rows)), key=lambda i: (-imp[i], i)):
        if len(big) >= BIG:
            break
        if i in chosen or any(_sim(i, j, vecs, grams) >= TUNE["dup_sim"] for j in chosen + big):
            continue
        big.append(i)
    out = []
    for section, idx in (("you", chosen), ("big", big)):
        for i in idx:
            label = ""
            if section == "you" and best_seg[i] >= 0:
                label = segs[best_seg[i]][0]
            out.append({**rows[i], "score": round(score[i], 4), "relevance": None if fit[i] is None else round(fit[i], 4), "section": section, "why": why_line(rows[i], label)})
    return out


# ---- 画面の入口 ----

async def recommend(user_id: int, field: str = "", days: int = 1, embed: Embed | None = None) -> dict:
    import asyncio

    base = await asyncio.to_thread(noesis_view.ranking, "importance", field, days, 0, CANDIDATES)
    rows = base["items"]
    text = prefs.taste(user_id).get("interest_text", "")
    embed = embed or rag_embed
    reads = load_reads()
    it = await interest(text, reads, embed)
    vecs = await vectors([row_text(r) for r in rows], embed) if rows else None
    if vecs is None:
        it = Interest(None, [], 0, [])
    picked = rerank(rows, vecs, it.vec, it.segs, neg=it.neg)
    return {**base, "items": picked, "sort": "recommend", "has_more": False, "offset": 0,
            "interest": {"text": bool(text.strip()), "reads": it.reads, "negatives": len(it.neg), "embedding": vecs is not None},
            "counts": {"you": sum(1 for r in picked if r["section"] == "you"), "big": sum(1 for r in picked if r["section"] == "big")}}
