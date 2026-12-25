"""DeepResearch の用語と単位の確かめ（2026-12-04）。決まりで判定できるものだけ（LLM は使わない）。疑いの印を出すだけで、数値は直さない。

1. dimension_mismatch: 直前の語が示す量と単位の次元が合わない（「周波数 5 mm」「厚さ 10 GHz」「遮蔽効果 3 mm」）。
2. band_mismatch: 帯の名前と周波数の桁が合わない（「テラヘルツ帯（0.2〜1.6 GHz）」「GHz 帯（8〜12 MHz）」「X バンド 2 GHz」）。SI 接頭辞の取り違えの疑い。
3. thin_film_thickness: 薄膜・フィルム・箔の文で、厚さが 10 mm 以上（μm の取り違えの疑い）。
4. source_prefix: 報告の数値と、引用先の本文の同じ次元の数値が、値は同じで接頭辞だけ違う（報告 45 mm・本文 45 μm）。本文に報告の値がそのまま在れば出さない。
"""
from __future__ import annotations

import re

from app.workflows import research_numbers as rn

_GAP_BAND = re.compile(r"[\s　はがの約およそ帯域：:=（）()≈~]{0,6}")   # 帯の名前の後ろは「（8〜12 GHz）」と括弧で続けてよい
_GAP = re.compile(r"[\s　はがの約およそ最大値：:=）)≈~]{0,6}")   # 語と数量の間に入ってよい短い助詞・記号だけ
_DIMS = [   # (直前の語, 許す次元)
    (r"周波数|frequency|bandwidth", {"frequency"}),
    (r"厚[さみ]|膜厚|thickness|波長|wavelength|直径|diameter|粒径|深さ|表皮深さ|skin depth", {"length"}),
    (r"遮蔽効果|遮蔽性能|(?<![A-Za-z])SE(?![A-Za-z])|shielding effectiveness|減衰量?|attenuation|反射損失|挿入損失|吸収損失|reflection loss", {"decibel", "percent"}),
    (r"熱伝導率|thermal conductivity", {"thermal_conductivity"}),
    (r"(?<!熱)導電率|(?<!thermal )conductivity", {"conductivity"}),
    (r"面抵抗|シート抵抗|sheet resistance", {"sheet_resistance"}),
    (r"引張強度|弾性率|ヤング率|圧力|modulus|tensile strength|pressure", {"pressure"}),
]
_DIMS_RE = [(re.compile(k, re.I), d) for k, d in _DIMS]
_BANDS = [   # (帯の名前, 周波数の範囲 Hz)。X・Ku・Ka は規格の帯を少し広げて取る
    (r"テラヘルツ|terahertz|THz\s*帯|THz band", (1e11, 1e13)),
    (r"ミリ波|millimeter[- ]wave|mmWave", (2e10, 3e11)),
    (r"マイクロ波|microwave", (3e8, 3e11)),
    (r"X\s*[-‐]?\s*(?:バンド|帯|band)", (7e9, 13e9)),
    (r"Ku\s*[-‐]?\s*(?:バンド|帯|band)", (11e9, 19e9)),
    (r"Ka\s*[-‐]?\s*(?:バンド|帯|band)", (25e9, 41e9)),
    (r"GHz\s*帯|GHz band", (1e9, 1e12)),
    (r"MHz\s*帯|MHz band", (1e6, 1e9)),
    (r"kHz\s*帯|kHz band", (1e3, 1e6)),
]
_BANDS_RE = [(re.compile(k, re.I), r) for k, r in _BANDS]
_FILM = re.compile(r"薄膜|フィルム|箔|ナノシート|コーティング|thin film|film|foil|coating|MXene|グラフェン|graphene", re.I)
_THICK = re.compile(r"厚[さみ]|膜厚|thickness", re.I)


