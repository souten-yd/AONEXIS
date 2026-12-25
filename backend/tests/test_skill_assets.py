"""スキルが使う部品（Papercraft の three.js）の置き方・更新・渡し方（設計書 docs/design-skill-system.md 3 章・7.3・段 5。route: skills-asset-fetch）。

目的（何を守るか）:
- 部品は npm の registry（registry.npmjs.org）の 1 つだけから、外への出口の関所経由で取る。registry の sha512（integrity）と合わない・
  配布先が想定と違う・最初の版の sha256 が目録の固定値と違うときは置かない。置いたファイルは読み取り専用。
- 更新は押したときだけ: 隔離へ取り、差分（版・大きさ・sha256・行）と静的な検査（新しく現れた書き方）を見せる。許可するまで入れ替えない。
  要確認は確かめた印が要る。前の版は残り、ハッシュが合えば戻せる。
- 渡すのは本体を書き換えない「見え方」: 雛形の CDN の行が置き場への相対パスに変わり、本体（導入した上流の中身）は無傷。部品を更新・戻すと別の写しができる。
- capture.py が箱で動かないときは、動かないと言う（取得はしない）。
根拠: 利用者の決定 2026-12-02「three.js は版固定で置く。更新ボタンで更新できるように」。外への通信は全部差し替える（本物の取得はしない）。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import tarfile
from dataclasses import replace

import pytest

from app.skills import assets, capture_support, catalog, registry, views
from tests.conftest import CSRF_HEADERS
from tests.test_skill_sources import github  # noqa: F401 - fixture

REF = catalog.BY_ID["papercraft"].ref
CORE_V1, MODULE_V1 = b"// core 1\nconst a = 1;\n", b"import './three.core.js';\nexport const REVISION = '187';\n"
LICENSE = b"MIT License\n"


def _npm_tarball(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    # gzip の頭に入る時刻を固定する。入れたままだと、記録と配布物を作る 2 回が秒をまたいだときだけ指紋が変わり、たまに落ちた（2026-12-25 の Linux の全試験）
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as packed, tarfile.open(fileobj=packed, mode="w") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _package(module: bytes, core: bytes) -> dict[str, bytes]:
    return {"build/three.module.js": module, "build/three.core.js": core, "LICENSE": LICENSE, "package.json": b"{}"}


class FakeNpm:
    """registry.npmjs.org を差し替える。呼ばれた URL・ホストを残す。"""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, tuple]] = []
        self.versions: dict[str, dict[str, bytes]] = {"0.187.0": _package(MODULE_V1, CORE_V1)}
        self.latest = "0.187.0"
        self.tamper_integrity = False
        self.tarball_url = None
        self.license = "MIT"
        self.other = assets.egress.pinned_get_sync          # github の差し替え（先に当たっていれば）へ回す
        monkeypatch.setattr(assets.egress, "pinned_get_sync", self._get)
        sha = {"three.module.js": hashlib.sha256(MODULE_V1).hexdigest(), "three.core.js": hashlib.sha256(CORE_V1).hexdigest(),
               "LICENSE": hashlib.sha256(LICENSE).hexdigest()}
        monkeypatch.setitem(assets.SPECS, "three", replace(assets.THREE, pinned_sha256=sha))

    def _get(self, url, *, hosts, limit, headers=None, timeout=20, max_redirects=5):
        if "registry.npmjs.org" not in url:
            return self.other(url, hosts=hosts, limit=limit, headers=headers, timeout=timeout, max_redirects=max_redirects)
        self.calls.append((url, tuple(hosts)))
        if url.endswith(".tgz"):
            version = url.rsplit("-", 1)[1].removesuffix(".tgz")
            return _npm_tarball(self.versions[version])
        version = self.latest if url.endswith("/latest") else url.rsplit("/", 1)[1]
        if version not in self.versions:
            raise assets.egress.EgressHttpError("404")
        digest = hashlib.sha512(_npm_tarball(self.versions[version])).digest()
        if self.tamper_integrity:
            digest = hashlib.sha512(b"other").digest()
        return json.dumps({"name": "three", "version": version, "license": self.license, "dist": {
            "tarball": self.tarball_url or f"https://registry.npmjs.org/three/-/three-{version}.tgz",
            "integrity": "sha512-" + base64.b64encode(digest).decode()}}).encode()


@pytest.fixture()
def _root(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(assets, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(views, "data_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def npm(monkeypatch, _root):
    return FakeNpm(monkeypatch)


# ---------------------------------------------------------------- 最初の 1 回
def test_pinned_version_is_fetched_once_through_the_gate_and_stored_read_only(npm, _root):
    state = assets.ensure_pinned("three")
    assert state["installed"] and state["version"] == "0.187.0" and state["integrity"] == "ok"
    assert {url.split("/")[2] for url, _ in npm.calls} == {"registry.npmjs.org"}
    assert all(hosts == assets.egress.NPM_REGISTRY for _, hosts in npm.calls)
    folder = _root / "skills" / "assets" / "three" / "versions" / "0.187.0"
    assert sorted(p.name for p in folder.iterdir()) == ["LICENSE", "three.core.js", "three.module.js"]
    assert all(not (p.stat().st_mode & 0o222) for p in folder.iterdir())           # 読み取り専用
    count = len(npm.calls)
    assets.ensure_pinned("three")
    assert len(npm.calls) == count                                                   # 置いてあれば取り直さない


def test_pinned_sha256_mismatch_is_refused(npm, _root):
    npm.versions["0.187.0"] = _package(MODULE_V1 + b"// evil\n", CORE_V1)             # registry とは整合するが、目録の固定値と違う
    with pytest.raises(assets.AssetError, match="固定した値"):
        assets.ensure_pinned("three")
    assert not assets.status("three")["installed"]


def test_registry_integrity_mismatch_and_foreign_tarball_are_refused(npm, _root):
    npm.tamper_integrity = True
    with pytest.raises(assets.AssetError, match="sha512"):
        assets.ensure_pinned("three")
    npm.tamper_integrity = False
    npm.tarball_url = "https://evil.example/three-0.187.0.tgz"
    with pytest.raises(assets.AssetError, match="配布先"):
        assets.ensure_pinned("three")


def test_unknown_asset_and_bad_version_are_rejected(npm):
    with pytest.raises(assets.AssetError):
        assets.status("jquery")
    with pytest.raises(assets.AssetError):
        assets.resolve(assets.THREE, "../../x")


# ---------------------------------------------------------------- 更新（差分・検査・許可・戻す）
def _publish(npm, version: str, module: bytes, core: bytes = CORE_V1):
    npm.versions[version] = _package(module, core)
    npm.latest = version


def test_update_shows_diff_and_installs_only_after_approval_and_can_roll_back(npm, _root):
    assets.ensure_pinned("three")
    _publish(npm, "0.188.0", MODULE_V1.replace(b"187", b"188") + b"export const added = 1;\n")
    found = assets.update("three")
    assert found["state"] == "update" and found["from_version"] == "0.187.0" and found["version"] == "0.188.0"
    assert found["verdict"] == "合格" and found["outside_tested"] is True
    module = next(row for row in found["files"] if row["name"] == "three.module.js")
    assert module["changed"] and module["added_lines"] >= 1 and module["sha256_before"] != module["sha256_after"]
    assert next(row for row in found["files"] if row["name"] == "three.core.js")["changed"] is False
    assert assets.status("three")["version"] == "0.187.0"                             # 許可するまで入れ替わらない
    assert assets.status("three")["candidate"]["version"] == "0.188.0"
    done = assets.approve("three", version="0.188.0", by="admin")
    assert done["version"] == "0.188.0" and done["previous"] == {"version": "0.187.0"} and done["candidate"] is None
    back = assets.rollback("three")
    assert back["version"] == "0.187.0" and back["previous"] == {"version": "0.188.0"}
    assert back["integrity"] == "ok"


def test_new_risky_pattern_needs_acknowledgement_and_a_failed_check_cannot_be_approved(npm, _root):
    assets.ensure_pinned("three")
    _publish(npm, "0.188.0", MODULE_V1 + b"new WebSocket('wss://x');\n")
    found = assets.update("three")
    assert found["verdict"] == "要確認" and any(f["rule"] == "new_pattern" for f in found["findings"])
    with pytest.raises(assets.AssetError, match="acknowledge"):
        assets.approve("three", version="0.188.0")
    assert assets.approve("three", version="0.188.0", acknowledge=True)["version"] == "0.188.0"
    _publish(npm, "0.189.0", b"\xff\xfe binary")
    bad = assets.update("three")
    assert bad["verdict"] == "不合格"
    with pytest.raises(assets.AssetError, match="検査に通らなかった"):
        assets.approve("three", version="0.189.0", acknowledge=True)


def test_update_is_noop_when_current_and_never_downgrades(npm, _root):
    assets.ensure_pinned("three")
    assert assets.update("three")["state"] == "current"
    npm.versions["0.100.0"] = _package(MODULE_V1, CORE_V1)
    npm.latest = "0.100.0"
    assert assets.update("three")["state"] == "current"


def test_quarantine_tampering_is_caught_and_discard_clears_it(npm, _root):
    assets.ensure_pinned("three")
    _publish(npm, "0.188.0", MODULE_V1 + b"//x\n")
    assets.update("three")
    quarantined = _root / "skills" / "assets" / "three" / "quarantine" / "files" / "three.module.js"
    quarantined.chmod(0o644)
    quarantined.write_bytes(b"swapped")
    with pytest.raises(assets.AssetError, match="変わりました"):
        assets.approve("three", version="0.188.0")
    assert assets.discard("three")["candidate"] is None


def test_tampering_after_install_is_detected_and_rollback_refuses_a_broken_previous(npm, _root):
    assets.ensure_pinned("three")
    target = _root / "skills" / "assets" / "three" / "versions" / "0.187.0" / "three.module.js"
    target.chmod(0o644)
    target.write_bytes(b"tampered")
    assert assets.integrity("three") == "mismatch"
    with pytest.raises(assets.AssetError):
        assets.rollback("three")                                                      # 前の版が無い


# ---------------------------------------------------------------- 渡す見え方（本体は無傷）
SKILL_MD = b"---\nname: papercraft\ndescription: paper\nlicense: MIT\n---\n# Papercraft\nBody.\n"
INDEX = (b'<html><script type="importmap">{ "imports": { "three": "https://cdn.jsdelivr.net/npm/three@0.187.0/build/three.module.js", '
         b'"papercraft/": "../../" } }</script></html>')


def _papercraft_archive(index: bytes = INDEX) -> dict[str, bytes]:
    return {"skills/papercraft/SKILL.md": SKILL_MD, "skills/papercraft/assets/templates/popup-3d/index.html": index,
            "skills/papercraft/assets/lib/paperkit-3d.js": b"import * as THREE from 'three';\n"}


def test_install_places_three_and_hands_over_a_rewritten_copy_leaving_the_installed_body_untouched(github, npm, _root):
    entry = catalog.BY_ID["papercraft"]
    github.archives[entry.ref] = _papercraft_archive()
    result = registry.install("papercraft", by="admin")
    assert result["installed"] and result["assets"][0]["version"] == "0.187.0" and result["effective"]
    (path,) = registry.enabled_paths()
    handed = path + "/papercraft"
    page = open(f"{handed}/assets/templates/popup-3d/index.html", encoding="utf-8").read()
    assert "cdn.jsdelivr.net" not in page and '"three": "../../vendor/three/three.module.js"' in page
    assert open(f"{handed}/assets/vendor/three/three.core.js", "rb").read() == CORE_V1
    note = open(f"{handed}/SKILL.md", encoding="utf-8").read()
    assert note.startswith("---\nname: papercraft") and "offline three.js" in note and "ui_check" in note
    body = _root / "skills" / "versions" / "papercraft" / entry.version / "papercraft"
    assert (body / "assets" / "templates" / "popup-3d" / "index.html").read_bytes() == INDEX      # 本体は上流のまま
    assert registry.integrity("papercraft") == "ok"
    import os
    assert not os.access(f"{handed}/assets/vendor/three/three.module.js", os.W_OK)                # 読み取り専用


def test_view_changes_when_three_is_updated_or_rolled_back_and_old_views_are_removed(github, npm, _root):
    github.archives[catalog.BY_ID["papercraft"].ref] = _papercraft_archive()
    registry.install("papercraft", by="admin")
    first = registry.enabled_paths()[0]
    _publish(npm, "0.188.0", MODULE_V1.replace(b"187", b"188"))
    assets.update("three")
    assets.approve("three", version="0.188.0", by="admin")
    second = registry.enabled_paths()[0]
    assert second != first and "r188" not in second
    assert b"188" in open(f"{second}/papercraft/assets/vendor/three/three.module.js", "rb").read()
    assert "newer than the r187" in open(f"{second}/papercraft/SKILL.md", encoding="utf-8").read()
    import os
    assert not os.path.exists(first)
    assets.rollback("three")
    assert b"187" in open(f"{registry.enabled_paths()[0]}/papercraft/assets/vendor/three/three.module.js", "rb").read()


def test_a_template_that_does_not_match_fails_closed_and_a_missing_part_stops_handing_over(github, npm, _root):
    github.archives[catalog.BY_ID["papercraft"].ref] = _papercraft_archive(b"<html>no import map here</html>")
    registry.install("papercraft", by="admin")
    assert registry.enabled_paths() == []                                              # 合わない版は渡さない（黙って CDN のまま渡さない）
    github.archives[catalog.BY_ID["papercraft"].ref] = _papercraft_archive()
    registry.install("papercraft", by="admin")
    assert len(registry.enabled_paths()) == 1
    target = _root / "skills" / "assets" / "three" / "versions" / "0.187.0" / "three.core.js"
    target.chmod(0o644)
    target.write_bytes(b"changed")
    assert registry.status("papercraft")["execution"]["state"] == "asset_mismatch"
    assert registry.enabled_paths() == []


# ---------------------------------------------------------------- capture.py の前提
def test_capture_is_reported_unavailable_when_a_part_is_missing_and_ready_when_all_exist():
    found = {"playwright": False, "numpy": False, "pillow": True, "chrome": True, "ffmpeg": True, "ffprobe": True}
    verdict = capture_support.evaluate(found)
    assert verdict["state"] == "unavailable" and "Python の playwright" in verdict["missing"] and "使えません" in verdict["message"]
    assert capture_support.evaluate({**found, "playwright": True})["state"] == "ready"


def test_capture_probe_failure_is_unknown_not_ready(monkeypatch):
    monkeypatch.setattr(capture_support, "_run_box", lambda: (_ for _ in ()).throw(RuntimeError("podman なし")))
    capture_support._CACHE.clear()
    assert capture_support.probe(refresh=True)["state"] == "unknown"
    capture_support._CACHE.clear()


# ---------------------------------------------------------------- API
def test_api_update_approve_rollback_with_audit(admin_client, github, npm, _root):
    h = CSRF_HEADERS
    github.archives[catalog.BY_ID["papercraft"].ref] = _papercraft_archive()
    registry.install("papercraft", by="admin")
    assert admin_client.get("/api/v1/skills/papercraft/assets/three").json()["version"] == "0.187.0"
    assert admin_client.get("/api/v1/skills/papercraft/assets/jquery").status_code == 404
    _publish(npm, "0.188.0", MODULE_V1 + b"//new\n")
    found = admin_client.post("/api/v1/skills/papercraft/assets/three/update", headers=h).json()
    assert found["state"] == "update" and found["verdict"] == "合格" and "meta" not in found
    assert admin_client.get("/api/v1/skills/papercraft/assets/three").json()["report"]["version"] == "0.188.0"
    assert admin_client.post("/api/v1/skills/papercraft/assets/three/approve", json={"version": "0.199.0"}, headers=h).status_code == 400
    ok = admin_client.post("/api/v1/skills/papercraft/assets/three/approve", json={"version": "0.188.0"}, headers=h)
    assert ok.status_code == 200 and ok.json()["version"] == "0.188.0"
    back = admin_client.post("/api/v1/skills/papercraft/assets/three/rollback", headers=h)
    assert back.json()["version"] == "0.187.0"
    assert admin_client.post("/api/v1/skills/papercraft/assets/three/update", headers={}).status_code in (401, 403)
