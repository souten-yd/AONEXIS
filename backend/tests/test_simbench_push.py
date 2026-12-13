"""ベンチマークと参照の実装の索引を Noesis（第二の脳）へ送る道（app/simbench/noesis_push・bench_push・refs）の試験。

目的: S2（docs/PLAN-sim-knowledge.md §6）の送り込みが、(1) 送る文書の形（ident・meta・copy_class・read_only の注記）を守り、(2) 何度送っても同じで、
(3) 判定シート（公開・AI 利用可）を通らなければ送らず、(4) 選ぶ表（refs.yaml）が写しに実在する箇所だけを指し、(5) 概念への結びが辞書の同名の概念へ寄ることを確かめる。
根拠: 第二の脳は 1 つの検索と概念の網で引く（別の置き場を作らない）。read_only（GPL など）の区分が文書から落ちると、開発の道具が GPL のコードをアプリへ写す事故になる。
外へ出ない: hub_link.call・ready を偽物に差し替える（実際の Noesis へは送らない）。写しが無い環境では実在の検査だけ飛ばす。
"""
from __future__ import annotations

import copy
import json

import pytest

from app.knowledge import policy_sheet
from app.news import hub_link
from app.simbench import bench_push, catalog, cli, noesis_push as np_, refs, refs_cli

HAVE_REFS = (refs.SIM_REFS_ROOT / "MANIFEST.csv").is_file()
needs_refs = pytest.mark.skipif(not HAVE_REFS, reason="参照の実装の写し（/data2tb/archives/sim-refs）が無い環境では飛ばす")


class FakeNoesis:
    """Noesis の POST /knowledge/documents・POST /atlas/mentions・GET /atlas/concepts/lookup の最小の模擬（同じ中身なら unchanged・同じ言及は 1 行）。"""

    def __init__(self, known: dict[str, int] | None = None, fail_idents: set[str] | None = None) -> None:
        self.docs: dict[tuple[str, str], str] = {}
        self.mentions: dict[tuple, dict] = {}
        self.known = known or {}      # 概念の辞書にある名前 → 概念の id
        self.fail = fail_idents or set()
        self.calls: list[tuple[str, str]] = []
        self.next_id = 1000

    def call(self, method, path, *, json_body=None, params=None, **_kw):
        self.calls.append((method, path))
        if path == "/knowledge/documents":
            if json_body["ident"] in self.fail:
                raise hub_link.HubError("入口が断りました", 422)
            key = (json_body["shard"], json_body["ident"])
            blob = json.dumps(json_body, sort_keys=True, ensure_ascii=False)
            if key in self.docs:
                same = self.docs[key] == blob
                self.docs[key] = blob
                return {"unchanged": same, "created": False}
            self.docs[key] = blob
            return {"unchanged": False, "created": True}
        if path == "/atlas/concepts/lookup":
            n = params["name"]
            return {"matches": [{"id": self.known[n], "name": n, "via": "title"}] if n in self.known else []}
        if path == "/atlas/mentions":
            created = updated = 0
            for m in json_body["mentions"]:
                if (json_body["shard"], m["doc_ident"]) not in self.docs:
                    continue
                k = (json_body["shard"], m["doc_ident"], m["chunk_ord"], m.get("entity_id") or m["concept"], m["role"])
                if k in self.mentions:
                    updated += 1
                else:
                    created += 1
                self.mentions[k] = m
            return {"created": created, "updated": updated, "rejected": []}
        raise AssertionError(path)


@pytest.fixture
def noesis(monkeypatch):
    fake = FakeNoesis()
    monkeypatch.setattr(hub_link, "call", fake.call)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    return fake


# --- ベンチマークの文書 ----------------------------------------------------

