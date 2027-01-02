"""Nexarch の AI チームの役割・担い手の指定・プライマリ／セカンダリ（T3b・コード・LLM なし）。

- 担い手の指定（endpoint）: `{kind: headless|console, cli, account, model, effort}`。コンソール側（kind・cli・account）と
  モデル側（model・effort）を別々に持つ。model・effort が空なら CLI の既定のまま（引数を付けない）。
- 役割（role）: `{id, name, count（同時に呼ぶ最大数 1〜4）, primary, secondary（0〜3）, note}`。タスクは role を持ち、
  配り手が役割の数まで担い手を呼び出す（headless は自動のメンバー、console は Nexarch のコンソールを自動で開く）。
- 移る・戻る: 担い手が上限で止まったら、その役割の chain（primary → secondary の順）の次の使える endpoint へ引き継ぐ。
  止まった endpoint は回復の時刻まで使わない（team["limits"]）。**回復の時刻が過ぎたら、次のタスクからはプライマリへ戻す**
  （走っているタスクは止めない）。戻ったら履歴に「プライマリ（〇〇）に戻りました」。
- 引き継ぎ先が無い（chain が尽きた・未設定）: タスクは blocked（blocked_reason=no_handoff）で通知。画面の「引き継ぎ先を選ぶ」から
  endpoint を選ぶとその場で引き継いで再開し、チェックを付ければその役割の secondary へ足す（choose_handoff）。
- 鍵のファイルは読まない・外へは何も取りに行かない。
根拠: 利用者（2026-11-27）「ロールの設定をできるようにして、それに基づいて必要数を呼び出すイメージ。プライマリとセカンダリーも。
期限切れでセカンダリに移行しても回復後にはプライマリに戻れると良い」「トークンが尽きた場合、プライマリ（引き継ぎ先）の設定が無い場合は
止まるが、そのコンソールの設定を押すと引き継ぎ先を選べる」と docs/PLAN-nexarch-team.md T3。
"""
from __future__ import annotations

import logging
import re
import secrets
import time

from app.commander import accounts, models, teams

logger = logging.getLogger(__name__)

KINDS = ("headless", "console")
COUNT_MAX = 4
SECONDARY_MAX = 3
ROLES_MAX = 8
ROLE_NAME_MAX = 20
ROLE_NOTE_MAX = 200
ROLE_ID_MAX = 16
RECOVER_UNKNOWN = 30 * 60   # 回復の時刻が読めないときの待ち（秒）
# 段（tier。T3c）: 役割の名前がそのまま段の名前。チームリーダーは delegate に tier を渡すだけで、担い手は Nexarch が決める。
TIERS = ("explore", "implement", "review", "hard", "prove")
BUILTIN_ROLES = (
    {"name": "explore", "count": 2, "note": "探す・読む・調べる（安い担い手。読むだけ）"},
    {"name": "implement", "count": 3, "note": "ふつうの実装・試験を書く（worktree で書く）"},
    {"name": "review", "count": 1, "note": "評価・レビュー（強い・別の系列が望ましい。読むだけ）"},
    {"name": "hard", "count": 1, "note": "難しい設計・判断の要る不具合。チームリーダーの引き継ぎ先も兼ねる"},
    {"name": "prove", "count": 1, "note": "Lean 4 の証明を書く（検証の段。仕様は書き換えない・worktree で書く）"},
)
# 既定の割り当ての例（導入済みの CLI だけ・hard は未設定＝チームリーダー自身）
# 既定の割り当て（利用者 2026-11-28「担い手は GLM、無料モデル（OpenCode、OpenRouter）、ローカル LLM の順」）。
# explore・implement・hard は GLM → 無料の HY4 → ローカル（OpenCode の既定の接続）。hard はチームリーダーの
# 引き継ぎ先も兼ねる（2026-11-28 品質の評価 A3: 引き継ぎ先が空で、Codex の上限で全チームが止まった）。
# review は別の系列の Codex。OpenCode（Zen・Go）の鍵が無ければ GLM・HY4 を飛ばしてローカルだけ。
_GLM = {"cli": "opencode", "model": "opencode-go/glm-5.3", "zen": True}
_HY4 = {"cli": "opencode", "model": "opencode/hy4-flash-free", "zen": True}
_LOCAL = {"cli": "opencode", "model": ""}
_WORKER_CHAIN = (_GLM, _HY4, _LOCAL)
# implement の最後に Codex を 1 つ足す（2026-12-05 実使用: 画像生成の仕事を担える書ける担い手がいなかった）。
# only_if_needed なので、能力（needs）の無い仕事では選ばない・上限の引き継ぎ先にもしない（順序は GLM → 無料 → ローカルのまま）。
_CODEX_FOR_NEEDS = {"cli": "codex", "only_if_needed": True}
SUGGESTED = {"explore": _WORKER_CHAIN, "implement": _WORKER_CHAIN + (_CODEX_FOR_NEEDS,), "hard": _WORKER_CHAIN,
             "prove": _WORKER_CHAIN, "review": ({"cli": "codex"},)}
