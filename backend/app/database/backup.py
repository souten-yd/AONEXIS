"""外付けのディスクへの、暗号化したバックアップ（docs/design-resilience-and-security.md 3.2）。

守る物: 内蔵のディスクが壊れたとき・まちがって消したとき。別の機械への写しは控え（standby/）が受け持つ。

決まり:
- **合言葉を決めるまで、何も作らない**。平文の写しは外付けへ出さない。合言葉は決めた時に 1 回だけ見せ、この機械には
  合言葉から作った鍵だけを、`secret.key` で封じて持つ（毎日の写しを人の手なしで作るため）。合言葉を忘れると、写しは開けない。
- 写す物は、控えと同じ一覧（standby/manifest.py）に、この機械だけの小さい物（つないだ機械・Add-on の記録など。BACKUP_OWN）を足した物。
- 置き方: 中身を 1 MiB ずつに分け、塊ごとに暗号化して `blocks/` に置く。名前は塊の印（鍵つき）なので、同じ中身は 1 回しか書かない。
  1 回分の写しは、目録（道・大きさ・塊の名前）を暗号化した `copies/<時刻>.copy` の 1 ファイル。変わっていないファイルは読みもしない。
  SQLite は一貫した写しを作ってから分ける（ページの位置が変わらないので、変わった所だけが新しい塊になる）。
- 作ったときに確かめる: SQLite の写しは `quick_check`、書いた塊は読み直して開く。
- 前に書いた塊は、大きさが合うときだけ使い回す（途中で切れた物・0 バイトの物は書き直す）。大きさが同じまま壊れた塊は、毎月の戻す練習が
  見つけて捨てる。次の回が書き直し、その後にもう一度練習する。
- 外付けが満杯なら、残すと決めた世代はそのままで、どの写しからも指されない塊と古い写しを先に消して、1 回だけ書き直す。
- 平文の一時の写しは外付けへ置かない。Mac は中身を共有した写し（APFS）、Linux は入るなら RAM に作り、内蔵へ書く量を減らす（_work_dir）。
- 世代: 毎日の物を 7、毎週の物を 4。どの目録からも指されなくなった塊を消す。
- 戻すときは、動いているデータを上書きしない。空のフォルダへ広げる（restore_to）。入れ替える手順は docs/setup-and-operations.md。
- 戻す練習（drill）: 全部の塊を開けるかを確かめ、小さい DB は実際に広げて `quick_check` と件数と鍵を見る。本番の data には触らない。

外付けの形（<外付け>/AONEXIS/backups/<この機械の印>-<鍵の印>/）:
  backup.json   平文の頭書き（形の版・塩・鍵の印）。合言葉だけから鍵を作り直すのに要る
  blocks/ab/…   塊（12 バイトの nonce ＋ AES-256-GCM）
  copies/*.copy 目録（同じ形で暗号化した JSON の行）
"""
from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import external_drive
from app.config import data_dir
from app.elapsed import since
from app.jsonfile import write_json
from app.platforms import host
from app.security import keystore
from app.standby import manifest

logger = logging.getLogger("control_deck.backup")

SCHEMA = "aonexis-backup/1"
BLOCK = 1024 * 1024
SEAL_BYTES = 12 + 16                   # 封じた塊が、中身より大きい分（nonce と印）
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
KEEP_DAILY, KEEP_WEEKLY = 7, 4
EVERY_SECONDS = 20 * 3600              # 前の写しからこれだけたち、静かな時刻なら作る
OVERDUE_SECONDS = 36 * 3600            # これを過ぎたら、時刻を待たずに作る
QUIET_HOURS = range(2, 6)              # この機械の時刻
DRILL_SECONDS = 30 * 86400
DRILL_DB_BYTES = 512 * 1024 ** 2       # 戻す練習で、実際に広げて確かめる DB の大きさの上限（大きい物は塊を開けるかだけ）
MIN_PHRASE = 12
WRITE_WAIT = 30.0
FULL = (errno.ENOSPC, errno.EDQUOT)
SQLITE_HEAD = b"SQLite format 3\x00"
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # まぎらわしい字（0 O 1 I）を除く

