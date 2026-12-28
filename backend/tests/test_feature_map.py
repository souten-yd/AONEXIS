"""機能マップ（backend/app/feature_map.py）が、コードの実際と食い違わないこと。

目的: 新しい API・画面・ファイル・オプション機能を足したのに、どの機能の持ち物か書き忘れると落とす（同じ仕事をするものを
探せる地図を、古くしない）。2 つの機能が同じパスを持つ・同じ経路が 2 回登録される・古い分類が残る、も落とす。
根拠: 2026-11-29 利用者「機能マップのようなものがあれば開発が効率的にならないか」。route_verify と同じ作り。
"""
from dataclasses import replace

import app.feature_map as fm

FIX = "backend/app/feature_map.py の FEATURES に足して ./deck.sh feature-map で docs/FEATURE-MAP.md を作り直してください"


def _bad(data):
    return [f"{p['check']} {p['target']}: {p['detail']}" for p in fm.failures(data)]


def test_the_real_repo_has_no_unassigned_or_conflicting_items():
    # 目的: どの API・画面・ファイル・オプション機能も、ちょうど 1 つの機能に属する
    data = fm.build()
    assert _bad(data) == [], FIX
    assert data["stats"]["features"] == len(fm.FEATURES)


def test_feature_map_doc_matches_the_code():
    # 目的: docs/FEATURE-MAP.md は生成物。コードと食い違ったら作り直させる
    assert fm.DOC.read_text(encoding="utf-8") == fm.render(), "docs/FEATURE-MAP.md が古い。./deck.sh feature-map で作り直してください"


def test_more_specific_pattern_wins_and_equal_ones_conflict(monkeypatch):
    # 目的: ファイルの持ち主は「最も具体的な指定」。同じ具体さの 2 機能は衝突として検知する
    a = fm.Feature("a", "A", "dev", "", code=("backend/app/x/**",))
    b = fm.Feature("b", "B", "dev", "", code=("backend/app/x/y_*.py",))
    c = fm.Feature("c", "C", "dev", "", code=("backend/app/x/y_*.py",))
    monkeypatch.setattr(fm, "FEATURES", (a, b))
    assert [f.id for f in fm.owners("backend/app/x/y_1.py")] == ["b"]
    assert [f.id for f in fm.owners("backend/app/x/z.py")] == ["a"]
    monkeypatch.setattr(fm, "FEATURES", (a, b, c))
    assert {f.id for f in fm.owners("backend/app/x/y_1.py")} == {"b", "c"}


def test_api_longest_prefix_wins_and_same_prefix_is_ambiguous(monkeypatch):
    # 目的: API の持ち主は長い前方一致。同じ長さで 2 機能が持てば「同じパスを持つ」として落とす
    a = fm.Feature("a", "A", "dev", "", api=("/models",))
    b = fm.Feature("b", "B", "dev", "", api=("/models/cloud",))
    monkeypatch.setattr(fm, "FEATURES", (a, b))
    assert [f.id for f in fm.api_owners("/models/cloud/x")] == ["b"]
    assert [f.id for f in fm.api_owners("/models/llama")] == ["a"]
    assert fm.api_owners("/modelsx") == []
    monkeypatch.setattr(fm, "FEATURES", (a, replace(b, api=("/models",))))
    rows = [{"method": "GET", "path": "/models/a", "file": "backend/app/x.py", "count": 1}]
    assert any(p["check"] == "api_ambiguous" for p in fm.build(api=rows)["problems"])


def test_unassigned_and_duplicate_api_are_reported():
    # 目的: 属さない API・2 回登録された経路を検知する
    rows = [{"method": "GET", "path": "/zzz-unknown/a", "file": "backend/app/x.py", "count": 1},
            {"method": "GET", "path": "/news/items", "file": "backend/app/news/router.py", "count": 2}]
    checks = {(p["check"], p["target"]) for p in fm.build(api=rows)["problems"]}
    assert ("api_unassigned", "GET /zzz-unknown/a") in checks
    assert ("api_duplicate", "GET /news/items") in checks


def test_stale_known_gap_and_stale_patterns_fail(monkeypatch):
    # 目的: 直ったのに残った既知の例外・何にも当たらない分類の指定は不合格（route_verify.KNOWN_GAPS と同じ）
    monkeypatch.setattr(fm, "KNOWN_GAPS", {("x", "api_unassigned"): fm.Gap("理由", "課題")})
    checks = {(p["check"], p["target"]) for p in fm.failures(fm.build())}
    assert ("api_unassigned", "x") in checks
    ghost = fm.Feature("ghost", "G", "dev", "", api=("/no-such",), code=("backend/app/no_such/**",), docs=("no-such.md",), addons=("no-such",))
    monkeypatch.setattr(fm, "KNOWN_GAPS", {})
    monkeypatch.setattr(fm, "FEATURES", fm.FEATURES + (ghost,))
    got = {p["check"] for p in fm.failures(fm.build())}
    assert {"stale_api", "stale_code", "stale_docs", "stale_addons"} <= got


def test_a_known_gap_does_not_fail_when_it_still_applies(monkeypatch):
    rows = [{"method": "GET", "path": "/zzz-unknown/a", "file": "backend/app/x.py", "count": 1}]
    monkeypatch.setattr(fm, "collect_api", lambda: rows)
    monkeypatch.setattr(fm, "KNOWN_GAPS", {("GET /zzz-unknown/a", "api_unassigned"): fm.Gap("理由", "課題")})
    data = fm.build()
    assert not [p for p in fm.failures(data) if p["target"] == "GET /zzz-unknown/a"]
    assert any(p["known"] for p in data["problems"])


def test_private_addon_on_the_owners_pc_is_not_a_drift(monkeypatch):
    # 目的: 持ち主の PC にだけ現れる非公開の拡張機能で「ずれ」にしない。公開の拡張機能の書き忘れは、今までどおり見つける
    from app.features import registry

    monkeypatch.setitem(registry.FEATURES, "example-private", {"private_repo": "owner/example-private"})
    monkeypatch.setitem(registry.FEATURES, "example-public", {"kind": "npm"})
    assert "example-private" not in fm.collect_registry()
    assert "example-public" in fm.collect_registry()


def test_every_group_is_known_and_features_are_unique():
    assert {f.group for f in fm.FEATURES} <= set(fm.GROUPS)
    ids = [f.id for f in fm.FEATURES]
    assert len(ids) == len(set(ids))


def test_screens_come_from_the_route_table_with_navigation_names():
    # 目的: 画面は App.tsx の route 表から作る（手で並べない）。ナビゲーションの名前・まとまりを添える
    screens = {s["path"]: s for s in fm.collect_screens()}
    assert screens["/news"]["group"] == "info" and screens["/news"]["file"].endswith("pages/News.tsx")
    assert "/" in screens and "/route-map" in screens


def test_feature_map_api_requires_admin_and_matches_the_data(admin_client):
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).get("/api/v1/feature-map").status_code in (401, 403)
    response = admin_client.get("/api/v1/feature-map")
    assert response.status_code == 200, response.text
    data = response.json()
    assert [f["id"] for f in data["features"]] == [f.id for f in fm.FEATURES]
    assert data["stats"]["features"] == len(fm.FEATURES)
    assert {g["id"] for g in data["groups"]} == set(fm.GROUPS)
    assert data["unassigned"]["api"] == [] and data["unassigned"]["screens"] == []
