"""Release の前の関門 `./deck.sh release-check`（app.maintenance.release_check）の呼び分けと判定。

目的と根拠: 2026-11-29、v0.223 で更新の確認そのものが壊れたのに、試験は読み込み済みの応答の模擬で見逃した。本物の GitHub への
読むだけの通信は命令の実行時だけで、ここでは「どの既存の関数を呼ぶか」「1 つでも失敗したら不合格か」「何もダウンロードしないか」を
模擬で確かめる。
"""
import pytest

from app.maintenance import release_check as rc


def test_probes_cover_self_update_every_addon_and_every_runtime():
    names = [name for name, _ in rc.probes()]
    assert names[0] == "本体の更新の確認"
    assert {"Add-on media-forge の Release", "Add-on sonic-forge の Release"} <= set(names)
    assert {"Strata の更新の確認", "Maya-S の更新の確認", "Radiance の更新の確認", "Sly-Radiance の更新の確認"} <= set(names)


def test_probes_call_the_existing_functions_and_pass(monkeypatch):
    from app.features import release_bundle
    from app.maintenance import self_update
    from app.models_mgmt import maya_s, radiance, sly_radiance, strata

    calls = []
    monkeypatch.setattr(self_update, "_remote_release", lambda: (calls.append("self") or ("ControlDeck_v0.1", "a" * 40)))
    monkeypatch.setattr(release_bundle, "_metadata", lambda spec: calls.append("meta") or {"assets": []})
    monkeypatch.setattr(release_bundle, "_select_for_target", lambda spec, md, target: ("1.0.0", {"name": "x.tar.gz"}, {}))
    monkeypatch.setattr(release_bundle, "_signed_assets", lambda spec, md, name: calls.append("signed"))
    monkeypatch.setattr(strata, "_release_status", lambda: calls.append("strata") or {"latest_tag": "v1", "error": ""})
    monkeypatch.setattr(maya_s, "_latest_release", lambda: calls.append("maya") or "v2")
    monkeypatch.setattr(radiance, "_latest_tag", lambda: calls.append("radiance") or "3.0.0")
    monkeypatch.setattr(sly_radiance, "_latest_tag", lambda: calls.append("sly") or "4.0.0")
    text, passed = rc.run(rc.probes())
    assert passed and text.splitlines()[-1] == "合格"
    assert {"self", "meta", "signed", "strata", "maya", "radiance", "sly"} <= set(calls)


def test_any_failure_fails_the_gate_and_names_the_cause():
    def broken():
        try:
            raise OSError("StreamClosed")
        except OSError as exc:
            raise RuntimeError("公式の正式Releaseを確認できません") from exc

    text, passed = rc.run([("良い", lambda: "ok"), ("壊れ", broken)])
    assert not passed
    assert "[合格] 良い: ok" in text and "[不合格] 壊れ: RuntimeError" in text and "OSError" in text
    assert text.splitlines()[-1].startswith("不合格（1 件。Release しない）")


def test_strata_error_state_is_a_failure(monkeypatch):
    from app.models_mgmt import strata

    monkeypatch.setattr(strata, "_release_status", lambda: {"latest_tag": "", "error": "GitHubのリリース情報を取得できません"})
    with pytest.raises(RuntimeError):
        rc._strata()


def test_main_rejects_arguments_and_returns_exit_code(monkeypatch, capsys):
    assert rc.main(["--x"]) == 2
    monkeypatch.setattr(rc, "probes", lambda: [("a", lambda: "ok")])
    assert rc.main([]) == 0
    monkeypatch.setattr(rc, "probes", lambda: [("a", lambda: 1 / 0)])
    assert rc.main([]) == 1
    assert "不合格" in capsys.readouterr().out


def test_addon_probe_checks_published_target_without_changing_install_target(monkeypatch):
    """Apple Silicon からも Linux 配布物を調べ、実際のインストール先は変更しない。"""
    from app.features import release_bundle as rb

    spec = {"artifact_name": "test-{version}-{platform}-{arch}.tar.gz", "publisher_keys": ["test"]}
    name = "test-1.2.3-linux-x86_64.tar.gz"
    assets = [{"name": name + suffix} for suffix in ("", ".manifest.json", ".manifest.json.sig")]
    metadata = {"tag_name": "v1.2.3", "assets": assets}
    monkeypatch.setattr(rb, "host_platform", lambda: ("linux", "arm64"))
    monkeypatch.setattr(rb, "_metadata", lambda spec: metadata)
    probe = rc._addon("test", spec)
    assert name in probe()
    with pytest.raises(rb.ReleaseBundleError, match="linux-arm64"):
        rb._select_release(spec, metadata)
    for missing in assets:
        metadata["assets"] = [a for a in assets if a != missing]
        with pytest.raises(rb.ReleaseBundleError):
            probe()
