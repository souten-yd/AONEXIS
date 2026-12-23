"""目的: ファイル API（一覧・アップロード・書庫・プレビュー・root の閉じ込め）が、範囲外・危険な書庫を拒否して正しく動くこと。
評価: root の外・symlink・root 自身の削除を拒否。アップロード・ダウンロード・再開つき転送が往復する。書庫の作成・展開は traversal・リンク・爆弾を拒否し部分展開を残さない。単一ルートの扱い（strip_root）。メディアは Range 対応で危険な inline を拒否。導入済み Add-on の生成物置き場は assets だけ開く。
対象: feature:files, feature:addons, file:backend/app/files
"""
import io
import stat
import tarfile
import zipfile

import pytest

from tests.conftest import CSRF_HEADERS, _sandbox


def test_roots(admin_client):
    r = admin_client.get("/api/v1/files/roots")
    assert r.status_code == 200
    assert str(_sandbox) in r.json()


def test_mkdir_upload_download_roundtrip(admin_client):
    base = str(_sandbox)
    r = admin_client.post(
        "/api/v1/files/directory", json={"path": f"{base}/docs"}, headers=CSRF_HEADERS
    )
    assert r.status_code == 200
    content = "こんにちは".encode()
    start = {"directory": f"{base}/docs", "filename": "hello.txt", "size": len(content)}
    upload = admin_client.post("/api/v1/files/uploads", json=start, headers=CSRF_HEADERS).json()["id"]
    assert admin_client.put(f"/api/v1/files/uploads/{upload}/chunk?offset=0", content=content, headers=CSRF_HEADERS).status_code == 200
    assert admin_client.post(f"/api/v1/files/uploads/{upload}/complete", headers=CSRF_HEADERS).status_code == 200

    r = admin_client.get(f"/api/v1/files/list?path={base}/docs")
    names = [e["name"] for e in r.json()["entries"]]
    assert "hello.txt" in names

    r = admin_client.get(f"/api/v1/files/download?path={base}/docs/hello.txt")
    assert r.status_code == 200
    assert r.content.decode() == "こんにちは"

    # 上書きは overwrite=true が必要
    r = admin_client.post("/api/v1/files/uploads", json=start, headers=CSRF_HEADERS)
    assert r.status_code in (403, 409), r.text


