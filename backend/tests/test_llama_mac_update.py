"""llama.cpp の導入と更新を Mac で行う: Mac 用（Metal）だけを選び、まだ無い版では「更新あり」にしない。

目的: Mac で Linux 用のビルドを取らないこと。Release に Mac 用が付けば更新でき、無ければ失敗ではなく案内になること。
      Linux で選ぶ配布物は今までと同じこと。
根拠: llama-builder の Release には Linux・Windows 用だけの版があり、番号だけを比べると Mac で毎日失敗する。
対象: file:backend/app/models_mgmt/llama.py, file:backend/app/features/auto_update.py
評価: 実際の配布物の名前で確かめる。取得は偽物（形は実物と同じ tar）で、外へは出ない。
"""
from __future__ import annotations

import asyncio
import io
import tarfile

import pytest

from app.features import auto_update, gpu_runtime
from app.models_mgmt import llama, release_assets
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform

OLD, NEW = "llama-gpu-b13002", "llama-gpu-b13638"
LINUX_ASSETS = ["llama-linux-amd-vulkan-b13638.tar.gz", "llama-linux-cuda-b13638.tar.gz",
                "llama-linux-rocm-r9700-b13638.tar.gz", "llama-windows-vulkan-x64.zip"]
MAC_ASSET = "llama-macos-metal-arm64-b13638.tar.gz"


def publish(monkeypatch, names: list[str]) -> None:
    async def release(_repo, *, tag="", use_cache=True):
        return {"tag": NEW, "published_at": "2026-12-20T00:00:00Z",
                "assets": [{"name": name, "size": 1, "download_url": f"https://example.invalid/{name}"} for name in names]}

    async def checksums(_assets):
        return {}

    monkeypatch.setattr(release_assets, "fetch_release", release)
    monkeypatch.setattr(release_assets, "fetch_checksums", checksums)


@pytest.fixture
def mac(monkeypatch, tmp_path):
    platform = MacPlatform()
    monkeypatch.setattr(type(platform), "gpu_api", "metal")      # Linux で試験を流しても Mac の役にする
    monkeypatch.setattr(llama, "host", platform)
    monkeypatch.setattr(llama, "data_dir", lambda: tmp_path)
    return tmp_path


def install(tag: str, backend: str) -> None:
    server = llama.runtimes_dir() / tag / backend / "extracted" / "llama" / "llama-server"
    server.parent.mkdir(parents=True)
    server.write_text("#!/bin/sh\n")
    server.chmod(0o755)
    llama.switch_backend(backend, tag)


def test_release_without_a_mac_build_is_a_note_not_an_update(mac, monkeypatch):
    """目的: Mac 用の無い新しい版で「更新あり」も失敗も出さないこと。評価: 案内だけが付き、自動更新は「最新」扱いで通知の元にならない。"""
    install(OLD, "metal")
    publish(monkeypatch, LINUX_ASSETS)
    found = asyncio.run(llama.available_update())
    assert not found["update_available"] and found["error"] == ""
    assert found["latest_tag"] == NEW and found["note"] == "この版に Mac 用はまだありません"
    row = asyncio.run(auto_update._update_one({"id": "llama-cpp", "name": "llama.cpp", "kind": "gpu-runtime", "version": OLD}))
    assert row["status"] not in ("failed", "updated")
    with pytest.raises(RuntimeError, match="Mac 用はまだありません"):
        asyncio.run(llama.update_stream(None))
    assert llama.get_config()["tag"] == OLD and llama.is_installed(), "元の版が使えなくなった"


def test_update_takes_only_the_mac_build(mac, monkeypatch):
    """目的: Mac 用が付いた版へ更新できること。Linux から写した種類が残っていても取りに行かないこと。
    評価: 取得は Mac 用の 1 つだけで、切り替えたあと新しい版の llama-server が使える。"""
    install(OLD, "vulkan")
    install(OLD, "metal")
    publish(monkeypatch, [*LINUX_ASSETS, MAC_ASSET])
    assert llama.installed_backends(OLD) == ["metal"]
    found = asyncio.run(llama.available_update())
    assert found["update_available"] and "note" not in found
    fetched: list[str] = []

    async def download(_job, asset, target, **_kwargs):
        fetched.append(asset["name"])
        with tarfile.open(target, "w:gz") as archive:
            for name in ("llama-server", "llama-cli", "llama-bench"):
                info = tarfile.TarInfo(f"llama-macos-metal-arm64-b13638/{name}")
                info.mode, info.size = 0o755, 2
                archive.addfile(info, io.BytesIO(b"#!"))
        return "0" * 64

    monkeypatch.setattr(release_assets, "download_asset", download)
    result = asyncio.run(llama.update_stream(None))
    assert fetched == [MAC_ASSET] and result["backends"] == ["metal"] and result["version"] == NEW
    assert llama.is_installed() and NEW in str(llama.server_path().resolve())


