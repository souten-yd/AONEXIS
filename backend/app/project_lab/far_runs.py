"""Project Lab の実行を、ほかの機械で動かす（中身は work/uses.py の Job。約束は docs/distributed-work.md の「入口」）。

実行の記録（ProjectRun）は今までの 1 つのままで、unit_name に「work:<Job の id>:<機械の名前>」と書く。様子・出力・停止は、その Job から読む。
相手では、送った写しに対して箱の中で動く。写しの中で変わったファイルはこの機械のプロジェクトへ入れず、名前だけを出力の終わりに書く。
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

from app.jobs import service as jobs
from app.models import ProjectRun
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import pick
from app.project_lab import service
from app.work import uses
from app.work.run import WorkError

MARK = "work:"
_CHANGED = re.compile(r"^diff --git a/(.+?) b/", re.M)


def is_far(row: ProjectRun) -> bool:
    return row.unit_name.startswith(MARK)


def machine(row: ProjectRun) -> str:
    """動かしている（動かした）機械の名前。この機械なら空。"""
    return row.unit_name.split(":", 2)[2] if is_far(row) else ""


# ---- 動かせるか ----

def stays(project: Path, profile: Any = None) -> str:
    """この機械でしか動かせない理由。ほかの機械でも動かせるなら空。profile が無ければ、ファイル 1 つの実行。"""
    if profile is not None:
        if profile.type == "web":
            return "画面や通信を待ち受けるサーバーなので、この機械で動かします"
        if profile.watch and profile.watch.mode != "native":
            return "保存のたびに動かし直すので、この機械で動かします"
        if profile.environment:
            return "環境変数の設定があるので、この機械で動かします"
        if profile.command and "/" in profile.command[0].replace("\\", "/"):
            return "プロジェクトの中に入れた実行環境を使うので、この機械で動かします"
    try:
        uses.place(project)
    except WorkError:
        return "git のプロジェクトではないので、この機械で動かします"
    return ""


def stays_here(project_id: str) -> dict[str, str]:
    """画面に出す理由（profile の id → 理由。"" はファイル 1 つの実行）。ほかの機械でも動かせる物は入れない。"""
    project = service.resolve_project(project_id)
    manifest, _ = service._read_manifest(project)  # noqa: SLF001
    targets = [("", None), *((profile.id, profile) for profile in (manifest.profiles if manifest else []))]
    return {key: reason for key, profile in targets if (reason := stays(project, profile))}


async def _goes(project: Path, ask: uses.Ask) -> str:
    """行き先の機械の名前。この機械なら空。機械を選んでいなければ、頼まれたコマンドの配り方に従う。"""
    on, setting = await uses._named(ask.on), pick.setting_of("run")  # noqa: SLF001
    if on is None and (setting.machines == [LOCAL_ID] if setting.mode == "fixed" else uses.held(uses.place(project)[0]) is None):
        return ""          # 自動のときに配るのは、支度（.controldeck/work.json）のあるプロジェクトだけ（確認の uses.check と同じ。写しには部品が入らないため）
    choice, rows = await pick.pick("run", on=on)
    if choice.machines:
        return "" if choice.machines[0] == LOCAL_ID else rows[choice.machines[0]]["name"]
    if on is None and (setting.mode == "auto" or LOCAL_ID in setting.machines):
        return ""
    raise WorkError(choice.why)


async def _begin(project: Path, ask: uses.Ask, owner: int | None) -> str:
    name = await _goes(project, ask)
    return f"{MARK}{uses.start(project, ask, owner=owner).id}:{name}"[:128] if name else ""


def begin(project: Path, command: list[str], cwd: Path, *, on: str, timeout: int, owner: int | None) -> str:
    """ほかの機械で始めて、記録に書く unit_name を返す。この機械で動かすなら空。始められなければ WorkError。"""
    ask = uses.asked({"commands": [shlex.join(command)], "cwd": cwd.relative_to(project).as_posix(), "on": on, "timeout": timeout, "changes": True})
    return uses.on_loop(_begin(project, ask, owner))


# ---- 様子・出力・停止 ----

def _job(row: ProjectRun) -> dict[str, Any]:
    key = row.unit_name.split(":", 2)[1]
    job = jobs.get(key)
    return (job.to_dict() if job is not None else jobs._db_get(key)) or {"status": "interrupted", "error": "実行の記録が残っていません"}  # noqa: SLF001


def _unit(job: dict[str, Any]) -> dict[str, Any]:
    return next(iter((job.get("result") or {}).get("units") or []), {})


def settle(row: ProjectRun) -> bool:
    """Job の今を実行の記録へ写す。まだ動いていれば False。"""
    job = _job(row)
    if job["status"] in ("queued", "running"):
        row.status = "RUNNING"
        return False
    unit = _unit(job)
    row.status = {"succeeded": "SUCCEEDED", "canceled": "CANCELED", "interrupted": "INTERRUPTED"}.get(job["status"], "FAILED")
    row.result, row.exit_code = str(unit.get("state") or job["status"]), unit.get("exit_code")
    if row.status in ("FAILED", "INTERRUPTED") and row.exit_code is None:
        error = str(job.get("error") or "")
        row.error_redacted = str(unit.get("reason") or error.partition(": ")[2] or error)[:4000]
    if unit.get("machine"):                                    # 途中で別の機械へ移ったときは、実際に動いた所
        row.unit_name = f"{MARK}{job['id']}:{unit['machine']}"[:128]
    return True


def logs(row: ProjectRun) -> str:
    """動いている間は今の段（起こしている・送っている）、終わったら出力の終わりの部分と、写しの中で変わったファイル。"""
    job = _job(row)
    if job["status"] in ("queued", "running"):
        return str((job.get("progress") or {}).get("status") or "順番を待っています")
    patch = str((job.get("result") or {}).get("changes") or "")
    changed = "、".join(dict.fromkeys(_CHANGED.findall(patch))) or patch
    note = f"（{machine(row)} の写しの中で変わったファイル。この機械のプロジェクトには入れていません: {changed}）" if changed else ""
    return "\n\n".join(part for part in (str(_unit(job).get("output") or ""), note) if part)


def stop(row: ProjectRun) -> None:
    async def cancel() -> None:
        jobs.cancel(row.unit_name.split(":", 2)[1])

    uses.on_loop(cancel())
