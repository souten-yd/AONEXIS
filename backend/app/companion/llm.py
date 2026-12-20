"""機器ごとの「使う LLM」（利用者 2026-12-05「ウォッチで使う LLM をいろいろ選べるように。設定はウォッチだけ。ControlDeck などは元の設定を維持」）。

- 保存は `CompanionDevice.model` だけ（空＝既定＝手元の LLM の自動）。ControlDeck 全体の設定・アシスタントの既定のモデル・他の機器は一切変えない。
- 選べる一覧は **画面のモデルの札と同じ部品**（workflows/router.build_model_choices → integrations/opencode/model_choice.groups）から取る。
  手元の LLM 各種と、外部送信を許可して登録済みの OpenRouter などのクラウド（cloud.usable の caller=assistant。費用の上限・データの扱いは
  ゲートウェイが送る直前に判定する＝アシスタントと同じ道）。Claude・Codex・OpenCode（Zen）は会話の行き先に入れない（定額の CLI。API キーを作らない決まり）。
- 守り（機器だけ緩めない）:
  - 秘密の印の会話では、クラウドを選んでいても手元の LLM に落とす（chat_persist._start_send の offline.local_target も同じ。機器では先に判定して一言添える）。
    守る資料（規格・非公開の特許）は、クラウドのモデルには検索の道具が外す（knowledge_tool の consumer=cloud）＝読んだ会話は自動で秘密になり、次の発話から手元へ落ちる。
  - 選んだモデルが使えない（登録が消えた・許可が外れた・上限・落ちている）ときは手元の LLM へ落として一言添える。
"""
from __future__ import annotations

import asyncio

from fastapi import HTTPException

from app.database import SessionLocal
from app.models import CompanionDevice, Conversation

LOCAL_NOTE = "この会話は手元のモデルで答えます。"
UNAVAILABLE_NOTE = "選んだモデルが使えないので、手元のモデルで答えます。"
DEFAULT_ENTRY = {"id": "", "name": "自動（手元）", "where": "local", "hint": "手元の LLM（AONEXIS の自動）・外へ出ません"}
EXCLUDED_PREFIXES = ("cloud:anthropic/",)       # Claude の API は使わない（定額の CLI だけ・API キーを作らない決まり）


def is_cloud(model: str) -> bool:
    return str(model or "").startswith("cloud:")


def short_name(name: str) -> str:
    """機器の小さな画面へ出す短い名前（最後の / の後ろ・16 字まで）。"""
    return str(name or "").rsplit("/", 1)[-1].strip()[:16]


async def choices() -> list[dict]:
    """機器が選べる一覧（id・name・short・where=local|cloud・hint）。先頭は既定（id 空）。"""
    from app.workflows.router import build_model_choices

    data = await build_model_choices(secret=False)
    out = [DEFAULT_ENTRY | {"short": short_name(DEFAULT_ENTRY["name"])}]
    seen = {""}
    for group in data.get("groups", []):
        for item in group.get("models", []):
            mid = str(item.get("id") or "")
            if not mid or mid == "auto" or mid in seen or not item.get("chat"):
                continue
            if mid.startswith(EXCLUDED_PREFIXES) or mid.startswith(("opencode/", "opencode-go/")):
                continue
            seen.add(mid)
            out.append({"id": mid, "name": str(item.get("name") or mid), "short": short_name(str(item.get("name") or mid)),
                        "where": "cloud" if item.get("external") else "local", "hint": str(item.get("hint") or "")})
    return out


def describe(model: str, items: list[dict] | None = None) -> dict:
    """今の選択の表示（id・name・short・where）。一覧に無ければ id から素朴に作る。"""
    for item in items or []:
        if item["id"] == model:
            return {k: item[k] for k in ("id", "name", "short", "where")}
    if not model:
        return {k: DEFAULT_ENTRY[k] for k in ("id", "name", "where")} | {"short": short_name(DEFAULT_ENTRY["name"])}
    return {"id": model, "name": model, "short": short_name(model), "where": "cloud" if is_cloud(model) else "local"}


async def validate(model: str) -> str:
    """機器から選べるのは一覧にあるものだけ。空は既定へ戻す。"""
    model = str(model or "").strip()
    if not model:
        return ""
    if model not in {item["id"] for item in await choices()}:
        raise HTTPException(status_code=422, detail="一覧にないモデルは選べません")
    return model


def current(device_id: str) -> str:
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        return str(device.model or "") if device else ""


def save(device_id: str, model: str) -> None:
    with SessionLocal() as db:
        device = db.get(CompanionDevice, device_id)
        if device is not None:
            device.model = model
            db.commit()


class Route:
    """この発話の行き先。target=None は既定（手元の自動）。note は機器で落としたときの一言。"""

    def __init__(self, target: tuple[str, str] | None = None, note: str = "") -> None:
        self.target = target
        self.note = note


def usable(model: str) -> bool:
    """選んだモデルが、いま行き先として使えるか（登録・許可・解決。上限はゲートウェイが送る直前に判定し、落ちたら talk 側で手元へ落とす）。"""
    from app.models_mgmt import gateway

    if is_cloud(model):
        from app.models_mgmt import cloud

        return not model.startswith(EXCLUDED_PREFIXES) and cloud.usable(model, caller="assistant")
    try:
        gateway.resolve_internal_target(gateway.base_url(), model)
    except HTTPException:
        return False
    return True


def route_for(device_id: str, conv_id: str) -> Route:
    """機器の選択 → この発話の行き先。同期（to_thread で呼ぶ）。"""
    from app.models_mgmt import gateway

    model = current(device_id)
    if not model:
        return Route()
    if is_cloud(model):
        with SessionLocal() as db:
            conv = db.get(Conversation, conv_id)
            if conv is not None and conv.confidential_at is not None:
                return Route(note=LOCAL_NOTE)       # 秘密の会話はクラウドへ出さない
    if not usable(model):
        return Route(note=UNAVAILABLE_NOTE)
    return Route((gateway.base_url(), model))


async def route(device_id: str, conv_id: str) -> Route:
    return await asyncio.to_thread(route_for, device_id, conv_id)
