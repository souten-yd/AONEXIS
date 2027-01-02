"""用途ごとの「どの機械で動かすか」の割り当て（2026-12-21 利用者）。

背景: モデル単位の「この PC では動かさない」（node_only）は、そのモデルの仕事を全部別の機械へ回す「全部か無しか」のスイッチで、
作業ごとに分けられない。利用者の望みは「推論 PC でも使えるが、作業によってはゲーム PC（登録したノード）へ出す」。
そこで、ゲートウェイの振り分け（node_router）の「候補の順番」を、用途で決める。経路は増やさない（1 機能 1 経路）。

用途（呼び手が名乗る。名乗らない呼び手は other）:
  assistant 会話 / opencode OpenCode（コード・子エージェント）/ nexarch Nexarch の担い手 / research Deep Research・知識・ニュースなどサーバー内の処理 /
  workflow ワークフロー / news ニュース（親は noesis）/ noesis Noesis（ X-LLM-Usage: noesis か識別ヘッダ noesis。名乗りが無ければ X-LLM-Priority: background の要求） / addon（全 Add-on）・addon:<id>（Add-on ごと。Add-on の id から自動）/ other そのほか（既定）
名乗り方: ゲートウェイは `X-LLM-Usage`、無ければ `X-Control-Deck-Client`（opencode・assistant・workflows・news）から。
  OpenCode の子エージェントは、OpenCode（確かめた版は 2.7.0）が子の会話の依頼にだけ付ける「親の会話の番号」（PARENT_SESSION_HEADER）で subagent と分ける。
  親の依頼・会話の題名・分岐した会話には付かない。この見出しを付けない古い版では、子も opencode のまま。名乗り（X-LLM-Usage。Nexarch の担い手など）があれば、そちらが先。
  ControlDeck 内部の生成は、呼び出しの階層（llm_trace.infer_caller）から決めて `X-LLM-Usage` を付ける。Add-on 用 AI は addon id から。

場所（mode）:
  auto    今の動き（この PC を優先し、だめならノード）。既定
  local   この PC だけ（ノードへ回さない）
  prefer  機械 node（モデル model。空なら依頼のモデル）を優先し、使えなければ今の動き（この PC など）へ
  only    機械 node だけ。使えなければ待つか理由つきで断る（503 + Retry-After）。この PC へは落とさない
決め手の順: 用途の行 → addon:<id> は addon の行 → other の行 → auto。守る資料・鍵の会話は手元（この PC・home_lan）だけで、外部の機械は
prefer なら飛ばし、only なら 403 で断る（判定の決まりは node_router.plan_sync と同じ）。

置き場: nodes.json の settings.usage_placement（ノードと同じ 1 か所。{"usages": {用途: {mode, node, model}}}）。
"""
from __future__ import annotations

import re
from typing import Any

from app.models_mgmt import nodes

MODES = ("auto", "local", "prefer", "only")
LASTS = ("auto", "local", "wait", "refuse")   # 最後の手段: 今の動き / この PC だけ / 待つ（503 + Retry-After）/ 断る（待たずに 503）
USAGE_HEADER = "x-llm-usage"
PARENT_SESSION_HEADER = "x-opencode-parent-session-id"      # OpenCode が自分で付ける。子エージェントの会話の依頼だけにある
_USAGE_RE = re.compile(r"[a-z0-9][a-z0-9_:\-]{0,63}")
_ADDON_RE = re.compile(r"addon:[A-Za-z0-9][A-Za-z0-9._\-]{0,63}")
_SETTING = "usage_placement"