def test_text_edit(admin_client):
    base = str(_sandbox)
    r = admin_client.put(
        "/api/v1/files/text",
        json={"path": f"{base}/note.md", "content": "# メモ\n"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200
    r = admin_client.get(f"/api/v1/files/text?path={base}/note.md")
    assert r.json()["content"] == "# メモ\n"


def test_rename_copy_move_delete(admin_client):
    base = str(_sandbox)
    admin_client.put(
        "/api/v1/files/text", json={"path": f"{base}/a.txt", "content": "a"}, headers=CSRF_HEADERS
    )
    r = admin_client.patch(
        "/api/v1/files/rename", json={"path": f"{base}/a.txt", "new_name": "b.txt"}, headers=CSRF_HEADERS
    )
    assert r.status_code == 200
    admin_client.post("/api/v1/files/directory", json={"path": f"{base}/dir2"}, headers=CSRF_HEADERS)
    r = admin_client.post(
        "/api/v1/files/copy",
        json={"source": f"{base}/b.txt", "destination_dir": f"{base}/dir2"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200
    r = admin_client.post(
        "/api/v1/files/move",
        json={"source": f"{base}/b.txt", "destination_dir": f"{base}/dir2"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 409  # 同名が既にある
    r = admin_client.request(
        "DELETE", f"/api/v1/files?path={base}/dir2/b.txt", headers=CSRF_HEADERS
    )
    assert r.status_code == 200


def test_outside_root_rejected(admin_client):
    for path in ("/etc/passwd", "/etc/shadow", str(_sandbox / ".." / "escape")):
        r = admin_client.get(f"/api/v1/files/list?path={path}")
        assert r.status_code in (403, 404), path
        r = admin_client.get(f"/api/v1/files/download?path={path}")
        assert r.status_code in (403, 404), path


def test_symlink_escape_rejected(admin_client):
    import os

    link = _sandbox / "evil-link"
    if not link.exists():
        os.symlink("/etc", link)
    r = admin_client.get(f"/api/v1/files/list?path={link}")
    assert r.status_code == 403


def test_root_itself_not_deletable(admin_client):
    r = admin_client.request("DELETE", f"/api/v1/files?path={_sandbox}", headers=CSRF_HEADERS)
    assert r.status_code == 403


def test_viewer_cannot_write(client):
    # 閲覧専用の利用者 ro は前は test_auth.py が作っていた。単独や関門の一部の実行（dev-check）では無くて 401 で落ちたので、
    # ここでも作る（あれば作らない）
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Role, User
    from app.security.passwords import hash_password

    with SessionLocal() as db:
        role = db.execute(select(Role).where(Role.name == "viewer")).scalar_one()
        if not db.execute(select(User).where(User.username == "ro")).scalar_one_or_none():
            db.add(User(username="ro", password_hash=hash_password("viewer-pass-123"), role_id=role.id))
            db.commit()
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "ro", "password": "viewer-pass-123"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200
    r = client.put(
        "/api/v1/files/text",
        json={"path": f"{_sandbox}/x.txt", "content": "x"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 403  # viewer に files.edit はない
    r = client.post(
        "/api/v1/files/archive",
        json={"source": f"{_sandbox}/x.txt", "destination": f"{_sandbox}/x.zip", "format": "zip"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 403
    client.cookies.clear()


def test_trash_restore_and_permanent_delete(admin_client):
    base = str(_sandbox)
    path = f"{base}/trash-me.txt"
    admin_client.put("/api/v1/files/text", json={"path": path, "content": "restore me"}, headers=CSRF_HEADERS)

    r = admin_client.request("DELETE", f"/api/v1/files?path={path}", headers=CSRF_HEADERS)
    assert r.status_code == 200
    assert r.json()["trashed"] is True
    trash_id = r.json()["trash_id"]
    assert not (_sandbox / "trash-me.txt").exists()

    rows = admin_client.get("/api/v1/files/trash").json()
    assert any(row["id"] == trash_id and row["original_path"] == path for row in rows)
    r = admin_client.post(f"/api/v1/files/trash/{trash_id}/restore", headers=CSRF_HEADERS)
    assert r.status_code == 200, r.text
    assert (_sandbox / "trash-me.txt").read_text() == "restore me"

    r = admin_client.request("DELETE", f"/api/v1/files?path={path}", headers=CSRF_HEADERS)
    trash_id = r.json()["trash_id"]
    assert admin_client.delete(f"/api/v1/files/trash/{trash_id}", headers=CSRF_HEADERS).status_code == 200
    assert all(row["id"] != trash_id for row in admin_client.get("/api/v1/files/trash").json())


def test_resumable_upload_roundtrip_and_offset_guard(admin_client):
    base = str(_sandbox)
    content = b"first chunk-second chunk"
    r = admin_client.post(
        "/api/v1/files/uploads",
        json={"directory": base, "filename": "resumable.bin", "size": len(content)},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 201, r.text
    upload_id = r.json()["id"]

    first = content[:11]
    r = admin_client.put(
        f"/api/v1/files/uploads/{upload_id}/chunk?offset=0", content=first, headers=CSRF_HEADERS,
    )
    assert r.status_code == 200, r.text
    assert r.json()["received"] == len(first)
    assert admin_client.get(f"/api/v1/files/uploads/{upload_id}").json()["received"] == len(first)

    # 再送や順序違いでファイルを壊さない
    r = admin_client.put(
        f"/api/v1/files/uploads/{upload_id}/chunk?offset=0", content=b"bad", headers=CSRF_HEADERS,
    )
    assert r.status_code == 403

    r = admin_client.put(
        f"/api/v1/files/uploads/{upload_id}/chunk?offset={len(first)}",
        content=content[len(first):], headers=CSRF_HEADERS,
    )
    assert r.status_code == 200
    r = admin_client.post(f"/api/v1/files/uploads/{upload_id}/complete", headers=CSRF_HEADERS)
    assert r.status_code == 200, r.text
    assert (_sandbox / "resumable.bin").read_bytes() == content
    admin_client.request("DELETE", f"/api/v1/files?path={base}/resumable.bin&permanent=true", headers=CSRF_HEADERS)


def test_resumable_upload_cancel(admin_client):
    r = admin_client.post(
        "/api/v1/files/uploads",
        json={"directory": str(_sandbox), "filename": "cancel.bin", "size": 3},
        headers=CSRF_HEADERS,
    )
    upload_id = r.json()["id"]
    assert admin_client.delete(f"/api/v1/files/uploads/{upload_id}", headers=CSRF_HEADERS).status_code == 204
    assert admin_client.get(f"/api/v1/files/uploads/{upload_id}").status_code == 404


def test_archive_create_and_extract_roundtrip(admin_client):
    source = _sandbox / "archive-source"
    (source / "nested").mkdir(parents=True)
    (source / "hello.txt").write_text("こんにちは", encoding="utf-8")
    (source / "nested" / "data.bin").write_bytes(b"\x00\x01\x02")
    archive = _sandbox / "archive-source.zip"

    response = admin_client.post(
        "/api/v1/files/archive",
        json={"source": str(source), "destination": str(archive), "format": "zip"},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.json()["entries"] == 4
    assert response.json()["format"] == "zip"
    with zipfile.ZipFile(archive) as packed:
        assert "archive-source/hello.txt" in packed.namelist()

    destination = _sandbox / "archive-restored"
    response = admin_client.post(
        "/api/v1/files/extract",
        json={"archive": str(archive), "destination": str(destination)},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert (destination / "archive-source" / "hello.txt").read_text(encoding="utf-8") == "こんにちは"
    assert (destination / "archive-source" / "nested" / "data.bin").read_bytes() == b"\x00\x01\x02"

    tar_path = _sandbox / "archive-source.tar.gz"
    response = admin_client.post(
        "/api/v1/files/archive",
        json={"source": str(source / "hello.txt"), "destination": str(tar_path), "format": "tar.gz"},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    tar_destination = _sandbox / "tar-restored"
    response = admin_client.post(
        "/api/v1/files/extract",
        json={"archive": str(tar_path), "destination": str(tar_destination)},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert (tar_destination / "hello.txt").read_text(encoding="utf-8") == "こんにちは"


def test_archive_extract_rejects_traversal_links_and_bombs_without_partial_output(admin_client):
    from app.files import archives as archive_service

    cases: list[str] = []

    traversal = _sandbox / "unsafe-traversal.zip"
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("../escape.txt", b"escape")
        archive.writestr("..\\escape-win.txt", b"escape")
    cases.append(str(traversal))

    symlink = _sandbox / "unsafe-link.zip"
    with zipfile.ZipFile(symlink, "w") as archive:
        info = zipfile.ZipInfo("outside-link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
    cases.append(str(symlink))

    hardlink = _sandbox / "unsafe-hardlink.tar.gz"
    with tarfile.open(hardlink, "w:gz") as archive:
        info = tarfile.TarInfo("outside-hardlink")
        info.type = tarfile.LNKTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)
    cases.append(str(hardlink))

    bomb = _sandbox / "unsafe-ratio.zip"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("zeros.bin", b"\x00" * (17 * 1024 * 1024))
    cases.append(str(bomb))

    for index, archive_path in enumerate(cases):
        destination = _sandbox / f"unsafe-output-{index}"
        response = admin_client.post(
            "/api/v1/files/extract",
            json={"archive": archive_path, "destination": str(destination)},
            headers=CSRF_HEADERS,
        )
        assert response.status_code == 403, response.text
        assert not destination.exists()
    assert not (_sandbox.parent / "escape.txt").exists()
    assert not (_sandbox.parent / "escape-win.txt").exists()

    source = _sandbox / "unsafe-source-link"
    source.mkdir()
    (source / "outside").symlink_to("/etc/passwd")
    destination = _sandbox / "unsafe-source-link.zip"
    response = admin_client.post(
        "/api/v1/files/archive",
        json={"source": str(source), "destination": str(destination), "format": "zip"},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 403
    assert not destination.exists()

    # 公開直前に同名pathが現れても既存内容を置換しない。
    temporary = _sandbox / ".publish-candidate"
    existing = _sandbox / "publish-existing.zip"
    temporary.write_bytes(b"candidate")
    existing.write_bytes(b"existing")
    try:
        archive_service._publish_noreplace(temporary, existing)
    except FileExistsError:
        pass
    else:
        raise AssertionError("atomic archive publication must not replace an existing path")
    assert existing.read_bytes() == b"existing"
    assert temporary.read_bytes() == b"candidate"


def test_media_preview_supports_range_and_rejects_unsafe_inline_type(admin_client):
    media = _sandbox / "sample.mp4"
    media.write_bytes(b"0123456789")
    response = admin_client.get(
        f"/api/v1/files/preview?path={media}", headers={"Range": "bytes=2-5"},
    )
    assert response.status_code == 206
    assert response.content == b"2345"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert response.headers["content-disposition"].startswith("inline;")
    assert response.headers["x-content-type-options"] == "nosniff"

    unsafe = _sandbox / "unsafe-preview.html"
    unsafe.write_text("<script>alert(1)</script>", encoding="utf-8")
    assert admin_client.get(f"/api/v1/files/preview?path={unsafe}").status_code == 415


def test_archive_inspect_reports_single_root_for_project_zip(admin_client):
    """AIが出力するzipは直下が1フォルダ。配置先名をそこから決められること。"""
    archive = _sandbox / "project-export.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("MyProject/README.md", "# MyProject")
        packed.writestr("MyProject/src/main.py", "print('hi')")

    response = admin_client.post(
        "/api/v1/files/archive/inspect", json={"archive": str(archive)}, headers=CSRF_HEADERS
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["format"] == "zip"
    assert body["entries"] == 2
    assert body["top_level"] == ["MyProject"]
    assert body["single_root"] == "MyProject"


def test_archive_inspect_reports_no_single_root_for_flat_archive(admin_client):
    archive = _sandbox / "flat-export.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("README.md", "# flat")
        packed.writestr("main.py", "print('hi')")

    body = admin_client.post(
        "/api/v1/files/archive/inspect", json={"archive": str(archive)}, headers=CSRF_HEADERS
    ).json()
    assert body["single_root"] is None
    assert body["top_level"] == ["README.md", "main.py"]


def test_archive_inspect_rejects_broken_archive(admin_client):
    broken = _sandbox / "broken.zip"
    broken.write_bytes(b"not a zip at all")
    response = admin_client.post(
        "/api/v1/files/archive/inspect", json={"archive": str(broken)}, headers=CSRF_HEADERS
    )
    assert response.status_code == 403


def test_extract_with_strip_root_places_contents_without_doubling(admin_client):
    """Project/Project/… にならずに配置されること。"""
    archive = _sandbox / "strip-project.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("MyProject/", "")
        packed.writestr("MyProject/README.md", "# MyProject")
        packed.writestr("MyProject/src/main.py", "print('hi')")

    destination = _sandbox / "placed-project"
    response = admin_client.post(
        "/api/v1/files/extract",
        json={"archive": str(archive), "destination": str(destination), "strip_root": True},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert (destination / "README.md").read_text(encoding="utf-8") == "# MyProject"
    assert (destination / "src" / "main.py").read_text(encoding="utf-8") == "print('hi')"
    assert not (destination / "MyProject").exists()


def test_extract_with_strip_root_rejects_multi_root_archive(admin_client):
    archive = _sandbox / "multi-root.tar.gz"
    with tarfile.open(archive, "w:gz") as packed:
        for name in ("a/one.txt", "b/two.txt"):
            data = b"x"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            packed.addfile(info, io.BytesIO(data))

    destination = _sandbox / "multi-root-out"
    response = admin_client.post(
        "/api/v1/files/extract",
        json={"archive": str(archive), "destination": str(destination), "strip_root": True},
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 403
    assert not destination.exists()
    assert not any(destination.parent.glob(".control-deck-extract-*"))


@pytest.fixture()
def addon_library(monkeypatch, tmp_path):
    """導入済みAdd-onと、その生成物置き場を持つ隔離されたdata_dirを作る。"""
    from app.addons import registry
    from app.addons.schema import parse_manifest
    from app.files import service as files
    from tests.test_addon_contract import addon_manifest

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(files, "data_dir", lambda: tmp_path / "data")
    codedev = _sandbox / "preset-codedev"
    codedev.mkdir(exist_ok=True)
    monkeypatch.setattr(files, "codedev_dir", lambda: codedev)
    registry.reset_runtime_state_for_tests()

    assets = tmp_path / "data" / "feature-data" / "fake-addon" / "assets"
    assets.mkdir(parents=True)
    (assets / "generated.wav").write_bytes(b"RIFF")
    secrets = tmp_path / "data" / "feature-data" / "fake-addon" / "credentials.json"
    secrets.write_text("{}", encoding="utf-8")

    def install() -> None:
        registry.install(parse_manifest(addon_manifest()))

    return install, codedev, assets, secrets


def test_presets_list_codedev_and_installed_addon_libraries(admin_client, addon_library):
    install, codedev, assets, _ = addon_library
    install()

    presets = admin_client.get("/api/v1/files/presets").json()
    assert [row["path"] for row in presets] == [str(codedev), str(assets)]
    assert presets[0]["label"] == "CodeDEV"
    assert presets[1]["id"] == "fake-addon"
    assert presets[1]["label"].endswith("ライブラリ")
    # プリセットは許可ルートの一覧ではない。許可ルート自体は絞らない。
    roots = admin_client.get("/api/v1/files/roots").json()
    assert str(_sandbox) in roots
    assert str(_sandbox) not in [row["path"] for row in presets]


def test_addon_library_is_hidden_and_closed_until_the_addon_is_installed(admin_client, addon_library):
    _, _, assets, _ = addon_library

    presets = admin_client.get("/api/v1/files/presets").json()
    assert str(assets) not in [row["path"] for row in presets]
    assert str(assets) not in admin_client.get("/api/v1/files/roots").json()
    assert admin_client.get(f"/api/v1/files/list?path={assets}").status_code == 403


def test_installed_addon_opens_assets_only_not_the_rest_of_its_data(admin_client, addon_library):
    install, _, assets, secrets = addon_library
    install()

    listed = admin_client.get(f"/api/v1/files/list?path={assets}")
    assert listed.status_code == 200, listed.text
    assert [entry["name"] for entry in listed.json()["entries"]] == ["generated.wav"]
    # モデルの重み・実行状態・資格情報が入る親は開けない。
    assert admin_client.get(f"/api/v1/files/list?path={secrets.parent}").status_code == 403
    assert admin_client.get(f"/api/v1/files/download?path={secrets}").status_code == 403
