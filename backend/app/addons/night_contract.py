"""夜の判断（night_judge）で外のモデルへ渡してよい物と、どのモデルからも受け取ってよい答えの約束。通信はしない。

- 外へ渡せるのは NightFacts だけ。中身は決まった語・真偽・小さな数で、文を入れる欄が無い（2026-12-28 利用者。拡張機能の message は
  自由な文なので、氏名・金額・資料の名前・URL・鍵が混ざらない保証が無い。長さを切っても守りにならない）。
- 答えは、起こす・様子を見る と、下の表にある理由の語だけを受け取る。画面と通知に出す日本語はこの表の文で、モデルの書いた文は使わない。
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

REASONS: dict[str, dict[str, str]] = {
    "wake": {"held_at_risk": "止まっている間に困る預かり物があります",
             "needs_owner": "持ち主が直さないと戻りそうにありません",
             "not_recovering": "時間がたっても戻りません"},
    "wait": {"may_recover": "自然に戻りそうです",
             "enough_margin": "預かり物に余裕があります",
             "morning_is_fine": "朝に直しても間に合います"},
}
ANSWER = """答えは JSON 1 つだけ。前後に何も書かないでください: {"decision": "wake", "reason": "理由の語"} または {"decision": "wait", "reason": "理由の語"}
理由の語は、次から 1 つだけ選びます。
""" + "\n".join(f"- {decision}: " + "、".join(f"{code}（{text}）" for code, text in codes.items()) for decision, codes in REASONS.items())

OUTSIDE_SYSTEM = f"""あなたは夜の当番です。持ち主は寝ています。常駐プログラムの役目が止まりました。いま起こす（wake）か、起こさずに様子を見る（wait）かを決めてください。できるのはこの 2 つだけです。
渡される JSON の読み方:
- trouble: service_unreachable = つながらない（一時的な途切れで、自然に戻ることが多い）。service_not_running = 自分から「役目が止まった」と伝えてきた（自然には戻りにくい）
- holding: true = 止まっている間に困る預かり物がある
- stopped_for: 止まってからの長さ
- wakes_in: 持ち主が起きるまでの長さ（unknown は分からない）
- waited: これまでに「様子を見る」と決めた回数（3 は 3 回以上）
落ちたプログラムは自動で起動し直されます。10 分たっても戻っていないなら、自動では直っていません。
wait なら、約 10 分後にもう一度聞かれます。待てるのは合わせて 30 分までです。
目安: holding が false なら wait。つながらないだけで 10 分たっていなければ wait。holding が true で 10 分たっても戻らないなら wake。迷ったら、holding が true のときは wake。
{ANSWER}"""

StoppedFor = Literal["under_10_minutes", "10_to_20_minutes", "20_to_30_minutes", "over_30_minutes"]
WakesIn = Literal["unknown", "under_1_hour", "1_to_3_hours", "3_to_6_hours", "over_6_hours"]


class NightFacts(BaseModel):
    """外のモデルへ渡す全部。欄を足すときは、決まった語か小さな数にする（str の欄を作らない。試験が見張る）。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    trouble: Literal["service_not_running", "service_unreachable"]
    holding: bool
    stopped_for: StoppedFor
    wakes_in: WakesIn
    waited: int = Field(ge=0, le=3)


def _band(value: float, bands: tuple[tuple[float, Any], ...], over: Any) -> Any:
    return next((name for limit, name in bands if value < limit), over)


def facts(*, trouble: str, holding: bool, stopped_seconds: float, morning: int | None, waited: int) -> NightFacts:
    """区分へ丸める。知らない理由の語は ValidationError（外へは送らない）。"""
    return NightFacts(
        trouble=trouble, holding=holding, waited=min(max(waited, 0), 3),
        stopped_for=_band(stopped_seconds / 60, ((10, "under_10_minutes"), (20, "10_to_20_minutes"), (30, "20_to_30_minutes")), "over_30_minutes"),
        wakes_in="unknown" if morning is None else _band(
            morning, ((60, "under_1_hour"), (180, "1_to_3_hours"), (360, "3_to_6_hours")), "over_6_hours"))


def outside_messages(given: NightFacts) -> list[dict[str, str]]:
    """外へ送る文の全部。型を通さずに作った値（model_construct など）も、ここでもう一度確かめて断る。"""
    if type(given) is not NightFacts:
        raise TypeError("外のモデルへ渡せるのは NightFacts だけです")
    checked = NightFacts.model_validate(dict(given.__dict__))
    return [{"role": "system", "content": OUTSIDE_SYSTEM}, {"role": "user", "content": checked.model_dump_json()}]


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("答えの形が違います")
    return dict(pairs)


def parse(text: object) -> tuple[bool, str]:
    """答え → （起こすか, 理由の語）。約束と少しでも違えば ValueError（当て推量で「様子を見る」にしない）。文は例外にも入れない。"""
    if not isinstance(text, str) or len(text) > 20_000:
        raise ValueError("答えの形が違います")
    body = re.sub(r"\A\s*<think>.*?</think>", "", text, flags=re.S).strip()
    if fenced := re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", body, flags=re.S):
        body = fenced[1]
    try:
        doc = json.loads(body, object_pairs_hook=_no_repeats)
    except (ValueError, RecursionError):
        raise ValueError("答えの形が違います") from None
    if not isinstance(doc, dict) or set(doc) != {"decision", "reason"} or not all(isinstance(v, str) for v in doc.values()) \
            or doc["reason"] not in REASONS.get(doc["decision"], {}):
        raise ValueError("答えの形が違います")
    return doc["decision"] == "wake", doc["reason"]
