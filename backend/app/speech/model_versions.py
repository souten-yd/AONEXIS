"""音声モデルの旧版の保管（ASR の Hugging Face の部品）。

2026-12-19 利用者「旧版も選べるようにして」。更新や新しい世代を入れても古い版を消さず、画面で選べるようにする。
置き場: `<モデルの置き場>/.versions/<作り手__名前@コミット8桁>/`（中身はファイル本体のハードリンクと meta.json）。
ハードリンクなので追加のディスクは要らない（今の置き場のファイルが入れ替わっても、旧版の中身は残る）。
今の版（v1 / model）は移動しない（稼働中のファイルを動かさない）。消すのは利用者が画面から「この版を消す」を押したときだけ。
使っている版は消せない。標準ライブラリだけ（循環を避ける）。"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

_KEY = re.compile(r"[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+@[0-9a-f]{8}")


def _root(directory: Path) -> Path:
    return directory / ".versions"


def key_of(repo: str, revision: str) -> str:
    return f"{repo.replace('/', '__')}@{revision[:8]}"


def _dir(directory: Path, key: str) -> Path:
    if not _KEY.fullmatch(key):
        raise RuntimeError("版の指定が正しくありません")
    return _root(directory) / key


def keep(directory: Path, source: Path, names: list[str], repo: str, revision: str, files: dict) -> None:
    """source（入れ替えで退いた旧版のファイル）をハードリンクで残す。すでにあれば何もしない。"""
    target = _dir(directory, key_of(repo, revision))
    if (target / "meta.json").is_file():
        return
    target.mkdir(parents=True, exist_ok=True)
    for name in files:                      # 退いたファイル（source）か、変わらずに置き場に残っているファイル
        origin = source / name if (source / name).is_file() else directory / name
        if origin.is_file():
            try:
                os.link(origin, target / name)
            except OSError:
                shutil.copy2(origin, target / name)
    meta = {"repo": repo, "revision": revision, "files": {k: list(v) for k, v in files.items()}, "kept_at": time.time()}
    (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def get(directory: Path, key: str) -> dict:
    folder = _dir(directory, key)
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("残してある版が見つかりません") from exc
    if not all((folder / name).is_file() for name in meta.get("files", {})) or not meta.get("files"):
        raise RuntimeError("残してある版のファイルがそろっていません")
    return meta


def swap_in(directory: Path, key: str, names: list[str], undo: Path) -> None:
    """いまのファイルを undo へ退け、残してある版をハードリンクで置く。"""
    folder = _dir(directory, key)
    undo.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (directory / name).exists():
            (directory / name).replace(undo / name)
        try:
            os.link(folder / name, directory / name)
        except OSError:
            shutil.copy2(folder / name, directory / name)


def listing(directory: Path, active: tuple[str, str]) -> list[dict]:
    rows = []
    root = _root(directory)
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
            repo, revision = str(meta["repo"]), str(meta["revision"])
        except (OSError, ValueError, KeyError):
            continue
        rows.append({"key": folder.name, "repo": repo, "revision": revision[:8], "active": (repo, revision) == active,
                     "bytes": sum(int(v[0]) for v in meta.get("files", {}).values()), "kept_at": float(meta.get("kept_at") or 0)})
    return rows


def delete(directory: Path, key: str, active: tuple[str, str]) -> None:
    meta = get(directory, key)
    if (meta["repo"], meta["revision"]) == active:
        raise RuntimeError("いま使っている版は消せません")
    shutil.rmtree(_dir(directory, key))
