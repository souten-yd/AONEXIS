"""AI Commander の API。権限は Terminal と同じ（terminal.use）。

- GET    /commander/clis                    CLI の一覧（導入済みか・アカウントを分けられるか）
- GET    /commander/accounts/{cli}          アカウントの一覧（ログイン済みの印つき）
- POST   /commander/accounts/{cli}          アカウントの作成
- DELETE /commander/accounts/{cli}/{name}    アカウントの削除（ログインの情報も消える。既定は一覧から外すだけ）
- POST   /commander/accounts/{cli}/default/restore  外した既定のアカウントを一覧へ戻す
- PUT    /commander/accounts/{cli}/{name}/label  画面の名前（既定のアカウントにも付けられる）
- GET    /commander/consoles                コンソールの一覧（commander_locked は boolean）
- POST   /commander/consoles                コンソールを個数ぶん開く
- PUT    /commander/consoles/{session_id}/lock  コンソールの鍵（ロック）の付け外し
- DELETE /commander/consoles/{session_id}   コンソールを閉じる（ロック中は 409）
- DELETE /commander/consoles                コンソールを一括で閉じる（ロックは飛ばして数を返す）
- /commander/teams ...                      AI チーム（タスク板・送り込み。commander/teams.py）

アカウントの作成・削除とコンソールの作成・削除は監査ログへ残す
（アカウントのフォルダにはログインの情報が入るため）。
endpoint は def で threadpool へ任せる（tmux の subprocess で event loop を止めない）。
コンソールを開くだけは async で、OpenCode のときに LLM を裏で温めてから threadpool で開く。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.commander import accounts, consoles, teams, workdir
from app.database import get_db
from app.models import User
from app.schemas.commander import (
    AccountCreate, AccountLabel, CommanderSettingsBody, ConsoleAutoResume, ConsoleCreate, ConsoleLock,
    ResumeMessage, UsageStatusline, WorkdirPath,
)
from app.security.deps import require_permission, sight
from app.terminals.router import streams



def _own_team(request: Request, user: User = Depends(require_permission("terminal.use"))) -> None:
    """道に {team_id} のある口は全部、本人と管理者だけ。足した口もここを通る。"""
    team_id, sees = request.path_params.get("team_id"), sight(user)
    if team_id is not None and not sees(0) and not any(team["id"] == team_id and sees(team.get("owner_user_id")) for team in teams.load_all()):
        raise HTTPException(status_code=404, detail="チームが見つかりません")


router = APIRouter(prefix="/commander", tags=["commander"], dependencies=[Depends(_own_team)])
logger = logging.getLogger(__name__)
# OpenCode の LLM を温める task（GC されないよう持っておく。OpenCode 画面と同じ方式）
_warmups: set[asyncio.Task] = set()


def _cli_or_400(cli_id: str) -> accounts.CliDef:
    try:
        return consoles.console_cli(cli_id)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"不明な CLI です: {cli_id}") from None


@router.get("/clis")
def list_clis(user: User = Depends(require_permission("terminal.use"))):
    del user
    return {"clis": [accounts.cli_info(cli) for cli in accounts.CLIS.values()]}


@router.get("/accounts/{cli_id}")
def list_accounts(cli_id: str, user: User = Depends(require_permission("terminal.use"))):
    del user
    cli = _cli_or_400(cli_id)
    return {"cli": accounts.cli_info(cli), "accounts": accounts.list_accounts(cli),
            "default_hidden": cli.id in accounts.hidden_defaults()}


@router.post("/accounts/{cli_id}", status_code=201)
def create_account(
    cli_id: str,
    body: AccountCreate,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    cli = _cli_or_400(cli_id)
    try:
        accounts.create_account(cli, body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(
        db, "commander.account.create", user=user, resource_type="commander_account",
        resource_id=f"{cli.id}/{body.name}", request=request,
    )
    return {"name": body.name, "logged_in": False}


@router.delete("/accounts/{cli_id}/{name}", status_code=204)
def delete_account(
    cli_id: str,
    name: str,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """アカウントをフォルダごと削除する。中のログインの情報も消える（確認は画面側）。

    既定のアカウント（CLI 自身の設定）は Nexarch の一覧から外すだけで、資格情報には触らない。
    """
    cli = _cli_or_400(cli_id)
    if name == accounts.DEFAULT_ACCOUNT:
        accounts.hide_default(cli)
        audit.record(
            db, "commander.account.hide_default", user=user, resource_type="commander_account",
            resource_id=f"{cli.id}/{name}", request=request,
        )
        return
    try:
        accounts.delete_account(cli, name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit.record(
        db, "commander.account.delete", user=user, resource_type="commander_account",
        resource_id=f"{cli.id}/{name}", request=request,
    )


@router.post("/accounts/{cli_id}/default/restore", status_code=204)
def restore_default_account(
    cli_id: str,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """一覧から外した既定のアカウントを、一覧へ戻す。"""
    cli = _cli_or_400(cli_id)
    accounts.restore_default(cli)
    audit.record(
        db, "commander.account.restore_default", user=user, resource_type="commander_account",
        resource_id=f"{cli.id}/{accounts.DEFAULT_ACCOUNT}", request=request,
    )


@router.put("/accounts/{cli_id}/{name}/label")
def set_account_label(
    cli_id: str,
    name: str,
    body: AccountLabel,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """アカウントに画面の名前を付ける（空で外す）。既定のアカウントにも付けられる。"""
    cli = _cli_or_400(cli_id)
    try:
        label = accounts.set_account_label(cli, name, body.label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit.record(
        db, "commander.account.label", user=user, resource_type="commander_account",
        resource_id=f"{cli.id}/{name}", request=request,
    )
    return {"name": name, "label": label}


def _warm_opencode_llm() -> None:
    """OpenCode は ControlDeck の起動の hook を通らないので、設定の LLM を裏で起こしておく（待たない）。"""
    from app.integrations.opencode import provider
    from app.models_mgmt import local_llm

    endpoint = str(provider.get_settings().get("base_url") or "").strip().rstrip("/")
    if not endpoint:
        return
    model = str(provider.get_settings().get("model") or "").strip()
    task = asyncio.create_task(local_llm.ensure_ready_by_base_url(endpoint, model=model, usage="nexarch"))
    _warmups.add(task)
    task.add_done_callback(_warmups.discard)


def _workdir_http(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/workdir/roots")
def workdir_roots(user: User = Depends(require_permission("terminal.use"))):
    del user
    return workdir.list_roots()


@router.get("/workdir/list")
def workdir_list(path: str, user: User = Depends(require_permission("terminal.use"))):
    del user
    try:
        return workdir.list_dirs(path)
    except (PermissionError, FileNotFoundError, NotADirectoryError, ValueError) as exc:
        raise _workdir_http(exc) from exc


@router.post("/workdir/directory")
def workdir_mkdir(
    body: WorkdirPath,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    try:
        created = workdir.make_directory(body.path)
    except (PermissionError, FileNotFoundError, NotADirectoryError, ValueError) as exc:
        raise _workdir_http(exc) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail="同じ名前があります") from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"フォルダを作れません: {exc.strerror}") from exc
    audit.record(db, "commander.workdir.mkdir", user=user, resource_type="commander_workdir",
                 resource_id=created, request=request)
    return {"ok": True, "path": created}


def _consoles(user: User) -> list[dict]:
    sees = sight(user)
    return [row for row in consoles.list_consoles() if sees(row.get("owner"))]


@router.get("/consoles")
def list_consoles(user: User = Depends(require_permission("terminal.use"))):
    return {"consoles": _consoles(user)}


@router.post("/consoles", status_code=201)
async def create_consoles(
    body: ConsoleCreate,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    cli = _cli_or_400(body.cli)
    if not accounts.is_installed(cli):
        raise HTTPException(status_code=400, detail=f"{cli.name} は導入されていません")
    if body.account != accounts.DEFAULT_ACCOUNT and not cli.env_targets and not cli.connector:
        raise HTTPException(status_code=400, detail=f"{cli.name} は既定のアカウントだけ使えます")
    if cli.connector == accounts.CONNECTOR_CONTROLDECK_OPENCODE:
        try:
            _warm_opencode_llm()
        except Exception:  # noqa: BLE001 - 温めに失敗してもコンソールは開く
            logger.exception("OpenCode の LLM を温められませんでした")
    cwd = body.cwd
    workspace: dict | None = None
    if body.new_workspace is not None:
        # 作る前に、CodeDEV が Nexarch の作業フォルダのルートの中か確かめる（外なら作らない）
        from app.integrations.opencode import projects as auto_projects

        try:
            await asyncio.to_thread(workdir.resolve_dir, str(auto_projects.codedev_root()))
            workspace = await asyncio.to_thread(
                auto_projects.create_auto_project, "nexarch", body.new_workspace.name)
            cwd = workspace["path"]
        except (PermissionError, FileNotFoundError, NotADirectoryError, auto_projects.ProjectError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail="作業場所を作れません") from exc
    try:
        result = await asyncio.to_thread(
            consoles.create_consoles,
            cli=cli, account=body.account, cwd=cwd,
            count=body.count, label=body.label, created_by=user.username, user_id=user.id,
            model=body.model, effort=body.effort,
        )
    except PermissionError as exc:  # files.resolve の許可の外
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except NotADirectoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:  # アカウント名・環境変数の不正
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:  # 作業フォルダ・アカウントが見つからない
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(
        db, "commander.console.create", user=user, resource_type="commander_console",
        resource_id=f"{cli.id}/{body.account}",
        request=request,
        metadata={
            "cli": cli.id,
            "account": body.account,
            "count": body.count,
            "opened": len(result["opened"]),
            "cwd": cwd,
            "label": body.label,
            **({"new_workspace": workspace["folder"]} if workspace else {}),
        },
    )
    if workspace:
        result["workspace"] = workspace
    return result


@router.put("/consoles/{session_id}/autoresume")
def set_console_autoresume(
    session_id: str,
    body: ConsoleAutoResume,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """上限からの自動再開をコンソールごとに入り切りする（既定は入）。"""
    from app.terminals.manager import manager

    if not any(s.get("id") == session_id for s in _consoles(user)):
        raise HTTPException(status_code=404, detail="コンソールが見つかりません")
    if body.enabled:
        manager.clear_marks(session_id, ("autoresume",))
    else:
        manager.tag_session(session_id, {"autoresume": "off"})
    audit.record(db, "commander.console.autoresume_setting", user=user, resource_type="commander_console",
                 resource_id=session_id, request=request, metadata={"enabled": body.enabled})
    return {"ok": True, "enabled": body.enabled}


@router.put("/accounts/claude/{name}/usage-statusline")
def set_usage_statusline(
    name: str,
    body: UsageStatusline,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """Claude のアカウントの設定に、5 時間・週の使用率を書く statusline を足す・外す（Nexarch の外の分も取る）。"""
    from app.commander import usage

    if name != accounts.DEFAULT_ACCOUNT and not accounts.account_exists(accounts.CLIS["claude"], name):
        raise HTTPException(status_code=404, detail="アカウントが見つかりません")
    try:
        state = usage.set_account_statusline(name, body.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(db, "commander.account.usage_statusline", user=user, resource_type="commander_account",
                 resource_id=f"claude/{name}", request=request, metadata={"enabled": body.enabled})
    return {"name": name, "usage_statusline": state}


@router.get("/settings")
def get_settings(user: User = Depends(require_permission("terminal.use"))):
    """全体の設定（自動再開の文言）。"""
    del user
    from app.commander import settings as commander_settings

    return commander_settings.get()


@router.put("/settings")
def put_settings(
    body: CommanderSettingsBody,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """全体の設定。送った欄だけ変える（resume_message を省略してもリセットしない）。"""
    from app.commander import settings as commander_settings

    changed: dict = {}
    if body.resume_message is not None:
        try:
            commander_settings.set_resume_message(body.resume_message)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        changed["resume_message"] = bool(body.resume_message)
    if body.auto_restore is not None:
        commander_settings.set_auto_restore(body.auto_restore)
        changed["auto_restore"] = body.auto_restore
    audit.record(db, "commander.settings", user=user, resource_type="commander", resource_id="settings",
                 request=request, metadata=changed or None)
    return commander_settings.get()


@router.put("/consoles/{session_id}/resume-message")
def set_console_resume_message(
    session_id: str,
    body: ResumeMessage,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """そのコンソールだけの再開の文言。空なら全体の設定を使う。"""
    from app.commander import settings as commander_settings
    from app.terminals.manager import manager

    if not any(s.get("id") == session_id for s in _consoles(user)):
        raise HTTPException(status_code=404, detail="コンソールが見つかりません")
    try:
        message = commander_settings.clean_message(body.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if message:
        manager.tag_session(session_id, {"resume_message": message})
    else:
        manager.clear_marks(session_id, ("resume_message",))
    audit.record(db, "commander.console.resume_message", user=user, resource_type="commander_console",
                 resource_id=session_id, request=request, metadata={"own": bool(message)})
    return {"ok": True, "message": message}


@router.put("/consoles/{session_id}/lock")
def set_console_lock(
    session_id: str,
    body: ConsoleLock,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """コンソールの鍵（ロック）の付け外し。body={locked:boolean} → {ok:true,locked:boolean}。

    鍵のかかったコンソールは誰にも勝手に閉じられない（manager.kill_session の中央ガード）。
    外すのはこの操作（terminal.use の利用者。画面）だけで、AI・MCP へは公開しない。
    情報（cli・account・cwd・label・model・effort・owner）は data へ保存する
    （commander/locks.py。tmux が消えた後も分かるように）。
    """
    from app.commander import locks

    console = next((s for s in _consoles(user) if s.get("id") == session_id), None)
    if body.locked:
        if console is None:
            raise HTTPException(status_code=404, detail="コンソールが見つかりません")
        from app.terminals.manager import SessionStateError

        try:
            locks.lock_console(console, user=user)
        except (OSError, SessionStateError, locks.LockStoreError) as exc:
            # 保存・tmux を確かめられない。成功を装わない（付いたかどうか不明なら保存が保護を続ける）
            raise HTTPException(status_code=503, detail="ロックをかけられませんでした") from exc
        except (RuntimeError, KeyError) as exc:
            # セッションが今まさに消えた等。一覧へ戻してもらう
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        audit.record(
            db, "commander.console.lock", user=user, resource_type="commander_console",
            resource_id=session_id, request=request,
            metadata={
                "cli": console.get("commander_cli", ""),
                "account": console.get("commander_account", ""),
                "label": console.get("commander_label", ""),
            },
        )
        return {"ok": True, "locked": True}
    # 解除。tmux にセッションがもう無い（外から消えた）コンソールでも、保存の記録は消せる。
    try:
        if console is None and ((entry := locks.find_entry(session_id)) is None or not sight(user)(entry.get("owner_id"))):
            raise HTTPException(status_code=404, detail="コンソールが見つかりません")
        locks.unlock_console(session_id)
    except (OSError, RuntimeError, KeyError) as exc:
        raise HTTPException(status_code=503, detail="ロックを解除できませんでした。保護を継続します") from exc
    audit.record(
        db, "commander.console.unlock", user=user, resource_type="commander_console",
        resource_id=session_id, request=request,
        metadata={"cli": (console or {}).get("commander_cli", "")},
    )
    return {"ok": True, "locked": False}


@router.delete("/consoles")
def close_all_consoles(
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    """コンソールを一括で閉じる。ロックのかかったコンソールは飛ばして数を返す。

    応答は {closed:number, skipped_locked:number}。ロックは画面で外してもらう前提で、
    ここでは 1 つも閉じない（409 にしない。一括の途中で 1 つ引っかかると全部止まるので）。
    """
    from app.terminals.manager import SessionLockedError

    closed = 0
    skipped_locked = 0
    failed = False
    for row in _consoles(user):
        sid = str(row["id"])
        if row.get("commander_locked"):
            skipped_locked += 1
            continue
        try:
            consoles.close_console(sid)
        except SessionLockedError:
            # 一覧を見てから鍵をかけられた競合。中央ガードが守ったので飛ばしとして数える
            skipped_locked += 1
            continue
        except (OSError, RuntimeError):
            # 確認・終了できない。閉じた分は監査へ残してから 503（残りは閉じない）
            failed = True
            break
        streams.close_session(sid)  # 終了が確かなものだけ接続を閉じる
        closed += 1
    audit.record(
        db, "commander.console.close_all", user=user, resource_type="commander_console",
        resource_id="all", request=request,
        metadata={"closed": closed, "skipped_locked": skipped_locked, **({"failed": True} if failed else {})},
    )
    if failed:
        raise HTTPException(status_code=503, detail="状態を確認できないため閉じませんでした")
    return {"closed": closed, "skipped_locked": skipped_locked}


@router.delete("/consoles/{session_id}")
def delete_console(
    session_id: str,
    request: Request,
    user: User = Depends(require_permission("terminal.use")),
    db: Session = Depends(get_db),
):
    from app.terminals.manager import SESSION_LOCKED_MESSAGE, SessionLockedError

    # 終了に成功してから WS を閉じる。中央 guard が断ったときは接続も保つ。
    console = next(
        (s for s in _consoles(user) if s.get("id") == session_id), None,
    )
    if console is None:
        raise HTTPException(status_code=404, detail="コンソールが見つかりません")
    if console.get("commander_locked"):
        # streams.close_session より前に断る（接続を閉じる前に拒否）
        raise HTTPException(status_code=409, detail=SESSION_LOCKED_MESSAGE)
    try:
        consoles.close_console(session_id)
    except SessionLockedError as exc:
        # 一覧を見てから鍵をかけられた競合も中央ガードが守る
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="セッションを閉じられませんでした") from exc
    streams.close_session(session_id)
    audit.record(
        db, "commander.console.kill", user=user, resource_type="commander_console",
        resource_id=session_id, request=request,
        metadata={
            "cli": console.get("commander_cli", ""),
            "account": console.get("commander_account", ""),
        },
    )
    return {"ok": True}


# ---------------------------------------------------------------- AI チーム（T1）。保存と検証は commander/teams.py

class _TeamName(BaseModel):
    name: str = Field(max_length=200)
    # AI アシスタントから作るときは created_by="assistant" と、その会話の作業場所（workdir。検証は teams.py）
    workdir: str = Field(default="", max_length=4096)
    created_by: str = Field(default="", max_length=20)


class _TeamUpdate(BaseModel):
    """チームの名前・前提（brief）・送る前のリセット。送った欄だけ変える（検証は teams.py）。"""
    name: str | None = Field(default=None, max_length=200)
    brief: str | None = Field(default=None, max_length=20000)
    reset_before_dispatch: bool | None = None
    on_limit: str | None = Field(default=None, max_length=20)
    fallback: list[str] | None = Field(default=None, max_length=60)
    max_parallel: int | None = None
    local_parallel: int | None = None
    auto_run: bool | None = None
    git_init: bool | None = None
    web_research: bool | None = None
    # 閉じたチーム（ローカルだけ）: ローカル LLM 以外の担い手・外部のモデル・Web の調査を断る。既定は切
    local_only: bool | None = None
    # 再起動で中断されたチームリーダーを自動で続きから再開する。既定は入
    auto_resume: bool | None = None
    # 資料の区分（public・open・dev。空は「分からない」＝RunPod の担い手を使えない）と RunPod の API サーバーの設定
    data_class: str | None = Field(default=None, max_length=10)
    runpod: dict[str, Any] | None = None
    autonomy: str | None = Field(default=None, max_length=10)
    # OpenCode の担い手の箱の外向きの関所（許可リスト）。default = 全体の設定に従う・on・off（このチームだけ）
    opencode_egress: str | None = Field(default=None, max_length=10)
    # スウォーム（担い手の自動の増減・仕事の分割・fanout・受け渡し）。既定は切。上限は検証（teams.py）
    swarm: bool | None = None
    swarm_max: int | None = None
    swarm_day_tokens: int | None = None
    swarm_task_tokens: int | None = None
    # 既定へ戻す項目（「このチームだけ」の印を外し、今の全体の既定の値にする）
    reset: list[str] | None = Field(default=None, max_length=20)


class _TeamMembers(BaseModel):
    members: list[dict[str, Any]] = Field(max_length=50)


class _TeamRoles(BaseModel):
    roles: list[dict[str, Any]] = Field(max_length=20)


class _TeamLeader(BaseModel):
    leader: dict[str, Any] | None = None


class _AutoTeam(BaseModel):
    """目標からチームを作る（チームリーダーが計画する）。作業場所が空なら新しい自動の作業場所。

    input_paths はチームへ渡す資料（ファイル・フォルダ）。作業場所の .nexarch/inputs へ写し、
    チームリーダーにはパスの一覧だけを渡す（brief E）。"""
    goal: str = Field(max_length=20000)
    name: str = Field(default="", max_length=200)
    workdir: str = Field(default="", max_length=4096)
    input_paths: list[str] | None = Field(default=None, max_length=20)
    machine: str = Field(default="", max_length=64)       # 動かす機械（ノードの id）。空ならこの機械


class _LeaderRun(BaseModel):
    goal: str = Field(max_length=20000)
    input_paths: list[str] | None = Field(default=None, max_length=20)


class _Answer(BaseModel):
    answer: str = Field(min_length=1, max_length=2000)


class _HandoffChoice(BaseModel):
    endpoint: dict[str, Any]
    add_to_secondary: bool = False


class _TeamDefaults(BaseModel):
    default_leader: dict[str, Any] | None = None
    default_roles: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    # チームの保存先（親フォルダ）。渡したときだけ変える・空文字は未設定へ戻す
    team_root: str | None = Field(default=None, max_length=4096)


class _TeamNotify(BaseModel):
    notify: bool


class _TaskBody(BaseModel):
    """作成・更新で使う欄。更新は送った欄だけ変える（検証は teams.py）。"""
    title: str | None = Field(default=None, max_length=1000)
    goal: str | None = Field(default=None, max_length=20000)
    acceptance: str | None = Field(default=None, max_length=20000)
    files: list[str] | None = Field(default=None, max_length=200)
    # 文字列（従来）と {command, cwd}（作業フォルダを指定・brief E）の両方を受ける
    checks: list[str | dict[str, Any]] | None = Field(default=None, max_length=100)
    assignee: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=20)
    role: str | None = Field(default=None, max_length=16)
    # 同じ仕事を N 人で解いて 1 つを採る（スウォームが入のときだけ効く。1〜4）・先に終わらせる仕事の番号
    fanout: int | None = None
    depends_on: list[int] | None = Field(default=None, max_length=20)


class _ReportBody(BaseModel):
    summary: str = Field(max_length=10000)
    changed_files: list[str] = Field(default_factory=list, max_length=200)
    tests: str = Field(default="", max_length=10000)
    verify: str = Field(default="", max_length=10000)
    remaining: str = Field(default="", max_length=10000)


def _team_call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except teams.TeamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _elsewhere(team_id: str, tool: str, arguments: dict[str, Any]) -> dict | None:
    """ほかの機械で動いているチームなら、同じ操作を動いている機械へ渡し、答えを返す（docs/remote-teams.md）。この機械のチームなら None。"""
    from app.commander import leader_mcp, remote_teams

    team = _leader_call(leader_mcp._read, team_id)  # noqa: SLF001
    if not teams.is_remote(team):
        return None
    return _team_call(remote_teams.tool, team, f"control_deck.nexarch_team_{tool}", arguments, trusted=True)


def _only_here(team_id: str) -> None:
    """板を手で動かす操作。ほかの機械で動いているチームではできない（板にあるのは写し）。"""
    _team_call(lambda: teams.refuse_remote(teams._find_team(teams.load_all(), team_id)))  # noqa: SLF001


def _latest(team_id: str) -> dict:
    return _team_call(teams._find_team, teams.load_all(), team_id)  # noqa: SLF001


def _team_audit(db, user, request, action: str, team_id: str, **meta) -> None:
    audit.record(db, f"commander.team.{action}", user=user, resource_type="commander_team",
                 resource_id=team_id, request=request, metadata=meta or None)


# 一覧の要約（?summary=true）に残す項目。携帯で 15 秒ごとに取り直す画面（Commander の
# 引き継ぎの印）は、チームの id・名前・各タスクの担当と止まった理由だけを使う。全文（報告・
# 実行の記録・検査など）は 240KB 超になり、回線の細い端末では更新が遅れて見える。
_TEAM_SUMMARY_KEYS = ("id", "name", "created_at", "status", "remote")
_TASK_SUMMARY_KEYS = ("id", "title", "status", "assignee", "assignee_state", "blocked_reason", "report_ready")


def _teams_summary(rows: list[dict]) -> list[dict]:
    """要約。`room` は管制室の 1 行（状態・要対応・進み・担い手の数・使用量。`team_summary.summarize`）。"""
    from app.commander import team_summary

    return [
        {**{k: t[k] for k in _TEAM_SUMMARY_KEYS if k in t},
         "tasks": [{k: x[k] for k in _TASK_SUMMARY_KEYS if k in x} for x in t.get("tasks", [])],
         "room": team_summary.summarize(t, t.get("usage_total"))}
        for t in rows
    ]


def _teams_waiting(user: User) -> dict:
    from app.commander import team_summary

    sees = sight(user)
    return team_summary.waiting_count([team for team in teams.load_all() if sees(team.get("owner_user_id"))])


@router.get("/teams/attention")
async def teams_attention(user: User = Depends(require_permission("terminal.use"))):
    """ナビの印: 人を待っているチームの数（保存された形を読むだけ。tmux は見ない）。"""
    return await asyncio.to_thread(_teams_waiting, user)


@router.get("/teams")
async def list_teams(
    request: Request, summary: bool = False,
    user: User = Depends(require_permission("terminal.use")),
):
    """チーム一覧。ETag を付け、変わっていなければ 304 で本文を返さない（携帯の定期の取り直し用）。"""
    sees = sight(user)
    rows = [team for team in await asyncio.to_thread(teams.list_teams) if sees(team.get("owner_user_id"))]
    body = {"teams": _teams_summary(rows) if summary else rows}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode()
    etag = '"' + hashlib.sha1(raw).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(raw, media_type="application/json", headers=headers)


@router.post("/teams", status_code=201)
def create_team(
    body: _TeamName, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    team = _team_call(teams.create_team, body.name, workdir_path=body.workdir, created_by=body.created_by,
                      owner_user_id=user.id)
    _team_audit(db, user, request, "create", team["id"], name=team["name"], created_by=body.created_by)
    return team


@router.put("/teams/{team_id}")
def update_team(
    team_id: str, body: _TeamUpdate, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    sent, now = body.model_dump(), _latest(team_id)
    if teams.is_remote(now):
        if changed := {key: value for key, value in sent.items() if value is not None and value != now.get(key)}:
            _elsewhere(team_id, "settings", {"settings": changed})
        team = _latest(team_id)
    else:
        team = _team_call(teams.update_team, team_id, sent)
    _team_audit(db, user, request, "update", team_id, name=team["name"], brief_length=len(team.get("brief") or ""),
                reset_before_dispatch=team.get("reset_before_dispatch", True), on_limit=team.get("on_limit"),
                max_parallel=team.get("max_parallel"), local_parallel=team.get("local_parallel"),
                auto_run=team.get("auto_run"))
    return team


@router.get("/models")
def list_models(cli: str, account: str = "default", user: User = Depends(require_permission("terminal.use"))):
    """担い手のモデルと考えるレベルの自動の一覧（claude の別名・codex の models_cache・ゲートウェイ）。"""
    del user
    from app.commander import models as model_list

    try:
        return model_list.list_models(cli, account)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/model-choices")
def model_choices(team: str = "", user: User = Depends(require_permission("terminal.use"))):
    """役割の設定に並べるモデルの統合一覧（local・OpenCode・OpenRouter・Claude・Codex を 1 つにまとめたもの）。

    選んだ choice の endpoint をそのまま役割の endpoint へ渡せる（選択で CLI・接続が決まる）。外へは何も取りに行かない。
    team がほかの機械で動いているチームなら、その機械で選べる物。"""
    from app.commander import models as model_list, team_machines

    if team and sight(user)((found := _latest(team)).get("owner_user_id")) and teams.is_remote(found):
        return team_machines.choices(found["machine"])
    return model_list.role_choices()


@router.get("/team-machines")
async def team_machine_choices(user: User = Depends(require_permission("terminal.use"))):
    """チームを動かせる機械（この機械と、登録・許可のあるほかの機械）と既定。寝ている機械は起こさない。"""
    del user
    from app.commander import team_machines

    return await team_machines.overview()


@router.get("/team-projects")
def team_projects(user: User = Depends(require_permission("terminal.use"))):
    """会話からチームに頼むときに選ぶ作業場所（OpenCode の選択欄と同じ一覧。OpenCode を入れていない機械でも読める）。"""
    del user
    from app.integrations.opencode import provider

    return {"root": str(provider.codedev_root().resolve()), "projects": provider.list_projects()}


class _TeamMachine(BaseModel):
    machine: str = Field(default="", max_length=64)       # ノードの id。空ならこの機械


@router.put("/settings/team-machine")
def put_team_machine(
    body: _TeamMachine, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームを動かす既定の機械を変える（依頼書の札で 1 回ごとに変えられる）。"""
    from app.commander import team_machines

    result = _team_call(team_machines.set_default, body.machine)
    audit.record(db, "commander.settings", user=user, resource_type="commander", resource_id="team-machine", request=request,
                 metadata={"machine": body.machine})
    return result