# 用途の表（あとから足すときはここへ 1 行足すだけ）。clients = 識別ヘッダ（x-control-deck-client）の値、features = 内部の呼び出しの階層
# （llm_trace.infer_caller の機能名）、priority_background = 名乗りが無く X-LLM-Priority: background だけの外部クライアント（Noesis）を受ける。
USAGES: tuple[dict, ...] = (
    {"id": "assistant", "label": "AI アシスタント › 会話", "description": "チャットの返事・要約・圧縮。調査・OpenCode・子エージェントは、無指定ならこの設定に従う", "expert": False,
     "clients": ("assistant",), "features": ("assistant", "companion")},
    {"id": "opencode", "parent": "assistant", "label": "AI アシスタント › コード（OpenCode）", "description": "コード作業・OpenCode 画面・子エージェント。無指定なら「AI アシスタントの会話」に従う", "expert": False,
     "clients": ("opencode",), "features": ("opencode", "integrations")},
    {"id": "nexarch", "label": "Nexarch の担い手", "description": "AI チームでローカルのモデルが担う役", "expert": False,
     "clients": (), "features": ("commander",)},
    {"id": "noesis", "label": "Noesis", "description": "メインの Noesis が送る記事の取り出し・要約・翻訳",
     "expert": False, "clients": ("noesis",), "features": (), "priority_background": True},
    {"id": "news", "parent": "noesis", "label": "ニュース", "description": "AONEXIS のニュースのまとめ・要約・下ごしらえ。無指定なら「Noesis」に従う",
     "expert": False, "clients": ("news",), "features": ("news",)},
    {"id": "subagent", "parent": "opencode", "label": "AI アシスタント › 子エージェント", "description": "OpenCode が起こす子エージェント（レビュー・評価など）。無指定なら「OpenCode」に従う", "expert": False,
     "clients": (), "features": ()},
    {"id": "research", "parent": "assistant", "label": "AI アシスタント › 調査・知識の処理", "description": "Deep Research・調べもの・知識の要約・特許など、サーバー内の処理。無指定なら「AI アシスタントの会話」に従う", "expert": False,
     "clients": (), "features": ("deep_research", "rag", "knowledge", "patents", "project_lab", "memory", "skills")},
    {"id": "addon", "label": "Add-on（全部）", "description": "TaleForge・MediaForge・SonicForge など。Add-on ごとの指定があればそちらが先", "expert": False,
     "clients": (), "features": ("addon",)},
    {"id": "workflow", "label": "ワークフロー", "description": "ワークフローのノードが呼ぶ LLM", "expert": True,
     "clients": ("workflows",), "features": ("workflows",)},
    {"id": "other", "label": "そのほか（既定）", "description": "上のどれにも当たらない呼び手。名乗らない外部のクライアントも含む", "expert": True,
     "clients": (), "features": ()},
)
USAGE_IDS = tuple(u["id"] for u in USAGES)
_CLIENT_TO_USAGE = {c: u["id"] for u in USAGES for c in u["clients"]}
_FEATURE_TO_USAGE = {f: u["id"] for u in USAGES for f in u["features"]}
_PARENT = {u["id"]: u["parent"] for u in USAGES if u.get("parent")}
_BACKGROUND_USAGE = next((u["id"] for u in USAGES if u.get("priority_background")), "other")


class PlacementError(ValueError):
    pass


def _entry(value: dict) -> dict | None:
    node = str(value.get("node") or "")
    if not node:
        return None
    from app.models_mgmt import machine_ledger

    when = [c for c in (value.get("when") or []) if isinstance(c, str) and c in machine_ledger.CONDITIONS]
    return {"node": node, "model": str(value.get("model") or ""), "when": list(dict.fromkeys(when))}


def _normalize(value: dict) -> dict | None:
    """保存された 1 行を {chain, last} へ（古い形 {mode, node, model} も読む）。auto と同じ（空の順番・最後が auto）なら None。"""
    if "chain" in value or "last" in value:
        chain = [e for e in (_entry(c) for c in (value.get("chain") or []) if isinstance(c, dict)) if e]
        last = value.get("last") if value.get("last") in LASTS else "auto"
    else:
        mode = value.get("mode")
        entry = _entry(value)
        chain = [entry] if entry and mode in ("prefer", "only") else []
        last = {"local": "local", "only": "wait"}.get(mode, "auto")
    return None if not chain and last == "auto" else {"chain": chain, "last": last}


def _read() -> dict[str, dict]:
    stored = nodes.raw_setting(_SETTING).get("usages")
    if not isinstance(stored, dict):
        return {}
    rows: dict[str, dict] = {}
    for key, value in stored.items():
        row = _normalize(value) if isinstance(key, str) and isinstance(value, dict) else None
        if row:
            rows[key] = row
    return rows


