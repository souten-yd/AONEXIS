"""機能と拡張を Mac で開いたとき: 動くものだけ導入・更新でき、動かないものは短い理由だけを出す。

目的: Linux 用の配布物を Mac で選ばない・取りに行かないこと。動かない機能が、導入のボタン・まとめて導入・更新・
      毎日の自動更新・起動時の復元のどれにも出ないこと。Linux では表示の中身・選ぶ配布物・渡す命令が今までと同じこと。
根拠: 本番は Linux で動く。Mac（Apple シリコン）では、Forge は Mac 用の配布物が無く、Maya・Android SDK は
      上流に Mac で動く物があっても AONEXIS の導入の手順が Linux 用だけなので、そのまま更新すると毎日失敗して通知が出続ける。
対象: feature:features-registry, file:backend/app/features/host_support.py
評価: OS の役を差し替えて両方を確かめる。取得・npm・pip・podman は動かさない（呼ばれたら失敗にする）。
"""
from __future__ import annotations

import platform
import subprocess
import sys

import pytest

from app.features import auto_update, host_support, playwright_browsers, registry, release_bundle, system_packages
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform
from tests.conftest import CSRF_HEADERS

UNSUPPORTED = ["maya-s", "radiance", "sly-radiance", "supertonic-3", "box-playwright", "lean-toolchain", "android-sdk",
               "system-zstd", "system-nct6775", "media-forge", "sonic-forge", "tale-forge"]


def use(monkeypatch, platform) -> None:
    for module in (host_support, system_packages, release_bundle):
        monkeypatch.setattr(module, "host", platform)


@pytest.fixture
def mac(monkeypatch, tmp_path):
    use(monkeypatch, MacPlatform())
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    return tmp_path


def test_linux_status_is_unchanged(monkeypatch, tmp_path):
    """目的: Linux の一覧に新しい項目を足さず、導入・更新を止めないこと。評価: 全機能で元の状態と同じ、理由は空。"""
    use(monkeypatch, LinuxPlatform())
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    original = {"kind": "x", "installed": True, "available": True, "error": "壊れ", "enabled": True, "health": "failed"}
    monkeypatch.setattr(registry, "_status", lambda _id: dict(original))
    for feature_id in registry.FEATURES:
        if registry.FEATURES[feature_id].get("host") == "macos":      # Mac 専用の物は一覧に出さない（下の試験）
            continue
        assert host_support.reason(feature_id) == "" and host_support.unsupported(feature_id) == ""
        assert registry.status(feature_id) == original


def test_mac_only_runtime_is_not_listed_on_linux(monkeypatch, tmp_path):
    """目的: Mac 専用の MLX を Linux の「機能と拡張」に出さず、名指しされても導入しないこと。
    評価: Linux の一覧に無く理由が付く。Mac の一覧にはある。対象: registry.list_features・host_support。根拠: 利用者「Linux は今のまま」。"""
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(registry, "status", lambda feature_id: {"id": feature_id})
    for platform, shown in ((LinuxPlatform(), False), (MacPlatform(), True)):
        use(monkeypatch, platform)
        registry.invalidate_feature_cache()
        assert ("mlx" in [row["id"] for row in registry.list_features()]) is shown
        assert bool(host_support.reason("mlx")) is not shown
    registry.invalidate_feature_cache()