def test_benchmark_documents_have_expected_shape():
    # 目的: 1 問 = 1 文書。分野 engineering・種類 benchmark・ident simbench:<id>・meta に構造化した中身と状態と概念の札（日英）・本文に基準値と出典。
    docs = bench_push.documents()
    assert len(docs) == len(catalog.load_all()) == 15
    by_id = {b.id: b for b in catalog.load_all()}
    for d in docs:
        p = d.payload
        bid = p["ident"].removeprefix("simbench:")
        b = by_id[bid]
        assert (p["shard"], p["kind"]) == ("engineering", "benchmark") and p["ident"] == f"simbench:{b.id}"
        assert p["meta"]["status"] == b.status and p["meta"]["simbench"]["id"] == b.id
        assert p["meta"]["concepts"] == {"ja": b.concepts.ja, "en": b.concepts.en}
        assert d.concepts == list(dict.fromkeys(zip(b.concepts.ja, b.concepts.en)))      # ja[i] と en[i] が同じ概念の組
        assert p["meta"]["simbench"]["quantities"][0]["name"] == b.quantities[0].name
        assert len(json.dumps(p["meta"], ensure_ascii=False)) <= 8000      # Noesis の meta の上限
        assert all(len(c["text"]) <= 8000 and c["text"].strip() for c in p["chunks"])
        assert b.title in p["body"] and all(src.url in p["body"] for src in b.sources) and b.license_note.strip() in p["body"]
        assert all(n in p["chunks"][0]["text"] for n in b.concepts.ja + b.concepts.en)      # 概念への言及は先頭のチャンク（chunk_ord 0）へ結ぶので、札がそこに載っている
        assert p["body"].splitlines()[0].startswith("ベンチマーク:") and b.status in p["body"]
    dfg = next(d for d in docs if d.ident == "simbench:fluid-dfg-cylinder-2d1").payload
    for token in ("5.57953523384", "0.010618948146", "0.11752016697", "許容 相対 1%", "featflow.de"):
        assert token in dfg["body"]
    assert dfg["meta"]["status"] == "verified" and dfg["meta"]["simbench"]["quantities"][0]["reference"] == 5.57953523384
    ref = next(d for d in docs if d.ident == "simbench:motor-sensorless-error").payload
    assert ref["meta"]["status"] == "reference" and "合否に使わない" in ref["body"]


def test_benchmark_policy_is_public_ai_allowed_via_policy_sheet():
    # 目的: 送る policy は判定シートの答え（公開・AI 利用可・Noesis へ送ってよい）で、Noesis の入口が読む形（ai_use・store_fulltext・basis）を持つ。
    for d in bench_push.documents():
        pol = d.payload["policy"]
        assert pol["ai_use"] == "allowed" and pol["store_fulltext"] is True and pol["basis"]
        assert pol["decision"]["sensitivity"] == "public" and pol["decision"]["noesis_sync"] == "public" and pol["decision"]["protected"] is False
        assert pol["decision"]["sheet"] == policy_sheet.SHEET_VERSION and "sensitivity" not in pol      # 区分は入口（Noesis）が分野から決める


def test_documents_are_deterministic():
    # 目的: 何度作っても同じ中身（時刻・乱数を入れない）。同じ中身なら Noesis は unchanged にする。
    assert [d.payload for d in bench_push.documents()] == [d.payload for d in bench_push.documents()]


# --- 参照の実装の表 --------------------------------------------------------

def test_refs_table_shape_and_counts():
    # 目的: 選ぶ表の形・件数（repo ごと 3〜10 箇所・合計 100 文書程度まで）・ident の重複なし・Noesis の入口に通る ident・主要な箇所を含む。
    table = refs.load_table()
    per_repo = {r: len(v["items"]) for r, v in table["repos"].items()}
    assert len(per_repo) == 17 and all(3 <= n <= 10 for n in per_repo.values()), per_repo
    rows = refs.items(table)
    assert 90 <= len(rows) <= 110
    idents = [refs.ident_of(r, it) for r, _s, it in rows]
    assert len(idents) == len(set(idents))
    for r, spec, it in rows:
        assert all(it.get(k) for k in ("path", "title", "why")) and it["concepts"]["ja"] and it["concepts"]["en"], (r, it.get("path"))
        assert spec["domain"] in ("fluid", "em", "motor") and spec["dir"] == r.replace("/", "__")
        assert np_.IDENT_RE.match(refs.ident_of(r, it)) and "@" not in refs.ident_of(r, it) and "github.com" not in refs.ident_of(r, it).lower()      # Noesis の kg.normalize_ident に別の形と読まれない
        rng = it.get("lines")
        assert rng is None or (len(rng) == 2 and 1 <= rng[0] <= rng[1])
    must = ["vedderb/bldc:motor/foc_math.c", "simplefoc/Arduino-FOC:src/BLDCMotor.cpp", "upb-lea/gym-electric-motor:src/gym_electric_motor/physical_systems/electric_motors/permanent_magnet_synchronous_motor.py",
            "NGSolve/TEAM-problems:TEAM-7/team7TPhiT0_withMS.py", "mfem/mfem:examples/ex3.cpp", "kinnala/scikit-fem:docs/examples/ex33.py", "barbagroup/CFDPython:lessons/14_Step_11.ipynb",
            "lettucecfd/lettuce:lettuce/ext/_collision/bgk_collision.py", "OpenFOAM/OpenFOAM-dev:applications/legacy/incompressible/icoFoam/icoFoam.C"]
    joined = "\n".join(idents)
    for want in must:
        assert f"simref:{want}" in joined, want


