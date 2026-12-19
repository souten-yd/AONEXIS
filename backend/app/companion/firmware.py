"""機器のファームウェアの置き場（OTA で配る物）。設計は docs/design-companion-stopwatch.md 7 章。

置き場は `data/companion/firmware/<kind>.bin` と `<kind>.json`（版・sha256・大きさ・登録した時刻）。機種（board）ごとに分け、
StopWatch（既定）は今までの名前のまま、ほかの機種は `<kind>-<board>.bin|json`（例 chaoswatch-cores3）。12 章。Release の資産ではなく data に置く
理由: ビルドはこの PC（PlatformIO）で行い、GitHub を通さず `PUT /companion/firmware` で載せるため。本体の更新で消えない。
受け付けるのは ESP32 のアプリのイメージ（先頭 0xE9）で、4 MiB まで（アプリの領域は 6.5 MB）。登録は管理者だけ・監査つき。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from app.config import data_dir

KIND = "companion"      # 既定（kind 省略）。0.4.x の時計が使っている今の口はこれ
# kind → 置き場のファイル名。初期値で、2026-12-10 から登録簿（apps.sync）が入れ替える。companion は昔の名前（m5-stopwatch）のまま＝すでに登録した版・OTA がそのまま読める。
# launcher は機器へ配る（ランチャー自身の更新。GET /device/launcher・/device/launcher/firmware）。初回の書き込みは USB。
STEMS = {"companion": "m5-stopwatch", "chaoswatch": "chaoswatch", "splashbox": "splashbox", "chaoshead": "chaoshead", "karaage": "karaage", "launcher": "launcher"}
# 機種。stopwatch が既定（board を送らない古いランチャー・コンパニオンの OTA はこれ）。置き場の名前は stopwatch だけ接尾辞なし。
BOARD = "stopwatch"
BOARDS = ("stopwatch", "cores3")
MAX_BYTES = 4 * 1024 * 1024
MIN_BYTES = 64 * 1024
_VERSION = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")


def root() -> Path:
    return data_dir() / "companion" / "firmware"


def stem(kind: str, board: str = BOARD) -> str:
    if kind not in STEMS:
        from app.companion import apps     # 登録簿で足されたアプリ（STEMS は登録から決まる）。まだ読んでいなければここで読む

        apps.sync()
    if kind not in STEMS:
        raise HTTPException(status_code=422, detail=f"知らない kind です: {kind}")
    if board not in BOARDS:
        raise HTTPException(status_code=422, detail=f"知らない機種です: {board}")
    return STEMS[kind] if board == BOARD else f"{STEMS[kind]}-{board}"


def version_tuple(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in version.split("."))
    except ValueError:
        return ()


def info(kind: str = KIND, board: str = BOARD) -> dict | None:
    name = stem(kind, board)
    meta = root() / f"{name}.json"
    binary = root() / f"{name}.bin"
    if not meta.is_file() or not binary.is_file():
        return None
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if binary.stat().st_size != data.get("size"):
        return None
    return data


def path(kind: str = KIND, board: str = BOARD) -> Path:
    return root() / f"{stem(kind, board)}.bin"


def is_newer(latest: str, current: str) -> bool:
    a, b = version_tuple(latest), version_tuple(current)
    return bool(a) and (not b or a > b)


def check(version: str, data: bytes, kind: str = KIND, board: str = BOARD) -> None:
    """登録できるかだけを確かめる（書かない）。複数の機種をまとめて取り込むとき、全部を確かめてから書くため。"""
    stem(kind, board)
    if not _VERSION.match(version):
        raise HTTPException(status_code=422, detail="版は 1.2.3 の形で指定してください")
    if not MIN_BYTES <= len(data) <= MAX_BYTES:
        raise HTTPException(status_code=422, detail="ファームウェアの大きさが範囲外です（64KiB〜4MiB）")
    if data[0] != 0xE9:
        raise HTTPException(status_code=422, detail="ESP32 のアプリのイメージではありません")
    current = info(kind, board)
    if current and version_tuple(version) < version_tuple(str(current.get("version", ""))):
        raise HTTPException(status_code=409, detail=f"いまの版 {current['version']} より古い版は登録できません")


def publish(version: str, data: bytes, kind: str = KIND, notes: str = "", board: str = BOARD, look: dict | None = None) -> dict:
    check(version, data, kind, board)
    name = stem(kind, board)
    folder = root()
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"kind": kind, "board": board, "version": version, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "notes": notes[:300], "published_at": datetime.now(timezone.utc).isoformat()}
    meta.update({k: v for k, v in (look or {}).items() if k in ("icon", "color", "stack", "save")})     # ホームの絵・起動のスタック・セーブの同期（apps.py が形を確かめたものだけ）
    tmp = folder / f"{name}.bin.tmp"
    tmp.write_bytes(data)
    tmp.replace(path(kind, board))
    (folder / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta
