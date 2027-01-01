"""目的: リリース bundle（署名つきの機能配布）の導入・切替・ロールバックが、署名・版・信頼できる host を守ること。
評価: 署名は版も対象で、古い版を新しい版として出せない。別鍵・別機能・改竄した manifest は拒否。catalog の URL は信頼できる host に限る。並置して導入し原子的に切り替える。provision は smoke の前に管理環境で動き、失敗や新しい健康の失敗は現行へ戻す。lifecycle の環境に host の秘密を引き継がず、Add-on の登録簿を有効・無効に連動させる。
対象: feature:features-registry, file:backend/app/features
"""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_addon_contract import addon_manifest


@pytest.fixture(autouse=True)
def linux_host(monkeypatch):
    """この機能は Linux 用（Mac では導入も更新も出さない: test_feature_host_support）。Mac で試験を流しても Linux として確かめる。"""
    from app.features import host_support
    from app.platforms.linux import LinuxPlatform

    monkeypatch.setattr(host_support, "host", LinuxPlatform())


def bundle_bytes(version: str, *, unsafe: bool = False, provision: bool = False) -> bytes:
    addon = addon_manifest()
    addon["version"] = version
    package = {
        "schema_version": 1,
        "feature_id": "fake-addon",
        "version": version,
        "platform": "linux",
        "architecture": "x86_64",
        "entrypoint": "run.sh",
        "addon_manifest": "control-deck-addon.json",
        "provision_args": ["provision"] if provision else [],
        "smoke_args": ["doctor"],
        "service_args": ["serve"],
        "health_url": "http://127.0.0.1:9130/health",
    }
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content, mode in (
            ("fake-addon/control-deck-feature.json", json.dumps(package).encode(), 0o644),
            ("fake-addon/control-deck-addon.json", json.dumps(addon).encode(), 0o644),
            ("fake-addon/run.sh", b"#!/bin/sh\nexit 0\n", 0o755),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = mode
            archive.addfile(info, io.BytesIO(content))
        if unsafe:
            info = tarfile.TarInfo("../escape")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
    return output.getvalue()


def spec() -> dict:
    return {
        "addon_id": "fake-addon",
        "artifact_name": "fake-{version}-{platform}-{arch}.tar.gz",
        "max_download_bytes": 10_000_000,
        "max_expanded_bytes": 10_000_000,
        "smoke_timeout_sec": 10,
        "allowed_host_capabilities": ["theme.read", "jobs.write", "resources.acquire"],
    }


def prepare(monkeypatch, tmp_path: Path, version: str, content: bytes) -> list[str]:
    from app.features import release_bundle

    # この試験が組み立てる架空の配布物と導入対象は Linux x86_64。
    monkeypatch.setattr(release_bundle, "host_platform", lambda: ("linux", "x86_64"))

    monkeypatch.setattr(release_bundle, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(release_bundle, "_metadata", lambda _spec: {"tag_name": version, "draft": False, "assets": []})
    asset = {"name": f"fake-{version}-linux-x86_64.tar.gz"}
    checksum = {"name": asset["name"] + ".sha256"}
    monkeypatch.setattr(release_bundle, "_select_release", lambda _spec, _meta: (version, asset, checksum))
    monkeypatch.setattr(release_bundle, "_download", lambda _spec, _asset, path: path.write_bytes(content))
    monkeypatch.setattr(release_bundle, "_expected_sha", lambda _spec, _sum, _name: hashlib.sha256(content).hexdigest())
    def smoke(*_args, **kwargs):
        environment = kwargs["env"]
        assert environment["CONTROL_DECK_FEATURE_DATA_DIR"] == str(tmp_path / "data" / "feature-data" / "fake-addon")
        assert environment["CONTROL_DECK_SHARED_CACHE_DIR"] == str(tmp_path / "data" / "cache")
        assert Path(environment["CONTROL_DECK_FEATURE_ROOT"]).is_dir()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(release_bundle.subprocess, "run", smoke)
    monkeypatch.setattr(release_bundle, "_wait_health", lambda *a, **k: None)
    monkeypatch.setattr(release_bundle.systemd, "write_unit", lambda name, body: tmp_path / name)
    monkeypatch.setattr(release_bundle.systemd, "restart", lambda name: (True, ""))
    monkeypatch.setattr(release_bundle.systemd, "stop", lambda name: (True, ""))
    monkeypatch.setattr(release_bundle.systemd, "query_status", lambda name: {"status": "RUNNING"})
    installed: list[str] = []
    monkeypatch.setattr(release_bundle.addon_registry, "install", lambda parsed: installed.append(parsed.manifest.version))
    return installed


def test_release_bundle_installs_side_by_side_and_switches_atomically(monkeypatch, tmp_path):
    from app.features import release_bundle

    installed = prepare(monkeypatch, tmp_path, "1.2.3", bundle_bytes("1.2.3"))
    result = release_bundle.install("fake-addon", spec())
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.2.3").resolve()
    assert (root / "downloads" / "fake-1.2.3-linux-x86_64.tar.gz").is_file()
    assert result == {"version": "1.2.3", "previous_version": ""}
    assert installed == ["1.2.3"]


def test_failed_new_health_rolls_back_current_and_addon(monkeypatch, tmp_path):
    from app.features import release_bundle

    installed = prepare(monkeypatch, tmp_path, "1.0.0", bundle_bytes("1.0.0"))
    release_bundle.install("fake-addon", spec())
    prepare(monkeypatch, tmp_path, "2.0.0", bundle_bytes("2.0.0"))
    calls = 0

    def fail_new_health(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:      # 新しい版だけが応答しない。戻した前の版の応答も待つ（2 回め）
            raise release_bundle.ReleaseBundleError("unhealthy")

    monkeypatch.setattr(release_bundle, "_wait_health", fail_new_health)
    with pytest.raises(release_bundle.ReleaseBundleError, match="^unhealthy$"):
        release_bundle.install("fake-addon", spec())
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()
    assert installed[-1] == "1.0.0" and calls == 2


def test_unsafe_archive_never_changes_current(monkeypatch, tmp_path):
    from app.features import release_bundle

    prepare(monkeypatch, tmp_path, "1.0.0", bundle_bytes("1.0.0"))
    release_bundle.install("fake-addon", spec())
    prepare(monkeypatch, tmp_path, "2.0.0", bundle_bytes("2.0.0", unsafe=True))
    with pytest.raises(release_bundle.ReleaseBundleError, match="unsafe path"):
        release_bundle.install("fake-addon", spec())
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()
    assert not (tmp_path / "data" / "features" / "escape").exists()
    assert list((root / "downloads").glob("*.partial")) == []


def test_same_version_reinstall_repairs_service_and_addon(monkeypatch, tmp_path):
    from app.features import release_bundle

    installed = prepare(monkeypatch, tmp_path, "1.2.3", bundle_bytes("1.2.3"))
    release_bundle.install("fake-addon", spec())
    selected = tmp_path / "data" / "features" / "fake-addon" / "versions" / "1.2.3"
    marker = selected / "keep-me"
    marker.write_text("immutable", encoding="utf-8")
    result = release_bundle.install("fake-addon", spec())
    assert marker.read_text(encoding="utf-8") == "immutable"
    assert installed == ["1.2.3", "1.2.3"]
    assert result == {"version": "1.2.3", "previous_version": "1.2.3"}


def test_provision_runs_before_smoke_with_the_managed_environment(monkeypatch, tmp_path):
    from app.features import release_bundle

    calls: list[tuple[list[str], dict[str, str]]] = []
    prepare(monkeypatch, tmp_path, "1.2.3", bundle_bytes("1.2.3", provision=True))

    def run(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(release_bundle.subprocess, "run", run)
    release_bundle.install("fake-addon", {**spec(), "provision_timeout_sec": 60})
    assert [call[0][-1] for call in calls] == ["provision", "doctor"]
    assert all(call[1]["CONTROL_DECK_FEATURE_DATA_DIR"].endswith("/feature-data/fake-addon") for call in calls)


def test_lifecycle_environment_does_not_inherit_host_secrets(monkeypatch, tmp_path):
    from app.features import release_bundle

    monkeypatch.setenv("CONTROL_DECK_SERVICE_TOKEN", "must-not-leak")
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-leak")
    monkeypatch.setenv("PATH", "/usr/bin")
    environment = release_bundle._lifecycle_environment("fake-addon", tmp_path)
    assert environment["PATH"] == "/usr/bin"
    assert "CONTROL_DECK_SERVICE_TOKEN" not in environment
    assert "UNRELATED_SECRET" not in environment
    assert environment["CONTROL_DECK_FEATURE_DATA_DIR"].endswith("/feature-data/fake-addon")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (subprocess.TimeoutExpired(["run.sh", "provision"], 1), "provisioning timed out"),
        (OSError("exec failed"), "provisioning could not start"),
    ],
)
def test_lifecycle_errors_are_normalized(monkeypatch, tmp_path, error, message):
    from app.features import release_bundle

    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(release_bundle.subprocess, "run", fail)
    with pytest.raises(release_bundle.ReleaseBundleError, match=message):
        release_bundle._run_lifecycle(
            "provisioning", tmp_path / "run.sh", ["provision"], cwd=tmp_path,
            environment={"PATH": "/usr/bin"}, timeout=1,
        )


def test_failed_provision_does_not_change_current(monkeypatch, tmp_path):
    from app.features import release_bundle

    prepare(monkeypatch, tmp_path, "1.0.0", bundle_bytes("1.0.0"))
    release_bundle.install("fake-addon", spec())
    prepare(monkeypatch, tmp_path, "2.0.0", bundle_bytes("2.0.0", provision=True))

    def fail_provision(argv, **_kwargs):
        return SimpleNamespace(returncode=1 if argv[-1] == "provision" else 0, stdout="", stderr="")

    monkeypatch.setattr(release_bundle.subprocess, "run", fail_provision)
    with pytest.raises(release_bundle.ReleaseBundleError, match="provisioning failed"):
        release_bundle.install("fake-addon", spec())
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()
    assert list((root / "downloads").glob("*.partial")) == []


def test_release_bundle_status_uses_live_service_health(monkeypatch, tmp_path):
    from app.features import registry, release_bundle

    prepare(monkeypatch, tmp_path, "1.2.3", bundle_bytes("1.2.3"))
    release_bundle.install("fake-addon", spec())
    monkeypatch.setitem(
        registry.FEATURES,
        "fake-addon",
        {"name": "Fake", "kind": "release-bundle", "route_gated": False, "summary": "Fake", **spec()},
    )
    monkeypatch.setattr(registry, "KNOWN_FEATURES", {*registry.KNOWN_FEATURES, "fake-addon"})
    monkeypatch.setattr(release_bundle.addon_registry, "status", lambda _addon_id, **_: {"enabled": True})
    monkeypatch.setattr(release_bundle.addon_registry, "local_enabled", lambda _addon_id: (True, "entry"))
    monkeypatch.setattr(release_bundle, "health", lambda *_args: (False, "service is stopped"))
    state = registry.status("fake-addon")
    assert state["installed"] is True
    assert state["health"] == "error"
    assert state["enabled"] is False
    assert state["error"] == "service is stopped"


def test_release_bundle_enable_disable_controls_addon_registry(monkeypatch, tmp_path):
    from app.features import registry, release_bundle

    prepare(monkeypatch, tmp_path, "1.2.3", bundle_bytes("1.2.3"))
    release_bundle.install("fake-addon", spec())
    monkeypatch.setitem(
        registry.FEATURES,
        "fake-addon",
        {"name": "Fake", "kind": "release-bundle", "route_gated": True, "summary": "Fake", **spec()},
    )
    monkeypatch.setattr(registry, "KNOWN_FEATURES", {*registry.KNOWN_FEATURES, "fake-addon"})
    monkeypatch.setattr(release_bundle, "health", lambda *_args: (True, ""))
    enabled = False

    def addon_status(_addon_id, **_):
        return {"enabled": enabled}

    def set_enabled(_addon_id, value, grants=None, **_):
        nonlocal enabled
        enabled = value
        return addon_status(_addon_id)

    monkeypatch.setattr(release_bundle.addon_registry, "status", addon_status)
    monkeypatch.setattr(release_bundle.addon_registry, "local_enabled", lambda _addon_id: (enabled, "entry"))
    monkeypatch.setattr(release_bundle.addon_registry, "set_enabled", set_enabled)
    assert registry.status("fake-addon")["enabled"] is False
    assert registry.enable("fake-addon")["enabled"] is True
    assert registry.disable("fake-addon")["enabled"] is False


def test_catalog_url_rejects_untrusted_host():
    from app.features import release_bundle

    with pytest.raises(release_bundle.ReleaseBundleError, match="not trusted"):
        release_bundle._bounded_get("https://attacker.invalid/release", allowed_hosts={"api.github.com"}, limit=100)


def test_feature_job_api_rejects_caller_supplied_source(admin_client):
    headers = {"X-Requested-With": "ControlDeck"}
    for field, value in (
        ("url", "https://attacker.invalid/bundle.tgz"),
        ("repository", "attacker/repo"),
        ("command", ["sh", "-c", "id"]),
    ):
        response = admin_client.post(
            "/api/v1/features/media-forge/install-jobs",
            json={field: value},
            headers=headers,
        )
        assert response.status_code == 422


# ── 発行者署名 ─────────────────────────────────────────────────────────
#
# digest を catalog に固定していると、add-on を出すたびに ControlDeck を直す
# 必要があった。信頼が「このファイル」に付いていて「これを出す人」に付いて
# いないためである。以下は、鍵を 1 度置けば以降が向こう側で完結すること、
# および署名だけでは足りない部分を押さえる。

def _signed_release(tmp_path, *, version="1.2.3", feature_id="media-forge"):
    import base64, json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization

    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )).decode("ascii")
    name = f"control-deck-media-forge-{version}-linux-x86_64.tar.gz"
    manifest = {
        "schema_version": 1, "feature_id": feature_id, "version": version,
        "platform": "linux", "architecture": "x86_64",
        "artifact_name": name, "sha256": "c" * 64, "size_bytes": 1234,
    }
    message = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return public, name, message, base64.b64encode(key.sign(message)).decode("ascii")