def mode_of(row: dict) -> str:
    """画面の要約用の名前（auto・local・prefer・only・custom）。判断には使わない（判断は chain と last）。"""
    chain, last = row["chain"], row["last"]
    if not chain:
        return "local" if last == "local" else ("auto" if last == "auto" else "custom")
    if len(chain) == 1 and not chain[0]["when"]:
        return {"auto": "prefer", "wait": "only"}.get(last, "custom")
    return "custom"


def has_active() -> bool:
    """auto 以外の割り当てが 1 つでもあるか（無ければ内部の呼び出しは階層を調べない）。"""
    return bool(_read())


def valid_usage(usage: str) -> bool:
    return usage in USAGE_IDS or bool(_ADDON_RE.fullmatch(usage or ""))


def lineage(usage: str) -> list[str]:
    """設定を探す順（用途 → 親 → … → addon → other）。子の設定が無ければ親の設定を使う。"""
    out = [usage]
    if usage.startswith("addon:"):
        out.append("addon")
    while out[-1] in _PARENT:
        out.append(_PARENT[out[-1]])
    if "other" not in out:
        out.append("other")
    return out


def resolve(usage: str) -> dict:
    """その用途の割り当て {chain, last, mode, from}（from = 実際に使った行の用途）。無ければ auto。"""
    rows = _read()
    for key in lineage(usage):
        if key in rows:
            return {**rows[key], "mode": mode_of(rows[key]), "from": key}
    return {"chain": [], "last": "auto", "mode": "auto", "from": ""}


def wants_nodes(usage: str) -> bool:
    """この用途は機械（ノード）を先に使う候補を持つか。Add-on・内部の直結が、この PC の実インスタンスを直に叩かずゲートウェイへ回すかの判定。"""
    return bool(usage) and bool(resolve(usage)["chain"])


def usage_of_headers(headers: Any) -> str:
    """ゲートウェイの要求ヘッダから用途を決める。X-LLM-Usage（形が正しいものだけ）→ 識別ヘッダ（OpenCode は親と子を分ける）→ other。"""
    named = str(headers.get(USAGE_HEADER) or "").strip()
    if named and (valid_usage(named) or _USAGE_RE.fullmatch(named)):
        return named if valid_usage(named) else "other"
    client = str(headers.get("x-control-deck-client") or "").strip().lower()
    if client == "opencode" and str(headers.get(PARENT_SESSION_HEADER) or "").strip():
        return "subagent"
    if client in _CLIENT_TO_USAGE:
        return _CLIENT_TO_USAGE[client]
    if not client and str(headers.get("x-llm-priority") or "").strip().lower() == "background":
        return _BACKGROUND_USAGE        # 名乗りの無い背景の要求（Noesis が付ける印）
    return "other"


def usage_of_client(client: str) -> str:
    """識別の名前（RuntimeChatRequest.client など）→ 用途。用途を決めない名前（internal など）は空。"""
    return _CLIENT_TO_USAGE.get((client or "").strip().lower(), "")


def noesis_name(headers: Any) -> str:
    """Noesis からの要求か: explicit（用途か識別ヘッダで名乗った）・background（名乗りが無く背景の印だけ）・空（違う）。"""
    if usage_of_headers(headers) != "noesis":
        return ""
    named = str(headers.get(USAGE_HEADER) or "").strip() or str(headers.get("x-control-deck-client") or "").strip()
    return "explicit" if named else "background"


def current_usage(*, skip: tuple[str, ...] = ()) -> str:
    """ControlDeck 内部の呼び出し元の用途（addon_scope → 呼び出しの階層）。skip は、呼び出し元に数えない部品の module。"""
    scoped = _scope.get()
    if scoped:
        return scoped
    from app.models_mgmt import llm_trace

    return _FEATURE_TO_USAGE.get(llm_trace.infer_caller(default="", skip=skip), "") or _assumed.get() or "other"


