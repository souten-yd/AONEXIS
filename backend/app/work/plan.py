"""プロジェクトの `.controldeck/work.json`（支度と仕事の決まり）を読み、配る仕事に分ける。形は docs/distributed-work.md の「支度」。

約束の形に 2 つ足してある（どちらも省ける）: 支度の `name` と、仕事の `uses`（要る支度の名前。無ければ全部）。
"""
from __future__ import annotations

import json
import re
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from pydantic import Field, ValidationError, model_validator

from app.work.units import COMMAND_MAX, UNITS_MAX, Env, Inside, Needs, Network, Prepare, Unit, _Strict

FILE = Path(".controldeck/work.json")
FILE_MAX = 256 * 1024
FILES = "{files}"
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")]


class PlanError(ValueError):
    """決まりを読めない・その名前の仕事が無い。文は画面に出せる。"""


class Split(_Strict):
    glob: str = Field(min_length=1, max_length=300)              # cwd からの型
    size: int = Field(default=12, ge=1, le=1000)                 # 1 つの仕事に入れるファイルの数


class Supply(Prepare):
    name: Name | None = None

    def bare(self) -> Prepare:
        return Prepare(**self.model_dump(exclude={"name"}))


class Job(_Strict):
    command: str = Field(min_length=1, max_length=8192)
    cwd: Inside = "."
    split: Split | None = None
    uses: list[Name] | None = None
    needs: Needs = Needs()
    env: Env = Field(default_factory=dict)
    timeout: int = Field(default=900, ge=1, le=6 * 3600)
    collect: list[Inside] = Field(default_factory=list, max_length=32)
    changes: bool = False
    network: Network = "none"

    @model_validator(mode="after")
    def filled(self) -> "Job":
        if (self.split is None) != (FILES not in self.command):
            raise ValueError(f"split と、command の中の {FILES} は、両方を書いてください")
        return self


class Plan(_Strict):
    prepare: list[Supply] = Field(default_factory=list, max_length=16)
    jobs: dict[Name, Job] = Field(default_factory=dict, max_length=64)

    @model_validator(mode="after")
    def known(self) -> "Plan":
        names = {one.name for one in self.prepare}
        if missing := [name for job in self.jobs.values() for name in job.uses or [] if name not in names]:
            raise ValueError(f"uses の支度がありません: {missing[0]}")
        return self

    def supplies(self, names: Sequence[str] | None) -> list[Prepare]:
        """名前の支度（None なら全部）。"""
        return [one.bare() for one in self.prepare if names is None or one.name in names]


def load(project: Path) -> Plan:
    """決まりが無ければ、空の Plan。"""
    path = project / FILE
    try:
        if path.stat().st_size > FILE_MAX:
            raise PlanError(f"{FILE} が大きすぎます")
        return Plan.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return Plan()
    except ValidationError as exc:
        first = exc.errors()[0]
        raise PlanError(f"{FILE} の {'.'.join(map(str, first['loc'])) or '全体'}: {first['msg'].removeprefix('Value error, ')}") from exc
    except (OSError, ValueError) as exc:
        raise exc if isinstance(exc, PlanError) else PlanError(f"{FILE} を読めません: {exc}") from exc


def units(project: Path, plan: Plan, names: Sequence[str] = ()) -> tuple[list[Unit], dict[str, list[Prepare]]]:
    """(仕事, 仕事の id → 支度)。names が空なら全部。`backend.3` のように、分けた 1 つだけも選べる。"""
    if not plan.jobs:
        raise PlanError(f"{FILE} に仕事（jobs）がありません")
    made: list[Unit] = []
    supplies: dict[str, list[Prepare]] = {}
    known: set[str] = set()
    for name, job in plan.jobs.items():
        for unit in _split(project, name, job):
            known |= {name, unit.id}
            if not names or name in names or unit.id in names:
                made.append(unit)
                supplies[unit.id] = plan.supplies(job.uses)
    if missing := [name for name in names if name not in known]:
        raise PlanError(f"その名前の仕事はありません: {missing[0]}（{'・'.join(plan.jobs)}）")
    if len(made) > UNITS_MAX:
        raise PlanError(f"仕事が {UNITS_MAX} 個を超えます。split の size を大きくしてください")
    return made, supplies


def _split(project: Path, name: str, job: Job) -> list[Unit]:
    shared = job.model_dump(include={"cwd", "env", "timeout", "collect", "changes", "network"}) | {"needs": job.needs}
    if job.split is None:
        return [Unit(id=name, name=name, command=job.command, **shared)]
    base = (project / job.cwd).resolve()
    if re.search(r"(^|/)\.\.(/|$)|^[/~]", job.split.glob):
        raise PlanError(f"{name} の split.glob は、cwd の中の型にしてください")
    files = sorted(path.relative_to(base).as_posix() for path in base.glob(job.split.glob) if path.is_file())
    if not files:
        raise PlanError(f"{name} の split.glob に合うファイルがありません: {job.split.glob}")
    groups = [files[at:at + job.split.size] for at in range(0, len(files), job.split.size)]
    commands = [job.command.replace(FILES, shlex.join(group)) for group in groups]
    if max(map(len, commands)) > COMMAND_MAX:
        raise PlanError(f"{name} のファイルの名前が長すぎます。split の size を小さくしてください")
    # 名前に全体の数を入れない（ファイルが増えても、前にかかった秒の記録とつながるように）
    return [Unit(id=f"{name}.{n}", name=f"{name}.{n}", command=command, **shared) for n, command in enumerate(commands, 1)]
