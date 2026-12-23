"""調査レポートの数値と物理式の決定論的な検証（LLM を使わない）。

DeepResearch の外部評価（2026-12-03・docs 参照）で見つかった、生成側の数値の誤りを機械で止める:
比の計算の 1000 倍の誤り・反射損失（dB）と電力反射率の混同・表皮深さからの吸収損失の過小評価・
dB の「10% 低下」の見落とし・同じレポートの中の同じ量の食い違い。単位は小さな表で SI へ正規化する
（pint は依存に無いので足さない）。式で導けた主張は Derived として計算の根拠（式と値）を付ける。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

# 単位の表: 記号 → (次元, SI への係数)。長さ m・周波数 Hz・面抵抗 Ω/sq・導電率 S/m・圧力 Pa。
# dB と % は次元だけ持つ（SI への換算は別の関数）。
_UNITS: dict[str, tuple[str, float]] = {
    "nm": ("length", 1e-9), "um": ("length", 1e-6), "µm": ("length", 1e-6), "μm": ("length", 1e-6),
    "mm": ("length", 1e-3), "cm": ("length", 1e-2), "m": ("length", 1.0),
    "hz": ("frequency", 1.0), "khz": ("frequency", 1e3), "mhz": ("frequency", 1e6),
    "ghz": ("frequency", 1e9), "thz": ("frequency", 1e12),
    "ω/sq": ("sheet_resistance", 1.0), "ohm/sq": ("sheet_resistance", 1.0), "Ω/□": ("sheet_resistance", 1.0),
    "mω/sq": ("sheet_resistance", 1e-3), "mohm/sq": ("sheet_resistance", 1e-3),
    "kω/sq": ("sheet_resistance", 1e3), "mΩ/sq": ("sheet_resistance", 1e-3), "Ω/sq": ("sheet_resistance", 1.0),
    "s/cm": ("conductivity", 100.0), "s/m": ("conductivity", 1.0), "ms/cm": ("conductivity", 0.1),
    "mpa": ("pressure", 1e6), "gpa": ("pressure", 1e9), "kpa": ("pressure", 1e3), "pa": ("pressure", 1.0),
    "db": ("decibel", 1.0), "%": ("percent", 1.0),
    "w/mk": ("thermal_conductivity", 1.0), "w/(m·k)": ("thermal_conductivity", 1.0), "w/m·k": ("thermal_conductivity", 1.0),
}
_UNIT_PATTERN = (
    r"(?:nm|[µμ]m|um|mm|cm|GHz|MHz|kHz|THz|Hz|[mk]?Ω\s*/\s*(?:sq|□)|[mk]?ohm\s*/\s*sq|m?S\s*/\s*[cm]m?|[MGk]?Pa|dB|%|W\s*/\s*\(?m\s*[·・]?\s*K\)?)"
)
_NUM = r"[-+]?\d[\d,]*(?:\.\d+)?(?:\s*[eE][-+]?\d+)?"
QUANTITY = re.compile(rf"(?P<num>{_NUM})\s*(?P<unit>{_UNIT_PATTERN})(?![A-Za-z])")
RANGE = re.compile(rf"(?P<a>{_NUM})\s*[〜~～–-]\s*(?P<b>{_NUM})\s*(?P<unit>{_UNIT_PATTERN})(?![A-Za-z])")
# 「約 N 倍」。「×」は倍の記号だが、物理量の指数（5.8×10⁷ S/m）や寸法（5×5 mm）の「×」は倍ではないので、後ろに数が続くものは読まない
_TIMES = re.compile(r"(?:約|およそ|ほぼ)?\s*(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?:倍|times|fold|×(?!\s*[\d１-９]))", re.I)
_SENT_SPLIT = re.compile(r"(?<=[。！？!?\n])|(?<=\.)\s+(?=[A-Z])")

COPPER_CONDUCTIVITY = 5.8e7  # S/m（焼きなまし銅 IACS）
MU0 = 4e-7 * math.pi


def _canon_unit(unit: str) -> str:
    u = re.sub(r"\s+", "", unit)
    u = u.replace("□", "sq")
    low = u.lower()
    if low in _UNITS:
        return low
    # Ω の大文字小文字（mΩ と MΩ）を保つ
    if "Ω" in u and u.endswith("/sq"):
        return u.replace("MΩ", "mΩ") if u.startswith("m") else u
    return low


@dataclass
class Quantity:
    value: float
    unit: str
    dimension: str
    si: float
    text: str
    span: tuple[int, int] = (0, 0)

    def as_dict(self) -> dict:
        return {"value": self.value, "unit": self.unit, "dimension": self.dimension, "si": self.si, "text": self.text}


def _to_float(raw: str) -> float:
    return float(re.sub(r"\s+", "", raw).replace(",", ""))


def normalize_unit(unit: str) -> tuple[str, float] | None:
    """単位の記号 → (次元, SI への係数)。分からなければ None。"""
    raw = re.sub(r"\s+", "", unit)
    # mΩ/sq（ミリ）と MΩ/sq（メガ）は大文字小文字で分ける。_UNITS の小文字キーより先に見る
    if raw in _UNITS:
        return _UNITS[raw]
    if raw.replace("□", "sq") in _UNITS:
        return _UNITS[raw.replace("□", "sq")]
    return _UNITS.get(raw.lower())


def extract_quantities(text: str) -> list[Quantity]:
    """文から「数値＋単位」を取り出して SI へ。範囲（4.3〜4.5 dB）は両端を別の量にする。"""
    found: list[Quantity] = []
    taken: list[tuple[int, int]] = []
    for m in RANGE.finditer(text):
        norm = normalize_unit(m.group("unit"))
        if not norm:
            continue
        for key in ("a", "b"):
            v = _to_float(m.group(key))
            found.append(Quantity(v, m.group("unit"), norm[0], v * norm[1], f"{m.group(key)} {m.group('unit')}", m.span()))
        taken.append(m.span())
    for m in QUANTITY.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        norm = normalize_unit(m.group("unit"))
        if not norm:
            continue
        v = _to_float(m.group("num"))
        found.append(Quantity(v, m.group("unit"), norm[0], v * norm[1], m.group(0).strip(), m.span()))
    return sorted(found, key=lambda q: q.span[0])


# ---- dB と比 -------------------------------------------------------------------------------------

def db_to_power_ratio(db: float) -> float:
    """dB の減衰量 → 通る電力の割合（SE 40 dB → 1e-4）。"""
    return 10 ** (-db / 10)


def reflectance_from_loss_db(loss_db: float) -> float:
    """反射損失（SE_R, dB）→ 電力反射率 R = 1 - 10^(-SE_R/10)。損失の大きさと反射の大きさは逆向きの量ではない。"""
    return 1 - db_to_power_ratio(loss_db)


def db_drop_power_factor(before_db: float, after_db: float) -> float:
    """SE が before → after に下がると、透過電力は何倍になるか（81.5 → 73.4 dB で約 6.5 倍）。"""
    return 10 ** ((before_db - after_db) / 10)


# ---- 物理式の表 ---------------------------------------------------------------------------------

def skin_depth_m(freq_hz: float, conductivity_s_per_m: float = COPPER_CONDUCTIVITY, mu_r: float = 1.0) -> float:
    """表皮深さ δ = sqrt(1 / (π f μ σ))。"""
    return math.sqrt(1.0 / (math.pi * freq_hz * MU0 * mu_r * conductivity_s_per_m))


def absorption_loss_db(thickness_m: float, freq_hz: float, conductivity_s_per_m: float = COPPER_CONDUCTIVITY,
                       mu_r: float = 1.0) -> float:
    """吸収損失 SE_A ≈ 8.686 t / δ（dB）。"""
    return 8.686 * thickness_m / skin_depth_m(freq_hz, conductivity_s_per_m, mu_r)


# 金属の電気伝導率 S/m（表皮深さの計算用。磁性の金属〔ニッケル・鉄〕は μr が要るので入れない）
# 「金属名＋箔・板・シート」の形だけを純金属の層とみなす（Ag-WO₃ ナノファイバー膜・MXene/Cu 複合膜のような複合材は式の対象外）
_FOIL = r"\s?(?:箔|はく|foil|板|plate|シート|sheet|薄膜|thin[- ]film)"
METAL_CONDUCTIVITY = (
    ("銅", re.compile(rf"(?:銅|copper|\bCu\b){_FOIL}", re.I), 5.8e7),
    ("アルミ", re.compile(rf"(?:アルミニウム|アルミ|aluminium|aluminum|\bAl\b){_FOIL}", re.I), 3.5e7),
    ("銀", re.compile(rf"(?:銀|silver|\bAg\b){_FOIL}", re.I), 6.3e7),
    ("金", re.compile(rf"(?:(?<!合)金(?!属)|gold|\bAu\b){_FOIL}", re.I), 4.1e7),
)
# 周波数が書いていない「高周波」の主張を判定する代表の周波数の幅（Hz）。主張の前提として理由に書く
REPRESENTATIVE_FREQ_HZ = (1e8, 1e10)

PHYSICS_FORMULAS = (
    {"id": "skin_depth", "formula": "δ = sqrt(1/(π f μ σ))", "inputs": ["freq", "conductivity", "mu_r"], "output": "length"},
    {"id": "absorption_loss", "formula": "SE_A ≈ 8.686 t/δ [dB]", "inputs": ["thickness", "freq", "conductivity"], "output": "dB"},
    {"id": "reflectance", "formula": "R = 1 - 10^(-SE_R/10)", "inputs": ["SE_R dB"], "output": "ratio"},
    {"id": "transmitted_power", "formula": "T = 10^(-SE/10)", "inputs": ["SE dB"], "output": "ratio"},
)

_CU = re.compile(r"銅|copper|\bCu\b", re.I)
_ABSORPTION = re.compile(r"吸収損失|吸収による|吸収(?:が|は)?|absorption", re.I)
_REFLECTION_LOSS = re.compile(r"反射損失|SE[_\s]?R|reflection\s+loss", re.I)
_LOW_REFLECTION = re.compile(r"低反射|反射(?:が|を|は)?(?:小さ|少な|抑)|超低反射|ほとんど反射し|low[- ]reflect|minimal reflection", re.I)
_FREQ_CTX = re.compile(rf"(?P<n>{_NUM})\s*(?P<u>GHz|MHz|kHz)", re.I)


@dataclass
class NumericFinding:
    kind: str  # ratio_mismatch / reflection_confusion / absorption_underestimate / dB_drop / unit_unknown
    severity: str  # major / minor / info
    message: str
    computed: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "severity": self.severity, "message": self.message, "computed": self.computed}


_TOPIC = re.compile(r"([^\s、。，,（）()はがをもでとの]{2,}?)(?:は|が|を|も)[、\s]*(?:さらに|実に|平均で|最大で|最大)?\s*$")
_DIMENSION_WORDS = {"pressure": "圧", "length": "長さ|厚|幅|高さ|距離|深さ|径|寸法", "frequency": "周波数", "sheet_resistance": "抵抗", "conductivity": "伝導|導電",
                    "thermal_conductivity": "伝導"}


def _ratio_is_doubtful(sentence: str, at: int, pair_starts: tuple[int, int], dimension: str) -> bool:
    """「N 倍」が、近くの 2 値の比とは別の物の倍率かもしれないか。1 文に倍率が 2 つ以上あるか、倍率の直前の主語が、2 値の量の名前と違うとき。"""
    if len(_TIMES.findall(sentence)) >= 2:
        return True
    clause = re.split(r"[、。，,；;]", sentence[:at])[-1]
    topic = _TOPIC.search(clause)
    if not topic or any(start >= at - len(clause) for start in pair_starts):      # 主語が無い・同じ句の中に 2 値がある
        return False
    name = topic.group(1)
    before = sentence[:at - len(clause)]
    return name not in before and not re.search(_DIMENSION_WORDS.get(dimension, "(?!)"), name) and not re.search(r"比率|倍率|両者|差|これ|それ|増加|減少|上昇|低下|変化|伸び|拡大|縮小", name)


def check_ratio_claims(sentence: str, quantities: list[Quantity] | None = None) -> list[NumericFinding]:
    """「約 N 倍」を、同じ文の同じ次元の 2 値から計算し直す。どの組の比（逆数も）にも合わなければ不一致。別の物の倍率かもしれないときは minor。"""
    qs = quantities if quantities is not None else extract_quantities(sentence)
    claims = [(float(m.group("n").replace(",", "")), m.start()) for m in _TIMES.finditer(sentence)]
    if not claims:
        return []
    out: list[NumericFinding] = []
    by_dim: dict[str, list[Quantity]] = {}
    for q in qs:
        if q.dimension not in ("decibel", "percent") and q.si > 0:
            by_dim.setdefault(q.dimension, []).append(q)
    pairs: list[tuple[Quantity, Quantity, float]] = []
    for items in by_dim.values():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if a.si != b.si:
                    hi, lo = (a, b) if a.si > b.si else (b, a)
                    pairs.append((hi, lo, hi.si / lo.si))
    if not pairs:
        return []
    for n, at in claims:
        if any(_same_ratio(r, n) for _, _, r in pairs):
            continue
        hi, lo, r = min(pairs, key=lambda p: abs(math.log(p[2] / max(n, 1e-12))))
        factor = r / n if n else float("inf")
        out.append(NumericFinding(
            "ratio_mismatch", "minor" if _ratio_is_doubtful(sentence, at, (hi.span[0], lo.span[0]), hi.dimension) else "major",
            f"「約 {n:g} 倍」は {hi.text} と {lo.text} の比 {r:,.1f} 倍と合わない（{factor:,.0f} 倍の違い）",
            {"claimed": n, "recomputed": r, "hi": hi.text, "lo": lo.text}))
    return out


def check_reflection_confusion(sentence: str, quantities: list[Quantity] | None = None) -> list[NumericFinding]:
    """反射損失（SE_R）の dB を「低反射」と扱っていないか。SE_R が数 dB なら電力反射率は 60% 前後で、反射は大きい。"""
    if not (_REFLECTION_LOSS.search(sentence) and _LOW_REFLECTION.search(sentence)):
        return []
    qs = quantities if quantities is not None else extract_quantities(sentence)
    out = []
    for q in qs:
        if q.dimension == "decibel" and 0 < q.value <= 10:
            r = reflectance_from_loss_db(q.value)
            if r > 0.5:
                out.append(NumericFinding(
                    "reflection_confusion", "major",
                    f"反射損失 {q.text} は電力反射率 約 {r * 100:.0f}%（R=1-10^(-SE_R/10)）。反射損失の dB が小さいことは「低反射」ではない",
                    {"se_r_db": q.value, "reflectance": round(r, 4)}))
    return out


def check_absorption_underestimate(sentence: str, quantities: list[Quantity] | None = None) -> list[NumericFinding]:
    """銅の厚み t・周波数 f から表皮深さで吸収損失を計算し、文の dB と大きく違えば指摘する。"""
    if not (_CU.search(sentence) and _ABSORPTION.search(sentence)):
        return []
    qs = quantities if quantities is not None else extract_quantities(sentence)
    lengths = [q for q in qs if q.dimension == "length"]
    freqs = [q for q in qs if q.dimension == "frequency"]
    dbs = [q for q in qs if q.dimension == "decibel"]
    if not (lengths and freqs and dbs):
        return []
    t, f = lengths[0].si, freqs[0].si
    if not (1e-8 < t < 1e-3 and f > 0):
        return []
    calc = absorption_loss_db(t, f)
    out = []
    for q in dbs:
        if calc > 3 * q.value or q.value > 3 * calc:
            out.append(NumericFinding(
                "absorption_underestimate" if q.value < calc else "absorption_overestimate", "major",
                f"銅 {lengths[0].text}・{freqs[0].text} の吸収損失は表皮深さ δ={skin_depth_m(f) * 1e6:.2f} µm から"
                f" SE_A≈8.686 t/δ ≈ {calc:.0f} dB。文の {q.text} と合わない",
                {"thickness_m": t, "freq_hz": f, "skin_depth_m": skin_depth_m(f), "se_a_db": round(calc, 1), "claimed_db": q.value}))
    return out


_SHIELD_CTX = re.compile(r"吸収|遮蔽|減衰|シールド|SE\b|absorption|shield|attenuat", re.I)
_HIGH_FREQ = re.compile(r"高周波|GHz|MHz|RF|マイクロ波|high[- ]frequency", re.I)


def check_foil_absorption(sentence: str, quantities: list[Quantity] | None = None) -> list[NumericFinding]:
    """金属箔・金属の薄膜の「厚み・（周波数）・dB」の主張を、表皮深さの式（SE_A≈8.686 t/δ）で確かめる。
    周波数が書いてあればその周波数で、無ければ代表の周波数の幅（0.1〜10 GHz）で判定し、理由に前提を書く（幅の外れ方が 3 倍を超えたときだけ）。
    吸収損失は遮蔽効果の下限（反射が加わるほど総 SE は大きい）なので、書かれた dB が計算より大きく下回れば誤り。"""
    if not _SHIELD_CTX.search(sentence):
        return []
    metals = [(name, sigma) for name, rx, sigma in METAL_CONDUCTIVITY if rx.search(sentence)]
    if len(metals) != 1:   # 金属が無い・複数（Cu と Al の並べ書き）は判定しない
        return []
    qs = quantities if quantities is not None else extract_quantities(sentence)
    lengths = [q for q in qs if q.dimension == "length" and 1e-8 < q.si < 1e-3]
    dbs = [q for q in qs if q.dimension == "decibel" and q.value > 0]
    freqs = [q for q in qs if q.dimension == "frequency"]
    if not (lengths and dbs) or len(lengths) > 2:
        return []
    if freqs and _CU.search(sentence) and _ABSORPTION.search(sentence):
        return []   # 銅の吸収損失は check_absorption_underestimate が見る
    if not freqs and not _HIGH_FREQ.search(sentence):
        return []   # 周波数の手掛かりが全く無い文は前提が置けない
    name, sigma = metals[0]
    t = lengths[0].si
    claimed = max(q.value for q in dbs)
    if freqs:
        lo = hi = freqs[0].si
        premise = f"{freqs[0].text} で判定"
    else:
        lo, hi = REPRESENTATIVE_FREQ_HZ
        premise = "前提: 周波数の記載が無いので代表の 0.1〜10 GHz で判定"
    se_lo, se_hi = absorption_loss_db(t, lo, sigma), absorption_loss_db(t, hi, sigma)
    if claimed * 3 >= se_lo:
        return []
    return [NumericFinding(
        "foil_absorption_underestimate", "major",
        f"{name} {lengths[0].text} の吸収損失は表皮深さから SE_A≈8.686 t/δ ≈ {se_lo:.0f} dB"
        + (f"（〜{se_hi:.0f} dB）" if hi != lo else "") + f"（{premise}）。文の最大 {claimed:g} dB は低すぎる",
        {"thickness_m": t, "se_a_db_low": round(se_lo, 1), "se_a_db_high": round(se_hi, 1), "claimed_db": claimed,
         "freq_hz": [lo, hi], "conductivity": sigma, "assumed_frequency": not freqs})]


_PCT_DROP = re.compile(r"(?P<a>\d+(?:\.\d+)?)\s*dB\s*(?:から|→|->|to)\s*(?P<b>\d+(?:\.\d+)?)\s*dB", re.I)


def check_db_drop(sentence: str) -> list[NumericFinding]:
    """「81.5 dB から 73.4 dB（10% 低下）」を、透過電力の倍率として書き直す（情報）。"""
    out = []
    for m in _PCT_DROP.finditer(sentence):
        a, b = float(m.group("a")), float(m.group("b"))
        if a > b and re.search(r"許容|問題な|わずか|小さ|10\s*%|低下", sentence):
            f = db_drop_power_factor(a, b)
            if f >= 2:
                out.append(NumericFinding(
                    "dB_drop", "major",
                    f"{a:g} dB → {b:g} dB は dB 値の {100 * (a - b) / a:.0f}% 低下だが、透過電力は約 {f:.1f} 倍。dB の割合は性能の割合ではない",
                    {"before": a, "after": b, "power_factor": round(f, 2)}))
    return out


def check_sentence(sentence: str) -> list[NumericFinding]:
    """文 1 つの数値の検査（比・反射・吸収・dB）。"""
    qs = extract_quantities(sentence)
    return (check_ratio_claims(sentence, qs) + check_reflection_confusion(sentence, qs)
            + check_absorption_underestimate(sentence, qs) + check_foil_absorption(sentence, qs) + check_db_drop(sentence))


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text) if s and s.strip()]


def _key(a: float, b: float) -> tuple[float, float]:
    hi, lo = max(a, b), min(a, b)
    return (float(f"{hi:.3g}"), float(f"{lo:.3g}"))


def _same_ratio(ratio: float, claimed: float) -> bool:
    """比 ratio（1 より大きい）と「claimed 倍」が合うか。0.2 倍は 5 倍の逆数として合う。"""
    return abs(ratio - claimed) / ratio <= 0.15 or (0 < claimed < 1 and abs(ratio * claimed - 1) <= 0.15)


def find_inconsistencies(sentences: list[str]) -> list[dict]:
    """レポートの中で、同じ 2 値の比が文ごとに違って書かれていないか（15 倍と 15,000 倍）。別の物の倍率かもしれない文が絡むものは minor。"""
    seen: dict[tuple[float, float], list[tuple[float, str, bool]]] = {}
    for sentence in sentences:
        claims = [(float(m.group("n").replace(",", "")), m.start()) for m in _TIMES.finditer(sentence)]
        qs = [q for q in extract_quantities(sentence) if q.dimension not in ("decibel", "percent") and q.si > 0]
        if not claims or len(qs) < 2:
            continue
        pairs = [(a, b) for i, a in enumerate(qs) for b in qs[i + 1:] if a.dimension == b.dimension and a.si != b.si]
        for n, at in claims:
            # 倍率に合う組があれば、その組の比だけを述べた文と読む
            fits = [(a, b) for a, b in pairs if _same_ratio(max(a.si, b.si) / min(a.si, b.si), n)]
            for a, b in fits or pairs:
                doubtful = not fits and _ratio_is_doubtful(sentence, at, (a.span[0], b.span[0]), a.dimension)
                seen.setdefault(_key(a.si, b.si), []).append((1 / n if 0 < n < 1 else n, sentence, doubtful))
    out = []
    for key, items in seen.items():
        values = [n for n, _, _ in items]
        if max(values) / max(min(values), 1e-12) > 1.5:
            sure = [n for n, _, doubtful in items if not doubtful]
            out.append({"kind": "internal_conflict", "severity": "major" if sure and max(sure) / max(min(sure), 1e-12) > 1.5 else "minor", "pair_si": key,
                        "values": sorted(set(values)), "sentences": [s[:160] for _, s, _ in items][:4]})
    # 同じ量の dB が別々の値（同じ「材料 + SE」で 81.5 と 73.4）は文脈が要るので LLM 側で扱う
    return out


def numbers_in(text: str) -> list[float]:
    """単位なしも含む数値（引用元に値があるかの照合用）。"""
    out = []
    for m in re.finditer(_NUM, text):
        try:
            out.append(_to_float(m.group(0)))
        except ValueError:
            pass
    return out


def values_match(claim_q: Quantity, passage: str, rel_tol: float = 0.02) -> bool:
    """claim の量が、本文の同じ次元の量のどれかと（単位を揃えて）一致するか。"""
    for q in extract_quantities(passage):
        if q.dimension == claim_q.dimension and claim_q.si and abs(q.si - claim_q.si) / abs(claim_q.si) <= rel_tol:
            return True
    return False