@needs_refs
def test_refs_table_paths_exist_in_archive_and_cover_manifest():
    # 目的: 表のパスが写しに実在し、MANIFEST の全 repo（17）を覆う。表と写しのずれ（パスの打ち間違い・写しの差し替え）を送る前に落とす。
    table, manifest = refs.load_table(), refs.load_manifest()
    assert set(table["repos"]) == set(manifest) and len(manifest) == 17
    for r, spec, it in refs.items(table):
        assert (refs.SIM_REFS_ROOT / spec["dir"] / it["path"]).is_file(), (r, it["path"])


@needs_refs
def test_ref_documents_carry_license_class_and_read_only_note():
    # 目的: 全文書が repo・コミット・パス・ライセンス（SPDX）・copy_class・concepts を meta に持ち、read_only は本文の先頭と meta の両方に「読んで学ぶだけ」を持つ。copyable には付けない。
    manifest = refs.load_manifest()
    docs = refs.documents()
    assert len(docs) == len(refs.items(refs.load_table()))
    classes = {"copyable": 0, "read_only": 0}
    for d in docs:
        p, m = d.payload, d.payload["meta"]
        assert (p["shard"], p["kind"]) == ("software", "code_ref") and p["ident"].startswith("simref:" + m["repo"] + ":" + m["path"])
        row = manifest[m["repo"]]
        assert m["commit"] == row["commit"] and m["license"] == row["license"] and m["copy_class"] == row["copy_class"] and m["license_spdx"]
        assert m["read_only"] is (m["copy_class"] == "read_only") and m["concepts"]["ja"] and m["concepts"]["en"] and m["why"]
        assert p["policy"]["decision"]["copy_class"] == m["copy_class"]
        assert len(json.dumps(m, ensure_ascii=False)) <= 8000 and all(0 < len(c["text"]) <= 8000 for c in p["chunks"]) and len(p["body"]) < 60000
        head = p["body"].splitlines()[0]
        if m["read_only"]:
            assert head == f"【{refs.READ_ONLY_NOTE}】" and p["abstract"].startswith("【読んで学ぶだけ。アプリへ写さない")
        else:
            assert refs.READ_ONLY_NOTE not in p["body"] and refs.READ_ONLY_NOTE not in p["abstract"]
        classes[m["copy_class"]] += 1
    assert classes["read_only"] >= 20 and classes["copyable"] >= 40      # VESC・OpenFOAM・Elmer・Meep・openEMS が read_only
    vesc = next(d for d in docs if d.ident == "simref:vedderb/bldc:motor/foc_math.c#L35-243").payload
    assert vesc["meta"]["lines"] == [35, 243] and "foc_observer_update" in vesc["body"] and vesc["meta"]["license_spdx"] == ["GPL-3.0-or-later"]
    gem = next(d for d in docs if d.ident.endswith("permanent_magnet_synchronous_motor.py")).payload
    assert gem["meta"]["copy_class"] == "copyable" and gem["meta"]["license_spdx"] == ["MIT"] and "l_d" in gem["body"]
    cfd = next(d for d in docs if d.ident.endswith("14_Step_11.ipynb")).payload
    assert cfd["meta"]["license_spdx"] == ["CC-BY-3.0", "BSD-3-Clause"] and '"output_type"' not in cfd["body"] and "image/png" not in cfd["body"]      # ノートブックの出力・画像は送らない


