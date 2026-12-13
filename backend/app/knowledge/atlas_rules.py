"""Atlas の規則の表（計画 §12.2 の B・§11.2 の安い前段・§15 の重点の分野）。**語を 1 つずつ足し継がず、種類の表として持つ**。

- LEGACY_UNITS: 旧単位（今の SI・法定計量では使わない単位）。当たった項目は outdated の候補（reason=legacy_unit）。
- OLD_STANDARDS: 旧い規格の番号・名前（reason=superseded_standard）。JEC など今も続く規格は入れない。
- YEAR_RULE: 刊行年の規則。数値・設計・法規の項目は、刊行年が基準より古ければ outdated の候補（reason=rule）。定義・原理は古びにくいので対象にしない。
- TRIAGE_RULES: 書誌の規則（選別の安い前段。手元の本の入口で使う）。
- FOCUS_FIELDS: 重点の 9 分野（選別の判断に近さを入れる。コードは Noesis の atlas.FOCUS_FIELDS と同じ）。
表を変えたら RULES_VERSION を上げる（済んだ項目は版が違うときだけ B を通し直す）。
"""
from __future__ import annotations

import re
import unicodedata

RULES_VERSION = 1

# id・pattern・label（利用者に見せる説明）・modern（今の単位）
LEGACY_UNITS: tuple[dict, ...] = (
    {"id": "kgf", "pattern": r"kgf|kgw|kg\s*重|キログラム重|瓩\s*重|\bkp\b", "label": "重量キログラム（kgf）", "modern": "N（ニュートン）"},
    {"id": "cal", "pattern": r"(?<![A-Za-z])k?cal(?![A-Za-z])|カロリー|仏?熱量\s*\d", "label": "カロリー（cal）", "modern": "J（ジュール）"},
    {"id": "hp", "pattern": r"馬力|(?<![A-Za-z])(?:HP|PS|H\.P\.)(?![A-Za-z])", "label": "馬力（HP・PS）", "modern": "W（ワット）"},
    {"id": "cgs", "pattern": r"(?<![A-Za-z])c\.?\s?g\.?\s?s\.?(?![A-Za-z])|(?<![A-Za-z])CGS(?![A-Za-z])|ダイン|エルグ|(?<![A-Za-z])dynes?(?![A-Za-z])|(?<![A-Za-z])erg(?![A-Za-z])", "label": "CGS 単位系", "modern": "SI"},
    {"id": "cgs_mag", "pattern": r"ガウス|エルステッド|マクスウェル|(?<![A-Za-z])Oe(?![A-Za-z])|(?<![A-Za-z])Mx(?![A-Za-z])", "label": "CGS の電磁単位", "modern": "T・A/m・Wb"},
    {"id": "mho", "pattern": r"(?<![A-Za-z])mhos?(?![A-Za-z])|モー(?![ドタ])", "label": "mho（モー）", "modern": "S（ジーメンス）"},
    {"id": "cycle", "pattern": r"\d\s*(?:サイクル|c/s|~/s|cycles?\s*(?:per|/)\s*sec)", "label": "サイクル（周波数）", "modern": "Hz"},
    {"id": "kelvin_deg", "pattern": r"°\s?K(?![a-z])|度\s*絶対温度", "label": "絶対温度の度（°K）", "modern": "K"},
    {"id": "kanji_unit", "pattern": r"[瓩粍糎籵呎吋哩碼噸]|封度|磅|听|[竏]", "label": "漢字の単位記号（瓩・粍・糎・噸・呎・吋 など）", "modern": "kg・mm・cm・t・ft・in"},
    {"id": "shakkan", "pattern": r"\d[\d.]*\s*(?:尺|寸|貫|匁|坪|反|町|升|斗|合)(?![ぁ-ん])", "label": "尺貫法", "modern": "m・kg・m²・L"},
    {"id": "micron", "pattern": r"ミクロン|(?<![A-Za-z])micron(?![A-Za-z])", "label": "ミクロン", "modern": "μm"},
    {"id": "baume", "pattern": r"ボーメ|°\s?B[eé]\b", "label": "ボーメ度", "modern": "密度（kg/m³）"},
)