@router.put("/settings/team-defaults")
def put_team_defaults(
    body: _TeamDefaults, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームの既定（既定のチームリーダー・既定の役割）。新しいチームはこれを写して始まる。"""
    from app.commander import settings as commander_settings
    from app.commander import team_roles

    def work():
        leader_ep = team_roles.clean_leader_or_none(body.default_leader, "既定のチームリーダー")
        roles = None if body.default_roles is None else team_roles.clean_roles(body.default_roles)
        extra: dict = {}
        if "default_leader" in body.model_fields_set:
            extra["leader"] = {**leader_ep, "kind": "headless"} if leader_ep else None
        if "team_root" in body.model_fields_set:
            try:
                extra["team_root"] = commander_settings.clean_team_root(body.team_root)
            except ValueError as exc:
                raise teams.TeamError(str(exc)) from exc
        return commander_settings.set_team_defaults(roles=roles, **extra)

    result = _team_call(work)
    audit.record(db, "commander.settings", user=user, resource_type="commander", resource_id="team-defaults", request=request)
    return result


class _TeamDefaultValues(BaseModel):
    """チームの設定の全体の既定。送った項目だけ変える（検証は team_defaults・teams.apply_fields）。"""
    autonomy: str | None = Field(default=None, max_length=10)
    web_research: bool | None = None
    auto_resume: bool | None = None
    notify: bool | None = None
    local_only: bool | None = None
    git_init: bool | None = None
    on_limit: str | None = Field(default=None, max_length=20)
    max_parallel: int | None = None
    local_parallel: int | None = None
    swarm: bool | None = None
    swarm_max: int | None = None
    swarm_day_tokens: int | None = None
    swarm_task_tokens: int | None = None


@router.get("/settings/team-default-values")
def get_team_default_values(user: User = Depends(require_permission("terminal.use"))):
    """チームの設定の全体の既定（値・組み込みの値・届き方）。"""
    del user
    from app.commander import team_defaults

    return team_defaults.view()


@router.put("/settings/team-default-values")
def put_team_default_values(
    body: _TeamDefaultValues, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """全体の既定を変える。進め方・通知は上書きしていない全チームへすぐ届け、守り・担い手・上限と並列は次に頼むときから。"""
    from app.commander import team_defaults

    values = body.model_dump(exclude_none=True)
    result = _team_call(team_defaults.set_defaults, values)
    audit.record(db, "commander.settings", user=user, resource_type="commander", resource_id="team-default-values",
                 request=request, metadata={"keys": sorted(values), "reached": result["reached"],
                                            **({"local_only": values["local_only"]} if "local_only" in values else {})})
    return {**team_defaults.view(), "reached": result["reached"]}


@router.post("/teams/auto", status_code=201)
def create_auto_team(
    body: _AutoTeam, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """目標からチームを作る。チームを作ってチームリーダーを走らせる（結果は一覧の router_run で見る）。"""
    from app.commander import team_leader

    if body.machine:
        from app.commander import remote_teams

        if body.input_paths:
            raise HTTPException(status_code=422, detail="ほかの機械へ任せるときは、資料を作業場所に置いてください（作業場所の中身はまとめて渡します）")
        team = _team_call(remote_teams.create_and_start, body.machine, body.goal, body.name, body.workdir, owner_user_id=user.id)
    else:
        team = _team_call(team_leader.create_and_start, body.goal, body.name, body.workdir, owner_user_id=user.id,
                          input_paths=body.input_paths)
    _team_audit(db, user, request, "auto", team["id"], name=team["name"], goal_length=len(body.goal))
    return team


@router.post("/teams/{team_id}/leader/run")
def run_team_leader(
    team_id: str, body: _LeaderRun, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """既存のチームへチームリーダーで計画を足す。"""
    from app.commander import team_leader

    from app.commander import team_defaults

    if teams.is_remote(_latest(team_id)):
        if body.input_paths:
            raise HTTPException(status_code=422, detail="ほかの機械で動くチームには、後から資料を足せません。作業場所に置いて、新しい依頼として頼んでください")
        _elsewhere(team_id, "message", {"kind": "request", "text": body.goal})
        _team_audit(db, user, request, "leader.run", team_id, goal_length=len(body.goal))
        return _latest(team_id)
    _team_call(team_defaults.apply_on_ask, team_id)   # 次に頼むとき: 守り・担い手・上限と並列を、上書きしていなければ全体の既定へ
    team = _team_call(team_leader.start, team_id, body.goal, input_paths=body.input_paths)
    _team_audit(db, user, request, "leader.run", team_id, goal_length=len(body.goal),
                inputs=len(team.get("inputs") or []))
    return team


class _CloseTeam(BaseModel):
    summary: str = Field(default="", max_length=4000)
    landed: bool = False   # 外（GitHub の PR など）で元のブランチへ取り込み済み


@router.post("/teams/{team_id}/close")
def close_team(
    team_id: str, body: _CloseTeam, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームを「完了」にして閉じる（残った待ち・止まった仕事は取り下げ）。"""
    from app.commander import team_leader

    if _elsewhere(team_id, "finish", {"action": "close", "summary": body.summary, "landed_outside": body.landed}) is not None:
        team = _latest(team_id)
    else:
        team = _team_call(team_leader.close, team_id, body.summary, landed=body.landed)
    _team_audit(db, user, request, "close", team_id)
    return team


class _DraftStart(BaseModel):
    text: str = Field(default="", max_length=20000)
    machine: str = Field(default="", max_length=64)       # 動かす機械（ノードの id）。空ならこの機械


@router.post("/teams/{team_id}/draft/start")
def start_team_draft(
    team_id: str, body: _DraftStart, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """会話から作った依頼書の下書きを、利用者が確かめて始める（直した文があればそれで）。CT1・2026-11-29。"""
    from app.commander import leader_mcp, remote_teams, team_defaults, team_leader

    try:
        team_defaults.apply_on_ask(team_id)   # 下書きを始めるのが「次に頼むとき」
        team = remote_teams.start(team_id, body.machine, body.text) if body.machine else team_leader.start_draft(team_id, body.text)
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except teams.TeamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _team_audit(db, user, request, "draft.start", team_id, edited=bool(body.text.strip()), length=len(body.text),
                **({"machine": body.machine} if body.machine else {}))
    return team


@router.delete("/teams/{team_id}/draft")
def discard_team_draft(
    team_id: str, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """依頼書の下書きのまま「やめる」（一度も走っていないチームだけを消す。作業場所は消さない）。"""
    from app.commander import leader_mcp, team_leader

    try:
        team_leader.discard_draft(team_id)
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except teams.TeamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _team_audit(db, user, request, "draft.discard", team_id)
    return {"ok": True}


class _LeaderNote(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.post("/teams/{team_id}/leader/note")
def leader_note(
    team_id: str, body: _LeaderNote, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """走っているチームリーダーへ伝える（指示・レビューの指摘）。チームリーダーは team_status・wait の new_notes で受け取る。
    2026-11-29: それまで伝える口が無く、途中のレビューの指摘を「チームの前提」に書くしかなかった。"""
    from app.commander import leader_mcp

    if (note := _elsewhere(team_id, "message", {"kind": "note", "text": body.text})) is not None:
        _team_audit(db, user, request, "leader.note", team_id, length=len(body.text))
        return note
    try:
        note = leader_mcp.add_note(team_id, body.text, user.username or "利用者")
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    _team_audit(db, user, request, "leader.note", team_id, length=len(body.text))
    return note


@router.post("/teams/{team_id}/leader/stop")
def stop_team_leader(
    team_id: str, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームリーダー（と走っている仕事）を止める。"""
    from app.commander import team_leader

    from app.commander import team_runner

    if (answer := _elsewhere(team_id, "control", {"action": "stop"})) is not None:
        stopped = bool(answer.get("stopped"))
        if not stopped:                     # 相手が休んでいる。次に起きた時に止まる
            _team_audit(db, user, request, "leader.stop", team_id, running=True, waiting=True)
            return {"stopped": False, "note": answer["note"]}
    else:
        stopped = _team_call(team_leader.stop, team_id)
        team_runner.stop_team(team_id)
    _team_audit(db, user, request, "leader.stop", team_id, running=stopped)
    return {"stopped": stopped}


@router.post("/teams/{team_id}/leader/resume")
def resume_team_leader(
    team_id: str, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """止まったチームリーダーを、今の状態から再開する。"""
    from app.commander import team_leader

    if _elsewhere(team_id, "control", {"action": "resume"}) is not None:
        team = _latest(team_id)
    else:
        team = _team_call(team_leader.resume, team_id)
    _team_audit(db, user, request, "leader.resume", team_id)
    return team


@router.post("/teams/{team_id}/leader/land")
def land_team(
    team_id: str, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """「取り込む」: チームのブランチを元のブランチへ（元から git の作業場所だけ）。"""
    from app.commander import team_leader

    team = _team_call(team_leader.land, team_id)
    _team_audit(db, user, request, "leader.land", team_id)
    return team


@router.post("/teams/{team_id}/questions/{question_id}/answer")
def answer_team_question(
    team_id: str, question_id: str, body: _Answer, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームリーダーの質問に答える。"""
    from app.commander import leader_mcp

    if not re.fullmatch(r"q\d{1,4}", question_id):
        raise HTTPException(status_code=400, detail="質問の id が正しくありません")
    if _elsewhere(team_id, "message", {"kind": "answer", "question_id": question_id, "text": body.answer}) is not None:
        _team_audit(db, user, request, "answer", team_id, question=question_id)
        return {"ok": True}
    try:
        leader_mcp._read(team_id)  # noqa: SLF001
        leader_mcp.answer_question(team_id, question_id, body.answer)
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    _team_audit(db, user, request, "answer", team_id, question=question_id)
    return {"ok": True}


@router.put("/teams/{team_id}/roles")
def set_team_roles(
    team_id: str, body: _TeamRoles, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    if _elsewhere(team_id, "roles", {"roles": body.roles}) is not None:
        team = _latest(team_id)
    else:
        team = _team_call(teams.set_roles, team_id, body.roles)
    _team_audit(db, user, request, "roles", team_id, roles=[r["name"] for r in team["roles"]])
    return team


@router.put("/teams/{team_id}/leader")
def set_team_leader(
    team_id: str, body: _TeamLeader, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """チームリーダーを任命する（null なら既定のチームリーダーへ戻す）。"""
    if _elsewhere(team_id, "settings", {"leader": body.leader}) is not None:
        team = _latest(team_id)
    else:
        team = _team_call(teams.set_leader, team_id, body.leader)
    _team_audit(db, user, request, "leader", team_id, leader=team.get("leader"))
    return team


class _TaskRedo(BaseModel):
    note: str = Field(min_length=1, max_length=4000)


class _TaskDrop(BaseModel):
    reason: str = Field(default="", max_length=200)


def _leader_call(func, *args):
    from app.commander import leader_mcp

    try:
        return func(*args)
    except leader_mcp.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except teams.TeamError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/teams/{team_id}/tasks/{task_id}/redo")
def redo_team_task(
    team_id: str, task_id: int, body: _TaskRedo, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """止まった・直したい仕事を、指示つきでもう一度やらせる（AI アシスタントの nexarch_team_task redo と同じ処理）。"""
    from app.commander import team_actions

    out = _elsewhere(team_id, "task", {"action": "redo", "task_id": task_id, "note": body.note})
    if out is None:
        out = _leader_call(team_actions.redo_task, team_id, task_id, body.note)
    _team_audit(db, user, request, "task.redo", team_id, task=task_id)
    return out


@router.post("/teams/{team_id}/tasks/{task_id}/drop")
def drop_team_task(
    team_id: str, task_id: int, body: _TaskDrop, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """仕事を取り下げる（AI アシスタントの nexarch_team_task drop と同じ処理）。"""
    from app.commander import team_actions

    out = _elsewhere(team_id, "task", {"action": "drop", "task_id": task_id, "reason": body.reason})
    if out is None:
        out = _leader_call(team_actions.drop_task, team_id, task_id, body.reason)
    _team_audit(db, user, request, "task.drop", team_id, task=task_id)
    return out


@router.post("/teams/{team_id}/tasks/{task_id}/handoff")
def choose_team_handoff(
    team_id: str, task_id: int, body: _HandoffChoice, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """引き継ぎ先が無くて止まったタスクへ、選んだ担い手で引き継いで再開する。"""
    from app.commander import team_roles

    choice = ":".join(str(body.endpoint.get(key) or "") for key in ("cli", "account", "model"))
    task = _elsewhere(team_id, "task", {"action": "reassign", "task_id": task_id, "choice_id": choice})
    if task is None:
        task = _team_call(team_roles.choose_handoff, team_id, task_id, body.endpoint, body.add_to_secondary, user.username)
    _team_audit(db, user, request, "task.handoff", team_id, task=task_id, add_to_secondary=body.add_to_secondary)
    return task


@router.put("/teams/{team_id}/notify")
def set_team_notify(
    team_id: str, body: _TeamNotify, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    team = _team_call(teams.set_notify, team_id, body.notify)
    _team_audit(db, user, request, "notify", team_id, notify=body.notify)
    return team


@router.delete("/teams/{team_id}")
def delete_team(
    team_id: str, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    gone = _team_call(teams.delete_team, team_id)
    kept = gone.get("kept") or []
    _team_audit(db, user, request, "delete", team_id, **({"kept": len(kept)} if kept else {}))
    return {"ok": True, "kept": kept, "notes": gone.get("cleared_notes") or []}


@router.put("/teams/{team_id}/members")
def set_team_members(
    team_id: str, body: _TeamMembers, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    _only_here(team_id)
    if not (sees := sight(user))(0):           # ほかの人のコンソールを、自分のチームの担い手にしない
        mine = {row["id"] for row in _consoles(user)}
        if any(isinstance(sid := member.get("session_id"), str) and sid and sid not in mine for member in body.members):
            raise HTTPException(status_code=404, detail="コンソールが見つかりません")
    team = _team_call(teams.set_members, team_id, body.members)
    _team_audit(db, user, request, "members", team_id, count=len(team["members"]))
    return team


@router.post("/teams/{team_id}/tasks", status_code=201)
def create_team_task(
    team_id: str, body: _TaskBody, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    _only_here(team_id)
    task = _team_call(teams.create_task, team_id, body.model_dump(exclude_none=True), user.username)
    _team_audit(db, user, request, "task.create", team_id, task=task["id"])
    return task


@router.put("/teams/{team_id}/tasks/{task_id}")
def update_team_task(
    team_id: str, task_id: int, body: _TaskBody, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    _only_here(team_id)
    task = _team_call(teams.update_task, team_id, task_id, body.model_dump(exclude_none=True), user.username)
    _team_audit(db, user, request, "task.update", team_id, task=task_id, status=task["status"])
    return task


@router.delete("/teams/{team_id}/tasks/{task_id}")
def delete_team_task(
    team_id: str, task_id: int, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    _only_here(team_id)
    _team_call(teams.delete_task, team_id, task_id)
    _team_audit(db, user, request, "task.delete", team_id, task=task_id)
    return {"ok": True}


@router.post("/teams/{team_id}/tasks/{task_id}/dispatch")
def dispatch_team_task(
    team_id: str, task_id: int, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """担当のコンソールへタスクの文面を送る（終了・作業中なら 409）。"""
    _only_here(team_id)
    task = _team_call(teams.dispatch_task, team_id, task_id, user.username)
    _team_audit(db, user, request, "task.dispatch", team_id, task=task_id, assignee=task["assignee"])
    return task


@router.post("/teams/{team_id}/tasks/{task_id}/run")
def run_team_task(
    team_id: str, task_id: int, request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_permission("terminal.use")),
):
    """担当（ヘッドレス）でタスクを実行する。担当が画面のコンソールなら送り込みと同じ。"""
    _only_here(team_id)
    task = _team_call(teams.dispatch_task, team_id, task_id, user.username)
    _team_audit(db, user, request, "task.run", team_id, task=task_id, assignee=task["assignee"])
    return task


@router.post("/teams/{team_id}/tasks/{task_id}/stop")
def stop_team_task(
    team_id: str, task_id: int, request: Request,
    db: Session = Depends(get_db), user: User = Depends(require_permission("terminal.use")),
):
    """走っているヘッドレスの実行を止める。"""
    from app.commander import team_runner

    if _elsewhere(team_id, "task", {"action": "stop", "task_id": task_id}) is None and not team_runner.stop_run(team_id, task_id):
        raise HTTPException(status_code=409, detail="実行中ではありません")
    _team_audit(db, user, request, "task.stop", team_id, task=task_id)
    return {"ok": True}


@router.post("/teams/{team_id}/tasks/{task_id}/collect")
def collect_team_task(
    team_id: str, task_id: int, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    """担当の画面から「完了報告:」の 4 行を読んで報告にする（無ければ 404）。"""
    _only_here(team_id)
    task = _team_call(teams.collect_report, team_id, task_id, user.username)
    _team_audit(db, user, request, "task.collect", team_id, task=task_id)
    return task


@router.put("/teams/{team_id}/tasks/{task_id}/report")
def put_team_task_report(
    team_id: str, task_id: int, body: _ReportBody, request: Request,
    user: User = Depends(require_permission("terminal.use")), db: Session = Depends(get_db),
):
    _only_here(team_id)
    task = _team_call(teams.put_report, team_id, task_id, body.model_dump(), user.username)
    _team_audit(db, user, request, "task.report", team_id, task=task_id)
    return task
