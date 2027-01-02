"""仕事を機械へ配って動かす（約束は docs/distributed-work.md の「頼む側」）。

1 本の列に仕事を置き、枠の空いた機械が次を取りに行く（速い機械が自然に多く取る）。この機械の分も、ほかの機械と同じ箱（work/box.py）で動かす。
機械が落ちたら（ゲームが始まって明け渡した機械も同じ）、そこの仕事を列へ戻して別の機械で 1 回だけやり直す。コマンドが失敗しただけなら、やり直さない。
外へ通信する仕事（network が none でない）は、動き出した後では、やり直さずに理由を返す（docs/design-power-and-handover.md 4.2）。
動かしているのは run() の間だけ。常駐の処理は持たない。
"""
from __future__ import annotations

import asyncio
import contextlib
import heapq
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from app.addons import remote as lenders
from app.addons.remote import RemoteError
from app.commander.team_git import GitError
from app.config import data_dir
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.models_mgmt import node_words, nodes
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import asks, choose, machines as places, pick, store, wake
from app.security import keystore, offline
from app.work.remote import Borrowed, Full, plain
from app.work.source import Source
from app.work.units import UNITS_MAX, Prepare, Result, Unit

logger = logging.getLogger(__name__)

TRIES = 2                          # 1 つの仕事を動かしてみる回数（機械が落ちたときだけ、もう 1 回）
KEEP_RUNS = 50                     # 記録を残す回数
KEEP_S = 14 * 86400
SAVE_S = 1.0
LOST_S = 60.0                      # ほかにも機械があるとき、切れた機械を待つ長さ（AONEXIS の更新・再起動は待てる長さ）
BUSY_S = 2.0                       # この機械が混んでいるときに、見直す間隔
# 仕事ではなく機械の側の失敗。別の機械でやり直す
AGAIN = frozenset({"interrupted", "work_box", "work_prepare", "work_protected", "work_needs", "work_source"})
NOT_STARTED = AGAIN - {"interrupted"}                          # コマンドを動かす前に断られた（やり直しても、同じ事は 2 度起きない）
UNABLE = frozenset({"work_prepare", "work_protected"})          # その機械では、同じ支度の仕事を動かせない
ASK_PERSON = "外へ通信する仕事なので、自動ではやり直しません。確かめてから、もう一度頼んでください"
CUT = frozenset({"lender_lost", "lender_unreachable"})
# 相手ではなく、頼んだ中身への断り。ほかの機械でも同じ答えになる
REFUSED = frozenset({"invalid_request", "body_too_large"})

Prepares = Sequence[Prepare] | Mapping[str, Sequence[Prepare]]