OLD_STANDARDS: tuple[dict, ...] = (
    {"id": "jes", "pattern": r"(?:臨時)?日本標準規格|(?<![A-Za-z])J\.?E\.?S\.?\s*[-‐]?\s*\d|(?<![A-Za-z])JES(?![A-Za-z])", "label": "日本標準規格（JES。のちの JIS）", "modern": "JIS"},
    {"id": "old_jis", "pattern": r"[旧舊]\s*JIS|[旧舊]規格|[旧舊]日本工業規格", "label": "旧い JIS", "modern": "現行の JIS"},
    {"id": "imperial", "pattern": r"陸軍(?:制式|規格)|海軍(?:工作)?規格|帝国規格|帝國規格|商工省(?:標準|規格)", "label": "戦前の官庁規格", "modern": "JIS"},
    {"id": "asa", "pattern": r"(?<![A-Za-z])(?:ASA|B\.?E\.?S\.?A\.?|B\.?S\.?S\.?)\s*[-‐]?\s*[A-Z]?\d", "label": "旧い米英規格（ASA・BESA・BSS）", "modern": "ANSI・BS"},
)

# 刊行年の規則（数値・設計・法規の項目だけ）。cutoff より古い刊行年なら outdated の候補。
YEAR_RULE = {"cutoff": 1960, "kinds": ("value", "design", "law", "experiment"), "reason": "rule", "label": "刊行年が古い数値・設計・法規の記述"}

TRIAGE_RULES: tuple[dict, ...] = (
    {"kind": "album", "reason": "写真帖・図録の型（題）", "title_words": ("写真帖", "写真集", "画報", "図録")},
    {"kind": "history", "reason": "沿革・社史の型（題）", "title_words": ("沿革", "社史", "年史", "小史")},
    {"kind": "roster", "reason": "名簿・会員録の型（題）", "title_words": ("名簿", "会員録", "人名録")},
    {"kind": "commemoration", "reason": "記念誌の型（題）", "title_words": ("記念", "紀念")},
)

# 重点の 9 分野。key・label（LLM へ見せる名前）・Noesis の小分野コード。
FOCUS_FIELDS: tuple[dict, ...] = (
    {"key": "software", "label": "ソフトウェア", "code": "electrical.information_engineering"},
    {"key": "math", "label": "数学", "code": "math.mathematics"},
    {"key": "electrical_electronics", "label": "電気電子", "code": "electrical.electrical_electronics"},
    {"key": "electromagnetism", "label": "電磁気", "code": "physics.electromagnetism"},
    {"key": "thermal", "label": "熱", "code": "physics.thermal"},
    {"key": "fluid", "label": "流体", "code": "mechanical.fluid"},
    {"key": "aerodynamics", "label": "空力", "code": "mechanical.aerospace"},
    {"key": "mechanics", "label": "力学（機械力学・材料力学を含む）", "code": "mechanical.mechanics"},
    {"key": "structure", "label": "構造", "code": "civil_arch.structure"},
)
FOCUS_BY_LABEL = {f["label"]: f for f in FOCUS_FIELDS}
FOCUS_CODES = tuple(f["code"] for f in FOCUS_FIELDS)

KINDS_OF_KNOWLEDGE = ("原理", "方法", "データ", "設計", "実験", "歴史", "法規")


def _flat(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def legacy_hits(*texts: str) -> list[dict]:
    """旧単位・旧規格に当たった表の行（id・label・modern・reason）。texts は項目の文・引用・値。"""
    blob = "\n".join(_flat(t) for t in texts if t)
    hits: list[dict] = []
    for table, reason in ((LEGACY_UNITS, "legacy_unit"), (OLD_STANDARDS, "superseded_standard")):
        for row in table:
            if re.search(row["pattern"], blob):
                hits.append({"id": row["id"], "label": row["label"], "modern": row["modern"], "reason": reason})
    return hits


def rule_check(item: dict, year: int | None) -> dict | None:
    """B（規則による古さの検出）。{"reason", "note", "hits"} か None。呼び出し 0。
    旧単位・旧規格が先（理由がはっきりしている）。次に刊行年（数値・設計・法規・実験の項目だけ）。"""
    hits = legacy_hits(item.get("text", ""), item.get("quote", ""), item.get("value", ""))
    if hits:
        reason = hits[0]["reason"]
        return {"reason": reason, "note": "・".join(f"{h['label']}（今は {h['modern']}）" for h in hits)[:300], "hits": [h["id"] for h in hits]}
    if year and item.get("kind") in YEAR_RULE["kinds"] and int(year) < YEAR_RULE["cutoff"]:
        return {"reason": YEAR_RULE["reason"], "note": f"{YEAR_RULE['label']}（{int(year)} 年刊行）", "hits": ["year"]}
    return None


def triage_rule(title: str) -> dict | None:
    for r in TRIAGE_RULES:
        if any(w in (title or "") for w in r.get("title_words", ())):
            return r
    return None
