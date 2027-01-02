"""「自分で決めた物」の一覧（GET /placement/pins。docs/design-one-computer.md の 3.2）。

既定から変えてある指定を 1 行ずつ。正本はそれぞれの今の設定で、ここは読むだけ。戻すのも今ある口（reset）で、新しい書き込みの道は作らない。
text は、いまの指定と、戻した後に何が起きるかまで言う。
"""
from __future__ import annotations

from typing import Any

from app.addons import registry
from app.models_mgmt import local_llm, node_only, nodes, usage_placement
from app.models_mgmt.nodes import LOCAL_ID
from app.placement import prefs, store, teams
from app.placement.store import Setting

AUTO_AI = "この機械を先に使い、埋まっていれば空いている機械へ回します"
AUTO_WORK = "早く終わる機械を、そのつど選びます"
_LAST = {"auto": "", "local": "使えなければこの機械で", "wait": "使えなければ待ちます", "refuse": "使えなければ断ります"}


def _row(ident: str, title: str, now: str, after: str, where: str, reset: tuple[str, str, dict[str, Any]] | None) -> dict[str, Any]:
    """where は、くわしく変える設定の場所。reset が null の物は、そこで人が決め直す。"""
    return {"id": ident, "title": title, "text": f"{now}。{after}", "where": where,
            "reset": None if reset is None else {"method": reset[0], "path": reset[1], "body": reset[2]}}


def _names() -> dict[str, str]:
    return {LOCAL_ID: "この機械", **{node["id"]: str(node.get("name") or node["id"]) for node in nodes.list_nodes()}}


def _chain(row: dict[str, Any], names: dict[str, str]) -> str:
    if not row["chain"]:
        return "この機械だけで動かします" if row["last"] == "local" else _LAST[row["last"]] or AUTO_AI
    order = " → ".join(names.get(item["node"], item["node"]) + (f"（{item['model']}）" if item["model"] else "") for item in row["chain"])
    return f"{order} で動かします" + (f"（{_LAST[row['last']]}）" if _LAST[row["last"]] else "")


def _usages(names: dict[str, str]) -> list[dict[str, Any]]:
    """用途ごとの割り当て。「そのほか」は、配り方の「AI」と同じ 1 つの設定なので、_ai が出す。"""
    known = [(one["id"], one["label"]) for one in usage_placement.USAGES] + [(f"addon:{one['id']}", f"Add-on: {one.get('name') or one['id']}") for one in registry.list_addons() if one.get("id")]
    labels, rows = dict(known), []
    for usage, label in known:
        row = usage_placement.resolve(usage)
        if usage == "other" or row["from"] != usage:
            continue
        above = next((one for one in usage_placement.lineage(usage)[1:] if usage_placement.resolve(one)["from"] == one), "")
        after = f"戻すと、「{labels.get(above, above)}」の指定に従います" if above else f"戻すと、{AUTO_AI}"
        rows.append(_row(f"usage:{usage}", label, _chain(row, names), after, "/settings/usage", ("PUT", f"/models/usage-placement/{usage}", {"mode": "auto"})))
    return rows


def _ai(names: dict[str, str]) -> list[dict[str, Any]]:
    other, kept = usage_placement.resolve("other"), store.get("llm")
    said = [_chain(other, names)] if other["from"] else []
    said += ["混んでいても、ほかの機械へ分けません"] if kept.spread == "one" else []
    said += {"refuse": ["選んだモデルの機械が使えなければ断ります"], "here_api": ["外からの名指しも、この機械のモデルで答えます"]}.get(kept.unavailable, [])
    if not said:
        return []
    return [_row("llm", "AI の動かし方（用途の指定が無いとき）", "。".join(said), f"戻すと、{AUTO_AI}。選んだモデルの機械が使えないときは、この機械のモデルで答えます", "/settings/placement",
                 ("PUT", "/placement/llm", {"mode": "auto", "machines": [], "spread": "auto", "unavailable": "here"}))]


def _kinds(names: dict[str, str]) -> list[dict[str, Any]]:
    rows = []
    for kind, label in store.KINDS.items():
        setting = teams.setting() if kind == "team" else store.get(kind)
        said = [f"{' → '.join(names.get(one, one) for one in setting.machines)} で動かします"] if setting.mode == "fixed" else []
        said += {"one": ["いつも 1 台で動かします"], "many": ["いつも並べて動かします"]}.get(setting.spread, []) if kind != "team" else []
        said += ["寝ている機械を起こしません"] if not setting.wake and prefs.wake() is None else []
        if said:
            rows.append(_row(f"kind:{kind}", label, "。".join(said), f"戻すと、{AUTO_WORK if kind != 'team' else 'チームは、依頼のたびに選んだ機械（選ばなければこの機械）で動きます'}", "/settings/placement",
                             ("PUT", f"/placement/{kind}", Setting().model_dump(exclude={"unavailable"}))))
    return rows


def _addons(names: dict[str, str]) -> list[dict[str, Any]]:
    here, rows = registry.installed_ids(), []
    for one in registry.list_addons():
        machine = registry.machine_of(one["id"])
        if machine:
            back = one["id"] in here
            rows.append(_row(f"addon:{one['id']}", str(one.get("name") or one["id"]), f"{names.get(machine, '登録の消えた機械')} の物を借りて動かします",
                             "戻すと、この機械に入れてある物で動かします" if back else "この機械には入っていないので、借りるのをやめると使えなくなります", "/settings/placement",
                             ("PUT", f"/placement/addon:{one['id']}", {"mode": "fixed", "machines": [LOCAL_ID]}) if back else None))
    return rows


def _models() -> list[dict[str, Any]]:
    from app.features import registry as features
    from app.integrations.opencode import provider

    rows = [_row(f"node-only:{alias}", alias, "この機械では動かさず、ほかの機械だけで使います", "戻すと、この機械でも読み込みます（メモリを使います）", "/settings/models",
                 ("PUT", f"/models/node-only/{alias}", {"enabled": False}) if local_llm.find(alias) is not None else None) for alias in node_only.aliases()]
    child = provider.get_settings() if features.is_enabled("opencode-v2") else {}
    if child.get("child_mode") in ("model", "auto"):
        now = f"子エージェントは {child.get('child_model') or '（未指定）'} で動きます" if child["child_mode"] == "model" else "親のモデルの枠が足りないとき、子エージェントを空いている別のモデルへ回します"
        rows.append(_row("child-model", "子エージェントのモデル", now, "戻すと、親と同じモデルで動きます", "/settings/dev", ("PUT", "/opencode/workflow", {"child_mode": "parent"})))
    return rows


def _machines(names: dict[str, str]) -> list[dict[str, Any]]:
    rows = [_row(f"keep-asleep:{node['id']}", names[node["id"]], "人が頼んだ仕事でも、自動では起こしません（予約と控えの写しでは起こします）", "戻すと、「休んでいる機械」の設定に従って起こします", "/settings/nodes",
                 ("PATCH", f"/inference-nodes/{node['id']}", {"power": {"keep_asleep": False}})) for node in nodes.list_nodes() if (node.get("power") or {}).get("keep_asleep")]
    main = nodes.settings()["chat_main_node"]
    if main:
        rows.append(_row("chat-main", "チャットの主の機械", f"{names.get(main, main)} を先に使います", "戻すと、同じモデルを持つ機械のうち、早い方を使います", "/settings/placement",
                         ("PUT", "/inference-nodes/settings", {"chat_main_node": ""})))
    return rows


def listing() -> list[dict[str, Any]]:
    names = _names()
    return [*_ai(names), *_usages(names), *_kinds(names), *_addons(names), *_models(), *_machines(names)]
