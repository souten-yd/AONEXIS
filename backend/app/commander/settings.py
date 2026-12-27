"""Nexarch（AI Commander）の全体の設定。自動再開で送る文言と、チームの既定（T3b: 既定のチームリーダー・既定の役割）。

`data/ai-commander/settings.json`（0600）。コンソールごとの文言（tmux の印 @cd-commander-resume_message）が
あればそちらが勝ち、無ければここの文言、ここも無ければ DEFAULT_RESUME_MESSAGE。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from app.config import data_dir

DEFAULT_RESUME_MESSAGE = "続けてください"
MESSAGE_MAX = 500


def _path() -> Path:
    return data_dir() / "ai-commander" / "settings.json"


def _read() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def clean_message(value: str) -> str:
    """1 行の文言（改行・tab などの制御文字は断る）。空は「使わない＝上の段に任せる」。"""
    message = value.strip()
    if len(message) > MESSAGE_MAX or any(ord(c) < 0x20 or ord(c) == 0x7f for c in message):
        raise ValueError(f"文言は {MESSAGE_MAX} 文字以内の 1 行にしてください（改行・制御文字は使えません）")
    return message


def resume_message() -> str:
    """全体の自動再開の文言（未設定なら既定）。"""
    value = _read().get("resume_message")
    return value if isinstance(value, str) and value.strip() else DEFAULT_RESUME_MESSAGE


def auto_restore() -> bool:
    """ロックしたコンソールが外から消えたとき自動で開き直すか（既定は入）。"""
    value = _read().get("auto_restore")
    return bool(value) if isinstance(value, bool) else True


def set_auto_restore(value: bool) -> None:
    data = _read()
    data["auto_restore"] = bool(value)
    _write(data)


def _write(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def default_leader() -> dict | None:
    """既定のチームリーダー（endpoint）。未設定・壊れていれば None。"""
    value = _read().get("default_leader")
    return value if isinstance(value, dict) and value.get("cli") else None


def default_roles() -> list[dict]:
    """既定の役割（新しいチームがこれを写して始まる）。未設定なら空（組み込みの 3 つを使う）。"""
    value = _read().get("default_roles")
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


_UNSET = object()


def team_root() -> str:
    """チームの保存先（親フォルダ）。未設定なら空（CodeDEV に自動の作業場所を作る今の動き）。"""
    value = _read().get("team_root")
    return value if isinstance(value, str) else ""


def clean_team_root(value: object) -> str:
    """保存先の検証（作業フォルダの決まり: /data1tb・/data2tb の中・realpath・data_dir などの禁止）。空は「未設定へ戻す」。"""
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ValueError("保存先は文字列で指定してください")
    from app.commander import workdir

    try:
        return str(workdir.resolve_dir(value))
    except (OSError, ValueError) as exc:  # PermissionError・FileNotFoundError・NotADirectoryError を含む
        raise ValueError(f"保存先を使えません: {exc}") from exc


def team_default_values() -> dict:
    """チームの設定の全体の既定（保存された分だけ。検証と組み込みの値は `team_defaults`）。"""
    value = _read().get("team_defaults")
    return dict(value) if isinstance(value, dict) else {}


def set_team_default_values(values: dict) -> None:
    """検証済みの値を、送った項目だけ重ねて保存する。"""
    data = _read()
    data["team_defaults"] = {**team_default_values(), **values}
    _write(data)


def set_team_defaults(leader: object = _UNSET, roles: list[dict] | None = None, *, team_root: object = _UNSET) -> dict:
    """既定のチームリーダー・既定の役割・チームの保存先を保存する（検証済みの値を渡す。
    渡さなかったものは変えない。leader・team_root は空なら未設定へ、roles は [] なら組み込みへ戻す）。"""
    data = _read()
    if team_root is not _UNSET:
        if team_root:
            data["team_root"] = team_root
        else:
            data.pop("team_root", None)
    if leader is not _UNSET:
        if leader:
            data["default_leader"] = leader
        else:
            data.pop("default_leader", None)
    if roles is not None:
        if roles:
            data["default_roles"] = roles
        else:
            data.pop("default_roles", None)
    _write(data)
    return get()


def team_machine() -> str:
    """チームを動かす既定の機械（ノードの id）。空ならこの機械。"""
    value = _read().get("team_machine")
    return value if isinstance(value, str) else ""


def set_team_machine(machine: str) -> dict:
    data = _read()
    data["team_machine"] = machine
    _write(data)
    return get()


def get() -> dict:
    return {"resume_message": resume_message(), "default_resume_message": DEFAULT_RESUME_MESSAGE,
            "default_leader": default_leader(), "default_roles": default_roles(), "team_root": team_root(),
            "auto_restore": auto_restore()}


def set_resume_message(value: str) -> dict:
    """全体の文言を変える。空なら既定へ戻す。"""
    message = clean_message(value)
    data = _read()
    if message:
        data["resume_message"] = message
    else:
        data.pop("resume_message", None)
    _write(data)
    return get()


def message_for(row: dict) -> str:
    """そのコンソールへ送る文言: コンソールの文言 → 全体 → 既定。"""
    own = str(row.get("commander_resume_message") or "").strip()
    return own or resume_message()