# この機械だけのバックアップには入れる、機械ごとの物（控えへは写さない。manifest の own の行のうち、作り直せない小さい物）。
# 入れない物: モデル・ランタイム・導入した機能の本体・ログ・キャッシュ・途中の仕事・作業場・控えの記録。
BACKUP_OWN = (
    "addon-token.key", "llm-gateway.json", "nodes.json", "placement.json", "placement-machines.json", "addon-borrow.json",
    "addon-inbox/settings.json", "addons", "feature-data", "plugins",
    "llama-runtime.json", "llm-tasks.json", "model-*.json", "resource-load-profiles.json", "retrieval-settings.json", "speech-engines.json",
    "amd-fan-*", "cpu-fan.json", "gpu-tuning.json", "power-schedule.json", "server-mode.json", "remote_desktop.json", "services",
    "terminal-automation", "terminal-tmux.conf", "scripts", "ai-commander/*", "approvals", "gate-code",
)

_lock = threading.Lock()               # 写し・練習は 1 つずつ


class BackupError(RuntimeError):
    """作れない・戻せない理由。文はそのまま利用者へ見せられる。"""


# ------------------------------------------------------------ 設定と鍵
def _settings_path() -> Path:
    return data_dir() / "backup.json"


def settings() -> dict[str, Any]:
    saved = keystore.read_json(_settings_path())
    return {"enabled": bool(saved.get("enabled")), "store": str(saved.get("store") or ""), "salt": str(saved.get("salt") or ""),
            "key": str(saved.get("key") or ""), "set_at": saved.get("set_at"), "last": saved.get("last") or {}, "drill": saved.get("drill") or {}}


def _save(**values: Any) -> dict[str, Any]:
    state = {**settings(), **values}
    write_json(_settings_path(), state, indent=None)
    return state


def derive(phrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(phrase.encode(), salt=salt, n=SCRYPT["n"], r=SCRYPT["r"], p=SCRYPT["p"], dklen=32, maxmem=128 * 1024 ** 2)


def key_check(key: bytes) -> str:
    """鍵が同じかを見くらべる印。鍵そのものは分からない。"""
    return hmac.new(key, b"aonexis-backup-check", hashlib.sha256).hexdigest()[:16]


def new_phrase() -> str:
    """読み上げやすい 32 字（160 ビット）。"""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(8))


def set_phrase(phrase: str | None = None) -> str:
    """合言葉を決めて、バックアップを入にする。返した合言葉は、ここでしか見られない（この機械には残さない）。

    合言葉を変えると鍵が変わるので、新しい置き場に最初から作り直す（前の置き場は、前の合言葉で開ける。人が消すまで残る）。"""
    phrase = (phrase or "").strip() or new_phrase()
    if len(phrase) < MIN_PHRASE:
        raise BackupError(f"合言葉は {MIN_PHRASE} 字以上にしてください")
    salt = secrets.token_bytes(16)
    key = derive(phrase, salt)
    _save(enabled=True, store=settings()["store"] or uuid.uuid4().hex[:12], salt=salt.hex(),
          key=keystore.seal(base64.b64encode(key).decode()), set_at=int(time.time()), last={}, drill={})
    (data_dir() / "backup-seen.json").unlink(missing_ok=True)
    return phrase


def disable() -> None:
    """やめる。鍵を忘れる（外付けの写しは残る。合言葉があれば開ける）。"""
    _save(enabled=False, key="", salt="")
    (data_dir() / "backup-seen.json").unlink(missing_ok=True)


def _key() -> bytes:
    state = settings()
    sealed = keystore.unseal(state["key"]) if state["enabled"] else ""
    if not sealed:
        raise BackupError("バックアップの合言葉が決まっていません。設定で合言葉を決めると始まります")
    return base64.b64decode(sealed)


# ------------------------------------------------------------ 置き場
def _drive() -> str:
    from app.addons import inbox

    return inbox.settings()["external"]


def store_root(key: bytes | None = None, *, write: bool = True) -> Path:
    """外付けの上の、この機械・この鍵の置き場。外付けを選んでいない・見えないときは BackupError（内蔵へは書かない）。

    write=False は、見るだけ（画面の様子）。書けるかの試し書きをしない。"""
    drive = _drive()
    if not drive:
        raise BackupError("外付けのディスクを選んでいません（設定 › 別の機械 › 受け取った成果物の置き場）。内蔵へは作りません")
    key = key or _key()
    root = Path(drive) / "AONEXIS" / "backups" / f"{settings()['store']}-{key_check(key)}"
    try:
        if write:
            external_drive.probe(drive, root)
        elif not external_drive.on_drive(drive, external_drive.mounted, drive):
            raise FileNotFoundError(2, "外付けが見えません")
    except OSError as exc:
        raise BackupError(f"外付けのディスクを使えません（{exc.strerror or exc}）。つなぐと、次の時刻に作ります") from exc
    return root


