"""どの機械で動かすかの選び方（約束は docs/distributed-work.md の 1 節）。

通信も時計も持たない: 機械の姿（machines.py）・設定（store.Setting）・前の秒だけから決めるので、同じ入力なら同じ答えになる。
外した機械には、画面に出せる理由を必ず付ける。
"""
from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from app.models_mgmt import node_words
from app.placement import wake
from app.placement.store import SEND, Setting
from app.work.units import Needs

UNKNOWN_S = 60.0                   # 前に動かしたことの無い仕事の長さ
SEND_S = 5.0                       # 前に送ったことの無い機械へ、作業場所を用意する長さ
WAKE_S = 60.0                      # 前に起こしたことの無い機械が、起きるまで
WAIT_S = 60.0                      # 埋まっている枠が空くまで
WORTH = 0.85                       # 並べるのは、1 台のときのこの割合より早く終わるときだけ
WORTH_S = 3.0
GROUPS = {"check": "work", "run": "work", "team": "teams"}
OS_NAMES = {"linux": "Linux", "mac": "Mac"}
DENIED = {"work": "コマンドを動かす許可がありません", "teams": "チームを任せる許可がありません", "addons": "この拡張機能を貸していません"}
NOT_HERE = "この拡張機能は、この機械に入っていません"


class By(NamedTuple):
    """だれの頼みか（起こしてよいかは placement/wake.py の表が決める）。want は「休んでいる機械」の設定（選んでいなければ None）。"""
    who: str = wake.PERSON
    want: str | None = None
    way: str = wake.WORK


class Task(NamedTuple):
    """選ぶのに要る、仕事 1 つの名前と要る物（units.Unit をそのまま渡してもよい）。"""
    name: str = ""
    needs: Needs = Needs()


@dataclass
class Choice:
    machines: list[str]                  # 使う機械（先に使う順）。空なら、使える機械が無い
    spread: str                          # one（1 台で）| many（並べて）
    why: str
    refused: dict[str, str]              # 外した機械 → 理由
    standby: list[str] = field(default_factory=list)     # 使えるが、使わない機械（動かしている機械が落ちたときの代わり）
    seconds: float = 0                   # 終わるまでの見込み
    ask: dict[str, wake.Answer] = field(default_factory=dict)      # 人がよいと言えば、起こして使う機械（起こす前に聞く決まりのとき）
    need: dict[str, str] = field(default_factory=dict)   # 眠っているゲームの機械 → そこが要る訳


def group(kind: str) -> str:
    return "addons" if kind.startswith("addon:") else GROUPS.get(kind, "work")


def reserve_gb(machine: Mapping[str, Any]) -> float:
    """配る仕事に使わずに残すメモリ。"""
    return max(2.0, 0.1 * float(machine.get("memory_total_gb") or 0))


def slots(machine: Mapping[str, Any], needs: Needs) -> tuple[int, int]:
    """(枠の数, いま空いている枠)。"""
    cores = float(machine.get("cores") or 1)
    busy = int((machine.get("slots") or {}).get("busy") or 0) if machine["awake"] else 0
    most = max(1, int(cores * float(machine.get("share") or 1) / needs.cores)) if needs.cores <= cores else 0
    memory = float((machine.get("memory_free_gb") if machine["awake"] else machine.get("memory_total_gb")) or 0)
    free = max(0, min(most - busy, int((memory - reserve_gb(machine)) / needs.memory_gb)))
    if machine["awake"] and float(machine.get("load") or 0) > cores:       # 混んでいる。増やさず、その機械が入れ替えてよいと答えた数まで。1 つも動いていなければ、1 つだけ動かす
        free = min(free, max(0 if busy else 1, int((machine.get("slots") or {}).get("total") or 0) - busy))
    return busy + free, free