# 書ける役（leader_mcp.WRITE_TIERS と同じ。worktree で書く役）。能力で担い手を探すときの「同じチームの他の書ける役」。
WRITABLE_ROLE_NAMES = ("implement", "hard", "prove")
READONLY_ROLE_NAMES = ("explore", "review")   # 読むだけの役（名前を変えて書ける役にはできない。書ける役は add_role で新設する）

# ---------------------------------------------------------------- 能力（capability）
# 仕事の needs（要る能力）と、CLI ごとの能力の表。**分かるものだけ**を書く（推測で足さない）。
# - image_generation: Codex だけ。根拠 = 2026-12-05 の実使用で、Codex（review の担い手）が時計の相棒の絵を実際に作った。
#   OpenCode・Claude Code は画像を作る道具を持たない（画像は読めるが作れない）ので載せない。
# - web・gpu など: CLI 単位では確かめられていないので表に入れない（needs に書くと「未対応の能力」と断る）。足すときは根拠を添えて足す。
# writes=True の能力は、成果物を書く（ファイルを作って保存・コミットまでする）ので読むだけの役には振らない。
CAPABILITIES: dict[str, dict] = {
    "image_generation": {"label": "画像生成", "clis": ("codex",), "writes": True},
}
NEEDS_MAX = 4


def clean_needs(value: object) -> list[str]:
    """仕事の needs の検証。未知の能力は断る（ValueError）。重複は畳む。"""
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > NEEDS_MAX or not all(isinstance(v, str) for v in value):
        raise ValueError(f"needs は能力の名前のリスト（{NEEDS_MAX} 個まで）です")
    bad = [v for v in value if v not in CAPABILITIES]
    if bad:
        raise ValueError(f"未対応の能力です: {', '.join(bad)}（使えるのは {' / '.join(CAPABILITIES)}）")
    return list(dict.fromkeys(value))


def needs_write(needs: list[str] | None) -> bool:
    return any(CAPABILITIES.get(n, {}).get("writes") for n in needs or [])


def endpoint_satisfies(ep: dict, needs: list[str] | None) -> bool:
    return all(ep.get("cli") in CAPABILITIES.get(n, {}).get("clis", ()) for n in needs or [])


def usable_chain(role: dict, needs: list[str] | None = None) -> list[dict]:
    """役割の chain のうち、この仕事に使えるもの。needs があれば満たす担い手だけ（順は chain のまま）。
    needs が無ければ only_if_needed の担い手（能力が要る仕事専用）を除く。"""
    eps = chain(role)
    if needs:
        return [e for e in eps if endpoint_satisfies(e, needs)]
    return [e for e in eps if not e.get("only_if_needed")]


def needs_label(needs: list[str] | None) -> str:
    return "・".join(CAPABILITIES.get(n, {}).get("label", n) for n in needs or [])


def no_capable_reason(needs: list[str] | None) -> str:
    label = needs_label(needs)
    clis = sorted({c for n in needs or [] for c in CAPABILITIES.get(n, {}).get("clis", ())})
    names = " / ".join({"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"}.get(c, c) for c in clis) or "対応する担い手"
    return f"{label}ができる担い手が書ける役にいません。設定の役割に {names} を足してください"


def is_writable_role(role: dict) -> bool:
    """書ける役: implement・hard、または役の新設（add_role）で作った writable の役。explore・review は何をしても読むだけ。"""
    return role.get("name") in WRITABLE_ROLE_NAMES or (role.get("writable") is True and role.get("name") not in READONLY_ROLE_NAMES)


def writable_role_with(team: dict, needs: list[str] | None, exclude: str = "") -> dict | None:
    """同じチームの書ける役のうち、needs を満たす担い手がいる最初の役（implement → hard → 新設の書ける役の順）。"""
    ordered = [find_role_by_name(team, n) for n in WRITABLE_ROLE_NAMES] + [r for r in team.get("roles", []) if r.get("writable") is True]
    for role in ordered:
        if role is not None and is_writable_role(role) and role.get("id") != exclude and usable_chain(role, needs):
            return role
    return None


MEMBER_ROLE_OF_NAME = {"review": "reviewer", "explore": "researcher"}


# ---------------------------------------------------------------- 担い手の指定