def test_every_door_refuses_a_mac_only_runtime_on_linux(admin_client, monkeypatch, tmp_path, capsys):
    """目的: 一覧に出ない MLX を Linux で名指ししても、どの口からも導入・更新・確認が始まらず、理由が返ること。
    評価: 画面の口・まとめて導入・本番の道具（計画だけでも）・命令行・毎日の自動更新。取得と上流への問い合わせは呼ばれたら失敗。
    対象: features/router・ops_tools.addon_update・features/cli・auto_update。根拠: 一覧から外すのは list_features だけで、ほかは KNOWN_FEATURES を見る。"""
    import asyncio

    from app.addons import ops_tools
    from app.features import cli, gpu_runtime

    def forbidden(*_a, **_k):
        pytest.fail("Linux で Mac 専用の MLX に取りかかった")

    use(monkeypatch, LinuxPlatform())
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    for name in ("install", "update", "release_status"):
        monkeypatch.setattr(gpu_runtime, name, forbidden)
    why = "Mac 専用"
    api = "/api/v1/features"
    for answer in (admin_client.post(f"{api}/mlx/install-jobs", json={}, headers=CSRF_HEADERS),
                   admin_client.post(f"{api}/mlx/update-jobs", json={}, headers=CSRF_HEADERS),
                   admin_client.post(f"{api}/mlx/enable", headers=CSRF_HEADERS),
                   admin_client.get(f"{api}/mlx/release-status")):
        assert answer.status_code == 422 and why in answer.text
    monkeypatch.setattr(registry, "status", lambda feature_id: {"id": feature_id, "installed": feature_id != "mlx", "managed": True,
                                                                "error": "", "kind": registry.FEATURES[feature_id]["kind"]})
    registry.invalidate_feature_cache()
    bulk = admin_client.post(f"{api}/install-all-jobs", json={"category": registry.category("mlx"), "feature_ids": ["mlx"]}, headers=CSRF_HEADERS)
    assert bulk.status_code == 422
    assert "mlx" not in [item["id"] for item in auto_update.targets()]
    for dry_run in (True, False):
        with pytest.raises(ops_tools.OpsError, match=why):
            asyncio.run(ops_tools.addon_update({"addon_id": "mlx", "reason": "更新の確認", "dry_run": dry_run,
                                                "confirmed_by_user": True}, 1))
    for action in ("install", "update", "enable"):
        monkeypatch.setattr(sys, "argv", ["control-deck-feature", action, "mlx"])
        with pytest.raises(SystemExit):
            cli.main()
        assert why in capsys.readouterr().err
    registry.invalidate_feature_cache()


@pytest.mark.parametrize("feature_id", UNSUPPORTED)
def test_linux_only_features_are_never_fetched_on_mac(mac, monkeypatch, feature_id):
    """目的: Mac で動かないものは、理由を出し、取得の前に断ること。評価: 命令も配布物の取得も呼ばれない。"""
    def forbidden(*_a, **_k):
        pytest.fail("Mac で Linux 用の導入が始まった")

    monkeypatch.setattr(registry, "_status", lambda _id: {"installed": True, "available": True, "error": "起動できません",
                                                          "enabled": True, "requested_enabled": True, "health": "failed"})
    monkeypatch.setattr(registry.subprocess, "run", forbidden)
    monkeypatch.setattr(release_bundle, "install", forbidden)
    state = registry.status(feature_id)
    assert "Mac" in state["host_note"] and not state["available"] and not state["enabled"]
    assert state["error"] == "" and state["health"] == "unsupported"
    for action in (registry.install, registry.update, registry.enable):
        with pytest.raises(registry.FeatureError, match="Mac"):
            action(feature_id)


def test_install_and_update_jobs_are_refused_on_mac(admin_client, mac):
    """目的: 画面を通さずに頼まれても、Job を作らずに理由を返すこと。評価: 422 と理由。"""
    for path, reason in (("maya-s/install-jobs", "この Mac では使えません"), ("maya-s/update-jobs", "この Mac では使えません"),
                         ("media-forge/install-jobs", "Mac では使えません")):
        response = admin_client.post(f"/api/v1/features/{path}", json={}, headers=CSRF_HEADERS)
        assert response.status_code == 422 and reason in response.text