def _seal(key: bytes, data: bytes, name: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, data, name)


def _open(key: bytes, sealed: bytes, name: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], name)
    except (InvalidTag, ValueError):
        raise BackupError("写しを開けません（合言葉が違うか、写しが壊れています）") from None


def _block_name(key: bytes, data: bytes) -> str:
    return hmac.new(key, hashlib.sha256(data).digest(), hashlib.sha256).hexdigest()


def _block_path(root: Path, name: str) -> Path:
    return root / "blocks" / name[:2] / name


def _whole(root: Path, name: str, length: int) -> bool:
    """中身が length バイトの塊が、外付けに大きさどおりにあるか（名前だけを見ると、途中で切れた塊を使い回し続ける）。"""
    try:
        return _block_path(root, name).stat().st_size == length + SEAL_BYTES
    except OSError:
        return False


def _split(names: str) -> list[str]:
    """目録の中の、つないだ塊の名前（64 字ずつ）。"""
    return [names[i:i + 64] for i in range(0, len(names), 64)]


def _discard(root: Path, names: list[str]) -> None:
    """開けない塊を捨てる。残すと、次の回が「もうある」と見て書き直さない。外付けが見えないだけのときは触らない。"""
    store_root()                                               # 見えない・書けないなら、ここで BackupError
    for name in names:
        try:
            _block_path(root, name).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("開けない塊を捨てられません（%s…）: %s", name[:12], exc)


def _put(path: Path, data: bytes) -> None:
    def write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = path.with_name(f".{path.name}.{os.getpid()}.part")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    external_drive.on_drive(_drive(), write, wait=WRITE_WAIT)


def _read_block(root: Path, key: bytes, name: str) -> bytes:
    try:
        data = _open(key, _block_path(root, name).read_bytes(), bytes.fromhex(name))
    except OSError as exc:
        raise BackupError(f"写しの中身が足りません（{name[:12]}…: {exc.strerror or exc}）") from exc
    if _block_name(key, data) != name:
        raise BackupError("写しの中身が、目録と合いません")
    return data


# ------------------------------------------------------------ 写す物
def _is_sqlite(file: Path) -> bool:
    try:
        with file.open("rb") as stream:
            return stream.read(16) == SQLITE_HEAD
    except OSError:
        return False


def _own_files(folder: Path, path: str) -> Iterator[tuple[str, Path]]:
    with os.scandir(folder) as found:
        entries = sorted(found, key=lambda entry: entry.name)
    for entry in entries:
        name = f"{path}/{entry.name}"
        if entry.is_symlink() or entry.name == ".DS_Store" or entry.name.endswith((".tmp", ".part", *manifest.SIDES)):
            continue
        if entry.is_dir(follow_symlinks=False):
            if not manifest.rebuilt(entry.path, entry.name):
                yield from _own_files(Path(entry.path), name)
        elif entry.is_file(follow_symlinks=False):
            yield name, Path(entry.path)


def sources(skipped: list[str]) -> Iterator[tuple[str, Path, str]]:
    """写す物（道・場所・"db" か "files"）。控えと同じ物に、この機械だけの物を足す。"""
    yield from manifest.sources(skipped)
    for pattern in BACKUP_OWN:
        for found in sorted(data_dir().glob(pattern)):
            path = found.relative_to(data_dir()).as_posix()
            rule = manifest.classify(path)
            if rule is None or rule.kind != "own" or found.is_symlink() or path.endswith(manifest.SIDES):
                continue                               # 写す物の行に当たる物は、上でもう出した
            mode = found.lstat().st_mode
            files = [(path, found)] if stat.S_ISREG(mode) else _own_files(found, path) if stat.S_ISDIR(mode) else []
            for name, file in files:
                yield name, file, "db" if _is_sqlite(file) else "files"


def _signature(path: Path) -> list[int]:
    from app.standby.snapshot import _signature as signature

    return signature(path)


# ------------------------------------------------------------ 作る
def _ram_works() -> Path | None:
    return host.ram_dir / "control-deck" if host.ram_dir else None