def header_for_current() -> dict[str, str]:
    """内部の生成がゲートウェイへ付ける用途のヘッダ（割り当ても切も 1 つも無いときは付けない）。"""
    from app.models_mgmt import llm_tasks

    if not has_active() and not llm_tasks.names_needed() and not nodes.list_nodes():      # ほかの機械があれば、重い仕事かどうか（auto_spread.HEAVY）を用途で決める
        return {}
    return {USAGE_HEADER: current_usage()}


import contextvars  # noqa: E402

_scope: contextvars.ContextVar[str] = contextvars.ContextVar("llm_usage_scope", default="")
# 階層から分からないときの用途。別の thread（to_thread）や新しい task へ移ると、呼び出しの階層は途切れるが、この印は写される
_assumed: contextvars.ContextVar[str] = contextvars.ContextVar("llm_usage_assumed", default="")


def assume(usage: str) -> None:
    """この task（会話の Job・要求）の用途の既定を決める。階層から分かる用途（調査・記憶など）はそちらが先。"""
    _assumed.set(usage)


def stays_in_hand(model: str) -> bool:
    """自分のゲートウェイへ送るこの名前が、必ず手元（この機械と、手元と確かめた機械）で動くか。割り当てに外部の機械が 1 つでもあれば False。"""
    placed = [n for n in (nodes.get(c["node"]) for c in resolve(current_usage())["chain"]) if n is not None]
    if not all(nodes.is_hand(n) for n in placed):
        return False
    # 「自動」は、割り当てが無ければ、この機械か手元の機械（auto_spread）で動く
    return nodes.hand_serves(model) if nodes.has_remote_alias(model) else bool(placed) or model == "auto"


class usage_scope:
    """この中の LLM 呼び出しの用途を明示する（階層からの推定を上書き）。"""

    def __init__(self, usage: str) -> None:
        self.usage = usage if valid_usage(usage) else "other"
        self._token: contextvars.Token | None = None

    def __enter__(self) -> "usage_scope":
        self._token = _scope.set(self.usage)
        return self

    def __exit__(self, *exc) -> None:
        if self._token is not None:
            _scope.reset(self._token)


# ---------------------------------------------------------------- 画面・API


def _clean_chain(chain: list, last: str) -> dict:
    from app.models_mgmt import machine_ledger

    if last not in LASTS:
        raise PlacementError("最後の手段は auto・local・wait・refuse のどれかです")
    if len(chain) > 8:
        raise PlacementError("候補は 8 つまでです")
    cleaned = []
    for item in chain:
        node = nodes.get(str(item.get("node") or "")) if isinstance(item, dict) else None
        if node is None:
            raise PlacementError("登録されていない機械です")
        model = str(item.get("model") or "").strip()
        if model and model not in (node.get("models") or []):
            raise PlacementError(f"機械 {node.get('name') or node['id']} にモデル {model} がありません")
        when = [str(c) for c in (item.get("when") or [])]
        if any(c not in machine_ledger.CONDITIONS for c in when):
            raise PlacementError("条件が正しくありません")
        cleaned.append({"node": node["id"], "model": model, "when": list(dict.fromkeys(when))})
    return {"chain": cleaned, "last": last}


def set_chain(usage: str, chain: list, last: str) -> dict:
    if not valid_usage(usage):
        raise PlacementError("用途が正しくありません")
    row = _clean_chain(chain, last)
    current = nodes.raw_setting(_SETTING)
    usages = dict(current.get("usages") or {}) if isinstance(current.get("usages"), dict) else {}
    _wake_when_used(row["chain"], {item.get("node") for item in (usages.get(usage) or {}).get("chain") or []})
    if not row["chain"] and row["last"] == "auto":
        usages.pop(usage, None)
    else:
        usages[usage] = row
    nodes.put_raw_setting(_SETTING, {"usages": usages} if usages else None)
    return {**row, "mode": mode_of(row)}


