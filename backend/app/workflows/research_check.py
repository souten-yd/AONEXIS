"""書けた文から順に、根拠の文と照らす（設計: docs/design-research-renewal.md §2.2 の 6）。

使い方（組み込みは research_flow.run）:
    checker = Checker(sources, complete, parallel=1, budget_s=90)
    report, metrics = await research_broad.write(..., checker=checker)     # 観点が書けるたびに checker.add() へ渡り、照合が始まる
    outcome = await checker.finish(report, missing_sections=..., ledger=...)   # 「検証の結果」を足した報告と、主張ごとの判定・件数・品質の関門

順番: 1) 数値・物理式・出典の番号の決まり（research_verify._prejudge） 2) 根拠の文だけで言い切れるかの決まり（research_match） 3) 残りだけ LLM（research_judge）。
「条件を落としている」と分かった文には、その条件を足す（add の mend=True の文だけ）。支持以外の判定は、根拠を広く見せてもう 1 度だけ聞く。時間切れは not_checked と記録し、確認済みとして数えない。
"""
from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, NamedTuple

from app.workflows import research_judge as rj
from app.workflows import research_match as rm
from app.workflows import research_numbers as rn
from app.workflows import research_verify as rv
from app.workflows.research_sentences import Point, Shelf, hedged

logger = logging.getLogger("control_deck.deep_research")

WRITE_FIRST, CHECK_AFTER = 0, 1      # 枠を渡す順。照合が書く呼び出しを待たせない
BATCH, WIDE_BATCH = 8, 4             # 1 回に聞く主張の数（1 度目・見直し）
MATCH = "match"                      # 決まりで照合できた主張の by
DROP = ("contradicted", "not_found")      # 本文から外す判定


class Lane:
    """LLM の枠。空きを待つ物が並んだら、order の小さい物から渡す。"""

    def __init__(self, size: int) -> None:
        self.free = max(1, size)
        self._waiting: list[tuple[int, int, asyncio.Future]] = []
        self._count = itertools.count()

    @contextlib.asynccontextmanager
    async def slot(self, order: int = WRITE_FIRST) -> AsyncIterator[None]:
        if self.free:
            self.free -= 1
        else:
            turn = asyncio.get_running_loop().create_future()
            heapq.heappush(self._waiting, (order, next(self._count), turn))
            try:
                await turn
            except asyncio.CancelledError:
                if turn.done() and not turn.cancelled():      # 枠を受け取った直後にやめた
                    self._pass_on()
                raise
        try:
            yield
        finally:
            self._pass_on()

    def _pass_on(self) -> None:
        while self._waiting:
            turn = heapq.heappop(self._waiting)[2]
            if not turn.done():
                turn.set_result(None)
                return
        self.free += 1


class Passed(NamedTuple):
    """確かめられた 1 行。points は支える資料ごとに 1 つの (資料の番号, 文の番号)。根拠の文そのものは checker.shelf.text(資料, 文)。文の番号 0 は「資料だけ」。"""
    section: str
    text: str
    points: list[Point]


def cites(claim: dict) -> list[int]:
    """見せる引用。照合で支えると分かった資料だけにする（分からなかった資料は残す）。"""
    per = claim.get("per_source") or {}
    return [n for n in claim["cited"] if per.get(str(n)) not in DROP] or [*claim["cited"]]


