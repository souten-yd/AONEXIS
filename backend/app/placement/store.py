"""配り方の設定（data/placement.json）と、前に同じ仕事にかかった秒の記録（data/work-seconds.json）。

設定は仕事の種類ごとに 1 つ。無い種類は自動。`addon:<id>` と `llm` は、それぞれの今の設定が正本なので、ここには持たない（`llm` は「混んだら分けるか」と「選んだ機械が使えないとき」だけを持つ。router.py が渡す）。
"""
from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.config import data_dir
from app.models_mgmt.nodes import LOCAL_ID
from app.security import keystore

KINDS = {"check": "試験・確認のコマンド", "run": "頼まれたコマンド", "team": "Nexarch のチーム"}
SECONDS_KEPT = 2000
SEND = "@send"                     # 作業場所を用意するまでの秒を、仕事と同じ記録に残すときの名前
Past = dict[tuple[str, str], float]          # (仕事の名前, 機械) → 直近の秒

_lock = threading.Lock()


class Setting(BaseModel):
    """種類 1 つの配り方。machines は優先の順（fixed のときだけ効く）。"""
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["auto", "fixed"] = "auto"
    machines: list[str] = Field(default_factory=list, max_length=17)
    spread: Literal["auto", "one", "many"] = "auto"
    wake: bool = True
    # llm だけ: 選んだモデルの機械が使えないとき。here = この機械の既定のモデルで答える（名乗らない外からの API は今までどおり断る）/
    # here_api = 外からの API の名指しも替える / refuse = 断る
    unavailable: Literal["here", "here_api", "refuse"] = "here"

    @field_validator("machines")
    @classmethod
    def once(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def named(self) -> "Setting":
        if self.mode == "fixed" and not self.machines:
            raise ValueError("手で決めるときは、機械を 1 台は選んでください")
        return self


def _path(name: str) -> Path:
    return data_dir() / name


def get(kind: str) -> Setting:
    try:
        return Setting.model_validate(keystore.read_json(_path("placement.json")).get(kind) or {})
    except ValidationError:                # 新しい版が書いた、知らない形
        return Setting()


def put(kind: str, setting: Setting) -> None:
    with _lock:
        raw = keystore.read_json(_path("placement.json"))
        raw[kind] = setting.model_dump()
        keystore.write_json(_path("placement.json"), raw)


def raw(name: str) -> dict:
    """placement.json の、種類ごとの設定でない項目（prefs.py）。"""
    value = keystore.read_json(_path("placement.json")).get(name)
    return dict(value) if isinstance(value, dict) else {}


def put_raw(name: str, value: dict) -> None:
    with _lock:
        held = keystore.read_json(_path("placement.json"))
        keystore.write_json(_path("placement.json"), {**held, name: value})


def local_share() -> float:
    """この機械の cores のうち、配る仕事に使ってよい割合。残りは画面の応答のため。"""
    value = keystore.read_json(_path("placement.json")).get("local_share")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 1 else 0.5


# ---- 前の秒 ----

def _rows() -> list[dict]:
    rows = keystore.read_json(_path("work-seconds.json")).get("rows")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def past(project: str) -> Past:
    return {(str(row.get("name")), str(row.get("machine"))): float(row.get("seconds") or 0) for row in _rows() if row.get("project") == project}


def remember(project: str, seconds: Iterable[tuple[str, str, float]]) -> None:
    """(仕事の名前, 機械, 秒) を残す。同じ組は置き換え、古い物から捨てる。"""
    new = {(name, machine): {"project": project, "name": name, "machine": machine, "seconds": round(value, 2), "at": int(time.time())}
           for name, machine, value in seconds}
    if not new:
        return
    with _lock:
        held = [row for row in _rows() if row.get("project") != project or (row.get("name"), row.get("machine")) not in new]
        keystore.write_json(_path("work-seconds.json"), {"rows": [*held, *new.values()][-SECONDS_KEPT:]})


__all__ = ["KINDS", "LOCAL_ID", "SEND", "Past", "Setting", "get", "local_share", "past", "put", "put_raw", "raw", "remember"]
