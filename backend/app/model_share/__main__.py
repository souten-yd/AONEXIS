"""python -m app.model_share serve | hash <パス…> | list。`./deck.sh model-share` から呼ばれる。"""
from __future__ import annotations

import os
import signal
import sys
import threading

from . import hashcache, policy, settings
from .server import compute_sha256, make_server


def cmd_serve() -> int:
    if os.geteuid() == 0:
        print("root では動かしません", file=sys.stderr)
        return 2
    cfg = settings.load()
    try:
        srv = make_server(cfg)
    except OSError as exc:
        print(f"待ち受けられません（{cfg.host}:{cfg.port}）: {exc}。設定 model_share.port を変えてください", file=sys.stderr)
        return 1
    stop = lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start()  # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"model-share: {cfg.host}:{cfg.port} 根={[r.name for r in policy.active_roots(cfg)]}", flush=True)
    try:
        srv.serve_forever()
    finally:
        srv.audit.flush()
        srv.server_close()
    return 0


def cmd_hash(specs: list[str]) -> int:
    """公開してよいファイル（フォルダなら中の全部）の sha256 を計算してキャッシュへ。低い優先度で動かす（deck.sh が nice・ionice を付ける）。"""
    try:
        os.nice(19)
    except OSError:
        pass
    cfg = settings.load()
    roots = policy.active_roots(cfg)
    rc = 0
    for spec in specs:
        try:
            root, parts = policy.resolve_any(roots, spec, cfg)
            todo: list[tuple[str, ...]] = []
            try:
                policy.resolve_file(roots, root.name, parts, cfg)
                todo = [parts]
            except policy.Denied:
                if not os.path.isdir(os.path.join(root.real, *parts)):
                    raise
                if not policy.parts_visible(root, parts, cfg):
                    raise
                todo = [p for p, _s, _m in policy._walk(root, parts, cfg)]
        except (policy.Denied, policy.BadPath):
            print(f"対象外（除外・根の外・存在しない）: {spec}", file=sys.stderr)
            rc = 1
            continue
        for p in sorted(todo):
            try:
                real, _ = policy.resolve_file(roots, root.name, p, cfg)
            except policy.Denied:
                continue
            key = f"{root.name}/{'/'.join(p)}"
            st = os.stat(real)
            if hashcache.lookup(key, st):
                print(f"済み {key}")
                continue
            digest = compute_sha256(real)
            if os.stat(real).st_mtime_ns != st.st_mtime_ns or os.stat(real).st_size != st.st_size:
                print(f"計算中に変わったので保存しません: {key}", file=sys.stderr)
                rc = 1
                continue
            hashcache.store(key, st, digest)
            print(f"{digest}  {key}")
    return rc


def cmd_import(path: str) -> int:
    """sha256sum 形式（"<hex>  <絶対パス>"）のファイルをキャッシュへ取り込む。

    公開してよいファイルだけ。取り込む行のファイルが、その一覧ファイルの更新より後に変わっていたら（計算の後で変わった）取り込まない。
    大きさ＋mtime を記録するので、後で変わればキャッシュは自動で無効になる。"""
    import re
    try:
        listed_at = os.stat(path).st_mtime_ns
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError as exc:
        print(f"読めません: {exc}", file=sys.stderr)
        return 2
    cfg = settings.load()
    roots = policy.active_roots(cfg)
    items: dict = {}
    skipped = 0
    for ln in lines:
        m = re.match(r"^([0-9a-fA-F]{64}) [ *](.+)$", ln.strip())
        if not m:
            skipped += 1 if ln.strip() else 0
            continue
        try:
            root, parts = policy.resolve_any(roots, m.group(2).strip(), cfg)
            real, _ = policy.resolve_file(roots, root.name, parts, cfg)
            st = os.stat(real)
        except (policy.Denied, policy.BadPath, OSError):
            print(f"対象外: {m.group(2)[:200]}", file=sys.stderr)
            skipped += 1
            continue
        if st.st_mtime_ns > listed_at:
            print(f"計算の後で変わっています: {m.group(2)[:200]}", file=sys.stderr)
            skipped += 1
            continue
        items[f"{root.name}/{'/'.join(parts)}"] = (st, m.group(1).lower())
    if items:
        hashcache.store_many(items)
    print(f"取り込み {len(items)} 件・飛ばし {skipped} 件")
    return 0 if not skipped else 1


def cmd_list() -> int:
    cfg = settings.load()
    for r in policy.active_roots(cfg):
        for m in policy.list_root(r, cfg, with_files=False, include_hidden=True):
            print(f"{r.name}\t{m['name']}\t{m['size']}\t{'公開' if m['public'] else '非公開'}")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("serve", "hash", "list"):
        print("使い方: python -m app.model_share serve | hash <パス…> | list", file=sys.stderr)
        return 2
    if argv[0] == "serve":
        return cmd_serve()
    if argv[0] == "hash":
        if len(argv) == 3 and argv[1] == "--import":
            return cmd_import(argv[2])
        if len(argv) < 2:
            print("hash にはパスが要ります", file=sys.stderr)
            return 2
        return cmd_hash(argv[1:])
    return cmd_list()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