def test_read_only_note_is_written_for_a_read_only_repo_with_a_fake_archive(tmp_path):
    # 目的: 写しが無い環境でも、read_only の注記の規則を人工の写しで確かめる。
    root = tmp_path / "arch"
    (root / "o__r").mkdir(parents=True)
    (root / "o__r" / "a.c").write_text("int main(){return 0;}\n" * 3, encoding="utf-8")
    manifest = {"o/r": {"repo": "o/r", "copy_class": "read_only", "license": "GPL-3.0", "commit": "a" * 40, "date": "2026-12-12"}}
    spec = {"dir": "o__r", "domain": "motor", "concepts": {"ja": ["観測器"], "en": ["observer"]}}
    item = {"path": "a.c", "title": "t", "why": "w", "concepts": {"ja": ["観測器", "PLL"], "en": ["observer", "PLL"]}}
    d = refs.document("o/r", spec, item, manifest, root)
    assert d.payload["body"].startswith("【読んで学ぶだけ。アプリへ写さない（GPL の義務が生じる）】") and d.payload["meta"]["read_only"] is True
    assert d.concepts == [("観測器", "observer"), ("PLL", "PLL")]      # 日英の組・重複を除く（順序は表のとおり）
    with pytest.raises(np_.PushError):      # 日英の長さが違うと対がずれるので送る前に止める
        refs.document("o/r", spec, {**item, "concepts": {"ja": ["a", "b"], "en": ["a"]}}, manifest, root)
    manifest["o/r"]["copy_class"] = "copyable"
    assert refs.READ_ONLY_NOTE not in refs.document("o/r", spec, item, manifest, root).payload["body"]
    manifest["o/r"]["copy_class"] = "weird"
    with pytest.raises(np_.PushError):
        refs.document("o/r", spec, item, manifest, root)
    with pytest.raises(np_.PushError):      # 行の範囲が写しの長さを超える
        refs.document("o/r", spec, {**item, "lines": [1, 99]}, {"o/r": {**manifest["o/r"], "copy_class": "copyable"}}, root)


def test_notebook_text_drops_outputs_and_chunking_keeps_line_numbers():
    # 目的: ノートブックは説明とコードのセルだけ（出力・画像は捨てる）。チャンクの行番号は原文の行に合う。
    nb = json.dumps({"cells": [{"cell_type": "markdown", "source": ["# 題\n", "説明"]}, {"cell_type": "code", "source": "x = 1", "outputs": [{"data": {"image/png": "AAAA"}}]}]})
    t = refs.notebook_text(nb)
    assert "x = 1" in t and "# 題" in t and "AAAA" not in t
    parts = np_.chunk_lines("\n".join(f"line{i}" for i in range(1, 21)), limit=30, first_line=100)
    assert parts[0][1] == 100 and parts[-1][2] == 119 and all(a <= b for _t, a, b in parts)
    assert "".join(t for t, _a, _b in parts).count("line") == 20


# --- 送る・冪等・判定シート -------------------------------------------------

def test_push_twice_is_idempotent_and_links_concepts(noesis):
    # 目的: 同じものを 2 回送っても、2 回目は全部 unchanged・言及は増えない（更新だけ）。送る順は文書 → 概念への結び。
    docs = bench_push.documents()
    first = np_.push(docs)
    assert first["documents"]["created"] == 15 and first["documents"]["unchanged"] == 0 and first["concepts"]["mentions"] == sum(len(d.concepts) for d in docs)
    n_mentions = len(noesis.mentions)
    second = np_.push(bench_push.documents())
    assert second["documents"] == {"created": 0, "updated": 0, "unchanged": 15, "failed": []}
    assert second["concepts"]["created"] == 0 and second["concepts"]["updated"] == first["concepts"]["mentions"] and len(noesis.mentions) == n_mentions
    paths = [p for _m, p in noesis.calls if p != "/atlas/concepts/lookup"]
    assert paths.index("/atlas/mentions") > max(i for i, p in enumerate(paths[:15]) if p == "/knowledge/documents")      # 結びは文書のあと


def test_changed_document_is_updated_not_duplicated(noesis):
    # 目的: 同じ ident で中身が変われば更新（新しい文書は増えない）。
    docs = bench_push.documents(bench_id="fluid-poiseuille-couette")
    np_.push(docs, link=False)
    changed = copy.deepcopy(docs)
    changed[0].payload["abstract"] += "（改）"
    r = np_.push(changed, link=False)
    assert r["documents"] == {"created": 0, "updated": 1, "unchanged": 0, "failed": []} and len(noesis.docs) == 1


