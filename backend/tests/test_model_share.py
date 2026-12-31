"""モデルのフォルダの読み取り専用の共有（app/model_share）の一覧・除外・パスの検査・Range・接続元・設定 API・監査の集約。

目的: 推論ノード（ゲーム用 PC など）が推論 PC のモデルを借りる口で、
(1) 新しく置いたフォルダが何もせずに一覧へ出る
(2) `_`・`.` 始まり・log・venv・incomplete・根の外のリンク・利用者が非公開にしたフォルダは、一覧からも取得からも出ない
(3) `..`・%2e・絶対・NUL・リンクで根の外へ出られない
(4) Range（206・416・複数範囲は 200）・HEAD・ETag が合う
(5) 許可した接続元以外はすぐ閉じる
(6) 設定 API は管理者だけで、危ない根を断り、enabled で unit を動かし、フォルダごとの非公開が一覧と取得の両方に効く
根拠: 2026-12-19 利用者「モデルのフォルダを全部公開で、不要な記録ファイルなどは除く。今後も新しい LLM が追加されるので自動対応」
「公開を取りやめたり、公開したり設定できるように」。認証が無い口なので、除外と根の外へ出さないことが唯一の守り。
対象: file:backend/app/model_share/policy.py, file:backend/app/model_share/server.py, file:backend/app/model_share/api.py, api:PATCH /api/v1/model-share
評価: 実際の ThreadingHTTPServer を 127.0.0.1 の空きポートで起こし、http.client の生の要求で確かめる。
"""
from __future__ import annotations

import hashlib
import http.client
import os
import subprocess
import sys
import threading

import pytest

from app.config import ModelShareConfig
from app.model_share import api as ms_api
from app.model_share import hashcache, policy, settings
from app.model_share.auditlog import Audit
from app.model_share.server import Handler, Server
from tests.conftest import CSRF_HEADERS

DATA = b"0123456789abcdefghij" * 10   # 200 バイト


@pytest.fixture()
def share(tmp_path):
    root = tmp_path / "LLM"
    (root / "modelA").mkdir(parents=True)
    (root / "modelA" / "w.gguf").write_bytes(DATA)
    (root / "modelA" / "run.log").write_text("x")
    (root / "modelA" / "dl.part").write_text("x")
    (root / "modelA" / "dl.incomplete").write_text("x")
    (root / "modelA" / "t.tmp").write_text("x")
    (root / "modelA" / ".hidden").write_text("x")
    (root / "modelA" / "__pycache__").mkdir()
    (root / "modelA" / "__pycache__" / "a.pyc").write_text("x")
    (root / "modelA" / "sub").mkdir()
    (root / "modelA" / "sub" / "deep.bin").write_bytes(b"deep")
    (root / "_docvlm-venv").mkdir()
    (root / "_docvlm-venv" / "x.bin").write_text("x")
    (root / ".cache").mkdir()
    (root / ".cache" / "c.bin").write_text("x")
    (root / "_dl.log").write_text("x")
    (root / "venvdir").mkdir()
    (root / "venvdir" / "pyvenv.cfg").write_text("home = /usr")
    (root / "venvdir" / "lib.bin").write_text("x")
    (root / "modelA" / "nested").mkdir()
    (root / "modelA" / "nested" / "pyvenv.cfg").write_text("x")
    (root / "modelA" / "nested" / "n.bin").write_text("x")
    (root / "refusal-directions").mkdir()
    (root / "refusal-directions" / "r.pt").write_text("secretish")
    (root / "loose.gguf").write_bytes(b"loose")
    outside = tmp_path / "outside.txt"
    outside.write_text("TOPSECRET")
    (root / "modelA" / "escape.link").symlink_to(outside)
    (root / "modelA" / "inside.link").symlink_to(root / "modelA" / "w.gguf")
    (root / "linkdir").symlink_to(tmp_path)
    os.mkfifo(root / "modelA" / "fifo")
    cfg = ModelShareConfig(roots=[str(root)], allowed_peers=["127.0.0.0/8"])
    settings.save(cfg)
    lines: list[str] = []
    srv = Server(("127.0.0.1", 0), Handler, Audit(sink=lines.append))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ctx = type("Ctx", (), {})()
    ctx.root, ctx.port, ctx.lines, ctx.srv, ctx.tmp = root, srv.server_address[1], lines, srv, tmp_path
    yield ctx
    srv.shutdown()
    srv.server_close()
    p = settings.settings_path()
    p.unlink(missing_ok=True)


