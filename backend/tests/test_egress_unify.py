"""外への HTTP の出口を egress の 1 か所へ寄せたことの試験（2026-11-29 利用者「ルート・機能・ゲートウェイの統合も最適化して適用して」）。

目的:
- Workflow の http.request・ダウンロード・webhook ノードと通知の Webhook が、内部のアドレス（ループバック・プライベート・
  リンクローカル＝クラウドのメタデータ）へ届かないこと。リダイレクトで内部へ向かう先も断つこと。
- 秘密の会話のスコープ（守るデータの実行も同じスコープ）では、通信の前に止まること。
- LAN の機器を呼ぶ正当な使い方は、管理者の設定（egress.lan_allowed_hosts）だけが許し、ワークフローの定義では広げられないこと。
  設定でもループバック・メタデータ・公開の範囲（0.0.0.0/0）は許せないこと。
- 外部の正当な宛先は通ること。
- 取得先が決まっているもの（GitHub・Hugging Face・Docker Hub）は、https・許可ホストだけ。リダイレクトの各段も検査すること。
外へは出ない（相手はローカルの試験サーバー・MockTransport。名前の解決は差し替え）。

根拠: 2026-11-29 利用者「ルートマップの安全最適化及び処理最適化」。docs/route-consolidation.md §7、`./deck.sh route-verify` の KNOWN_GAPS（高: nodes の http 系 3 ノード・中: 通知の Webhook）。
"""
from __future__ import annotations

import asyncio
import http.server
import threading

import httpx
import pytest

from app.security import offline
from app.web_collector import egress
from app.workflows import nodes


class _Handler(http.server.BaseHTTPRequestHandler):
    routes: dict = {}
    posts: list = []

    def _send(self):
        status, headers, body = self.routes.get(self.path, (404, {}, b"not found"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._send()

    def do_POST(self):  # noqa: N802
        self.posts.append((self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self._send()

    def log_message(self, *args):
        pass


@pytest.fixture()
def server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _Handler.routes, _Handler.posts = {}, []
    yield httpd.server_address[1]
    httpd.shutdown()


@pytest.fixture()
def public_site(server, monkeypatch):
    """ext.example を「公開の名前」とみなし、試験サーバー（127.0.0.1）へ向ける。それ以外の内部のアドレスは本物の検査のまま。"""
    policy = egress.Policy(ports=frozenset({server, 80}), resolver_override={"ext.example": ["127.0.0.1"]},
                           allow_networks=("127.0.0.1/32",))
    monkeypatch.setattr(egress, "configured_lan_policy", lambda: policy)
    return server


def run(coro):
    return asyncio.run(coro)


INTERNAL_URLS = ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://10.0.0.5/",
                 "http://192.168.1.10/", "http://localhost/", "http://[::ffff:127.0.0.1]/", "http://[fec0::1]/", "http://[64:ff9b::7f00:1]/"]


# ---- Workflow のノード ----
@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_http_request_node_refuses_internal_addresses(url):
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_http_request({"url": url}, {}))


@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_webhook_node_refuses_internal_addresses(url):
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_webhook({"url": url, "message": "x"}, {}))


@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_download_node_refuses_internal_addresses(url, tmp_path, monkeypatch):
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: tmp_path / "out.bin")
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_http_download({"url": url, "path": "x"}, {}))
    assert not (tmp_path / "out.bin").exists()


def test_http_request_node_refuses_redirect_to_internal(public_site):
    """外部（公開とみなす名前）が 302 でクラウドのメタデータへ向けても、各段の検査で断つ。以前は follow_redirects=True で届いた。"""
    _Handler.routes["/r"] = (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, b"")
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_http_request({"url": f"http://ext.example:{public_site}/r"}, {}))


def test_download_node_refuses_redirect_to_internal(public_site, tmp_path, monkeypatch):
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: tmp_path / "out.bin")
    _Handler.routes["/r"] = (307, {"Location": "http://192.168.0.1/secret"}, b"")
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_http_download({"url": f"http://ext.example:{public_site}/r", "path": "x"}, {}))
    assert not (tmp_path / "out.bin").exists()