def _work_dir(size: int, prefix: str = "backup-") -> Path:
    """平文の一時の写し（size バイト）を置く、まだ無いフォルダ。RAM の置き場がある OS で、空きの 1/4 に収まるなら RAM。ほかは data の中。"""
    ram, memory = _ram_works(), host.memory()
    if ram and memory and size * 4 <= memory.available:
        try:
            if shutil.disk_usage(ram.parent).free >= size * 2:
                return ram / f"{prefix}{uuid.uuid4().hex}"
        except OSError:
            pass
    return data_dir() / "tmp" / f"{prefix}{uuid.uuid4().hex}"


def sweep_work() -> int:
    """落ちた回の、平文の一時の写しを消す（毎時の手入れと起動のすぐ後。maintenance/service.py の LEFTOVERS）。動いている間は触らない。"""
    if not _lock.acquire(blocking=False):
        return 0
    removed = 0
    try:
        for folder in (data_dir() / "tmp", _ram_works()):
            for old in folder.glob("backup-*") if folder else ():
                if old.is_dir() and not old.is_symlink():
                    shutil.rmtree(old, ignore_errors=True)
                    removed += not old.exists()
    finally:
        _lock.release()
    return removed


def _copy_name(root: Path, made: float) -> str:
    """写しの名前（作った時刻）。時計が戻っていたら、前の写しの 1 秒後にする（古い名前にすると、作ったばかりの写しが先に消え、戻すときに前の物を選ぶ）。"""
    when = datetime.fromtimestamp(made).replace(microsecond=0)
    for name in copies(root):
        try:
            when = max(when, datetime.strptime(name, "%Y%m%d-%H%M%S") + timedelta(seconds=1))
            break                                              # 新しい順なので、読める最初の 1 つでよい
        except ValueError:
            continue
    return when.strftime("%Y%m%d-%H%M%S")


def run(progress: Callable[[str, int, int], None] | None = None) -> dict[str, Any]:
    """1 回分の写しを作る。結果は設定の last に残る。失敗は BackupError（last にも残す）。"""
    if not _lock.acquire(blocking=False):
        raise BackupError("バックアップが動いています")
    started = time.time()
    try:
        result = _run(progress or (lambda *_: None))
        _save(last={**result, "ok": True, "at": int(time.time()), "seconds": round(time.time() - started, 1)})
        return result
    except BackupError as exc:
        _save(last={**{k: v for k, v in settings()["last"].items() if k in ("good_at", "copy")}, "ok": False, "at": int(time.time()), "error": str(exc)})
        raise
    except OSError as exc:
        text = f"バックアップを書けません（{exc.strerror or exc}）"
        _save(last={**{k: v for k, v in settings()["last"].items() if k in ("good_at", "copy")}, "ok": False, "at": int(time.time()), "error": text})
        raise BackupError(text) from exc
    finally:
        _lock.release()