class WorkError(ValueError):
    """始められない（作業場所を用意できない・使える機械が無い）。文は画面に出せる。ask は、起こしてよいか聞く問い（あれば。答えてから、もう一度頼む）。"""

    def __init__(self, message: str, ask: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.ask = ask


def refused(found: choose.Choice, questions: list[dict[str, Any]]) -> WorkError:
    """使える機械が無いときの断り（どの頼み方でも同じ形）。"""
    if questions:
        return WorkError(f"{found.why}。{asks.HOW}", questions[0])
    if found.ask:
        return WorkError(f"{found.why}。{node_words.NO_WAKE['declined']}")
    return WorkError(f"{found.why}。設定の「仕事の配り方」で直せます" if found.refused else found.why)


@dataclass
class Row:
    """仕事 1 つの今。"""
    unit: Unit
    state: str = "waiting"               # waiting | preparing | running | passed | failed | error | canceled
    machine: str = ""
    tries: int = 0
    result: Result = field(default_factory=lambda: Result(state="canceled"))
    lost: set[str] = field(default_factory=set)          # この仕事の途中で落ちた機械
    since: float = 0                     # いまの機械に渡した時刻（monotonic）
    began: float | None = None           # 動き始めた時刻（画面に出す）

    @property
    def done(self) -> bool:
        return self.state in ("passed", "failed", "error", "canceled")

    def view(self) -> dict[str, Any]:
        result = self.result if self.done else Result(state="canceled")
        return {"id": self.unit.id, "name": self.unit.name, "state": self.state, "machine": self.machine, "tries": self.tries, "seconds": round(result.seconds, 1), "started_at": self.began,
                "exit_code": result.exit_code, "tail": result.tail, "code": result.code, "message": result.message,
                "files": [f"{self.unit.id}/{name}" for name in result.files]}


@dataclass
class Report:
    """1 回の頼みの今と結果。folder の下に、仕事ごとの記録（<id>/log.txt・changes.patch・collect/…）と report.json がある。"""
    id: str
    kind: str
    project: str
    folder: Path
    rows: list[Row]
    spread: str = "one"
    why: str = ""
    machines: dict[str, dict[str, Any]] = field(default_factory=dict)        # 使う機械 → {id, name, state, said, done, seconds}
    refused: list[dict[str, str]] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)      # 作業場所から送らなかった物と理由
    started_at: float = field(default_factory=time.time)
    seconds: float = 0
    alone_seconds: float = 0                               # 1 台だけで動かしたときの見込み
    ended: bool = False
    job_id: str = ""                                       # この頼みを見せている Job（無ければ、画面は記録から見せる）

    @property
    def state(self) -> str:
        """running・passed・failed（コマンドの答え）・error（動かせなかった物がある）・canceled。"""
        states = {row.state for row in self.rows}
        return "running" if not self.ended else next((one for one in ("error", "failed", "canceled") if one in states), "passed")

    @property
    def passed(self) -> bool:
        return self.state == "passed"

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "project": self.project, "folder": str(self.folder), "pid": os.getpid(), "job_id": self.job_id, "state": self.state, "spread": self.spread, "why": self.why,
                "done": sum(row.done for row in self.rows), "total": len(self.rows), "started_at": self.started_at, "seconds": round(self.seconds, 1),
                "alone_seconds": round(self.alone_seconds, 1), "machines": list(self.machines.values()), "refused": self.refused, "left_out": self.left_out,
                "units": [row.view() for row in self.rows]}


OnChange = Callable[[Report], None]


async def run(project: Path, units: Sequence[Unit], *, prepare: Prepares = (), kind: str = "run", machines: Sequence[str] | None = None,
              spread: str | None = None, local_only: bool = False, fail_fast: bool = False, on_change: OnChange | None = None, job: Any = None, job_id: str = "") -> Report:
    """units を配って動かし、全部終わったら結果を返す。始められなければ WorkError。

    - prepare: 全部の仕事の支度か、仕事の id → 支度。
    - machines・spread: この 1 回だけ変える機械（優先の順。この機械は "local"。空の並びなら自動）と並べ方（auto・one・many）。無ければ kind の配り方に従う。
    - on_change: 変わるたびに今の Report を渡す（すぐ返る関数）。job: 進み具合を書く Job。job_id: on_change で進み具合を見せている Job。
    - やめるときは、この coroutine を取り消す（動いている全部の機械へ伝わる）。
    """
    if not units:
        raise WorkError("動かす仕事がありません")
    if len(units) > UNITS_MAX or len({unit.id for unit in units}) != len(units):
        raise WorkError(f"仕事は {UNITS_MAX} 個まで、id は重ならないようにしてください")
    local_only = local_only or bool(getattr(job, "local_only", False)) or offline.in_confidential_scope()
    run_id = f"w{uuid.uuid4().hex[:8]}"
    folder = await asyncio.to_thread(_folder, run_id)
    try:
        source = await asyncio.to_thread(Source, Path(project), run_id)
    except (GitError, OSError) as exc:
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        raise WorkError(f"作業場所を用意できません: {exc}") from exc
    try:
        refusal, past = await asyncio.gather(asyncio.to_thread(source.refusal, local_only=local_only), asyncio.to_thread(store.past, source.id))
        choice, rows = await pick.pick(kind, units, on=machines, spread=spread, local_only=local_only, unsendable=refusal, past=past, fresh=True)
        report = Report(run_id, kind, str(source.path), folder, [Row(unit) for unit in units], choice.spread, choice.why, left_out=source.left_out, job_id=job_id or str(getattr(job, "id", "")),
                        refused=[{"machine": one, "name": rows[one]["name"] if one in rows else one, "reason": why} for one, why in choice.refused.items()])
        questions = await pick.questions(choice, rows, _owner(report.job_id))
        if not choice.machines:
            raise refused(choice, questions)
        allowed, by = await asyncio.gather(asyncio.to_thread(lambda: pick.setting_of(kind).wake), asyncio.to_thread(pick.asker))
        await _Run(report, source, choice, rows, past, prepare, local_only=local_only, fail_fast=fail_fast, on_change=on_change, job=job, allowed=allowed, by=by).go()
        return report
    except WorkError:
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        raise
    finally:
        await asyncio.to_thread(source.close)