def test_http_request_node_follows_safe_redirect_and_returns_body(public_site):
    _Handler.routes["/r"] = (302, {"Location": f"http://ext.example:{public_site}/ok"}, b"")
    _Handler.routes["/ok"] = (200, {}, b"hello")
    out = run(nodes.node_http_request({"url": f"http://ext.example:{public_site}/r"}, {}))
    assert out["status_code"] == 200 and out["body"] == "hello" and out["ok"] is True


def test_http_request_post_becomes_get_on_303(public_site):
    _Handler.routes["/p"] = (303, {"Location": f"http://ext.example:{public_site}/done"}, b"")
    _Handler.routes["/done"] = (200, {}, b"done")
    out = run(nodes.node_http_request({"url": f"http://ext.example:{public_site}/p", "method": "POST", "body": "a=1"}, {}))
    assert out["body"] == "done"
    assert _Handler.posts and _Handler.posts[0][0] == "/p"      # 最初の POST だけ。辿った先は GET


def test_webhook_node_posts_to_external(public_site):
    _Handler.routes["/hook"] = (200, {}, b"ok")
    out = run(nodes.node_webhook({"url": f"http://ext.example:{public_site}/hook", "message": "hi"}, {}))
    assert out == {"status_code": 200, "ok": True}
    assert _Handler.posts[0][0] == "/hook" and b"hi" in _Handler.posts[0][1]


def test_webhook_node_does_not_follow_redirects(public_site):
    _Handler.routes["/hook"] = (302, {"Location": "http://169.254.169.254/x"}, b"")
    out = run(nodes.node_webhook({"url": f"http://ext.example:{public_site}/hook", "message": "hi"}, {}))
    assert out["status_code"] == 302 and out["ok"] is True


def test_download_node_saves_external_file(public_site, tmp_path, monkeypatch):
    dest = tmp_path / "sub" / "out.bin"
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: dest)
    _Handler.routes["/f"] = (200, {}, b"x" * 1000)
    out = run(nodes.node_http_download({"url": f"http://ext.example:{public_site}/f", "path": "x"}, {}))
    assert out["bytes"] == 1000 and dest.read_bytes() == b"x" * 1000


@pytest.mark.parametrize("call", ["request", "webhook", "download"])
def test_nodes_stop_in_confidential_scope(call, public_site, tmp_path, monkeypatch):
    """秘密の会話・守るデータの実行（同じスコープ）では、通信の前に止まる。サーバーには届かない。"""
    monkeypatch.setattr("app.files.service.resolve", lambda *a, **k: tmp_path / "out.bin")
    _Handler.routes["/x"] = (200, {}, b"x")
    url = f"http://ext.example:{public_site}/x"
    node = {"request": lambda: nodes.node_http_request({"url": url}, {}),
            "webhook": lambda: nodes.node_webhook({"url": url, "message": "m"}, {}),
            "download": lambda: nodes.node_http_download({"url": url, "path": "x"}, {})}[call]
    with offline.confidential_scope(), pytest.raises(nodes.NodeError, match="秘密の会話"):
        run(node())
    assert _Handler.posts == []
    assert not (tmp_path / "out.bin").exists()


def test_node_config_cannot_widen_the_lan_allowlist():
    """ノードの設定（利用者・LLM が書く）に allow_lan などを足しても、内部へは出られない。許可は管理者の設定だけ。"""
    with pytest.raises(nodes.NodeError, match="内部のアドレス"):
        run(nodes.node_http_request({"url": "http://192.168.1.10/", "allow_lan": True, "allow_hosts": ["192.168.1.10"]}, {}))


# ---- 通知の Webhook ----
@pytest.mark.parametrize("url", INTERNAL_URLS)
def test_notification_webhook_refuses_internal_addresses(url):
    from app.alerts import notify

    assert run(notify.send_notification("generic", url, "t", "m")) is False


def test_notification_webhook_reaches_external_and_not_in_secret_scope(public_site):
    from app.alerts import notify

    _Handler.routes["/hook"] = (200, {}, b"ok")
    url = f"http://ext.example:{public_site}/hook"
    assert run(notify.send_notification("discord", url, "t", "m")) is True
    assert len(_Handler.posts) == 1
    with offline.confidential_scope():
        assert run(notify.send_notification("discord", url, "t", "m")) is False
    assert len(_Handler.posts) == 1


