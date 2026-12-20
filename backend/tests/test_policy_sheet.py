"""判定シート（knowledge/policy_sheet.py）の試験。

目的: (1) 置き換えの前後で同じ判定になること（今の intake.admit・protected_for・documents.allowed_for・
pdf_tables.vlm_permitted と、シートの決定が全組み合わせで一致）。(2) 守る資料が VLM・クラウド・Noesis・書き出しへ出ないこと。
(3) どの行にも当たらないものは全部不可。(4) 判定を自前で書く所が増えないこと（許す所の目録は ALLOWED_LEGACY。減らす一方）。
根拠: 2026-12-02 利用者「判定は 1 部品の判定シート。全ての資料がその判定を通る」。
"""
from __future__ import annotations

import itertools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.knowledge import documents, intake, policy_sheet as ps, standards_license as sl, store

# paper・book は昔の intake に無かった種類（読み取りハーネス 2026-12-02）。判定は表の行（c-paper-*・c-book）で、入口との一致は test_reader_harness の
# test_paper_and_book_intake_defaults_match_the_policy_sheet が見る。
NON_STD_KINDS = [k for k in intake.KIND_RULES if k not in ("standard", "paper", "book", "idea", "case")]      # idea / case は下の試験（入口の既定 ai_use が判定シートと同じ）


def _old(kind, shard, csens, req_sens, req_ai, allow_public, public):
    ref = SimpleNamespace(sensitivity=csens, shard=shard)
    if public:
        req_sens, allow_public = "public", True
    level, kept = intake._decide_sensitivity(ref, kind, req_sens, allow_public)
    ai = req_ai or "allowed"
    return level, ai, intake.protected_for(shard, level, ai), kept


def test_same_decision_as_intake_for_non_standards():
    n = 0
    for kind, shard, csens, rs, ra, ap, pub in itertools.product(
            NON_STD_KINDS, ("general", "patents", "news"), store.SENSITIVITY, (None, *store.SENSITIVITY),
            (None, *store.AI_USE), (False, True), (False, True)):
        level, ai, prot, kept = _old(kind, shard, csens, rs, ra, ap, pub)
        d = ps.decide(ps.Facts(kind=kind, shard=shard, collection_sensitivity=csens, requested_sensitivity=rs,
                               requested_ai_use=ra, allow_public=ap, declared_public=pub))
        assert (d.sensitivity, d.ai_use, d.protected, d.sensitivity_kept) == (level, ai, prot, kept), (kind, shard, csens, rs, ra, ap, pub, d.reasons)
        # 後の段の判定も今と同じ
        adm = intake.Admission(collection="c", shard=shard, store_fulltext=True, ai_use=ai)
        assert d.embed == adm.embed_allowed
        assert d.local_llm == documents.allowed_for({"ai_use": ai}, "local")
        doc = {"ai_use": ai, "sensitivity": level, "shard": shard, "collection": "c", "policy": {"protected": prot, "sensitivity": level, "ai_use": ai}}
        assert (d.cloud_llm == "yes") == documents.allowed_for(doc, "cloud"), (kind, shard, level, ai, prot)
        assert (d.cloud_llm in ("yes", "bound")) == documents.allowed_for(doc, "cloud", bound=["c"])
        assert d.local_vlm == (ai == "local_only" or (not prot and ai == "allowed"))      # local_only は手元の VLM だけ（2026-12-04）
        assert d.noesis_query == (not prot)
        n += 1
    assert n > 1000


LICENSES = [sl.LicenseRecord(designation=des, instrument=ins, distribution=dist, reviewer="r", reviewed_on="2026-12-02",
                              permission_ref="p", storage=st, ai_use=ai)
            for des, ins, dist, st, ai in (
                ("JIS C 61000-4-2:2012", "purchase", "", None, None), ("ISO 9001:2015", "purchase", "", None, None),
                ("ASTM D1", "purchase", "", None, None), ("AC 25.1309-1B", "us_gov_public", "", None, None),
                ("MIL-STD-461G", "us_gov_public", "A", None, None), ("MIL-STD-461G", "us_gov_public", "B", None, None),
                ("AC 25.1309-1B", "free_view", "", None, None), ("IEC 61000", "organisation_contract", "", "shared_server", "local_only"),
                ("X", "unknown", "", None, None), ("法令", "public_law", "", None, None), ("IEC 61000", "purchase", "", None, None))]