def _run(progress: Callable[[str, int, int], None]) -> dict[str, Any]:
    key = _key()
    if reason := manifest.problem():
        raise BackupError(reason)
    root = store_root(key)
    state = settings()
    using: set[str] = set()                                    # この回の目録が指す塊（満杯の片付けで消さない）
    cleared = False

    def put(path: Path, data: bytes) -> None:
        nonlocal cleared
        try:
            _put(path, data)
        except OSError as exc:
            if exc.errno not in FULL:
                raise
            if not cleared:                                    # 片付けは写しを作った後なので、満杯だといつまでも進まない。先に 1 回だけ片付ける
                cleared = True
                logger.warning("外付けがいっぱいです。残すと決めた写しはそのままで、いらない塊を先に片付けます")
                prune(root, key, using=using, grace=0)
                try:
                    _put(path, data)
                    return
                except OSError as again:
                    if again.errno not in FULL:
                        raise
            raise BackupError("外付けのディスクがいっぱいです。空きを作ると、次の回に続きから作ります（残っている写しは、そのまま戻せます）") from exc

    head_path = root / "backup.json"
    if not head_path.is_file():
        put(head_path, json.dumps({"schema": SCHEMA, "salt": state["salt"], "scrypt": SCRYPT, "check": key_check(key)}).encode())
    seen_path = data_dir() / "backup-seen.json"
    known = keystore.read_json(seen_path).get("files") or {}
    seen: dict[str, Any] = {}
    work: Path | None = None
    skipped: list[str] = []
    lines: list[str] = []
    total = new_bytes = 0
    fresh: list[str] = []
    listed = list(sources(skipped))
    try:
        for number, (path, file, kind) in enumerate(listed):
            progress("写しています", number, len(listed))
            if path.endswith("/"):
                lines.append(json.dumps([path, 0, 0o700, 0, "dir", ""], ensure_ascii=False))
                continue
            try:
                info, signature = file.stat(), _signature(file)
            except OSError:
                continue                                   # 並べている間に消えた
            held = known.get(path)
            if held and held[0] == signature and all(_whole(root, name, min(BLOCK, int(held[1]) - i * BLOCK)) for i, name in enumerate(_split(held[2]))):
                size, names = int(held[1]), held[2]
            else:
                reading = file
                if kind == "db":
                    from app.knowledge.backup import BackupError as SnapshotError
                    from app.knowledge.backup import snapshot_sqlite

                    if work is not None:                       # 大きさに合わせて置き場を選び直す。前の写しはもう要らない
                        shutil.rmtree(work, ignore_errors=True)
                    work = _work_dir(info.st_size)
                    work.mkdir(parents=True, mode=0o700)
                    reading = work / "db"
                    try:
                        snapshot_sqlite(file, reading, check=True)       # 一貫した写し + quick_check
                    except (SnapshotError, sqlite3.Error) as exc:
                        raise BackupError(f"DB の写しを作れません（{path}: {exc}）") from exc
                size, parts = 0, []
                try:
                    with reading.open("rb") as stream:
                        while data := stream.read(BLOCK):
                            name = _block_name(key, data)
                            using.add(name)
                            if not _whole(root, name, len(data)):
                                put(_block_path(root, name), _seal(key, data, bytes.fromhex(name)))
                                fresh.append(name)
                                new_bytes += len(data)
                            parts.append(name)
                            size += len(data)
                except FileNotFoundError:
                    continue
                names = "".join(parts)
                seen_signature = _signature(file)
                if seen_signature == signature:                # 読んでいる間に変わった物は、次も読み直す
                    seen[path] = [signature, size, names]
            using.update(_split(names))
            if held and path not in seen and held[0] == signature:
                seen[path] = held
            mode = info.st_mode & 0o755 if path.startswith(manifest.PROJECTS) else 0o600 | info.st_mode & 0o100
            lines.append(json.dumps([path, size, mode, int(info.st_mtime), kind, names], ensure_ascii=False))
            total += size
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
    progress("確かめています", len(listed), len(listed))
    if bad := _unreadable(root, key, fresh):                   # 書いた塊を読み直して開く
        raise BackupError(f"書いたばかりの塊 {len(bad)} 個を、読み直すと開けません。外付けのディスクが壊れかけているかもしれません（塊は捨てたので、次の回が書き直します）")
    made = time.time()
    head = {"schema": SCHEMA, "made_at": made, "files": len(lines), "bytes": total, "skipped": skipped[:50], "unknown": manifest.unknown()[:20],
            "keys": _machine_keys()}
    name = _copy_name(root, made)
    body = (json.dumps(head, ensure_ascii=False) + "\n" + "\n".join(lines)).encode()
    put(root / "copies" / f"{name}.copy", _seal(key, body, name.encode()))
    read_copy(root, key, name)                                 # 目録も読み直して開く
    write_json(seen_path, {"files": seen}, indent=None)
    removed = prune(root, key)
    logger.info("バックアップを作りました: %s（%d 件・%.1f MB、新しく書いた分 %.1f MB）", name, len(lines), total / 1e6, new_bytes / 1e6)
    return {"copy": name, "good_at": int(made), "files": len(lines), "bytes": total, "new_bytes": new_bytes, "removed_copies": removed, "skipped": len(skipped)}


def _unreadable(root: Path, key: bytes, names: list[str], progress: Callable[[str, int, int], None] = lambda *_: None) -> list[str]:
    """開けない塊を探して捨て、その名前を返す。一時の読み損ないで捨てないよう、2 回読む。"""
    bad = []
    for number, name in enumerate(names):
        if number % 64 == 0:
            progress("写しを開いています", number, len(names))
        for _ in range(2):
            try:
                _read_block(root, key, name)
                break
            except BackupError as exc:
                reason = exc
        else:
            logger.warning("開けない塊: %s", reason)
            bad.append(name)
    if bad:
        _discard(root, bad)
    return bad


def _machine_keys() -> dict[str, str]:
    """この data を開く鍵（目録の中に、合言葉の鍵で封じて入る）。"""
    found = {}
    for name in (manifest.KEY, "secret-previous.key"):
        path = data_dir() / name
        if path.is_file():
            found[name] = base64.b64encode(path.read_bytes()).decode()
    return found