def _refusal(machine: Mapping[str, Any], kind: str, tasks: Sequence[Any], setting: Setting, *, local_only: bool, unsendable: str) -> str:
    where, allows = group(kind), machine.get("allows") or {}
    if setting.mode == "fixed" and machine["id"] not in setting.machines:
        return "選んだ機械だけで動かす設定です"
    if not (kind.partition(":")[2] in (allows.get("addons") or []) if where == "addons" else allows.get(where)):
        return str(machine.get("reason") or (machine.get("reasons") or {}).get(where) or (NOT_HERE if machine["here"] and where == "addons" else DENIED[where]))
    if reason := machine.get("reason") or (machine.get("reasons") or {}).get(where):
        return str(reason)
    if local_only and not machine["hand"]:
        return "手元の機械として扱われていないため、守る資料を渡せません"
    if unsendable and not machine["here"]:
        return unsendable
    if not machine["awake"] and not machine["wakeable"]:
        return f"応答しません（{node_words.NO_WAKE['unwakeable']}）"
    if where != "work":
        return ""
    reasons = [lacks(machine, task.needs) for task in tasks]
    if all(reasons):
        return reasons[0]
    if not slots(machine, heaviest(machine, tasks))[0]:
        return f"いま空いているメモリが足りません（空き {float(machine.get('memory_free_gb') or 0):.1f} GB）"
    return ""


def lacks(machine: Mapping[str, Any], needs: Needs) -> str:
    """その機械に無い物（空き具合は見ない）。あれば、仕事はここでは動かせない。"""
    if needs.os and machine.get("os") != needs.os:
        return f"{OS_NAMES[needs.os]} が要ります"
    if missing := [name for name in needs.tools if name not in (machine.get("tools") or {})]:
        return f"{'・'.join(missing)} がありません"
    if needs.cores > float(machine.get("cores") or 0):
        return f"CPU が足りません（{needs.cores:g} 個要ります）"
    if needs.memory_gb > float(machine.get("memory_total_gb") or 0) - reserve_gb(machine):
        return f"メモリが足りません（{needs.memory_gb:g} GB 要ります）"
    return ""


def heaviest(machine: Mapping[str, Any], tasks: Sequence[Any]) -> Needs:
    able = [task.needs for task in tasks if not lacks(machine, task.needs)]
    return Needs(cores=max(needs.cores for needs in able), memory_gb=max(needs.memory_gb for needs in able))


def fits(machine: Mapping[str, Any], running: Sequence[Needs], needs: Needs) -> bool:
    """もう running を動かしている機械で、needs を足して始めてよいか（数え方は slots と同じ。machine は、始める前に見た姿）。何も動いていなければ 1 つは動かす。"""
    if not running:
        return True
    cores = float(machine.get("cores") or 1) * float(machine.get("share") or 1) - int((machine.get("slots") or {}).get("busy") or 0)
    memory = float(machine.get("memory_free_gb") or 0) - reserve_gb(machine)
    return sum(one.cores for one in running) + needs.cores <= cores and sum(one.memory_gb for one in running) + needs.memory_gb <= memory


def expected(name: str, machine: str, past: Mapping[tuple[str, str], float]) -> float:
    """仕事の長さの見込み。その機械で動かしたことが無ければ、ほかの機械の平均。どこでも無ければ 0。"""
    if (name, machine) in past:
        return past[name, machine]
    known = [seconds for (other, _machine), seconds in past.items() if other == name]
    return sum(known) / len(known) if known else 0.0


def starts_in(machine: Mapping[str, Any], past: Mapping[tuple[str, str], float]) -> float:
    """最初の 1 つを始められるまで（起こす・作業場所を送る）。"""
    return (0 if machine["awake"] else float(machine.get("wake_s") or WAKE_S)) + (0 if machine["here"] else past.get((SEND, machine["id"]), SEND_S))


def makespan(lengths: Sequence[Mapping[str, float]], machines: Mapping[str, Sequence[float]]) -> tuple[float, dict[str, int]]:
    """枠の空いた機械が次を取りに行くときの (終わるまでの秒, 機械ごとの仕事の数)。

    lengths は仕事ごとの {動かせる機械: 秒}（長い順に渡す）、machines は機械ごとの、枠が空く時刻の並び。動かせない仕事が混ざれば無限大。"""
    free = {machine: sorted(at) for machine, at in machines.items() if at}
    counts, last = dict.fromkeys(machines, 0), 0.0
    for length in lengths:
        able = [one for one in free if one in length]
        if not able:
            last = float("inf")
            continue
        machine = min(able, key=lambda one: free[one][0] + length[one])
        end = heapq.heappop(free[machine]) + length[machine]
        heapq.heappush(free[machine], end)
        counts[machine] += 1
        last = max(last, end)
    return last, counts


