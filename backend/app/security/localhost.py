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
RELAY_HEADERS = ("forwarded", "via", "x-real-ip", "true-client-ip", "cf-connecting-ip")
RELAY_PREFIXES = ("x-forwarded-", "tailscale-")


def _relayed(request: Request) -> bool:
    return any(name in RELAY_HEADERS or name.startswith(RELAY_PREFIXES) for name in map(str.lower, request.headers.keys()))


def _addressed_to_loopback(request: Request) -> bool:
    """宛先の名前が loopback か。Host の無い要求（HTTP/1.0）は browser も中継も出さないので通す。"""
    raw = request.headers.get("host")
    if raw is None:
        return True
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
    if not address.is_loopback or _relayed(request) or not _addressed_to_loopback(request):
        return False
    return request.headers.get(REQUIRED_HEADER, "") == REQUIRED_VALUE