def test_bulk_install_skips_what_mac_cannot_install(admin_client, mac, monkeypatch):
    """目的: まとめて導入が、入れられないものを毎回失敗として残さないこと。評価: Node.js の無い Mac で npm の機能を選んでも対象に入らない。
    SearXNG は台本が Mac でも動くので塞がない。"""
    installed: list[str] = []
    monkeypatch.setattr(registry, "install", lambda feature_id: installed.append(feature_id) or {})
    monkeypatch.setattr(host_support.shutil, "which", lambda name, **_k: None)
    plugin = next(fid for fid, spec in registry.FEATURES.items() if spec["kind"] == "opencode-plugin")
    assert host_support.reason(plugin) and host_support.reason("searxng") == ""
    response = admin_client.post("/api/v1/features/install-all-jobs", json={"category": "opencode", "feature_ids": [plugin]},
                                 headers=CSRF_HEADERS)
    assert response.status_code == 422 and installed == []


def test_auto_update_leaves_out_what_this_host_cannot_update(monkeypatch):
    """目的: 毎日の自動更新が、直らない失敗を繰り返して通知しないこと。評価: 理由の付いた機能だけ対象から外れる。"""
    base = {"installed": True, "managed": True, "error": "", "kind": "npm-global"}
    monkeypatch.setattr(registry, "list_features", lambda: [
        {**base, "id": "codex-cli"}, {**base, "id": "claude-code", "host_note": "Homebrew で入れた物です"}])
    assert [item["id"] for item in auto_update.targets()] == ["codex-cli"]


def test_npm_features_need_node_and_leave_homebrew_alone(mac, monkeypatch):
    """目的: npm の機能は Mac でも更新でき、npm が無い・Homebrew の物・書き込めない置き場のときだけ理由を出すこと。
    評価: brew の実体（Cellar）へのリンクは触らず、npm で入れた物は理由なし（更新できる）。"""
    monkeypatch.setattr(host_support.shutil, "which", lambda name: None)
    assert "brew install node" in host_support.reason("opencode-v2")
    monkeypatch.setattr(host_support.shutil, "which", lambda name: f"/opt/homebrew/bin/{name}")
    assert host_support.reason("opencode-v2") == ""
    bin_dir = mac / "prefix" / "bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setattr(registry, "_managed_executable", lambda _id: bin_dir / "codex")
    assert host_support.reason("codex-cli") == ""
    keg = mac / "Cellar" / "codex" / "1" / "codex"
    keg.parent.mkdir(parents=True)
    keg.write_text("")
    (bin_dir / "codex").symlink_to(keg)
    assert "brew upgrade" in host_support.reason("codex-cli")
    (bin_dir / "codex").unlink()
    monkeypatch.setattr(host_support.os, "access", lambda *_a: False)
    assert "書き込めません" in host_support.reason("codex-cli")


@pytest.mark.parametrize("platform,python", [(LinuxPlatform(), "/usr/bin/python3"), (MacPlatform(), sys.executable)])
def test_feature_venv_uses_a_new_enough_python(monkeypatch, tmp_path, platform, python):
    """目的: Mac の /usr/bin/python3（3.9）で作ると新しい版が入らないので、本体の python で作ること。Linux の命令は同じこと。
    評価: venv を作る argv の先頭だけが OS で違う。"""
    use(monkeypatch, platform)
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(host_support.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls: list[list[str]] = []
    monkeypatch.setattr(registry.subprocess, "run",
                        lambda args, **_k: calls.append([str(a) for a in args]) or subprocess.CompletedProcess(args, 0, "", ""))
    registry._pip_install("web-extract", ["resiliparse==2.1.0"])
    assert calls[0][:3] == [python, "-m", "venv"]


@pytest.mark.parametrize("platform,made_with,rebuilt", [
    (MacPlatform(), "3.9.6", True), (MacPlatform(), f"{sys.version_info.major}.{sys.version_info.minor}.0", False),
    (LinuxPlatform(), "3.9.6", False)])
def test_venv_left_by_the_old_python_is_rebuilt_on_mac(monkeypatch, tmp_path, platform, made_with, rebuilt):
    """目的: 前の版が古い Python（3.9）で作って失敗した venv を使い続けず、作り直すこと。
    根拠: 残った venv の pip をそのまま呼ぶと、新しい版の部品が入らず、導入が失敗し続ける。
    対象: registry._pip_install
    評価: Mac で版が違うときだけ、空にして作る命令が先に走る。版が同じ Mac と、Linux は今までどおり pip だけ。"""
    use(monkeypatch, platform)
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(host_support.shutil, "which", lambda name: f"/usr/bin/{name}")
    venv = registry._feature_root("web-extract") / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "pip").write_text("")
    (venv / "bin" / "python").symlink_to(sys.executable)
    (venv / "pyvenv.cfg").write_text(f"home = /usr/bin\nversion = {made_with}\n")
    calls: list[list[str]] = []
    monkeypatch.setattr(registry.subprocess, "run",
                        lambda args, **_k: calls.append([str(a) for a in args]) or subprocess.CompletedProcess(args, 0, "", ""))
    registry._pip_install("web-extract", ["resiliparse==2.1.0"])
    made = [call for call in calls if "venv" in call]
    assert made == ([[sys.executable, "-m", "venv", "--clear", str(venv)]] if rebuilt else [])
    assert calls[-1] == [str(venv / "bin" / "pip"), "install", "--upgrade", "--disable-pip-version-check", "resiliparse==2.1.0"]


