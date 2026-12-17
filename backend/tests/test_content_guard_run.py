"""連続一致の長さの条件（content_guard.MIN_RUN）が、守りを弱めていないことの評価（2026-12-18）。

目的:
- 今までの条件（3 指紋が 60 字以内。MIN_RUN=0 で再現）で止まっていた「改変した写し」が、連続一致の条件を足した版でも止まる。
  (a) そのままの写し 100〜300 字 (b) 語順の小さな入れ替え・句読点の変更・1〜2 語の置換 (c) 表の数値の行・式
  (d) 長い要求（約 1.2 万字）の中に埋めた短い写し（120 字）。
- 公開の文の一般句（連続一致が 18〜30 字）を 3 つ集めただけの要求は止まらない。
- 閾値ごとの「止まらなくなった写しの数」と「誤検知の数」の表は `pytest -s tests/test_content_guard_run.py` で出す。

根拠: 2026-12-18 調査（Deep Research）がクラウドの書き手で守りに止められる誤検知（7 問中 7 問）。守る資料の本文は使わない。
乱数で作った語（互いに衝突しない）だけを使う。
"""
from __future__ import annotations

import random

import pytest

from app.models_mgmt import content_guard as cg
from tests.test_content_guard_eval import _prose, _word

CHOSEN = 40
# 厳しい改変（表に出すだけ。止まらなくなる数を測る。守りの限界の目安）
HARD = ("(h1) 100 字の写しの中央を 1 語置換", "(h2) 700 字の写しの 7 語に 1 語置換", "(h3) 表の 1 行だけ(約 45 字)", "(h4) 式 1 つだけ(約 50 字)")


def _docs() -> list[tuple[str, str]]:
    r = random.Random(2026)
    out = []
    for i in range(4):
        table = "\n".join(
            f"{_word(r)} {r.randint(100, 900)} V {r.randint(10, 99)} mohm {r.randint(1, 9)}.{r.randint(0, 9)} A {r.randint(1000, 9999)}" for _ in range(40))
        formulas = "\n".join(f"{_word(r)} = {r.randint(2, 9)} * {_word(r)} ^ {r.randint(2, 5)} + {r.randint(11, 97)} / ({_word(r)} - {r.randint(3, 9)})" for _ in range(30))
        out.append((f"standards:{i}", "\n".join([_prose(r, 1500), table, _prose(r, 800), formulas, _prose(r, 1500)])))
    return out