def req(ctx, path, method="GET", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", ctx.port, timeout=10)
    c.request(method, path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict(r.getheaders()), body


def listing(ctx):
    import json
    st, _, body = req(ctx, "/models.json")
    assert st == 200
    return json.loads(body)


def all_paths(ctx):
    out = []
    for r in listing(ctx)["roots"]:
        for m in r["models"]:
            out += [f["path"] for f in m["files"]]
    return out


def test_default_peers_are_only_this_machine_and_the_tailnet():
    """目的: 認証の無い共有が、設定する前から家の LAN 全体へ開かないようにする。
    評価: 既定の接続元に、手元と tailnet 以外の範囲が無い。
    対象: app.config.ModelShareConfig.allowed_peers
    根拠: 既定に特定の家の LAN の範囲が入っていた（2027-01-01 の点検）。"""
    assert ModelShareConfig().allowed_peers == ["127.0.0.0/8", "100.64.0.0/10", "fd7a:115c:a1e0::/48"]


def test_listing_new_folder_appears_automatically_and_exclusions(share):
    paths = all_paths(share)
    assert sorted(paths) == ["loose.gguf", "modelA/inside.link", "modelA/sub/deep.bin", "modelA/w.gguf"]
    names = [m["name"] for m in listing(share)["roots"][0]["models"]]
    assert "(root)" in names and "modelA" in names
    assert not any(n.startswith(("_", ".")) for n in names)
    (share.root / "modelNew").mkdir()
    (share.root / "modelNew" / "n.gguf").write_bytes(b"n")
    import time
    time.sleep(5.2)     # 一覧の短いキャッシュ（5 秒）が切れたら、設定も再起動も無しで出る
    assert "modelNew/n.gguf" in all_paths(share)


@pytest.mark.parametrize("path", [
    "/files/LLM/_dl.log", "/files/LLM/.cache/c.bin", "/files/LLM/_docvlm-venv/x.bin", "/files/LLM/modelA/run.log",
    "/files/LLM/modelA/dl.part", "/files/LLM/modelA/dl.incomplete", "/files/LLM/modelA/t.tmp", "/files/LLM/modelA/.hidden",
    "/files/LLM/modelA/__pycache__/a.pyc", "/files/LLM/venvdir/lib.bin", "/files/LLM/modelA/nested/n.bin",
    "/files/LLM/modelA/escape.link", "/files/LLM/linkdir/outside.txt", "/files/LLM/refusal-directions/r.pt",
    "/files/LLM/modelA/fifo", "/files/LLM/modelA", "/files/LLM/nosuch", "/files/Other/modelA/w.gguf",
])
def test_excluded_and_missing_are_404(share, path):
    assert req(share, path)[0] == 404


@pytest.mark.parametrize("path", [
    "/files/LLM/../outside.txt", "/files/LLM/%2e%2e/outside.txt", "/files/LLM/%2E%2E/outside.txt", "/files/LLM/modelA/%2e%2e/%2e%2e/outside.txt",
    "/files/LLM/modelA%2f..%2f..%2foutside.txt", "/files/LLM//modelA/w.gguf", "/files//etc/passwd", "/files/LLM/modelA/w.gguf%00",
    "/files/LLM/modelA/w%00.gguf", "/files/LLM/modelA%5cw.gguf", "/sha256/LLM/../outside.txt", "/files/LLM/%ff", "/files/LLM/modelA/",
])
def test_path_attacks_are_refused(share, path):
    st, _, body = req(share, path)
    assert st in (400, 404) and b"TOPSECRET" not in body


def test_absolute_target_and_non_path_refused(share):
    c = http.client.HTTPConnection("127.0.0.1", share.port, timeout=10)
    c.request("GET", "http://evil/files/LLM/modelA/w.gguf")
    assert c.getresponse().status == 400


def test_get_head_etag_and_methods(share):
    st, h, body = req(share, "/files/LLM/modelA/w.gguf")
    assert st == 200 and body == DATA and h["Content-Length"] == "200" and h["Accept-Ranges"] == "bytes"
    sst = os.stat(share.root / "modelA" / "w.gguf")
    assert h["ETag"] == f'"{sst.st_size:x}-{sst.st_mtime_ns:x}"'
    st, h2, body = req(share, "/files/LLM/modelA/w.gguf", "HEAD")
    assert st == 200 and body == b"" and h2["Content-Length"] == "200" and h2["ETag"] == h["ETag"]
    assert req(share, "/files/LLM/modelA/w.gguf", headers={"If-None-Match": h["ETag"]})[0] == 304
    st, h3, _ = req(share, "/files/LLM/modelA/w.gguf", "POST")
    assert st == 405 and h3["Allow"] == "GET, HEAD"
    assert req(share, "/files/LLM/modelA/w.gguf", "DELETE")[0] == 405
    st, _, body = req(share, "/files/LLM/modelA/inside.link")
    assert st == 200 and body == DATA          # 根の中を指すリンクは出る


def test_range(share):
    p = "/files/LLM/modelA/w.gguf"
    st, h, b = req(share, p, headers={"Range": "bytes=0-9"})
    assert st == 206 and b == DATA[:10] and h["Content-Range"] == "bytes 0-9/200" and h["Content-Length"] == "10"
    st, h, b = req(share, p, headers={"Range": "bytes=50-59"})
    assert st == 206 and b == DATA[50:60]
    st, h, b = req(share, p, headers={"Range": "bytes=190-"})
    assert st == 206 and b == DATA[190:] and h["Content-Range"] == "bytes 190-199/200"
    st, h, b = req(share, p, headers={"Range": "bytes=-5"})
    assert st == 206 and b == DATA[-5:]
    st, h, b = req(share, p, headers={"Range": "bytes=150-9999"})
    assert st == 206 and b == DATA[150:]
    st, h, _ = req(share, p, headers={"Range": "bytes=200-"})
    assert st == 416 and h["Content-Range"] == "bytes */200"
    assert req(share, p, headers={"Range": "bytes=5000-6000"})[0] == 416
    st, _, b = req(share, p, headers={"Range": "bytes=0-1,5-6"})
    assert st == 200 and b == DATA                      # 複数範囲は単純に全体
    st, _, b = req(share, p, headers={"Range": "bytes=0-9", "If-Range": '"stale"'})
    assert st == 200 and b == DATA
    assert req(share, p, "HEAD", headers={"Range": "bytes=0-9"})[0] == 206


def test_sha256_sidecar_cache_and_404(share):
    p = "/sha256/LLM/modelA/w.gguf"
    st, _, body = req(share, p)
    assert st == 404 and "hash" in body.decode()
    digest = hashlib.sha256(DATA).hexdigest()
    (share.root / "modelA" / "w.gguf.sha256").write_text(f"{digest}  w.gguf\n")
    st, _, body = req(share, p)
    assert st == 200 and body.decode().split()[0] == digest
    (share.root / "modelA" / "w.gguf.sha256").unlink()
    assert req(share, p)[0] == 404
    from app.model_share.__main__ import cmd_hash
    assert cmd_hash(["LLM/modelA/w.gguf", str(share.root / "modelA" / "sub")]) == 0
    st, _, body = req(share, p)
    assert st == 200 and body.decode().split()[0] == digest
    assert cmd_hash([str(share.root / "_dl.log")]) == 1       # 除外は計算しない
    assert req(share, "/sha256/LLM/modelA/run.log")[0] == 404
    hashcache_path = hashcache._path()
    hashcache_path.unlink(missing_ok=True)


def test_peer_restriction_closes_connection(share):
    settings.save(ModelShareConfig(roots=[str(share.root)], allowed_peers=["10.0.0.0/8"]))
    with pytest.raises((http.client.RemoteDisconnected, ConnectionError)):
        req(share, "/models.json")
    assert any("status=denied" in ln for ln in share.lines)
    settings.save(ModelShareConfig(roots=[str(share.root)], allowed_peers=["127.0.0.0/8"]))
    assert req(share, "/models.json")[0] == 200


def test_hidden_folder_hides_from_listing_and_download(share):
    settings.save(ModelShareConfig(roots=[str(share.root)], allowed_peers=["127.0.0.0/8"], hidden=["LLM/modelA"]))
    assert req(share, "/files/LLM/modelA/w.gguf")[0] == 404
    import time
    time.sleep(5.2)
    assert not any(p.startswith("modelA/") for p in all_paths(share))


def test_custom_exclude_glob(share):
    settings.save(ModelShareConfig(roots=[str(share.root)], allowed_peers=["127.0.0.0/8"], exclude=["*.gguf"]))
    assert req(share, "/files/LLM/modelA/w.gguf")[0] == 404
    assert req(share, "/files/LLM/modelA/sub/deep.bin")[0] == 200


def test_audit_collapses_same_peer_and_path():
    lines, now = [], [0.0]
    a = Audit(sink=lines.append, clock=lambda: now[0])
    for _ in range(50):
        a.record("1.2.3.4", "GET", "/files/R/m/w.gguf", 206, 100)
    assert len(lines) == 1
    a.record("1.2.3.4", "GET", "/files/R/m/other", 200, 1)
    assert len(lines) == 2
    now[0] = 61.0
    a.record("1.2.3.4", "GET", "/files/R/m/w.gguf", 206, 100)
    assert any("collapsed=49" in ln and "bytes=4900" in ln for ln in lines)
    assert "\n" not in lines[0]


def test_root_validation(tmp_path):
    ok = tmp_path / "models"
    ok.mkdir()
    assert policy.validate_root(str(ok)) == str(ok)
    link = tmp_path / "ln"
    link.symlink_to(ok)
    for bad in ["/", "/home", str(os.path.expanduser("~")), os.path.expanduser("~/.ssh"), "/etc", "relative/x", str(tmp_path / "nope"),
                str(link), str(settings.settings_path().parent), str(settings.settings_path().parent.parent)]:
        with pytest.raises(ValueError):
            policy.validate_root(bad)


def test_root_names_disambiguate():
    assert policy.root_names(["/data2tb/LLM", "/data1tb/LLM"]) == ["data2tb-LLM", "data1tb-LLM"]
    assert policy.root_names(["/a/LLM", "/b/other"]) == ["LLM", "other"]


# ---- 設定 API ----

@pytest.fixture()
def units(monkeypatch):
    calls: list[tuple] = []
    state = {"active": False, "installed": True}
    monkeypatch.setattr(ms_api, "unit_installed", lambda: state["installed"])
    monkeypatch.setattr(ms_api, "unit_active", lambda: state["active"])

    def fake(*args):
        calls.append(args)
        if args[0] in ("start", "restart"):
            state["active"] = True
        if args[0] == "stop":
            state["active"] = False
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(ms_api, "_systemctl", fake)
    monkeypatch.setattr(ms_api, "_port_free", lambda p: True)
    yield calls, state
    settings.settings_path().unlink(missing_ok=True)


def test_api_requires_admin(client):
    client.cookies.clear()      # 全体の試験では同じ client が別の試験でログイン済みのことがある
    assert client.get("/api/v1/model-share").status_code in (401, 403)
    assert client.patch("/api/v1/model-share", json={"enabled": True}, headers=CSRF_HEADERS).status_code in (401, 403)


def test_api_roots_validation_and_folders(admin_client, units, tmp_path):
    root = tmp_path / "LLMX"
    (root / "m1").mkdir(parents=True)
    (root / "m1" / "a.gguf").write_bytes(b"abc")
    (root / "m2").mkdir()
    (root / "m2" / "b.gguf").write_bytes(b"abcd")
    for bad in ["/", "/home", os.path.expanduser("~/.ssh"), str(tmp_path / "missing")]:
        r = admin_client.patch("/api/v1/model-share", json={"roots": [bad]}, headers=CSRF_HEADERS)
        assert r.status_code == 422, bad
    link = tmp_path / "lnk"
    link.symlink_to(root)
    assert admin_client.patch("/api/v1/model-share", json={"roots": [str(link)]}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.patch("/api/v1/model-share", json={"allowed_peers": ["nonsense"]}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.patch("/api/v1/model-share", json={"bogus": 1}, headers=CSRF_HEADERS).status_code == 422
    r = admin_client.patch("/api/v1/model-share", json={"roots": [str(root)]}, headers=CSRF_HEADERS)
    assert r.status_code == 200
    body = r.json()
    assert [m["name"] for m in body["roots"][0]["models"]] == ["m1", "m2"] and all(m["public"] for m in body["roots"][0]["models"])
    name = body["roots"][0]["name"]
    r = admin_client.post("/api/v1/model-share/folders", json={"root": name, "name": "m1", "public": False}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and [m["public"] for m in r.json()["roots"][0]["models"]] == [False, True]
    # 一覧（サーバーの一覧）と取得の両方に効く
    cfg = settings.load()
    roots = policy.active_roots(cfg)
    from app.model_share.server import build_listing
    assert [m["name"] for m in build_listing(cfg)["roots"][0]["models"]] == ["m2"]
    with pytest.raises(policy.Denied):
        policy.resolve_file(roots, name, ("m1", "a.gguf"), cfg)
    policy.resolve_file(roots, name, ("m2", "b.gguf"), cfg)
    r = admin_client.post("/api/v1/model-share/folders", json={"root": name, "name": "m1", "public": True}, headers=CSRF_HEADERS)
    assert [m["public"] for m in r.json()["roots"][0]["models"]] == [True, True]
    assert admin_client.post("/api/v1/model-share/folders", json={"root": name, "name": "nosuch", "public": True}, headers=CSRF_HEADERS).status_code == 404


def test_api_default_refusal_directions_hidden_and_can_be_shown(admin_client, units, tmp_path):
    root = tmp_path / "LLMY"
    for d in ("refusal-directions", "other"):
        (root / d).mkdir(parents=True)
        (root / d / "f.bin").write_bytes(b"x")
    r = admin_client.patch("/api/v1/model-share", json={"roots": [str(root)]}, headers=CSRF_HEADERS).json()
    pub = {m["name"]: m["public"] for m in r["roots"][0]["models"]}
    assert pub == {"other": True, "refusal-directions": False}
    name = r["roots"][0]["name"]
    r = admin_client.post("/api/v1/model-share/folders", json={"root": name, "name": "refusal-directions", "public": True}, headers=CSRF_HEADERS).json()
    assert all(m["public"] for m in r["roots"][0]["models"])


def test_api_enabled_runs_unit_and_audits(admin_client, units):
    calls, state = units
    r = admin_client.patch("/api/v1/model-share", json={"enabled": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and calls[-1] == ("start", ms_api.UNIT) and r.json()["status"]["active"] is True
    r = admin_client.patch("/api/v1/model-share", json={"port": 18790}, headers=CSRF_HEADERS)
    assert calls[-1] == ("restart", ms_api.UNIT)
    r = admin_client.patch("/api/v1/model-share", json={"enabled": False}, headers=CSRF_HEADERS)
    assert calls[-1] == ("stop", ms_api.UNIT) and r.json()["status"]["active"] is False
    state["installed"] = False
    assert admin_client.patch("/api/v1/model-share", json={"enabled": True}, headers=CSRF_HEADERS).status_code == 409
    logs = admin_client.get("/api/v1/audit?limit=50&action=model_share.update").json()
    text = str(logs)
    assert "model_share.update" in text


# ---- 切れた接続・上限・取り込み ----

def test_dropped_and_silent_connections_do_not_leak_threads(share, monkeypatch):
    import socket, time
    monkeypatch.setattr(Handler, "timeout", 1)
    big = share.root / "modelA" / "big.bin"
    big.write_bytes(b"x" * (20 * 1024 * 1024))
    base = threading.active_count()
    socks = []
    for _ in range(4):          # 何も送らない接続
        socks.append(socket.create_connection(("127.0.0.1", share.port)))
    for _ in range(4):          # 受け取り始めてすぐ切る接続
        s = socket.create_connection(("127.0.0.1", share.port))
        s.sendall(b"GET /files/LLM/modelA/big.bin HTTP/1.1\r\nHost: x\r\n\r\n")
        s.recv(1000)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")  # RST で切る
        s.close()
    deadline = time.monotonic() + 15        # 混んだ機械では 3 秒で片付かないことがある
    while threading.active_count() > base and time.monotonic() < deadline:
        time.sleep(0.1)
    assert threading.active_count() <= base, "時間切れ・切断のあとにスレッドが残っている"
    for s in socks:
        assert s.recv(10) == b""        # サーバーが閉じた
        s.close()
    assert share.srv._slots._value == share.srv.max_connections
    assert req(share, "/models.json")[0] == 200


def test_connection_cap_returns_503(share, monkeypatch):
    import socket, time
    monkeypatch.setattr(Handler, "timeout", 5)
    share.srv._slots = threading.BoundedSemaphore(2)
    holders = [socket.create_connection(("127.0.0.1", share.port)) for _ in range(2)]
    time.sleep(0.3)
    s = socket.create_connection(("127.0.0.1", share.port))
    assert s.recv(200).startswith(b"HTTP/1.1 503")
    s.close()
    for h in holders:
        h.close()
    time.sleep(0.5)
    assert req(share, "/models.json")[0] == 200


def test_import_sha256_and_invalidation(share, tmp_path):
    from app.model_share.__main__ import cmd_import
    f = share.root / "modelA" / "w.gguf"
    digest = hashlib.sha256(DATA).hexdigest()
    lst = tmp_path / "sums.txt"
    lst.write_text(f"{digest}  {f}\n{'0'*64}  {share.root}/_dl.log\nbroken line\n")
    os.utime(lst, ns=(os.stat(f).st_mtime_ns + 10**9,) * 2)
    assert cmd_import(str(lst)) == 1       # 除外の 1 件を飛ばした
    st, _, body = req(share, "/sha256/LLM/modelA/w.gguf")
    assert st == 200 and body.decode().split()[0] == digest
    f.write_bytes(DATA + b"!")             # 変わったら無効
    assert req(share, "/sha256/LLM/modelA/w.gguf")[0] == 404
    f.write_bytes(DATA)
    os.utime(lst, ns=(1, 1))               # 計算より後に変わったファイルは取り込まない
    assert cmd_import(str(lst)) == 1
    assert req(share, "/sha256/LLM/modelA/w.gguf")[0] == 404
    hashcache._path().unlink(missing_ok=True)


def test_strata_root_is_the_single_exception_and_serves_done_markers(admin_client, units):
    from app.config import data_dir
    base = data_dir() / "models" / "strata" / "models"
    (base / "q" / "main" / "balanced").mkdir(parents=True, exist_ok=True)
    (base / "q" / "main" / "balanced" / "B.gguf").write_bytes(b"gguf")
    (base / "q" / "A.strata").write_bytes(b"a")
    (base / "q" / "A.strata.done").write_text("ok")
    (base / "q" / "A.strata.log").write_text("log")
    assert policy.validate_root("@strata") == str(base)
    with pytest.raises(ValueError):
        policy.validate_root(str(data_dir()))            # data 全体・ほかの下は断る
    with pytest.raises(ValueError):
        policy.validate_root(str(data_dir() / "models"))
    assert policy.root_names(["/data2tb/LLM", "/data1tb/LLM", "@strata"]) == ["data2tb-LLM", "data1tb-LLM", "strata"]
    assert "@strata" in ModelShareConfig().roots
    r = admin_client.patch("/api/v1/model-share", json={"roots": ["@strata"]}, headers=CSRF_HEADERS).json()
    assert r["roots"][0]["name"] == "strata" and r["roots"][0]["valid"] and r["roots"][0]["setting"] == "@strata"
    cfg = settings.load()
    roots = policy.active_roots(cfg)
    for rel in (("q", "A.strata.done"), ("q", "main", "balanced", "B.gguf"), ("q", "A.strata")):
        policy.resolve_file(roots, "strata", rel, cfg)
    with pytest.raises(policy.Denied):
        policy.resolve_file(roots, "strata", ("q", "A.strata.log"), cfg)


# ---- 本当の名前での判定（大文字と小文字・濁点の組み方を区別しないファイルシステム） ----

def _hide(ctx, *hidden, **more):
    settings.save(ModelShareConfig(roots=[str(ctx.root)], allowed_peers=["127.0.0.0/8"], hidden=list(hidden), **more))


def _folding(tmp_path) -> bool:
    (tmp_path / "CaseProbe").write_text("x")
    return (tmp_path / "caseprobe").exists()


def test_hidden_model_is_not_served_under_another_spelling(share):
    """目的: 非公開・除外にしたものを、同じファイルが開く別の書き方で渡さない。公開のものは、本当の名前でそのまま渡す。
    根拠: Mac（APFS）は大文字と小文字・濁点の組み方を区別しない。直す前は名前の一致だけで決めていて、HIDDEN-MODEL で取れた
          （2026-12-23 ルートマップの確認で見つけた。認証の無い口）。
    対象: file:backend/app/model_share/policy.py。
    評価: 大文字小文字・濁点の分解と合成・% の二重の符号化・`..`・資源フォーク・根の名前の違いのどれでも中身が返らない（/files も /sha256 も）。"""
    import unicodedata
    from urllib.parse import quote

    nfc = unicodedata.normalize("NFC", "ガ非公開")
    for name in ("hidden-model", nfc):
        (share.root / name).mkdir()
        (share.root / name / "w.gguf").write_bytes(b"PRIVATE")
        (share.root / name / "w.gguf.sha256").write_text("a" * 64)
    (share.root / "modelA" / "secret.bin").write_bytes(b"PRIVATE")
    _hide(share, "LLM/hidden-model", f"LLM/{nfc}", exclude=["secret.*"])
    nfd = quote(unicodedata.normalize("NFD", nfc))
    for rel in ("hidden-model/w.gguf", "HIDDEN-MODEL/w.gguf", "Hidden-Model/W.GGUF", "%48idden-model/w.gguf", "%2548idden-model/w.gguf",
                f"{quote(nfc)}/w.gguf", f"{nfd}/w.gguf", "modelA/SECRET.bin", "MODELA/secret.BIN", "modelA/../HIDDEN-MODEL/w.gguf",
                "modelA/%2e%2e/HIDDEN-MODEL/w.gguf", "modelA/%252e%252e/HIDDEN-MODEL/w.gguf", "HIDDEN-MODEL/w.gguf/..namedfork/data",
                "HIDDEN-MODEL%2fw.gguf", "./HIDDEN-MODEL/w.gguf", "HIDDEN-MODEL./w.gguf", "hidden\u200b-model/w.gguf"):
        path = quote(rel, safe="/%.")
        for door in ("/files/LLM/", "/files/llm/", "/sha256/LLM/"):
            status, _, body = req(share, door + path)
            assert status in (400, 404) and b"PRIVATE" not in body and b"a" * 64 not in body, door + path
    assert req(share, "/files/LLM/modelA/w.gguf")[2] == DATA
    assert req(share, "/files/LLM/modelA/inside.link")[2] == DATA


def test_links_are_judged_by_the_real_name_of_their_target(share):
    """目的: 公開のフォルダの中のリンクが、別の書き方で非公開のフォルダを指しても渡さない。
    根拠: realpath は大文字と小文字を本当の名前へ直さないので、行き先の文字だけを見ると通る。
    対象: resolve_file・一覧。評価: 書き方を変えたリンク・フォルダのリンク越しでも 404 で、除外に当たる行き先は一覧にも出ない。"""
    (share.root / "hidden-model").mkdir()
    (share.root / "hidden-model" / "w.gguf").write_bytes(b"PRIVATE")
    (share.root / "modelA" / "secret.bin").write_bytes(b"PRIVATE")
    (share.root / "modelA" / "a.link").symlink_to(share.root / "HIDDEN-MODEL" / "w.gguf")
    (share.root / "modelA" / "b.link").symlink_to("../Hidden-Model")
    (share.root / "modelA" / "c.link").symlink_to("SECRET.bin")
    (share.root / "alias").symlink_to("HIDDEN-MODEL")
    _hide(share, "LLM/hidden-model", exclude=["secret.*"])
    for rel in ("modelA/a.link", "modelA/b.link/w.gguf", "modelA/c.link", "alias/w.gguf", "ALIAS/w.gguf"):
        assert req(share, f"/files/LLM/{rel}")[0] == 404, rel
    assert "modelA/c.link" not in all_paths(share)


def test_listing_does_not_name_private_files_through_links(share):
    """目的: 公開のフォルダの中のリンクから、非公開のフォルダや venv にある物の名前と大きさが一覧に出ない。
    根拠: 取得は 404 でも、一覧は行き先の非公開と venv を見ておらず、名前・大きさ・日時が認証なしで見えていた。
    対象: _walk・_walk_file。評価: どちらのリンクも出ず、同じフォルダの中のリンクと、公開のフォルダへのリンクは今までどおり出る。"""
    (share.root / "secret-model").mkdir()
    (share.root / "secret-model" / "w.gguf").write_bytes(b"PRIVATE")
    (share.root / "secret-model" / "own.link").symlink_to("w.gguf")
    (share.root / "modelB").mkdir()
    for name, target in (("private.link", "../secret-model/w.gguf"), ("venv.link", "../venvdir/lib.bin"), ("public.link", "../modelA/w.gguf")):
        (share.root / "modelB" / name).symlink_to(target)
    (share.root / "top.link").symlink_to("secret-model/w.gguf")
    _hide(share, "LLM/secret-model")
    paths = all_paths(share)
    assert {"modelB/public.link", "modelA/inside.link"} <= set(paths)
    assert not {"modelB/private.link", "modelB/venv.link", "top.link"} & set(paths)
    root = policy.active_roots(settings.load())[0]
    hidden = next(item for item in policy.list_root(root, settings.load(), include_hidden=True) if item["name"] == "secret-model")
    assert hidden["file_count"] == 2 and not hidden["public"]      # 設定の画面での数え方は変わらない


def test_settings_written_in_another_spelling_still_hide_on_a_folding_os(share, monkeypatch):
    """目的: 設定の書き方がフォルダの本当の名前と違っても、区別しない OS では非公開が効く。区別する OS（Linux）の当たり方は変えない。
    根拠: 利用者から見れば同じフォルダで、効かないと公開されたままになる。
    対象: name_matches・_hidden_after。評価: folds_case の入切で当たり方が分かれ、公開へ戻すと、違う書き方の設定も外れる。"""
    monkeypatch.setattr(policy.host, "folds_case", True, raising=False)
    _hide(share, "llm/MODELA")
    assert req(share, "/files/LLM/modelA/w.gguf")[0] == 404
    assert ms_api._hidden_after(settings.load(), "LLM", "modelA", True) == []
    monkeypatch.setattr(policy.host, "folds_case", False, raising=False)
    assert req(share, "/files/LLM/modelA/w.gguf")[0] == 200


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限を見ない")
def test_a_folder_that_cannot_be_listed_still_serves_by_exact_name_on_linux(share, monkeypatch):
    """目的: Linux で今まで配れていたもの（名前は並べられないが開けるフォルダ）が、配れなくならない。
    根拠: 本当の名前を調べるために、フォルダの一覧を読むようにした。
    対象: _on_disk。評価: 区別する OS では 200 のまま。区別しない OS では本当の名前が分からないので渡さない。"""
    folder = share.root / "modelA"
    folder.chmod(0o311)
    try:
        monkeypatch.setattr(policy.host, "folds_case", False, raising=False)
        assert req(share, "/files/LLM/modelA/w.gguf")[0] == 200
        monkeypatch.setattr(policy.host, "folds_case", True, raising=False)
        assert req(share, "/files/LLM/modelA/w.gguf")[0] == 404
    finally:
        folder.chmod(0o755)


def test_roots_refuse_the_os_private_places_and_other_spellings(tmp_path, monkeypatch):
    """目的: OS が守る場所（Mac の ~/Library など）と、守る場所の別の書き方を、共有の根にできない。
    根拠: 一覧が Linux の置き場だけで、~/Library（鍵束・自動起動）を根にできた。Files が断る場所（private_paths）と同じ物を使う。
    対象: validate_root。評価: 家の Library・Files の秘密の場所・その親・違う大文字小文字の家と .ssh を断り、普通の置き場は通す。"""
    home = tmp_path / "home"
    for name in ("Library/LaunchAgents", "Library/Other", "Vault/in", ".ssh", "models"):
        (home / name).mkdir(parents=True)
    monkeypatch.setattr(policy.Path, "home", lambda: home)
    monkeypatch.setattr(policy.host, "private_paths", ("Vault/in",), raising=False)
    monkeypatch.setattr(policy.host, "unshared_paths", ("Library",), raising=False)
    bad = [home, home / "Library", home / "Library/LaunchAgents", home / "Library/Other", home / "Vault", home / "Vault/in"]
    if _folding(tmp_path):
        bad += [tmp_path / "HOME", home / ".SSH", home / "LIBRARY/Other"]
    for path in bad:
        with pytest.raises(ValueError):
            policy.validate_root(str(path))
    assert policy.validate_root(str(home / "models")) == str(home / "models")


def test_a_mac_writes_the_unit_itself_when_sharing_is_turned_on(admin_client, monkeypatch, tmp_path):
    """目的: systemd の無い Mac でも、画面から共有を入にできる。
    根拠: Mac の伝達ルートの確認（2026-12-23）で、指示書が無く、名前も launchd の側が断るため、入にできないと分かった。
    対象: file:backend/app/model_share/api.py。評価: 書かれた指示書を launchd の読み替えが受け取れ、本体と同じ Python・設定で動くこと。"""
    from app.platforms import launchd_units

    calls: list[tuple] = []
    monkeypatch.setattr(ms_api.host, "has_systemd", False, raising=False)
    monkeypatch.setattr(ms_api, "user_unit_dir", lambda: tmp_path)
    monkeypatch.setattr(ms_api, "unit_active", lambda: False)
    monkeypatch.setattr(ms_api, "_systemctl", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setenv("CONTROL_DECK_CONFIG", "/tmp/a b/100%.yaml")
    try:
        assert admin_client.get("/api/v1/model-share").json()["status"]["unit_installed"] is True
        assert admin_client.patch("/api/v1/model-share", json={"enabled": True}, headers=CSRF_HEADERS).status_code == 200
    finally:
        settings.settings_path().unlink(missing_ok=True)
    unit = launchd_units.parse((tmp_path / ms_api.UNIT).read_text(encoding="utf-8"))
    assert unit["argv"] == [sys.executable, "-m", "app.model_share", "serve"] and unit["cwd"] == str(ms_api.REPO_ROOT / "backend")
    assert unit["env"] == {"CONTROL_DECK_CONFIG": "/tmp/a b/100%.yaml"} and unit["restart"] == "on-failure"
    assert calls == [("start", ms_api.UNIT)] and launchd_units._NAME.fullmatch(ms_api.UNIT)