def in_order(tasks: Sequence[Any], past: Mapping[tuple[str, str], float]) -> list[Any]:
    """先に出す順（長い順。長さの分からない仕事は頼まれた順のまま、分かる物の平均の所へ）。"""
    known = [seconds for seconds in (expected(task.name, "", past) for task in tasks) if seconds]
    usual = sum(known) / len(known) if known else 0.0
    return sorted(tasks, key=lambda task: -(expected(task.name, "", past) or usual))


def choose(machines: Sequence[Mapping[str, Any]], tasks: Sequence[Any], setting: Setting, *, kind: str = "run", local_only: bool = False,
           unsendable: str = "", past: Mapping[tuple[str, str], float] | None = None, by: By = By()) -> Choice:
    """tasks を動かす機械。unsendable は、作業場所をほかの機械へ送れない理由（あれば、この機械だけ）。"""
    past = past or {}
    tasks = in_order(tasks or [Task()], past)
    refused, usable, asks, last = {}, [], {}, []
    for machine in machines:
        if reason := _refusal(machine, kind, tasks, setting, local_only=local_only, unsendable=unsendable):
            refused[machine["id"]] = reason
        elif not (answer := _wakes(machine, setting, by)).ok:
            refused[machine["id"]] = node_words.say(machine.get("rest") or "silent", answer.text)
            if answer.code in ("games", "unsure") and by.who == wake.PERSON:
                last.append(machine)
            elif answer.ask:
                asks[machine["id"]] = answer
        else:
            usable.append(machine)
    if setting.mode == "fixed":
        refused |= {one: "登録が消えています" for one in setting.machines if one not in {machine["id"] for machine in machines}}
    names = {machine["id"]: machine["name"] for machine in machines}
    found = _among(usable, tasks, setting, kind=kind, past=past, refused=refused, names=names)
    if not found.machines:
        found.ask = dict(asks)
    elif held := [machine for machine in machines if machine["id"] in asks and asks[machine["id"]].code == "ask"]:          # 手元で続けられる。起こせば使う機械だけを聞く
        better = _among([*usable, *held], tasks, setting, kind=kind, past=past, refused=refused, names=names)
        found.ask = {one: asks[one] for one in better.machines if one in asks}
    for machine in last:                 # ゲームをする機械は最後。起きている機械と、先に起こす（聞く）機械で足りるなら、起こしも聞きもしない
        one, pool = machine["id"], [*usable, *(other for other in machines if other["id"] in asks)]
        need = wake.CHOSEN if setting.mode == "fixed" and one == setting.machines[0] else _need(machine, pool, tasks, setting, kind=kind, past=past, refused=refused, names=names)
        if not need:
            continue
        found.need[one], answer = need, _wakes(machine, setting, by, need)
        if answer.ok:
            usable.append(machine)
            del refused[one]
            better = _among(usable, tasks, setting, kind=kind, past=past, refused=refused, names=names)
            better.why, better.ask, better.need = f"{better.why}。{names[one]} を使う訳: {need}", found.ask, found.need
            found = better
            continue
        refused[one] = node_words.say(machine.get("rest") or "silent", answer.text)
        if answer.ask and (answer.code == "ask" or not found.machines):
            found.ask[one] = answer
    return found


def _need(machine: Mapping[str, Any], pool: Sequence[Mapping[str, Any]], tasks: Sequence[Any], setting: Setting, *, kind: str,
          past: Mapping[tuple[str, str], float], refused: dict[str, str], names: Mapping[str, str]) -> str:
    """眠っているゲームの機械が要る訳の 1 文（要らなければ空）。pool は、起きている機械と先に起こす機械。"""
    def among(rows: Sequence[Mapping[str, Any]]) -> Choice:
        return _among(rows, tasks, setting, kind=kind, past=past, refused=refused, names=names)

    if not pool:
        why = next((f"{names[one]}: {reason}" for one, reason in refused.items() if one != machine["id"] and one in names), "")
        return f"起きている機械では出来ません（{why}）" if why else "ほかに使える機械がありません"
    now, better = among(pool), among([*pool, machine])
    if machine["id"] not in better.machines:
        return ""
    if not now.machines:
        return "1 台で全部を動かせる機械が、ほかにありません"
    if group(kind) != "work":
        return ""
    if missing := next((lacks(pool[0], task.needs) for task in tasks if all(lacks(one, task.needs) for one in pool) and not lacks(machine, task.needs)), ""):
        return f"起きている機械では動かせない仕事があります（{names[pool[0]['id']]}: {missing}）"
    free = sum(slots(one, heaviest(one, tasks))[1] for one in pool)
    if free < (1 if setting.spread == "one" else len(tasks)) and all(expected(task.name, "", past) for task in tasks) and (          # 長さの分からない仕事では、早いと言えない
            better.seconds < now.seconds * WORTH and now.seconds - better.seconds > WORTH_S):
        return f"ほかの機械は埋まっていて、起こす時間を足しても早く終わります（約 {now.seconds:.0f} 秒 → 約 {better.seconds:.0f} 秒）"
    return ""