@pytest.mark.parametrize("lic", LICENSES, ids=lambda x: f"{x.designation}-{x.instrument}-{x.distribution}")
def test_same_decision_as_intake_for_standards(lic):
    decided = sl.evaluate(lic)
    store_fulltext = decided.storage == "shared_server"
    us_public = decided.instrument == "us_gov_public" and decided.ai_use == "allowed" and store_fulltext
    level = "public" if us_public else "confidential"
    prot = intake.protected_for("standards", level, decided.ai_use) and not us_public
    d = ps.decide(ps.Facts(kind="standard", shard="standards", collection_sensitivity="confidential", license=lic))
    assert (d.sensitivity, d.ai_use, d.protected, d.store_fulltext, d.us_gov_open) == (level, decided.ai_use, prot, store_fulltext, us_public)
    assert d.embed == bool(store_fulltext and decided.ai_use in ("local_only", "allowed"))
    # 規格の初期値（2026-12-20 利用者「規格の初期設定を適切に」）: 公開の規格（米国政府の著作物）は公開＝クラウド・書き出しも可、ほかは出ない
    assert d.cloud_llm == ("yes" if us_public else "no") and d.export == us_public
    assert d.noesis_sync == ("public" if us_public else "no") and d.noesis_query == us_public
    assert d.local_vlm == (us_public or (decided.ai_use == "local_only" and store_fulltext))


def test_protected_never_leaves():
    """守る資料は VLM・クラウド・Noesis・書き出しへ出ない（シート経由）。"""
    cases = [ps.Facts(kind=k, shard=s, requested_ai_use=a) for k in ("idea", "case", "book", "paper", "document", "patent_literature")
             for s in ("general", "patents") for a in (None, "local_only", "prohibited")]
    cases.append(ps.Facts(kind="standard", shard="standards", license=sl.LicenseRecord("ISO 9001", "purchase")))
    seen = 0
    for f in cases:
        d = ps.decide(f)
        if not d.protected:
            continue
        seen += 1
        assert (d.cloud_llm, d.noesis_sync, d.noesis_query) == ("no", "no", False), (f, d.reasons)
        assert d.local_vlm == (d.ai_use == "local_only" and d.store_fulltext), (f, d.reasons)      # 守る資料も local_only なら手元の VLM だけ・prohibited は渡さない
        if d.shard in ("standards",) or (d.shard == "patents" and d.sensitivity != "public"):
            assert d.export is False
    assert seen > 10
    for kind in ("idea", "case", "book"):
        d = ps.decide(ps.Facts(kind=kind, declared_public=False))
        assert d.protected and d.sensitivity == "confidential" and d.local_llm and d.ai_use == "local_only"


def test_kinds_new_and_default_deny():
    assert ps.decide(ps.Facts(kind="news", shard="news")).sensitivity == "public"
    assert ps.decide(ps.Facts(kind="paper", open_license=True)).noesis_sync == "public"
    assert ps.decide(ps.Facts(kind="paper")).protected
    with pytest.raises(ValueError):
        ps.decide(ps.Facts(kind="nope"))
    # 知らない分野は全部不可（既定は守る側）
    d = ps.legacy({"shard": "weird", "sensitivity": "public", "ai_use": "allowed"})
    assert d.protected and d.cloud_llm == "no" and not d.export and not d.noesis_query
    assert ps.collection_protected("weird", "public")
    for shard, sens in itertools.product(("general", "patents", "standards", "news"), store.SENSITIVITY):
        assert ps.collection_protected(shard, sens) == intake.protected_for(shard, sens, "allowed")


def test_read_matches_effective_policy_for_legacy_docs():
    from app.knowledge import protection
    for shard, sens, ai in itertools.product(("general", "patents", "standards", "news", ""), store.SENSITIVITY, store.AI_USE):
        doc = {"shard": shard, "sensitivity": sens, "ai_use": ai}
        assert ps.read(doc)["protected"] == intake.effective_policy(doc)["protected"]
        if shard in ("general", "patents", "news"):
            assert ps.read(doc)["protected"] == protection.is_protected_doc(doc)


def test_every_row_has_reason_and_basis():
    for r in ps.rows():
        assert r["why"] and r["basis"] and r["id"]
    ids = [r["id"] for r in ps.rows()]
    assert len(ids) == len(set(ids))


# 判定を自前で書いている所の目録（移行待ち）。policy_sheet に畳み終えたら消す。増やしてはいけない。
ALLOWED_LEGACY = {
    "knowledge/intake.py", "knowledge/protection.py", "knowledge/documents.py", "knowledge/pdf_tables.py",
    "knowledge/federated.py", "knowledge/access_gate.py", "knowledge/noesis_migrate.py", "knowledge/standards_license.py", "knowledge/policy_sheet.py",
}
_JUDGE = re.compile(r"protected_for\(|\bis_protected_doc\(|\bis_public_us_gov_standard\(|\bis_protected_collection\(|"
                    r"sensitivity\s*(?:==|!=)\s*[\"']public|ai_use\s*(?:==|!=|in|not in)\s*[\"'(]|"
                    r"(?:\[[\"']ai_use[\"']\]|get\([\"']ai_use[\"']\))\s*(?:==|!=)")


