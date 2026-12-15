"""時計のアプリの登録簿（どの GitHub repo をランチャーの目録に載せるか）。設計は docs/design-companion-stopwatch.md 12 章。

登録は本番データ（data/companion/registry.json）に JSON で持つ。コードに直書きだった表（apps.APPS）を置き換える
＝新しいアプリを足すのに ControlDeck の PR・Release が要らない（2026-12-10 利用者の依頼）。

守り: 許す持ち主は OWNERS（souten-yd）だけ。URL・repo 名・id・素材の置き場の形をここで厳しく検査する。ここは検査と保存だけで、
外への取得は apps.py（egress の固定ホスト）が行う。
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from app.config import data_dir

log = logging.getLogger(__name__)

OWNERS = ("souten-yd",)            # 登録を許す GitHub の持ち主（ここ 1 か所。小文字）
RESERVED_IDS = ("launcher",)       # ランチャー自身は GitHub から取り込まない特別扱い（id に使えない）
BOARDS = ("stopwatch", "cores3")
_ID = re.compile(r"^[a-z0-9_-]{1,12}$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_URL = re.compile(r"^(?:https://github\.com/)?([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")
_BIN = re.compile(r"^[A-Za-z0-9._-]{1,80}\.bin$")
_SEG = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")
MAX_SD_LAST = 16


def path() -> Path:
    return data_dir() / "companion" / "registry.json"


def parse_repo(text: str) -> str:
    """`souten-yd/<repo>` か `https://github.com/souten-yd/<repo>`（末尾の / と .git は可）だけを受け付け、`souten-yd/<repo>` を返す。"""
    s = str(text or "").strip()
    m = _URL.match(s) if s and len(s) <= 200 else None
    if not m:
        raise HTTPException(status_code=422, detail="GitHub の URL は https://github.com/souten-yd/<repo> の形で指定してください")
    owner, name = m.group(1), m.group(2)
    if owner.lower() not in OWNERS:
        raise HTTPException(status_code=422, detail=f"登録できるのは {OWNERS[0]} の repo だけです")
    if not _REPO.match(name) or set(name) <= {"."} or name.startswith("."):
        raise HTTPException(status_code=422, detail="repo の名前が不正です")
    return f"{OWNERS[0]}/{name}"


def check_repo(repo: str) -> str:
    """登録簿の repo（canonical な大文字小文字つき）の形を確かめる。持ち主が許可の外なら 422。"""
    owner, _, name = str(repo or "").partition("/")
    if owner.lower() not in OWNERS or not _REPO.match(name) or set(name) <= {"."} or name.startswith(".") or "/" in name:
        raise HTTPException(status_code=422, detail="repo が不正です")
    return f"{owner}/{name}"


def check_id(app_id) -> str:
    if not isinstance(app_id, str) or not _ID.match(app_id):
        raise HTTPException(status_code=422, detail="manifest の id は a-z・0-9・_・- の 1〜12 文字にしてください")
    if app_id in RESERVED_IDS:
        raise HTTPException(status_code=422, detail=f"id「{app_id}」は使えません（予約済み）")
    return app_id


def check_name(name, fallback: str) -> str:
    text = " ".join(str(name).split()) if isinstance(name, str) else ""
    text = "".join(c for c in text if c.isprintable())[:40]
    return text or fallback


def check_boards(manifest: dict, app_id: str, *, allow_empty: bool = False) -> dict[str, str]:
    """manifest から 機種 → bin のファイル名 を作る。`boards.<機種>.file`（無ければ `bin`）、上の段の file・bin は StopWatch 用。"""
    out: dict[str, str] = {}
    raw = manifest.get("boards")
    if raw is not None and not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="manifest の boards が不正です")
    for board, entry in (raw or {}).items():
        if board not in BOARDS:
            raise HTTPException(status_code=422, detail=f"manifest の boards に知らない機種があります: {str(board)[:20]}")
        if not isinstance(entry, dict):
            raise HTTPException(status_code=422, detail="manifest の boards の中身が不正です")
        out[board] = _bin(entry.get("file") or entry.get("bin"), f"boards.{board}")
    if "stopwatch" not in out and (manifest.get("file") or manifest.get("bin")):
        out["stopwatch"] = _bin(manifest.get("file") or manifest.get("bin"), "file")
    if not out and not allow_empty:
        raise HTTPException(status_code=422, detail="manifest に機種ごとの bin（boards.<機種>.file）がありません")
    return out


def _bin(value, where: str) -> str:
    if not isinstance(value, str) or not _BIN.match(value):
        raise HTTPException(status_code=422, detail=f"manifest の {where} の bin の名前が不正です")
    return value


def check_sd_root(value, app_id: str) -> str | None:
    """SD の素材の置き場。無ければ None（既定 /apps/<id>/data）。`/` か `/a/b` の形（.. や空の段・バックスラッシュは拒否）。"""
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith("/") or "\\" in value or len(value) > 100:
        raise HTTPException(status_code=422, detail="manifest の sd_root が不正です")
    if value == "/":
        return "/"
    parts = value[1:].split("/")
    if any(p in ("", ".", "..") or not _SEG.match(p) for p in parts):
        raise HTTPException(status_code=422, detail="manifest の sd_root が不正です")
    return value


def check_sd_last(value) -> list[str]:
    """SD へ最後に置くファイルの相対パス（最大 16 件）。"""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_SD_LAST:
        raise HTTPException(status_code=422, detail="manifest の sd_last が不正です")
    out = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > 128 or item.startswith("/") or "\\" in item or "\x00" in item:
            raise HTTPException(status_code=422, detail="manifest の sd_last が不正です")
        if any(p in ("", ".", "..") or not _SEG.match(p) for p in item.split("/")):
            raise HTTPException(status_code=422, detail="manifest の sd_last が不正です")
        out.append(item)
    return out


def stem_of(app_id: str, entry: dict | None = None) -> str:
    return str((entry or {}).get("stem") or app_id)


def check_free(app_id: str, repo: str, apps_: dict[str, dict]) -> None:
    """登録できる id・repo か（重複・置き場のファイル名の衝突）。衝突は 409。"""
    if app_id in apps_:
        raise HTTPException(status_code=409, detail=f"id「{app_id}」はすでに登録されています")
    for other_id, e in apps_.items():
        if str(e.get("repo", "")).lower() == repo.lower():
            raise HTTPException(status_code=409, detail=f"{repo} はすでに「{other_id}」として登録されています")
    stems = {stem_of(i, e) for i, e in apps_.items()} | set(RESERVED_IDS)
    taken = stems | {f"{s}-{b}" for s in stems for b in BOARDS}
    if app_id in taken or any(f"{app_id}-{b}" in stems for b in BOARDS):
        raise HTTPException(status_code=409, detail=f"id「{app_id}」は置き場のファイル名が他のアプリと重なります")


def read() -> dict[str, dict] | None:
    """登録簿の apps。ファイルが無ければ None（初回）。壊れていれば ValueError。"""
    p = path()
    if not p.is_file():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    apps_ = raw.get("apps") if isinstance(raw, dict) else None
    if not isinstance(apps_, dict):
        raise ValueError("registry.json の形が不正です")
    out: dict[str, dict] = {}
    for app_id, e in apps_.items():            # 手で壊れた行は飛ばす（目録全体を止めない）
        try:
            check_id(app_id)
            if not isinstance(e, dict):
                raise ValueError("entry")
            check_repo(e.get("repo"))
            if e.get("stem") is not None and not re.match(r"^[a-z0-9_-]{1,20}$", str(e["stem"])):
                raise ValueError("stem")
            boards = {b: _bin(f, "boards") for b, f in (e.get("boards") or {}).items() if b in BOARDS}
            elf = e.get("elf_boards") or []
            if not isinstance(elf, list) or any(b not in BOARDS for b in elf):
                raise ValueError("elf_boards")
            out[app_id] = {**e, "boards": boards, "sd_root": check_sd_root(e.get("sd_root"), app_id),
                           "sd_last": check_sd_last(e.get("sd_last")), "name": check_name(e.get("name"), app_id)}
        except (HTTPException, ValueError, AttributeError):
            log.warning("時計のアプリの登録簿の行を飛ばしました: %s", str(app_id)[:20])
    return out


def write(apps_: dict[str, dict]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "apps": apps_}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