def _wakes(machine: Mapping[str, Any], setting: Setting, by: By, need: str = "") -> wake.Answer:
    if machine["awake"]:
        return wake.Answer(True)
    return wake.judge(wake.Facts(**machine.get("facts") or {}), by.who, by.want, by.way, named=setting.mode == "fixed", allowed=setting.wake, need=need)


def _among(usable: Sequence[Mapping[str, Any]], tasks: Sequence[Any], setting: Setting, *, kind: str, past: Mapping[tuple[str, str], float],
           refused: dict[str, str], names: Mapping[str, str]) -> Choice:
    """使える機械の中から選ぶ。"""
    if not usable:
        return _nowhere("使える機械がありません", refused, setting, names)

    counted = group(kind) == "work"

    def frees(machine: Mapping[str, Any]) -> list[float]:
        (total, free), start = slots(machine, heaviest(machine, tasks)) if counted else (1, 1), starts_in(machine, past)
        return [start + (0 if n < free else WAIT_S) for n in range(min(total, len(tasks)))]

    lengths = [{machine["id"]: expected(task.name, machine["id"], past) or UNKNOWN_S for machine in usable if not (counted and lacks(machine, task.needs))}
               for task in tasks]
    opens = {machine["id"]: frees(machine) for machine in usable}
    alone = {one: makespan(lengths, {one: opens[one]})[0] for one in opens}
    if setting.mode == "fixed":
        order = [one for one in setting.machines if one in opens]
        first = next((one for one in order if alone[one] < float("inf")), "")
    else:
        order = sorted(opens, key=lambda one: (opens[one][0], sum(row.get(one, 0) for row in lengths)))
        first = min(order, key=alone.__getitem__)
        first = first if alone[first] < float("inf") else ""
    together, counts = makespan(lengths, opens)
    if len(order) > 1 and len(tasks) > 1 and setting.spread != "one":
        used = order if setting.spread == "many" else [one for one in order if counts[one]]
        if setting.spread == "many" or not first or len(used) > 1 and together < alone[first] * WORTH and alone[first] - together > WORTH_S:
            compared = f"{names[first]} だけなら約 {alone[first]:.0f} 秒、並べて" if first else ""
            why = f"{len(used)} 台に並べます（{compared}約 {together:.0f} 秒の見込み）" if together < float("inf") else f"{len(used)} 台に並べます（動かせない仕事があります）"
            return Choice(used, "many", why, refused, [one for one in order if one not in used], together)
    awake = {machine["id"]: machine["awake"] for machine in usable}
    if counted and setting.mode == "auto" and setting.spread != "one" and len(tasks) > 1 and first and not awake[first] and (
            ready := [one for one in order if awake[one] and any(one in row for row in lengths)]):
        return Choice([*ready, first], "many", f"{names[first]} が起きるのを待つ間も、{'・'.join(names[one] for one in ready)} で進めます（約 {together:.0f} 秒の見込み）",
                      refused, [one for one in order if one != first and one not in ready], together)
    if not first and setting.spread == "one" and together < float("inf"):
        return _nowhere("1 台で全部を動かせる機械がありません", refused, setting, names)
    first = first or order[0]
    if setting.mode == "fixed":
        why = "選んだ機械です" if first == setting.machines[0] else "選んだ順で、最初に使える機械です"
    else:
        why = "使える機械はここだけです" if len(order) == 1 else "いちばん早く終わる見込みの機械です"
    return Choice([first], "one", why, refused, [one for one in order if one != first], alone[first])


def _nowhere(what: str, refused: dict[str, str], setting: Setting, names: Mapping[str, str]) -> Choice:
    asked = [one for one in refused if setting.mode == "auto" or one in setting.machines]
    return Choice([], "one", what + (f"（{'、'.join(f'{names.get(one, one)}: {refused[one]}' for one in asked)}）" if asked else ""), refused)
