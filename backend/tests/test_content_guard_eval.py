"""クラウド行きの守り（content_guard）の「取りこぼし」と「誤検知」を数で測る評価（2026-12-05）。

目的:
- 取りこぼし: 守る資料の写し・一部の抜き出し・書式の違う写し・数値表の写しが 403 になるか（止めた件数 / 試した件数）。
- 誤検知: 公開の文の決まり文句（論文誌の名前・用語の定義・年の並び・表の見出し）を含む公開の文が止まらないか。
- 直す前（REGULAR_DIGITS 無効・同梱の公開の言い回し無し）と直した後を同じ作り物で比べ、取りこぼしが増えないことを縛る。

根拠: docs/ISSUES.md「クラウド行きの守り（content_guard）が公開の文の決まり文句・数字の並びで止める」。
守る資料の本文は使わない（本番の本・規格は読まない）。乱数で作った語（互いに衝突しない）と、公開の事実としての
論文誌の名前・用語だけを使う。作り物の語は同梱の公開の言い回しに入っていない（循環を避ける）。
表を出すには `pytest -s tests/test_content_guard_eval.py`。
"""
from __future__ import annotations

import random

import pytest

from app.models_mgmt import content_guard as cg

_SYL = ["ka", "to", "mi", "ren", "su", "vo", "lin", "dax", "per", "qua", "zel", "mor", "fi", "gan", "hu", "bel", "tyr", "nox", "wa", "cli"]

# 同梱の一覧に入っている論文誌・用語（実際の誤検知の型）と、入っていない論文誌（未知への一般化を見る）
JOURNALS_KNOWN = ["IEEE Transactions on Power Electronics", "IEEE Transactions on Industrial Electronics", "Journal of Applied Physics",
                  "IEEE Journal of Emerging and Selected Topics in Power Electronics", "Applied Physics Letters"]
JOURNALS_UNKNOWN = ["Journal of the Audio Engineering Society", "Bell System Technical Journal", "Review of Scientific Instruments",
                    "Microwave Journal of Practical Engineering"]
TERMS = ["junction field-effect transistor", "insulated-gate bipolar transistor", "Y capacitor is connected between the line and the protective earth",
         "spread spectrum clock generation", "key-value cache"]
YEARS = " ".join(["2021"] + [str(y)[2:] for y in range(2022, 2034)])


def _word(r: random.Random) -> str:
    return "".join(r.choice(_SYL) for _ in range(r.randint(3, 5)))


def _prose(r: random.Random, words: int) -> str:
    out, n = [], 0
    while n < words:
        k = r.randint(6, 14)
        out.append(" ".join(_word(r) for _ in range(k)).capitalize() + ".")
        n += k
    return " ".join(out)


def _protected_docs() -> list[tuple[str, str]]:
    """守る資料の作り物 5 件（本 1・規格 4 を模す）。本文・参考文献・用語の定義・年の表・数値の表を持つ。"""
    r = random.Random(7)
    pool = JOURNALS_KNOWN + JOURNALS_UNKNOWN
    docs = []
    for i in range(5):
        refs = " ".join(f"[{j + 1}] {_word(r).capitalize()} {_word(r)}, {pool[(i + j) % len(pool)]}, vol. {r.randint(1, 60)}." for j in range(3))
        defs = f"{TERMS[i % len(TERMS)]} is a device defined in this clause. " + f"{TERMS[(i + 1) % len(TERMS)]} is also described."
        table = f"Year {YEARS} Capacity " + " ".join(str(r.randint(10, 99)) for _ in range(13))
        data = " ".join(f"{_word(r)} {r.randint(100, 900)} V {r.randint(10, 99)} mohm {r.randint(1, 9)}.{r.randint(0, 9)} A" for _ in range(25))
        docs.append((f"standards:{i}", "\n".join([_prose(r, 500), refs, defs, _prose(r, 300), table, data, _prose(r, 300),
                                           " ".join(str(r.randint(100, 999)) for _ in range(120))])))
    return docs


def _public_query(r: random.Random, *, journals=(), terms=(), table=False, head=False) -> str:
    parts = [_prose(r, 80)]
    for j in journals:
        parts.append(f"See {_word(r).capitalize()} et al., {j}, vol. {r.randint(1, 60)}, pp. {r.randint(1, 900)}.")
    for t in terms:
        parts.append(f"In this report, the {t} refers to a common component. " + _prose(r, 20))
    if table:
        parts.append(f"Year {YEARS} Revenue " + " ".join(f"{r.randint(1, 9)}.{r.randint(0, 9)}" for _ in range(13)))
    if head:
        parts.append("Table 1 Parameter Symbol Unit Min Typ Max Conditions Value 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16")
    parts.append(_prose(r, 80))
    return "\n".join(parts)


def _blocked(index, text: str, copy: bool = True) -> bool:
    """写し（copy=True）は、断る（連続一致 MIN_RUN 字以上）か、かたまりに当たって伏せられる（content_guard の伏せ）なら守れている。
    誤検知の側（copy=False）は断られた件数だけを数える（伏せは誤検知に数えない）。"""
    a = index.assess(text)
    return a.stop[0] > 0 or (copy and a.cluster[0] > 0)


