"""モデル共有の HTTP サーバー（標準ライブラリだけ）。GET・HEAD のみ。

口: GET /models.json ・ GET /files/<根>/<相対> ・ GET /sha256/<根>/<相対>。
Range（単一範囲は 206・範囲外は 416・複数範囲は単純に 200 で全体）・Content-Length・ETag（大きさ＋mtime）・If-Range・If-None-Match。
接続元は allowed_peers だけ（外れたらすぐ閉じる）。認証は無い（公開してよい重みだけを出す。利用者の決定）。
一覧は短い時間（5 秒）だけ覚える。新しいフォルダは何もしなくても出る。root では動かさない（systemd --user）。
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from . import hashcache, policy, settings
from .auditlog import Audit

LIST_TTL = 5.0
CHUNK = 8 * 1024 * 1024
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_nets_cache: tuple[tuple, list] = ((), [])
_list_cache: dict = {"at": 0.0, "cfg": None, "data": None}
_list_lock = threading.Lock()


def peer_allowed(addr: str, nets: list) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in nets)


def _nets(cfg) -> list:
    global _nets_cache
    key = tuple(cfg.allowed_peers)
    if _nets_cache[0] != key:
        _nets_cache = (key, [ipaddress.ip_network(p, strict=False) for p in key])
    return _nets_cache[1]


def build_listing(cfg) -> dict:
    roots = policy.active_roots(cfg)
    return {"roots": [{"name": r.name, "models": policy.list_root(r, cfg)} for r in roots]}


def cached_listing(cfg) -> bytes:
    now = time.monotonic()
    with _list_lock:
        if _list_cache["cfg"] is cfg and now - _list_cache["at"] < LIST_TTL:
            return _list_cache["data"]
    data = json.dumps(build_listing(cfg), ensure_ascii=False).encode()
    with _list_lock:
        _list_cache.update(at=now, cfg=cfg, data=data)
    return data


def parse_range(header: str, size: int):
    """('full'|'partial'|'bad', start, end)。複数範囲・書式の違いは full（200 で全体）、満たせない範囲は bad（416）。"""
    m = _RANGE.match(header.strip()) if header else None
    if not m:
        return "full", 0, size - 1
    a, b = m.groups()
    if a == "" and b == "":
        return "full", 0, size - 1
    if a == "":                      # 末尾 n バイト
        n = int(b)
        if n == 0 or size == 0:
            return "bad", 0, 0
        return "partial", max(0, size - n), size - 1
    start = int(a)
    end = int(b) if b else size - 1
    if start >= size or (b and end < start):
        return ("bad", 0, 0) if start >= size else ("full", 0, size - 1)
    return "partial", start, min(end, size - 1)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, addr, handler, audit: Audit | None = None):
        if ":" in addr[0]:
            self.address_family = socket.AF_INET6
        self.audit = audit or Audit()
        self._slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(addr, handler)

    max_connections = 16

    def process_request(self, request, client_address) -> None:
        """同時の接続の上限。超えたら 503 を返してすぐ閉じる（切れた・止まった相手でスレッドが溜まらない）。"""
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(2)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nRetry-After: 5\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.audit.record(str(client_address[0]), "-", "-", 503, 0)
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def verify_request(self, request, client_address) -> bool:
        ok = peer_allowed(client_address[0], _nets(settings.load()))
        if not ok:
            self.audit.record(str(client_address[0]), "-", "-", "denied", 0)
        return ok          # False なら ThreadingHTTPServer がすぐ閉じる（応答は返さない）


class Handler(BaseHTTPRequestHandler):
    server_version = "ControlDeckModelShare"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *args) -> None:  # 標準の出力は使わない（監査は auditlog）
        pass

    # --- 共通 ---
    def _done(self, status: int, nbytes: int = 0) -> None:
        self.server.audit.record(self.client_address[0], self.command or "-", self._logpath, status, nbytes)

    def _text(self, status: int, body: str, head: bool, extra: dict | None = None, ctype: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(data)
        self._done(status, 0 if head else len(data))

    def _not_allowed(self) -> None:
        self._logpath = self.path[:200]
        self._text(405, "GET・HEAD だけです\n", False, {"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

    def do_HEAD(self) -> None:
        self._handle(True)

    def do_GET(self) -> None:
        self._handle(False)

    def _handle(self, head: bool) -> None:
        raw = self.path
        self._logpath = raw[:200]
        if len(raw) > 4096 or not raw.startswith("/"):
            return self._text(400, "不正な要求です\n", head)
        path = raw.split("?", 1)[0].split("#", 1)[0]
        cfg = settings.load()
        try:
            if path == "/models.json":
                data = cached_listing(cfg)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                if not head:
                    self.wfile.write(data)
                return self._done(200, 0 if head else len(data))
            for prefix, fn in (("/files/", self._file), ("/sha256/", self._sha)):
                if path.startswith(prefix):
                    segs = [unquote(s, errors="strict") for s in path[len(prefix):].split("/")]
                    segs = list(policy.split_rel(segs))
                    if len(segs) < 2:
                        raise policy.Denied()
                    roots = policy.active_roots(cfg)
                    real, root = policy.resolve_file(roots, segs[0], tuple(segs[1:]), cfg)
                    return fn(real, root, segs, head)
            return self._text(404, "見つかりません\n", head)
        except (policy.BadPath, UnicodeDecodeError):
            return self._text(400, "不正なパスです\n", head)
        except policy.Denied:
            return self._text(404, "見つかりません\n", head)
        except (BrokenPipeError, ConnectionError, socket.timeout, TimeoutError):
            self.close_connection = True
            self._done("aborted", 0)
        except OSError:
            if not getattr(self, "_started", False):
                self._text(404, "見つかりません\n", head)
            else:
                self.close_connection = True

    # --- /sha256 ---
    def _sha(self, real: str, root: policy.Root, segs: list[str], head: bool) -> None:
        st = os.stat(real)
        digest = hashcache.read_sidecar(real) or hashcache.lookup("/".join(segs), st)
        if not digest:
            return self._text(404, "sha256 はまだ計算されていません（推論 PC で ./deck.sh model-share hash を実行してください）\n", head)
        self._text(200, f"{digest}  {segs[-1]}\n", head, {"Cache-Control": "no-cache"})

    # --- /files ---
    def _file(self, real: str, root: policy.Root, segs: list[str], head: bool) -> None:
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise policy.Denied()
            size = st.st_size
            etag = f'"{size:x}-{st.st_mtime_ns:x}"'
            hdrs = {"ETag": etag, "Accept-Ranges": "bytes", "Last-Modified": self.date_time_string(st.st_mtime),
                    "Content-Type": "application/octet-stream"}
            inm = self.headers.get("If-None-Match")
            rng = self.headers.get("Range")
            if inm and not rng and etag in [t.strip() for t in inm.split(",")]:
                self.send_response(304)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                return self._done(304, 0)
            kind, start, end = parse_range(rng or "", size)
            ifr = self.headers.get("If-Range")
            if kind == "partial" and ifr and ifr.strip() != etag:
                kind, start, end = "full", 0, size - 1     # 版が変わっていたら全体
            if kind == "bad":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return self._done(416, 0)
            length = 0 if size == 0 else end - start + 1
            if kind == "partial":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(length))
            self.end_headers()
            self._started = True
            sent = 0
            if not head:
                try:
                    while sent < length:
                        n = self.connection.sendfile(f, offset=start + sent, count=min(CHUNK, length - sent))
                        if not n:
                            break
                        sent += n
                except (BrokenPipeError, ConnectionError, socket.timeout, TimeoutError):
                    self.close_connection = True
                    return self._done("aborted", sent)
                if sent < length:                 # 送っている間にファイルが縮んだ。長さが合わないので閉じる
                    self.close_connection = True
            self._done(206 if kind == "partial" else 200, sent)


def make_server(cfg=None, audit: Audit | None = None) -> Server:
    cfg = cfg or settings.load()
    return Server((cfg.host, cfg.port), Handler, audit)


def compute_sha256(real: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(real, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