def test_notification_webhook_does_not_follow_redirect_to_internal(public_site):
    from app.alerts import notify

    _Handler.routes["/hook"] = (302, {"Location": "http://169.254.169.254/x"}, b"")
    assert run(notify.send_notification("slack", f"http://ext.example:{public_site}/hook", "t", "m")) is True   # 302 は <400。辿らない
    assert len(_Handler.posts) == 1


# ---- LAN の許可（管理者の設定） ----
def test_lan_policy_allows_only_listed_lan_hosts():
    policy = egress.lan_policy(["192.168.1.0/24", "nas.local"])
    policy = egress.Policy(**{**policy.__dict__, "resolver_override": {"nas.local": ["192.168.1.5"], "evil.local": ["10.1.1.1"],
                                                                         "rebind.local": ["127.0.0.1"]}})
    nas = egress.lan_policy(["192.168.1.0/24", "nas.local", "rebind.local"])
    nas = egress.Policy(**{**nas.__dict__, "resolver_override": policy.resolver_override})
    assert run(egress.resolve_public("192.168.1.7", 8080, nas)) == ["192.168.1.7"]      # CIDR の中。ポートは問わない
    assert run(egress.resolve_public("nas.local", 8123, nas)) == ["192.168.1.5"]        # 名前（解決先が LAN）
    with pytest.raises(egress.EgressRejected, match="内部のアドレス"):
        run(egress.resolve_public("evil.local", 80, nas))        # 許していない名前
    with pytest.raises(egress.EgressRejected, match="内部のアドレス"):
        run(egress.resolve_public("192.168.2.7", 80, nas))       # 許していない範囲
    with pytest.raises(egress.EgressRejected, match="内部のアドレス"):
        run(egress.resolve_public("rebind.local", 80, nas))      # 名前を許しても、ループバックへ解決されるものは通さない


def test_lan_policy_cannot_open_loopback_metadata_or_everything():
    policy = egress.lan_policy(["127.0.0.1", "127.0.0.0/8", "169.254.169.254", "169.254.0.0/16", "0.0.0.0/0", "8.8.8.8/32", "::/0"])
    assert policy.allow_networks == ()
    for address in ("127.0.0.1", "169.254.169.254", "10.0.0.1"):
        with pytest.raises(egress.EgressRejected):
            run(egress.resolve_public(address, 80, policy))


def test_lan_policy_does_not_widen_ports_for_public_hosts():
    policy = egress.lan_policy(["192.168.1.0/24"])
    policy = egress.Policy(**{**policy.__dict__, "resolver_override": {"pub.example": ["8.8.8.8"]}})
    assert run(egress.resolve_public("pub.example", 443, policy)) == ["8.8.8.8"]
    with pytest.raises(egress.EgressRejected, match="ポート"):
        run(egress.resolve_public("pub.example", 8080, policy))


def test_empty_lan_policy_equals_default():
    assert egress.lan_policy([]) == egress.DEFAULT_POLICY


def test_config_lan_allowed_hosts_is_validated(monkeypatch):
    from app.config import EgressConfig

    assert EgressConfig().lan_allowed_hosts == []
    assert EgressConfig(lan_allowed_hosts=["192.168.1.0/24", "NAS.local"]).lan_allowed_hosts == ["192.168.1.0/24", "nas.local"]
    with pytest.raises(ValueError):
        EgressConfig(lan_allowed_hosts=["http://nas.local/ x"])


def test_configured_lan_policy_reads_admin_config(monkeypatch):
    from app import config

    cfg = config.Config(egress=config.EgressConfig(lan_allowed_hosts=["192.168.1.10"]))
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    assert run(egress.resolve_public("192.168.1.10", 8080, egress.configured_lan_policy())) == ["192.168.1.10"]


# ---- 共通のリダイレクトの判定 ----
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_target_resolves_relative_location(status):
    response = httpx.Response(status, headers={"Location": "/next?a=1"})
    assert egress.redirect_target("https://a.example/x/y", response) == "https://a.example/next?a=1"


def test_redirect_target_ignores_non_redirects():
    assert egress.redirect_target("https://a/", httpx.Response(200, headers={"Location": "/x"})) is None
    assert egress.redirect_target("https://a/", httpx.Response(302)) is None
    assert egress.redirect_location("https://a/b", 304, {"location": "/x"}) is None
    assert egress.redirect_location("https://a/b", 301, {"location": "/x"}) == "https://a/x"