def clean_endpoint(item: object, label: str = "担い手") -> dict:
    """endpoint の検証。kind・cli・account・model・effort だけを残す（余計な欄は捨てる）。"""
    if not isinstance(item, dict):
        raise teams.TeamError(f"{label}の形が正しくありません")
    kind = item.get("kind") or "headless"
    if kind not in KINDS:
        raise teams.TeamError(f"{label}の種類は headless か console にしてください")
    cli = item.get("cli")
    if cli not in teams.HEADLESS_CLIS:
        raise teams.TeamError(f"{label}の CLI は {' / '.join(teams.HEADLESS_CLIS)} のどれかにしてください")
    account = item.get("account") or accounts.DEFAULT_ACCOUNT
    if not isinstance(account, str) or not accounts.ACCOUNT_NAME_RE.fullmatch(account):
        raise teams.TeamError(f"{label}のアカウントの名前が正しくありません")
    try:
        exists = accounts.account_exists(accounts.CLIS[cli], account)
    except Exception:  # noqa: BLE001 - OpenCode の接続の一覧を取れないとき
        exists = account == accounts.DEFAULT_ACCOUNT
    if not exists:
        raise teams.TeamError(f"{label}のアカウントが見つかりません")
    try:
        model = models.clean_model(item.get("model"))
        effort = models.clean_effort(item.get("effort"))
    except ValueError as exc:
        raise teams.TeamError(str(exc)) from exc
    out = {"kind": kind, "cli": cli, "account": account, "model": model, "effort": effort}
    if item.get("only_if_needed") is True:    # 能力（needs）が要る仕事のときだけ使う担い手（既定の implement の Codex）
        out["only_if_needed"] = True
    return out


def clean_endpoint_or_none(item: object, label: str = "担い手") -> dict | None:
    return None if item in (None, "", {}) else clean_endpoint(item, label)


def endpoint_key(ep: dict) -> str:
    return ":".join(str(ep.get(k) or "") for k in ("kind", "cli", "account", "model", "effort"))


def endpoint_label(ep: dict) -> str:
    cli = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"}.get(str(ep.get("cli")), str(ep.get("cli")))
    parts = [cli + (f"（{ep['account']}）" if ep.get("account") not in (None, "", accounts.DEFAULT_ACCOUNT) else "")]
    if ep.get("model"):
        parts.append(str(ep["model"]))
    if ep.get("effort"):
        parts.append(str(ep["effort"]))
    return "・".join(parts) + ("・画面あり" if ep.get("kind") == "console" else "")


# ---------------------------------------------------------------- 役割

