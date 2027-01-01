"""端末・Claude Code・Codex から Add-on の道具を使う口（./deck.sh addon）。

対象: file:backend/app/addons/tool_cli.py, file:backend/app/addons/agent_mcp.py, file:deck.sh
根拠: 2026-12-28 利用者「（Mac に）インストールしていなくても推論PCにインストールしていれば…自由に使えること。例えば Mac の OpenCode や CLI からアクセスできるように」。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

TOOL = {"name": "media.generate", "description": "MediaForge: 画像を作る\n詳しい説明", "inputSchema": {"type": "object"},
        "_meta": {"addon": "media-forge", "machine": "pc"}}


@pytest.fixture()
def cli(admin_client, monkeypatch, tmp_path):
    """本体への通信だけを TestClient に替えた CLI。入っている Add-on は、推論 PC で動く media-forge 1 つ。"""
    from app.addons import tool_cli as module
    from app.addons import execution, inbox, registry
    from app.addons import agent_mcp
    from app.project_lab import service as project_lab

    (tmp_path / "CodeDEV" / "絵" / "src").mkdir(parents=True)
    monkeypatch.setattr(project_lab, "project_root", lambda: tmp_path / "CodeDEV")
    monkeypatch.setenv("AONEXIS_WORK_DIR", str(tmp_path / "CodeDEV" / "絵" / "src"))
    for name in ("CONTROL_DECK_ADDON_MCP_URL", "CONTROL_DECK_ADDON_MCP_TOKEN"):
        monkeypatch.setenv(name, "")
    seen = SimpleNamespace(calls=[], granted=[], folder=tmp_path / "CodeDEV" / "絵" / "src", module=module)

    def host(path, *, payload=None):
        import os

        url, token = os.environ["CONTROL_DECK_ADDON_MCP_URL"], os.environ["CONTROL_DECK_ADDON_MCP_TOKEN"]
        assert url.startswith("http://127.0.0.1:") and url.endswith("/api/v1/addons/agent-mcp")
        headers = {"Authorization": f"Bearer {token}", "X-Requested-With": "ControlDeck"}
        answer = admin_client.request("POST" if payload else "GET", f"/api/v1/addons/agent-mcp{path}", headers=headers, json=payload)
        if answer.status_code >= 400:
            raise module.bridge.BridgeError(answer.text)
        return answer.json()

    async def tools(_permissions, *, contract_threshold=0):
        return [TOOL]

    async def target(name, _permissions):
        return ("media-forge", "media.generate") if name == TOOL["name"] else None

    async def schema(*_args, **_kwargs):
        return {}

    async def create(_addon, _tool, arguments, **_kwargs):
        seen.calls.append(arguments)
        return SimpleNamespace(id="job1", project_id=None)

    async def wait(job):
        seen.project = job.project_id
        return {"job_id": job.id, "output": {"asset_id": "a1"}}

    monkeypatch.setattr(module.bridge, "_host_request", host)
    monkeypatch.setattr(execution, "agent_mcp_tools", tools)
    monkeypatch.setattr(execution, "agent_mcp_target", target)
    monkeypatch.setattr(execution, "agent_schema", schema)
    monkeypatch.setattr(execution, "create_agent_tool_job", create)
    monkeypatch.setattr(execution, "wait_agent_tool_job", wait)
    monkeypatch.setattr(registry, "machine_of", lambda _addon: "pc")
    monkeypatch.setattr(inbox, "of_job", lambda job: [{"name": "絵.png", "path": "/x/絵.png", "size": 1, "content_type": "image/png"}])
    monkeypatch.setattr(module.nodes, "list_nodes", lambda: [{"id": "pc", "name": "推論 PC"}])
    monkeypatch.setattr(module.grants, "create", lambda addon, user, path, kind: seen.granted.append((addon, path, kind)) or {"grant_id": f"g{len(seen.granted)}"})
    assert agent_mcp.CLI_TOOLS
    return seen


def test_a_tool_on_another_machine_is_listed_and_run_by_name(cli, capsys):
    """目的: 入れていない Add-on も、動く機械が分かる形で並び、同じ名前で使えて、届いたファイルの場所が返る。
    評価: list に「推論 PC で動く」、run の答えに received。いるフォルダのプロジェクトで頼む。資料の @ は読む許可に、@out: は書き出す許可に替わる。"""
    assert cli.module.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == ["media.generate（推論 PC で動く）", "    MediaForge: 画像を作る"]
    asked = {"prompt": "猫", "inputs": [{"grant_id": "@下絵.png"}], "to": "@out:../assets"}
    assert cli.module.main(["run", "media.generate", "--json", json.dumps(asked)]) == 0
    assert json.loads(capsys.readouterr().out)["received"][0]["path"] == "/x/絵.png"
    assert cli.calls == [{"prompt": "猫", "inputs": [{"grant_id": "g1"}], "to": "g2"}] and cli.project == "絵"
    assert cli.granted == [("media-forge", str(cli.folder / "下絵.png"), "read"), ("media-forge", str(cli.folder / "../assets"), "export")]


def test_received_files_can_be_saved_where_the_user_is(cli, monkeypatch, capsys, tmp_path):
    """目的: ほかの機械で作った物が、頼んだ人のいるフォルダへ写り、前からある同じ名前の物を壊さないこと。
    評価: --save . を 2 回で「音.wav」「音 (2).wav」。写せない場所なら、届いた物の場所を添えて断る。
    対象: tool_cli._save。根拠: 2027-01-01 利用者「Mac の OpenCode や CLI から生成したい」。"""
    from app.addons import inbox

    made = tmp_path / "箱" / "音.wav"
    made.parent.mkdir()
    made.write_bytes(b"RIFF")
    monkeypatch.setattr(inbox, "of_job", lambda job: [{"name": made.name, "path": str(made), "size": 4, "content_type": "audio/wav"}])
    for name in ("音.wav", "音 (2).wav"):
        assert cli.module.main(["run", "media.generate", "--save", "."]) == 0
        assert json.loads(capsys.readouterr().out)["received"][0]["saved"] == str(cli.folder / name)
    assert sorted(path.name for path in cli.folder.iterdir()) == ["音 (2).wav", "音.wav"] and made.read_bytes() == b"RIFF"
    assert cli.module.main(["run", "media.generate", "--save", str(made)]) == 1
    assert str(made) in capsys.readouterr().err


def test_wrong_requests_say_why(cli, capsys):
    """目的: 頼み方の誤りは、理由を出して 1 で終わる（Python の失敗の表示を見せない）。"""
    for args, why in ((["run", "media.nothing"], "使える道具: media.generate"), (["run", "media.generate", "--json", "{"], "JSON ではありません"),
                      (["run", "media.generate", "--json", "[]"], "{…} の形"), (["list", "--user", "だれか"], "利用者がいません")):
        assert cli.module.main(args) == 1
        assert why in capsys.readouterr().err
    assert cli.calls == []


def test_the_terminal_key_opens_only_addon_tools(cli, admin_client):
    """目的: 端末用の鍵では、本体の操作の道具（運用・有料の GPU・ファイルなど）を、見せも呼ばせもしない。
    評価: 一覧は Add-on の道具だけ。control_deck.* を名指しで呼んでも 404。"""
    from app.addons import agent_mcp

    cli.module._connect(cli.module._user(""))
    assert [tool["name"] for tool in cli.module.bridge._host_request("/tools")["tools"]] == ["media.generate"]
    for name in (agent_mcp.RUNPOD_LIST_TOOL, agent_mcp.OPS_STATUS_TOOL, agent_mcp.LAB_PROJECTS_TOOL, agent_mcp.REPORT_TOOL):
        with pytest.raises(cli.module.bridge.BridgeError, match="Add-on の道具だけ"):
            cli.module.bridge._host_request("/call", payload={"name": name, "arguments": {}})


def test_board_and_work_tools_are_added_only_when_asked(cli, monkeypatch, capsys):
    """目的: コンソールで開いた Claude Code・Codex が、掲示板で伝え合い、コマンドをほかの機械へ配れる。頼んだ分だけ足し、本体の操作の道具は出さない。
    評価: --with board で板の 4 本、board,work で work の 2 本も一覧に出て、名指しで呼べる（404 にならない）。足していない道具・運用の道具は 404 のまま。知らない名前は理由を出して 1。
    対象: file:backend/app/addons/tool_cli.py, file:backend/app/addons/agent_mcp.py, route:mcp-board
    根拠: docs/design-board-and-cli.md 3.3（入口は ./deck.sh addon mcp 1 つ）。板への通信は偽物。"""
    from app.addons import agent_mcp
    from app.board import tools as board_tools

    board, work = set(agent_mcp.CLI_EXTRA["board"]), set(agent_mcp.CLI_EXTRA["work"])
    assert len(board) == 4 and len(work) == 2
    listed = lambda: {tool["name"] for tool in cli.module.bridge._host_request("/tools")["tools"]}      # noqa: E731,SLF001
    cli.module._connect(cli.module._user(""), ("board",))
    assert listed() == {"media.generate"} | board
    monkeypatch.setattr(board_tools, "read", lambda args: {"count": 0, "lines": []})
    assert cli.module.bridge._host_request("/call", payload={"name": board_tools.READ_TOOL, "arguments": {}}) is not None
    for name in (*work, agent_mcp.OPS_STATUS_TOOL, agent_mcp.REPORT_TOOL):
        with pytest.raises(cli.module.bridge.BridgeError, match="Add-on の道具だけ"):
            cli.module.bridge._host_request("/call", payload={"name": name, "arguments": {}})
    cli.module._connect(cli.module._user(""), ("work", "board"))
    assert listed() == {"media.generate"} | board | work
    with pytest.raises(cli.module.bridge.BridgeError, match="Add-on の道具だけ"):
        cli.module.bridge._host_request("/call", payload={"name": agent_mcp.OPS_STATUS_TOOL, "arguments": {}})
    assert cli.module.main(["mcp", "--with", "board,ops"]) == 1 and "board, work" in capsys.readouterr().err


def test_the_tools_work_without_opencode(admin_client):
    """目的: OpenCode を入れていない機械でも、Claude Code・Codex・コマンドから道具の口が使える。"""
    assert admin_client.get("/api/v1/addons/agent-mcp/tools").status_code == 401
