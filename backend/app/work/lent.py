"""ほかの機械（借りる側）から任されたコマンドの実行。約束は docs/distributed-work.md の 2 節、口は lent_router.py。

- 許可・資料の預かり・監査は、Add-on を貸す部品（addons/lending.py）を、束の確かめは team_bundle をそのまま使う。
- 届いた束は、借りる側・プロジェクトごとの控え（bare のリポジトリ。箱からは読めるだけ）へ入れる。仕事はそこから、1 つずつ使い捨ての写しを作って動かす。
- 動かすのは、司令塔が自分の機械で動かすときと同じ box.run_unit。同時に動かす数は、この機械が自分の姿から決める（slots）。
- 記録は data/work/lent/<借りる側>/（0700。中の記録は 0600 の JSON）。頼まれたコマンドと出力は、ログと監査に書かない。
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.addons import lending
from app.addons.lending import LendError, Session
from app.commander import team_bundle
from app.commander.team_git import GitError
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.placement import machines
from app.security import keystore
from app.work import box, container, prepare as supplies, slots
from app.work.container import surely
from app.work.units import Prepare, Result, Unit, titled

logger = logging.getLogger("control_deck.work")

MAX_WAIT_SECONDS = 25.0
RETRY_AFTER = 2                           # 枠が無いとき、次に聞いてもらうまでの秒
KEEP_SECONDS = 3 * 86400                  # 受け取りの知らせが無い結果と、終わった仕事の記録を持つ長さ
TREE_SECONDS = 7 * 86400                  # 使われない作業場所を持つ長さ
AWAITING_SECONDS = 10 * 60                # 受け取り待ちを「使われている」と数える長さ（頼んだ側は、終わるとすぐ取りに来る）
PACKS_MAX = 30                            # 控えに届いた束がこれを超えたら、まとめ直す
RUNNING = ("preparing", "running")

_LOCK = threading.RLock()
_runs: dict[str, dict[str, Any]] = {}                     # 任された仕事の記録。書くときは必ず run.json へも書く
_loaded: Path | None = None
_tasks: dict[str, asyncio.Task] = {}
_stores: dict[str, threading.Lock] = {}                   # 控えごとの錠（受け取る・まとめ直す）
_revision = 0
_bell = asyncio.Event()                                   # 何かが変わったら鳴らして、新しい物に替える


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Project(_Strict):
    id: str = Field(pattern=r"^[0-9a-f]{16,64}$")
    name: str = Field(max_length=200)


class NewTree(_Strict):
    key: str = Field(pattern=r"^[A-Za-z0-9]{1,64}$")          # 束の中の ref の名前（team_bundle.base_ref）になる
    project: Project
    base: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    have: str = Field(default="", max_length=64)


class NewRun(_Strict):
    key: str = Field(min_length=1, max_length=200)
    tree: str = Field(max_length=64)
    unit: Unit
    prepare: list[Prepare] = Field(default_factory=list, max_length=16)
    local_only: bool = False


def _need_work(session: Session) -> None:
    if not session.work:
        raise LendError(403, "lend_not_allowed", "貸す側の画面で、コマンドを任せる許可がされていません")


def _folder(borrower_id: str, *parts: str) -> Path:
    return container.root("lent", borrower_id, *parts)


def machine(session: Session) -> dict[str, Any]:
    _need_work(session)
    return machines.own()


# ---------------------------------------------------------------- 作業場所

def _trees(borrower_id: str) -> dict[str, dict[str, Any]]:
    return keystore.read_json(_folder(borrower_id) / "trees.json")


def _save_tree(tree: dict[str, Any]) -> dict[str, Any]:
    tree["used_at"] = time.time()
    with _LOCK:
        write_json(_folder(tree["borrower"]) / "trees.json", {**_trees(tree["borrower"]), tree["id"]: tree}, indent=None)
    return tree


def _tree(session: Session, tree_id: str) -> dict[str, Any]:
    _need_work(session)
    tree = _trees(session.id).get(tree_id)
    if tree is None:
        raise LendError(404, "tree_not_found", "作業場所が見つかりません。もう一度送ってください")
    return tree


def _store(tree: dict[str, Any]) -> Path:
    return _folder(tree["borrower"]) / f"{tree['project']}.git"


def _receive(tree: dict[str, Any], bundle: Path | None) -> None:
    """控えに base を入れる（bundle が無ければ、前に受けた物にあること）。無ければ MissingBase。"""
    store = _store(tree)
    with _LOCK:
        held = _stores.setdefault(str(store), threading.Lock())
    with held:
        team_bundle.keep(store, bundle, ref=team_bundle.base_ref(tree["key"]), base=tree["base"])
    _save_tree({**tree, "ready": True})


def open_tree(session: Session, body: NewTree) -> dict[str, Any]:
    _need_work(session)
    mine = _trees(session.id)
    tree = next((tree for tree in mine.values() if (tree["key"], tree["project"], tree["base"]) == (body.key, body.project.id, body.base)), None)
    if tree is None:
        tree = {"id": uuid.uuid4().hex, "borrower": session.id, "key": body.key, "project": body.project.id,
                "name": "".join(filter(str.isprintable, body.project.name)), "base": body.base, "ready": False}
    try:
        _receive(tree, None)
        return {"tree": tree["id"], "ready": True}
    except team_bundle.MissingBase:
        _save_tree({**tree, "ready": False})
    except GitError as exc:
        raise LendError(500, "tree_failed", "貸す側で作業場所を用意できませんでした") from exc
    # 前に受けた、いちばん新しい姿。足りない分だけを送ってもらう
    store, before = _store(tree), sorted((t for t in mine.values() if t["project"] == body.project.id and t["ready"]), key=lambda t: t["used_at"], reverse=True)
    return {"tree": tree["id"], "ready": False, "have": next((t["base"] for t in before if team_bundle.has_commit(store, t["base"], bare=True)), "")}


def put_bundle(session: Session, tree_id: str, upload_id: str) -> dict[str, Any]:
    tree = _tree(session, tree_id)
    path = lending.ready_uploads(session.id, {"bundle": upload_id})["bundle"][0]
    lending._need_free(3 * path.stat().st_size)  # noqa: SLF001
    try:
        _receive(tree, path)
    except team_bundle.MissingBase as exc:
        raise LendError(409, "bundle_incomplete", "貸す側に前のコミットがありません。初めから送り直してください") from exc
    except GitError as exc:
        raise LendError(422, "bundle_refused", str(exc)[:300]) from exc
    return {"ready": True}


# ---------------------------------------------------------------- 記録

def _records() -> dict[str, dict[str, Any]]:
    """仕事の記録（_LOCK の中で使う）。最初の 1 回だけディスクから読み、前のプロセスで動いていた物は中断として締める。"""
    global _loaded
    root = container.root("lent")
    if root != _loaded:
        _runs.clear()
        for path in root.glob("*/runs/*/run.json"):
            run = keystore.read_json(path)
            if run.get("id") == path.parent.name:
                _runs[run["id"]] = run
                if run["state"] in RUNNING:
                    _write(run, state="error", finished_at=time.time(), error={"code": "interrupted", "message": "貸す側が再起動したため、中断しました"})
        _loaded = root
    return _runs


def _write(run: dict[str, Any], **changes: Any) -> None:
    """記録を変える。revision は、どの仕事とも重ならず、再起動しても戻らない通し番号（一覧と 1 件で同じ意味になる）。"""
    global _revision
    with _LOCK:
        _revision = max(_revision + 1, int(time.time() * 1000))
        run.update(changes, revision=_revision)
        try:
            write_json(_place(run) / "run.json", run, indent=None)
        except OSError:                   # 書けなくても止めない（再起動すると中断として出る）
            logger.warning("任された仕事の記録を書けませんでした")


def _place(run: dict[str, Any]) -> Path:
    return _folder(run["borrower"], "runs", run["id"])


def _ring() -> None:
    """待っている要求を起こす（event loop の上で呼ぶ）。"""
    global _bell
    _bell.set()
    _bell = asyncio.Event()


def _mine(borrower_id: str) -> list[dict[str, Any]]:
    with _LOCK:
        return [run for run in _records().values() if run["borrower"] == borrower_id]


def _run(session: Session, run_id: str) -> dict[str, Any]:
    _need_work(session)
    run = next((run for run in _mine(session.id) if run["id"] == run_id), None)
    if run is None:
        raise LendError(404, "run_not_found", "任された仕事が見つかりません")
    return run


def _view(run: dict[str, Any]) -> dict[str, Any]:
    going = run["state"] in RUNNING
    return {"run": run["id"], "revision": run["revision"], "state": run["state"], "detail": run["detail"] if going else "", "exit_code": run["exit_code"],
            "seconds": round(time.time() - run["began_at"], 1) if run["state"] == "running" else run["seconds"],
            "tail": container.tail_of(_place(run) / "out" / "log.txt") if going else run["tail"], "files": run["files"], "error": run["error"]}


# ---------------------------------------------------------------- 始める

async def start(session: Session, body: NewRun) -> dict[str, Any]:
    """仕事を 1 つ始める。同じ key なら、前に始めた物を返す。"""
    _need_work(session)
    known = await asyncio.to_thread(_by_key, session.id, body.key)
    if known is None:
        tree = await asyncio.to_thread(_tree, session, body.tree)
        if not tree["ready"]:
            raise LendError(409, "tree_not_ready", "作業場所がまだ届いていません")
        await asyncio.to_thread(lending._need_free, 0)  # noqa: SLF001
        known = _begin(session, body, tree, await asyncio.to_thread(slots.load))
    return await asyncio.to_thread(_view, known)


def _by_key(borrower_id: str, key: str) -> dict[str, Any] | None:
    return next((run for run in _mine(borrower_id) if run["key"] == key), None)


def _begin(session: Session, body: NewRun, tree: dict[str, Any], now_load: float) -> dict[str, Any]:
    """枠を取り、記録を書いて走らせる。event loop の上で途中に待ちを挟まないので、同じ key が同時に届いても 1 つしか始まらない。"""
    if (known := _by_key(session.id, body.key)) is not None:
        return known
    if not any(row["id"] == session.id and row["work"] for row in lending._borrowers()):  # noqa: SLF001
        raise LendError(403, "lend_not_allowed", "確かめている間に、許可が取り消されました")
    ticket = "" if jobs.is_shutting_down() else slots.take(body.unit.needs, now_load=now_load)
    if not ticket:
        raise LendError(409, "work_full", "この機械は、いま手一杯です", retry_after=RETRY_AFTER)
    run = {"id": uuid.uuid4().hex, "borrower": session.id, "key": body.key, "tree": tree["id"], "project": tree["name"], "name": body.unit.name,
           "local_only": body.local_only, "state": "preparing", "detail": "", "created_at": time.time(), "began_at": None, "finished_at": None,
           "exit_code": None, "seconds": 0, "tail": "", "files": [], "error": None, "received": False}
    with _LOCK:
        _records()[run["id"]] = run
    _write(run)
    _tasks[run["id"]] = task = asyncio.create_task(_execute(run, body, tree, ticket))
    task.add_done_callback(lambda _task: _tasks.pop(run["id"], None))
    _ring()
    return run


async def _execute(run: dict[str, Any], body: NewRun, tree: dict[str, Any], ticket: str) -> None:
    out, result = _place(run) / "out", Result(state="error", code="work_box", message="貸す側の用意か後始末に失敗しました")

    def note(state: str, detail: str) -> None:
        _write(run, state=state, detail=detail, **({"began_at": time.time()} if state == "running" else {}))
        _ring()

    try:
        await asyncio.to_thread(_save_tree, tree)                 # 使った時刻
        result = await box.run_unit(_store(tree), tree["base"], body.unit, body.prepare, folder=out, local_only=body.local_only, on_state=note)
    except asyncio.CancelledError:
        result = Result(state="error", code="interrupted", message="貸す側が止まったため、中断しました") if jobs.is_shutting_down() else Result(state="canceled")
    except Exception:  # noqa: BLE001 - 思わぬ失敗でも、終わりを記録して枠を返す
        logger.exception("任された仕事の用意か後始末に失敗しました")
    finally:
        slots.give_back(ticket)
        try:
            await surely(asyncio.to_thread(_finish, run, out, result))
        finally:
            _ring()


def _finish(run: dict[str, Any], out: Path, result: Result) -> None:
    files = []
    for name in result.files:
        path = out / name
        if path.is_file():
            files.append({"id": f"f{len(files)}", "name": name, "size": path.stat().st_size, "sha256": team_bundle.sha256(path)})
    with _LOCK:
        if _records().get(run["id"]) is run:                      # 許可の取り消しで消えた記録は、書き直さない
            # 動いた答え（passed・failed）にも、断り書き（拾いきれなかった物など）があれば、code を空にして添える
            _write(run, state=result.state, finished_at=time.time(), exit_code=result.exit_code, seconds=result.seconds, tail=result.tail, files=files,
                   error={"code": result.code, "message": result.message} if result.code or result.message else None)
    lending._audit("work.lend.run", borrower=run["borrower"], result="success" if result.state in ("passed", "failed") else "failure",  # noqa: SLF001
                   run_id=run["id"], project=run["project"], name=run["name"], state=result.state, result_code=result.code or None, duration_s=result.seconds)


# ---------------------------------------------------------------- 様子

async def _changed(before: asyncio.Event, deadline: float) -> bool:
    """変わるのを待つ。時間が過ぎた・止まりかけているなら False。"""
    left = deadline - time.monotonic()
    if left <= 0 or jobs.is_shutting_down():
        return False
    try:
        async with asyncio.timeout(left):
            await before.wait()
    except TimeoutError:
        pass
    return True


async def status(session: Session, run_id: str, *, after: int = -1, wait: float = 0) -> dict[str, Any]:
    deadline = time.monotonic() + min(wait, MAX_WAIT_SECONDS)
    while True:
        bell = _bell
        run = await asyncio.to_thread(_run, session, run_id)
        if run["revision"] > after or run["state"] not in RUNNING or not await _changed(bell, deadline):
            return await asyncio.to_thread(_view, run)


async def listing(session: Session, *, after: int = -1, wait: float = 0) -> dict[str, Any]:
    """まだ受け取られていない仕事の全部。revision は、その中でいちばん新しい物。"""
    _need_work(session)
    deadline = time.monotonic() + min(wait, MAX_WAIT_SECONDS)
    while True:
        bell = _bell
        runs = [run for run in await asyncio.to_thread(_mine, session.id) if not run["received"]]
        revision = max((run["revision"] for run in runs), default=0)
        if revision > after or not await _changed(bell, deadline):
            return {"revision": revision, "runs": await asyncio.to_thread(lambda: [_view(run) for run in runs])}


# ---------------------------------------------------------------- 止める・渡す

async def cancel(session: Session, run_id: str) -> dict[str, Any]:
    run = await asyncio.to_thread(_run, session, run_id)
    await _stop([run])
    return await asyncio.to_thread(_view, run)


async def _stop(runs: list[dict[str, Any]]) -> None:
    """箱の中の全部が止まるまで待つ。"""
    tasks = [task for run in runs if (task := _tasks.get(run["id"])) is not None]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=20)


def open_file(session: Session, run_id: str, file_id: str) -> tuple[Path, dict[str, Any]]:
    run = _run(session, run_id)
    item = next((item for item in run["files"] if item["id"] == file_id), None)
    if item is None:
        raise LendError(404, "file_not_found", "そのファイルは見つかりません")
    path = _place(run) / "out" / item["name"]
    if not path.is_file():
        raise LendError(410, "already_received", "受け取り済みの物は、もうこの機械に残っていません")
    return path, {"content_type": "application/octet-stream", "sha256": item["sha256"], "name": path.name}


def received(session: Session, run_id: str) -> dict[str, Any]:
    """受け取りの知らせ。できた物を消し、記録だけを残す（同じ key で頼み直されても、もう一度は動かさない）。2 度来てもよい。"""
    run = _run(session, run_id)
    if run["state"] in RUNNING:
        raise LendError(409, "run_not_finished", "まだ終わっていません")
    if not run["received"]:
        _write(run, received=True)
        container.remove(_place(run) / "out")
    return {"ok": True}


def going() -> list[dict[str, Any]]:
    """任されて動いている仕事。小分けの仕事は数秒ごとに入れ替わるので、借りる側とプロジェクトごとに 1 行。"""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    with _LOCK:
        for run in sorted((run for run in _records().values() if run["state"] in RUNNING), key=lambda run: run["created_at"]):
            groups.setdefault((run["borrower"], run["project"]), []).append(run)
    return [{"id": f"{borrower}:{project}", "borrower": borrower, "what": f"コマンド（{project}）", "title": titled([run["name"] for run in runs]),
             "count": len(runs), "since": runs[0]["created_at"]} for (borrower, project), runs in groups.items()]


def in_use(now: float | None = None) -> list[str]:
    """この機械を眠らせると困る理由。"""
    oldest = (time.time() if now is None else now) - AWAITING_SECONDS
    with _LOCK:
        runs = list(_records().values())
    going = sum(run["state"] in RUNNING for run in runs)
    waiting = sum(run["state"] not in RUNNING and not run["received"] and run["finished_at"] > oldest for run in runs)
    return [f"任された仕事 {going} 件"] * bool(going) + [f"受け取り待ちの仕事 {waiting} 件"] * bool(waiting)


# ---------------------------------------------------------------- 片付け

async def forget(borrower_id: str) -> None:
    """任せる許可が無くなった。動いている仕事を止め、控えも記録も消す（何度呼ばれてもよい）。"""
    await _stop(await asyncio.to_thread(_mine, borrower_id))

    def drop() -> None:
        with _LOCK:
            for run in _mine(borrower_id):
                _records().pop(run["id"])
        container.remove(container.root("lent") / borrower_id)

    await asyncio.to_thread(drop)


def sweep(now: float | None = None) -> None:
    """3 日過ぎた記録と、7 日使われていない作業場所を消す。落ちたときに残った箱と、古い支度も。"""
    now = time.time() if now is None else now
    known = {row["id"] for row in lending._borrowers() if row["work"]}  # noqa: SLF001
    with _LOCK:
        old = [run for run in _records().values() if run["state"] not in RUNNING and run["finished_at"] < now - KEEP_SECONDS]
        for run in old:
            _records().pop(run["id"])
        busy = {run["tree"] for run in _records().values() if run["state"] in RUNNING}
    for run in old:
        container.remove(_place(run))
    for folder in container.root("lent").iterdir():
        if folder.name not in known:
            container.remove(folder)
        else:
            _sweep_trees(folder, now, busy)
    container.sweep()
    supplies.sweep()


def _sweep_trees(folder: Path, now: float, busy: set[str]) -> None:
    with _LOCK:
        trees = _trees(folder.name)
        old = [tree for tree in trees.values() if tree["used_at"] < now - TREE_SECONDS and tree["id"] not in busy]
        if old:
            write_json(folder / "trees.json", {key: tree for key, tree in trees.items() if tree not in old}, indent=None)
    kept = {tree["project"] for tree in trees.values() if tree not in old}
    for store in folder.glob("*.git"):
        if store.stem not in kept:
            shutil.rmtree(store, ignore_errors=True)
            continue
        with _LOCK:
            held = _stores.setdefault(str(store), threading.Lock())
        with held:
            for tree in old:
                if tree["project"] == store.stem:
                    team_bundle._git(store, "update-ref", "-d", team_bundle.base_ref(tree["key"]), bare=True)  # noqa: SLF001
            if len(list(store.glob("objects/pack/*.pack"))) > PACKS_MAX:       # 届いた束が増えると遅くなる。使わなくなった姿もここで消える
                team_bundle._git(store, "gc", "--quiet", "--prune=now", bare=True)  # noqa: SLF001


def reset_for_tests() -> None:
    """記録をメモリから落とす（次に使うときディスクから読む＝再起動と同じ）。"""
    global _loaded, _bell
    with _LOCK:
        _runs.clear()
        _loaded = None
    _bell = asyncio.Event()


lending.on_revoke(forget, "work")
lending.on_sweep(sweep)