def test_system_packages_show_brew_on_mac(mac, monkeypatch):
    """目的: Mac で apt の案内を出さないこと。評価: Homebrew の部品名の命令になり、文に sudo も apt も無い。"""
    monkeypatch.setattr(system_packages.shutil, "which", lambda name: None)
    monkeypatch.setattr(system_packages.glob, "glob", lambda pattern: [])
    state = registry.status("system-ocr")
    assert state["install_command"] == "brew install poppler tesseract tesseract-lang" and "host_note" not in state
    assert "sudo" not in state["summary"] and "apt" not in state["summary"]
    for action in (registry.install, registry.update):
        with pytest.raises(registry.FeatureError, match="brew") as error:
            action("system-ocr")
        assert "sudo" not in str(error.value)


def test_bundled_pdf_tools_need_no_brew_on_mac(mac, monkeypatch):
    """目的: 同梱の道具（PDF と macOS の文字読み取り）で動く Mac に、要らない brew install を勧めないこと。
    評価: 同梱の道具を使うときは導入済み。Homebrew の tesseract で日本語が無いときは今までどおり足りないと出す。"""
    monkeypatch.setattr(system_packages.glob, "glob", lambda pattern: [])
    monkeypatch.setattr(system_packages.shutil, "which", lambda name: f"/app/platforms/macos_tools/{name}")
    assert registry.status("system-ocr")["installed"] and registry.status("system-ocr")["install_command"] == ""
    monkeypatch.setattr(system_packages.shutil, "which", lambda name: f"/opt/homebrew/bin/{name}")
    assert registry.status("system-ocr")["install_command"] == "brew install tesseract-lang"


def test_playwright_skips_the_ui_test_browsers_without_node(monkeypatch, tmp_path):
    """目的: Node.js の無い Mac でも、Workflow 用のブラウザは入れられること。評価: 画面の試験の分だけ対象外になる。Linux は従来どおり。"""
    core = tmp_path / "frontend/node_modules/playwright-core"
    core.mkdir(parents=True)
    (core / "browsers.json").write_text('{"browsers": []}')
    (core / "cli.js").write_text("")
    monkeypatch.setattr(playwright_browsers.shutil, "which", lambda name: None)

    def applicable() -> bool:
        return bool(playwright_browsers.components(tmp_path / "data", repo_root=tmp_path, python_driver=None)[0].argv)

    monkeypatch.setattr(host_support, "host", LinuxPlatform())
    assert applicable()
    monkeypatch.setattr(host_support, "host", MacPlatform())
    assert not applicable()


