"""`./deck.sh work …` の中身（端末の利用者・Claude Code・Codex が、試験やコマンドを機械へ配って動かす）。

この機械の AONEXIS と同じ設定（ノードの登録・許可・配り方）を読み、同じ部品（work/run.py）をこのプロセスの中で動かす。
対象のプロジェクトは、呼んだフォルダの入っている git のリポジトリ。全部通れば終了コード 0。

  ./deck.sh work machines [--json]
  ./deck.sh work run [--on auto|here|<機械>[,<機械>…]] [--spread auto|one|many] [--fail-fast] [--json] [仕事の名前…]
  ./deck.sh work run [--on …] [--with <支度の名前>[,…]] [--timeout 秒] -- <コマンド>
  ./deck.sh work status [記録の id] [--json]

仕事の名前と支度は、プロジェクトの .controldeck/work.json に書く（名前を省けば全部。backend.3 のように、分けた 1 つだけも選べる）。
<機械> は、work machines に出る名前か id。here はこの機械。並べて書いた順に使う。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import signal
import sys
import time
from pathlib import Path
from typing import Any

from app.models_mgmt import nodes
from app.models_mgmt.nodes import LOCAL_ID
from app.security import git_guard
from app.work import plan, run as runner
from app.work.run import Report, WorkError
from app.work.units import Prepare, Unit

USAGE = (__doc__ or "").split("\n\n", 1)[1]
MARKS = {"passed": "✓", "failed": "✗", "error": "!", "canceled": "-"}
STATES = {"passed": "全部通りました", "failed": "落ちた仕事があります", "error": "動かせなかった仕事があります", "canceled": "途中で止めました",
          "running": "動いています", "lost": "途中で切れました"}
TAIL_LINES, TAILS_MAX = 30, 10


class Asked(Exception):
    """頼み方の誤り。"""


def _say(text: str = "") -> None:
    print(text, flush=True)


def _project() -> tuple[Path, Path]:
    """(プロジェクトの一番上, 呼んだフォルダ)。"""
    here = Path(os.environ.get("AONEXIS_WORK_DIR") or os.getcwd()).resolve()
    try:
        repo = git_guard.find(here)
    except git_guard.UnsafeRepository as exc:
        raise Asked(str(exc)) from exc
    if repo is None or repo.top is None:
        raise Asked(f"git のリポジトリの中で呼んでください（{here}）")
    return repo.top, here


def _machines(text: str | None) -> list[str] | None:
    """--on の値を、機械の id の並びへ。"""
    if text is None:
        return None
    if text == "auto":
        return []
    rows, found = [node for node in nodes.list_nodes() if not node.get("provider")], []
    for name in filter(None, (one.strip() for one in text.split(","))):
        same = [LOCAL_ID] if name in ("here", LOCAL_ID, nodes.self_name()) else [node["id"] for node in rows if name in (node["id"], node["name"])]
        if len(same) != 1:
            raise Asked(f"{'同じ名前の機械が 2 つ以上あります。id で選んでください' if same else 'その機械は登録されていません'}: {name}（./deck.sh work machines）")
        found += same
    if not found:
        raise Asked("--on に機械を書いてください")
    return found


# ---- machines ----

async def machines(as_json: bool) -> int:
    from app.models_mgmt import node_words
    from app.placement import choose, machines as places, pick
    from app.placement.choose import Task
    from app.placement.store import KINDS
    from app.work.units import Needs

    rows = await places.listing(fresh=True)
    if as_json:
        _say(json.dumps(rows, ensure_ascii=False))
        return 0
    by = await asyncio.to_thread(pick.asker)
    refused = choose.choose(rows, [Task()], pick.Setting(), by=by).refused
    for row in rows:
        reason, asleep = refused.get(row["id"], ""), not row["awake"] and row["wakeable"]
        about = [f"{row['cores']:g} コア" if row["cores"] else "", f"メモリ {row['memory_total_gb']:.0f} GB" if row["memory_total_gb"] else "",
                 "" if reason or asleep else "同時に {1} 個".format(*choose.slots(row, Needs()))]
        state = "使えません" if reason else node_words.say(row["rest"] or "silent", node_words.WAKES) if asleep else "使えます"
        _say(f"{row['name']}{'（この機械）' if row['here'] and row['name'] != 'この機械' else ''}  {row['id']}  {row['os'] or '?'}  {'・'.join(filter(None, about))}  {state}{f'（{reason}）' if reason else ''}")
        if row["tools"]:
            _say(f"    {' '.join(f'{name} {version}' for name, version in sorted(row['tools'].items()))}")
    for kind in ("check", "run"):
        found = choose.choose(rows, [Task()] * 64, pick.setting_of(kind), kind=kind, by=by)
        names = "・".join(row["name"] for one in found.machines for row in rows if row["id"] == one)
        _say(f"{KINDS[kind]}: {names or 'ありません'}（たくさんあるとき。{found.why}）")
    return 0


# ---- run ----

class _Printer:
    """1 行ずつの経過。同じ事は 2 度出さない。"""

    def __init__(self) -> None:
        self.told: set[str] = set()
        self.said: dict[str, str] = {}

    def __call__(self, report: Report) -> None:
        if "" not in self.told:
            self.told.add("")
            _say(f"{len(report.rows)} 個の仕事を {'・'.join(one['name'] for one in report.machines.values())} で動かします: {report.why}")
            for name in report.left_out:
                _say(f"  送らない物: {name}")
        for machine in report.machines.values():
            said = machine["said"].split(" ")[0]             # 送った量は、行にしない
            if said and self.said.get(machine["id"]) != said:
                self.said[machine["id"]] = said
                _say(f"… {machine['name']}: {machine['said'] if machine['state'] == 'lost' else said}{'（この機械はもう使いません）' if machine['state'] == 'lost' else ''}")
        for row in report.rows:
            if row.done and row.unit.id not in self.told and (row.result.state == row.state):
                self.told.add(row.unit.id)
                name = report.machines[row.machine]["name"] if row.machine else "-"
                again = f"（{row.tries} 回目）" if row.tries > 1 else ""
                _say(f"{MARKS[row.state]} {row.unit.name}  {name}  {row.result.seconds:.1f} 秒{again}{f'  {row.result.message}' if row.result.message else ''}")


def _ending(view: dict[str, Any]) -> None:
    """全体の結果と、落ちた物の終わりの行。"""
    names = {one["id"]: one["name"] for one in view["machines"]}
    bad = [unit for unit in view["units"] if unit["state"] in ("failed", "error")]
    for unit in bad[:TAILS_MAX]:
        ended = f"終了コード {unit['exit_code']}" if unit["exit_code"] is not None else unit["message"] or unit["code"]
        _say(f"\n==== {unit['name']}（{names.get(unit['machine'], '-')}・{ended}）")
        _say("\n".join(unit["tail"].rstrip().splitlines()[-TAIL_LINES:]))
    if len(bad) > TAILS_MAX:
        _say(f"\n…ほか {len(bad) - TAILS_MAX} 個: {'・'.join(unit['name'] for unit in bad[TAILS_MAX:])}")
    count = {state: sum(unit["state"] == state for unit in view["units"]) for state in MARKS}
    parts = [f"{count['passed']}/{view['total']} 通りました", f"落ちた {count['failed']}" if count["failed"] else "",
             f"動かせなかった {count['error']}" if count["error"] else "", f"止めた {count['canceled']}" if count["canceled"] else ""]
    shares = "・".join(f"{one['name']} {one['done']} 個" for one in view["machines"] if one["done"])
    alone = f"（1 台なら約 {view['alone_seconds']:.0f} 秒の見込み）" if len([one for one in view["machines"] if one["done"]]) > 1 else ""
    _say(f"\n{STATES[view['state']]}: {'、'.join(filter(None, parts))}。{view['seconds']:.0f} 秒{alone}{f'。{shares}' if shares else ''}")
    _say(f"記録: {view['folder']}")


def _wanted(args: argparse.Namespace, command: list[str]) -> tuple[Path, list[Unit], dict[str, list[Prepare]]]:
    project, here = _project()
    held = plan.load(project)
    if not command:
        if args.with_ or args.timeout:
            raise Asked("--with と --timeout は、-- <コマンド> のときだけ使えます")
        return project, *plan.units(project, held, args.names)
    if args.names:
        raise Asked("仕事の名前と -- <コマンド> は、どちらか 1 つにしてください")
    names = [name for name in (args.with_ or "").split(",") if name]
    if missing := [name for name in names if name not in {one.name for one in held.prepare}]:
        raise Asked(f"その名前の支度はありません: {missing[0]}")
    text = shlex.join(command)
    unit = Unit(id="run", name=text[:200], command=text, cwd=here.relative_to(project).as_posix(), timeout=args.timeout or 900)
    return project, [unit], {unit.id: held.supplies(names)}


async def _run(args: argparse.Namespace, command: list[str]) -> int:
    project, units, supplies = await asyncio.to_thread(_wanted, args, command)
    on = await asyncio.to_thread(_machines, args.on)
    held: list[Report] = []
    printer = _Printer()

    def changed(report: Report) -> None:
        held[:] = [report]
        if not args.json:
            printer(report)

    task = asyncio.create_task(runner.run(project, units, prepare=supplies, kind="run" if command else "check", machines=on, spread=args.spread,
                                          fail_fast=args.fail_fast, on_change=changed))
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):         # 端末を閉じても、動いている全部の機械へ止めると伝える
        asyncio.get_running_loop().add_signal_handler(number, task.cancel)
    try:
        view = (await task).view()
    except asyncio.CancelledError:
        view = held[0].view() if held else None
    if view is None:
        _say("止めました")
        return 130
    await asyncio.to_thread(_audit, view)
    _say(json.dumps(view, ensure_ascii=False)) if args.json else _ending(view)
    return {"passed": 0, "canceled": 130}.get(view["state"], 1)


def _audit(view: dict[str, Any]) -> None:
    from app.audit import service as audit
    from app.database import SessionLocal

    try:
        with SessionLocal() as db:
            audit.record(db, "work.run", username="cli", resource_type="work_run", resource_id=view["id"], result="success" if view["state"] == "passed" else "failure",
                         metadata={"project": view["project"], "units": view["total"], "machines": [one["id"] for one in view["machines"]], "state": view["state"]})
    except Exception as exc:  # noqa: BLE001 - 監査の DB が無い・古い環境（初めての clone など）でも、結果は返す
        print(f"監査に残せませんでした（{exc.__class__.__name__}）", file=sys.stderr)


# ---- status ----

def status(run_id: str, as_json: bool) -> int:
    views = runner.saved(run_id)
    if run_id and not views:
        raise Asked(f"その記録はありません: {run_id}")
    if as_json:
        _say(json.dumps(views[0] if run_id else views, ensure_ascii=False))
    elif run_id:
        for unit in views[0]["units"]:
            _say(f"{MARKS.get(unit['state'], '…')} {unit['name']}  {unit['machine'] or '-'}  {unit['seconds']:.1f} 秒")
        _ending(views[0])
    elif not views:
        _say("まだ何も動かしていません")
    else:
        for view in views[:20]:
            _say(f"{view['id']}  {time.strftime('%m/%d %H:%M', time.localtime(view['started_at']))}  {Path(view['project']).name}  "
                 f"{view['done']}/{view['total']}  {view['seconds']:.0f} 秒  {STATES[view['state']]}")
    return 0


# ---- 入口 ----

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="./deck.sh work", usage=f"\n{USAGE}", add_help=True)
    subs = parser.add_subparsers(dest="do", required=True)
    for name in ("machines", "run", "status"):
        sub = subs.add_parser(name, usage=f"\n{USAGE}")
        sub.add_argument("--json", action="store_true")
        if name == "run":
            sub.add_argument("--on")
            sub.add_argument("--spread", choices=("auto", "one", "many"))
            sub.add_argument("--fail-fast", action="store_true")
            sub.add_argument("--with", dest="with_")
            sub.add_argument("--timeout", type=int)
            sub.add_argument("names", nargs="*")
        elif name == "status":
            sub.add_argument("id", nargs="?", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    at = argv.index("--") if "--" in argv else len(argv)
    args, command = _parser().parse_args(argv[:at]), argv[at + 1:]
    try:
        if at < len(argv) and (args.do != "run" or not command):
            raise Asked("-- の後にコマンドを書いてください（使えるのは work run だけです）")
        if args.do == "machines":
            return asyncio.run(machines(args.json))
        return status(args.id, args.json) if args.do == "status" else asyncio.run(_run(args, command))
    except (Asked, WorkError, plan.PlanError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