@needs_refs
def test_refs_push_twice_is_idempotent(noesis):
    # 目的: 参照の実装の索引も同じ（101 文書規模・何度送っても同じ）。mentions は 400 行ずつに分けて送る。
    docs = refs.documents()
    a = np_.push(docs)
    assert a["documents"]["created"] == len(docs) and a["documents"]["failed"] == []
    posts = [c for c in noesis.calls if c == ("POST", "/atlas/mentions")]
    assert len(posts) == -(-a["concepts"]["mentions"] // np_.MENTIONS_PER_POST)
    b = np_.push(refs.documents())
    assert b["documents"]["unchanged"] == len(docs) and b["documents"]["created"] == 0 and b["concepts"]["created"] == 0


def test_policy_sheet_gate_stops_everything(monkeypatch, noesis):
    # 目的: 判定シートが公開・AI 利用可と答えなければ、1 件も送らない（守る側へ倒れる）。シートの表を変えても、ここで止まる。
    real = policy_sheet.decide

    def deny(facts):
        d = real(facts)
        return type(d)(**{**d.__dict__, "noesis_sync": "no"})
    monkeypatch.setattr(policy_sheet, "decide", deny)
    with pytest.raises(np_.PushError):
        bench_push.documents()
    assert noesis.calls == []


def test_dry_run_sends_nothing_and_unlinked_noesis_is_refused(monkeypatch):
    # 目的: dry-run は通信しない。つながっていない Noesis へは送らない（終了コード 2）。
    def boom(*a, **k):
        raise AssertionError("通信してはいけない")
    monkeypatch.setattr(hub_link, "call", boom)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: False)
    r = np_.push(bench_push.documents(), dry_run=True)
    assert r["docs"] == 15 and r["dry_run"] is True and r["concept_pairs"] > 50
    with pytest.raises(np_.PushError):
        np_.push(bench_push.documents())
    assert cli.main(["push", "--dry-run"]) == 0
    assert cli.main(["push"]) == 2
    assert refs_cli.main(["push"]) == 2


def test_first_document_failure_stops_but_later_failures_are_reported(monkeypatch):
    # 目的: 分野が無い・鍵が足りないなど最初から通らないときは止める。途中の 1 件だけの失敗は数えて続ける。
    docs = bench_push.documents()
    fake = FakeNoesis(fail_idents={docs[0].ident})
    monkeypatch.setattr(hub_link, "call", fake.call)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    with pytest.raises(np_.PushError):
        np_.push(docs)
    fake2 = FakeNoesis(fail_idents={docs[3].ident})
    monkeypatch.setattr(hub_link, "call", fake2.call)
    r = np_.push(docs)
    assert [f["ident"] for f in r["documents"]["failed"]] == [docs[3].ident] and r["documents"]["created"] == 14


def test_concept_pairs_become_one_mention_with_name_ja_and_alias_en():
    # 目的: 日英の札は 1 つの組（ja[i]・en[i]）で 1 行の言及になる（名前＝ja・aliases＝en）。同じ綴り（PMSM）は別名なし。片方が空なら残りの名前だけ。長さが違えば止める。
    #       根拠: 日英を別の名前で結ぶと、辞書に無い言葉は別の概念に割れて網が割れる（Noesis の aliases が 1 つの概念にそろえる）。
    doc = bench_push.documents(bench_id="motor-pmsm-dq-steady")[0]
    rows = np_.mention_rows(doc, {})
    assert len(rows) == len(doc.concepts) == len(set(doc.concepts))
    by_name = {r["concept"]: r for r in rows}
    ja, en = next((j, e) for j, e in doc.concepts if j != e)
    assert by_name[ja]["aliases"] == [en] and "entity_id" not in by_name[ja]
    assert all("aliases" not in r for r in rows if r["concept"] in {j for j, e in doc.concepts if j == e})
    d2 = np_.Doc({"shard": "engineering", "ident": "simbench:x"}, [("", "only english"), ("日本語だけ", "")])
    assert [(r["concept"], r.get("aliases")) for r in np_.mention_rows(d2, {})] == [("only english", None), ("日本語だけ", None)]
    with pytest.raises(np_.PushError):
        np_.concept_pairs((["a", "b"], ["a"]))
    with pytest.raises(ValueError):      # ベンチマークの YAML も同じ（ja と en は同じ長さ）
        catalog.Concepts(ja=["a", "b"], en=["a"])


