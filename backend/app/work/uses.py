"""仕事を機械へ配る仕組み（run.py）を、使う所へつなぐ: Nexarch の確認・エージェントの道具・ワークフローのノード（約束は docs/distributed-work.md の「入口」）。

頼み方（Ask）と答え（shown）は、どこも同じ物を使う。道具の頼みは Job にするので、止める・進み具合・履歴は Job の物がそのまま使える。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Coroutine, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal, NamedTuple, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.addons.remote import cut
from app.jobs import service as jobs
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import machines, pick
from app.security import git_guard, offline
from app.work import plan, run
from app.work.run import OnChange, Report, WorkError
from app.work.units import COMMAND_MAX, Inside, Prepare, Unit, titled

logger = logging.getLogger(__name__)
T = TypeVar("T")

KIND = "work.run"                  # Job の種類
COMMANDS_MAX = 200                 # 1 回に頼めるコマンドの数
SHOWN = 20                         # 答えに中身を載せる仕事の数（落ちた物から）
OUTPUTS_MAX, OUTPUT_MIN = 6000, 200          # 答えに載せる出力の終わりの、全部の字数と 1 つの下限（会話の橋がそのまま渡せる大きさ）
PATCH_MAX = 60_000                 # 答えに載せる差分の字数
WAIT_MAX = 600
HERE = {"here", LOCAL_ID, "この機械"}

jobs.limit_active(KIND, 2)


# ---- 頼み方と答え ----

class Ask(BaseModel):
    """頼み 1 回。どのコマンドも、箱の中で、作業場所の写しに対して動く（元の作業場所は変わらない）。"""
    model_config = ConfigDict(extra="forbid")

    commands: list[str] = Field(default_factory=list, max_length=COMMANDS_MAX)
    jobs: list[str] = Field(default_factory=list, max_length=64)       # プロジェクトの決まり（work.json）にある仕事の名前
    cwd: Inside = "."                                    # 頼む場所から見たフォルダ
    on: str = Field(default="", max_length=100)          # 空 = 配り方の設定に従う。here か、機械の名前
    spread: Literal["", "auto", "one", "many"] = ""
    timeout: int = Field(default=900, ge=1, le=6 * 3600)
    changes: bool = False

    @model_validator(mode="after")
    def one_way(self) -> "Ask":
        if bool(self.commands) == bool(self.jobs):
            raise ValueError("commands（コマンド）か jobs（決まりにある仕事の名前）の、どちらか 1 つを書いてください")
        if self.jobs and self.model_fields_set & {"cwd", "timeout", "changes"}:
            raise ValueError("cwd・timeout・changes は commands のときだけ使えます（jobs では work.json に書きます）")
        return self

    @property
    def title(self) -> str:
        return titled(self.commands or self.jobs)

    def record(self) -> dict[str, Any]:
        """監査に残す物。"""
        wanted = self.commands or self.jobs
        return {"commands": [one[:200] for one in wanted[:20]], "count": len(wanted), "on": self.on, "spread": self.spread}


# 道具の引数の形（会話とリーダーで同じ）
ARGUMENTS: dict[str, dict[str, Any]] = {
    "commands": {"type": "array", "maxItems": COMMANDS_MAX, "items": {"type": "string", "minLength": 1, "maxLength": COMMAND_MAX},
                 "description": "動かすコマンド。1 つずつ別の写しで動くので、前のコマンドが作ったファイルは見えない。パイプ・&& は使えない"},
    "jobs": {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 64},
             "description": "commands の代わりに、プロジェクトの .controldeck/work.json にある仕事の名前。決まりどおりに試験を小分けにして配る"},
    "cwd": {"type": "string", "maxLength": 1024, "description": "コマンドを動かすフォルダ（作業場所から見た道）。省くと作業場所の一番上"},
    "on": {"type": "string", "maxLength": 100, "description": "動かす機械。省くと利用者の設定（仕事の配り方）に従う。here=この機械、または機械の名前"},
    "spread": {"type": "string", "enum": ["auto", "one", "many"], "description": "one=1 台で、many=何台かに並べて。省くと設定に従う"},
    "timeout": {"type": "integer", "minimum": 1, "maximum": 6 * 3600, "description": "1 つのコマンドの最長の秒数。既定 900"},
    "changes": {"type": "boolean", "description": "true なら、コマンドが変えたファイルの差分を changes に返す（自動では当てない）"},
}
WAIT = {"type": "integer", "minimum": 0, "maximum": WAIT_MAX, "description": "終わるのを待つ秒数。既定 120。先に戻ったら work_status で続きを見る"}


def asked(arguments: dict[str, Any]) -> Ask:
    """道具・ノードの引数から。形が違えば、利用者と AI に見せられる文の WorkError。"""
    try:
        return Ask.model_validate(arguments)
    except ValidationError as exc:
        raise WorkError(_said(exc)) from exc


def _said(exc: ValidationError) -> str:
    first = exc.errors()[0]
    return f"{'.'.join(str(one) for one in first['loc'])}: {first['msg'].removeprefix('Value error, ')}"


def shown(report: Report) -> dict[str, Any]:
    """道具とノードへの答え。落ちた仕事から順に、出力の終わりを載せる。"""
    view = report.view()
    names = {one["id"]: one["name"] for one in view["machines"]}
    rows = sorted(view["units"], key=lambda unit: unit["state"] == "passed")[:SHOWN]
    each = max(OUTPUT_MIN, OUTPUTS_MAX // len(rows))
    out = {key: view[key] for key in ("state", "done", "total", "seconds", "alone_seconds", "why")}
    out["failed"] = sum(unit["state"] != "passed" for unit in view["units"])
    out["machines"] = [{"name": one["name"], "done": one["done"], "seconds": one["seconds"], **({"lost": one["said"]} if one["state"] == "lost" else {})} for one in view["machines"]]
    out["units"] = [{"command": unit["name"], "state": unit["state"], "machine": names.get(unit["machine"], ""), "exit_code": unit["exit_code"], "seconds": unit["seconds"],
                     "output": unit["tail"][-each:], **({"reason": unit["message"]} if unit["message"] else {})}
                    for unit in rows]
    if view["left_out"]:
        out["left_out"] = view["left_out"][:SHOWN]
    if patches := _patches(report):
        out["changes"] = patches
    return out


def progress(report: Report) -> tuple[str, int, int, str]:
    """(今していること, 終わった数, 全部の数, 動かしている機械の名前)。Job と、ワークフローの進み具合に出す。"""
    said, names = _places(list(report.machines.values()))
    return said, sum(row.done for row in report.rows), len(report.rows), names


def going() -> list[dict[str, Any]]:
    """Job になっていない、いま動いている頼みを、Job と同じ形で（ホームの「動いているもの」に並べる）。"""
    rows = []
    for view in run.going():
        with contextlib.suppress(KeyError, TypeError, IndexError):          # 形の壊れた記録 1 つで、ほかの物まで消さない
            said, names = _places(view["machines"])
            rows.append({"id": view["id"], "kind": KIND, "title": titled([unit["name"] for unit in view["units"]]), "status": "running", "error": "",
                         "created_at": view["started_at"], "finished_at": None,
                         "progress": {"status": said, "completed": view["done"], "total": view["total"], "machines": names}})
    return rows


def _places(machines: Sequence[dict[str, Any]]) -> tuple[str, str]:
    """(今していること, 動かしている機械の名前)。"""
    places = [one for one in machines if one["state"] != "lost"]
    names = "・".join(one["name"] for one in places)
    waiting = next((one["said"] if one["said"] == cut(one["name"]) else f"{one['name']}: {one['said']}" for one in places
                    if one["said"] and (one["state"] == "opening" or one["said"] == cut(one["name"]))), "")
    return waiting or f"{names} で動かしています", names


def _patches(report: Report) -> str:
    found = [report.folder / row.unit.id / "changes.patch" for row in report.rows if "changes.patch" in row.result.files]
    text = "".join(path.read_text(encoding="utf-8", errors="replace") for path in found if path.stat().st_size <= PATCH_MAX)
    return text if text and len(text) <= PATCH_MAX else f"差分が大きいため、ここには載せません（{report.folder}）" if found else ""


# ---- 動かす ----

def place(folder: Path) -> tuple[Path, str]:
    """(送るリポジトリの一番上, そこから見た folder)。"""
    try:
        repo = git_guard.find(folder)
    except git_guard.UnsafeRepository as exc:
        raise WorkError(str(exc)) from exc
    if repo is None or repo.top is None:
        raise WorkError("作業場所が git のリポジトリではないため、機械へ配れません（git init をしてから頼んでください）")
    return repo.top, folder.resolve().relative_to(repo.top).as_posix()


def held(top: Path) -> plan.Plan | None:
    """プロジェクトの決まり（.controldeck/work.json）。無ければ None。git に入れない決まりのプロジェクトでは worktree に無いので、元の作業場所の物を使う。"""
    repo = git_guard.find(top)
    folders = [top, *([repo.common_dir.parent] if repo is not None else [])]
    try:
        return next((plan.load(folder) for folder in folders if (folder / plan.FILE).is_file()), None)
    except plan.PlanError as exc:
        raise WorkError(str(exc)) from exc


def _supplies(kept: plan.Plan | None, units: Sequence[Unit]) -> dict[str, list[Prepare]]:
    """コマンドごとの支度: 動かす場所か、その上か下のフォルダの物だけ。関係の無い場所の部品までは作らない。"""
    def near(one: str, other: str) -> bool:
        a, b = PurePosixPath(one), PurePosixPath(other)
        return a.is_relative_to(b) or b.is_relative_to(a)

    return {unit.id: [one.bare() for one in kept.prepare if near(one.cwd, unit.cwd)] for unit in units} if kept else {}


def _units(commands: Sequence[tuple[str, str]], **common: Any) -> list[Unit]:
    try:
        return [Unit(id=f"c{number}", name=" ".join(command.split())[:200], command=command, cwd=cwd, **common) for number, (command, cwd) in enumerate(commands, 1)]
    except ValidationError as exc:
        raise WorkError(_said(exc)) from exc


async def _named(on: str) -> list[str] | None:
    """「どこで」の言葉から、機械の id。空なら設定に従う。"""
    if not on or on in HERE:
        return [LOCAL_ID] if on else None
    rows = await machines.listing()
    found = [row["id"] for row in rows if on in (row["id"], row["name"])]
    if len(found) != 1:
        raise WorkError(f"「{on}」という機械が 2 つ以上あります。id で選んでください" if found else f"「{on}」という機械はありません（選べるのは {'・'.join(row['name'] for row in rows)}）")
    return found


def _wanted(folder: Path, ask: Ask) -> tuple[Path, list[Unit], dict[str, list[Prepare]]]:
    """(送るリポジトリの一番上, 仕事, 仕事ごとの支度)。"""
    top, inside = place(folder)
    kept = held(top)
    if ask.jobs:
        try:
            return top, *plan.units(top, kept or plan.Plan(), ask.jobs)
        except plan.PlanError as exc:
            raise WorkError(str(exc)) from exc
    units = _units([(command, f"{inside}/{ask.cwd}") for command in ask.commands], timeout=ask.timeout, changes=ask.changes)
    return top, units, _supplies(kept, units)


async def perform(folder: Path, ask: Ask, *, local_only: bool = False, on_change: OnChange | None = None, job_id: str = "") -> Report:
    """頼みを配って動かし、終わるまで待つ。始められなければ WorkError。"""
    top, units, supplies = await asyncio.to_thread(_wanted, folder, ask)
    return await run.run(top, units, prepare=supplies, machines=await _named(ask.on), spread=ask.spread or None, local_only=local_only, on_change=on_change, job_id=job_id)


def start(folder: Path, ask: Ask, *, owner: int | None, local_only: bool = False, caller: str = "") -> jobs.Job:
    """頼みを Job にする（backend のループの中で呼ぶ）。落ちた仕事があれば Job も失敗になり、答えは result に残る。caller は、頼んだ相手の印。"""
    local_only = local_only or offline.in_confidential_scope()        # 順番を待ってから動く Job は、呼んだ所の印を引き継げない

    async def runner(job: jobs.Job) -> dict[str, Any]:
        def tell(report: Report) -> None:
            said, done, total, names = progress(report)
            job.set_progress(said, done, total, machines=names)

        report = await perform(folder, ask, local_only=local_only, on_change=tell, job_id=job.id)
        job.result = await asyncio.to_thread(shown, report)
        if not report.passed:
            raise WorkError(f"{len(report.rows)} 件のうち {job.result['failed']} 件が通りませんでした")
        return job.result

    job = jobs.create(KIND, ask.title, runner, owner_user_id=owner)
    job.mcp_subject = caller or None
    return job


async def follow(job_id: str, *, owner: int | None, caller: str = "", wait: float = 120) -> dict[str, Any]:
    """頼みの今。wait 秒まで、終わるのを待つ。見えない・無い頼みは LookupError。"""
    job = jobs.get(job_id)
    if job is not None and job.status in ("queued", "running"):
        try:
            async with asyncio.timeout(max(0.01, min(wait, WAIT_MAX))):
                while job.status in ("queued", "running"):
                    job.changed.clear()
                    await job.changed.wait()
        except TimeoutError:
            pass
    row = job.to_dict() if job is not None else await jobs.get_any(job_id)
    if row is None or row["kind"] != KIND or not (job is not None and job.mcp_subject == caller if caller else owner is not None and row["owner_user_id"] == owner):
        raise LookupError(job_id)
    if row["status"] in ("queued", "running"):
        now = row.get("progress") or {}
        return {"job_id": job_id, "state": row["status"], "now": now.get("status") or "順番を待っています", "done": now.get("completed"), "total": now.get("total")}
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    return {"job_id": job_id, "state": "canceled" if row["status"] == "canceled" else "error", **({"reason": row["error"].partition(": ")[2] or row["error"]} if row.get("error") else {}), **result}


# ---- 確認のコマンド ----

class Checked(NamedTuple):
    rows: list[dict[str, Any]]     # cmd・cwd・exit_code・seconds・tail・machine（team_checks の行と同じ形）
    message: str                   # 動かせなかった理由
    here_too: bool                 # この機械で今までどおり確かめ直してもよい配り方か


def check(base: Path, commands: Sequence[tuple[str, str]], *, local_only: bool, timeout: int) -> Checked | None:
    """確認のコマンド（コマンド, base から見た場所）を、配り方に従ってほかの機械で動かす。スレッドから呼ぶ。

    None は「今までどおり、この機械で」: 配り方がこの機械・作業場所が git でない・箱が使えない・行き先が無い。
    自動のときに配るのは、支度（.controldeck/work.json）のあるプロジェクトだけ。写しには部品（venv・node_modules）が入らず、支度なしでは動かないため。"""
    setting = pick.setting_of("check")
    here_too = setting.mode == "auto" or LOCAL_ID in setting.machines
    if setting.mode == "fixed" and setting.machines == [LOCAL_ID]:
        return None
    try:
        top, inside = place(base)
        kept = held(top)
    except WorkError as exc:
        logger.info("確認をこの機械で動かします: %s", exc)
        return None
    if setting.mode == "auto" and kept is None:
        return None
    try:
        units = _units([(command, f"{inside}/{cwd}") for command, cwd in commands], timeout=timeout)
        return on_loop(_check(top, units, [cwd for _command, cwd in commands], _supplies(kept, units), local_only, here_too))
    except WorkError as exc:
        return None if here_too else Checked([], str(exc), False)


async def _check(top: Path, units: list[Unit], places: list[str], supplies: dict[str, list[Prepare]], local_only: bool, here_too: bool) -> Checked | None:
    if here_too:
        choice, rows = await pick.pick("check", units, local_only=local_only)
        if not set(choice.machines) - {LOCAL_ID}:
            await pick.questions(choice, rows)               # 手元で続ける。起こしてよければ、次の確認から使う
            return None
    report = await run.run(top, units, prepare=supplies, kind="check", local_only=local_only, fail_fast=True)
    rows, messages = [], []
    for row, cwd in zip(report.rows, places, strict=True):
        machine, result = report.machines.get(row.machine, {}).get("name", ""), row.result
        late = result.code == "work_timeout"
        if row.state in ("passed", "failed") or late:
            rows.append({"cmd": row.unit.command, "exit_code": -1 if late else result.exit_code, "seconds": round(result.seconds, 2),
                         "tail": f"{result.tail}\n（{row.unit.timeout} 秒でタイムアウト）" if late else result.tail,
                         "machine": machine, **({"cwd": cwd} if cwd != "." else {})})
        elif row.state == "error":
            messages.append(f"{machine or 'どの機械でも'}: {result.message or result.code}")
    return Checked(rows, "" if any(row["exit_code"] for row in rows) else messages[0] if messages else "", here_too)


# ---- スレッドから呼ぶ ----

_loop: asyncio.AbstractEventLoop | None = None
_thread = 0


def hold_loop() -> None:
    """起動のとき、backend のループを覚える。配る仕組みは機械の様子の覚えとその鍵をこのループの上で持つので、別のループでは動かせない。"""
    global _loop, _thread
    if _loop is None or not _loop.is_running():               # 試験は 2 つ目の画面を中で起こして閉じる。先に動いているほうを覚えたままにする
        _loop, _thread = asyncio.get_running_loop(), threading.get_ident()


def on_loop(work: Coroutine[Any, Any, T]) -> T:
    """スレッドの中から、backend のループで動かして答えを待つ。backend の外（試験・CLI）では、その場で動かす。"""
    if _loop is None or not _loop.is_running() or threading.get_ident() == _thread:      # ループの中から呼ぶ誤りは、固まらずに asyncio.run が断る
        return asyncio.run(work)
    return asyncio.run_coroutine_threadsafe(work, _loop).result()