def _patch_fetch(monkeypatch, message: bytes, signature: str):
    from app.features import release_bundle

    # この試験が組み立てる架空の配布物と導入対象は Linux x86_64。
    monkeypatch.setattr(release_bundle, "host_platform", lambda: ("linux", "x86_64"))

    def fake(url, *, allowed_hosts, limit):
        return message if url.endswith("/manifest") else signature.encode("ascii")

    monkeypatch.setattr(release_bundle, "_bounded_get", fake)


SIGNED_ASSETS = {
    "manifest": {"browser_download_url": "https://github.com/manifest"},
    "signature": {"browser_download_url": "https://github.com/signature"},
}


def test_a_release_signed_by_the_publisher_needs_no_catalog_edit(tmp_path, monkeypatch):
    from app.features import release_bundle

    public, name, message, signature = _signed_release(tmp_path)
    _patch_fetch(monkeypatch, message, signature)
    spec = {"addon_id": "media-forge", "publisher_keys": [public]}

    digest = release_bundle._verify_signed_manifest(
        spec, SIGNED_ASSETS, version="1.2.3", artifact_name=name
    )
    assert digest == "c" * 64


def test_a_tampered_manifest_is_refused(tmp_path, monkeypatch):
    from app.features import release_bundle

    public, name, message, signature = _signed_release(tmp_path)
    _patch_fetch(monkeypatch, message.replace(b'"size_bytes":1234', b'"size_bytes":9999'), signature)

    with pytest.raises(release_bundle.ReleaseBundleError, match="does not match"):
        release_bundle._verify_signed_manifest(
            {"addon_id": "media-forge", "publisher_keys": [public]},
            SIGNED_ASSETS, version="1.2.3", artifact_name=name,
        )