def test_release_bundle_never_selects_a_linux_build_on_mac(monkeypatch):
    """目的: CPU の種類が同じ（x86_64）Mac でも Linux の束を選ばないこと。評価: Linux は選べ、Mac は配布物なしで止まる。"""
    monkeypatch.setattr(release_bundle.platform, "machine", lambda: "x86_64")
    spec = registry.FEATURES["media-forge"]
    name = spec["artifact_name"].format(version="1.0.0", platform="linux", arch="x86_64")
    metadata = {"tag_name": "v1.0.0", "draft": False, "prerelease": False,
                "assets": [{"name": name}, {"name": f"{name}.sha256"}]}
    monkeypatch.setattr(release_bundle, "host", LinuxPlatform())
    assert release_bundle.host_platform() == ("linux", "x86_64")
    assert release_bundle._select_release(spec, metadata)[1]["name"] == name
    monkeypatch.setattr(release_bundle, "host", MacPlatform())
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle._select_release(spec, metadata)


def test_a_bundle_made_for_mac_is_offered_and_started_there(mac, monkeypatch):
    """目的: Mac 用の束を配る Add-on は、Mac でも導入・更新・起動の復旧ができること。
    根拠: Mac で常駐させる Add-on を画面から更新できなかった（2026-12-24 利用者）。
    評価: platforms にこの Mac の構成があれば理由は空で、起動の復旧が呼ばれ、束の中の宣言も通る。CPU が違う・宣言が無い束は今までどおり断る。"""
    from app.addons import registry as addon_registry

    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    spec = {**registry.FEATURES["media-forge"], "addon_id": "both", "platforms": ["linux-x86_64", "macos-arm64"]}
    monkeypatch.setattr(registry, "FEATURES", {"both": spec, "linux-only": {**spec, "platforms": ["linux-x86_64"]}})
    monkeypatch.setattr(release_bundle, "current", lambda _id: ("1.0.0", None))
    monkeypatch.setattr(addon_registry, "status", lambda _id, **_: {"enabled": True})
    monkeypatch.setattr(addon_registry, "local_enabled", lambda _id: (True, "entry"))
    started = []
    monkeypatch.setattr(release_bundle, "ensure_running", lambda feature_id, _spec: started.append(feature_id))
    assert host_support.reason("both") == "" and host_support.reason("linux-only")
    registry.restore_enabled_services()
    assert started == ["both"]
    package = dict(schema_version=1, feature_id="both", version="1.0.0", platform="macos", architecture="arm64",
                   entrypoint="bin/both", addon_manifest="addon.json", health_url="http://127.0.0.1:8791/health")
    assert release_bundle.PackageManifest(**package).architecture == "arm64"
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert host_support.reason("both")


def test_boot_does_not_start_linux_bundles_on_mac(mac, monkeypatch):
    """目的: Linux から写したデータに Forge が残っていても、Mac の起動のたびに失敗しないこと。評価: 起動を試さず、結果に残らない。"""
    monkeypatch.setattr(release_bundle, "current", lambda _id: pytest.fail("Mac で Linux 用のサービスを起こそうとした"))
    assert not registry.restore_enabled_services()


def test_the_list_is_fresh_right_after_an_install(monkeypatch, tmp_path):
    """目的: 導入が終わった直後に、画面へ「未導入」と出さないこと。
    根拠: 導入の間に読んだ一覧の控えが 5 秒残り、OpenCode を入れ終えても未導入と出た（2026-12-23 Mac で確認）。
    対象: file:backend/app/features/registry.py
    評価: 導入の途中で一覧を読んでも、終わった後は新しい状態が返る。"""
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    done: list[bool] = []
    monkeypatch.setattr(registry, "status", lambda feature_id: {"id": feature_id, "installed": bool(done)})
    registry.invalidate_feature_cache()

    @registry._refreshes_list
    def change():
        assert not any(item["installed"] for item in registry.list_features())
        done.append(True)

    change()
    assert all(item["installed"] for item in registry.list_features())
    assert all(hasattr(getattr(registry, name), "__wrapped__") for name in ("install", "update", "uninstall"))
    registry.invalidate_feature_cache()