def _owner(job_id: str) -> int | None:
    job = jobs.get(job_id) if job_id else None
    return job.owner_user_id if job is not None else None


class _Place:
    """仕事を動かしている機械 1 台。"""

    def __init__(self, machine: dict[str, Any], shown: dict[str, Any]) -> None:
        self.machine, self.shown, self.id = machine, shown, machine["id"]
        self.here = bool(machine["here"])
        self.running: dict[str, Row] = {}
        self.unable: set[str] = set()                # この機械では作れなかった支度
        self.alive = True
        self.most, self.full_until = 0, 0.0          # 枠が埋まっていると言われたときに動いていた数と、次に試す時刻
        self.full_since: float | None = None         # 続けて断られ始めた時刻
        self.borrowed: Borrowed | None = None
        self.cut = False                             # 断られたのではなく、通信が切れて外した

    def ready(self) -> bool:
        return self.alive and (self.here or self.borrowed is not None)

    def held(self) -> bool:
        """枠が埋まっていると言われたばかりか。"""
        return time.monotonic() < self.full_until and len(self.running) >= self.most

    def full(self, seconds: float) -> None:
        now = time.monotonic()
        self.most, self.full_until = len(self.running), now + min(max(seconds, 0.5), 60)
        self.full_since = self.full_since or now
        if not self.running:                         # 1 つも動かせていないときだけ、待っている訳を見せる
            self.shown["said"] = "ほかの仕事で混んでいるので、空くのを待っています"

    def started(self, row: Row) -> None:
        """row を始められた。断られたときより多く動いていれば、もう埋まっていない。"""
        if sum(one is row or one.state == "running" for one in self.running.values()) > self.most:
            self.full_since = None

    def opens_in(self) -> float:
        """埋まっている枠が空くまでの見込みの秒。断られ続けた長さだけ、まだ続くと見る（空いている機械を、いつまでも待たせない）。"""
        now = time.monotonic()
        return 0.0 if self.full_since is None else max(self.full_until - now, now - self.full_since)


