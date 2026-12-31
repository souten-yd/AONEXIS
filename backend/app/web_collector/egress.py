"""外部への接続の出口。**名前を解決 → 全アドレスを検査 → 検査した IP にそのまま接続** を 1 か所で行う。

検査の後で HTTP クライアントが別に名前解決すると、DNS rebinding で内部のアドレスへ届く
（CVE-2026-55391 と同型。docs/research-web-collector.md §3）。httpcore のネットワークバックエンドを差し替え、
接続そのものを検査済みの IP に固定する。TLS の SNI と Host は元の名前のまま（httpcore が上の層で付ける）。

HTTP の取得（fetch.py）とブラウザの中継（W2 の browser.py）が同じ `open_guarded` を使う。
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

ALLOWED_PORTS = frozenset({80, 443})
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK = ipaddress.ip_network("198.18.0.0/15")


class EgressRejected(Exception):
    """安全のため接続しなかった（内部のアドレス・許可されないポート・解決できない名前・許可ホストの外）。"""


class NameNotFound(EgressRejected):
    """名前を引けなかった（決まりで断ったのではなく、相手がいないか寝ている）。"""


def refused(exc: BaseException | None) -> bool:
    """相手に接続を断られた失敗か（RST が返った = 相手の OS は動いている）。"""
    while exc is not None and not isinstance(exc, ConnectionRefusedError):
        exc = exc.__cause__ or exc.__context__
    return exc is not None


class EgressHttpError(OSError):
    """固定ホストの取得（pinned_get_sync）が 4xx・5xx を返した。以前の urlopen の HTTPError（OSError）と同じ扱いで捕まえられる。"""

    def __init__(self, status: int, headers=None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.headers = dict(headers or {})    # 応答のヘッダー（小文字のキー）。上限の残り（GitHub の x-ratelimit-*）などを読むため


# リダイレクトの応答の状態。各所で同じ集合を持たず、ここの redirect_target だけが判定する
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5   # 追う段数の上限の既定（呼び出し側が短くしてよい）


def redirect_location(current: str, status: int, headers) -> str | None:
    """状態と応答のヘッダー（大文字小文字を区別しない対応表。小文字のキーの dict でもよい）から、次の URL（絶対）。"""
    if status in REDIRECT_STATUSES:
        location = headers.get("location")
        if location:
            return urljoin(current, location)
    return None


def redirect_target(current: str, response) -> str | None:
    """応答がリダイレクト（Location つき）なら次の URL（絶対）、でなければ None。
    リダイレクトは自動で追わず（guarded_client は follow_redirects=False）、呼び出し側が **各段の URL を検査してから** この関数で
    次の URL を得て追う。以前は取得・API・robots・画像・検査の 6 か所が同じ判定を別々に書いていた。"""
    return redirect_location(current, response.status_code, response.headers)


@dataclass(frozen=True)
class Policy:
    ports: frozenset[int] = ALLOWED_PORTS
    # 名前 → 返すアドレス（DNS を引かない。only_policy と試験が使う）と、公開でなくても通す範囲
    resolver_override: dict[str, list[str]] = field(default_factory=dict)
    allow_networks: tuple[str, ...] = ()
    # 管理者が設定で許した LAN の宛先（lan_policy）。名前は解決した先が LAN（プライベート・CGNAT）のときだけ通す
    allow_hosts: frozenset[str] = frozenset()
    # 許した LAN の宛先だけ、ポートを問わない（LAN の機器は 80/443 以外が普通）。それ以外の宛先は ports のまま
    lan_any_port: bool = False
    # LAN とループバックも通す（利用者・管理者が登録した LAN の機器・同じ機械のアプリへの接続用: ハブ・ヘルスチェック）。
    # リンクローカル（169.254.169.254 のクラウドのメタデータ）・未指定・マルチキャストは通さない。ポートは問わない。
    private_ok: bool = False
    # allow_networks に書いた宛先のほかへは、公開のアドレスでも出ない（only_policy）
    only: bool = False


DEFAULT_POLICY = Policy()


def is_public(address: str) -> bool:
    """公開のアドレスか。内部・ループバック・リンクローカル（クラウドのメタデータ 169.254.169.254 を含む）・CGNAT などは False。"""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is not None:
            return is_public(str(mapped))
        if ip.teredo or ip.is_site_local:        # fec0::/10（廃止された内部用）は is_global が True を返す
            return False
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or not ip.is_global):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and (ip in _CGNAT or ip in _BENCHMARK):
        return False
    return True


def _is_lan(address: str) -> bool:
    """LAN の宛先（プライベート・CGNAT）。ループバック・リンクローカル（クラウドのメタデータ）・未指定は含めない。"""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    return ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT)


def _prepare(host: str, port: int, policy: Policy) -> str:
    """解決の前の共通の検査（オフライン・ポート）。名前は [] を外して返す。"""
    from app.security.offline import ensure_external_allowed

    if not policy.private_ok:   # private_ok は解決の後、公開のアドレスが混ざるときだけ止める（_judge）。同じ機械・LAN は外部ではない
        ensure_external_allowed(f"接続 {host}:{port}")  # オフライン調査（アシスタントの調査の中だけ）。名前解決の前に止める
    if port not in policy.ports and not (policy.lan_any_port and (policy.allow_hosts or policy.allow_networks or policy.private_ok)):
        raise EgressRejected(f"ポート {port} への接続は許可していません")
    return host.strip("[]")


def _judge(host: str, port: int, addresses: list[str], policy: Policy) -> list[str]:
    """解決したアドレスの検査（共通）。**すべて**が公開か、許した LAN の宛先でなければ拒否（混ぜて返す DNS への備え）。"""
    if not addresses:
        raise EgressRejected(f"名前を解決できません: {host}")
    allowed = [ipaddress.ip_network(n, strict=False) for n in policy.allow_networks]
    listed_host = host.lower() in policy.allow_hosts

    def listed(address: str) -> bool:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if any(ip in n for n in allowed):
            return True
        if policy.private_ok and (_is_lan(address) or ip.is_loopback):
            return True
        return listed_host and _is_lan(address)

    if policy.private_ok and any(is_public(a) for a in addresses):
        from app.security.offline import ensure_external_allowed

        ensure_external_allowed(f"接続 {host}:{port}")

    bad = [a for a in addresses if not listed(a) and (policy.only or not is_public(a))]
    if bad and policy.only:
        raise EgressRejected(f"つないだ機械のほかへは接続しません（{host}）")
    if bad:
        raise EgressRejected(f"内部のアドレスへは接続しません（{host} → {bad[0]}）")
    if port not in policy.ports and not all(listed(a) for a in addresses):   # ポートを広げるのは許した LAN の宛先だけ
        raise EgressRejected(f"ポート {port} への接続は許可していません")
    return addresses


async def resolve_public(host: str, port: int, policy: Policy = DEFAULT_POLICY) -> list[str]:
    """名前を解決し、**すべて**が公開（または許した LAN）のアドレスなら返す。1 つでも内部なら拒否。"""
    host = _prepare(host, port, policy)
    if host in policy.resolver_override:
        addresses = list(policy.resolver_override[host])
    else:
        try:
            ipaddress.ip_address(host)
            addresses = [host]
        except ValueError:
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                raise NameNotFound(f"名前を解決できません: {host}") from exc
            addresses = list(dict.fromkeys(info[4][0] for info in infos))
    return _judge(host, port, addresses, policy)


def resolve_public_sync(host: str, port: int, policy: Policy = DEFAULT_POLICY) -> list[str]:
    """resolve_public の同期版（urlopen の代わりの固定ホストの取得用。検査は同じ _prepare・_judge）。"""
    host = _prepare(host, port, policy)
    if host in policy.resolver_override:
        addresses = list(policy.resolver_override[host])
    else:
        try:
            ipaddress.ip_address(host)
            addresses = [host]
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                raise NameNotFound(f"名前を解決できません: {host}") from exc
            addresses = list(dict.fromkeys(info[4][0] for info in infos))
    return _judge(host, port, addresses, policy)


def lan_policy(entries: Iterable[str]) -> Policy:
    """管理者が設定（workflows.lan_allowed_hosts）で許した LAN の宛先だけを通す方針。IP・CIDR は allow_networks、名前は
    allow_hosts（解決先が LAN のときだけ）。ループバック・リンクローカルは名前・CIDR で許しても通さない（_is_lan・下の確認）。
    entries が空なら既定の方針と同じ（LAN へは出ない）。"""
    networks: list[str] = []
    hosts: set[str] = set()
    for entry in entries:
        text = str(entry).strip().lower()
        if not text:
            continue
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            hosts.add(text)
            continue
        if not (_is_lan(str(net.network_address)) and _is_lan(str(net.broadcast_address))):
            continue   # 許せるのは LAN の範囲の中だけ（0.0.0.0/0・公開・ループバック・メタデータの 169.254.169.254 は設定しても通さない）
        networks.append(str(net))
    return Policy(allow_networks=tuple(networks), allow_hosts=frozenset(hosts), lan_any_port=bool(networks or hosts))


def only_policy(host: str, port: int, addresses: Iterable[str]) -> Policy:
    """管理者が選んだ 1 台の、その番号だけへ出る方針（6 桁でつないだ機械）。名前は引き直さず、決めた住所へつなぐので、
    名前の向き先を後から変えられても、ほかの機械へは行かない。"""
    chosen = tuple(addresses)
    return Policy(ports=frozenset({port}), resolver_override={host: list(chosen)}, allow_networks=chosen, only=True)


STAGGER_S = 0.25   # 次の IP を試すまでの間（RFC 8305 の推奨値）
_dropping: set[asyncio.Task] = set()


def _drop(tasks: set[asyncio.Task]) -> None:
    """使わない接続を取り消し、もうつながっていた物は閉じる（呼び出し側は待たない）。"""
    async def close() -> None:
        for result in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(result, httpcore.AsyncNetworkStream):
                await result.aclose()

    if tasks:
        for task in tasks:
            task.cancel()
        closing = asyncio.create_task(close())
        _dropping.add(closing)
        closing.add_done_callback(_dropping.discard)


class GuardedBackend(httpcore.AsyncNetworkBackend):
    """httpcore の接続を、検査済みの IP へ固定する。"""

    def __init__(self, policy: Policy = DEFAULT_POLICY) -> None:
        self._inner = httpcore.AnyIOBackend()
        self._policy = policy

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        """検査済みの IP だけを STAGGER_S ずつずらして試し、最初につながった物を使う（つながらない IP で時間切れまで待たない）。
        残りは取り消し、同時につながった物・外から取り消されたときの物も必ず閉じる。"""
        waiting = iter(await resolve_public(host, int(port), self._policy))
        running: set[asyncio.Task] = set()
        last: BaseException | None = None
        try:
            while True:
                address = next(waiting, None)
                if address is not None:
                    running.add(asyncio.create_task(self._inner.connect_tcp(
                        address, port, timeout=timeout, local_address=local_address, socket_options=socket_options)))
                elif not running:
                    raise httpcore.ConnectError(str(last) if last else "接続できません") from last
                done, _ = await asyncio.wait(running, timeout=None if address is None else STAGGER_S,
                                             return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    running.discard(task)
                    error = task.exception()
                    if error is None:
                        return task.result()         # ここから先に await は無い（つながった物を受け取る前に取り消されない）
                    if not isinstance(error, (httpcore.ConnectError, httpcore.ConnectTimeout, OSError)):
                        raise error
                    if not refused(last):            # 住所が 2 つある機械: 1 つでも断られた（動いている）なら、その失敗を伝える
                        last = error
        finally:
            _drop(running)

    async def connect_unix_socket(self, *args, **kwargs):  # noqa: D401 - 使わせない
        raise EgressRejected("UNIX ソケットへは接続しません")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def down_reason(url: str, exc: Exception) -> str:
    """つながらなかった理由（利用者へ見せる文）。証明書の失敗は、サイトが落ちているのと分けて言う（検証は緩めない）。"""
    host = urlsplit(url).hostname or ""
    if any(sign in str(exc) for sign in ("CERTIFICATE_VERIFY_FAILED", "証明書")):       # 後ろは、robots.txt を見に行く所で分かった同じ理由
        return f"証明書を確かめられません（{host}。期限切れ・自己署名など）"
    return f"サイトにつながりません（{host}）"


def guarded_transport(policy: Policy = DEFAULT_POLICY, *, ssl_context: Any = None, backend: Any = None, wrap: Any = None,
                      connections: int = 10, keep_s: float | None = None) -> httpx.AsyncHTTPTransport:
    """検査つきの transport。ssl_context・backend・wrap は、自己署名の代理へつなぐ呼び出し側（node_pair）が握手の証明書を取るためのもの。
    backend を渡さなければ GuardedBackend（検査済みの IP へ固定）。wrap は backend を包む関数。
    connections と keep_s は、同時の接続の数と、使い終わった接続を残す秒（None は相手が閉じるまで）。"""
    context = ssl_context or httpx.create_ssl_context(trust_env=False)
    transport = httpx.AsyncHTTPTransport(verify=context, trust_env=False, retries=0)        # 渡さないと、下で替える pool のために CA をもう 1 度読む
    network = backend or GuardedBackend(policy)
    transport._pool = httpcore.AsyncConnectionPool(  # noqa: SLF001 - httpx は network_backend を受け取らない
        ssl_context=context, max_connections=connections, keepalive_expiry=keep_s, http1=True, http2=False,
        retries=0, network_backend=wrap(network) if wrap else network)
    return transport


def guarded_client(*, timeout: float = 30, policy: Policy = DEFAULT_POLICY, headers: dict | None = None) -> httpx.AsyncClient:
    """外部の取得に使うクライアント。リダイレクトは自動で追わない（呼び出し側が各段の URL を検査して追う）。
    環境変数のプロキシは使わない（中継で検査を外されないため）。"""
    return httpx.AsyncClient(transport=guarded_transport(policy), timeout=timeout, follow_redirects=False,
                             trust_env=False, headers=headers or {})


async def open_guarded(host: str, port: int, policy: Policy = DEFAULT_POLICY, timeout: float = 15):
    """ブラウザの中継（CONNECT）用: 検査済みの IP への生の TCP 接続（asyncio のストリーム）。"""
    addresses = await resolve_public(host, port, policy)
    last: Exception | None = None
    for address in addresses:
        try:
            return await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            last = exc
    raise EgressRejected(f"接続できません: {host}:{port}（{last}）")


class GuardedSyncBackend(httpcore.NetworkBackend):
    """GuardedBackend の同期版（同期の取得 pinned_get_sync 用）。"""

    def __init__(self, policy: Policy = DEFAULT_POLICY) -> None:
        self._inner = httpcore.SyncBackend()
        self._policy = policy

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = resolve_public_sync(host, int(port), self._policy)
        last: Exception | None = None
        for address in addresses:
            try:
                return self._inner.connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                               socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last = exc
        raise httpcore.ConnectError(str(last) if last else "接続できません") from last

    def connect_unix_socket(self, *args, **kwargs):
        raise EgressRejected("UNIX ソケットへは接続しません")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


# 利用者・管理者が登録した LAN の機器・同じ機械のアプリへ（Noesis・ヘルスチェック）。公開・LAN・ループバックは通し、メタデータは通さない
PRIVATE_OK_POLICY = Policy(private_ok=True, lan_any_port=True)


def guarded_sync_client(*, timeout: float | httpx.Timeout = 30, policy: Policy = DEFAULT_POLICY, headers: dict | None = None,
                        ssl_context=None) -> httpx.Client:
    # verify に渡して httpx に CA 証明書を読み直させない（捨てる文脈の生成に約 15 ms）。
    transport = httpx.HTTPTransport(trust_env=False, retries=0, verify=ssl_context or True)
    transport._pool = httpcore.ConnectionPool(  # noqa: SLF001 - httpx は network_backend を受け取らない
        ssl_context=ssl_context or httpx.create_ssl_context(trust_env=False), max_connections=10, http1=True, http2=False,
        retries=0, network_backend=GuardedSyncBackend(policy))
    return httpx.Client(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False, headers=headers or {})


def configured_lan_policy() -> Policy:
    """設定（egress.lan_allowed_hosts）で管理者が許した LAN の宛先の方針。空なら既定と同じ。"""
    from app.config import get_config

    return lan_policy(get_config().egress.lan_allowed_hosts)


# ---- 取得先が決まっているもの（GitHub・Hugging Face・Docker Hub・PyPI）の取得 ----
# 許可のホストを固定する: "github.com" は完全一致、".githubusercontent.com" のように点で始めると末尾一致（CDN など）。
GITHUB_API = ("api.github.com",)
# スキルの取り込み: commit 固定の tarball（github.com の archive から codeload へ移る）
GITHUB_ARCHIVE = ("github.com", "codeload.github.com")
GITHUB_DOWNLOAD = ("github.com", "api.github.com", ".githubusercontent.com")
HF_HOSTS = ("huggingface.co", ".huggingface.co", "hf.co", ".hf.co")
PYPI_HOSTS = ("pypi.org", "files.pythonhosted.org")
# スキルの部品（three.js）: npm の registry だけ。メタデータ（版・integrity）と tarball は同じホスト
NPM_REGISTRY = ("registry.npmjs.org",)
DOCKER_HUB = ("hub.docker.com",)


def host_allowed(host: str, hosts: Iterable[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == h or (h.startswith(".") and (host.endswith(h) or host == h[1:])) for h in hosts)


def _ensure_pinned(url: str, hosts: Iterable[str]) -> None:
    parts = httpx.URL(url)
    if parts.scheme != "https" or not host_allowed(parts.host, hosts):
        raise EgressRejected(f"許可していない取得先です: {parts.host}")


def pinned_client(hosts: Iterable[str], *, timeout: float | httpx.Timeout = 30, headers: dict | None = None,
                  max_redirects: int = 5, policy: Policy = DEFAULT_POLICY) -> httpx.AsyncClient:
    """取得先が決まっているものの非同期クライアント。guarded transport（各接続で名前解決→全アドレス検査）に加え、
    **リダイレクトの各段も** https かつ許可ホストの中だけ（request フック。httpx はリダイレクトの各要求でも呼ぶ）。
    ダウンロード（HF・GitHub の CDN へ移る）のため follow_redirects は有効。"""
    from app.security.offline import ensure_external_allowed

    allowed = tuple(hosts)

    async def check(request: httpx.Request) -> None:
        ensure_external_allowed(f"取得 {request.url.host}")
        _ensure_pinned(str(request.url), allowed)

    return httpx.AsyncClient(transport=guarded_transport(policy), timeout=timeout, follow_redirects=True,
                             max_redirects=max_redirects, trust_env=False, headers=headers or {},
                             event_hooks={"request": [check]})


@contextmanager
def pinned_stream_sync(url: str, *, hosts: Iterable[str], headers: dict | None = None, timeout: float = 20,
                       max_redirects: int = 5):
    """固定ホストの同期の取得（urlopen の代わり）の本体。リダイレクトを **各段で** https・許可ホストか検査して追い、最後の
    応答（4xx・5xx は EgressHttpError）を渡す。接続は guarded（検査済みの IP に固定）。呼び出し側が本文を上限つきで読む。"""
    from app.security.offline import ensure_external_allowed

    allowed = tuple(hosts)
    with ExitStack() as stack:
        client = stack.enter_context(guarded_sync_client(timeout=timeout, headers=headers))
        current = url
        for _ in range(max_redirects + 1):
            ensure_external_allowed(f"取得 {httpx.URL(current).host}")
            _ensure_pinned(current, allowed)
            with ExitStack() as hop:
                response = hop.enter_context(client.stream("GET", current))
                nxt = redirect_target(current, response)
                if nxt is None:
                    if response.status_code >= 400:
                        raise EgressHttpError(response.status_code, {k.lower(): v for k, v in response.headers.items()})
                    # 閉じるのは外の stack（呼び出し側が読み終えるまで開けておく）。pop_all() の返す入れ物は必ず外の stack に
                    # 入れて持つ。捨てると client.stream の後始末（generator）が回収されたときに応答が閉じられ、本文を読めない
                    # （2026-11-29 本番: Release の確認が 200 なのに StreamClosed で「確認できません」）。
                    stack.enter_context(hop.pop_all())
                    yield response
                    return
            current = nxt
        raise EgressRejected("リダイレクトが多すぎます")


def pinned_fetch_sync(url: str, *, hosts: Iterable[str], limit: int, headers: dict | None = None,
                      timeout: float = 20, max_redirects: int = 5) -> tuple[int, dict, bytes]:
    """pinned_get_sync と同じ取得で、(状態, 小文字キーのヘッダー, 本文) を返す（条件付き要求の 304 や上限のヘッダーを読む呼び出し側用）。"""
    with pinned_stream_sync(url, hosts=hosts, headers=headers, timeout=timeout, max_redirects=max_redirects) as response:
        if int(response.headers.get("content-length") or 0) > limit:
            raise EgressRejected(f"取得が上限（{limit} バイト）を超えました")
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > limit:
                raise EgressRejected(f"取得が上限（{limit} バイト）を超えました")
            chunks.append(chunk)
        return response.status_code, {k.lower(): v for k, v in response.headers.items()}, b"".join(chunks)


def pinned_get_sync(url: str, *, hosts: Iterable[str], limit: int, headers: dict | None = None,
                    timeout: float = 20, max_redirects: int = 5) -> bytes:
    """固定ホストの同期の取得（urlopen の代わり）。本文は limit まで。許可の外・内部のアドレス・上限超過 → EgressRejected。
    4xx・5xx → EgressHttpError（OSError）。"""
    return pinned_fetch_sync(url, hosts=hosts, limit=limit, headers=headers, timeout=timeout, max_redirects=max_redirects)[2]