# ------------------------------------------------------------ 読む・世代
def copies(root: Path) -> list[str]:
    """写しの名前。新しい順。"""
    try:
        return sorted((item.stem for item in (root / "copies").glob("*.copy")), reverse=True)
    except OSError:
        return []


def read_copy(root: Path, key: bytes, name: str) -> tuple[dict[str, Any], list[list[Any]]]:
    try:
        sealed = (root / "copies" / f"{name}.copy").read_bytes()
    except OSError as exc:
        raise BackupError(f"写しがありません（{name}）") from exc
    head, *rows = _open(key, sealed, name.encode()).decode().split("\n")
    return json.loads(head), [json.loads(row) for row in rows if row]


def kept(names: list[str]) -> set[str]:
    """残す写し: 毎日の新しい物を KEEP_DAILY 日分、毎週の新しい物を KEEP_WEEKLY 週分。名前は時刻なので、名前だけで決まる。"""
    days: dict[str, str] = {}
    weeks: dict[tuple[int, int], str] = {}
    for name in sorted(names, reverse=True):
        try:
            when = datetime.strptime(name, "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        days.setdefault(name[:8], name)
        weeks.setdefault(when.isocalendar()[:2], name)
    return {*list(days.values())[:KEEP_DAILY], *list(weeks.values())[:KEEP_WEEKLY]}


def prune(root: Path, key: bytes, *, using: set[str] | frozenset[str] = frozenset(), grace: float = 3600) -> int:
    """古い写しと、どの写しからも指されなくなった塊を消す。開けない目録が 1 つでもあれば、塊は消さない。
    grace は、書いたばかりの塊（次の目録が指すかもしれない）を残す秒数。書いている途中で呼ぶときは、使う塊を using で渡して 0 にする。"""
    names = copies(root)
    keep = kept(names)
    removed = 0
    for name in names:
        if name not in keep:
            (root / "copies" / f"{name}.copy").unlink(missing_ok=True)
            removed += 1
    used: set[str] = set(using)
    try:
        for name in keep:
            for row in read_copy(root, key, name)[1]:
                used.update(_split(row[5]))
    except BackupError:
        logger.warning("開けない目録があるので、古い塊は消しません")
        return removed
    now = time.time()
    for folder in (root / "blocks").glob("*"):
        for block in folder.iterdir():
            try:
                if block.name not in used and since(block.stat().st_mtime, now) >= grace:
                    block.unlink()
            except OSError:
                continue
    return removed


# ------------------------------------------------------------ 戻す
def open_store(root: Path, phrase: str) -> bytes:
    """合言葉だけから、置き場の鍵を作る（この機械の設定が無くても戻せる）。"""
    try:
        head = json.loads((root / "backup.json").read_text(encoding="utf-8"))
        key = derive(phrase.strip(), bytes.fromhex(head["salt"]))
    except (OSError, ValueError, KeyError) as exc:
        raise BackupError("バックアップの置き場ではありません（backup.json を読めません）") from exc
    if head.get("schema") != SCHEMA:
        raise BackupError("この版では開けない形のバックアップです")
    if not hmac.compare_digest(key_check(key), str(head.get("check"))):
        raise BackupError("合言葉が違います")
    return key


def _target(dest: Path, path: str) -> Path:
    parts = path.removesuffix("/").split("/")
    if any(part in ("", ".", "..") or "\\" in part or "\x00" in part for part in parts):
        raise BackupError("写しの中の道が正しくありません")
    return dest / "projects" / Path(*parts[1:]) if parts[0] == manifest.PROJECTS and len(parts) > 1 else dest / "data" / Path(*parts)


def restore_to(root: Path, key: bytes, dest: Path, *, name: str | None = None, only: Callable[[list[Any]], bool] | None = None) -> dict[str, Any]:
    """写しを、空のフォルダ dest へ広げる（dest/data と dest/projects）。動いているデータには触らない。DB は quick_check まで見る。"""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise BackupError("戻す先が空ではありません。空のフォルダを指定してください")
    names = copies(root)
    name = name or (names[0] if names else "")
    if not name:
        raise BackupError("写しがありません")
    head, rows = read_copy(root, key, name)
    (dest / "data").mkdir(parents=True, mode=0o700)
    files = size = 0
    databases: dict[str, Any] = {}
    for row in rows:
        path, _size, mode, mtime, kind, names_hex = row
        if only is not None and not only(row):
            continue
        target = _target(dest, path)
        if kind == "dir":
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            for block in _split(names_hex):
                stream.write(_read_block(root, key, block))
        if target.stat().st_size != _size:
            raise BackupError(f"戻した物の大きさが目録と違います（{path}）")
        os.chmod(target, int(mode) & 0o755 or 0o600)
        os.utime(target, (mtime, mtime))
        files += 1
        size += _size
        if kind == "db":
            databases[path] = check_database(target)
    for key_name, value in (head.get("keys") or {}).items():
        if key_name in (manifest.KEY, "secret-previous.key") and only is None:
            fd = os.open(dest / "data" / key_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(base64.b64decode(value))
    bad = [path for path, found in databases.items() if found["check"] != "ok"]
    if bad:
        raise BackupError(f"戻した DB が壊れています: {', '.join(bad[:5])}")
    return {"copy": name, "made_at": head.get("made_at"), "files": files, "bytes": size, "databases": databases, "keys": sorted(head.get("keys") or {})}


def check_database(path: Path) -> dict[str, Any]:
    """quick_check と、表ごとの件数。"""
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        check = connection.execute("PRAGMA quick_check").fetchone()[0]
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        rows = 0
        for table in tables:
            rows += connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        return {"check": check, "tables": len(tables), "rows": rows}
    except sqlite3.Error as exc:
        return {"check": f"開けません: {exc}", "tables": 0, "rows": 0}
    finally:
        connection.close()


def drill(progress: Callable[[str, int, int], None] | None = None) -> dict[str, Any]:
    """戻す練習。いちばん新しい写しの全部の塊を開けるかを確かめ（開けない塊は捨てて、次の回に書き直させる）、小さい DB は一時の置き場へ広げて quick_check・件数・鍵を見る。"""
    if not _lock.acquire(blocking=False):
        raise BackupError("バックアップが動いています")
    started, progress = time.time(), progress or (lambda *_: None)
    work: Path | None = None
    try:
        key = _key()
        root = store_root(key)
        names = copies(root)
        if not names:
            raise BackupError("写しがまだありません")
        head, rows = read_copy(root, key, names[0])
        blocks = sorted({name for row in rows for name in _split(row[5])})
        if bad := _unreadable(root, key, blocks, progress):
            raise BackupError(f"写しの中の塊 {len(blocks)} 個のうち {len(bad)} 個が、壊れているか足りません。次のバックアップで書き直し、もう一度確かめます")
        small = [row for row in rows if row[4] == "db" and row[1] <= DRILL_DB_BYTES]
        work = _work_dir(sum(row[1] for row in small), "backup-drill-")
        found = restore_to(root, key, work, name=names[0], only=lambda row: row[4] == "db" and row[1] <= DRILL_DB_BYTES)
        key_ok = _drill_key(head)
        result = {"ok": key_ok, "at": int(time.time()), "seconds": round(time.time() - started, 1), "copy": names[0], "blocks": len(blocks),
                  "databases": len(found["databases"]), "rows": sum(item["rows"] for item in found["databases"].values()),
                  **({} if key_ok else {"error": "写しの中の鍵が、この機械の鍵と違います"})}
        _save(drill=result)
        return result
    except BackupError as exc:
        _save(drill={**{k: v for k, v in settings()["drill"].items() if k == "good_at"}, "ok": False, "at": int(time.time()), "error": str(exc)})
        raise
    except OSError as exc:
        text = f"戻す練習を続けられません（{exc.strerror or exc}）"
        _save(drill={**{k: v for k, v in settings()["drill"].items() if k == "good_at"}, "ok": False, "at": int(time.time()), "error": text})
        raise BackupError(text) from exc
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        _lock.release()


def _drill_key(head: dict[str, Any]) -> bool:
    """写しの中の鍵で、この機械の封じた値（バックアップの鍵そのもの）を開けるか。役の交代で鍵が替わった後は、前の鍵で封じたままの値もある。"""
    from cryptography.fernet import Fernet, InvalidToken

    sealed, saved = settings()["key"], head.get("keys") or {}
    if manifest.KEY not in saved:
        return not (data_dir() / manifest.KEY).is_file()
    for one in (line for value in saved.values() for line in base64.b64decode(value).split()):       # secret-previous.key は 1 行に 1 本
        try:
            Fernet(one).decrypt(sealed.encode())
            return True
        except (InvalidToken, ValueError):
            continue
    return False


# ------------------------------------------------------------ 予定と状態
def due(now: float | None = None) -> str:
    """いま流す物（"run"・"drill"・空）。毎時の手入れが呼ぶ。"""
    state = settings()
    if not state["enabled"] or not state["key"]:
        return ""
    now = time.time() if now is None else now
    last, tried = state["last"], state["drill"]
    age = since(last.get("good_at"), now)                      # 時計が戻って「未来」になった記録は、無い物として扱う
    if age >= OVERDUE_SECONDS or (age >= EVERY_SECONDS and datetime.fromtimestamp(now).hour in QUIET_HOURS):
        return "run" if last.get("ok") or since(last.get("at"), now) >= 3000 else ""       # 失敗の直後に、続けて叩かない
    if last.get("good_at") and (since(tried.get("at") or state["set_at"], now) >= DRILL_SECONDS
                                or tried.get("ok") is False and last["good_at"] > float(tried.get("at") or 0)):      # 落ちた練習は、次の写しの後にもう一度
        return "drill"
    return ""


def tick() -> dict[str, Any]:
    """毎時の手入れから。時刻が来ていれば作る・練習する。失敗は通知して、手入れは続ける。"""
    what = due()
    if not what:
        return {"ran": ""}
    try:
        result = run() if what == "run" else drill()
        if what == "drill" and not result["ok"]:
            raise BackupError(result.get("error") or "戻す練習に合格しませんでした")
        return {"ran": what, "ok": True}
    except BackupError as exc:
        logger.warning("バックアップ（%s）に失敗しました: %s", what, exc)
        _notify("バックアップを作れませんでした" if what == "run" else "バックアップの戻す練習に失敗しました", str(exc))
        return {"ran": what, "ok": False, "error": str(exc)}


def _notify(title: str, body: str) -> None:
    try:
        from app.alerts.events import notify_event

        notify_event("backup", title=title, body=body[:300], url="/settings", tag="backup", permission="settings.manage", cooldown=6 * 3600)
    except Exception:  # noqa: BLE001 - 通知できなくても続ける
        logger.warning("バックアップの通知を出せません", exc_info=True)


def status() -> dict[str, Any]:
    """画面に出す今の様子。鍵・合言葉・塩は出さない。"""
    state = settings()
    drive, problem, names = _drive(), "", []
    if state["enabled"] and state["key"]:
        try:
            names = copies(store_root(write=False))
        except BackupError as exc:
            problem = str(exc)
    elif not drive:
        problem = "外付けのディスクを選ぶと、使えます"
    return {"enabled": state["enabled"] and bool(state["key"]), "set_at": state["set_at"], "drive": drive, "problem": problem,
            "copies": names[:KEEP_DAILY + KEEP_WEEKLY], "last": state["last"], "drill": state["drill"], "running": _lock.locked(),
            "keep": {"daily": KEEP_DAILY, "weekly": KEEP_WEEKLY}}


def main(argv: list[str] | None = None) -> int:
    """戻す道具。 python -m app.database.backup list|restore <置き場> [--to <空のフォルダ>] [--copy <名前>]。合言葉は標準入力か、端末で聞く。"""
    import argparse
    import getpass
    import sys

    parser = argparse.ArgumentParser(prog="python -m app.database.backup")
    parser.add_argument("action", choices=("list", "restore"))
    parser.add_argument("store", type=Path, help="外付けの上の置き場（…/AONEXIS/backups/<名前>）")
    parser.add_argument("--to", type=Path)
    parser.add_argument("--copy")
    args = parser.parse_args(argv)
    phrase = getpass.getpass("合言葉: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    try:
        key = open_store(args.store, phrase)
        if args.action == "list":
            for name in copies(args.store):
                head, rows = read_copy(args.store, key, name)
                print(f"{name}  {head['files']} 件  {head['bytes'] / 1e6:.1f} MB")
            return 0
        if args.to is None:
            parser.error("restore には --to <空のフォルダ> が要ります")
        found = restore_to(args.store, key, args.to, name=args.copy)
    except BackupError as exc:
        print(f"戻せません: {exc}", file=sys.stderr)
        return 1
    print(f"戻しました: {found['copy']}（{found['files']} 件・{found['bytes'] / 1e6:.1f} MB）→ {args.to}")
    for path, item in sorted(found["databases"].items()):
        print(f"  {path}: {item['check']}・{item['tables']} 表・{item['rows']} 行")
    print("入れ替える手順は docs/setup-and-operations.md の「バックアップから戻す」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