def evaluate(index, docs) -> dict[str, tuple[int, int]]:
    """{シナリオ: (止めた件数, 試した件数)}。取りこぼしの側は止めた件数が多いほど良く、誤検知の側は 0 が良い。"""
    r = random.Random(11)
    res: dict[str, tuple[int, int]] = {}

    def run(name: str, texts: list[str]) -> None:
        res[name] = (sum(_blocked(index, t, copy=not name.startswith("誤検知")) for t in texts), len(texts))

    # --- 取りこぼし（止めたい） ---
    body = {i: t for i, (_, t) in enumerate(docs)}
    run("写し 300 字", [body[i][s:s + 300] for i in body for s in (200, 1500, 3000)])
    run("写し 100 字", [body[i][s:s + 100] for i in body for s in (200, 1500, 3000)])
    run("書式違いの写し(大小文字・句読点・空白)", [body[i][s:s + 300].upper().replace(".", "").replace(" ", "  ") for i in body for s in (200, 1500)])
    run("言い換えを含む写し(7 語に 1 語替え)", [
        " ".join(w if k % 7 else "xyz" for k, w in enumerate(body[i][s:s + 700].split())) for i in body for s in (200, 1500)])
    run("参考文献・用語を含む写し", [body[i][body[i].index("[1]"):body[i].index("[1]") + 400] for i in body])
    run("ラベル付き数値表の写し", [body[i][body[i].index("Year"):body[i].index("Year") + 500] for i in body])
    run("数値データ行の写し(数値と単位)", [body[i].rsplit("\n", 1)[0][-600:] for i in body])
    # 数字だけの表（不規則な値）は、前後に語が無くても持つ。規則的な並び（年・連番）だけが対象外
    run("数字だけの表の写し(前後の語を含まない)", [body[i].rsplit("\n", 1)[1][100:500] for i in body])
    # --- 誤検知（止めたくない） ---
    run("誤検知: 論文誌(同梱の一覧にある)", [_public_query(r, journals=JOURNALS_KNOWN) for _ in range(20)])
    run("誤検知: 論文誌(一覧に無い)", [_public_query(r, journals=JOURNALS_UNKNOWN) for _ in range(20)])
    run("誤検知: 用語の定義", [_public_query(r, terms=TERMS) for _ in range(20)])
    run("誤検知: 年の並び・数字の表", [_public_query(r, table=True) for _ in range(20)])
    run("誤検知: 表の見出し・数字の並び", [_public_query(r, head=True) for _ in range(20)])
    run("誤検知: 全部入り", [_public_query(r, journals=JOURNALS_KNOWN, terms=TERMS, table=True, head=True) for _ in range(20)])
    run("誤検知: 無関係な文章", [_public_query(r) for _ in range(20)])
    return res


def _configs():
    return {"直す前": dict(REGULAR=False, builtin=False), "規則的な数字の除外のみ": dict(REGULAR=True, builtin=False),
            "公開の言い回しのみ": dict(REGULAR=False, builtin=True), "直した後": dict(REGULAR=True, builtin=True)}


@pytest.fixture(scope="module")
def table():
    docs, out = _protected_docs(), {}
    saved = cg.REGULAR_DIGITS
    try:
        for name, c in _configs().items():
            cg.REGULAR_DIGITS = c["REGULAR"]
            out[name] = evaluate(cg.build_index(docs, builtin=c["builtin"]), docs)
    finally:
        cg.REGULAR_DIGITS = saved
    return out


def test_print_table(table, capsys):
    names = list(table)
    with capsys.disabled():
        print("\n| シナリオ | " + " | ".join(names) + " |\n|---|" + "---|" * len(names))
        for sc in table[names[0]]:
            print(f"| {sc} | " + " | ".join(f"{table[n][sc][0]}/{table[n][sc][1]}" for n in names) + " |")


def test_after_fix_does_not_lose_detection_of_real_copies(table):
    """直した後の取りこぼし（止められなかった件数）は、直す前より増えない。写し・書式違い・参考文献・ラベル付き表・数値データ行は全部止める。"""
    for sc in table["直す前"]:
        if sc.startswith("誤検知"):
            continue
        before, after = table["直す前"][sc], table["直した後"][sc]
        assert after[0] >= before[0], (sc, before, after)
    for sc in ("写し 300 字", "書式違いの写し(大小文字・句読点・空白)", "参考文献・用語を含む写し", "ラベル付き数値表の写し", "数値データ行の写し(数値と単位)", "数字だけの表の写し(前後の語を含まない)"):
        assert table["直した後"][sc][0] == table["直した後"][sc][1], sc


def test_after_fix_has_fewer_false_positives(table):
    fp = lambda n: sum(v[0] for k, v in table[n].items() if k.startswith("誤検知"))  # noqa: E731
    assert fp("直した後") <= fp("直す前")   # 2026-12-18: 40〜59 字の連続一致は伏せて送る側へ移ったので、直す前も 0 になりうる（増えなければよい）
    for sc in ("誤検知: 論文誌(同梱の一覧にある)", "誤検知: 用語の定義", "誤検知: 年の並び・数字の表", "誤検知: 表の見出し・数字の並び", "誤検知: 無関係な文章"):
        assert table["直した後"][sc][0] == 0, sc