def test_concepts_resolve_to_dictionary_entities_by_ja_or_en_name(monkeypatch):
    # 目的: 概念の辞書（Wikipedia 由来）に ja か en のどちらかの名前があれば、その概念の id（日の題 → 英の題 → 別名の順）へ結ぶ。無ければ名前＋別名だけで送る（Noesis が 1 つにそろえる）。
    #       辞書の照会が落ちても送りは止めない。自前の札を /atlas/concepts/bulk（辞書の口）へ入れない。
    fake = FakeNoesis(known={"抗力係数": 77, "pressure difference": 55})
    monkeypatch.setattr(hub_link, "call", fake.call)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    docs = bench_push.documents(bench_id="fluid-dfg-cylinder-2d1")
    r = np_.push(docs)
    rows = {m["concept"]: m for m in fake.mentions.values()}
    assert rows["抗力係数"]["entity_id"] == 77 and rows["抗力係数"]["aliases"] == ["drag coefficient"]
    assert rows["圧力差"]["entity_id"] == 55 and rows["圧力差"]["aliases"] == ["pressure difference"]      # 英語の名前だけ辞書にあった
    assert "entity_id" not in rows["揚力係数"] and rows["揚力係数"]["aliases"] == ["lift coefficient"]
    assert r["concepts"]["matched_title"] == 2 and r["concepts"]["pairs"] == len(docs[0].concepts) and r["concepts"]["unmatched"] == len(docs[0].concepts) - 2 and r["concepts"]["rejected"] == []
    assert all(m["role"] == "mention" and m["chunk_ord"] == 0 and m["basis"] == "tag" and m["quote"] == "" for m in rows.values())      # 引用は付けない（概念の札の定義へ混ぜない）
    assert not any(p.startswith("/atlas/concepts/bulk") for _m, p in fake.calls)

    def flaky(method, path, **kw):
        if path == "/atlas/concepts/lookup":
            raise hub_link.HubError("無い", 404)
        return fake.call(method, path, **kw)
    monkeypatch.setattr(hub_link, "call", flaky)
    assert np_.push(docs)["concepts"]["lookup_failed"] == len(np_.names_of(docs))
    assert np_.push(docs, lookup=False)["concepts"]["unmatched"] == len(docs[0].concepts)


def test_check_docs_rejects_bad_ident_and_duplicates():
    # 目的: Noesis の入口に通らない形（ident・チャンクなし）を、送る前に全件の検査で止める。
    d = bench_push.documents(bench_id="em-team7")[0]
    bad = copy.deepcopy(d)
    bad.payload["ident"] = "Bad Ident"
    with pytest.raises(np_.PushError):
        np_.check_docs([bad])
    with pytest.raises(np_.PushError):
        np_.check_docs([d, d])
    empty = copy.deepcopy(d)
    empty.payload["chunks"] = []
    with pytest.raises(np_.PushError):
        np_.check_docs([empty])


def test_post_document_retries_only_transient_failures(monkeypatch):
    # 目的: 文書を送るとき、つながらない（status 0）・ハブの 5xx だけを間を置いてやり直し、4xx（形・鍵・分野）はすぐに上げる。やり直しは 3 回まで。
    # 根拠: 2026-12-13 MIT OCW の取り込み（数時間）が、QNAP の Noesis の一瞬の無応答（ReadError）で 2 回止まった。同じ ident なのでやり直しても増えない。
    from app.news import hub_link
    from app.simbench import noesis_push as np_
    calls, waits = [], []

    def flaky(method, path, **kw):
        calls.append(path)
        if len(calls) < 3:
            raise hub_link.HubError("ハブにつながりません", 0)
        return {"created": True}
    monkeypatch.setattr(hub_link, "call", flaky)
    assert np_._post_document({"ident": "x"}, sleep=waits.append) == {"created": True} and len(calls) == 3 and waits == [5.0, 20.0]

    calls.clear(); waits.clear()
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: (_ for _ in ()).throw(hub_link.HubError("形が違います", 422)))
    with pytest.raises(hub_link.HubError):
        np_._post_document({"ident": "x"}, sleep=waits.append)
    assert waits == []

    monkeypatch.setattr(hub_link, "call", lambda *a, **k: (_ for _ in ()).throw(hub_link.HubError("ハブにつながりません", 0)))
    with pytest.raises(hub_link.HubError):
        np_._post_document({"ident": "x"}, sleep=waits.append)
    assert waits == [5.0, 20.0, 60.0]
