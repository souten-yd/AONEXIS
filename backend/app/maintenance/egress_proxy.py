"""CLI の箱の外向きの出口（許可リスト式の forward proxy。箱の外、ホストで動く）。

Nexarch・AI アシスタントから開く Claude・Codex・OpenCode の箱は、ネットワークを持たない（`--network none`）。
箱から外へ出る道は、この proxy の Unix ソケット 1 本だけ（箱の中の box_forward が 127.0.0.1 のポートへ橋渡しする）。
proxy は `CONNECT host:443` の宛先ホストを許可リスト（PROFILES。CLI の種類ごと）と照らし、許したときだけ通す。
それ以外（example.com・IP 直指定・443 以外のポート・平文の HTTP）は 403 で断り、断った宛先を記録する。

方式の根拠（2026-11-30 実機 podman 4.9.3 + pasta）: pasta は箱の外向きの経路を塞げない
（`--no-copy-routes` などは podman が付け直し、1.1.1.1:443 も LAN のルーターも届いた）。
iptables は rootless では触れない。だから「箱にネットワークを渡さない」ほうを選んだ。

安全:
- 宛先は名前を引いた結果がすべて公開アドレスのときだけ。許可した名前が LAN・loopback を指しても通さない（DNS の書き換え対策）。
- 通すのは TLS の中身を見ない素通し（MITM をしない）。ホスト名だけで判定する。
- 同時接続の上限・ヘッダーの大きさと時間の上限がある。

起動: python -m app.maintenance.egress_proxy --profile claude --uds /path/claude.sock --log /path/denied.jsonl

終わり方（2026-12-01 に試験の後に 12 本残った件の直し・docs/ISSUES.md）:
- SIGTERM・SIGINT・SIGHUP を自分で受け、サーバーを閉じてソケットを消して終わる。親から引き継いだ「SIGTERM を無視」も起動時に直す。
  接続が詰まって閉じられなくても 3 秒で `os._exit` する（止める合図で必ず終わる）。
- 常駐（親が systemd）でないときは、親の pid を 1 秒ごとに見て、親が替わったら（親が死んだら）自分も終わる。
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import time
from pathlib import Path

from app.maintenance import procguard

logger = logging.getLogger("control_deck.egress_proxy")

# CLI の種類ごとの許可（完全一致のホスト名。ワイルドカードは使わない）。
# ログイン・API・トークンの更新に要るものだけ。計測・エラー送信（statsig・sentry）は許さず、
# 箱の環境で CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 にして出させない。
PROFILES: dict[str, frozenset[str]] = {
    "claude": frozenset({"api.anthropic.com", "claude.ai", "platform.claude.com", "console.anthropic.com"}),
    "codex": frozenset({"api.openai.com", "chatgpt.com", "auth.openai.com"}),
    # OpenCode: Zen・Go（opencode.ai）だけ。ControlDeck のゲートウェイ（ローカル LLM・OpenRouter）は箱の中継（Unix ソケット）経由
    "opencode": frozenset({"opencode.ai"}),
    # 配る仕事の支度（app/work/）: 部品の配布元だけ。どれも、道具が既定で使う宛先（2026-12-28 に各公式の文書で確認）。
    # npm: docs.npmjs.com の config（registry）。yarn: 1 系の既定の registry（yarn.lock に書かれる）。pip・uv: docs.pypi.org の Index API（一覧は pypi.org、
    # 中身は files.pythonhosted.org）。cargo: index.crates.io の config.json（dl が static.crates.io）。go: go.dev/ref/mod（GOPROXY・GOSUMDB の既定）。
    # 送る口（upload.pypi.org・crates.io の api）と、何でも置ける所（github.com など）は入れない。
    "packages": frozenset({"registry.npmjs.org", "registry.yarnpkg.com", "pypi.org", "files.pythonhosted.org", "index.crates.io", "static.crates.io",
                           "proxy.golang.org", "sum.golang.org"}),
}
# CLI の作り元の宛先（末尾の一致）。CLI が自分で出そうとする計測・画像置き場などで、**通すわけではない**（許すのは上の PROFILES だけ）。
# 断った記録を「渡していたスキルのせい」と数えないために使う（app/skills/watch.py）。
VENDOR_HOSTS: dict[str, tuple[str, ...]] = {
    "claude": ("anthropic.com", "claude.ai", "claude.com"),
    "codex": ("openai.com", "chatgpt.com", "oaiusercontent.com"),
    "opencode": ("opencode.ai",),
}


def is_vendor_host(host: str, profile: str = "") -> bool:
    """host が CLI の作り元のものか（profile が空なら、どれかの CLI のもの）。"""
    ends = VENDOR_HOSTS.get(profile, ()) if profile else tuple(h for group in VENDOR_HOSTS.values() for h in group)
    return any(host == end or host.endswith("." + end) for end in ends)


ALLOWED_PORTS = frozenset({443})
HEADER_LIMIT = 8192
HEADER_TIMEOUT = 10.0
CONNECT_TIMEOUT = 15.0
IDLE_TIMEOUT = 3600.0
MAX_CONNECTIONS = 64
LOG_MAX_BYTES = 1_000_000
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")


def parse_target(raw: str) -> tuple[str, int] | None:
    """`host:port` を（小文字のホスト, ポート）へ。IP 直指定・不正な形は None。"""
    host, sep, port = raw.rpartition(":")
    if not sep or not port.isdigit():
        return None
    host = host.strip().lower().rstrip(".")
    if not host or host.startswith("[") or not _HOST.fullmatch(host):
        return None
    try:
        ipaddress.ip_address(host)
        return None            # IP 直指定は断る（名前で許可する）
    except ValueError:
        pass
    return host, int(port)


def parse_extra(raw: str) -> frozenset[str]:
    """`--extra a.example,b.example`（スキルごとの許可。docs/design-skill-system.md 9 章）。名前だけ・ワイルドカードや IP は受けない。"""
    hosts: set[str] = set()
    for item in raw.split(","):
        item = item.strip().lower().rstrip(".")
        if not item:
            continue
        if parse_target(f"{item}:443") is None:
            raise ValueError(f"許可できない宛先です: {item[:80]}")
        hosts.add(item)
    return frozenset(hosts)


def decide(profile: str, raw_target: str, extra: frozenset[str] = frozenset()) -> tuple[bool, str, tuple[str, int] | None]:
    """（通すか, 理由, (host, port)）。extra はこの実行に渡したスキルが許可された宛先（PROFILES の許可に足して使う）。"""
    allowed = PROFILES.get(profile)
    if allowed is None:
        return False, "unknown-profile", None
    target = parse_target(raw_target)
    if target is None:
        return False, "bad-target", None
    host, port = target
    if port not in ALLOWED_PORTS:
        return False, "port-not-allowed", target
    if host not in allowed and host not in extra:
        return False, "host-not-allowed", target
    return True, "allowed", target


def public_addresses(infos: list) -> list[str]:
    """名前の解決結果のうち、公開アドレスだけ。1 つでも公開でないものがあれば空（全部を信じない）。"""
    out: list[str] = []
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            return []
        if not ip.is_global:
            return []
        out.append(address)
    return out


class Recorder:
    """断った宛先の記録（JSON の行・上限を超えたら古い半分を捨てる）。許可は数だけ持つ。"""

    def __init__(self, profile: str, path: Path | None, run: str = "") -> None:
        self.profile, self.path, self.run = profile, path, run
        self.allowed = 0
        self.denied = 0

    def record(self, verdict: str, reason: str, target: str) -> None:
        if verdict == "allow":
            self.allowed += 1
            return
        self.denied += 1
        logger.info("deny profile=%s reason=%s target=%s", self.profile, reason, target[:120])
        if self.path is None:
            return
        data = {"ts": round(time.time(), 1), "profile": self.profile, "reason": reason, "target": target[:200]}
        if self.run:
            data["run"] = self.run        # この proxy を専用に起こした実行（スキルごとの許可があるとき）。どのスキルを渡した実行かを結べる
        row = json.dumps(data, ensure_ascii=False)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > LOG_MAX_BYTES:
                lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
                self.path.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(row + "\n")
        except OSError:
            logger.warning("断った宛先の記録を書けませんでした")


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await asyncio.wait_for(reader.read(65536), IDLE_TIMEOUT)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


def make_handler(profile: str, recorder: Recorder, *, resolver=None, extra: frozenset[str] = frozenset()):
    """接続ごとの処理。resolver は試験で名前の解決を差し替える（getaddrinfo の戻りと同じ形）。"""
    active = {"n": 0}

    async def resolve(host: str, port: int) -> list:
        if resolver is not None:
            return await resolver(host, port)
        return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)

    async def deny(writer: asyncio.StreamWriter, status: str) -> None:
        try:
            writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if active["n"] >= MAX_CONNECTIONS:
            await deny(writer, "429 Too Many Requests")
            return
        active["n"] += 1
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                await deny(writer, "400 Bad Request")
                return
            if len(head) > HEADER_LIMIT:
                await deny(writer, "431 Request Header Fields Too Large")
                return
            line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            parts = line.split()
            if len(parts) != 3 or parts[0].upper() != "CONNECT":
                recorder.record("deny", "not-connect", line)
                await deny(writer, "403 Forbidden")
                return
            ok, reason, target = decide(profile, parts[1], extra)
            if not ok or target is None:
                recorder.record("deny", reason, parts[1])
                await deny(writer, "403 Forbidden")
                return
            host, port = target
            try:
                infos = await asyncio.wait_for(resolve(host, port), CONNECT_TIMEOUT)
            except (asyncio.TimeoutError, OSError):
                await deny(writer, "502 Bad Gateway")
                return
            addresses = public_addresses(infos)
            if not addresses:
                recorder.record("deny", "non-public-address", parts[1])
                await deny(writer, "403 Forbidden")
                return
            upstream = None
            for address in addresses:
                try:
                    upstream = await asyncio.wait_for(asyncio.open_connection(address, port), CONNECT_TIMEOUT)
                    break
                except (asyncio.TimeoutError, OSError):
                    continue
            if upstream is None:
                await deny(writer, "502 Bad Gateway")
                return
            recorder.record("allow", "allowed", parts[1])
            up_reader, up_writer = upstream
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            active["n"] -= 1
            try:
                writer.close()
            except OSError:
                pass

    return handle


async def serve(profile: str, *, uds: Path | None = None, host: str = "127.0.0.1", port: int = 0,
                log: Path | None = None, resolver=None, extra: frozenset[str] = frozenset(),
                run: str = "") -> asyncio.AbstractServer:
    recorder = Recorder(profile, log, run)
    handler = make_handler(profile, recorder, resolver=resolver, extra=extra)
    server = await _start(handler, uds=uds, host=host, port=port)
    server.recorder = recorder  # type: ignore[attr-defined]
    return server


async def _start(handler, *, uds: Path | None, host: str, port: int) -> asyncio.AbstractServer:
    if uds is not None:
        uds.parent.mkdir(parents=True, exist_ok=True)
        uds.unlink(missing_ok=True)
        old = os.umask(0o177)           # ソケットは持ち主だけ
        try:
            server = await asyncio.start_unix_server(handler, path=str(uds), limit=HEADER_LIMIT * 2)
        finally:
            os.umask(old)
        return server
    return await asyncio.start_server(handler, host, port, limit=HEADER_LIMIT * 2)


STOP_GRACE = 3.0           # 止める合図の後、接続が詰まっていても終わるまでの上限（秒）
PARENT_POLL = 1.0          # 親の pid を見張る間隔（秒）


async def run_until_stopped(server: asyncio.AbstractServer, stop: asyncio.Event, *, uds: Path | None,
                            watch_parent: int | None) -> None:
    """stop が立つか、watch_parent の親が替わるまでサーバーを動かし、閉じて終わる。"""
    async def watch() -> None:
        while not procguard.parent_changed(watch_parent):      # type: ignore[arg-type]
            await asyncio.sleep(PARENT_POLL)
        logger.info("親が居なくなったので終わります")
        stop.set()

    watcher = asyncio.ensure_future(watch()) if watch_parent is not None else None
    try:
        await stop.wait()
    finally:
        if watcher is not None:
            watcher.cancel()
        server.close()
        if uds is not None:
            uds.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="egress_proxy")
    parser.add_argument("--profile", required=True, choices=sorted(PROFILES))
    parser.add_argument("--uds", required=True)
    parser.add_argument("--log", default="")
    parser.add_argument("--tcp-port", type=int, default=0,
                        help="loopback（127.0.0.1）のこのポートでも待つ（pod の `-T` で届ける用。OpenCode の pod を関所に通す設定のとき）")
    parser.add_argument("--extra", default="", help="この実行に渡したスキルが許可された宛先（カンマ区切り。実行ごとの proxy だけ）")
    parser.add_argument("--run", default="", help="この proxy を専用に起こした実行の ID（断った記録に残す）")
    args = parser.parse_args(argv)
    extra = parse_extra(args.extra)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    procguard.restore_default_signals()
    parent = os.getppid()
    watch_parent = None if procguard.parent_is_manager(parent) else parent

    async def run() -> None:
        uds = Path(args.uds)
        server = await serve(args.profile, uds=uds, log=Path(args.log) if args.log else None, extra=extra, run=args.run)
        tcp = (await serve(args.profile, host="127.0.0.1", port=args.tcp_port, log=Path(args.log) if args.log else None,
                           extra=extra, run=args.run)) if args.tcp_port else None
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        for sig in procguard.STOP_SIGNALS:
            loop.add_signal_handler(sig, stop.set)
        try:
            await run_until_stopped(server, stop, uds=uds, watch_parent=watch_parent)
        finally:
            if tcp is not None:
                tcp.close()
        loop.call_later(STOP_GRACE, os._exit, 0)         # 詰まった接続の取り消しを待ち続けず、必ず終わる

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