def _lead(text: str, start: int, patterns: list[tuple[re.Pattern, object]], window: int = 24, gap_re: re.Pattern = _GAP):
    """数量の直前（window 字・文の区切りと数字をまたがない）で一番近い語を探す。語と数量の間は短い助詞・括弧だけ。"""
    head = text[max(0, start - window):start]
    for sep in "。．;；":
        head = head.split(sep)[-1]
    best = None
    for pat, val in patterns:
        for m in pat.finditer(head):
            gap = head[m.end():]
            if gap_re.fullmatch(gap) and (best is None or m.end() > best[0]):
                best = (m.end(), m.group(0), val)
    return best


def sentence_suspects(clean: str) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, tuple[int, int]]] = set()   # 範囲（8〜12 GHz）は両端が同じ位置なので 1 件にする
    quants = rn.extract_quantities(clean)
    for q in quants:
        hit = _lead(clean, q.span[0], _DIMS_RE)
        if hit and q.dimension not in hit[2]:
            out.append({"kind": "dimension_mismatch", "_span": q.span, "quantity": q.text,
                        "detail": f"「{hit[1]}」の値に {q.dimension} の単位（{q.unit}）が付いている"})
        if q.dimension == "frequency":
            band = _lead(clean, q.span[0], _BANDS_RE, window=20, gap_re=_GAP_BAND)
            if band and not band[2][0] <= q.si <= band[2][1]:
                out.append({"kind": "band_mismatch", "_span": q.span, "quantity": q.text,
                            "detail": f"「{band[1]}」と周波数の桁が合わない（{q.text}。接頭辞の取り違えの疑い）"})
        if q.dimension == "length" and q.unit.lower() in ("mm", "cm", "m") and q.si >= 1e-2 and _FILM.search(clean):
            hit2 = _lead(clean, q.span[0], [(_THICK, 1)])
            if hit2:
                out.append({"kind": "thin_film_thickness", "_span": q.span, "quantity": q.text,
                            "detail": f"薄膜・フィルムの厚さが {q.text}（µm の取り違えの疑い）"})
    uniq = []
    for it in out:
        key = (it["kind"], it["_span"])
        if key not in seen:
            seen.add(key)
            uniq.append({k: v for k, v in it.items() if k != "_span"})
    return uniq


def _prefix_mismatch(q: rn.Quantity, source_quants: list[rn.Quantity]) -> rn.Quantity | None:
    """q と値が同じで同じ次元の量が本文にあり、接頭辞だけ違うとき、その量。本文に q と一致する量（単位換算込み）が在れば None。"""
    if q.dimension in ("decibel", "percent") or (q.value == int(q.value) and 0 <= q.value <= 10):
        return None
    same = [s for s in source_quants if s.dimension == q.dimension]
    if any(q.si and abs(s.si - q.si) / abs(q.si) <= 0.02 for s in same):
        return None
    for s in same:
        if abs(s.value - q.value) <= 1e-9 * max(1.0, abs(q.value)) and q.si and not (0.9 < s.si / q.si < 1.1):
            return s
    return None


def unit_suspects(report: str, sources: list[dict] | None = None, limit: int = 40) -> list[dict]:
    """本文の単位・用語の疑い一覧。各項目は {kind, sentence, quantity, detail}。sources があれば引用先との接頭辞の食い違いも見る。"""
    from app.workflows import research_quality as rq

    found: list[dict] = []
    cache: dict[int, list[rn.Quantity]] = {}
    for s in rq.fact_sentences(report):
        items = sentence_suspects(s["clean"])
        if sources:
            cited = [n for n in s["cited"] if 1 <= n <= len(sources)]
            for n in cited:
                if n not in cache:
                    cache[n] = rn.extract_quantities(str(sources[n - 1].get("snippet") or ""))
            have = [n for n in cited if cache[n]]
            for q in s["quants"]:
                mism = [(n, _prefix_mismatch(q, cache[n])) for n in have]
                if mism and all(m is not None for _, m in mism):   # 引用先のどれにも報告の値がそのままは無く、接頭辞だけ違う値がある
                    n, m = mism[0]
                    items.append({"kind": "source_prefix", "quantity": q.text, "detail": f"引用先 [{n}] には同じ値で単位が違う {m.text} がある（報告は {q.text}）"})
        for it in items:
            found.append({**it, "sentence": s["clean"][:100], "section": s["section"]})
    return found[:limit]