def test_a_signature_from_another_key_is_refused(tmp_path, monkeypatch):
    from app.features import release_bundle

    public, name, message, signature = _signed_release(tmp_path)
    other, _, _, _ = _signed_release(tmp_path)
    _patch_fetch(monkeypatch, message, signature)

    with pytest.raises(release_bundle.ReleaseBundleError, match="does not match"):
        release_bundle._verify_signed_manifest(
            {"addon_id": "media-forge", "publisher_keys": [other]},
            SIGNED_ASSETS, version="1.2.3", artifact_name=name,
        )


def test_a_correctly_signed_release_cannot_be_passed_off_as_another_version(tmp_path, monkeypatch):
    """署名だけでは足りない。digest 単体に署名すると、正しく署名された古い版を
    新しい版として出せてしまう。版まで署名対象に含める理由がこれである。"""
    from app.features import release_bundle

    public, name, message, signature = _signed_release(tmp_path, version="1.2.3")
    _patch_fetch(monkeypatch, message, signature)

    with pytest.raises(release_bundle.ReleaseBundleError, match="version does not describe"):
        release_bundle._verify_signed_manifest(
            {"addon_id": "media-forge", "publisher_keys": [public]},
            SIGNED_ASSETS, version="9.9.9", artifact_name=name,
        )


