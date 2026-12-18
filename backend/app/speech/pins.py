"""音声モデルの「採用した版」の上書き（data/updates/speech-pins.json）。

ASR のモデルは、コードに書いた版（Hugging Face のコミット）・サイズ・SHA-256 で固定している。更新（`speech/updates.py`）は
新しい版を取って検証できたときだけ、ここへ「この版・このファイル表を使う」と書く。コードの固定値は既定として残り、
上書きを消せばいつでも戻る（`workflows/asr.apply_pins` が読み込み時と更新・巻き戻しの直後に反映する）。

形: {部品の id: {"revision": 40桁, "files": {名前: [サイズ, sha256]}, "previous": {"revision", "files", "names"} | なし}}
ここには標準ライブラリと設定の場所だけを持ち、asr や updates を読み込まない（循環を避ける）。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from app.config import data_dir

_REVISION = re.compile(r"[0-9a-f]{40}")
_SHA = re.compile(r"[0-9a-f]{64}")


def path() -> Path:
    return data_dir() / "updates" / "speech-pins.json"


def valid_files(files: object) -> bool:
    return (isinstance(files, dict) and bool(files)
            and all(isinstance(name, str) and "/" not in name and not name.startswith(".")
                    and isinstance(item, (list, tuple)) and len(item) == 2
                    and type(item[0]) is int and item[0] > 0 and isinstance(item[1], str) and _SHA.fullmatch(item[1])
                    for name, item in files.items()))


def valid_entry(entry: object) -> bool:
    return (isinstance(entry, dict) and isinstance(entry.get("revision"), str)
            and bool(_REVISION.fullmatch(entry["revision"])) and valid_files(entry.get("files")))


def load() -> dict[str, dict]:
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in raw.items() if isinstance(raw, dict) and valid_entry(value)} if isinstance(raw, dict) else {}


def save(pins: dict[str, dict]) -> None:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(pins, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, target)
