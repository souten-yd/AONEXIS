"""`./deck.sh addon …` の中身（端末の利用者・Claude Code・Codex が、Add-on の道具を使う）。

この機械の AONEXIS に頼む。ほかの機械で動く Add-on（設定「仕事の配り方」）も同じ名前で使え、成果物はこの機械に届く。
プロジェクトのフォルダ（CodeDEV の中）で呼べば、成果物はそのプロジェクトに入る。

  ./deck.sh addon list [--json]
  ./deck.sh addon show <道具>
  ./deck.sh addon run <道具> [--json '{"prompt": "…", "inputs": [{"grant_id": "@下絵.png"}]}'] [--save <フォルダ>]
  ./deck.sh addon mcp
  どれも [--with board,work] を付けられる
  --save は、ほかの機械で作った物の写しをそのフォルダにも置く（. なら、いるフォルダ。同じ名前があれば番号を付ける）

@<ファイル> は、その場でファイルを読む許可に替わる（@out:<フォルダ> は、書き出す許可）。run の --json は - で標準入力からも読める。
mcp は、MCP に対応した AI の道具箱になる。登録の例:
  claude mcp add aonexis -- <AONEXIS の置き場>/deck.sh addon mcp
  codex mcp add aonexis -- <AONEXIS の置き場>/deck.sh addon mcp
例: ./deck.sh addon run control_deck.board_read --with board --json '{"kind": "question"}'
--with board は掲示板（board_post・board_read・board_ask・board_claim。ほかの機械の AI と伝え合う）、--with work はコマンドをほかの機械へ配る道具（work_run・work_status）を足す。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.addon_runtime import grants
from app.addons import agent_mcp, execution
from app.config import get_config
from app.database import SessionLocal
from app.integrations.opencode import addon_mcp_bridge as bridge
from app.models import User
from app.models_mgmt import nodes
from app.project_lab import service as project_lab
from app.security.deps import user_permissions

USAGE = (__doc__ or "").split("\n\n", 1)[1]


class Asked(Exception):
    """頼み方の誤り。"""


def _here() -> Path:
    return Path(os.environ.get("AONEXIS_WORK_DIR") or os.getcwd()).resolve()


def _user(name: str) -> int:
    """道具を使う利用者。名前を省けば、最初の有効な利用者（1 人で使う機械では持ち主）。"""
    with SessionLocal() as db:
        for user in db.scalars(select(User).where(User.is_active).order_by(User.id)):
            if name in ("", user.username) and "workflows.run" in user_permissions(user):
                return user.id
    raise Asked(f"Add-on を使える利用者がいません{f'（{name}）' if name else ''}")


def _project() -> str | None:
    """いるフォルダの入っているプロジェクト。"""
    root = project_lab.project_root().resolve()
    parts = _here().relative_to(root).parts if _here().is_relative_to(root) else ()
    return parts[0] if parts and not parts[0].startswith(".") else None


def _connect(user_id: int, extra: tuple[str, ...] = ()) -> None:
    """橋（addon_mcp_bridge）に、この機械の AONEXIS への道を教える。extra は Add-on のほかに足す道具（board・work）。"""
    os.environ["CONTROL_DECK_ADDON_MCP_URL"] = f"http://127.0.0.1:{get_config().server.port}/api/v1/addons/agent-mcp"
    try:
        os.environ["CONTROL_DECK_ADDON_MCP_TOKEN"] = agent_mcp.issue_cli_token(user_id, project_id=_project(), extra=extra)
    except ValueError as exc:
        raise Asked(str(exc)) from exc


def _granted(value: Any, addon_id: str, user_id: int) -> Any:
    if isinstance(value, dict):
        return {key: _granted(item, addon_id, user_id) for key, item in value.items()}
    if isinstance(value, list):
        return [_granted(item, addon_id, user_id) for item in value]
    if not isinstance(value, str) or not value.startswith("@"):
        return value
    kind, path = ("export", value[5:]) if value.startswith("@out:") else ("read", value[1:])
    try:
        return grants.create(addon_id, user_id, str(_here() / path), kind)["grant_id"]
    except (OSError, ValueError, grants.GrantError) as exc:
        raise Asked(f"{path} を渡せません: {exc}") from exc


def _save(answer: dict[str, Any], folder: str) -> None:
    """ほかの機械から届いた物を、頼んだ人のフォルダへ写す。同じ名前の物は消さずに、番号を付ける。"""
    target = _here() / Path(folder).expanduser()
    try:
        target.mkdir(parents=True, exist_ok=True)
        for item in answer.get("received") or []:
            source, count = Path(item["path"]), 1
            while True:
                path = target / (source.name if count == 1 else f"{source.stem} ({count}){source.suffix}")
                try:
                    with source.open("rb") as read, path.open("xb") as write:
                        shutil.copyfileobj(read, write)
                    break
                except FileExistsError:
                    count += 1
            item["saved"] = str(path)
    except OSError as exc:
        raise Asked(f"作れましたが、{target} へ写せません: {exc.strerror or exc}。届いた物: {', '.join(item['path'] for item in answer.get('received') or [])}") from exc


def _tool(name: str) -> dict[str, Any]:
    tools = {tool["name"]: tool for tool in bridge._host_request("/tools")["tools"]}      # noqa: SLF001
    found = execution._match_tool_name(name, list(tools))                                 # noqa: SLF001
    if found is None:
        raise Asked(f"{name} という道具はありません。使える道具: {', '.join(tools) or 'なし'}")
    return tools[found]


def _line(tool: dict[str, Any], machines: dict[str, str]) -> str:
    machine = (tool.get("_meta") or {}).get("machine")
    return f"{tool['name']}{f'（{machines.get(machine, machine)} で動く）' if machine else ''}\n    {tool['description'].splitlines()[0]}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="./deck.sh addon", usage=f"\n{USAGE}")
    subs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("list", "show", "run", "mcp"):
        sub = subs.add_parser(verb, usage=f"\n{USAGE}")
        sub.add_argument("--user", default="")
        if verb in ("show", "run"):
            sub.add_argument("tool")
        if verb == "list":
            sub.add_argument("--json", action="store_true")
        if verb == "run":
            sub.add_argument("--json", default="{}")
            sub.add_argument("--save", default="", metavar="フォルダ")
        sub.add_argument("--with", dest="extra", default="", help="Add-on のほかに足す道具（board,work）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        user_id = _user(args.user)
        _connect(user_id, tuple(part for part in args.extra.split(",") if part))
        if args.verb == "mcp":
            return bridge.main()
        if args.verb == "list":
            tools = bridge._host_request("/tools")["tools"]                               # noqa: SLF001
            machines = {node["id"]: node["name"] for node in nodes.list_nodes()}
            lines = [_line(tool, machines) for tool in tools]
            print(json.dumps(tools, ensure_ascii=False) if args.json else "\n".join(lines) or "使える Add-on の道具はありません")
            return 0
        tool = _tool(args.tool)
        if args.verb == "show":
            print(json.dumps(tool, ensure_ascii=False, indent=2))
            return 0
        try:
            arguments = json.loads(sys.stdin.read() if args.json == "-" else args.json)
        except ValueError as exc:
            raise Asked(f"--json が JSON ではありません: {exc}") from exc
        if not isinstance(arguments, dict):
            raise Asked("--json は {…} の形で渡してください")
        if addon_id := (tool.get("_meta") or {}).get("addon"):
            arguments = _granted(arguments, addon_id, user_id)
        answer = bridge._host_request("/call", payload={"name": tool["name"], "arguments": arguments})      # noqa: SLF001
        if args.save:
            _save(answer, args.save)
        print(json.dumps(answer, ensure_ascii=False, indent=2))
        return 0
    except (Asked, bridge.BridgeError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