class _Run:
    """1 回の頼みの配り手。"""

    def __init__(self, report: Report, source: Source, choice: choose.Choice, machines: dict[str, dict[str, Any]], past: store.Past, prepare: Prepares, *,
                 local_only: bool, fail_fast: bool, on_change: OnChange | None, job: Any, allowed: bool, by: choose.By) -> None:
        self.allowed, self.by = allowed, by          # 途中で切れた機械を、もう 1 回起こしてよいか
        self.need = dict(choice.need)                # ゲームをする機械が要る訳
        self.report, self.source, self.choice, self.machines, self.prepare = report, source, choice, machines, prepare
        self.local_only, self.fail_fast, self.on_change, self.job = local_only, fail_fast, on_change, job
        rows = {row.unit.id: row for row in report.rows}
        self.supplies = {unit: "".join(one.model_dump_json() for one in self._prepares(row.unit)) for unit, row in rows.items()}      # 同じ支度の仕事を見分ける印
        self.queue = [rows[unit.id] for unit in choose.in_order([row.unit for row in report.rows], past)]
        self.past, self.lengths = past, {}
        self.places: dict[str, _Place] = {}
        self.standby = list(choice.standby)
        self.again: set[str] = set()                 # 切れた後に、もう 1 回つなぎ直した機械
        self.tasks: set[asyncio.Task] = set()
        self.changed = asyncio.Event()
        self.sent: list[tuple[str, str, float]] = []
        self.began, self.saved, self.stopping = time.monotonic(), 0.0, False
        self.saving: asyncio.Task | None = None

    async def go(self) -> None:
        try:
            for machine in self.choice.machines:
                self._open(machine)
            while not all(row.done for row in self.report.rows):
                self.changed.clear()
                self._settle()
                for place in self.places.values():
                    self._fill(place)
                self._tell()
                await self._next_change()
        finally:
            for task in self.tasks:
                task.cancel()
            if self.tasks:
                await asyncio.gather(*self.tasks, return_exceptions=True)          # 動いている全部の機械へ、止めると伝わるまで
            for row in self.report.rows:
                if not row.done:
                    row.state = "canceled"
            if self.saving is not None:
                await asyncio.wait({self.saving})
            self.report.ended, self.report.seconds = True, time.monotonic() - self.began
            self.report.alone_seconds = self._alone()
            self._tell()
            await asyncio.to_thread(self._keep)

    async def _next_change(self) -> None:
        """何か変わるまで待つ。枠が埋まっていると言われた・この機械が混んでいるときだけ、少し待って見直す。"""
        waits = [place.full_until - time.monotonic() for place in self.places.values() if place.alive and place.full_until > time.monotonic()]
        waits += [BUSY_S] if self.queue else []            # 見込みより長くかかっている機械を待ち続けない
        await self._changes(max(0.05, min(waits)) if waits else None)

    async def _changes(self, seconds: float | None) -> None:
        with contextlib.suppress(TimeoutError):            # wait_for は使わない（Python 3.11 では、ちょうど変わった瞬間の取り消しを飲み込み、片付けが終わらない）
            async with asyncio.timeout(seconds):
                await self.changed.wait()

    # ---- 機械 ----

    def _open(self, machine: str) -> None:
        shown = {"id": machine, "name": self.machines[machine]["name"], "state": "ready" if machine == LOCAL_ID else "opening", "said": "", "done": 0, "seconds": 0.0}
        self.report.machines[machine] = shown
        place = self.places[machine] = _Place(self.machines[machine], shown)
        if not place.here:
            self._spawn(self._borrow(place))

    async def _borrow(self, place: _Place) -> None:
        """ほかの機械を使えるようにし（起こす → 作業場所を送る）、全部終わるまで開けておく。"""
        def say(said: str, done: int | None = None, total: int | None = None) -> None:
            place.shown["said"] = said + (f" {done / 1024 ** 2:.0f}/{total / 1024 ** 2:.0f} MB" if total and done is not None else "")
            self.changed.set()

        try:
            node = await lenders.lender(place.id)
            async with Borrowed(node, self.report.id, self.source, local_only=self.local_only, say=say) as borrowed:
                while not self._wanted(place):         # ほかの機械だけで足りている間は、起こさない・送らない
                    await self._turn()
                if len(self.choice.machines) + len(self.choice.standby) > 1:
                    borrowed.link.reconnect_s = LOST_S
                borrowed.link.rouses = self.allowed
                asleep = not place.machine["awake"]
                await lenders.ready(borrowed.link, say, owner=_owner(self.report.job_id), need=self.need.get(place.id, ""))
                if asleep:
                    await asyncio.to_thread(places.woke, node)
                    place.machine = await places.one(node)
                    if reason := place.machine["reason"] or place.machine["reasons"].get("work"):
                        raise RemoteError("work_refused", reason, 409)
                at = time.monotonic()
                await borrowed.send()
                self.sent.append((store.SEND, place.id, time.monotonic() - at))
                place.borrowed = borrowed
                place.shown.update(state="ready", said="")
                self.changed.set()
                while place.alive:
                    nodes.state(place.id).last_used = time.monotonic()        # 使っている間は、自動で眠らせない
                    await self._turn()
        except RemoteError as exc:
            self._lose(place, str(exc), cut=exc.code in CUT)
        except GitError as exc:
            self._lose(place, f"作業場所を送れません: {exc}")
        except Exception as exc:  # noqa: BLE001 - 1 台の思わぬ失敗で、ほかの機械の仕事まで止めない
            logger.exception("機械へ仕事を配れません machine=%s", place.id)
            self._lose(place, f"思わぬ失敗です（{exc.__class__.__name__}）")

    async def _turn(self) -> None:
        """次に何か変わるまで（変わらなくても、ときどき戻る）。"""
        await asyncio.sleep(0)
        await self._changes(5.0)
        await asyncio.sleep(0.02)

    def _lose(self, place: _Place, reason: str, *, cut: bool = False) -> None:
        """この機械はもう使わない。動かしていた仕事は、それぞれの待ちが失敗して列へ戻る。"""
        if place.alive:
            place.alive, place.cut = False, cut
            place.shown.update(state="lost", said=reason)
            logger.warning("仕事を配る機械を外しました machine=%s", place.id)
        self.changed.set()

    def _alive(self) -> list[_Place]:
        return [place for place in self.places.values() if place.alive]

    def _may(self, place: _Place, row: Row) -> bool:
        """row を place で動かしてよいか。途中で落ちた機械には、ほかに行き先がある間は戻さない。"""
        return self._able(place, row) and (place.id not in row.lost or not any(other.id not in row.lost and self._able(other, row) for other in self._alive()))

    def _able(self, place: _Place, row: Row) -> bool:
        return not choose.lacks(place.machine, row.unit.needs) and self.supplies[row.unit.id] not in place.unable

    def _wanted(self, place: _Place) -> bool:
        return any(self._may(place, row) for row in self.queue)

    def _settle(self) -> None:
        """動かせる機械が無くなった仕事のために代わりの機械を開き、それも無ければ、理由を付けて終わらせる。"""
        def stuck() -> list[Row]:
            return [row for row in self.queue if not any(self._may(place, row) for place in self._alive())
                    or all(place.id in row.lost for place in self._alive())]

        while (rows := stuck()) and (spare := next((one for one in self.standby if any(
                one not in row.lost and not choose.lacks(self.machines[one], row.unit.needs) for row in rows)), "")):
            self.standby.remove(spare)
            self._open(spare)
        # そこでしか動かせない仕事が残ったら、切れた機械を 1 回だけ起こして（眠った・電源が切れた）続ける。断られた機械は開け直さない
        cut = [one for one in self.places.values() if one.cut and not one.alive and one.id not in self.again]
        for place in cut:
            if any(self._able(place, row) for row in stuck()):
                self.again.add(place.id)
                answer = wake.judge(wake.facts(nodes.get(place.id) or {"id": place.id}), *self.by, allowed=self.allowed,      # 名指しの仕事でも、切れた後に起こすのは自動
                                    need="途中で切れて、残りの仕事を動かせる機械がほかにありません")
                if answer.ok:
                    self.need[place.id] = answer.need
                    self.machines[place.id] = {**place.machine, "awake": False}
                    self._open(place.id)
                    continue
                place.shown["said"] += f"。{answer.text}"
                if answer.ask:
                    asked = asks.wake(place.machine, answer, owner=_owner(self.report.job_id))
                    place.shown["said"] += f"。{asks.HOW if asked else node_words.NO_WAKE['declined']}"
        for row in list(self.queue):
            if not any(self._may(place, row) for place in self._alive()):
                self.queue.remove(row)
                whys = [f"{place.shown['name']}: {(choose.lacks(place.machine, row.unit.needs) or '支度を作れませんでした') if place.alive else place.shown['said']}"
                        for place in self.places.values()]
                self._finish(row, row.result if row.tries else Result(state="error", code="no_machine", message=f"動かせる機械がありません（{'、'.join(whys)}）"))

    # ---- 仕事 ----

    def _fill(self, place: _Place) -> None:
        """空いている枠の分だけ、列から仕事を取る。"""
        while place.ready() and self.queue and not place.held():
            row = self._next(place)
            if row is None:
                return
            self.queue.remove(row)
            row.since = time.monotonic()
            row.state, row.machine, row.tries = "preparing", place.id, row.tries + 1
            place.running[row.unit.id] = row
            self._spawn(self._perform(place, row))
            self.changed.set()

    def _next(self, place: _Place) -> Row | None:
        """place が次に取る仕事。空くのを待ってでもほかの機械で動かす方が早く終わる物は、そちらに残す
        （列の順に、いちばん早く終わる機械へ割り当ててみて、いま始められる物を取る）。"""
        running = [row.unit.needs for row in place.running.values()]
        free = {one.id: self._frees(one) for one in self._alive()}
        for row in self.queue:
            able = [one for one in free if self._may(self.places[one], row)]
            if place.id not in able:
                continue
            best = min(able, key=lambda one: free[one][0] + self._length(row, one))
            if best == place.id and choose.fits(place.machine, running, row.unit.needs):
                return row
            heapq.heappush(free[best], heapq.heappop(free[best]) + self._length(row, best))
        return None

    def _frees(self, place: _Place) -> list[float]:
        """枠ごとの、空くまでの秒（起こしている・作業場所を送っている機械は、その残り）。見込みより長くかかっている物は、その分だけまだかかると見る。"""
        now, units = time.monotonic(), [row.unit for row in self.report.rows if self._able(place, row)]
        left = [max(self._length(row, place.id) - (now - row.since), (now - row.since) / 4) for row in place.running.values()]
        count = max(1, choose.slots({**place.machine, "load": 0}, choose.heaviest(place.machine, units))[1]) if units else 1
        opens = 0.0 if place.ready() else max(choose.starts_in(place.machine, self.past) - (now - self.began), (now - self.began) / 4)
        found = left + [max(opens, place.opens_in())] * (count - len(left))
        heapq.heapify(found)
        return found

    def _length(self, row: Row, machine: str) -> float:
        key = (row.unit.name, machine)
        if key not in self.lengths:
            self.lengths[key] = choose.expected(*key, self.past) or choose.UNKNOWN_S
        return self.lengths[key]

    async def _perform(self, place: _Place, row: Row) -> None:
        def on_state(state: str, _detail: str = "") -> None:
            if state in ("preparing", "running") and not row.done and row.state != state:
                row.state = state
                if state == "running":
                    row.began = time.time()
                    place.started(row)
                self.changed.set()

        folder, prepare = self.report.folder / row.unit.id, self._prepares(row.unit)
        try:
            await asyncio.to_thread(_empty, folder)
            place.shown["said"] = "" if place.alive else place.shown["said"]
            if place.here:
                result = await _here(place, self.source, row.unit, prepare, folder, on_state, local_only=self.local_only)
            else:
                assert place.borrowed is not None
                result = await place.borrowed.run(row.unit, prepare, row.tries, folder, on_state)
        except Full as exc:                        # 始まっていない。数えずに列へ戻す
            self._return(place, row, counted=False)
            place.full(exc.retry_after)
        except RemoteError as exc:
            result = Result(state="error", code=exc.code, message=str(exc))
            if exc.code in REFUSED:
                self._ended(place, row, result)
            else:
                self._lose(place, str(exc), cut=exc.code in CUT)
                self._again(place, row, result)
        except Exception as exc:  # noqa: BLE001 - 仕事 1 つの思わぬ失敗で、ほかの仕事まで止めない
            logger.exception("仕事を動かせません machine=%s", place.id)
            self._ended(place, row, Result(state="error", code="internal", message=f"思わぬ失敗です（{exc.__class__.__name__}）"))
        else:
            if result.state == "canceled":         # こちらは頼んでいない。相手の都合で止まった
                result = Result(state="error", seconds=result.seconds, tail=result.tail, code="interrupted", message=result.message or "相手の側で止められました")
            if result.state != "error" or result.code not in AGAIN or self.local_only and row.unit.network != "none":      # 守る資料では、通信の要る仕事はどこでも断られる
                self._ended(place, row, result)
                return
            if result.code == "work_box":
                self._lose(place, result.message or "箱を作れません")
            elif result.code in UNABLE:
                place.unable.add(self.supplies[row.unit.id])
            self._again(place, row, result)

    def _prepares(self, unit: Unit) -> list[Prepare]:
        return list(self.prepare.get(unit.id, ()) if isinstance(self.prepare, Mapping) else self.prepare)

    def _again(self, place: _Place, row: Row, result: Result) -> None:
        """機械の側の失敗。別の機械でもう 1 回だけ動かす。行き先が無ければ、この結果で終わる。"""
        row.lost.add(place.id)
        row.result = result
        if row.unit.network != "none" and result.code not in NOT_STARTED:      # 外へ通信する仕事が、動き出した後かもしれない所で止まった。同じ事が 2 度起きうるので、人に任せる
            self._ended(place, row, result.model_copy(update={"message": f"{result.message}（{ASK_PERSON}）" if result.message else ASK_PERSON}))
        elif row.tries < TRIES:
            self._return(place, row)
        else:
            self._ended(place, row, result)

    def _return(self, place: _Place, row: Row, *, counted: bool = True) -> None:
        place.running.pop(row.unit.id, None)
        row.tries -= not counted
        if self.stopping:                          # 残りはもう動かさない
            row.state = "canceled"
        else:
            row.state, row.machine = "waiting", ""
            self.queue.insert(0, row)
        self.changed.set()

    def _ended(self, place: _Place, row: Row, result: Result) -> None:
        place.started(row)
        place.running.pop(row.unit.id, None)
        place.shown["done"] += 1
        place.shown["seconds"] = round(place.shown["seconds"] + result.seconds, 1)
        self._finish(row, result)

    def _finish(self, row: Row, result: Result) -> None:
        row.state, row.result = result.state, result
        if self.fail_fast and result.state != "passed":
            self.stopping = True
            for other in self.report.rows:
                if not other.done:
                    other.state = "canceled"       # go() が、動いている物を全部の機械で止める
            self.queue.clear()
        self.changed.set()

    # ---- 伝える・残す ----

    def _spawn(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _tell(self) -> None:
        report = self.report
        if not report.ended:
            report.seconds = time.monotonic() - self.began
        if self.job is not None:
            done, names = sum(row.done for row in report.rows), "・".join(place["name"] for place in report.machines.values() if place["state"] != "lost")
            said = next((f"{place['name']}: {place['said']}" for place in report.machines.values() if not report.ended and place["state"] == "opening" and place["said"]), "")
            self.job.set_progress(said or f"{names} で動かしています", done, len(report.rows))
        if self.on_change is not None:
            self.on_change(report)
        if not report.ended and time.monotonic() - self.saved >= SAVE_S and (self.saving is None or self.saving.done()):
            self.saved = time.monotonic()
            self.saving = asyncio.create_task(asyncio.to_thread(_save, report.folder, report.view()))

    def _alone(self) -> float:
        """終わった仕事の秒から、いちばん早く終わる 1 台だけで動かしたときの見込み。"""
        ran = sorted((row.result.seconds for row in self.report.rows if row.state in ("passed", "failed")), reverse=True)
        if not ran:
            return 0.0
        units, found = [row.unit for row in self.report.rows], []
        for place in self.places.values():
            if all(choose.lacks(place.machine, unit.needs) for unit in units):
                continue
            count = choose.slots({**place.machine, "load": 0}, choose.heaviest(place.machine, units))[0]
            found.append(choose.makespan([{"": seconds} for seconds in ran], {"": [0.0] * max(1, min(count, len(ran)))})[0])
        return min(found, default=0.0)

    def _keep(self) -> None:
        seconds = [(row.unit.name, row.machine, row.result.seconds) for row in self.report.rows if row.state == "passed"]
        store.remember(self.source.id, [*self.sent, *seconds])
        _save(self.report.folder, self.report.view())


async def _here(place: _Place, source: Source, unit: Unit, prepare: list[Prepare], folder: Path, on_state: Callable[..., None], *, local_only: bool) -> Result:
    """この機械の箱で動かす。枠は、貸している仕事と同じ所で数える。"""
    from app.work import box, slots
    from app.work.container import surely

    taking = asyncio.to_thread(slots.take, unit.needs, share=float(place.machine["share"]))
    if not (ticket := await surely(taking, lambda taken: taken and slots.give_back(taken))):
        raise Full(BUSY_S)
    try:
        result = await box.run_unit(source.path, source.commit, unit, prepare, folder=folder, local_only=local_only, on_state=on_state)
    finally:
        slots.give_back(ticket)
    result.tail, result.message = plain(result.tail), plain(result.message, 500)
    return result


# ---- 記録 ----

def runs_dir() -> Path:
    return data_dir() / "work" / "runs"


def saved(run_id: str = "") -> list[dict[str, Any]]:
    """前の回の記録（新しい順。run_id があれば、その 1 つ）。動かしていたプロセスがもう無い物は、途中で切れた（state が lost）。"""
    found = []
    for path in runs_dir().glob(f"{run_id if re.fullmatch('w[0-9a-f]{8}', run_id) else 'w*' if not run_id else '-'}/report.json"):
        view = keystore.read_json(path)
        if view.get("state") == "running" and not _carried(view):
            view["state"] = "lost"
        found.append(view)
    return sorted(found, key=lambda view: -float(view.get("started_at") or 0))


def _carried(view: dict[str, Any]) -> bool:
    """記録を書いていたプロセスが、まだいるか。同じ番号の別のプロセス（頼みより後に始まった物）は数えない。"""
    try:
        pid = int(view["pid"])
        return pid > 0 and psutil.Process(pid).create_time() <= float(view["started_at"]) + 5
    except (psutil.Error, KeyError, TypeError, ValueError):
        return False


_over: set[str] = set()                # もう終わったと分かった回（読み直さない）


def going() -> list[dict[str, Any]]:
    """いま動いている回のうち、Job で見せていない物（端末から呼んだ ./deck.sh work・チームの確認・ワークフロー）。

    どのプロセスが動かしていても、記録から分かる。ホームが数秒ごとに読むので、終わった回は 1 度しか読まない。"""
    held = {path.parent.name: path for path in runs_dir().glob("w*/report.json")}
    _over.intersection_update(held)
    found = []
    for run_id in held.keys() - _over:
        view = keystore.read_json(held[run_id])
        if view.get("state") != "running" or view.get("job_id") or not _carried(view):
            _over.add(run_id)
        else:
            found.append(view)
    return sorted(found, key=lambda view: -float(view.get("started_at") or 0))


def _folder(run_id: str) -> Path:
    """この回の記録の置き場。古い回は、ここで片付ける（常駐の掃除を足さない）。"""
    root = runs_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    held = sorted((path for path in root.iterdir() if path.is_dir()), key=lambda path: path.stat().st_mtime, reverse=True)
    for index, path in enumerate(held):
        age = time.time() - path.stat().st_mtime
        if age > KEEP_S or index >= KEEP_RUNS and age > 6 * 3600:
            shutil.rmtree(path, ignore_errors=True)
    folder = root / run_id
    folder.mkdir(mode=0o700)
    return folder


def _empty(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, mode=0o700)


def _save(folder: Path, view: dict[str, Any]) -> None:
    write_json(folder / "report.json", view, indent=None)