def test_a_signed_release_for_another_feature_is_refused(tmp_path, monkeypatch):
    from app.features import release_bundle

    public, name, message, signature = _signed_release(tmp_path, feature_id="something-else")
    _patch_fetch(monkeypatch, message, signature)

    with pytest.raises(release_bundle.ReleaseBundleError, match="feature_id does not describe"):
        release_bundle._verify_signed_manifest(
            {"addon_id": "media-forge", "publisher_keys": [public]},
            SIGNED_ASSETS, version="1.2.3", artifact_name=name,
        )


def test_an_entry_with_a_publisher_key_requires_the_release_to_be_signed():
    from app.features import release_bundle

    spec = {
        "addon_id": "media-forge", "publisher_keys": ["A" * 44],
        "artifact_name": "control-deck-media-forge-{version}-{platform}-{arch}.tar.gz",
    }
    metadata = {"tag_name": "v1.2.3", "assets": [
        {"name": "control-deck-media-forge-1.2.3-linux-x86_64.tar.gz"},
        {"name": "control-deck-media-forge-1.2.3-linux-x86_64.tar.gz.sha256"},
    ]}
    with pytest.raises(release_bundle.ReleaseBundleError, match="not signed"):
        release_bundle._signed_assets(
            spec, metadata, "control-deck-media-forge-1.2.3-linux-x86_64.tar.gz"
        )


def test_sonicforge_catalog_uses_the_generic_signed_release_contract():
    from app.features import registry

    catalog = registry.FEATURES["sonic-forge"]
    assert catalog["kind"] == "release-bundle"
    assert catalog["addon_id"] == "sonic-forge"
    assert catalog["artifact_name"] == "control-deck-sonic-forge-{version}-{platform}-{arch}.tar.gz"
    assert catalog["publisher_keys"] == ["g4c486WbOPjVYuwtkMLxqriGlolip0Tfen2E262+PC0="]
    assert catalog["preview"] is False
    assert "sha256" not in catalog
    assert "devices.relay" in catalog["allowed_host_capabilities"]