def move_here(node_id: str) -> list[str]:
    """この機械の中へ移す登録（splash.adopt_node）を指す割り当てを、「この機械」に直す。直した用途の名前を返す。
    登録を消すだけだと、「その機械だけ」の用途が行き先を失って断り続ける。割り当ては機械を選ぶ物なので、モデルの指定は残せない。"""
    rows, moved = _read(), []
    for usage, row in list(rows.items()):
        at = next((i for i, item in enumerate(row["chain"]) if item["node"] == node_id), None)
        if at is None:
            continue
        chain = row["chain"][:at]
        follows = any(parent in rows for parent in lineage(usage)[1:])        # 空にすると親の指定に従ってしまう用途
        rows[usage] = {"chain": chain, "last": "auto" if row["last"] == "auto" and (chain or not follows) else "local"}
        moved.append(next((u["label"] for u in USAGES if u["id"] == usage), usage))
    if moved:
        kept = {usage: row for usage, row in rows.items() if row["chain"] or row["last"] != "auto"}
        nodes.put_raw_setting(_SETTING, {"usages": kept} if kept else None)
    return moved


def _wake_when_used(chain: list[dict], before: set[str]) -> None:
    """新しく選んだ機械は、寝ていたら起こして使う（選んだのに、寝ていると失敗する形にしない）。後から機械の設定で切れる。
    「休んでいる機械」を選んだ後は、そちらだけに従う（ここで入れると、Add-on の頼みで起こす許しまで広がる）。"""
    from app.placement import prefs

    if prefs.wake() is not None:
        return
    for item in chain:
        node = nodes.get(item["node"])
        if node is None or item["node"] in before or item["when"] or node.get("auto_wake_off") or not nodes.can_wake(nodes.view(node)["power"]):
            continue
        nodes.update(item["node"], {"power": {"auto_wake": True}})


def set_placement(usage: str, mode: str, node_id: str = "", model: str = "") -> dict:
    """かんたんな指定（auto・local・prefer・only）を {chain, last} へ直して保存する。"""
    if mode not in MODES:
        raise PlacementError("場所は auto・local・prefer・only のどれかです")
    if mode in ("auto", "local"):
        return set_chain(usage, [], "auto" if mode == "auto" else "local")
    return set_chain(usage, [{"node": node_id, "model": model, "when": []}], "auto" if mode == "prefer" else "wait")


def listing() -> dict:
    """設定の画面の表: 用途（親子つき）・現在の割り当て・選べる機械とそのモデル・機器の台帳・条件の一覧。"""
    from app.models_mgmt import machine_ledger

    rows = _read()
    addons: list[dict] = []
    try:
        from app.addons import registry

        addons = [{"id": a["id"], "name": a.get("name") or a["id"]} for a in registry.list_addons() if a.get("id")]
    except Exception:  # noqa: BLE001 - Add-on の一覧が読めなくても表は出す
        addons = []

    def sleep_note(node_id: str) -> str:
        from app.placement import wake

        node = nodes.get(node_id)
        return wake.note(node) if node and nodes.is_wakeable(node) else ""

    def row_of(key: str) -> dict:
        row = rows.get(key) or {"chain": [], "last": "auto"}
        effective = resolve(key)
        head = row["chain"][0] if row["chain"] else {"node": "", "model": ""}
        return {**row, "mode": mode_of(row), "node": head["node"], "model": head["model"], "effective_from": effective["from"]}

    usages = [{"id": u["id"], "parent": u.get("parent", ""), "label": u["label"], "description": u["description"], "expert": u["expert"], "group": "main",
               "placement": row_of(u["id"])} for u in USAGES]
    for addon in addons:
        key = f"addon:{addon['id']}"
        usages.append({"id": key, "parent": "addon", "label": f"Add-on: {addon['name']}", "description": "この Add-on だけの指定（空なら「Add-on（全部）」に従う）",
                       "expert": True, "group": "addon", "placement": row_of(key)})
    ledger = machine_ledger.snapshot()
    choices = [{"id": e["id"], "name": e["name"], "kind": e["kind"], "hand": e["hand"], "status": e["status"], "models": e["models"],
                "loaded": e.get("loaded") or [], "note": sleep_note(e["id"])}
               for e in ledger if e["id"] != nodes.LOCAL_ID]
    return {"usages": usages, "nodes": choices, "ledger": ledger,
            "conditions": [{"id": k, "label": v[0]} for k, v in machine_ledger.CONDITIONS.items()], "lasts": list(LASTS)}
