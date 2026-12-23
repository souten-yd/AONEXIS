"""大学の公開講座（TU Delft OCW）の写し→ Noesis の送り込み（app/simbench/ocw_push・ocw_cli・ocw_order.yaml）の試験。

目的: S3（docs/PLAN-sim-knowledge.md「S3 の道具」）の道具が、(1) 順番の表が 3 段で重複なく写しと合うこと、(2) ident が同じ入力から常に同じで Noesis の形に通ること、
(3) 文字の取れない PDF を送らず数えること、(4) dry-run が通信しないこと、(5) policy が public・local_only で、判定が違えば 1 件も送らないこと、
(6) ai_use=local_only の文書がクラウドの LLM へ出る道（Noesis の検索の道具・横断検索の候補・dev_context）を通らないこと、を守る。
根拠: 2026-12-12 利用者「家の中だけで使い、クラウドの LLM へ出さない」。ident が揺れると毎回「更新」になり、local_only の印が落ちると CC BY-NC-SA の講義が外へ出る。
外へ出ない: 写しは tmp に作った小さな物か、あれば本物の写しの meta だけを読む。hub_link.call を偽物に差し替える。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.knowledge import noesis_tools, policy_sheet
from app.news import hub_link
from app.simbench import noesis_push as np_, ocw_cli, ocw_push as ocw

REAL = ocw.OCW_ROOT / "courses"
needs_copy = pytest.mark.skipif(not REAL.is_dir(), reason="講座の写し（/data2tb/archives/tudelft-ocw）が無い環境では飛ばす")


def fake_extract(path: str) -> dict:
    name = Path(path).name
    if name.startswith("scan"):
        return {"pages": ["", "x"], "page_count": 2}
    if name.startswith("broken"):
        return {"error": "PdfError: broken"}
    return {"pages": [f"Page {n} " + "word " * 300 for n in range(1, 6)], "page_count": 5}


def make_copy(tmp_path: Path, slug: str = "demo-course") -> Path:
    c = tmp_path / "courses" / slug
    (c / "files").mkdir(parents=True)
    (c / "pages").mkdir()
    files = []
    for n, lic in (("Lecture_1 intro.pdf", "CC BY-NC-SA 4.0"), ("scan_1.pdf", "CC BY-NC-SA 4.0"), ("broken.pdf", "CC BY-NC-SA 4.0"),
                   ("Lecture_2.pdf", "All rights reserved"), ("data.zip", "CC BY-NC-SA 4.0")):
        (c / "files" / n).write_bytes(b"%PDF-1.4")
        files.append({"url": f"https://example.org/{n}", "item": "Item", "license": lic, "type": "application/zip" if n.endswith(".zip") else "application/pdf", "path": f"files/{n}"})
    (c / "pages" / "a.html").write_text("<html><body><article class='article'><h1>Intro</h1><p>Hello course.</p><script>bad()</script>"
                                        "<p>http://example.org/video</p></article></body></html>", encoding="utf-8")
    meta = {"slug": slug, "title": "Demo Course", "url": "https://example.org/demo/", "programs": ["Electrical Engineering"], "themes": ["Energy"], "levels": ["bachelor"],
            "publication": "2016-02-03", "license": "CC BY-NC-SA 4.0", "item_licenses": ["CC BY-NC-SA 4.0"], "files": files,
            "items": [{"title": "Intro", "url": "x", "license": "CC BY-NC-SA 4.0", "page": "pages/a.html"}], "coordinators": ["Dr. Someone"]}
    (c / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return tmp_path


class FakeNoesis:
    def __init__(self) -> None:
        self.docs: dict[str, str] = {}
        self.calls: list[str] = []
        self.reads: list[str] = []

    def call(self, method, path, *, json_body=None, params=None, **_kw):
        if method == "GET" and path.startswith("/knowledge/manifest/"):      # 目録は読むだけ（書く道 calls には数えない）。2 件ずつのページで返す
            self.reads.append(path)
            assert (params or {}).get("light") == "true"     # 本体を読まない軽い形で問う（Noesis 0.2.34〜・QNAP の読み書きを減らす）
            idents = sorted(self.docs)
            after = int((params or {}).get("after_id") or 0)
            page = idents[after:after + 2]
            return {"docs": [{"id": after + i + 1, "ident": x} for i, x in enumerate(page)], "next_after": after + 2 if after + 2 < len(idents) else None}
        self.calls.append(path)
        key, blob = json_body["ident"], json.dumps(json_body, sort_keys=True)
        old = self.docs.get(key)
        self.docs[key] = blob
        return {"unchanged": old == blob, "created": old is None}


@pytest.fixture
def noesis(monkeypatch):
    fake = FakeNoesis()
    monkeypatch.setattr(hub_link, "call", fake.call)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    return fake


# --- 順番の表 ----------------------------------------------------------------

def test_order_table_has_two_tiers_without_duplicates_and_third_is_the_rest():
    # 目的: ocw_order.yaml は第 1・第 2 段だけを持ち重複せず、写しにあって表に無い講座は第 3 段の末尾（アルファベット順）に入る。表にあって写しに無い slug は飛ばして報告する。
    import yaml
    data = yaml.safe_load(ocw.ORDER_YAML.read_text(encoding="utf-8"))
    assert sorted(data["tiers"]) == [1, 2]
    listed = data["tiers"][1] + data["tiers"][2]
    assert len(listed) == len(set(listed)) == 65
    order, rep = ocw.load_order(listed[:60] + ["zzz-new", "aaa-new"])
    assert [t for t, _ in order] == [1] * 26 + [2] * 34 + [3, 3]
    assert [s for t, s in order if t == 3] == ["aaa-new", "zzz-new"]
    assert rep["missing"] == listed[60:] and rep["extra"] == ["aaa-new", "zzz-new"]


@needs_copy
def test_order_table_matches_the_real_copy():
    # 目的: 本物の写しの講座（meta.json があるもの）が全部どれかの段に入り、表の slug が写しに実在する（表の綴り間違いを早く知る）。
    order, rep = ocw.load_order(ocw.available_courses())
    assert rep["missing"] == []
    assert len({s for _t, s in order}) == len(order) == 102


# --- ident・題 ---------------------------------------------------------------

def test_ident_is_stable_and_accepted_by_noesis_shape():
    # 目的: ident は同じ入力から常に同じで、Noesis の形 ^[a-z][a-z0-9_]{1,19}:\S{1,300}$ に通る。空白・日本語・長すぎる名前は詰め、詰めた別の名前は別の ident になる。
    assert ocw.ident_of("c", "a.pdf") == "ocw:tudelft/c/a.pdf" == ocw.ident_of("c", "a.pdf")
    odd = ["a b.pdf", "a_b.pdf", "日本語 講義.pdf", "x" * 400 + ".pdf"]
    ids = [ocw.ident_of("slug", n) for n in odd]
    assert len(set(ids)) == 4 and ids == [ocw.ident_of("slug", n) for n in odd]
    assert all(np_.IDENT_RE.match(i) for i in ids)
    assert ocw.ident_of("c", "a b.pdf") != ocw.ident_of("c", "a_b.pdf")


def test_readable_title():
    assert ocw.readable_title("Lecture_5_-_Buckling%202.pdf") == "Lecture 5 - Buckling 2"


# --- 文書の形・文字なし -------------------------------------------------------

def test_build_course_shape_no_text_and_exceptions(tmp_path):
    # 目的: PDF 1 つ＝1 文書＋概要 1 文書。文字なし・読めない PDF は送らず数え、PDF 以外・ライセンスが読めないものも送らない。meta に教員名を入れない。
    b = ocw.build_course("demo-course", 1, make_copy(tmp_path), extract=fake_extract)
    assert b.stats["pdf_docs"] == 1 and b.stats["overview"] == 1 and b.stats["no_text"] == 1 and b.stats["unreadable"] == 1
    assert b.stats["non_pdf"] == 1 and b.stats["no_license"] == 1
    pdf = next(d for d in b.docs if d.payload["meta"]["role"] == "pdf").payload
    assert (pdf["shard"], pdf["kind"]) == ("engineering", "lecture")
    assert pdf["ident"].startswith("ocw:tudelft/demo-course/Lecture_1_intro.pdf~")        # 空白を含む名前は詰めて hash を足す
    assert pdf["title"] == "Demo Course — Lecture 1 intro"
    assert pdf["meta"]["course"] == {"slug": "demo-course", "title": "Demo Course", "url": "https://example.org/demo/"} and pdf["meta"]["pages"] == 5
    assert "Someone" not in json.dumps(pdf["meta"]) and "coordinators" not in pdf["meta"]
    assert pdf["chunks"][0]["text"].startswith("[p.1]") and all(c["locator"]["page_start"] <= c["locator"]["page_end"] for c in pdf["chunks"])
    assert all(len(c["text"]) <= np_.CHUNK_CHARS + 10 for c in pdf["chunks"])
    ov = next(d for d in b.docs if d.payload["meta"]["role"] == "overview").payload
    assert ov["ident"] == "ocw:tudelft/demo-course/_course" and "Hello course." in ov["body"] and "bad()" not in ov["body"] and "http://example.org/video" not in ov["body"]
    np_.check_docs(b.docs)


def test_pages_to_chunks_prefers_page_boundaries():
    # 目的: チャンクはページの境界を優先する（小さなページはまとめ、1 ページが大きいときだけ行で割る）。
    chunks, body = ocw.pages_to_chunks(["a" * 1000, "b" * 1000, "c" * 1000, "d " * 3000], "f.pdf", limit=2400)
    assert [(c["locator"]["page_start"], c["locator"]["page_end"]) for c in chunks][:2] == [(1, 2), (3, 3)]
    assert all(c["locator"]["page_start"] == c["locator"]["page_end"] == 4 for c in chunks[2:]) and len(chunks) >= 4
    assert body.count("[p.") == 4


def test_clean_text_symbol_font_and_ligatures():
    assert ocw.clean_text("w x  0 ﬁnd\x00  ok") == "w (x = 0) find ok"


# --- 流す・dry-run・policy ------------------------------------------------------

def test_dry_run_sends_nothing_and_push_is_idempotent(tmp_path, noesis):
    # 目的: --dry-run は通信しない。実際の送りは同じ入力なら 2 回目は全部 unchanged（中身に時刻・乱数が無い）。通信は文書の POST だけ（概念への言及は付けない）。
    root = make_copy(tmp_path)
    r = ocw.push(root, dry_run=True, extract=fake_extract)
    assert r["dry_run"] is True and r["docs"] == 2 and r["by_shard"] == {"engineering": 2} and noesis.calls == []
    a = ocw.push(root, extract=fake_extract)
    b = ocw.push(root, extract=fake_extract, full=True)
    assert a["documents"]["created"] == 2 and b["documents"]["unchanged"] == 2 and b["documents"]["created"] == 0
    assert set(noesis.calls) == {"/knowledge/documents"}


def test_policy_is_public_local_only_and_a_wrong_decision_sends_nothing(tmp_path, noesis, monkeypatch):
    # 目的: policy は区分 public・ai_use local_only・本文保存可。判定シートの答えが違えば 1 件も送らず止まる（守る側）。
    pol = np_.noncommercial_policy("x")
    assert pol["ai_use"] == "local_only" and pol["store_fulltext"] is True and pol["decision"]["sensitivity"] == "public"
    assert pol["decision"]["cloud_llm"] == "no" and pol["decision"]["noesis_sync"] == "public" and pol["decision"]["export"] is False
    b = ocw.build_course("demo-course", 1, make_copy(tmp_path), extract=fake_extract)
    assert all(d.payload["policy"]["ai_use"] == "local_only" for d in b.docs)
    noesis.calls.clear()
    real = policy_sheet.decide
    monkeypatch.setattr(policy_sheet, "decide", lambda f: real(policy_sheet.Facts(kind="idea")))
    with pytest.raises(np_.PushError):
        ocw.push(make_copy(tmp_path / "x"), extract=fake_extract)
    assert noesis.calls == [] and noesis.docs == {}


def test_cli_plan_and_unknown_course(tmp_path, monkeypatch, capsys):
    # 目的: plan は送らずに数える。写しにない講座の指定は終了コード 2。
    monkeypatch.setattr(ocw, "OCW_ROOT", make_copy(tmp_path))
    monkeypatch.setattr(ocw, "extract_pdf_pages", fake_extract)
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("通信してはいけない")))
    assert ocw_cli.main(["plan", "--full"]) == 0       # --full は目録も読まない（通信しない）
    out = capsys.readouterr().out
    assert "demo-course" in out and "文字なし  1" in out
    assert ocw_cli.main(["plan", "--full", "--course", "nope"]) == 2


# --- クラウドへ出ない確かめ -------------------------------------------------------

def _hit(ai_use: str) -> dict:
    return {"shard": "engineering", "snippet": "secret lecture text", "doc": {"id": 7, "title": "T", "ident": "ocw:tudelft/c/a.pdf", "kind": "lecture", "sensitivity": "public",
                                                                              "ai_use": ai_use, "abstract": "abs"}}


def test_local_only_docs_never_reach_cloud_facing_search_paths(monkeypatch):
    # 目的: Noesis から返る public・local_only の講義の文書が、横断検索（federated.fetch_noesis）・串刺し検索（unified_search）・開発の文脈（dev_context）が使う
    # Noesis の文書の候補（noesis_tools.doc_rows）にも、道具の読み（noesis_tools._read_doc）にも出ない（クラウドの LLM へ本文・抜粋を渡さない）。AI 利用可の同じ形の文書は出る（試験が空振りでない確認）。
    from app.knowledge import federated
    monkeypatch.setattr(noesis_tools, "_hub", lambda method, path, **kw: {"hits": [_hit("local_only")], "doc": _hit("local_only")["doc"]})
    rows, withheld = noesis_tools.doc_rows("lecture", 10)
    assert rows == [] and withheld == 1
    assert federated.fetch_doc_candidates("lecture") == []
    assert noesis_tools._read_doc("engineering", 7, "concise", 0.0).get("is_error")
    monkeypatch.setattr(noesis_tools, "_hub", lambda method, path, **kw: {"hits": [_hit("allowed")], "doc": _hit("allowed")["doc"]})
    assert len(noesis_tools.doc_rows("lecture", 10)[0]) == 1


def test_local_only_lectures_reach_only_the_home_consumers(monkeypatch):
    # 目的: 公開の分野の ai_use=local_only の講義は、画面（human）と手元の LLM の道（local）の検索には出て、クラウド（cloud・既定）には出ない。
    #       prohibited は人の画面だけ（2026-12-20 の決まり）、区分が public でない文書は誰にも出ない。串刺し検索の Noesis の答えの使い回し（late）の鍵は consumer ごとに分かれる。
    # 根拠: documents.allowed_for と同じ consumer の決まり・2026-12-12 利用者「OCW は家の中だけで使い、クラウドの LLM へ出さない」・
    #       2026-12-13 利用者「講座は推奨から順に全部入れて」（入れた講座を家の中の道で引けるように）。
    from app.knowledge import federated
    monkeypatch.setattr(noesis_tools, "_hub", lambda method, path, **kw: {"hits": [_hit("local_only")]})
    for consumer in ("human", "local"):
        rows, withheld = noesis_tools.doc_rows("lecture", 10, consumer=consumer)
        assert len(rows) == 1 and withheld == 0 and rows[0]["ai_use"] == "local_only"
        assert len(federated.fetch_doc_candidates("lecture", consumer=consumer)) == 1
    assert noesis_tools.doc_rows("lecture", 10, consumer="cloud")[0] == []
    assert federated.fetch_doc_candidates("lecture") == []
    for d, seen_by in (({"sensitivity": "public", "ai_use": "prohibited"}, ["human"]), ({"sensitivity": "confidential", "ai_use": "local_only"}, [])):
        assert [c for c in ("human", "local", "cloud") if noesis_tools.doc_visible(d, c)] == seen_by


def test_unified_search_passes_the_consumer_to_noesis_and_keys_the_late_cache_by_it(monkeypatch):
    # 目的: 串刺し検索が Noesis へ consumer をそのまま渡し、遅れて届いた答えの使い回しを consumer ごとに分ける（画面で引いた家の中だけの行を、クラウドの consumer へ使い回さない）。
    # 根拠: 上と同じ。late の鍵に consumer が無いと、同じ問いの 2 回目に cloud が human の行を受け取る。
    import asyncio

    from app.knowledge import federated
    from app.knowledge import unified_search as U
    seen = []

    def fake(question, *, limit=40, kinds=None, consumer="cloud"):
        seen.append(consumer)
        return []
    monkeypatch.setattr(federated, "fetch_noesis", fake)
    monkeypatch.setattr(federated, "enabled", lambda: True)
    U._noesis_late.clear()
    for consumer in ("human", "cloud"):
        asyncio.run(U.search(U.Params(q="誘導機の等価回路", rerank=False, translate=False, consumer=consumer), use_cache=False))
    assert seen == ["human", "cloud"]


# --- MIT OCW（--source mit）-------------------------------------------------------

def make_mit_copy(tmp_path: Path) -> Path:
    """MIT の形の小さな写し: meta.json・site/data.json・site/pages/*/data.json・site/resources/<名前>/data.json・site/static_resources/<hash>_<名前>.pdf。"""
    def course(slug, title, depts, year, *, license_cc=True, pdfs=()):
        c = tmp_path / "courses" / slug
        site = c / "site"
        (site / "static_resources").mkdir(parents=True)
        (site / "pages" / "syllabus").mkdir(parents=True)
        (c / "meta.json").write_text(json.dumps({"slug": slug, "title": title, "url": f"https://ocw.example/courses/{slug}/", "numbers": ["6.002"], "departments": depts,
                                                 "topics": ["Energy"], "year": year, "license": "CC BY-NC-SA 4.0 (MIT OpenCourseWare)", "license_cc": license_cc,
                                                 "instructors": ["Prof. Someone"]}), encoding="utf-8")
        (site / "data.json").write_text(json.dumps({"course_description": 'Intro to circuits.{{< sup "®" >}}\n\nSecond paragraph.', "instructors": ["Prof. Someone"]}), encoding="utf-8")
        (site / "pages" / "syllabus" / "data.json").write_text(json.dumps({"title": "Syllabus", "content": "<h3>Grading</h3><p>Weekly sets.</p><script>bad()</script>", "draft": False}), encoding="utf-8")
        for name, title_, ftype, lic, body in pdfs:
            r = site / "resources" / name
            r.mkdir(parents=True)
            (r / "data.json").write_text(json.dumps({"title": title_, "file": f"/courses/{slug}/abc_{name}.pdf", "file_type": ftype, "license": lic,
                                                     "parent_title": "Lecture Notes", "learning_resource_types": ["Lecture Notes"]}), encoding="utf-8")
            (site / "static_resources" / f"abc_{name}.pdf").write_bytes(body)

    by = "https://creativecommons.org/licenses/by-nc-sa/4.0/"
    course("a-new", "Circuits", ["6"], 2020, pdfs=[("lec1", "Lecture 1", "application/pdf", by, b"%PDF one"), ("lec1_copy", "Lecture 1 again", "application/pdf", by, b"%PDF one"),
                                                   ("scan_2", "Scan", "application/pdf", by, b"%PDF scan"), ("notes", "Notes", "application/pdf", "https://creativecommons.org/publicdomain/zero/1.0/", b"%PDF n"),
                                                   ("vid", "Video", "video/mp4", by, b"x"), ("t", "3play pdf file", "application/pdf", by, b"%PDF 3play")])
    course("b-old", "Circuits Old", ["6"], 2010, pdfs=[("l", "Lecture", "application/pdf", by, b"%PDF two")])
    course("c-math", "Calculus", ["18"], 2022, pdfs=[("l", "Lecture", "application/pdf", by, b"%PDF three")])
    course("d-multi", "Cross", ["15", "2"], 2001, pdfs=[("l", "Lecture", "application/pdf", by, b"%PDF four")])
    course("e-other", "Business", ["15"], 2030, pdfs=[("l", "Lecture", "application/pdf", by, b"%PDF five")])
    course("f-nocc", "Third party", ["6"], 2024, license_cc=False, pdfs=[("l", "Lecture", "application/pdf", by, b"%PDF six")])
    return tmp_path


def mit_extract(path: str) -> dict:
    return {"pages": ["x"], "page_count": 1} if "scan" in Path(path).name else fake_extract(path)


def test_mit_ident_title_meta_and_no_person_names(tmp_path):
    # 目的: MIT の文書は ident ocw:mit/<slug>/<リソース名>.pdf・題「講座名（番号・年）— ファイルの題」・meta に source=mit-ocw と course（番号・学科・年）を持ち、人名を入れない。概要 1 文書（Hugo の記法・script は落ちる）。
    b = ocw.build_course("a-new", 1, make_mit_copy(tmp_path), extract=mit_extract, source="mit")
    pdf = next(d for d in b.docs if d.payload["title"].endswith("— Lecture 1")).payload
    assert pdf["ident"] == "ocw:mit/a-new/lec1.pdf" and pdf["title"] == "Circuits（6.002・2020） — Lecture 1" and pdf["source"] == "mit-ocw"
    assert pdf["meta"]["course"] == {"slug": "a-new", "title": "Circuits", "url": "https://ocw.example/courses/a-new/", "numbers": ["6.002"], "departments": ["6"], "year": 2020}
    assert pdf["meta"]["license"] == "CC BY-NC-SA 4.0" and pdf["meta"]["source"] == "mit-ocw" and pdf["meta"]["pages"] == 5
    assert "Someone" not in json.dumps(pdf["meta"]) and "instructors" not in pdf["meta"]
    ov = next(d for d in b.docs if d.payload["meta"]["role"] == "overview").payload
    assert ov["ident"] == "ocw:mit/a-new/_course" and "Weekly sets." in ov["body"] and "Second paragraph." in ov["body"] and "bad()" not in ov["body"] and "{{" not in ov["body"]
    assert all(d.payload["policy"]["ai_use"] == "local_only" for d in b.docs)
    np_.check_docs(b.docs)


def test_mit_dedup_no_text_and_excluded_files(tmp_path):
    # 目的: 中身が同じ PDF は講座の中で 1 つ（重複を数える）・文字なしは送らず数える・動画・書き起こし（3play）・CC に読めないライセンス（CC0 など）は送らず数える。
    b = ocw.build_course("a-new", 1, make_mit_copy(tmp_path), extract=mit_extract, source="mit")
    s = b.stats
    assert (s["pdf_docs"], s["duplicates"], s["no_text"], s["no_license"], s["non_pdf"], s["overview"]) == (1, 1, 1, 1, 2, 1)
    assert "lec1_copy.pdf" not in " ".join(d.ident for d in b.docs) and s["no_text_files"] == ["scan_2.pdf"]


def test_mit_course_without_cc_is_skipped_and_counted(tmp_path):
    # 目的: license_cc が偽の講座は 1 文書も作らず、skipped で数える（plan・push の報告に出る）。
    root = make_mit_copy(tmp_path)
    b = ocw.build_course("f-nocc", 1, root, extract=mit_extract, source="mit")
    assert b.docs == [] and b.stats["skipped"] == 1
    rep = ocw.plan(root, extract=mit_extract, source="mit")
    assert rep["total"]["skipped"] == 1 and rep["total"]["courses"] == 6


def test_mit_order_by_department_then_newest_year(tmp_path):
    # 目的: 学科で段を決める（6・2・16・10・22＝第 1・18・8・3・1・12・20＝第 2・他＝第 3。複数の学科は一番上の段）。段の中は年の新しい順。
    root = make_mit_copy(tmp_path)
    order, rep = ocw.order_for("mit", root)
    assert order == [(1, "f-nocc"), (1, "a-new"), (1, "b-old"), (1, "d-multi"), (2, "c-math"), (3, "e-other")] and rep == {"missing": [], "extra": []}
    import yaml
    data = yaml.safe_load(ocw.ORDER_YAML.read_text(encoding="utf-8"))["mit_tiers"]
    assert data[1] == ["6", "2", "16", "10", "22"] and data[2] == ["18", "8", "3", "1", "12", "20"]
    assert [s for t, s in ocw.select(order, from_tier=2)] == ["c-math", "e-other"]


def test_mit_dry_run_sends_nothing_and_cli_source(tmp_path, noesis, monkeypatch, capsys):
    # 目的: --source mit の dry-run は通信しない・送らない講座を報告に出す。実際の送りは冪等。既定の出どころは tudelft のまま。
    root = make_mit_copy(tmp_path)
    r = ocw.push(root, dry_run=True, extract=mit_extract, source="mit")
    assert r["dry_run"] is True and r["skipped_courses"] == 1 and r["docs"] > 0 and noesis.calls == [] and noesis.reads
    a = ocw.push(root, extract=mit_extract, source="mit")
    b = ocw.push(root, extract=mit_extract, source="mit")
    assert a["documents"]["created"] == a["docs"] and b["documents"]["unchanged"] == b["docs"] and set(noesis.calls) == {"/knowledge/documents"}
    assert all(i.startswith("ocw:mit/") for i in noesis.docs)
    monkeypatch.setattr(ocw, "MIT_ROOT", root)
    monkeypatch.setattr(ocw, "extract_pdf_pages", mit_extract)
    noesis.calls.clear()
    assert ocw_cli.main(["push", "--source", "mit", "--dry-run", "--course", "a-new"]) == 0 and noesis.calls == []
    assert ocw_cli.main(["plan", "--source", "mit", "--course", "nope"]) == 2
    capsys.readouterr()
    assert ocw_cli.main(["plan", "--source", "mit", "--course", "a-new"]) == 0
    assert "重複  1" in capsys.readouterr().out


def test_cc_license_name():
    # 目的: MIT のファイルの license の URL を「CC BY-NC-SA 4.0」の名前にし、CC0・public domain・欠けは空（送らない側）にする。
    assert ocw.cc_license_name("https://creativecommons.org/licenses/by-nc-sa/4.0/") == "CC BY-NC-SA 4.0"
    assert ocw.cc_license_name("https://creativecommons.org/licenses/by/4.0/") == "CC BY 4.0"
    assert ocw.cc_license_name("https://creativecommons.org/publicdomain/zero/1.0/") == "" and ocw.cc_license_name(None) == ""


# --- --ocr（文字の取れない PDF を手元の VLM で読む）-----------------------------

def _ocr_opts(tmp_path, calls, **kw):
    async def ask(prompt, png, job=None, **_k):
        calls.append(png)
        return "Slide text $E=mc^2$ " + "word " * 25, "fake-vlm"

    async def render(path, n, dpi=110, **_k):
        return b"PNG%d" % n

    return ocw.OcrOptions(cache_dir=tmp_path / "cache", ask=ask, render=render, **kw)


def test_ocr_off_is_same_as_before_and_on_sends_ocr_body_with_meta(tmp_path):
    # 目的: --ocr 切では文字なしは数えて送らない（今と同じ）。入では手元の VLM（差し替え）で読んだ本文で送り、meta.ocr に印を付け、ident は変えない。
    root = make_copy(tmp_path)
    off = ocw.build_course("demo-course", 1, root, extract=fake_extract)
    calls: list = []
    assert off.stats["no_text"] == 1 and off.stats["ocr_docs"] == 0
    on = ocw.build_course("demo-course", 1, root, extract=fake_extract, ocr=_ocr_opts(tmp_path, calls))
    assert on.stats["no_text"] == 0 and on.stats["ocr_docs"] == 1 and on.stats["ocr_pages"] == 2 and len(calls) == 2
    scan = next(d for d in on.docs if d.payload["meta"].get("file") == "scan_1.pdf").payload
    assert scan["meta"]["ocr"] == {"model": "fake-vlm", "pages": 2} and "$E=mc^2$" in scan["body"]
    assert scan["ident"].startswith("ocw:tudelft/demo-course/scan_1.pdf")
    assert not any("ocr" in d.payload["meta"] for d in off.docs)
    np_.check_docs(on.docs)


def test_ocr_resumes_from_saved_pages_and_max_docs_stops(tmp_path):
    # 目的: 読んだページは手元に覚え、流し直しても VLM を呼び直さない。--ocr-max-docs は新しく VLM を使う PDF の数で止める（覚えた分は数えない）。
    root = make_copy(tmp_path)
    calls: list = []
    ocw.build_course("demo-course", 1, root, extract=fake_extract, ocr=_ocr_opts(tmp_path, calls))
    n = len(calls)
    again = ocw.build_course("demo-course", 1, root, extract=fake_extract, ocr=_ocr_opts(tmp_path, calls, max_docs=0))
    assert len(calls) == n and again.stats["ocr_docs"] == 1 and again.stats["no_text"] == 0     # 覚えたページだけで足りる
    calls2: list = []
    fresh = ocw.build_course("demo-course", 1, root, extract=fake_extract, ocr=_ocr_opts(tmp_path / "other", calls2, max_docs=0))
    assert calls2 == [] and fresh.stats["no_text"] == 1 and fresh.stats["ocr_docs"] == 0


def test_ocr_page_limit_and_vlm_unavailable(tmp_path):
    # 目的: ページの上限で読むのをやめ、VLM が使えない（答えが返らない）ときは文字なしのまま数えて、止まらない。
    root = make_copy(tmp_path)
    calls: list = []
    b = ocw.build_course("demo-course", 1, root, extract=lambda p: {"pages": [""] * 100, "page_count": 100} if "scan" in p else fake_extract(p),
                         ocr=_ocr_opts(tmp_path, calls, max_pages=1))
    assert len(calls) == 1 and b.stats["ocr_docs"] == 0 and b.stats["no_text"] == 1     # 1 ページでは足りない（200 字未満）
    o = _ocr_opts(tmp_path / "x", [])

    async def none(*a, **k):
        return None, ""
    o.ask = none
    b = ocw.build_course("demo-course", 1, root, extract=fake_extract, ocr=o)
    assert b.stats["no_text"] == 1 and b.stats["ocr_docs"] == 0 and any(d.payload["meta"]["role"] == "overview" for d in b.docs)


# --- 入っている文書は読み直さない（目録で飛ばす） ---------------------------------------

def _counting_extract():
    seen: list[str] = []

    def fn(path: str) -> dict:
        seen.append(Path(path).name)
        return fake_extract(path)
    return fn, seen


def test_known_documents_are_skipped_without_extracting_and_full_rereads(tmp_path, noesis):
    # 目的: Noesis の目録に ident がある PDF・概要は文字の取り出しも送りもしない（already に数える）。--full は今の動きで全部読み直す。
    # 根拠: 入っている分の読み直しだけで MIT 893 講座は数時間かかった。目録は meta_fp しか返さないので ident の有無で決める。
    root = make_copy(tmp_path)
    first = ocw.push(root, extract=fake_extract)
    assert first["already"] == 0 and first["documents"]["created"] == first["docs"] > 0
    fn, seen = _counting_extract()
    again = ocw.push(root, extract=fn)
    assert again["docs"] == 0 and again["already"] == first["docs"] and again["documents"]["unchanged"] == 0
    assert seen == ["scan_1.pdf", "broken.pdf"] and noesis.reads            # 入っていない（文字なし・壊れ）だけ取り出しに進む
    fn2, seen2 = _counting_extract()
    full = ocw.push(root, extract=fn2, full=True)
    assert full["already"] == 0 and full["documents"]["unchanged"] == first["docs"] and len(seen2) == 3
    # 一部だけ入っている目録（known を渡す）: 入っていない 1 件だけ送る
    one = next(i for i in noesis.docs if i.endswith("Lecture_1_intro.pdf") or "Lecture_1" in i)
    part = ocw.push(root, extract=fake_extract, known=set(noesis.docs) - {one})
    assert part["docs"] == 1 and part["already"] == first["docs"] - 1


def test_known_ignores_other_source_and_plan_reports_skipped(tmp_path, noesis, capsys):
    # 目的: 別の出どころ（mit）の ident では飛ばさない。plan に「飛ばした数」が出る。
    root = make_copy(tmp_path)
    ocw.push(root, extract=fake_extract)
    noesis.docs["ocw:mit/x/y.pdf"] = "{}"
    assert "ocw:mit/x/y.pdf" not in ocw.load_ingested("tudelft") and "ocw:mit/x/y.pdf" in ocw.load_ingested("mit")
    rep = ocw.plan(root, extract=fake_extract, known=ocw.load_ingested("tudelft"))
    assert rep["total"]["already"] == 2 and rep["total"]["docs"] == 0


def test_ocr_goes_only_to_documents_not_in_the_manifest(tmp_path, noesis):
    # 目的: --ocr で、目録に入っている文字ありの PDF は取り出さず、入っていない文字なしの PDF だけ取り出し→ OCR へ進む。
    root = make_copy(tmp_path)
    ocw.push(root, extract=fake_extract)                      # 文字なしは入らない
    fn, seen = _counting_extract()
    calls: list = []
    r = ocw.push(root, extract=fn, ocr=_ocr_opts(tmp_path, calls))
    assert seen == ["scan_1.pdf", "broken.pdf"] and r["ocr_docs"] == 1 and r["docs"] == 1 and len(calls) == 2


# --- --ocr-device cpu（GPU を使わない読み取り）---------------------------------

def test_cpu_ocr_never_calls_the_gpu_vlm_and_starts_and_stops_per_run(tmp_path, noesis, monkeypatch):
    # 目的: --ocr-device cpu は、回の初めに CPU の読み取りを起動し、終わりに（例外でも）止め、GPU の口（pdf_ingest.vlm_ask）を一度も呼ばないこと。
    # 根拠: 2026-12-14 利用者「GPU は別の評価で使う。CPU だけなら可」。
    import contextlib
    from app.knowledge import pdf_ingest
    from app.simbench import ocr_cpu

    gpu_calls: list = []

    async def gpu_ask(*a, **k):
        gpu_calls.append(1)
        return "gpu " * 50, "gpu-vlm"

    async def render(path, n, dpi=110, **_k):
        return b"PNG%d" % n

    events: list[str] = []
    cpu_calls: list = []

    class FakeServer:
        async def ask(self, prompt, png, job=None, **_k):
            cpu_calls.append(png)
            return "Slide text " + "word " * 25, ocr_cpu.MODEL_NAME

    @contextlib.contextmanager
    def fake_session():
        events.append("start")
        try:
            yield FakeServer()
        finally:
            events.append("stop")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", gpu_ask)
    monkeypatch.setattr(ocr_cpu, "session", fake_session)
    root = make_copy(tmp_path)
    opt = ocw.OcrOptions(cache_dir=tmp_path / "cache", render=render, device="cpu")
    r = ocw.push(root, extract=fake_extract, ocr=opt)
    assert events == ["start", "stop"] and gpu_calls == [] and len(cpu_calls) == 2 and r["ocr_docs"] == 1
    saved = json.loads(next((tmp_path / "cache").glob("*/p1.json")).read_text(encoding="utf-8"))
    assert saved["model"] == ocr_cpu.MODEL_NAME                       # GPU の結果（別の model 名）と区別できる
    events.clear()
    boom = ocw.OcrOptions(cache_dir=tmp_path / "c2", render=render, device="cpu")
    monkeypatch.setattr(ocw, "noesis_push", type("N", (), {"push": staticmethod(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))}))
    with pytest.raises(RuntimeError):
        ocw.push(root, extract=fake_extract, ocr=boom, full=True)
    assert events == ["start", "stop"]                                 # 例外でも止まる