# ---- 取得先が決まっているもの ----
def _mock_sync(monkeypatch, handler):
    monkeypatch.setattr(egress, "guarded_sync_client",
                        lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), timeout=kw.get("timeout", 20)))


def test_pinned_get_sync_requires_https_and_allowed_host():
    with pytest.raises(egress.EgressRejected):
        egress.pinned_get_sync("http://api.github.com/x", hosts=egress.GITHUB_API, limit=100)
    with pytest.raises(egress.EgressRejected):
        egress.pinned_get_sync("https://evil.example/x", hosts=egress.GITHUB_API, limit=100)
    with pytest.raises(egress.EgressRejected):
        egress.pinned_get_sync("https://api.github.com.evil.example/x", hosts=egress.GITHUB_API, limit=100)


def test_pinned_get_sync_checks_every_redirect_hop(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        return httpx.Response(200, content=b"never")

    _mock_sync(monkeypatch, handler)
    with pytest.raises(egress.EgressRejected, match="許可していない取得先"):
        egress.pinned_get_sync("https://api.github.com/r", hosts=egress.GITHUB_API, limit=100)
    assert seen == ["https://api.github.com/r"]        # 許可の外へは要求を出していない


def test_pinned_get_sync_follows_to_allowed_cdn_and_enforces_limit(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "github.com":
            return httpx.Response(302, headers={"Location": "https://objects.githubusercontent.com/f"})
        return httpx.Response(200, content=b"y" * 50)

    _mock_sync(monkeypatch, handler)
    assert egress.pinned_get_sync("https://github.com/f", hosts=egress.GITHUB_DOWNLOAD, limit=100) == b"y" * 50
    with pytest.raises(egress.EgressRejected, match="上限"):
        egress.pinned_get_sync("https://github.com/f", hosts=egress.GITHUB_DOWNLOAD, limit=10)


def test_pinned_get_sync_http_error_is_oserror(monkeypatch):
    _mock_sync(monkeypatch, lambda request: httpx.Response(404))
    with pytest.raises(OSError) as info:
        egress.pinned_get_sync("https://api.github.com/x", hosts=egress.GITHUB_API, limit=10)
    assert isinstance(info.value, egress.EgressHttpError) and info.value.status == 404


def test_pinned_get_sync_stops_in_confidential_scope(monkeypatch):
    called = []
    _mock_sync(monkeypatch, lambda request: called.append(1) or httpx.Response(200, content=b"x"))
    with offline.confidential_scope(), pytest.raises(offline.ExternalResearchBlocked):
        egress.pinned_get_sync("https://api.github.com/x", hosts=egress.GITHUB_API, limit=10)
    assert called == []


def test_pinned_client_checks_redirect_hops(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"Location": "https://cdn-lfs.hf.co/blob"})
        if request.url.host == "cdn-lfs.hf.co":
            return httpx.Response(302, headers={"Location": "https://evil.example/x"})
        return httpx.Response(200, content=b"never")

    monkeypatch.setattr(egress, "guarded_transport", lambda policy=None: httpx.MockTransport(handler))

    async def go():
        async with egress.pinned_client(egress.HF_HOSTS) as client:
            await client.get("https://huggingface.co/a")

    with pytest.raises(egress.EgressRejected):
        run(go())
    assert seen == ["huggingface.co", "cdn-lfs.hf.co"]


def test_hf_search_client_is_pinned_to_hugging_face(monkeypatch):
    """検索の「次のページ」の URL が別のホストでも、トークンつきの要求は出ない。"""
    from app.models_mgmt import hf

    seen = []
    monkeypatch.setattr(egress, "guarded_transport", lambda policy=None: httpx.MockTransport(
        lambda request: seen.append(request.url.host) or httpx.Response(200, json=[])))

    async def go():
        async with hf._client(10, follow=True) as client:
            await client.get("https://huggingface.co/api/models")
            with pytest.raises(egress.EgressRejected):
                await client.get("https://evil.example/next")

    run(go())
    assert seen == ["huggingface.co"]


def test_private_ok_policy_for_hub_and_health_blocks_only_metadata():
    policy = egress.PRIVATE_OK_POLICY
    assert egress.resolve_public_sync("127.0.0.1", 8787, policy) == ["127.0.0.1"]
    assert egress.resolve_public_sync("192.168.1.9", 8123, policy) == ["192.168.1.9"]
    for address in ("169.254.169.254", "0.0.0.0"):
        with pytest.raises(egress.EgressRejected, match="内部のアドレス"):
            egress.resolve_public_sync(address, 80, policy)


def test_private_ok_policy_is_not_external_but_public_is_stopped_in_secret_scope():
    with offline.confidential_scope():
        assert egress.resolve_public_sync("127.0.0.1", 8787, egress.PRIVATE_OK_POLICY) == ["127.0.0.1"]
        with pytest.raises(offline.ExternalResearchBlocked):
            egress.resolve_public_sync("8.8.8.8", 443, egress.PRIVATE_OK_POLICY)


def test_pinned_get_sync_reads_a_streamed_body_that_arrives_after_the_headers(monkeypatch):
    """本文が後から流れてくる（読み込み済みでない）応答も最後まで読める。
    根拠: 2026-11-29 本番。後始末の入れ物を捨てて応答が閉じられ、GitHub の Release の確認が 200 なのに StreamClosed で失敗し、
    本体・Strata・Radiance・Maya の更新の確認と Add-on の取得が止まった。content= の応答（読み込み済み）では起きないので見逃していた。"""
    import gc

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            gc.collect()                       # 捨てられた後始末があれば、ここで回収されて応答が閉じられる
            yield b'{"tag_name": '
            yield b'"ControlDeck_v1.0"}'

    _mock_sync(monkeypatch, lambda request: httpx.Response(200, stream=Body()))
    body = egress.pinned_get_sync("https://api.github.com/r", hosts=egress.GITHUB_API, limit=1000)
    assert body == b'{"tag_name": "ControlDeck_v1.0"}'


# ---- ファイルに置く取得（web_collector/download.py。機能ごとの書き写しを 1 つにした。2026-12-23） ----

def test_pinned_download_sync_keeps_the_gate_and_the_limit(monkeypatch, tmp_path):
    """上限つきで流して書く取得が、宛先の検査（https・許可ホスト）を通り、大きすぎれば止まり、既にある物を黙って上書きしないこと。"""
    from app.web_collector import download

    _mock_sync(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 10))
    url, hosts = "https://github.com/a/b", egress.GITHUB_DOWNLOAD
    out = tmp_path / "f"
    assert download.pinned_download_sync(url, out, hosts=hosts, limit=10) == 10 and out.read_bytes() == b"x" * 10
    with pytest.raises(FileExistsError):
        download.pinned_download_sync(url, out, hosts=hosts, limit=10)
    download.pinned_download_sync(url, out, hosts=hosts, limit=10, overwrite=True)
    with pytest.raises(download.TooLarge):
        download.pinned_download_sync(url, tmp_path / "big", hosts=hosts, limit=9)
    for bad in ("http://github.com/a", "https://example.com/a"):
        with pytest.raises(egress.EgressRejected):
            download.pinned_download_sync(bad, tmp_path / "bad", hosts=hosts, limit=10)


