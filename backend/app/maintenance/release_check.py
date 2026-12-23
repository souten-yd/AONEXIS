"""Release の前の関門 `./deck.sh release-check`: 新しい版のコードで、更新の確認が本物の GitHub に対して成り立つかを読むだけで試す。

    ./deck.sh release-check

目的と根拠: 2026-11-29、v0.223 で更新の確認そのものが壊れた（`egress.pinned_stream_sync` が応答を先に閉じ、本物の GitHub では
StreamClosed）。試験は読み込み済みの応答の模擬だったので見逃し、本番は自分で次の版を見つけられなかった。模擬では見えない
「本物の通信の形」を、Release を出す前に確かめる。
- 確かめるもの: 本体の更新の確認（最新の正式 Release とタグのコミットの解決）、Add-on（trusted-catalog の release-bundle）の
  Release の情報と対象の成果物の選択、Strata・Maya-S・Radiance・Sly-Radiance の最新版の確認。
- 何もダウンロード・適用しない（メタデータの取得だけ）。通信は各機能の既存の関数（egress の関所を通る）を呼ぶだけで、新しい出口は作らない。
- 本体は `self_update.status()` の通信の部分（`_remote_release`）を呼ぶ。`status()` 自体は本番の checkout の状態（main・未コミット無し）
  を要求し、作業場所（worktree）では必ず断られるため。
- 1 つでも失敗したら終了コード 1（Release しない）。判定と呼び分けは関数で、本物の通信は命令の実行時だけ。
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

Probe = tuple[str, Callable[[], str]]


def _self_update() -> str:
    from app.maintenance import self_update

    tag, sha = self_update._remote_release()
    return f"最新の正式 Release {tag}（{sha[:8]}）"


def _addon(feature_id: str, spec: dict[str, Any]) -> Callable[[], str]:
    def probe() -> str:
        from app.features import release_bundle

        metadata = release_bundle._metadata(spec)
        # 公開確認は design-release-bundle-features.md の配布対象を全 OS から検査する。
        # 実際の導入は従来通り _select_release が実行機の構成を使う。
        version, artifact, _checksum = release_bundle._select_for_target(spec, metadata, ("linux", "x86_64"))
        release_bundle._signed_assets(spec, metadata, artifact["name"])
        return f"{version}（配布対象の成果物 {artifact['name']}）"
    return probe


def _strata() -> str:
    from app.models_mgmt import strata

    state = strata._release_status()    # 失敗は例外にせず error に入れて返す作り
    if state.get("error") or not state.get("latest_tag"):
        raise RuntimeError(state.get("error") or "最新のタグが空です")
    return f"最新 {state['latest_tag']}"


def _maya_s() -> str:
    from app.models_mgmt import maya_s

    return f"最新 {maya_s._latest_release()}"


def _radiance() -> str:
    from app.models_mgmt import radiance

    return f"最新 {radiance._latest_tag()}"


def _sly_radiance() -> str:
    from app.models_mgmt import sly_radiance

    return f"最新 {sly_radiance._latest_tag()}"


def addon_specs() -> dict[str, dict[str, Any]]:
    """Release の情報を GitHub から取る Add-on（trusted-catalog.json の release-bundle）。"""
    from app.features import registry

    return {fid: spec for fid, spec in registry._release_catalog().items()
            if spec.get("kind") == "release-bundle" and spec.get("release_metadata_url")}


def probes() -> list[Probe]:
    found: list[Probe] = [("本体の更新の確認", _self_update)]
    found += [(f"Add-on {fid} の Release", _addon(fid, spec)) for fid, spec in sorted(addon_specs().items())]
    found += [("Strata の更新の確認", _strata), ("Maya-S の更新の確認", _maya_s),
              ("Radiance の更新の確認", _radiance), ("Sly-Radiance の更新の確認", _sly_radiance)]
    return found


def run(items: list[Probe]) -> tuple[str, bool]:
    """各確認を呼び、1 件ずつ日本語で出す。例外は握りつぶさず「不合格」に型名つきで書く（本文・秘密は出さない）。"""
    lines: list[str] = []
    failed = 0
    from app.web_collector import github_api

    for name, probe in items:
        try:
            with github_api.always_revalidate():    # 使い回しを使わず本物の通信の形を試す（ETag の再確認は通る）
                lines.append(f"[合格] {name}: {probe()}")
        except Exception as exc:    # noqa: BLE001 - どの失敗も不合格として並べる
            failed += 1
            cause = f" <- {type(exc.__cause__).__name__}" if exc.__cause__ else ""
            limited = github_api.note(exc)
            lines.append(f"[不合格] {name}: {type(exc).__name__}: {exc}{cause}" + (f"\n    原因: {limited}（Release の不具合ではない。戻ってからやり直す）" if limited else ""))
    lines.append("")
    lines.append(f"不合格（{failed} 件。Release しない）" if failed else "合格")
    return "\n".join(lines), not failed


def main(argv: list[str]) -> int:
    if argv:
        print("使い方: ./deck.sh release-check（引数なし。読むだけで何もダウンロード・適用しない）", file=sys.stderr)
        return 2
    text, passed = run(probes())
    print(text)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