def clean_roles(value: object, *, previous: list[dict] | None = None) -> list[dict]:
    """役割の一覧の検証（丸ごと置き換え）。id は引き継ぐ（無ければ作る）。名前は重ねない。"""
    if not isinstance(value, list):
        raise teams.TeamError("役割はリストで指定してください")
    if len(value) > ROLES_MAX:
        raise teams.TeamError(f"役割は {ROLES_MAX} 個までです")
    known = {r.get("id") for r in previous or []}
    out: list[dict] = []
    names: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise teams.TeamError("役割の形が正しくありません")
        name = teams.clean_line(item.get("name"), "役割の名前", ROLE_NAME_MAX)
        if name in names:
            raise teams.TeamError("役割の名前が重なっています")
        names.add(name)
        count = item.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= COUNT_MAX:
            raise teams.TeamError(f"役割の数は 1〜{COUNT_MAX} の整数にしてください")
        secondary = item.get("secondary") or []
        if not isinstance(secondary, list) or len(secondary) > SECONDARY_MAX:
            raise teams.TeamError(f"セカンダリは {SECONDARY_MAX} 個までのリストにしてください")
        rid = item.get("id")
        if not (isinstance(rid, str) and rid and len(rid) <= ROLE_ID_MAX and rid in known) \
                or any(r["id"] == rid for r in out):
            rid = "r" + secrets.token_hex(3)
        last = item.get("last_index")
        skills = item.get("skills")        # None = 範囲に入っている有効なスキルの全部。リスト = その id だけ（空なら渡さない）
        if skills is not None and (not isinstance(skills, list) or len(skills) > 64
                                   or any(not isinstance(i, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", i) for i in skills)):
            raise teams.TeamError("役割のスキルは id のリストにしてください")
        out.append({
            "id": rid, "name": name, "count": count, "note": teams.clean_text(item.get("note") or "", "役割の説明", ROLE_NOTE_MAX),
            "primary": clean_endpoint_or_none(item.get("primary"), "プライマリ"),
            "secondary": [clean_endpoint(s, "セカンダリ") for s in secondary],
            "skills": None if skills is None else list(dict.fromkeys(skills)),
            **({"writable": True} if item.get("writable") is True else {}),
            "last_index": last if isinstance(last, int) and not isinstance(last, bool) and 0 <= last <= SECONDARY_MAX else 0,
        })
    return out


def builtin_roles() -> list[dict]:
    return clean_roles([{**r, "primary": None, "secondary": []} for r in BUILTIN_ROLES])


def suggested_roles() -> list[dict]:
    """組み込みの 4 段に、導入済みの CLI の既定の割り当て（例）を入れたもの。入れられない段は未設定のまま。"""
    try:
        from app.integrations.opencode import zen

        zen_ok = zen.configured()
    except Exception:  # noqa: BLE001
        zen_ok = False
    out = []
    for r in BUILTIN_ROLES:
        eps: list[dict] = []
        for want in SUGGESTED.get(r["name"], ()):
            if want.get("zen") and not zen_ok:
                continue
            try:
                if accounts.is_installed(accounts.CLIS[want["cli"]]):
                    eps.append(clean_endpoint({"kind": "headless", "cli": want["cli"], "model": want.get("model", ""),
                                               "only_if_needed": want.get("only_if_needed", False)}))
            except Exception:  # noqa: BLE001 - 接続の一覧を取れない等。入れない
                continue
        out.append({**r, "primary": eps[0] if eps else None, "secondary": eps[1:1 + SECONDARY_MAX]})
    return clean_roles(out)


def tier_role(team: dict, tier: str) -> dict | None:
    """段（tier）の役割。名前が段の名前の役割。prove（検証の段）の役割が無い前からあるチームは hard の役割を使う。"""
    role = find_role_by_name(team, tier)
    if role is None and tier == "prove":
        return find_role_by_name(team, "hard")
    return role


def new_team_roles() -> list[dict]:
    """新しいチームの役割 = Nexarch の設定の既定の役割（無ければ組み込みの 3 つ）。id は新しく振る。"""
    from app.commander import settings as commander_settings

    source = commander_settings.default_roles()
    try:
        return clean_roles([{**r, "id": None, "last_index": 0} for r in source]) if source else suggested_roles()
    except teams.TeamError:
        logger.warning("既定の役割が正しくないので組み込みの役割を使います")
        return builtin_roles()


def new_team_leader() -> dict | None:
    from app.commander import settings as commander_settings

    return commander_settings.default_leader()


def role_skills(role: dict | None) -> set[str] | None:
    """役割で選んだスキルの id（None = 選ばない＝許可の範囲に入っている全部）。"""
    chosen = (role or {}).get("skills")
    return None if chosen is None else set(chosen)


def find_role(team: dict, role_id: object) -> dict | None:
    return next((r for r in team.get("roles", []) if r.get("id") == role_id), None) if role_id else None


def find_role_by_name(team: dict, name: object) -> dict | None:
    return next((r for r in team.get("roles", []) if r.get("name") == name), None)


def chain(role: dict) -> list[dict]:
    """primary → secondary の順の endpoint（未設定の primary は飛ばす）。"""
    return ([role["primary"]] if role.get("primary") else []) + list(role.get("secondary") or [])


# チームリーダーにできない CLI（2026-12-20 利用者の決定）: OpenCode のリーダーは箱の外（host network）で動く
# （リーダーの MCP が中継に載らない。docs/ISSUES.md「残り①」）。箱へ移せるまで候補から外す。
LEADER_BLOCKED_CLIS = frozenset({"opencode"})
LEADER_BLOCKED_REASON = ("OpenCode のチームリーダーは、箱の外（推論 PC のネットワーク）で動くため、箱の中へ移せるまで使えません。"
                         "Codex など箱の中で動くリーダーを選んでください")
LEADER_FALLBACK_CLIS = ("codex", "claude")       # 設定のリーダーが OpenCode だったときの替え先（既定のリーダーは Codex）
LEADER_AUTO_CLIS = ("claude", "codex")           # 何も設定が無いときに、導入済みの最初を選ぶ順（従来どおり。OpenCode は含めない）


def leader_blocked(ep: object) -> bool:
    return isinstance(ep, dict) and str(ep.get("cli") or "") in LEADER_BLOCKED_CLIS


def clean_leader_or_none(item: object, label: str = "チームリーダー") -> dict | None:
    """チームリーダーの検証。OpenCode は断る（箱の外で動くため）。"""
    ep = clean_endpoint_or_none(item, label)
    if ep is not None and leader_blocked(ep):
        raise teams.TeamError(LEADER_BLOCKED_REASON)
    return ep


def _installed_leader_cli(order: tuple[str, ...] = LEADER_AUTO_CLIS) -> dict:
    for cli in order:
        try:
            if accounts.is_installed(accounts.CLIS[cli]):
                return {"kind": "headless", "cli": cli, "account": accounts.DEFAULT_ACCOUNT, "model": "", "effort": ""}
        except Exception:  # noqa: BLE001
            continue
    return {"kind": "headless", "cli": order[0], "account": accounts.DEFAULT_ACCOUNT, "model": "", "effort": ""}


def leader_resolution(team: dict) -> tuple[dict, str]:
    """（実際に使うチームリーダー, 替えた理由）。理由は、設定のリーダーが OpenCode だったとき替えたことを画面へ出す文（無ければ空）。
    設定: チームのチームリーダー → 既定のチームリーダー → 導入済みの最初の CLI（codex・claude の順。OpenCode は含めない）。"""
    from app.commander import settings as commander_settings

    for ep in (team.get("leader"), commander_settings.default_leader()):
        if ep:
            if leader_blocked(ep):
                used = _installed_leader_cli(LEADER_FALLBACK_CLIS)
                return used, f"設定のチームリーダー（{endpoint_label(ep)}）は使えないので {endpoint_label(used)} で動かします。{LEADER_BLOCKED_REASON}"
            return {**ep, "kind": "headless"}, ""
    return _installed_leader_cli(), ""


def leader_endpoint(team: dict) -> dict:
    """チームリーダーの担い手（OpenCode は選ばない。設定が OpenCode なら Codex などへ替える）。"""
    return leader_resolution(team)[0]


# ---------------------------------------------------------------- 回復の時刻（止まった endpoint は使わない）

def mark_limited(team: dict, ep: dict, reset_at: float | None, now: float) -> float:
    until = float(reset_at) if reset_at and reset_at > now else now + RECOVER_UNKNOWN
    team.setdefault("limits", {})[endpoint_key(ep)] = {"until": until, "at": now}
    return until


def cooling_until(team: dict, ep: dict, now: float) -> float | None:
    """その endpoint が回復を待っている間なら、回復の時刻。過ぎていれば（もう使えるので）None。"""
    entry = (team.get("limits") or {}).get(endpoint_key(ep))
    if isinstance(entry, dict) and float(entry.get("until") or 0) > now:
        return float(entry["until"])
    return None


def member_endpoint(member: dict) -> dict | None:
    """メンバーを endpoint へ。自動のメンバーは保存した ep の欄から、手で足した headless は cli・account から。"""
    if teams.is_headless(member):
        return {"kind": "headless", "cli": member.get("cli"), "account": member.get("account") or accounts.DEFAULT_ACCOUNT,
                "model": member.get("model") or "", "effort": member.get("effort") or ""}
    if member.get("ep_def"):
        return dict(member["ep_def"])
    return None


# ---------------------------------------------------------------- メンバーの自動作成

def _busy(team: dict, member: dict) -> bool:
    key = teams.member_key(member)
    return any(t.get("assignee") == key and t.get("status") == "doing" for t in team.get("tasks", []))


def ensure_member(team: dict, role: dict, ep: dict) -> dict | None:
    """役割のこの endpoint の、空いている自動のメンバー（無ければ作る）。team を直接書き換える（保存は呼び出し側）。

    console は Nexarch のコンソールを自動で開く（作業場所はチームの作業場所）。開けなければ None。
    """
    key = endpoint_key(ep)
    live_sessions = None
    for member in team.get("members", []):
        if not member.get("auto") or member.get("role_id") != role["id"] or member.get("ep") != key or _busy(team, member):
            continue
        if teams.is_headless(member):
            return member
        if live_sessions is None:
            live_sessions = teams._console_ids()  # noqa: SLF001
        if member["session_id"] in live_sessions:
            return member
    member_role = MEMBER_ROLE_OF_NAME.get(role["name"], "developer")
    if ep["kind"] == "headless":
        member = {"id": "h" + secrets.token_hex(4), "kind": "headless", "cli": ep["cli"], "account": ep["account"],
                  "role": member_role, "label": role["name"], "model": ep["model"], "effort": ep["effort"],
                  "auto": True, "role_id": role["id"], "ep": key}
        team.setdefault("members", []).append(member)
        return member
    from app.commander import consoles

    cwd = teams.ensure_workdir_for(team)
    try:
        opened = consoles.create_consoles(cli=accounts.CLIS[ep["cli"]], account=ep["account"], cwd=cwd, count=1,
                                          label=role["name"], created_by="Nexarch", model=ep["model"], effort=ep["effort"],
                                          owner=int(team.get("owner_user_id") or 0))
    except (OSError, ValueError, RuntimeError, FileNotFoundError, PermissionError) as exc:
        logger.warning("役割のコンソールを開けませんでした: %s", exc)
        return None
    if not opened.get("opened"):
        logger.warning("役割のコンソールを開けませんでした: %s", opened.get("reason"))
        return None
    sid = str(opened["opened"][0]["id"])
    member = {"session_id": sid, "role": member_role, "auto": True, "role_id": role["id"], "ep": key, "ep_def": dict(ep)}
    team.setdefault("members", []).append(member)
    try:
        teams.manager.tag_session(sid, {"role": member_role})
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        logger.warning("役割の印を付けられませんでした（%s）: %s", sid, exc)
    return member


# ---------------------------------------------------------------- 配り手が使う選び方

def doing_in_role(team: dict, role: dict) -> int:
    return sum(1 for t in team.get("tasks", []) if t.get("status") == "doing" and t.get("role") == role["id"])


def pick_for_task(team: dict, task: dict, now: float | None = None) -> tuple[str, dict | None]:
    """役割のタスクの担い手を選ぶ。(mode, member)。team は直接書き換える（保存は呼び出し側）。

    - ("nocap", None): 仕事の needs（要る能力）を満たす担い手が書ける役にいない → 配らず理由を出す（no_capable_reason）。
    - ("legacy", None): 役割が無い・役割に endpoint が 1 つも無い → 従来の選び方（担当・候補の順）へ。
    - ("wait", None): 役割の数が埋まっている・使える endpoint が無い（全部回復待ち）・コンソールが開けない → 今は配らない。
    - ("pick", member): この担い手へ。プライマリへ戻ったときは履歴に残す。
    """
    now = now or time.time()
    role = find_role(team, task.get("role"))
    needs = task.get("needs") or []
    eps = usable_chain(role, needs) if role else []
    if team.get("local_only"):  # 閉じたチーム: ローカル LLM の endpoint だけ（brief C・2026-11-28）
        eps = [e for e in eps if not teams.endpoint_local_problem(e)]
    if needs and not eps:
        # この役の担い手は能力を満たさない → 同じチームの他の書ける役（読むだけの仕事には移さない）。無ければ理由を出して待つ。
        alt = None if task.get("readonly") else writable_role_with(team, needs, exclude=(role or {}).get("id", ""))
        alt_eps = [e for e in (usable_chain(alt, needs) if alt else [])
                   if not (team.get("local_only") and teams.endpoint_local_problem(e))]
        if not alt_eps:
            return "nocap", None
        role, eps = alt, alt_eps
        task["role"] = alt["id"]
        teams._event(task, f"{needs_label(needs)}ができる担い手がいる役（{alt['name']}）へ移しました", "Nexarch")  # noqa: SLF001
    if role is None or not eps:
        return "legacy", None
    from app.commander import team_swarm

    swarm = team_swarm.enabled(team)
    if doing_in_role(team, role) >= team_swarm.role_cap(team, role):
        return "wait", None
    for index, ep in enumerate(eps):
        if cooling_until(team, ep, now) is not None:
            continue
        if swarm and team_swarm.endpoint_room(team, ep, now) <= 0:
            continue    # 枠が空いていない担い手は起こさない（次の候補へ）
        before = len(team.get("members", []))
        member = ensure_member(team, role, ep)
        if member is None:
            return "wait", None
        if swarm and len(team.get("members", [])) > before:
            team_swarm.mark_spawned(team, member, now)
        if endpoint_key(ep) == endpoint_key(chain(role)[0]) and int(role.get("last_index") or 0) > 0:
            teams._event(task, f"プライマリ（{endpoint_label(ep)}）に戻りました", "Nexarch")  # noqa: SLF001
        full = [endpoint_key(e) for e in chain(role)]
        role["last_index"] = full.index(endpoint_key(ep)) if endpoint_key(ep) in full else index
        return "pick", member
    return "wait", None


def next_after_limit(team: dict, task: dict, role: dict, limited_keys: set[str], now: float) -> dict | None:
    """上限で止まった担い手の次の担い手（chain の使える次の endpoint）。無ければ None。"""
    full = [endpoint_key(e) for e in chain(role)]
    for ep in usable_chain(role, task.get("needs")):
        index = full.index(endpoint_key(ep))
        if team.get("local_only") and teams.endpoint_local_problem(ep):
            continue  # 閉じたチーム: ローカル LLM の endpoint だけ（brief C・2026-11-28）
        if cooling_until(team, ep, now) is not None or endpoint_key(ep) in limited_keys:
            continue
        member = ensure_member(team, role, ep)
        if member is None:
            continue
        role["last_index"] = index
        return member
    return None


# ---------------------------------------------------------------- 画面に出す役割の状態

def role_views(team: dict, now: float | None = None) -> list[dict]:
    """役割ごとに、今どの endpoint で動いているか（0=プライマリ）と回復待ちの印を添える。"""
    now = now or time.time()
    out: list[dict] = []
    for role in team.get("roles", []):
        eps = chain(role)
        states = []
        for ep in eps:
            until = cooling_until(team, ep, now)
            states.append({"key": endpoint_key(ep), "label": endpoint_label(ep), "recovers_at": until})
        index = next((i for i, s in enumerate(states) if s["recovers_at"] is None), None)
        primary_recovers = states[0]["recovers_at"] if states and role.get("primary") else None
        out.append({**role, "chain": states, "active_index": index, "running": doing_in_role(team, role),
                    "on_secondary": bool(role.get("primary") and primary_recovers is not None),
                    "primary_recovers_at": primary_recovers})
    return out


# ---------------------------------------------------------------- 役割を柔軟に変える（2026-12-05 利用者「チームの役割は柔軟に変えて下さい」）
# 司令塔の依頼（roles の上書き）・チームリーダー（update_roles）・司令塔（走っているチームの変更）が使う。
# 守り: 読むだけの役（explore・review）を書ける役に変える道は無い（名前は変えない・writable は新設の役だけ）。書く仕事が要るなら
# 書ける役を新設する（箱の守り＝読むだけは書けない、は task の tier が決めるので崩れない）。リーダーは、いまチームが使っている
# CLI・アカウント（役割・リーダー）の組の中でだけ入れ替える。

CHANGE_OPS = ("set_primary", "add_secondary", "add_role")
CHANGES_MAX = 6
OVERRIDE_KEYS = {"name", "primary", "secondary", "count", "note"}


def known_cli_accounts(team: dict) -> set[tuple[str, str]]:
    """このチームがいま使っている CLI・アカウントの組（役割の担い手とリーダー）。"""
    eps = [e for r in team.get("roles", []) for e in chain(r)]
    leader = team.get("leader")
    if isinstance(leader, dict):
        eps.append(leader)
    return {(str(e.get("cli")), str(e.get("account") or accounts.DEFAULT_ACCOUNT)) for e in eps}


def merge_role_overrides(current: list[dict], overrides: object) -> list[dict]:
    """役ごとの primary／secondary（・count・note）の上書きを、いまの役割へ名前で重ねる。無い名前は書ける役の新設。
    書いていない役・欄はそのまま。検査は clean_roles（呼び出し側）。"""
    if not isinstance(overrides, list) or not 1 <= len(overrides) <= ROLES_MAX:
        raise teams.TeamError(f"roles は 1〜{ROLES_MAX} 件のリストで指定してください")
    out = [dict(r) for r in current]
    for item in overrides:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not set(item) <= OVERRIDE_KEYS:
            raise teams.TeamError("roles の各項目は name と、primary・secondary・count・note だけで指定してください")
        row = next((r for r in out if r.get("name") == item["name"]), None)
        if row is None:
            if item["name"] in TIERS:
                raise teams.TeamError(f"役割 {item['name']} はこのチームにありません")
            row = {"id": None, "name": item["name"], "count": 1, "note": "", "primary": None, "secondary": [], "writable": True}
            out.append(row)
        for key in ("primary", "secondary", "count", "note"):
            if key in item:
                row[key] = item[key]
    return out


def _change_endpoint(team: dict, ep: object, restrict: bool, label: str) -> dict:
    cleaned = clean_endpoint(ep, label)
    if restrict and (cleaned["cli"], cleaned["account"]) not in known_cli_accounts(team):
        raise teams.TeamError(f"{label}はこのチームで使っていない CLI・アカウントです（リーダーは、いま使っている組の中でだけ入れ替えられます）。"
                              "ほかの担い手を使いたいときは ask_user で利用者に頼んでください")
    if team.get("local_only") and teams.endpoint_local_problem(cleaned):
        raise teams.TeamError(f"{label}: このチームは閉じたチーム（ローカル LLM だけ）です")
    return cleaned


def apply_role_changes(team: dict, changes: object, *, restrict_to_known: bool) -> list[str]:
    """役割の変更を team へ直接当てる（保存は呼び出し側）。変えた内容の文の一覧を返す。"""
    if not isinstance(changes, list) or not 1 <= len(changes) <= CHANGES_MAX:
        raise teams.TeamError(f"changes は 1〜{CHANGES_MAX} 件のリストで指定してください")
    notes: list[str] = []
    roles = team.setdefault("roles", [])
    for change in changes:
        if not isinstance(change, dict) or change.get("op") not in CHANGE_OPS or not isinstance(change.get("role"), str):
            raise teams.TeamError(f"変更は op（{' / '.join(CHANGE_OPS)}）と role（役の名前）が要ります")
        op, name = change["op"], change["role"]
        row = find_role_by_name(team, name)
        if op == "add_role":
            if row is not None or name in TIERS:
                raise teams.TeamError(f"役割 {name} は既にあります（読むだけの役は書ける役に変えられません。別の名前で新設してください）")
            if len(roles) >= ROLES_MAX:
                raise teams.TeamError(f"役割は {ROLES_MAX} 個までです")
            sec = [_change_endpoint(team, e, restrict_to_known, "セカンダリ") for e in change.get("secondary") or []]
            primary = _change_endpoint(team, change["primary"], restrict_to_known, "プライマリ") if change.get("primary") else None
            new = clean_roles([{"name": name, "count": change.get("count", 1), "note": change.get("note") or "", "primary": primary,
                                "secondary": sec, "writable": True}])[0]
            roles.append(new)
            notes.append(f"役割 {name}（書ける）を新設: " + " → ".join(endpoint_label(e) for e in chain(new)))
            continue
        if row is None:
            raise teams.TeamError(f"役割 {name} がありません")
        ep = _change_endpoint(team, change.get("endpoint"), restrict_to_known, "担い手")
        key = endpoint_key(ep)
        if op == "set_primary":
            old = row.get("primary")
            row["secondary"] = [e for e in row.get("secondary") or [] if endpoint_key(e) != key]
            row["primary"] = ep
            if old and endpoint_key(old) != key and len(row["secondary"]) < SECONDARY_MAX:
                row["secondary"].insert(0, old)     # 入れ替え: 前のプライマリは最初のセカンダリへ
            row["last_index"] = 0
            notes.append(f"{name} のプライマリを {endpoint_label(ep)} に変更（前: {endpoint_label(old) if old else '未設定'}）")
        else:
            if key in {endpoint_key(e) for e in chain(row)}:
                raise teams.TeamError(f"{name} には {endpoint_label(ep)} が既にあります")
            if len(row.get("secondary") or []) >= SECONDARY_MAX:
                raise teams.TeamError(f"セカンダリは {SECONDARY_MAX} 個までです")
            row.setdefault("secondary", []).append(ep)
            notes.append(f"{name} のセカンダリに {endpoint_label(ep)} を追加")
    team["roles"] = clean_roles(roles, previous=roles)
    return notes


def change_roles(team_id: str, changes: object, *, by: str, restrict_to_known: bool) -> dict:
    """走っているチームの役割を変える（保存・進み具合・既定の役割への印）。by は変えた人（リーダー・司令塔）。"""
    from app.commander import leader_mcp, team_defaults

    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        notes = apply_role_changes(team, changes, restrict_to_known=restrict_to_known)
        team_defaults.mark(team, [team_defaults.ROLES])   # 手で変えた役割は、既定の役割の変更で上書きしない
        for note in notes:
            leader_mcp.add_timeline(team, "roles", f"役割を変更（{by}）: {note}")
        teams._save(all_teams)  # noqa: SLF001
        views = [{"name": r["name"], "writable": is_writable_role(r), "chain": [endpoint_label(e) for e in chain(r)]} for r in team["roles"]]
    return {"changed": notes, "roles": views}


# ---------------------------------------------------------------- 引き継ぎ先を選ぶ

def choose_handoff(team_id: str, task_id: int, endpoint: object, add_to_secondary: bool, by: str) -> dict:
    """引き継ぎ先が無くて止まったタスクへ、選んだ endpoint で引き継いで再開する。

    チェックを付ければ（add_to_secondary）その役割のセカンダリへ足す（上限 3・同じものは足さない）。
    """
    ep = clean_endpoint(endpoint, "引き継ぎ先")
    from app.commander import team_dispatch

    with teams._lock:  # noqa: SLF001
        all_teams = teams._load()  # noqa: SLF001
        team = teams._find_team(all_teams, team_id)  # noqa: SLF001
        task = teams._find_task(team, task_id)  # noqa: SLF001
        run = task.get("run") if isinstance(task.get("run"), dict) else {}
        state = task.get("status")
        stopped = state in ("blocked", "todo") or (state == "doing" and (task.get("limited_at") or run.get("status") == "limited"))
        if not stopped:
            raise teams.TeamError("このタスクは引き継げる状態ではありません（止まったタスクだけ）", 409)
        role = find_role(team, task.get("role"))
        pseudo_role = role or {"id": "", "name": "引き継ぎ"}
        member = ensure_member(team, pseudo_role, ep)
        if member is None:
            raise teams.TeamError("引き継ぎ先を用意できませんでした（コンソールを開けません）", 409)
        prev = teams.find_member(team, str(task.get("assignee") or ""))
        prev_label = team_dispatch.member_label(prev) if prev else "前の担当"
        if prev is not None and (pe := member_endpoint(prev)) is not None:
            mark_limited(team, pe, (task.get("run") or {}).get("reset_at"), time.time())
        git_cwd = team_dispatch._workdir_of(team, prev)  # noqa: SLF001
        from app.commander import team_runner

        git = team_runner.git_changes(git_cwd) if git_cwd else ""
        text = team_dispatch.handoff_text(prev_label, team_dispatch._last_work(task, None), git)  # noqa: SLF001
        teams.runs_close(task, "limited")
        task["assignee"] = teams.member_key(member)
        task["status"] = "todo"
        task["resume_note"] = text
        for k in ("limited_at", "wait_noted", "handoff_waiting_noted", "wait_until", "run", "write_fail_retries",
                  "blocked_reason", "notified"):
            task.pop(k, None)
        added = False
        if add_to_secondary and role is not None:
            keys = {endpoint_key(e) for e in chain(role)}
            if endpoint_key(ep) not in keys and len(role.get("secondary") or []) < SECONDARY_MAX:
                role.setdefault("secondary", []).append(ep)
                added = True
        teams._event(task, f"引き継ぎ先を選択 → {endpoint_label(ep)}" + ("（セカンダリに追加）" if added else ""), by)  # noqa: SLF001
        teams._save(all_teams)  # noqa: SLF001
    try:
        return teams.dispatch_task(team_id, task_id, by)
    except teams.TeamError as exc:
        logger.info("選んだ引き継ぎ先へすぐには送れませんでした（待ちに戻します）: %s", exc)
        with teams._lock:  # noqa: SLF001
            return teams._task_view(teams._find_team(teams._load(), team_id),  # noqa: SLF001
                                    teams._find_task(teams._find_team(teams._load(), team_id), task_id))  # noqa: SLF001