def _cases() -> dict[str, list[str]]:
    r = random.Random(5)
    docs = _docs()
    cases: dict[str, list[str]] = {k: [] for k in (
        "(a) そのままの写し 100〜300 字", "(b1) 語順の小さな入れ替え", "(b2) 句読点・大小文字・空白の変更", "(b3) 1〜2 語の置換",
        "(c1) 表の数値の行", "(c2) 式", "(d) 12000 字の要求に埋めた 120 字", *HARD)}
    for _, t in docs:
        for _ in range(12):
            n = r.randint(100, 300)
            s = r.randrange(0, 4000)
            cases["(a) そのままの写し 100〜300 字"].append(t[s:s + n])
            seg = t[s:s + 260].split()
            for _ in range(2):            # 隣り合う語を 2 組入れ替える
                k = r.randrange(1, len(seg) - 2)
                seg[k], seg[k + 1] = seg[k + 1], seg[k]
            cases["(b1) 語順の小さな入れ替え"].append(" ".join(seg))
            cases["(b2) 句読点・大小文字・空白の変更"].append(t[s:s + 260].upper().replace(".", ";").replace(" ", "  ").replace(",", ""))
            seg = t[s:s + 260].split()
            for k in r.sample(range(2, len(seg) - 2), r.randint(1, 2)):
                seg[k] = r.choice(["alpha", "nominal", _word(r)])
            cases["(b3) 1〜2 語の置換"].append(" ".join(seg))
            seg = t[s:s + 700].split()
            cases["(h2) 700 字の写しの 7 語に 1 語置換"].append(" ".join(w if k % 7 else "xyz" for k, w in enumerate(seg)))
            seg = t[s:s + 100].split()
            seg[len(seg) // 2] = "nominal"
            cases["(h1) 100 字の写しの中央を 1 語置換"].append(" ".join(seg))
        lines = t.split("\n")
        tab = [x for x in lines if " V " in x]
        fml = [x for x in lines if " * " in x]
        for k in range(12):
            cases["(c1) 表の数値の行"].append("\n".join(tab[k * 3:k * 3 + 3]))
            cases["(c2) 式"].append("\n".join(fml[k * 2:k * 2 + 3]))
        for k in range(12):
            cases["(h3) 表の 1 行だけ(約 45 字)"].append(tab[k])
            cases["(h4) 式 1 つだけ(約 50 字)"].append(fml[k])
        for k in range(12):
            s = r.randrange(0, 4000)
            filler = _prose(r, 1000)[:5800]
            cases["(d) 12000 字の要求に埋めた 120 字"].append(filler + "\n" + t[s:s + 120] + "\n" + _prose(r, 1000)[:5800])
    return cases


def _generic_phrase_requests() -> list[str]:
    """公開の文の一般句: 守る資料の別々の場所にある 18〜30 字の連なりを、近くに 3〜4 個寄せ集めた要求（公開の問いの誤検知の型）。"""
    r = random.Random(9)
    docs = _docs()
    out = []
    for _, t in docs:
        for _ in range(15):
            starts = [r.randrange(0, len(t) - 40) for _ in range(4)]
            out.append(_prose(r, 40) + " " + " ".join(f"{t[s:s + r.randint(20, 28)]} {_word(r)}" for s in starts) + " " + _prose(r, 40))
    return out


def _sweep(runs=(0, 32, 40, 44, 48), gaps=(cg.W, cg.N + cg.W)):
    docs, cases, fps = _docs(), _cases(), _generic_phrase_requests()
    index = cg.build_index(docs, builtin=False)
    saved = (cg.MIN_RUN, cg.RUN_GAP)
    rows = {}
    try:
        for gap in gaps:
            cg.RUN_GAP = gap
            for m in runs:
                cg.MIN_RUN = m
                rows[(gap, m)] = ({k: sum(index.match(t)[0] > 0 for t in v) for k, v in cases.items()}, sum(index.match(t)[0] > 0 for t in fps))
    finally:
        cg.MIN_RUN, cg.RUN_GAP = saved
    return cases, fps, rows


@pytest.fixture(scope="module")
def sweep():
    return _sweep()


def test_print_threshold_table(sweep, capsys):
    cases, fps, rows = sweep
    with capsys.disabled():
        for (gap, m), (res, fp) in rows.items():
            print(f"\nGAP={gap} MIN_RUN={m}: " + " ".join(f"{k.split()[0]}={v}/{len(cases[k])}" for k, v in res.items()) + f" 一般句の誤検知={fp}/{len(fps)}")


def test_chosen_threshold_loses_no_copy_that_the_old_rule_blocked(sweep):
    cases, fps, rows = sweep
    old, new = rows[(cg.N + cg.W, 0)][0], rows[(cg.N + cg.W, CHOSEN)][0]
    for k in cases:
        if k in HARD:
            continue
        assert old[k] > 0, k                       # 今の版は止める作り物になっている
        assert new[k] == old[k], (k, old[k], new[k])


def test_chosen_threshold_does_not_block_generic_phrases(sweep):
    cases, fps, rows = sweep
    assert rows[(cg.N + cg.W, 0)][1] > 0           # 今の版は誤検知する
    assert rows[(cg.N + cg.W, CHOSEN)][1] == 0


def test_min_run_is_the_chosen_value():
    assert cg.MIN_RUN == CHOSEN
