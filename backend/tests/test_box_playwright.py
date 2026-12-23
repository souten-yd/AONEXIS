"""機能「箱の Python の Playwright」（features/playwright_browsers.py の box_*）と、箱への受け渡し。

目的:
- 取得元の目録（版・sha256・大きさ・https の固定ホスト）が決まっていて、取得は偽物に差し替えて確かめること（本物は落とさない）。
- sha256 が違えば取り込まず、既に入っているものを壊さないこと（.staging へそろえてから入れ替え）。展開は逃げ出し・リンクを拒否すること。
- 導入・更新（版の差分を見せられること）・無効化・有効化・削除が data/tools/box-playwright の中だけで済むこと（他の置き場に触れない）。
- 入っていて有効なときだけ、箱へ読み取り専用でつなぎ PYTHONPATH を渡すこと。入っていない・無効なら argv も環境も変わらない。
  PLAYWRIGHT_BROWSERS_PATH は渡さない（箱の node の E2E とぶつかるため。sitecustomize が Python のプロセスの中だけで向ける）。
- capture_support の判定が、入れたあとに「使える」になること（playwright が見える・ブラウザがある）。
- 機能は自動更新・まとめて導入の対象にならないこと。
根拠: 2026-12-02 利用者「（Papercraft の capture.py が箱で動かない件）アドオンとして Settings で導入でき、利用できるようにして」。
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from app.features import auto_update, registry
from app.features import playwright_browsers as pb
from app.maintenance import sandbox
from app.skills import capture_support


@pytest.fixture(autouse=True)
def linux_host(monkeypatch):
    """この機能は Linux 用（Mac では導入も更新も出さない: test_feature_host_support）。Mac で試験を流しても Linux として確かめる。"""
    from app.features import host_support
    from app.platforms.linux import LinuxPlatform

    monkeypatch.setattr(host_support, "host", LinuxPlatform())


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100755 << 16 if name.endswith("chrome-headless-shell") else 0o100644 << 16   # 実物と同じ（通常ファイル）
            bundle.writestr(info, data)
    return buffer.getvalue()


def _catalog(version: str = "1.0.0"):
    """小さな偽の目録。wheel 1 つ（playwright）とブラウザ 1 つ。"""
    wheel = _zip({"playwright/__init__.py": b"VERSION = '%s'\n" % version.encode()})
    browser = _zip({"chrome-headless-shell-linux64/chrome-headless-shell": b"#!/bin/sh\n"})
    payloads = {"https://files.pythonhosted.org/p.whl": wheel, "https://cdn.playwright.dev/b.zip": browser}
    catalog = {
        "wheels": ({"name": "playwright", "version": version, "size": len(wheel), "hosts": ("files.pythonhosted.org",),
                    "filename": "playwright.whl", "url": "https://files.pythonhosted.org/p.whl",
                    "sha256": hashlib.sha256(wheel).hexdigest()},),
        "browser": {"name": "chromium-headless-shell", "revision": "1", "version": f"{version}.9", "size": len(browser),
                    "url": "https://cdn.playwright.dev/b.zip", "hosts": ("cdn.playwright.dev",),
                    "sha256": hashlib.sha256(browser).hexdigest(), "folder": "chrome-headless-shell-linux64",
                    "executable": "chrome-headless-shell"},
    }
    return catalog, payloads


@pytest.fixture()
def world(tmp_path, monkeypatch):
    catalog, payloads = _catalog()
    monkeypatch.setattr(pb, "BOX_CATALOG", catalog)
    monkeypatch.setattr(pb, "_box_python_ok", lambda: True)
    fetched: list[str] = []

    def fetch(url, destination, max_bytes, hosts):
        fetched.append(url)
        destination.write_bytes(payloads[url])

    root = tmp_path / "data" / "tools" / "box-playwright"
    monkeypatch.setattr(pb, "_data", lambda: tmp_path / "data")
    monkeypatch.setattr(sandbox, "_data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    return {"root": root, "fetch": fetch, "fetched": fetched, "monkeypatch": monkeypatch, "tmp": tmp_path}


def test_catalog_is_pinned_to_https_hosts_with_hashes():
    import re

    wheels = pb.BOX_CATALOG["wheels"]
    assert {w["name"] for w in wheels} == {"playwright", "greenlet", "pyee", "typing-extensions"}
    for item in (*wheels, pb.BOX_CATALOG["browser"]):
        assert item["url"].startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) and item["size"] > 0
        assert item["url"].split("/")[2] in item["hosts"]
    assert {h for w in wheels for h in w["hosts"]} == {"files.pythonhosted.org"}
    assert pb.BOX_CATALOG["browser"]["hosts"] == ("cdn.playwright.dev", "storage.googleapis.com")


def test_install_places_packages_browser_and_state(world):
    status = pb.box_install(world["root"], fetch=world["fetch"])
    root = world["root"]
    assert status["installed"] and status["enabled"] and status["version"] == "1.0.0" and status["diff"] == []
    assert (root / "site-packages" / "playwright" / "__init__.py").is_file()
    assert (root / "browsers" / "chromium_headless_shell-1" / "INSTALLATION_COMPLETE").is_file()
    assert pb._box_browser_exe(root).stat().st_mode & 0o111           # 実行できる
    assert "PLAYWRIGHT_BROWSERS_PATH" in (root / "site-packages" / "sitecustomize.py").read_text()
    assert [p["name"] for p in status["packages"]] == ["playwright", "chromium-headless-shell"] and status["packages"][0]["sha256"]
    assert not any(p.name.startswith(".box-playwright") for p in root.parent.iterdir())     # 作業用の置き場は残らない


def test_hash_mismatch_stops_and_keeps_the_installed_one(world):
    pb.box_install(world["root"], fetch=world["fetch"])
    catalog, payloads = _catalog("2.0.0")
    world["monkeypatch"].setattr(pb, "BOX_CATALOG", catalog)
    payloads["https://files.pythonhosted.org/p.whl"] = _zip({"playwright/__init__.py": b"evil"})

    def fetch(url, destination, max_bytes, hosts):
        destination.write_bytes(payloads[url])

    with pytest.raises(pb.PlaywrightBrowsersError, match="(大きさ|sha256)"):
        pb.box_install(world["root"], fetch=fetch)
    assert pb.box_status(world["root"])["version"] == "1.0.0"          # 前の版のまま壊れていない
    assert "VERSION = '1.0.0'" in (world["root"] / "site-packages" / "playwright" / "__init__.py").read_text()
    assert not (world["root"].parent / ".box-playwright.staging").exists()


def test_unsafe_archive_is_rejected(world):
    evil = _zip({"../escape.py": b"x"})
    catalog, _ = _catalog()
    catalog["wheels"][0].update(sha256=hashlib.sha256(evil).hexdigest(), size=len(evil))
    world["monkeypatch"].setattr(pb, "BOX_CATALOG", catalog)
    with pytest.raises(pb.PlaywrightBrowsersError, match="パス"):
        pb.box_install(world["root"], fetch=lambda url, dest, mx, hosts: dest.write_bytes(evil))
    assert not world["root"].exists() and not (world["tmp"] / "data" / "tools" / "escape.py").exists()


def test_update_shows_the_version_diff_then_aligns(world):
    pb.box_install(world["root"], fetch=world["fetch"])
    catalog, payloads = _catalog("1.1.0")
    world["monkeypatch"].setattr(pb, "BOX_CATALOG", catalog)
    diff = pb.box_status(world["root"])["diff"]
    assert {"name": "playwright", "from": "1.0.0", "to": "1.1.0"} in diff and len(diff) == 2
    pb.box_install(world["root"], fetch=lambda url, dest, mx, hosts: dest.write_bytes(payloads[url]))
    after = pb.box_status(world["root"])
    assert after["version"] == "1.1.0" and after["diff"] == []


def test_disable_keeps_files_but_stops_mounting_and_env(world):
    pb.box_install(world["root"], fetch=world["fetch"])
    assert world["root"] in sandbox._tool_dirs() and sandbox._playwright_env() == {"PYTHONPATH": str(world["root"] / "site-packages")}
    status = pb.box_set_enabled(False, world["root"])
    assert status["installed"] and not status["enabled"] and world["root"].is_dir()
    assert world["root"] not in sandbox._tool_dirs() and sandbox._playwright_env() == {}
    pb.box_install(world["root"], fetch=world["fetch"])                 # 更新しても無効のまま
    assert not pb.box_status(world["root"])["enabled"]
    assert pb.box_set_enabled(True, world["root"])["enabled"]


def test_nothing_is_added_to_a_box_when_not_installed(world):
    assert sandbox._playwright_env() == {} and world["root"] not in sandbox._tool_dirs()
    assert "PLAYWRIGHT_BROWSERS_PATH" not in pb.box_env(world["root"])


def test_cli_and_opencode_boxes_receive_the_python_path(world):
    pb.box_install(world["root"], fetch=world["fetch"])
    import inspect

    from app.integrations.opencode import provider
    from app.maintenance import cli_box

    for module in (provider, cli_box, sandbox):
        assert "_playwright_env()" in inspect.getsource(module)
    argv = sandbox.container_argv(["true"], workdir=world["tmp"], writable=[world["tmp"]], env=sandbox._playwright_env(), network="none")
    assert f"{world['root']}:{world['root']}:ro" in argv and f"PYTHONPATH={world['root'] / 'site-packages'}" in argv


def test_uninstall_removes_only_its_own_folder(world):
    other = world["tmp"] / "data" / "cache" / "ms-playwright"
    other.mkdir(parents=True)
    (other / "keep").write_text("x")
    pb.box_install(world["root"], fetch=world["fetch"])
    pb.box_uninstall(world["root"])
    assert not world["root"].exists() and (other / "keep").is_file()
    with pytest.raises(pb.PlaywrightBrowsersError, match="管理領域の外"):
        pb.box_uninstall(world["tmp"])
    with pytest.raises(pb.PlaywrightBrowsersError, match="入っていません"):
        pb.box_set_enabled(False, world["root"])


def test_registry_feature_lifecycle_and_exclusions(world, monkeypatch):
    spec = registry.FEATURES["box-playwright"]
    assert spec["kind"] == "box-playwright" and registry.category("box-playwright") == "cli"
    assert registry.status("box-playwright")["installed"] is False
    original = pb.box_install
    monkeypatch.setattr(pb, "box_install", lambda *a, **k: original(world["root"], fetch=world["fetch"]))
    registry.install("box-playwright")
    state = registry.status("box-playwright")
    assert state["installed"] and state["enabled"] and state["version"] == "1.0.0" and not state["managed"]   # 差分なし＝更新の入口なし
    assert registry.disable("box-playwright")["enabled"] is False
    assert registry.enable("box-playwright")["enabled"] is True
    newer, _payloads = _catalog("1.1.0")
    monkeypatch.setattr(pb, "BOX_CATALOG", newer)
    assert registry.status("box-playwright")["managed"] is True                 # 版の差分がある＝更新の入口
    assert "box-playwright" not in {item["id"] for item in auto_update.targets()}   # でも自動では更新しない
    assert not registry.uninstall("box-playwright")["installed"]


def test_capture_support_becomes_ready_when_python_playwright_is_visible():
    gone = capture_support.evaluate({"playwright": False, "chrome": True, "ffmpeg": True, "ffprobe": True})
    assert gone["state"] == "unavailable" and "箱の Python の Playwright" in gone["message"]
    ok = capture_support.evaluate({"playwright": True, "chrome": True, "ffmpeg": True, "ffprobe": True})
    assert ok["state"] == "ready"
    capture_support._CACHE["value"] = {"at": 0, "result": {}}
    capture_support.forget()
    assert capture_support._CACHE == {}
