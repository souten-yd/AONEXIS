"""この機械の中からの呼び出しかどうかを判定する。

ControlDeck は 0.0.0.0 で待ち受けるので、tailnet や LAN からも届く。一方で
MediaForge・SonicForge・LLM ゲートウェイ・OpenCode の MCP bridge はどれも同じ機械の
中から 127.0.0.1 へ繋ぐ。この二つを分けられれば、手元からの呼び出しだけ資格情報を
省ける。

接続元は kernel が教える peer address をそのまま使う。X-Forwarded-For の類に書かれた
値は信じない。見てしまうと、外から header を足すだけで「手元から」を名乗れてしまう。

ただし peer address だけでは足りない。同じ機械に中継（tailscale serve・caddy など）を
置くと、外からの要求も 127.0.0.1 から来たように見える。中継が付ける header が 1 つでも
あれば手元とはみなさず、宛先（Host）も loopback の名前だけにする。後者は、名前の向き先を
途中で 127.0.0.1 に変える頁（DNS rebinding）が、同じ生まれとして header を付ける手も塞ぐ。
HTTP/1.0 の要求も手元とみなさない。header を足さない設定の中継（長く nginx の既定だった形）は 1.0 で
つなぎ、手元の client（httpx・urllib・curl・node）はどれも 1.1 を使う。
それでも、1.1 でつなぎ header も Host も書き換える中継は見分けられない。中継を置く人が header を付けさせる
（docs/security-model.md「手元（同じ機械）の扱い」）。
"""

from __future__ import annotations

from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import Request

# ブラウザが仕込まれた頁から 127.0.0.1 を叩く手を塞ぐ。cross-origin では
# 素の form/img/script からこの header を付けられず、fetch で付ければ preflight が要る。
REQUIRED_HEADER = "x-requested-with"
REQUIRED_VALUE = "ControlDeck"
# 中継が付ける header。ControlDeck の client は付けない
RELAY_HEADERS = ("forwarded", "via", "client-ip", "true-client-ip", "x-client-ip", "x-cluster-client-ip", "x-proxyuser-ip", "x-host", "x-scheme",
                 "x-url-scheme", "x-varnish", "cdn-loop", "max-forwards", "front-end-https")
RELAY_PREFIXES = ("x-forwarded", "x-real-", "x-original-", "x-remote-", "x-proxy-", "x-envoy-", "x-amzn-", "x-amz-cf-", "x-azure-", "x-appengine-",
                  "x-arr-", "x-vercel-", "x-nf-", "cf-", "fastly-", "fly-", "ngrok-", "tailscale-", "remote-")


def _relayed(request: Request) -> bool:
    return any(name in RELAY_HEADERS or name.startswith(RELAY_PREFIXES) for name in map(str.lower, request.headers.keys()))


def _addressed_to_loopback(request: Request) -> bool:
    """宛先の名前が loopback か。"""
    raw = request.headers.get("host", "")
    try:
        host = urlsplit(f"//{raw}").hostname or ""
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


def is_loopback(request: Request) -> bool:
    """同じ機械の中から、ControlDeck の client として呼ばれているか。"""
    client = request.client
    if client is None or not client.host:
        return False
    try:
        address = ip_address(client.host)
    except ValueError:
        return False
    if not address.is_loopback or request.scope.get("http_version") in ("0.9", "1.0") or _relayed(request) or not _addressed_to_loopback(request):
        return False
    return request.headers.get(REQUIRED_HEADER, "") == REQUIRED_VALUE