def test_cpu_ocr_command_hides_gpu_and_fails_closed(tmp_path, monkeypatch):
    # 目的: 起動の引数と環境が GPU を見せない形で、モデル未取得・GPU の印では起動を失敗にして止め、止まった後の ask は (None, "") を返すこと。
    import asyncio
    from app.simbench import ocr_cpu

    cmd = ocr_cpu.build_command(tmp_path / "llama-server", tmp_path / "m.gguf", tmp_path / "p.gguf", 18999)
    assert cmd[:3] == ["nice", "-n", "10"] and cmd[cmd.index("--device") + 1] == "none" and cmd[cmd.index("-ngl") + 1] == "0"
    assert "--no-mmproj-offload" in cmd and cmd[cmd.index("--host") + 1] == "127.0.0.1"
    monkeypatch.setattr(ocr_cpu, "models_dir", lambda: tmp_path / "none")
    srv = ocr_cpu.CpuVlmServer()
    with pytest.raises(ocr_cpu.OcrCpuUnavailable):
        srv.start()
    assert asyncio.run(srv.ask("x", b"png")) == (None, "")


def test_cpu_ocr_cli_flag_reaches_options():
    # 目的: --ocr-device の既定は gpu（今のまま）で、cpu を指定したときだけ cpu になること。
    import argparse
    src = Path(ocw_cli.__file__).read_text(encoding="utf-8")
    assert 'default="gpu"' in src and "device=a.ocr_device" in src
    assert ocw.OcrOptions().device == "gpu"
