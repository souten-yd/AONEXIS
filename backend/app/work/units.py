"""配る仕事の形と確かめ（貸す側・頼む側・この機械での実行が同じ物を使う。約束は docs/distributed-work.md の 2 節）。"""
from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

UNITS_MAX = 2_000                 # 1 回に頼める仕事の数
COMMAND_MAX = 100_000             # ファイルの名前を並べる試験でも収まる長さ
_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_ENV_REFUSED = re.compile(r"(LD_|DYLD_|PYTHON|GIT_|CONTROL_DECK_|AONEXIS_).*|PATH|HOME|NODE_OPTIONS|BASH_ENV|ENV|SHELL|IFS|TMPDIR")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _inside(value: str) -> str:
    """作業場所の中の相対の道。絶対の道・外へ出る道・.git の中は断る。"""
    path = posixpath.normpath(value.strip() or ".")
    if path.startswith(("/", "../", "~")) or path == ".." or "\\" in value or _CONTROL.search(value) or ".git" in path.split("/"):
        raise ValueError("作業場所の中の道にしてください")
    return path


def _command(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("コマンドに制御文字は使えません")
    try:
        argv = shlex.split(value)
    except ValueError as exc:
        raise ValueError("コマンドの引用符が閉じていません") from exc
    if not argv:
        raise ValueError("コマンドが空です")
    return value


def _env(value: dict[str, str]) -> dict[str, str]:
    for name, text in value.items():
        if not _ENV.fullmatch(name) or _ENV_REFUSED.fullmatch(name):
            raise ValueError(f"環境変数 {name[:64]} は渡せません")
        if len(text) > 4096 or "\x00" in text:
            raise ValueError(f"環境変数 {name} の値が長すぎます")
    return value


Inside = Annotated[str, Field(max_length=1024), AfterValidator(_inside)]
Command = Annotated[str, Field(min_length=1, max_length=COMMAND_MAX), AfterValidator(_command)]
Env = Annotated[dict[str, str], Field(max_length=64), AfterValidator(_env)]
Network = Literal["none", "packages"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Needs(_Strict):
    os: Literal["", "linux", "mac"] = ""
    tools: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.+-]{0,31}$")]] = Field(default_factory=list, max_length=16)
    cores: float = Field(default=1, gt=0, le=256)
    memory_gb: float = Field(default=1.5, gt=0, le=1024)


class Prepare(_Strict):
    """相手の機械で 1 回だけ作り、使い回す支度。"""
    command: Command
    cwd: Inside = "."
    key: list[Inside] = Field(default_factory=list, max_length=32)
    keep: list[Inside] = Field(min_length=1, max_length=32)
    env: Env = Field(default_factory=dict)
    network: Network = "packages"
    timeout: int = Field(default=900, ge=10, le=3600)


class Unit(_Strict):
    """仕事 1 つ。箱の中で、作業場所の使い捨ての写しに対して動く。"""
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    name: str = Field(min_length=1, max_length=200)
    command: Command
    cwd: Inside = "."
    env: Env = Field(default_factory=dict)
    timeout: int = Field(default=900, ge=1, le=6 * 3600)
    needs: Needs = Field(default_factory=Needs)
    collect: list[Inside] = Field(default_factory=list, max_length=32)
    changes: bool = False
    network: Network = "none"


def titled(names: Sequence[str]) -> str:
    """まとめて頼んだ仕事の題（最初の名前と、残りの数）。"""
    return " ".join(names[0].split())[:80] + (f" ほか {len(names) - 1} 件" if len(names) > 1 else "")


class Result(BaseModel):
    """終わった仕事の答え。failed はコマンドの答え、error は動かせなかった印（code で分ける）。"""
    state: Literal["passed", "failed", "error", "canceled"]
    exit_code: int | None = None
    seconds: float = 0
    tail: str = ""
    code: str = ""
    message: str = ""
    files: list[str] = Field(default_factory=list)      # 仕事の置き場の中の相対の道（log.txt・changes.patch・collect/…）
