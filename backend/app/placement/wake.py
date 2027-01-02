"""寝ている機械を起こしてよいか（表 1 つ。約束は docs/design-one-computer.md の 3.1）。

起こす道（会話と割り当ての AI・重い仕事の裏起こし・コマンドと試験・Nexarch のチーム・借りた Add-on・Add-on の頼み・予約・控えの写し）は、全部 judge に聞く。
judge は通信も時計も持たない。機械の様子は facts が集める。実際に起こすのは models_mgmt/node_wake.py。

| だれの頼みか | 起こすか（設定を選んだ後） |
|---|---|
| PERSON 人が待っている | 設定「休んでいる機械」（prefs.wake）。機械ごとの「この機械は自動で起こさない」（keep_asleep）なら聞く |
| BOOKED 予約で動くコマンドと Add-on・予約の中の OpenCode の AI の頼み・控えの写し | 起こす（設定でも keep_asleep でも止めない） |
| ADDON Add-on の頼み | 人と同じ設定と keep_asleep に従う。聞けないので、起こすのは「自動で起こす」のときだけ。Add-on 1 つで 1 日 ADDON_LIMIT 回まで（人の頼みの分を使い切らない） |
| BACKGROUND 背景 | 起こさない |

人が「起こす」を押した回は、ここに聞かない（いつも起こす。settings.manage の人だけ）。「起こさずに」と頼まれた回（prefs.SKIP）は、だれの頼みでも起こさず、起きるのを待たず、聞きもしない。

- ゲームをする機械と、まだ分からない機械は、最後に使う。起こすのは、PERSON の仕事に要る訳（need の 1 文）があるときだけ:
  人がその機械を選んだ（コマンド・チーム・借り先・用途の割り当て）、起きている機械でも先に起こす機械でも出来ない、どれも埋まっていて、起こす時間を足してもはっきり早い
  （訳を出すのは choose・lone・auto_spread と、決まった相手に頼む所）。設定と keep_asleep には、ほかの機械と同じに従う。
- 機械ごとの切り替え「休んでいたら自動で起こす」は 1 つ（on）。設定を選んだ後は keep_asleep の逆で、人が入から切にした機械（auto_wake_off）も切とみなす。選ぶ前は auto_wake。
- BOOKED は利用者が決めた仕事なので、まだ分からない機械も起こす。ゲームをする機械は起こさない。
- 回数は機械ごとに 1 日 policy.DAILY_LIMIT 回の 1 本。どの道で起こした回も数える。起きなかった回は別に数え、同じ回数まで（人が電源を入れれば忘れる）。
  上限は、人の答え（「はい」）でも越えない。
- 設定を選ぶまでは、道（way）ごとに前の版のとおりで、訳も見ない（_before）。回数だけは、はじめからこの 1 本。
"""
from __future__ import annotations

import time
from typing import Any, NamedTuple

from app.models_mgmt import node_wake, node_words, nodes
from app.placement import prefs
from app.power import policy

PERSON, BOOKED, ADDON, BACKGROUND = "person", "booked", "addon", "background"
LLM, HEAVY, WORK, BORROW, WANT = "llm", "heavy", "work", "borrow", "want"      # 道: 会話と割り当ての AI / 重い仕事の裏起こし / コマンド・試験・チームを選ぶ / 決まった相手に頼む / Add-on の頼み

ADDON_LIMIT = 4                        # Add-on 1 つが、全部の機械を合わせて 1 日に起こせる回数
CHOSEN = "行き先に選ばれている機械です"  # 人がその機械を選んだ。それだけで、ゲームをする機械が要る訳になる


class Facts(NamedTuple):
    """機械 1 台の、起こしてよいかに効く事。"""
    wakeable: bool = True              # 起こす設定がある
    waking: bool = False               # いま起こしている
    failing: bool = False              # さっき起こせなかったので、控えている
    games: bool | None = False         # ゲームをする機械か（None = まだ分からない）
    auto: bool = False                 # 機械ごとの「休んでいたら自動で起こす」（設定を選ぶ前だけ見る）
    kept: bool = False                 # 機械ごとの「この機械は自動で起こさない」（設定を選んだ後だけ見る）
    count: int = 0                     # この 24 時間に起こした回数
    missed: int = 0                    # この 24 時間に、合図を送っても起きなかった回数（起きているのを見たら 0 に戻る）
    asked: int = 0                     # この 24 時間の、この Add-on の頼み（全部の機械の合計。起きなかった回も）


class Answer(NamedTuple):
    ok: bool
    code: str = ""                     # 起こさない訳（node_words.NO_WAKE の鍵）
    ask: bool = False                  # 人に聞いて、よければ起こせる
    need: str = ""                     # ゲームをする機械が要る訳（様子と監査に残す）

    @property
    def text(self) -> str:
        why = node_words.NO_WAKE.get(self.code, "").format(limit=policy.DAILY_LIMIT, addon=ADDON_LIMIT)
        return f"{self.need}。{why}" if self.need and why else why


