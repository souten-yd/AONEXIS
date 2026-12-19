"""時計のランチャーへ配るアプリの目録と、GitHub Release の取り込み。設計は docs/design-companion-stopwatch.md 12 章。

置き場は firmware.py（kind ごと）。素材（data）は appdata.py。ここは「どのアプリを・どの repo から取り込めるか」の表と、取り込みの照合だけ。
取り込みは管理者が画面で押したとき、と、機器が目録を問い合わせたとき（2026-12-07 利用者の指定。refresh_on_query・
アプリごとに REFRESH_SECONDS に 1 回まで・同時に 1 本だけ・未反映の Release だけ取り込む）。時計は GitHub と話さない（LAN の ControlDeck だけ）。

本体と素材は対で取り込む（2026-12-09）。manifest.json に最上位の `"data"`（file・size・sha256・root・files・bytes・catalogCrc）が
あるアプリだけ、bin を全部取って照合 → 素材が今と同じでなければ zip を一時ファイルへ取って root の項目だけを一時の場所へ展開・照合
→ 置き場を入れ替え → bin を公開、の順。途中の失敗は何も変えず、bin の公開で失敗したら置き場を古い物へ戻す。
`data` が無いアプリは従来どおり bin だけ（ChaosHead の素材の目録 CRC が bin と合わず INVALID MANIFEST になるのを避ける）。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from urllib.parse import quote

from fastapi import HTTPException

from pathlib import Path

from app.companion import appdata, elf_assets, firmware, registry
from app.web_collector import egress, github_api

# 取り込める repo の初期値（2026-12-10 から登録簿 data/companion/registry.json が正本）。登録簿が無い初回の読み込みで、
# ここの 5 つをそのまま書き写す（既存の置き場・版・動きを変えない）。以後は登録簿だけが決める（管理者が URL で足す・外す）。
# launcher は GitHub からは取り込まず（repo なし）、管理者の PUT /firmware?kind=launcher で登録し /device/launcher で配る特別扱い（登録簿には入れない）。
# boards: 機種 → Release の資産の既定の名前（ランチャーから起動して戻れる bin）。manifest の file・boards の file が優先。
# 表に無い機種の bin は取り込まない（例 SplashBox v0.2.0 の splashbox-cores3.bin は単体用でランチャーへ戻れない）。
# stem: 置き場のファイル名（companion だけ昔の名前 m5-stopwatch のまま＝すでに登録した版・OTA がそのまま読める）。
_SEED: dict[str, dict] = {
    "companion": {"name": "ControlDeck コンパニオン", "repo": "souten-yd/ControlDeckWatchCompanion", "stem": "m5-stopwatch",
                  "boards": {"stopwatch": "companion-launcher.bin"}},
    "chaoswatch": {"name": "ChaosWatch", "repo": "souten-yd/ChaosWatch",
                   "boards": {"stopwatch": "chaoswatch-launcher.bin", "cores3": "chaoswatch-cores3-launcher.bin"}},
    "splashbox": {"name": "SplashBox", "repo": "souten-yd/SplashBox",
                  "boards": {"stopwatch": "splashbox-launcher.bin", "cores3": "splashbox-cores3-launcher.bin"}},
    "chaoshead": {"name": "ChaosHead", "repo": "souten-yd/ChaosHead",
                  "sd_last": ["ChaosHead/voice/index.bin", "ChaosHead/voice/catalog.json", "ChaosHead/manifest.json", "ChaosHead/manifest.bin"],
                  "sd_root": "/",      # 素材の置き場の中に ChaosHead/ があり、CoreS3 の SD では /ChaosHead/... に置く古い形
                  "boards": {"stopwatch": "chaoshead-stopwatch-launcher.bin", "cores3": "chaoshead-cores3-launcher.bin"}},
    "karaage": {"name": "唐揚げダンジョン", "repo": "souten-yd/KarageDungeon",
                "sd_last": ["kd/manifest.txt"],   # 素材の包みの中は kd/ の下（manifest は最後に置く）
                "boards": {"stopwatch": "karaage-launcher.bin", "cores3": "karaage-cores3-launcher.bin"}},
}
_LAUNCHER = {"name": "ランチャー", "repo": "", "device": False, "boards": {}}

# 生きている表（登録簿から sync() が作る。置き換えず中身だけ入れ替える）。
_reg_lock = threading.RLock()
_import_lock = threading.Lock()
_reg_key: tuple | None = None
_status: dict[str, dict] = {}      # id → {checked_at, version, error}（最後に GitHub を見た結果。メモリだけ）


def _spec(entry: dict) -> dict:
    spec = {"name": entry["name"], "repo": entry["repo"], "device": True, "boards": dict(entry.get("boards") or {})}
    for key in ("sd_root", "sd_last", "stem", "elf_boards"):
        if entry.get(key):
            spec[key] = entry[key]
    return spec


APPS: dict[str, dict] = {"launcher": dict(_LAUNCHER), **{i: _spec(e) for i, e in _SEED.items()}}     # 起動直後は初期値（最初の sync が登録簿に置き換える）


def sync(force: bool = False) -> None:
    """登録簿（data/companion/registry.json）を読み、表（APPS）と置き場の表（firmware.STEMS）へ反映する。
    ファイルが変わっていなければ何もしない（stat だけ）。無ければ初期値（_SEED）を書き写す。壊れていれば初期値で動き、ファイルは触らない。"""
    global _reg_key
    with _reg_lock:
        p = registry.path()
        try:
            st = p.stat()
            key: tuple = (str(p), st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            key = (str(p), None, None)
        if not force and key == _reg_key:
            return
        try:
            entries = registry.read()
            if entries is None:
                stamp = registry.now()
                entries = {i: {**e, "builtin": True, "added_at": stamp, "added_by": "(migration)"} for i, e in _SEED.items()}
                registry.write(entries)
                st = p.stat()
                key = (str(p), st.st_mtime_ns, st.st_size)
        except (OSError, ValueError) as exc:
            log.warning("時計のアプリの登録簿を読めないので初期値で動きます: %s", type(exc).__name__)
            entries = {i: dict(e) for i, e in _SEED.items()}
        _reg_key = key
        for app_id in [i for i in APPS if i not in entries and i not in registry.RESERVED_IDS]:
            del APPS[app_id]
        for app_id in [i for i in firmware.STEMS if i not in entries and i not in registry.RESERVED_IDS]:
            del firmware.STEMS[app_id]
        for app_id, entry in entries.items():
            APPS[app_id] = _spec(entry)
            firmware.STEMS[app_id] = registry.stem_of(app_id, entry)
        APPS.setdefault("launcher", dict(_LAUNCHER))
        firmware.STEMS.setdefault("launcher", "launcher")


def sd_root(app_id: str) -> str:
    """素材（data/）を SD のどこへ置くか。表に sd_root が無ければ /apps/<id>/data。"""
    sync()
    return str(APPS.get(app_id, {}).get("sd_root") or f"/apps/{app_id}/data")


def sd_last(app_id: str) -> list[str]:
    """SD へ後から（この順で）置くファイルの相対パス。manifest のように「最後に置いて初めて完了」になるもの。既定は空。"""
    sync()
    return list(APPS.get(app_id, {}).get("sd_last") or [])


BOARD_NAMES = {"stopwatch": "StopWatch", "cores3": "CoreS3"}
ASSET = "firmware.bin"
MANIFEST = "manifest.json"
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,80}\.bin$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
ICON_BYTES = 32 * 32 * 2        # 32×32 の RGB565（リトルエンディアン）
_NVS_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")   # NVS の鍵（15 字まで）
STACK_MIN, STACK_MAX = 4096, 131072                 # アプリの loop のスタック（M5OS が専用のタスクで回す）
LOOK_KEYS = ("color", "icon", "stack", "save")      # 目録の apps[] へそのまま出す、manifest の見た目と起動の設定
_TAG_VERSION = re.compile(r"(\d{1,3}\.\d{1,3}\.\d{1,3})$")
log = logging.getLogger(__name__)

# 目録の問い合わせで新しい Release を取り込む（試験では conftest が切る）
AUTO_REFRESH = True
REFRESH_SECONDS = 600          # アプリごとに GitHub を見る間隔の下限
WAIT_SECONDS = 3.0             # 機器の問い合わせを待たせる上限（越えたら今の目録を返し、取り込みは裏で続ける）
RETRY_AFTER = 3                # 「更新中」の返事で、機器へ伝える問い合わせ直しの間隔（秒）
UPDATE_MAX_SECONDS = 100.0     # 1 アプリの確認・取り込みがこれを越えたら、機器へは updating=false を返す（機器側は 120 秒で諦める）
ABANDON_SECONDS = 600.0        # 裏の仕事がこれを越えて固まっていたら見捨てる（新しい仕事を許す。古い仕事の報告は無視）
_checked: dict[str, float] = {}
_state_lock = threading.Lock()
_job: dict | None = None       # 動いている裏の仕事 {gen, thread, started, phase, app, version, phase_started}（_state_lock の下だけで触る）
_gen = 0


def fetch(url: str, hosts: tuple[str, ...], limit: int) -> bytes:
    """外への取得の唯一の出口（試験はここを差し替える）。固定ホスト・https・リダイレクトの各段を検査。"""
    return github_api.get_sync(url, hosts=hosts, limit=limit,
                                  headers={"Accept": "application/vnd.github+json, application/octet-stream",
                                           "User-Agent": "ControlDeck-Companion"})


def fetch_file(url: str, hosts: tuple[str, ...], limit: int, dest: Path) -> None:
    """大きい資産を dest へストリームで書く外への取得の出口（メモリに載せない。試験はここを差し替える）。"""
    with egress.pinned_stream_sync(url, hosts=hosts, timeout=60,
                                   headers={"Accept": "application/octet-stream", "User-Agent": "ControlDeck-Companion"}) as response:
        if int(response.headers.get("content-length") or 0) > limit:
            raise egress.EgressRejected(f"取得が上限（{limit} バイト）を超えました")
        written = 0
        with dest.open("wb") as out:
            for chunk in response.iter_bytes(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    raise egress.EgressRejected(f"取得が上限（{limit} バイト）を超えました")
                out.write(chunk)


def _get_file(url: str, hosts: tuple[str, ...], limit: int, dest: Path) -> None:
    try:
        fetch_file(url, hosts, limit, dest)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub から取得できませんでした: {type(exc).__name__}") from exc


def _get(url: str, hosts: tuple[str, ...], limit: int) -> bytes:
    try:
        return fetch(url, hosts, limit)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"GitHub から取得できませんでした: {type(exc).__name__}") from exc


def catalog(board: str = firmware.BOARD, *, m5os: bool = False) -> list[dict]:
    """旧ランチャーには本物の bin、M5OS には対象機種の ELF だけを返す。"""
    sync()
    if board not in firmware.BOARDS:
        return []
    suffix = "" if board == firmware.BOARD else f"?board={board}"
    out = []
    for app_id, spec in list(APPS.items()):
        if not spec["device"]:
            continue
        elf = elf_assets.info(app_id, board, spec["repo"])
        legacy = None if m5os else firmware.info(app_id, board)
        meta = elf if m5os else legacy
        if not meta:
            continue
        base = f"/api/v1/companion/device/apps/{app_id}"
        entry = {"id": app_id, "name": spec["name"], "board": board, "version": meta["version"], "size": meta["size"],
                 "sha256": meta["sha256"], "min_launcher": meta.get("min_launcher", "0.0.0"), "notes": meta.get("notes", ""),
                 **{k: meta[k] for k in LOOK_KEYS if meta.get(k) is not None}}
        if legacy:
            entry["url"] = f"{base}/bin{suffix}"
        # M5OS 0.5.3 sends the old request; attach the same release's ELF to
        # a real same-board bin, never turn an ELF into a legacy listing.
        if elf and (m5os or elf["version"] == legacy["version"]):
            entry["elf"] = {"url": f"{base}/elf?board={board}&sha256={elf['sha256']}",
                            "size": elf["size"], "sha256": elf["sha256"]}
        out.append(entry)
    return out


def listing() -> list[dict]:
    """画面の一覧（未登録も含む）。latest は StopWatch 用（古い画面の互換）、boards は機種ごと（対応しない機種は出さない）。
    builtin・checked_at・latest_release・error・sd_root・sd_last は登録簿の画面（エキスパート）用。"""
    sync()
    try:
        entries = registry.read() or {}
    except (OSError, ValueError):
        entries = {}
    out = []
    for i, s in list(APPS.items()):
        boards = {b: firmware.info(i, b) for b in firmware.BOARDS if b in s["boards"] or firmware.info(i, b)}
        elves = ({b: m for b in firmware.BOARDS if (m := elf_assets.info(i, b, s["repo"]))} if s["device"] else {})
        st = _status.get(i, {})
        out.append({"id": i, "name": s["name"], "repo": s["repo"], "importable": bool(s["repo"]), "device": s["device"],
                    "latest": firmware.info(i), "boards": boards, "elf_boards": elves, "builtin": bool(entries.get(i, {}).get("builtin")),
                    "removable": bool(s["repo"]), "sd_root": sd_root(i) if s["device"] else "", "sd_last": sd_last(i),
                    "checked_at": st.get("checked_at", ""), "latest_release": st.get("version", ""), "error": st.get("error", "")})
    return out


def _manifest(assets: dict, repo: str, app_id: str | None, *, identity: dict | None = None) -> dict | None:
    if MANIFEST not in assets:
        return None
    raw = _get(_asset_url(assets[MANIFEST], repo), egress.GITHUB_DOWNLOAD, 100_000)
    if identity is not None:
        identity["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="manifest.json を読めません") from exc
    if not isinstance(manifest, dict) or (app_id is not None and manifest.get("id") != app_id):
        raise HTTPException(status_code=422, detail="manifest の id が違います（このアプリの Release ではありません）")
    if manifest.get("boards") is not None and not isinstance(manifest["boards"], dict):
        raise HTTPException(status_code=422, detail="manifest の boards が不正です")
    return manifest


def _look_ok(key: str, value) -> bool:
    if key == "color":
        return isinstance(value, str) and bool(_COLOR.match(value))
    if key == "icon":
        if not (isinstance(value, str) and len(value) == 2732):
            return False
        try:
            return len(base64.b64decode(value, validate=True)) == ICON_BYTES
        except (binascii.Error, ValueError):
            return False
    if key == "stack":
        return type(value) is int and STACK_MIN <= value <= STACK_MAX and value % 1024 == 0
    if key == "save":   # M5BootLoader docs/savesync.md（app.json と同じ形）
        if not isinstance(value, dict) or set(value) - {"sync", "exclude"} or type(value.get("sync")) is not bool:
            return False
        ex = value.get("exclude", [])
        return (isinstance(ex, list) and len(ex) <= 32 and len(set(ex)) == len(ex)
                and all(isinstance(k, str) and _NVS_KEY.match(k) for k in ex))
    return False


def _look(app_id: str, *sources: dict | None) -> dict:
    """manifest の icon・color（ホームの絵。docs/app-guide.md 5.1）と stack・save（M5OS の起動のスタックとセーブの同期。
    app.json と同じ形）を、形を確かめて返す。sources は優先順（機種ごとの段 → 上の段）。形が違う値は捨てて警告だけ（取り込みは止めない）。"""
    out: dict = {}
    for key in LOOK_KEYS:
        for src in sources:
            if not isinstance(src, dict) or src.get(key) is None:
                continue
            value = src[key]
            if _look_ok(key, value):
                out[key] = ({"sync": value["sync"], "exclude": list(value.get("exclude", []))} if key == "save" else value)
                break
            log.warning("時計のアプリの manifest の %s の形が違うので捨てました: %s", key, app_id)
    return out


def _named(entry: dict) -> str:
    named = str(entry.get("file") or entry.get("bin") or "")
    if named and not _NAME.match(named):
        raise HTTPException(status_code=422, detail="manifest の bin の名前が不正です")
    return named


_ZIP_NAME = re.compile(r"^[A-Za-z0-9._-]{1,80}\.zip$")


def _int(value, name: str, lo: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < lo:
        raise HTTPException(status_code=422, detail=f"manifest の data.{name} が不正です")
    return value


def _data_spec(manifest: dict | None, assets: dict) -> dict | None:
    """manifest の `data`（素材の包み）を形を確かめて返す。無ければ None（従来どおり bin だけ）。"""
    raw = manifest.get("data") if manifest else None
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="manifest の data が不正です")
    name = str(raw.get("file") or "")
    if not _ZIP_NAME.match(name):
        raise HTTPException(status_code=422, detail="manifest の data.file の名前が不正です")
    if name not in assets:
        raise HTTPException(status_code=422, detail=f"Release に {name} がありません（manifest が名指ししています）")
    sha = str(raw.get("sha256") or "").lower()
    if not _SHA.match(sha):
        raise HTTPException(status_code=422, detail="manifest の data.sha256 が不正です")
    digest = str(assets[name].get("digest") or "")
    if digest.startswith("sha256:") and digest[7:].lower() != sha:
        raise HTTPException(status_code=422, detail="素材の sha256 が Release の digest と食い違っています")
    prefix = str(raw.get("root") or "")
    parts = prefix.split("/")
    if not prefix.endswith("/") or any(p in ("", ".", "..") for p in parts[:-1]) or "\\" in prefix or prefix.startswith("/"):
        raise HTTPException(status_code=422, detail="manifest の data.root が不正です")
    size = _int(raw.get("size"), "size", 1)
    if size > appdata.MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="素材の包みが大きすぎます")
    crc = raw.get("catalogCrc")
    if crc is not None:
        crc = _int(crc, "catalogCrc")
        if crc > 0xFFFFFFFF:
            raise HTTPException(status_code=422, detail="manifest の data.catalogCrc が不正です")
    return {"file": name, "asset": assets[name], "size": size, "sha256": sha, "root": prefix, "catalogCrc": crc,
            "files": _int(raw.get("files"), "files", 1), "bytes": _int(raw.get("bytes"), "bytes")}


def _elf_release_plans(manifest: dict | None, assets: dict, repo: str, app_id: str,
                       release: dict, version: str) -> dict:
    elf_plans = elf_assets.plans(manifest, assets, app_id)
    if elf_plans:
        # Bind the asset to this release, not just some path in its repository.
        tag = str(release.get("tag_name") or "")
        tag_version = _TAG_VERSION.search(tag)
        if not tag_version or tag_version.group(1) != version:
            raise HTTPException(status_code=422, detail="M5OS ELF の manifest と Release の版が違います")
        for plan in elf_plans.values():
            expected_url = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{plan['file']}"
            if _asset_url(plan["asset"], repo) != expected_url:
                raise HTTPException(status_code=422, detail="M5OS ELF がこの正式 Release の資産ではありません")
    return elf_plans


def _receipt_path(app_id: str) -> Path:
    return registry.path().parent / "app-release-receipts" / f"{registry.check_id(app_id)}.json"


def _read_receipt(path: Path) -> dict:
    try:
        with path.open("rb") as fp:
            value = json.loads(fp.read(512))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _data_index_sha(app_id: str) -> str | None:
    # Use the installed canonical file index, which is regenerated by staged swaps
    # and admin data imports. Do not rehash potentially gigabytes every poll.
    try:
        return hashlib.sha256(appdata.get_index(app_id).encode("utf-8")).hexdigest()
    except (HTTPException, OSError):
        return None


def _save_receipt(path: Path, identity: dict) -> None:
    # A single small record per app; a failed import never marks a release complete.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".receipt-", dir=path.parent) as scratch:
            tmp = Path(scratch) / "receipt.json"
            tmp.write_text(json.dumps(identity), encoding="ascii")
            tmp.replace(path)
    except OSError:
        log.warning("時計のアプリの取り込み記録を保存できません: %s", path.stem)


def import_admin_data(app_id: str, body: bytes) -> dict:
    """Serialize explicit material replacements against Release imports."""
    with _import_lock:
        return appdata.import_zip(app_id, body)


def _installed_bin_receipts(app_id: str) -> dict[str, dict]:
    """Compare installed sidecars without trusting the availability or size of the binary."""
    installed: dict[str, dict] = {}
    for board in firmware.BOARDS:
        binary = firmware.path(app_id, board)
        try:
            with binary.with_suffix(".json").open("rb") as fp:
                meta = json.loads(fp.read(16_384))
        except FileNotFoundError:
            if not binary.exists():
                continue
            meta = None
        except (OSError, ValueError):
            meta = None
        old = meta.get("version") if isinstance(meta, dict) else None
        if (not isinstance(old, str) or not _TAG_VERSION.fullmatch(old)
                or meta.get("kind") != app_id or meta.get("board") != board
                or not _SHA.fullmatch(str(meta.get("sha256") or ""))):
            raise HTTPException(status_code=409, detail="導入済み素材を保持しました。現在の機器版を確認できません")
        installed[board] = meta
    return installed


def _retain_legacy_data(installed: dict[str, dict], version: str) -> bool:
    versions = [firmware.version_tuple(m["version"]) for m in installed.values()]
    if not installed:  # no previously installed BIN: ordinary first import
        return False
    if not _TAG_VERSION.fullmatch(version) or max(versions) > firmware.version_tuple(version):
        raise HTTPException(status_code=409, detail="導入済み素材を保持しました。公開版が確定しないか現在より古い版です")
    return max(versions) == firmware.version_tuple(version)


def _verified_bin(app_id: str, board: str, version: str, sha: str) -> dict | None:
    try:
        meta = firmware.info(app_id, board)
        if not meta or meta.get("sha256") != sha or meta.get("version") != version:
            return None
        size = meta.get("size")
        if type(size) is not int or not 0 < size <= firmware.MAX_BYTES:
            return None
        with firmware.path(app_id, board).open("rb") as fp:
            payload = fp.read(size + 1)
        return meta if len(payload) == size and hashlib.sha256(payload).hexdigest() == sha else None
    except OSError:
        return None


def import_latest(app_id: str, progress: Callable[[str], None] | None = None, report: dict | None = None, *,
                  on_import: Callable[[str], None] | None = None) -> dict[str, dict]:
    with _import_lock:
        return _import_latest(app_id, progress, report, on_import=on_import)


def _import_latest(app_id: str, progress: Callable[[str], None] | None, report: dict | None, *,
                   on_import: Callable[[str], None] | None) -> dict[str, dict]:
    """最新の Release から、表の機種ごとの bin を取り込む。返すのは 機種 → 登録した版。

    manifest の形は 2 つとも読む:
      古い形 `{"id","version","size","sha256"[,"file"]}` … 上の段は StopWatch 用。
      新しい形 上に加えて `"boards": {"cores3": {"file","sha256","size"}, ...}` … 機種ごと（その機種では上の段より優先）。
    manifest に `data`（素材の包み）があれば本体と素材を対で入れる（モジュールの説明）。progress("data") は素材を取る段の前に呼ぶ。
    report があれば report["data"] に {fetched, files, bytes, catalogCrc} を入れる（監査用）。
    機種ごとに Release の digest と manifest の sha256 の両方（あるもの）と照合し、全部が合ったときだけ全部を登録する。
    既定の名前の資産が無い機種は飛ばす（その機種には配らない）。manifest が名指しした資産が無ければ取り込まない。"""
    sync()
    spec = APPS.get(app_id)
    if spec is None or not spec["repo"]:
        raise HTTPException(status_code=422, detail="取り込めないアプリです（登録した repo にありません）")
    repo = spec["repo"]
    try:
        release = json.loads(_get(f"https://api.github.com/repos/{repo}/releases/latest", egress.GITHUB_API, 2_000_000))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Release の応答を読めません") from exc
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        raise HTTPException(status_code=422, detail="正式な Release がありません")
    assets = {a.get("name"): a for a in release.get("assets") or [] if isinstance(a, dict)}
    version = ""
    m = _TAG_VERSION.search(str(release.get("tag_name") or ""))
    if m:
        version = m.group(1)
    identity = {"repo": repo, "id": release.get("id"), "tag": release.get("tag_name")}
    manifest = _manifest(assets, repo, app_id, identity=identity)
    if manifest and manifest.get("version"):
        version = str(manifest["version"])
    elf_plans = _elf_release_plans(manifest, assets, repo, app_id, release, version)
    elf_assets.check_version(app_id, repo, version, elf_plans)
    data_spec = _data_spec(manifest, assets)
    if elf_plans and data_spec:
        raise HTTPException(status_code=422, detail="M5OS ELF は内蔵素材のある単体の配信に限ります")
    # 配るのはランチャー用の bin。単体用（firmware.bin）は manifest が無い古い Release の StopWatch だけ。
    plans: list[tuple[str, dict, dict[str, str], dict[str, str]]] = []     # (機種, 資産, 出どころ → sha256, ホームの絵と色)
    for board, default in spec["boards"].items():
        names = [default]
        expected: dict[str, str] = {}
        entry = (manifest.get("boards") or {}).get(board) if manifest else None
        named = ""
        if isinstance(entry, dict):
            named = _named(entry)
            if entry.get("sha256"):
                expected["manifest"] = str(entry["sha256"]).lower()
        elif manifest and board == firmware.BOARD:
            named = _named(manifest)
            if manifest.get("sha256"):
                expected["manifest"] = str(manifest["sha256"]).lower()
        elif manifest is None and board == firmware.BOARD:
            names.append(ASSET)
        if named:
            names.insert(0, named)
        asset = next((assets[n] for n in names if n in assets), None)
        if asset is None:
            if named:
                raise HTTPException(status_code=422, detail=f"Release に {named} がありません（manifest が名指ししています）")
            continue
        digest = str(asset.get("digest") or "")
        if digest.startswith("sha256:"):
            expected["Release の digest"] = digest[7:].lower()
        if not expected:
            raise HTTPException(status_code=422, detail=f"照合に使う sha256（digest か manifest）がありません: {asset.get('name')}")
        if any(not _SHA.match(v) for v in expected.values()) or len(set(expected.values())) != 1:
            raise HTTPException(status_code=422, detail=f"Release の sha256 が食い違っています: {asset.get('name')}")
        plans.append((board, asset, expected, _look(app_id, entry if isinstance(entry, dict) else None, manifest)))
    if not plans and not elf_plans:
        want = "・".join(spec["boards"].values())
        raise HTTPException(status_code=422, detail=f"Release に {want} がありません")
    identity.update({
        "bins": {b: next(iter(h.values())) for b, _, h, _ in plans},
        "elf": {b: p["sha256"] for b, p in elf_plans.items()},
        "data": data_spec["sha256"] if data_spec else None,
        "asset_urls": [_asset_url(a, repo) for a in
                       [*(a for _, a, _, _ in plans), *(p["asset"] for p in elf_plans.values()),
                        *([data_spec["asset"]] if data_spec else [])]],
    })
    receipt = {"sha256": hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()}
    receipt_path = _receipt_path(app_id)
    if data_spec:
        receipt["data_index_sha256"] = _data_index_sha(app_id)
    if report is not None:
        report["version"] = version
    previous = _read_receipt(receipt_path)
    index_sha = receipt.get("data_index_sha256")
    if data_spec and not index_sha and appdata.root(app_id).exists():
        raise HTTPException(status_code=409, detail="導入済み素材の目録を確認できないため上書きしません")
    same_release = previous.get("sha256") == receipt["sha256"]
    retain_data = False
    exact_pair = False
    if data_spec and index_sha:
        installed = {} if same_release else _installed_bin_receipts(app_id)
        retain_data = same_release or _retain_legacy_data(installed, version)
        exact_pair = (previous.get("paired_zip_sha256") == data_spec["sha256"]
                      and previous.get("paired_index_sha256") == index_sha)
        if exact_pair:
            receipt.update(paired_zip_sha256=data_spec["sha256"], paired_index_sha256=index_sha)
        if retain_data and not same_release:
            unproved_new_bin = any(
                installed[b]["sha256"] != sha if b in installed else not exact_pair
                for b, sha in identity["bins"].items()
            )
            changed_zip = bool(previous.get("declared_zip_sha256")
                               and previous["declared_zip_sha256"] != data_spec["sha256"])
            if unproved_new_bin or changed_zip:
                raise HTTPException(status_code=409, detail="同じ版の本体または素材が変わりました。配布元で版番号を上げてください")
    # The material tree is shared. A new manifest cannot omit a published
    # board unless the incoming ZIP is proven identical to the installed tree.
    if data_spec and any(
        board not in identity["bins"] and any(path.exists() for path in (
            firmware.path(app_id, board), firmware.path(app_id, board).with_suffix(".json")
        ))
        for board in firmware.BOARDS
    ):
        if not exact_pair and not (same_release and retain_data):
            raise HTTPException(status_code=409, detail="配布済みの別機種が対象外で、現在の素材と一致することを確認できません")
        retain_data = True
    if data_spec:
        receipt["declared_zip_sha256"] = data_spec["sha256"]
    installed_data = not data_spec or retain_data
    if (same_release or retain_data) and installed_data:
        bins = {b: _verified_bin(app_id, b, version, sha) for b, sha in identity["bins"].items()}
        elves = {b: (loaded[0] if (loaded := elf_assets.load(app_id, b, repo, sha)) else None)
                 for b, sha in identity["elf"].items()}
        if (all(bins.values())
            and all(m and m.get("version") == version and m.get("sha256") == identity["elf"][b] for b, m in elves.items())):
            if previous != receipt:
                _save_receipt(receipt_path, receipt)
            if report is not None:
                report.update(unchanged=True, elf=elves)
            return bins
    if on_import is not None:
        on_import(version)
    notes = str(release.get("name") or release.get("tag_name") or "")
    # Validate every ELF before touching legacy firmware or companion material.
    checked_elf = {}
    for board, plan in elf_plans.items():
        data = _get(_asset_url(plan["asset"], repo), egress.GITHUB_DOWNLOAD, plan["size"])
        elf_assets.validate(app_id, board, data, plan)
        checked_elf[board] = (data, _look(app_id, manifest))
    got: list[tuple[str, bytes, dict]] = []
    for board, asset, expected, look in plans:
        data = _get(_asset_url(asset, repo), egress.GITHUB_DOWNLOAD, firmware.MAX_BYTES)
        if hashlib.sha256(data).hexdigest() != next(iter(expected.values())):
            raise HTTPException(status_code=422, detail=f"sha256 が一致しません（{BOARD_NAMES.get(board, board)}）。登録しません")
        firmware.check(version, data, app_id, board)
        got.append((board, data, look))
    if data_spec is None or retain_data:
        bins = {board: firmware.publish(version, data, app_id, notes=notes, board=board, look=look) for board, data, look in got}
    else:
        data_report = report if report is not None else {}
        bins = _import_paired(app_id, repo, version, notes, got, data_spec, progress, data_report)
        if data_report["data"]["fetched"] and (installed_index := _data_index_sha(app_id)):
            receipt.update(paired_zip_sha256=data_spec["sha256"], paired_index_sha256=installed_index)
    elves = elf_assets.publish(app_id, repo, version, notes, checked_elf)
    if data_spec:
        receipt["data_index_sha256"] = _data_index_sha(app_id)
    if not data_spec or receipt["data_index_sha256"] is not None:
        _save_receipt(receipt_path, receipt)
    if report is not None and elves:
        report["elf"] = elves
    return bins


def _snapshot_bins(app_id: str, boards: list[str]) -> list[tuple[Path, bytes | None, Path, str | None]]:
    """公開の前の bin と記録（無ければ None）。途中の機種で公開が失敗したとき _restore_bins で戻す。"""
    out = []
    for board in boards:
        bin_path = firmware.path(app_id, board)
        meta_path = bin_path.with_suffix(".json")
        out.append((bin_path, bin_path.read_bytes() if bin_path.exists() else None,
                    meta_path, meta_path.read_text(encoding="utf-8") if meta_path.exists() else None))
    return out


def _restore_bins(saved: list[tuple[Path, bytes | None, Path, str | None]]) -> None:
    for bin_path, data, meta_path, meta in saved:
        try:
            if data is None:
                bin_path.unlink(missing_ok=True)
            else:
                tmp = bin_path.with_name(bin_path.name + ".tmp")
                tmp.write_bytes(data)
                tmp.replace(bin_path)
            if meta is None:
                meta_path.unlink(missing_ok=True)
            else:
                meta_path.write_text(meta, encoding="utf-8")
        except OSError:
            log.exception("bin を戻せませんでした: %s", bin_path)


def _import_paired(app_id: str, repo: str, version: str, notes: str, got: list[tuple[str, bytes, dict]], spec: dict,
                   progress: Callable[[str], None] | None, report: dict | None) -> dict[str, dict]:
    """bin を取って照合し終えた後の、素材つきの取り込み。素材がそろい照合に通ってから置き場を入れ替え、bin を公開する。"""
    prefix, crc = spec["root"], spec["catalogCrc"]
    same = appdata.current_matches(app_id, prefix, spec["files"], spec["bytes"], crc)
    info = {"fetched": not same, "files": spec["files"], "bytes": spec["bytes"], "catalogCrc": crc}
    if report is not None:
        report["data"] = info
    if same:     # 例: manifest だけが差し替わった Release で、素材を取り直さない
        return {board: firmware.publish(version, data, app_id, notes=notes, board=board, look=look) for board, data, look in got}
    if progress:
        progress("data")
    parent = appdata.root(app_id).parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".data-new-zip-", dir=parent))
    stage: Path | None = None
    old: Path | None = None
    try:
        zpath = tmp_dir / "data.zip"
        _get_file(_asset_url(spec["asset"], repo), egress.GITHUB_DOWNLOAD, appdata.MAX_ZIP_BYTES, zpath)
        if zpath.stat().st_size != spec["size"] or appdata.sha256_file(zpath) != spec["sha256"]:
            raise HTTPException(status_code=422, detail="素材の大きさか sha256 が一致しません。登録しません")
        stage = appdata.stage_zip_file(app_id, zpath, prefix, spec["files"], spec["bytes"], crc)
        zpath.unlink(missing_ok=True)
        saved = _snapshot_bins(app_id, [board for board, _, _ in got])
        old = appdata.swap_in(app_id, stage)
        stage = None
        try:
            out = {board: firmware.publish(version, data, app_id, notes=notes, board=board, look=look) for board, data, look in got}
        except BaseException:
            _restore_bins(saved)               # 先に公開できた機種の bin も戻す（素材と bin の組を崩さない）
            appdata.rollback(app_id, old)      # bin の公開に失敗したら、置き場を古い物へ戻す
            raise
        appdata.finish(old)
        return out
    finally:
        appdata.discard(stage)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def note(app_id: str, version: str = "", error: str = "") -> None:
    """最後に GitHub を見た結果（画面の「最後に確かめた時刻・失敗の理由」）。メモリだけ（再起動で消える）。"""
    prev = _status.get(app_id, {})
    _status[app_id] = {"checked_at": registry.now(), "version": version or prev.get("version", ""), "error": error[:200]}


def refresh(board: str, audit: Callable[[str, str, dict], None] | None = None,
            progress: Callable[[str, str, str], None] | None = None, *, m5os: bool = False) -> list[str]:
    """その機種へ配るアプリのうち、間隔の過ぎたものの最新 Release を見て、取り込み済みの同じ資産なら再取得しない。返すのは取り込んだ id。
    失敗は記録して飛ばす（目録はそのまま返す）。progress(段階, id, 版) は「確認中」「取り込み中」を伝える（機器へ「更新中」を返すため）。"""
    sync()
    done: list[str] = []
    now = time.monotonic()
    for app_id, spec in list(APPS.items()):
        if not spec["repo"] or (not m5os and board not in spec["boards"]):
            continue
        if now - _checked.get(app_id, -1e9) < REFRESH_SECONDS:
            continue
        _checked[app_id] = now
        try:
            if progress:
                progress("checking", app_id, "")
            rep: dict = {}
            def importing(version: str) -> None:
                if progress:
                    progress("importing", app_id, version)

            boards = import_latest(app_id, (lambda ph: progress(ph, app_id, rep["version"])) if progress else None,
                                   rep, on_import=importing)
            version = rep.get("version", "")
            note(app_id, version)
            if rep.get("unchanged"):
                continue
            done.append(app_id)
            if audit:
                audit(app_id, "companion.app.auto_import",
                      {"version": version, "boards": {b: m["sha256"] for b, m in boards.items()}, "trigger": board,
                       **({"data": rep["data"]} if rep.get("data") else {}),
                       **({"elf": {b: m["sha256"] for b, m in rep["elf"].items()}} if rep.get("elf") else {})})
        except Exception as exc:     # 外の失敗で目録を止めない
            detail = str(getattr(exc, "detail", "") or type(exc).__name__)[:200]
            log.warning("時計のアプリの自動取り込みに失敗: %s %s", app_id, detail)
            note(app_id, error=detail)
            if audit:
                audit(app_id, "companion.app.auto_import_failed", {"reason": detail})
    return done


def check_all(audit: Callable[[str, str, dict], None] | None = None) -> list[dict]:
    """登録済みの全アプリの最新 Release を今すぐ確かめ、どれかの機種の版が違えば取り込む（管理者の「今すぐ確かめる」）。
    返すのは アプリごとの {id, version, imported, error}。1 つの失敗で他を止めない。"""
    sync()
    out: list[dict] = []
    for app_id, spec in list(APPS.items()):
        if not spec["repo"] or not (spec["boards"] or spec.get("elf_boards")):
            continue
        item: dict = {"id": app_id, "version": "", "imported": False, "error": ""}
        out.append(item)
        _checked[app_id] = time.monotonic()
        try:
            rep: dict = {}
            boards = import_latest(app_id, None, rep)
            version = rep["version"]
            item["version"] = version
            note(app_id, version)
            if rep.get("unchanged"):
                continue
            item["imported"] = True
            if audit:
                audit(app_id, "companion.app.auto_import",
                      {"version": version, "boards": {b: m["sha256"] for b, m in boards.items()}, "trigger": "check_now",
                       **({"data": rep["data"]} if rep.get("data") else {}),
                       **({"elf": {b: m["sha256"] for b, m in rep["elf"].items()}} if rep.get("elf") else {})})
        except Exception as exc:
            detail = str(getattr(exc, "detail", "") or type(exc).__name__)[:200]
            item["error"] = detail
            note(app_id, error=detail)
            if audit:
                audit(app_id, "companion.app.auto_import_failed", {"reason": detail, "trigger": "check_now"})
    return out


def update_status() -> dict:
    """目録の返事へ足す「更新中」の知らせ。裏の仕事が動いていて、1 アプリの段階が UPDATE_MAX_SECONDS 以内なら
    {"updating": True, "retry_after": 秒[, "update": {"id", "version"}]}（update は取り込みの段階だけ）、でなければ {"updating": False}。
    状態を読むだけで、仕事は起こさない。"""
    with _state_lock:
        job = _job
        if job is None or not job["thread"].is_alive() or time.monotonic() - job["phase_started"] > UPDATE_MAX_SECONDS:
            return {"updating": False}
        out: dict = {"updating": True, "retry_after": RETRY_AFTER}
        if job["phase"] in ("importing", "data"):
            out["update"] = {"id": job["app"], "version": job["version"]}
        return out


def refresh_on_query(board: str, audit: Callable[[str, str, dict], None] | None = None, *, m5os: bool = False) -> dict:
    """機器の目録の問い合わせから呼ぶ。裏の仕事は同時に 1 本だけ。新しく起こしたときだけ WAIT_SECONDS 待つ（済めば新しい目録を返せる）。
    仕事が動いている間の問い合わせは何も起こさず待たず、状態（update_status）だけ返す＝問い合わせ直しが確認の間隔の判定を壊さない。
    固まった仕事（ABANDON_SECONDS 超）は見捨てて新しく起こす（古い仕事の報告は世代が違うので無視）。"""
    global _job, _gen
    if not AUTO_REFRESH or board not in firmware.BOARDS:
        return {"updating": False}
    with _state_lock:
        job = _job
        if job is not None and job["thread"].is_alive() and time.monotonic() - job["started"] <= ABANDON_SECONDS:
            job = None
            started = False
        else:
            _gen += 1
            gen = _gen

            def progress(phase: str, app_id: str, version: str) -> None:
                with _state_lock:
                    if _job is not None and _job["gen"] == gen:
                        _job.update(phase=phase, app=app_id, version=version, phase_started=time.monotonic())

            def run() -> None:
                global _job
                try:
                    if m5os:
                        refresh(board, audit, progress, m5os=True)
                    else:
                        refresh(board, audit, progress)
                finally:
                    with _state_lock:
                        if _job is not None and _job["gen"] == gen:
                            _job = None

            now = time.monotonic()
            worker = threading.Thread(target=run, name="companion-app-refresh", daemon=True)
            job = _job = {"gen": gen, "thread": worker, "started": now, "phase": "checking", "app": "", "version": "", "phase_started": now}
            worker.start()   # 鍵の中で起こす（起こす前の隙に別の問い合わせが「止まっている」と見て 2 本目を起こさないように）
            started = True
    if started:
        job["thread"].join(WAIT_SECONDS)
    return update_status()


def inspect(text: str) -> dict:
    """GitHub の URL から、最新の Release の manifest.json を読んで登録できるかを確かめる（登録簿は変えない）。
    返すのは登録に使う値（repo・id・name・boards・sd_root・sd_last・version・data）。登録できない理由は problems に入れる
    （URL・manifest の形の不正は 422、id・repo の重複は problems だけ）。取りに行くのは api.github.com の Release と manifest.json だけ。"""
    sync()
    repo = registry.parse_repo(text)
    try:
        release = json.loads(_get(f"https://api.github.com/repos/{repo}/releases/latest", egress.GITHUB_API, 2_000_000))
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Release の応答を読めません") from exc
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        raise HTTPException(status_code=422, detail="正式な Release がありません")
    m = re.match(r"^https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/releases/", str(release.get("html_url") or ""))
    if m and m.group(1).lower() == repo.lower():
        repo = registry.check_repo(m.group(1))            # GitHub が返す正しい大文字小文字（資産の URL の検査はこれと突き合わせる）
    assets = {a.get("name"): a for a in release.get("assets") or [] if isinstance(a, dict)}
    manifest = _manifest(assets, repo, None)
    if manifest is None:
        raise HTTPException(status_code=422, detail="最新の Release に manifest.json がありません（アプリの作り方の docs/app-guide.md を参照）")
    app_id = registry.check_id(manifest.get("id"))
    version = str(manifest.get("version") or "")
    if not version:
        t = _TAG_VERSION.search(str(release.get("tag_name") or ""))
        version = t.group(1) if t else ""
    elves = _elf_release_plans(manifest, assets, repo, app_id, release, version)
    boards = registry.check_boards(manifest, app_id, allow_empty=bool(elves))
    for board, name in boards.items():
        if name not in assets:
            raise HTTPException(status_code=422, detail=f"Release に {name} がありません（{BOARD_NAMES.get(board, board)}）")
    data = manifest.get("data") if isinstance(manifest.get("data"), dict) else {}
    spec = _data_spec(manifest, assets)
    if elves and spec:
        raise HTTPException(status_code=422, detail="M5OS ELF は内蔵素材のある単体の配信に限ります")
    sroot = registry.check_sd_root(data.get("sd_root", manifest.get("sd_root")), app_id)
    slast = registry.check_sd_last(data.get("sd_last", manifest.get("sd_last")))
    problems: list[str] = []
    try:
        registry.check_free(app_id, repo, {i: {"repo": s["repo"], "stem": s.get("stem")} for i, s in APPS.items() if s["repo"]})
    except HTTPException as exc:
        problems.append(str(exc.detail))
    return {"repo": repo, "id": app_id, "name": registry.check_name(manifest.get("name"), repo.split("/")[1]), "version": version,
            "boards": boards, "elf_boards": list(elves), "sd_root": sroot or f"/apps/{app_id}/data", "sd_root_custom": sroot, "sd_last": slast,
            "data": {"root": spec["root"], "files": spec["files"], "bytes": spec["bytes"]} if spec else None,
            "problems": problems, "ok": not problems}


def register(text: str, user: str) -> dict:
    """URL から確かめ直して登録簿へ足す（最初の取り込みは呼び出し側）。重複・衝突は 409。返すのは inspect の結果。"""
    info = inspect(text)
    if info["problems"]:
        raise HTTPException(status_code=409, detail=info["problems"][0])
    with _reg_lock:
        entries = registry.read() or {}
        registry.check_free(info["id"], info["repo"], entries)
        entry = {"name": info["name"], "repo": info["repo"], "boards": info["boards"], "added_at": registry.now(), "added_by": user}
        if info["elf_boards"]:
            entry["elf_boards"] = info["elf_boards"]
        if info["sd_root_custom"]:
            entry["sd_root"] = info["sd_root_custom"]
        if info["sd_last"]:
            entry["sd_last"] = info["sd_last"]
        entries[info["id"]] = entry
        registry.write(entries)
        sync(force=True)
    return info


def unregister(app_id: str, purge: bool = False) -> dict:
    """目録から外す。purge なら置き場の bin・素材も消す（既定は残す＝登録し直せばそのまま使える）。launcher は外せない。"""
    sync()
    spec = APPS.get(app_id)
    if spec is None or not spec["repo"]:
        raise HTTPException(status_code=404, detail="登録されていないアプリです")
    registry.check_id(app_id)
    removed: list[str] = []
    with _import_lock, _reg_lock:
        entries = registry.read() or {}
        if app_id not in entries:
            raise HTTPException(status_code=404, detail="登録されていないアプリです")
        if purge:
            for board in firmware.BOARDS:
                for suffix in (".bin", ".json"):
                    f = firmware.root() / f"{firmware.stem(app_id, board)}{suffix}"
                    if f.is_file():
                        f.unlink()
                        removed.append(f.name)
            if elf_assets.purge(app_id):
                removed.append(f"elf/{app_id}")
            folder = appdata.root(app_id).parent
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
                removed.append(f"apps/{app_id}")
        entries.pop(app_id)
        registry.write(entries)
        try:
            _receipt_path(app_id).unlink(missing_ok=True)
        except OSError:
            log.warning("時計のアプリの取り込み記録を削除できません: %s", app_id)
        sync(force=True)
    _status.pop(app_id, None)
    _checked.pop(app_id, None)
    return {"id": app_id, "purged": removed}


def _asset_url(asset: dict, repo: str) -> str:
    url = str(asset.get("browser_download_url") or "")
    if not url.startswith(f"https://github.com/{repo}/releases/download/"):
        raise HTTPException(status_code=422, detail="資産の取得先が repo の Release ではありません")
    return url
