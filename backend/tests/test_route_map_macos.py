"""Mac のルートマップ（backend/app/route_map_macos.py）が、地図・コード・証拠の記録と食い違わないこと。

目的: 線を足したのに Mac での形を書き忘れる・置き換えの持ち主が消える・通っていない線を「通る」と出す、を止める。
根拠: 2026-12-23 利用者「MAC 用のルートマップも作って適切な動作を評価確認して」。
対象: app/route_map_macos.py・app/route_verify.check_macos・app/route_map_api.build・docs/ROUTE-MAP-MACOS.md。
"""
import dataclasses

from app import route_map, route_map_api, route_map_macos as macos, route_verify

FIX = "backend/app/route_map_macos.py を直して ./deck.sh route-map で作り直してください"


def test_every_route_is_classified_for_macos(monkeypatch):
    """目的: 地図の全部の線に Mac での形があり、1 本でも欠けたら気づける。
    根拠: 「書いていなければ同じ」だと、足した線を Mac で見ていないことに気づけない。
    対象: LINES・validate。評価: 今は問題なし。1 本を抜く・地図に無い id を足すと、その id が問題に出る。"""
    assert macos.validate() == []
    lines = dict(macos.LINES)
    lines["ghost"] = lines.pop("ui-browser")
    monkeypatch.setattr(macos, "LINES", lines)
    problems = "\n".join(macos.validate())
    assert "ui-browser" in problems and "ghost" in problems


def test_verify_covers_macos_and_catches_a_lost_marker(monkeypatch):
    """目的: 置き換えの持ち主のファイル・目印が消えたら、route-verify が不合格にする。
    根拠: 置き換えの説明だけが残り、実装が別の場所へ移ると、地図が嘘になる。
    対象: check_macos。評価: 今は既知のもの以外に不合格が無い。目印を実在しない文字にすると、その線が不合格になる。"""
    known = set(route_verify.KNOWN_GAPS)
    assert [f for f in route_verify.check_macos() if not f.ok and (f.target, f.check) not in known] == []
    monkeypatch.setitem(macos.LINES, "llm-local-llama", dataclasses.replace(macos.LINES["llm-local-llama"], marker="無い目印"))
    assert ("llm-local-llama", "macos:owner") in {(f.target, f.check) for f in route_verify.check_macos() if not f.ok}


def test_evidence_never_claims_more_than_was_seen():
    """目的: 通っていない線を「通る」と出さない。
    根拠: 証拠の段階は、実際に動かした・試験が通った・読んだだけ・通らない の 4 つで、上の段は機械が見たときだけ名乗れる。
    対象: file:backend/app/route_map_macos.py
    評価: 記録が無ければ「読んだだけ」。試験が 1 件でも落ちる・全部飛ばされた・一部しか流していないなら「試験が通った」にしない。
    断ることだけを見た線は段階を上げない。動かして落ちた線は、試験が通っていても「通らない」。"""
    line = macos.Line("same", tests=("test_a", "test_b"))
    good = {"passed": 3, "failed": [], "skipped": 0, "date": "2026-12-23"}

    def level(routes=None, **tests):
        return macos.evidence("x", line, {"routes": {"x": routes} if routes else {}, "tests": tests})["level"]

    assert level() == "read"
    assert level(test_a=good, test_b=good) == "tested"
    assert level(test_a=good) == "read"
    assert level(test_a=good, test_b={**good, "failed": ["t"]}) == "read"
    assert level(test_a=good, test_b={**good, "passed": 0, "skipped": 3}) == "read"
    guarded = {"level": "", "how": "", "problems": [], "guards": [{"ok": True, "how": "断った"}], "date": "2026-12-23"}
    assert level(guarded) == "read"
    assert level({**guarded, "level": "failed", "how": "落ちた"}, test_a=good, test_b=good) == "failed"


def test_api_gives_macos_beside_the_unchanged_linux_map():
    """目的: 画面が Linux と Mac を切り替えられ、Linux の地図の形は変わらない。
    根拠: 既存の画面・試験が routes の本数と形を頼りにしている。
    対象: route_map_api.build。評価: routes は地図の線だけ。macos.lines は全部の線（Mac だけの線を含む）を持つ。"""
    data = route_map_api.build()
    assert [r["id"] for r in data["routes"]] == [r.id for r in route_map.ROUTES]
    only = {r["id"] for r in data["macos"]["only"]}
    assert only and set(data["macos"]["lines"]) == {r.id for r in route_map.ROUTES} | only
    assert data["os"] in ("linux", "macos", "unknown")


def test_macos_document_matches_the_data():
    """目的: docs/ROUTE-MAP-MACOS.md が、データと証拠の記録のとおりである。
    根拠: 手で直した文書・作り直し忘れの文書は、動かない線を動くと読ませる。
    対象: render と文書。評価: 一字一句同じ。利用者の家のフォルダの名前が入っていない（公開のリポジトリ）。"""
    text = macos.DOC.read_text(encoding="utf-8")
    assert text == macos.render(), f"docs/ROUTE-MAP-MACOS.md が古い。{FIX}"
    assert "/Users/" not in text and "/Users/" not in (macos.EVIDENCE.read_text(encoding="utf-8") if macos.EVIDENCE.exists() else "")