def test_linux_build_is_refused_before_download_on_mac(mac, monkeypatch):
    """目的: 画面を通さずに Linux 用の種類を頼まれても取らないこと。写したデータの Linux 用を「導入済み」と言わないこと。"""
    async def forbidden(*_a, **_k):
        pytest.fail("Linux 用のビルドを取りに行った")

    from app.news import cpu_llm

    install(OLD, "rocm")
    assert not llama.is_installed()
    assert cpu_llm.server_binary().is_file() and not cpu_llm.runtime_ready(), "動かない llama-server を使えると答えた"
    publish(monkeypatch, [*LINUX_ASSETS, MAC_ASSET])
    assert not asyncio.run(llama.available_update())["update_available"], "未導入なのに「更新あり」が出た"
    monkeypatch.setattr(release_assets, "download_asset", forbidden)
    with pytest.raises(RuntimeError, match="この機械では動きません"):
        asyncio.run(gpu_runtime.install("llama-cpp", None, options={"backends": ["rocm"]}))


def test_linux_selection_is_unchanged(monkeypatch, tmp_path):
    """目的: Linux で選ぶ配布物と「更新あり」が、Mac 用の有無で変わらないこと。"""
    monkeypatch.setattr(llama, "host", LinuxPlatform())
    monkeypatch.setattr(llama, "data_dir", lambda: tmp_path)
    install(OLD, "vulkan")
    for names in (LINUX_ASSETS, [*LINUX_ASSETS, MAC_ASSET]):
        publish(monkeypatch, names)
        found = asyncio.run(llama.available_update())
        assert found["update_available"] and "note" not in found and found["backends"] == ["vulkan"]
        assets = llama._classify_assets([{"name": name, "size": 1, "download_url": ""} for name in names])
        assert llama._pick_asset(assets, "rocm")["name"] == "llama-linux-rocm-r9700-b13638.tar.gz"
        assert llama._pick_asset(assets, "vulkan")["name"] == "llama-linux-amd-vulkan-b13638.tar.gz"


@pytest.mark.parametrize("platform,accepted,refused", [(MacPlatform(), ["metal"], ["rocm", "vulkan"]),
                                                       (LinuxPlatform(), ["rocm", "vulkan"], ["metal"])])
def test_models_page_installs_only_what_this_host_runs(admin_client, monkeypatch, platform, accepted, refused):
    """目的: Models 画面の「Metal を導入」が Mac で受け付けられ、ほかの OS 用は Job を作る前に断ること。Linux で受ける種類は今と同じこと。
    根拠: 受け口が vulkan と rocm だけで、画面が出す Metal のボタンは必ず 422 になっていた。
    対象: POST /models/llama/install-jobs・/models/llama/switch
    評価: 受けた種類だけが導入に渡る。取得はしない。"""
    from app.models_mgmt import router
    from tests.conftest import CSRF_HEADERS

    monkeypatch.setattr(llama, "host", platform)
    created: list[str] = []
    monkeypatch.setattr(router.jobs, "create", lambda _kind, _title, _run, **_k: created.append(_title) or type("J", (), {"id": "j"})())
    monkeypatch.setattr(llama, "switch_backend", lambda backend: {"backend": backend})
    for path in ("install-jobs", "switch"):
        for backend in accepted:
            assert admin_client.post(f"/api/v1/models/llama/{path}", json={"backend": backend}, headers=CSRF_HEADERS).status_code < 300
        for backend in [*refused, "cuda"]:
            assert admin_client.post(f"/api/v1/models/llama/{path}", json={"backend": backend}, headers=CSRF_HEADERS).status_code == 422
    assert created == [f"llama.cpp 導入: {backend}" for backend in accepted]