def test_pinned_download_places_a_file_only_after_size_and_sha256_match(tmp_path):
    """非同期の取得は、大きさと SHA-256 が合ったときだけ置き、失敗しても前の物と途中の物を残さない・壊さないこと。"""
    import hashlib

    from app.web_collector import download

    body = b"model"
    good = hashlib.sha256(body).hexdigest()
    target, part = tmp_path / "d" / "m.bin", tmp_path / "d" / "m.bin.part"

    async def fetch(size, sha256, status=200):
        transport = httpx.MockTransport(lambda request: httpx.Response(status, content=body))
        async with httpx.AsyncClient(transport=transport) as client:
            return await download.pinned_download(client, "https://huggingface.co/x", target, part, size=size, sha256=sha256, on_chunk=seen.append)

    seen: list[int] = []
    assert run(fetch(5, good)) == good and target.read_bytes() == body and sum(seen) == 5
    assert run(fetch(5, "")) == good                       # 上流に値が無いときは大きさだけ照合し、計算値を返す
    target.write_bytes(b"old")
    for args in ((4, good), (5, "0" * 64)):
        with pytest.raises(download.Mismatch):
            run(fetch(*args))
    with pytest.raises(httpx.HTTPStatusError):
        run(fetch(5, good, 500))
    assert target.read_bytes() == b"old" and not part.exists()