def test_no_new_self_made_judgement_outside_the_sheet():
    app_dir = Path(store.__file__).resolve().parents[1]
    found = set()
    for path in app_dir.rglob("*.py"):
        rel = path.relative_to(app_dir).as_posix()
        if rel.startswith(("devdata/", "route_map")):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            code = line.split("#", 1)[0]
            if _JUDGE.search(code) and not code.lstrip().startswith(('"', "'")):
                found.add(rel)
                break
    new = sorted(found - ALLOWED_LEGACY - set(OUTSIDE_KNOWN))
    assert new == [], f"判定を自前で書かない。policy_sheet に行を足して Decision を読む: {new}"


# 旧い判定の関数（protection.is_protected_doc など）を呼んでいる移行待ちの所（現状を固定。置き換えで Decision を読む形にして減らす）
OUTSIDE_KNOWN: list[str] = [
    "knowledge/analysis.py", "knowledge/context.py", "knowledge/essence.py", "knowledge/noesis_tools.py",
    "knowledge/patent_meta.py", "knowledge/patent_tools.py", "knowledge/public_standards.py", "knowledge/rebuild.py",
    "knowledge/router.py", "knowledge/store.py", "models_mgmt/content_guard.py", "workflows/chat_router.py", "workflows/nodes.py",
]


def test_public_for_noesis_is_true_only_for_public_ai_allowed_sources():
    """目的: Noesis の公開の分野へ送ってよいかを、決定の読み方を自前で書かずに Decision.public_for_noesis で読む（simbench の送り込みが使う）。
    根拠: 2026-12-12、simbench/noesis_push.py が ai_use・sensitivity を自前で比べていて、判定の畳み込みの検査に止められた。守る資料は必ず偽。"""
    assert ps.decide(ps.Facts(kind="public_source", shard="general")).public_for_noesis() is True
    for k in ("idea", "case"):
        assert ps.decide(ps.Facts(kind=k)).public_for_noesis() is False
    assert ps.decide(ps.Facts(kind="standard", shard="standards", license=sl.LicenseRecord("ISO 9001", "purchase"))).public_for_noesis() is False


def test_noncommercial_open_is_public_but_local_only_and_never_cloud():
    """目的: 非営利に限って再利用できる公開資料（CC BY-NC-SA の公開講座など。noncommercial_open）は、区分 public・ai_use local_only・本文を持つ・Noesis の公開の分野へ可、
    ただしクラウドの LLM・書き出しへは出さない。Decision.public_local_only_for_noesis がそれを答え、public_for_noesis（AI 利用可の公開資料）は偽のまま。
    根拠: 2026-12-12 利用者「MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない」・2026-12-13「講座は推奨から順に全部入れて」。"""
    d = ps.decide(ps.Facts(kind="public_source", shard="general", noncommercial_open=True))
    assert (d.sensitivity, d.ai_use, d.store_fulltext, d.noesis_sync, d.cloud_llm, d.export) == ("public", "local_only", True, "public", "no", False)
    assert d.local_llm and d.embed and d.public_local_only_for_noesis() is True
    assert d.public_for_noesis() is False
    assert "c-noncommercial-open" in d.reasons and "access_gate:noncommercial-open" in d.reasons
    # 既存の public_source（AI 利用可の公開資料）は変わらない・事実が無ければ local_only の枠は開かない
    plain = ps.decide(ps.Facts(kind="public_source", shard="general"))
    assert plain.public_for_noesis() is True and plain.public_local_only_for_noesis() is False
    # 守る資料（案件・本・規格）は、事実を付けても公開の枠へ出ない
    for k in ("idea", "case", "book"):
        assert ps.decide(ps.Facts(kind=k, noncommercial_open=True)).public_local_only_for_noesis() is False


def test_idea_and_case_intake_defaults_match_the_policy_sheet():
    """目的: 入口（intake）が種類 idea / case を受けるようになった（2026-12-20・自分の案件とアイデアの印）。区分・ai_use・守る資料かは判定シートと同じ。"""
    for kind in ("idea", "case"):
        d = ps.decide(ps.Facts(kind=kind, shard="patents"))
        assert (d.sensitivity, d.ai_use, d.protected) == ("confidential", intake.KIND_AI_USE_DEFAULT[kind], True)
