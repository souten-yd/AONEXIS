"""製品名 AONEXIS（旧 Ubuntu Control Deck）。

目的: 人の目に触れる名前は AONEXIS になり、識別子は旧名のまま残ること。
根拠: 2026-12-21 利用者「Ubuntu ControlDeck 改めて、AONEXIS とする。Linux も Mac 側も変更し、Readme やリポジトリ名称も変更して」。
対象: 画面の題名・PWA の名前・設定の既定値、本番の自動更新の取得元と Release の名前、画面と API の合言葉。
評価: 識別子を変えると、旧名のまま動いている本番（推論 PC）の自動更新・常駐・画面の送信が壊れる。名前と識別子を別々に確かめる。
"""
from __future__ import annotations

import json

from app.config import REPO_ROOT, Config
from app.maintenance import self_update

FRONT = REPO_ROOT / "frontend"


def test_people_see_the_new_name():
    assert Config().ui.app_name == "AONEXIS"
    assert "<title>AONEXIS</title>" in (FRONT / "index.html").read_text(encoding="utf-8")
    manifest = json.loads((FRONT / "public" / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == manifest["short_name"] == "AONEXIS"
    assert "AONEXIS" in (REPO_ROOT / "README.md").read_text(encoding="utf-8").splitlines()[2]


def test_old_default_names_in_existing_settings_read_as_the_new_name():
    """推論 PC と Mac の config.yaml には、見本から写した旧名が書いてある。そのままだとログイン画面に旧名が残る。"""
    from app.config import UIConfig

    for old in ("Ubuntu Control Deck", "Control Deck", "ControlDeck"):
        assert UIConfig(app_name=old).app_name == "AONEXIS"
    assert UIConfig(app_name="うちのサーバ").app_name == "うちのサーバ"


def test_updates_reach_both_the_renamed_and_the_old_repository():
    """本番の取得元は旧名のまま（GitHub が転送する）。新しい名前へ直しても更新を断らない。"""
    for repo in ("AONEXIS", "ControlDeck"):
        assert f"https://github.com/souten-yd/{repo}.git" in self_update._ORIGINS
        assert f"git@github.com:souten-yd/{repo}.git" in self_update._ORIGINS
    assert "https://github.com/souten-yd/AONEXIS-fork.git" not in self_update._ORIGINS


def test_identifiers_keep_the_old_name():
    """Release のタグ・画面から API への合言葉は、本番の旧い版と話が通じるよう変えない。"""
    source = (REPO_ROOT / "backend" / "app" / "maintenance" / "self_update.py").read_text(encoding="utf-8")
    assert "ControlDeck_v" in source
    main = (REPO_ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert '"ControlDeck"' in main and "x-requested-with" in main