class Checker:
    def __init__(self, sources: list[dict], complete: rj.Complete | None, *, parallel: int = 1, budget_s: float | None = None,
                 emit: Callable[..., None] | None = None) -> None:
        """complete が無ければ決まりだけで見る。budget_s は照合の LLM に使ってよい秒（None は上限なし）。調査の全体の残り時間は left に入れる。"""
        self.shelf, self.complete, self.lane = Shelf(sources), complete, Lane(parallel)
        self.parallel, self.budget_s = max(1, parallel), budget_s
        self.left: Callable[[], float | None] = lambda: None      # 調査の全体の残り秒。工程の持ち主（research_broad.write）が入れ替える
        self.emit = emit or (lambda *a, **k: None)
        self.claims: list[dict] = []
        self.stats = {"atoms": 0, "duplicates": 0, "matched": 0, "batches": 0, "batch_items": 0, "second_looks": 0, "skipped": 0, "joined": 0, "mended": 0, "seconds": 0.0}
        self._first: list[dict] = []      # 照合を待つ主張
        self._again: list[dict] = []      # 広い根拠で聞き直す主張
        self._joins: list[tuple[dict, dict, dict]] = []      # (残す主張, 寄せたい主張, 残す文を寄せたい側の資料と照らす問い)
        self._running: set[asyncio.Task] = set()
        self._ids = itertools.count(1)
        self.stray: list[str] = []      # 本文から消した、番号の無い印

    # ---- 受け取る ----
    def add(self, section: str, items: list[tuple[str, list[Point]]], *, start: bool = True, mend: bool = False) -> list[dict]:
        """(文, 指された文) を主張として受け取り、照合を始める。返す dict は、判定が決まると書き足される（verdict が None のあいだは照合中）。
        start=False は受け取るだけ（次の add・join・settle で始まる）。
        mend=True の文は、照合で見つかった条件（「1 社の 22 件の平均」など）を足して、文そのものを直す。"""
        added = []
        for text, points in items:
            claim = self._new(rj.respelled(self.clean(text), " ".join(self.shelf.text(*p) for p in points), " ".join(str(self.shelf.sources[n - 1].get("snippet") or "") for n in {n for n, _ in points if n <= len(self.shelf.sources)})), points)
            claim.update(section=section, lead=False, mend=mend)
            added.append(claim)
            self.claims.append(claim)
            if claim["verdict"] is None and not self._match(claim):
                self._first.append(claim)
        self.stats["atoms"] = len(self.claims)
        self._say()
        if start:
            self._start()
        return added

    def repeat(self, section: str, claims: list[dict]) -> list[dict]:
        """一覧の行を、冒頭の結論にもそのまま置く。同じ文と同じ資料なので、照合の結果も同じ。"""
        added = [{**c, "id": f"c{next(self._ids)}", "section": section, "lead": True, "dup_of": c["id"], "cited": [*c["cited"]], "points": [*c["points"]]} for c in claims]
        self.claims += added
        self.stats["duplicates"] += len(added)
        self.stats["atoms"] = len(self.claims)
        return added

    def compose(self, section: str, text: str, rows: list[dict]) -> dict:
        """確かめた行をつないで書いた文を、冒頭の結論に置く。rows は、どれも根拠の文で確かめられた行だけ（呼び出し側が選び、行だけで言い切れることも確かめてある）。
        出典は、どの行の物も残す（1 行の分でも落とすと、その行の事実が別の資料の話になる）。"""
        keep = list(dict.fromkeys(n for r in rows for n in cites(r)))
        points = [p for r in rows for p in r["points"] if p[0] in keep]
        cases = [r.get("case") or "" for r in rows]
        text = self.clean(text)
        if (case := next(filter(None, cases), "")) and not rj.CASED.search(text) and ("円" in text or "料金" not in case):      # 行にある「ある医院の料金」を、つないだ文が落とした
            text = rj.mended(text, case if all(cases) else f"{case}を含む") or text
        claim = {**rows[0], "id": f"c{next(self._ids)}", "section": section, "lead": True, "text": text, "verdict": "supported", "cited": keep,
                 "points": list(dict.fromkeys(points)), "per_source": {str(n): "supported" for n in keep}, "from_rows": [r["id"] for r in rows],
                 "reasons": [f"一覧の {len(rows)} 行をつないだ文。もとの行は、それぞれ根拠の文と照合した"]}
        claim.pop("derivation", None)
        self.claims.append(claim)
        self.stats["atoms"] = len(self.claims)
        return claim

    def clean(self, text: str) -> str:
        """番号の無い印（[RD] など。どの資料も指さない）を消した文。件数は finish が記録と報告に書く。"""
        self.stray += rv.STRAY_MARK.findall(text)
        return rv.STRAY_MARK.sub("", text)

    def _new(self, text: str, points: list[Point]) -> dict:
        cited = list(dict.fromkeys(n for n, _ in points))
        claim, usable = rv._prejudge({"id": f"c{next(self._ids)}", "text": text, "cited": cited}, self.shelf.sources)
        claim["points"] = [(n, s) for n, s in points if usable and n in usable and (not s or self.shelf.text(n, s))] or [(n, 0) for n in usable or ()]
        if usable is not None:
            claim["verdict"] = None
        return claim

    def drop(self, claim: dict) -> None:
        """報告に載せないと決めた主張を、照合の列と記録から外す。"""
        for queue in (self.claims, self._first, self._again):
            queue[:] = [c for c in queue if c is not claim]

    def join(self, keep: dict, others: list[dict]) -> None:
        """同じ事実を言う others を keep に寄せる。others の資料の文が keep の文を支えると確かめられた物だけ、settle() の中で出典を keep に付けて others を外す。
        支えない・確かめられない物は、元の行のまま照合する。先に寄せる方を聞くので、寄せられた行の照合の分は増えない。"""
        for c in others:
            for queue in (self._first, self._again):
                queue[:] = [x for x in queue if x is not c]
            near = [(n, s) for n in c["cited"] for s in self.shelf.nearest(n, keep["text"], 2)]
            asked = self._new(keep["text"], list(dict.fromkeys([*c["points"], *near])))
            asked.update(section=c["section"], lead=False, joining=True, mend=False)
            if asked["verdict"] is None and not self._match(asked) and self.complete:
                self._first.append(asked)
            self._joins.append((keep, c, asked))
        self._start()

    def settle_joins(self) -> None:
        """寄せてよいと分かった物を寄せ、残りは元の行の照合へ戻す（settle() が呼ぶ。照合をしない調査では、決まりだけで寄せるために直に呼ぶ）。"""
        joins, self._joins = self._joins, []
        for keep, c, asked in joins:
            backed = [n for n in asked["cited"] if (asked.get("per_source") or {}).get(str(n)) == "supported"]
            told = " ".join(self.shelf.text(n, s + d) for n, s in asked["points"] for d in (-1, 0, 1))
            same = not keep.get("added") or rj.holds(keep["added"], told)      # 後から足した条件は、寄せる資料にも書いてあるときだけ
            if backed and same and asked["verdict"] == "supported" and asked["by"] != "fallback" and keep["verdict"] not in DROP:
                keep["cited"] += [n for n in backed if n not in keep["cited"]]
                keep["points"] += [p for p in asked["points"] if p[0] in backed and p not in keep["points"]]
                keep["per_source"] = {**(keep.get("per_source") or {}), **{str(n): "supported" for n in backed}}
                self._shared(keep)
                self.drop(c)
                self.stats["joined"] += 1
            elif c["verdict"] is None and not self._match(c):
                self._first.append(c)
        self.stats["atoms"] = len(self.claims)

    def _match(self, claim: dict) -> bool:
        """挙げた資料のどれもが、指された文だけで言い切れるときだけ、決まりで照合済みにする。すぐ後の文が断りや条件か、決まりで分かる条件を落としていれば、LLM に見せる。"""
        hit: dict[int, Point] = {}
        if claim.get("mend") and (rj.subjectless(claim["text"]) or any(s and hedged(self.shelf.text(n, s + 1)) for n, s in claim["points"]) or self._lost(claim["text"], [p for p in claim["points"] if p[1]])):
            return False
        for n, s in claim["points"]:
            if s and n not in hit and rm.settled(claim["text"], self.shelf.text(n, s))[0]:
                hit[n] = (n, s)
        if set(hit) != set(claim["cited"]):
            return False
        self._decide(claim, "supported", list(hit.values()), "主張の語と数値が、根拠の文にそのままある", MATCH)
        self.stats["matched"] += 1
        return True

    def passed(self) -> list[Passed]:
        """根拠の文で確かめられた一覧の行（結論・寄せて消えた行・LLM の失敗で粗く見ただけの行は入らない）。表・図の材料に使う。write() の後なら、finish() の前でも後でもよい。"""
        out = []
        for c in self.claims:
            if c["verdict"] == "supported" and c["by"] != "fallback" and not (c["lead"] or c.get("merged") or c.get("removed")):
                per = c.get("per_source") or {}
                spot = {n: s for n, s in reversed(c["points"]) if per.get(str(n)) == "supported"}      # 資料ごとに、先に挙がった文
                out.append(Passed(c["section"], c["text"], [(n, spot[n]) for n in c["cited"] if n in spot]))
        return out

    # ---- 決める ----
    def _decide(self, claim: dict, verdict: str, points: list[Point], reason: str, by: str) -> None:
        backed = {n for n, _ in points}
        per = {n: verdict if n in backed or not backed else "not_found" for n in claim["cited"]} if verdict != "not_checked" else {}
        best = next(iter(points or [p for p in claim["points"] if p[1]]), None)
        quote = self.shelf.quote(*best) if best else None
        rv._finish(claim, {"verdict": verdict, "quote": quote["quote"] if quote and points else "", "reason": reason}, best[0] if best and points else None,
                   rv._tried(self.shelf.sources, {n: str(self.shelf.sources[n - 1].get("snippet") or "") for n in claim["cited"]}), False, per)
        claim["by"] = by
        if verdict == "supported":      # 書き手が指した文より、確かめた文を先に置く
            claim["points"] = list(dict.fromkeys([*points, *claim["points"]]))
            if claim.get("mend"):
                self._single(claim, points)
        claim["evidence"] = quote if verdict != "not_found" else None

    def _single(self, claim: dict, points: list[Point]) -> None:
        """1 つの会社・医院だけの話なら、そう書き足す。確かめた後に足すので、照合の回数は増えない。"""
        claim["text"] = rj.third_person(claim["text"])
        if case := rj.one_case(claim["text"], points or claim["points"], self.shelf):
            claim["case"] = case
            if not rj.CASED.search(claim["text"]):
                claim["text"] = rj.mended(claim["text"], case) or claim["text"]

    def _shared(self, claim: dict) -> None:
        """別の資料も同じ事を言っていたので、1 つだけの話ではなくなった行から、書き足した言葉を外す。"""
        if (case := claim.get("case")) and not rj.one_case(claim["text"], claim["points"], self.shelf):
            claim["text"] = claim["text"].replace(f"、{case}）", "）").replace(f"（{case}）", "")
            claim["case"] = ""

    def _skip(self, claim: dict) -> None:
        rv._skip(claim, self.budget_s)
        best = next((p for p in claim["points"] if p[1]), None)
        claim["evidence"] = self.shelf.quote(*best) if best else None      # 書き手が指した所。確かめてはいない
        self.stats["skipped"] += 1

    def _fall_back(self, claim: dict) -> None:
        """LLM の失敗: 語と数値の一致だけの粗い判定。確認済みとは数えない（by=fallback）。"""
        full = " ".join(str(self.shelf.sources[n - 1].get("snippet") or "") for n in claim["cited"])
        verdict, reason = rv._heuristic(claim, full, full)
        self._decide(claim, verdict, [], reason + rv.FALLBACK_NOTE, "fallback")

    # ---- LLM ----
    def _time(self) -> float | None:
        rooms = [x for x in (None if self.budget_s is None else self.budget_s - self.stats["seconds"], self.left()) if x is not None]
        return min(rooms) if rooms else None

    def stop(self) -> None:
        """途中でやめる: 動いている照合を止め、待っている分も捨てる。"""
        self._first.clear()
        self._again.clear()
        for task in self._running:
            task.cancel()

    def _start(self) -> None:
        if self.complete is None:      # LLM が無いときは、語と数値の一致だけで見る（settle の中で済ませる）
            return
        jobs = -(-len(self._first) // BATCH) + -(-len(self._again) // WIDE_BATCH)
        while len(self._running) < min(self.parallel, jobs):
            task = asyncio.ensure_future(self._work())
            self._running.add(task)
            task.add_done_callback(self._running.discard)

    def _take(self) -> tuple[list[dict], bool]:
        """次に聞く分。1 度目を先に、結論・数値・比較の順（時間切れのとき、大事な文から確かめてあるように）。"""
        queue, size = (self._first, BATCH) if self._first else (self._again, WIDE_BATCH)
        queue.sort(key=lambda c: -rv.claim_priority(c))
        batch = [c for c in queue if c.get("mend") == queue[0].get("mend")][:size]      # 指示が違うので、混ぜて聞かない
        queue[:] = [c for c in queue if not any(c is b for b in batch)]
        return batch, queue is self._again

    async def _work(self) -> None:
        while self._first or self._again:
            async with self.lane.slot(CHECK_AFTER):
                batch, wide = self._take()
                if not batch:
                    return
                await self._ask(batch, wide)
            self._say()

    async def _ask(self, batch: list[dict], wide: bool) -> None:
        room, began = self._time(), time.monotonic()
        questions = [rj.Question(c.get("_mended") or c["text"], c["points"]) for c in batch]
        got: dict[int, rj.Reply] = {}
        late = room is not None and room <= 0
        for _ in range(0 if late else 2):      # 読めない返事・通信の失敗は 1 回だけやり直す
            left = [i for i in range(len(batch)) if i not in got]
            try:
                room = self._time()
                rows = await asyncio.wait_for(rj.ask(self.shelf, [questions[i] for i in left], self.complete, wide=wide, conditions=bool(batch[0].get("mend"))), room)
                got.update({left[k]: v for k, v in rows.items()})
            except asyncio.TimeoutError:
                late = room is not None and time.monotonic() - began >= room - 0.05
                if late:
                    break
            except Exception as exc:  # noqa: BLE001  照合の失敗で調査を止めない
                logger.warning("照合の呼び出しに失敗しました: %s", type(exc).__name__)
            finally:
                self.stats["seconds"] = round(self.stats["seconds"] + (time.monotonic() - began) / self.parallel, 2)
                began = time.monotonic()
            self.stats["batches"] += 1
            if len(got) == len(batch):
                break
        self.stats["batch_items"] += len(batch)
        for i, claim in enumerate(batch):
            if i not in got:
                if wide:      # 1 度目の判定は出ている
                    self._decide(claim, *claim.pop("_was"), "llm")
                elif late:
                    self._skip(claim)
                else:
                    self._fall_back(claim)
                continue
            if claim.get("mend"):
                verdict, points, reason = self._mend(claim, got[i])
            else:
                verdict, points, _ = got[i]
                verdict, reason = rj.after(claim["text"], verdict, points, self.shelf)
            if verdict == "supported":
                points = rj.each(claim["text"], points, self.shelf)
            if wide:
                before = claim.pop("_was")
                claim.pop("_mended", None)
                if rv._RANK[before[0]] > rv._RANK[verdict] and verdict != "contradicted":
                    verdict, points, reason = before
            elif verdict != "supported" and not claim.get("joining"):      # 寄せる問いは聞き直さない（元の行を残せばよい）
                claim["_was"] = (verdict, points, reason)
                against = {n for n, _ in points}
                if verdict == "contradicted" and (rest := [p for p in claim["points"] if p[0] not in against]):
                    # 並べた資料の 1 つとだけ食い違う: その資料を外し、残りの資料で支えられるかを見る
                    claim.update(points=rest, cited=[n for n in claim["cited"] if n not in against], _was=("not_found", [], reason))
                    claim["flags"].append("source_conflict")
                self._again.append(claim)
                self.stats["second_looks"] += 1
                continue
            self._decide(claim, verdict, points, reason, "llm")

    def _lost(self, text: str, points: list[Point]) -> str:
        """LLM を使わずに分かる、文が落とした条件（そのまま足せる形。無ければ空）。"""
        pointed = [rj.whole(self.shelf, *p) for p in points]
        around = " ".join(self.shelf.text(n, s + d) for n, s in points for d in (-1, 0, 1))
        return "、".join(rj.left_out(text, points, self.shelf)[:2]) or rj.dropped_guess(text, " ".join(pointed)) or rj.dropped_rival(text, around) or rj.dropped_setting(text, pointed) \
            or (rj.nameless(text, " ".join(pointed), self.shelf.title(points[0][0])) if points else "")

    def _mend(self, claim: dict, reply: rj.Reply) -> tuple[str, list[Point], str]:
        """落とした条件を文に足し、後の検査を通した (判定, 決め手の文, 理由)。
        根拠の文の言葉で書かれた条件は、そのまま足して支持とする。訳した条件は、足した文で見直しに出し、
        食い違う・書いていないと返らなければ使う（見直しでは、同じ条件か別の条件を挙げて「一部」と答えることが多い。別の条件なら、それも足す）。"""
        tried, was = claim.pop("_mended", ""), claim["text"]
        verdict, points, lack = reply
        if tried:
            for text in (rj.mended(tried, lack), tried) if verdict in ("supported", "partially_supported") else ():
                if text and rj.after(text, "supported", points, self.shelf)[0] == "supported":
                    return self._rewrite(claim, text, points)
            return "partially_supported", points, "条件を落としている"      # 足した条件が合わなかった
        around = " ".join(self.shelf.text(n, s + d) for n, s in points for d in (-1, 0, 1))
        if verdict == "partially_supported" and points and rj.mended(was, lack) == was:      # 挙げた条件は、もう書いてある
            verdict = "supported"
        if verdict == "supported":
            lack = self._lost(was, points)
        elif rj.unseen_figures(lack, " ".join(self.shelf.text(n, s + d) for n, s in points for d in (0, 1))):      # 前の文の日付などを、条件と取り違えた返事
            lack = ""
        text = rj.mended(was, lack) if verdict in ("supported", "partially_supported") and points else ""
        if text and text != was and rj.after(text, "supported", points, self.shelf)[0] == "supported":
            if verdict == "supported" or rj.holds(lack, around):
                return self._rewrite(claim, text, points)
            claim["_mended"] = text
        verdict, reason = rj.after(was, verdict, points, self.shelf)
        return verdict, points, reason or (f"条件を落としている（{lack}）" if lack else "")

    def amend(self, claim: dict, lack: str, point: Point) -> bool:
        """後から見つかった条件（point の文の言葉）を、確かめた行に足す。足せたか。"""
        text = rj.mended(claim["text"], lack) if claim["verdict"] == "supported" and rj.holds(lack, self.shelf.text(*point)) else ""
        points = [*claim["points"], point]
        if text in ("", claim["text"]) or rj.after(text, "supported", points, self.shelf)[0] != "supported":
            return False
        self._rewrite(claim, text, points)
        claim["points"] = list(dict.fromkeys(points))
        return True

    def _rewrite(self, claim: dict, text: str, points: list[Point]) -> tuple[str, list[Point], str]:
        was = claim["text"]
        head = len(os.path.commonprefix([was, text]))
        tail = min(len(os.path.commonprefix([was[::-1], text[::-1]])), len(was) - head)
        claim["added"], claim["text"] = text[head:len(text) - tail].strip("（）、。"), text
        self.stats["mended"] += 1
        return "supported", points, "落としていた条件を、根拠の文から足した"

    async def settle(self) -> None:
        """受け取った主張が全部決まるまで待つ。時間（budget_s・left()）を過ぎた分は not_checked になる。"""
        await self._drain()
        if self._joins:      # 寄せられなかった行は、元の照合へ戻る
            self.settle_joins()
            await self._drain()

    async def _drain(self) -> None:
        while self.complete is None and self._first:
            self._fall_back(self._first.pop())
        while True:
            self._start()
            if not self._running:
                return
            done, _ = await asyncio.wait(set(self._running))
            self._running -= done      # 自分で外す（終わった仕事だけを待つと順番が回らず、後片付けの呼び出しが走らない）
            for task in done:
                task.result()

    def _say(self) -> None:
        total = len(self.claims)
        done = sum(c["verdict"] not in (None, rv.NOT_CHECKED) for c in self.claims)
        self.emit("verify_judge", f"{total} 件の主張を根拠の文と照合しています", claims_done=done, claims_total=total)

    # ---- 仕上げ ----
    def line(self, claim: dict) -> str:
        """報告の 1 行。"""
        cited = cites(claim)
        note = "（推論）" if claim["verdict"] == "inferred" else ""
        if claim["verdict"] == "derived" and (d := claim.get("derivation")):
            note = f"（計算: {d['formula']} = {d['value']} {d['unit']}）"
        text = claim["text"].removesuffix("。")      # 断りは句点の前に置く。後ろに置くと、引用の点検が断りだけを 1 文と数え、同じ印を 2 度付けた
        return f"- {text}{note}{claim['text'][len(text):]}" + "".join(f"[{n}]" for n in cited)

    def prune(self, claims: list[dict]) -> list[dict]:
        """本文に残す主張。食い違う・根拠の文に無いと判定した物は外す（記録は finish が「外した文」に書く）。時間切れの物は残す。"""
        for c in claims:
            c["removed"] = c["verdict"] in DROP and c["by"] != "fallback" or (c["verdict"] == "contradicted")
        return [c for c in claims if not c["removed"]]

    async def finish(self, report: str, *, missing_sections: list[dict] | None = None, ledger: Any = None) -> dict:
        """外すと決めた文が残っていれば行ごと外し、引用を直し、「検証の結果」を足す。LLM は使わない。"""
        from app.knowledge import research
        from app.workflows import deep_research as dr
        from app.workflows import research_citations as rc
        from app.workflows import research_quality as rq
        from app.workflows import research_units as ru

        await self.settle()
        count = len(self.shelf.sources)
        issues = rv.citation_issues(report, count, self.stray)
        self.prune(self.claims)
        lines = report.split("\n")
        for c in self.claims:
            row = self.line(c)
            if c["removed"] and row in lines:
                lines.remove(row)
        out = "\n".join(lines)
        for c in self.claims:      # fix_citations が主張の文を探すための番号
            spans = research.sentence_spans(self.line(c))
            c["sid"] = research.claim_id(spans[-1][1]) if spans else ""
        out, audit = rc.fix_citations(out, self.claims, count)
        spots, at = {}, 0
        for line in out.split("\n"):
            spots.setdefault(re.sub(r"\[\d+\]", "", line), at)
            at += len(line) + 1
        sentences = research.sentence_spans(out)
        for c in self.claims:
            row = re.sub(r"\[\d+\]", "", self.line(c))
            c["at"] = spots.get(row, -1)
            if c["at"] >= 0:      # 保存する側（knowledge/research）は本文の全体を文に分ける。同じ文から番号を作り、結べるようにする
                last = max((k for k, (begin, _) in enumerate(sentences) if begin <= c["at"] + len(row) - 1), default=None)
                c["sid"] = c["sid"] if last is None else research.claim_id(sentences[last][1])
        dropped = [c for c in self.claims if c["removed"]]
        kept = [c for c in self.claims if not c["removed"] and not c.get("merged")]      # 本文にある文
        counts, health = rv.verdict_counts(self.claims), rv.llm_health(self.claims)
        findings = [f.as_dict() for s in rn.split_sentences(out) for f in rn.check_sentence(s) if f.severity in ("major", "minor")]
        conflicts = rn.find_inconsistencies(rn.split_sentences(out))
        gate = rv.quality_gate(kept, conflicts, findings, fixed=[c for c in dropped if c["verdict"] == "contradicted"], health=health, citation=issues,
                               not_checked=counts[rv.NOT_CHECKED], missing_sections=missing_sections)
        suspects = ru.unit_suspects(out, self.shelf.sources)
        self.stats["scope"] = {"sentences": len(kept), "unchecked_sentences": 0, "lead_end": 0}
        removed = [{"id": c["id"], "text": c["text"][:160], "numbers": [q.text for q in rn.extract_quantities(c["text"])], "method": "delete",
                    "verdict": c["verdict"], "reason": (c["reasons"] or [""])[-1][:200], "researched": []} for c in dropped]
        unchecked = rq.unchecked_numeric(kept)
        out = "\n\n".join([out.rstrip(), self._result(kept, removed, counts, health, issues, audit, suspects, gate)])
        if gate["status"] == "unverified":
            out = "> 未検証: LLM の照合が全部失敗したため、このレポートは検証できていません。\n\n" + out
        elif gate["status"] == "needs_review":
            out = rv.review_banner(gate["blockers"]) + out
        return {"report": out, "claims": self.claims, "gate": gate, "counts": counts, "sources": self.shelf.sources,
                "budget": ledger.snapshot() if ledger else None, "internal_conflicts": conflicts, "stats": self.stats, "health": health,
                "citation_issues": issues, "removed_numbers": removed, "unchecked_numbers": len(unchecked), "citation_audit": audit, "citation_stage": dr._citation_view({"claims": self.claims}),
                "unsupported_claims": [], "unit_suspects": suspects, "quality": rq.report_metrics(out.split("\n## 検証の結果")[0], count, self.claims)}

    def _result(self, kept: list[dict], removed: list[dict], counts: dict, health: dict, issues: dict, audit: dict, suspects: list[dict], gate: dict) -> str:
        """「検証の結果」の章。確かめられなかった物を、確かめた物に混ぜない。"""
        open_ = [c for c in kept if c["verdict"] in (rv.NOT_CHECKED, "unverifiable") or c["by"] == "fallback"]
        rows = ["## 検証の結果", "",
                f"主張 {len(self.claims)} 件を引用先の本文と照合した結果です。確認済みの事実（supported・derived）{counts['supported'] + counts['derived']} 件・"
                f"一部だけ支持 {counts['partially_supported']} 件・推論 {counts['inferred']} 件・根拠が見当たらない {counts['not_found']} 件・"
                f"本文未取得 {counts['unverifiable']} 件・誤りと判定 {counts['contradicted']} 件"
                + (f"・時間の予算超過で未検証 {counts[rv.NOT_CHECKED]} 件" if counts[rv.NOT_CHECKED] else "") + "。", "",
                f"全 {len(kept)} 文のうち、照合できたのは {len(kept) - len(open_)} 文です。残り {len(open_)} 文は未照合です。", ""]
        if health["fallback"]:
            rows += [f"LLM の判定に失敗して LLM なしの判定になった主張が {health['fallback']} 件（LLM の照合が要った {health['needed']} 件中）あります。"
                     "その判定は語・数値の一致だけで粗いので、確認済みとして扱わないでください。", ""]
        if open_:
            rows += ["まだ確かめていない文（確認済みとは見なさないでください）:", *(f"- {c['text'][:120]}" for c in open_[:12]), ""]
        partial = [c for c in kept if c["verdict"] == "partially_supported" and c["by"] != "fallback"]
        if partial:
            rows += ["一部だけ根拠の文で確かめられた文（条件・対象を出典で確かめてください）:", *(f"- {c['text'][:120]}" for c in partial[:12]), ""]
        if removed:
            rows += [f"### 外した文（根拠の文と合わなかったため本文から除いた {len(removed)} 件）", "",
                     *(f"- 「{r['text'][:90]}」（{'根拠と食い違う' if r['verdict'] == 'contradicted' else '根拠が見当たらない'}）" for r in removed[:30]), ""]
        if issues["total"]:
            rows += [f"出典の番号が壊れている箇所が {issues['total']} 件（英字の印 {issues['letter']}・範囲外 {issues['out_of_range']}）ありました。英字の印は本文から外しました。", ""]
        if audit["removed"]:
            rows += [f"文を支えていない引用を {audit['removed']} 件外しました。", ""]
        if suspects:
            rows += [f"### 単位・用語の疑い（決まりによる検査。数値は直していません・{len(suspects)} 件）", "",
                     *(f"- [{u['kind']}] 「{u['sentence'][:60]}」: {u['detail']}" for u in suspects[:20]), ""]
        if gate["status"] != "passed":
            rows += ["### 要確認（このレポートは確定していません）", "", *(f"- [{b['kind']}] {b['detail']}" for b in gate["blockers"][:10]), ""]
        return "\n".join(rows).rstrip()