def facts(node: dict[str, Any], by: str = "") -> Facts:
    """by は頼んだ Add-on（空なら、Add-on の頼みではない）。"""
    now = time.time()
    power, tries = nodes.normalize_power(None, node.get("power")), policy.today(node.get("wake_tries"), now)
    games = nodes.games(node)
    return Facts(nodes.can_wake(power), node_wake.is_waking(node["id"]), node_wake.backing_off(node["id"]), games,
                 power["auto_wake"], power["keep_asleep"] or node.get("auto_wake_off") is True,
                 sum("missed" not in row for row in tries), sum(row.get("missed") is True for row in tries),
                 sum(row.get("by") == by for one in nodes.list_nodes() for row in policy.today(one.get("wake_tries"), now)) if by else 0)


def judge(one: Facts, who: str, want: str | None, way: str = WORK, *, named: bool = False, allowed: bool = True, need: str = "") -> Answer:
    """want は prefs.wanted()（選んでいなければ None）。named（人がこの機械を選んだ）と allowed（種類ごとの「起こしてよい」）は、選ぶ前だけに効く。
    need は、ゲームをする機械が要る訳（人が待っている仕事で、設定を選んだ後だけ見る）。"""
    need = need if who == PERSON and one.games is not False and want not in (None, prefs.SKIP) else ""
    if not one.wakeable:
        return Answer(False, "unwakeable")
    if want == prefs.SKIP:
        return Answer(False, "skip")
    code = _before(one, who, way, named, allowed) if want is None else "" if one.waking and who != BACKGROUND else _now(one, who, want, need)
    ask = who == PERSON and want in ("auto", "ask") and code in ("ask", "kept", "games", "unsure")
    if not one.waking and (not code or ask):       # もう起こしている機械を待つのは、起こす回に数えない。回数を使い切った機械は、聞きもしない
        code = "limit" if one.count >= policy.DAILY_LIMIT else "missed" if one.missed >= policy.DAILY_LIMIT else code
    if not one.waking and not code:
        code = "addon" if who == ADDON and one.asked >= ADDON_LIMIT else "failed" if one.failing else ""
    return Answer(not code, code, ask and code not in ("limit", "missed"), need)


def _now(one: Facts, who: str, want: str, need: str) -> str:
    if who == BACKGROUND:
        return "background"
    if who == BOOKED:
        return "games" if one.games else ""
    if one.games is not False and not need:
        return "games" if one.games else "unsure"
    if one.kept:
        return "kept"
    return {"ask": "ask", "never": "never"}.get(want, "")


def _before(one: Facts, who: str, way: str, named: bool, allowed: bool) -> str:
    """設定を選ぶ前の決まり。"""
    if way == BORROW:
        return ""
    if not allowed:
        return "never"
    if way == WORK:
        return "" if named or one.auto or not one.games else "games"
    if who == BACKGROUND:
        return "background"
    if one.games and way in (HEAVY, WANT):
        return "games"
    if one.games is None and way == WANT and not named:
        return "unsure"
    return "" if one.auto else "off"


def ask(node: dict[str, Any], who: str, way: str = WORK, *, named: bool = False, allowed: bool = True, by: str = "", need: str = "", model: str = "") -> Answer:
    """機械 1 台について、いまの設定で聞く。by は頼んだ Add-on。会話と割り当ての AI（LLM）では、要る訳を、使いたいモデル（空なら、その機械のどれか）から自分で出す。"""
    one = facts(node, by)
    if way == LLM and who == PERSON and one.games is not False:
        need = need or lone(node, model)
    return judge(one, who, prefs.wanted(), way, named=named, allowed=allowed, need=need)


def on(node: dict[str, Any]) -> bool:
    """機械ごとの「休んでいたら自動で起こす」は、いま入か（画面の切り替えが見せる値。judge が見る値と同じ物から出す）。"""
    one = facts(node)
    return one.auto if prefs.wake() is None else not one.kept


def lone(node: dict[str, Any], model: str = "") -> str:
    """このモデルを動かせる、起きている機械がほかに無いなら、その 1 文。"""
    from app.models_mgmt import node_router

    owned = node.get("models") or []
    for name in [model] if model in owned else owned:
        if node_router._local_candidate(name) is None and not any(nodes.is_available(one) for one in nodes.nodes_serving(name)):  # noqa: SLF001
            return f"{name} を動かせる機械が、ほかに起きていません"
    return ""


def note(node: dict[str, Any]) -> str:
    """休んでいる機械の様子と、人が使うとどうなるかの一言（モデルの一覧・ホーム・早見表）。"""
    return node_words.say(node_words.rest(node, nodes.state(node["id"]).answered_at), then(node, LLM, node_wake.seconds_text(node)))


def then(node: dict[str, Any], way: str = WORK, seconds: str = "") -> str:
    """休んでいる機械を人が使うとどうなるか（起こす・聞く・起こさない訳）の一言。もう起こしている機械は空。"""
    answer = ask(node, PERSON, way)
    if answer.ok:
        return f"{node_words.WAKES}（{seconds}）" if seconds else "" if node_wake.is_waking(node["id"]) else node_words.WAKES
    return node_words.ASKS if answer.code == "ask" else answer.text
