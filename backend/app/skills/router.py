"""推奨スキルの導入・更新・無効化・削除と、取り込み → 検査の結果 → 許可（管理者だけ。settings.manage）。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.security.deps import require_permission
from app.skills import assets, capture_support, checks, ledger, registry, sources, watch
from app.skills.scan import box

router = APIRouter(prefix="/skills", tags=["skills"])


class SkillActionBody(BaseModel):
    action: str = Field(pattern="^(install|update|enable|disable|remove)$")


class ApproveBody(BaseModel):
    # 要確認のとき、所見を読んだ上で許可する印。合格には要らず、不合格には効かない（断る）。
    acknowledge: bool = False
    # 許可の範囲（どの担い手に使わせるか・台本も渡すか）。省くと既定（OpenCode・箱の CLI・AI アシスタント。台本は合格なら入・要確認なら切）
    scope: list[str] | None = None
    scripts: bool | None = None


class DeepCheckBody(BaseModel):
    cli: str = Field(pattern="^(claude|codex)$")


class GithubPreviewBody(BaseModel):
    url: str = Field(min_length=1, max_length=500)


class FolderPreviewBody(BaseModel):
    path: str = Field(min_length=1, max_length=1000)


class CustomBody(BaseModel):
    source: str = Field(pattern="^(github|folder)$")
    repository: str = ""
    ref: str = ""            # branch・tag・commit。取り込み時に commit（40 桁）へ直して固定する
    path: str = ""
    folder: str = ""


class LibraryBody(BaseModel):
    repository: str = Field(min_length=3, max_length=200)


class AssetApproveBody(BaseModel):
    version: str = Field(pattern=r"^\d{1,4}\.\d{1,5}\.\d{1,5}$")
    acknowledge: bool = False


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("")
def list_skills(user: User = Depends(require_permission("settings.manage"))):
    return {"items": registry.list_skills()}


@router.post("/sources/github")
def preview_github(body: GithubPreviewBody, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_permission("settings.manage"))):
    """GitHub の URL の中にあるスキル（SKILL.md のあるフォルダ）を調べる。GitHub の API の読み取りだけ。取り込みはしない。"""
    try:
        result = sources.preview_github(body.url)
    except sources.SourceError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.source_preview", user=user, resource_type="skill", resource_id="github", request=request,
                 metadata={"repository": result["repository"], "commit": result["commit"], "found": len(result["skills"])})
    return result


@router.post("/sources/folder")
def preview_folder(body: FolderPreviewBody, user: User = Depends(require_permission("settings.manage"))):
    """手元のフォルダを確かめる（Files の許可ルートの中・直下に SKILL.md）。外へは何も送らない。"""
    try:
        folder = sources.validate_folder(body.path, forbidden=registry.skills_root())
        return {"path": str(folder), "name": folder.name, "id": sources.skill_slug(folder.name),
                "fingerprint": sources.folder_fingerprint(folder)}
    except sources.SourceError as exc:
        raise _fail(exc) from exc


class LedgerMigrateBody(BaseModel):
    apply: bool = False          # 既定は計画だけ（何も書かない）
    replace: bool = False        # 台帳に別の内容があるとき置き換える（直前の台帳は Noesis に写しが残る）


class LedgerSwitchBody(BaseModel):
    to: str = Field(pattern="^(local|noesis)$")


@router.get("/ledger")
def ledger_status(user: User = Depends(require_permission("settings.manage"))):
    """スキルの台帳の向き（local＝手元の state.json・noesis＝Noesis の台帳）と、届くか・移行の状態。"""
    return ledger.status()


@router.post("/ledger/migrate")
def ledger_migrate(body: LedgerMigrateBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings.manage"))):
    try:
        out = ledger.migrate(apply=body.apply, replace=body.replace, by=user.username)
    except ledger.LedgerError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.ledger_migrate", user=user, resource_type="skill", resource_id="ledger", request=request, metadata={"apply": body.apply, "status": out.get("status")})
    return out


@router.post("/ledger/switch")
def ledger_switch(body: LedgerSwitchBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings.manage"))):
    try:
        out = ledger.switch(body.to, by=user.username)
    except ledger.LedgerError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.ledger_switch", user=user, resource_type="skill", resource_id="ledger", request=request, metadata={"to": body.to})
    return out


@router.post("/ledger/finalize")
def ledger_finalize(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings.manage"))):
    try:
        out = ledger.finalize()
    except ledger.LedgerError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.ledger_finalize", user=user, resource_type="skill", resource_id="ledger", request=request, metadata=out)
    return out


@router.get("/libraries")
def libraries(user: User = Depends(require_permission("settings.manage"))):
    return {"items": sources.libraries(registry.skills_root()), "defaults": list(sources.DEFAULT_LIBRARIES)}


@router.post("/libraries")
def add_library(body: LibraryBody, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_permission("settings.manage"))):
    try:
        items = sources.add_library(registry.skills_root(), body.repository)
    except sources.SourceError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.library_add", user=user, resource_type="skill", resource_id=body.repository, request=request)
    return {"items": items}


@router.delete("/libraries")
def remove_library(repository: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_permission("settings.manage"))):
    items = sources.remove_library(registry.skills_root(), repository)
    audit.record(db, "skill.library_remove", user=user, resource_type="skill", resource_id=repository, request=request)
    return {"items": items}


@router.get("/libraries/{owner}/{repo}")
def library_listing(owner: str, repo: str, request: Request, refresh: bool = False,
                    db: Session = Depends(get_db), user: User = Depends(require_permission("settings.manage"))):
    """ライブラリの一覧（GitHub の API で木を読む・1 日覚える）。"""
    try:
        result = sources.library_listing(registry.skills_root(), f"{owner}/{repo}", refresh=refresh)
    except sources.SourceError as exc:
        raise _fail(exc) from exc
    if not result.get("cached"):
        audit.record(db, "skill.library_read", user=user, resource_type="skill", resource_id=f"{owner}/{repo}", request=request,
                     metadata={"commit": result["commit"], "found": len(result["skills"])})
    return result


@router.post("/custom")
def add_custom(body: CustomBody, request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_permission("settings.manage"))):
    """出どころ（GitHub の URL・ライブラリ・手元のフォルダ）から選んだスキルを一覧へ足す。branch・tag は commit に直して固定する。
    取り込み・検査・許可は、足した後に結果の画面で進める（導入はまだしない）。"""
    try:
        if body.source == "github":
            resolved = sources.resolve_git(body.repository, body.ref, body.path)
            result = registry.add_custom(source="git", repository=resolved["repository"], ref=resolved["ref"], path=resolved["path"],
                                         ref_name=body.ref if len(body.ref) != 40 else "", by=user.username)
        else:
            result = registry.add_custom(source="folder", origin_path=body.folder, by=user.username)
    except (registry.SkillError, sources.SourceError) as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.add", user=user, resource_type="skill", resource_id=result["id"], request=request,
                 metadata={"source": body.source, "repository": result.get("repository"), "installed_ref": "",
                           "version": result.get("available_version"), "origin_path": result.get("origin_path")})
    return result


@router.post("/check-updates")
async def check_updates(request: Request, db: Session = Depends(get_db),
                        user: User = Depends(require_permission("settings.manage"))):
    """導入済みの外のスキルに新しい版があるか確かめる（GitHub の API の読み取りだけ。見つかっても入れ替えない）。"""
    results = await asyncio.to_thread(registry.check_updates)
    audit.record(db, "skill.check_update", user=user, resource_type="skill", resource_id="*", request=request,
                 metadata={"results": {r["id"]: r["state"] for r in results}})
    return {"items": results}


@router.post("/{skill_id}/check-update")
async def check_update(skill_id: str, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_permission("settings.manage"))):
    try:
        result = await asyncio.to_thread(registry.check_update, skill_id)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.check_update", user=user, resource_type="skill", resource_id=skill_id, request=request,
                 metadata={"state": result["state"]})
    return result


@router.get("/{skill_id}/diff")
def diff(skill_id: str, user: User = Depends(require_permission("settings.manage"))):
    """導入済みの版と、取り込んだ新しい版（隔離）の差分。"""
    try:
        return registry.diff(skill_id)
    except registry.SkillError as exc:
        raise _fail(exc) from exc


@router.post("/{skill_id}/rollback")
def rollback(skill_id: str, request: Request, db: Session = Depends(get_db),
             user: User = Depends(require_permission("settings.manage"))):
    """更新で置き換えた 1 つ前の版へ戻す。"""
    try:
        result = registry.rollback(skill_id)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.rollback", user=user, resource_type="skill", resource_id=skill_id, request=request,
                 metadata={"version": result.get("installed_version"), "ref": result.get("installed_ref")})
    return result


@router.post("/{skill_id}/intake")
def intake(
    skill_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("settings.manage")),
):
    """隔離の置き場へ取り込んで静的に検査する。導入はしない。"""
    try:
        result = registry.intake(skill_id, by=user.username)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.intake", user=user, resource_type="skill", resource_id=skill_id, request=request,
                 metadata={"verdict": result.get("verdict"), "tree_sha256": result.get("tree_sha256"),
                           "ref": result.get("ref")})
    return result


@router.get("/{skill_id}/scan")
def scan_result(
    skill_id: str,
    files: bool = False,
    user: User = Depends(require_permission("settings.manage")),
):
    """隔離の置き場にある検査の結果（所見はファイルと行つき）。"""
    try:
        result = registry.scan_result(skill_id, files=files)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    result["jobs"] = checks.progress_of(skill_id)
    result["box_ready"] = box.available()        # 使えない機械では、画面が「箱で試す」を出さない
    return result


@router.get("/{skill_id}/file")
def file_view(
    skill_id: str,
    path: str,
    user: User = Depends(require_permission("settings.manage")),
):
    """スキルの 1 ファイルの中身（読むだけ。見えない文字は印を付けて返す）。"""
    try:
        return registry.file_view(skill_id, path)
    except registry.SkillError as exc:
        raise _fail(exc) from exc


async def _start(kind: str, skill_id: str, title: str, run, request: Request, db: Session, user: User, **meta) -> dict:
    """重い検査を Job として始める（同じ検査は同時に 1 つ）。"""
    from app.jobs import service as jobs

    try:
        await asyncio.to_thread(registry.layer_input, skill_id)          # 取り込み済み・中身が変わっていないことを先に確かめる
        checks.begin(skill_id, kind, by=user.username)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    try:
        job = jobs.create(f"skills.{kind}", title, run, owner_user_id=user.id)
    except Exception:
        checks.PROGRESS[skill_id][kind]["running"] = False
        raise
    checks.PROGRESS[skill_id][kind]["job_id"] = job.id
    audit.record(db, f"skill.scan_{kind}" if kind != "deep" else "skill.deep_check", user=user, resource_type="skill",
                 resource_id=skill_id, request=request, metadata={"phase": "start", "job_id": job.id, **meta})
    return {"job_id": job.id}


@router.post("/{skill_id}/scan/llm")
async def scan_llm(skill_id: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_permission("settings.manage"))):
    """ローカル LLM に全部の文字を読ませる（Job。いま載っているモデルだけを使い、載っていなければ載るのを待つ）。"""
    async def run(job):
        return await checks.run_llm(job, skill_id, user.username)

    return await _start("llm", skill_id, f"スキルの読み取り検査: {skill_id}", run, request, db, user)


@router.post("/{skill_id}/scan/box")
async def scan_box(skill_id: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_permission("settings.manage"))):
    """台本を箱（ネットワークなし）の中で試す（Job）。"""
    async def run(job):
        return await checks.run_box(job, skill_id, user.username)

    return await _start("box", skill_id, f"スキルの箱の試し: {skill_id}", run, request, db, user)


@router.post("/{skill_id}/deep-check")
async def deep_check_start(skill_id: str, body: DeepCheckBody, request: Request, db: Session = Depends(get_db),
                           user: User = Depends(require_permission("settings.manage"))):
    """精密検査（不合格のときだけ）。担い手（Claude か Codex。定額の CLI を箱の中で・API キーなし）に全部の中身を読ませる。
    公開の出どころのスキルだけ・送る前に守る資料の関所を通す（設計書 8.6）。"""
    async def run(job):
        return await checks.run_deep(job, skill_id, body.cli, user.username)

    return await _start("deep", skill_id, f"スキルの精密検査（{body.cli}）: {skill_id}", run, request, db, user, cli=body.cli)


@router.post("/{skill_id}/approve")
def approve(
    skill_id: str,
    body: ApproveBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("settings.manage")),
):
    """検査を通った隔離の中身を導入する。不合格は断る。要確認は acknowledge が要る。"""
    try:
        result = registry.approve(skill_id, acknowledge=body.acknowledge, by=user.username, scope=body.scope,
                                  scripts=body.scripts)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.approve", user=user, resource_type="skill", resource_id=skill_id, request=request,
                 metadata={"acknowledged": body.acknowledge, "tree_sha256": result.get("tree_sha256"),
                           "grants": result.get("grants")})
    return result


class GrantsBody(BaseModel):
    scope: list[str] | None = None
    scripts: bool | None = None
    opencode_scripts: bool | None = None     # OpenCode にも台本を渡す（OpenCode の箱は外へ直接出られるため、明示したときだけ）
    egress: list[str] | None = Field(default=None, max_length=10)     # このスキルを渡した実行の箱だけに足す外への宛先（名前だけ）


class KillSwitchBody(BaseModel):
    on: bool
    confirm: bool = False            # 止めるときは確認つき（画面の確認ダイアログ）


class AckBody(BaseModel):
    key: str | None = None           # 省くと全部


@router.get("/watch")
def watch_summary(user: User = Depends(require_permission("settings.manage"))):
    """動いている間の守り（検知・スイッチ・再検査）。診断の「スキル」欄と同じ。"""
    return watch.summary()


@router.post("/watch/ack")
def watch_ack(body: AckBody, user: User = Depends(require_permission("settings.manage"))):
    return {"acknowledged": watch.acknowledge(body.key)}


@router.post("/watch/rescan")
def watch_rescan(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings.manage"))):
    """導入済みのスキルを静的に検査し直す（診断の画面のボタン）。悪くなったものは知らせ、不合格になった外のスキルは無効にする。"""
    result = watch.rescan(force=True)
    audit.record(db, "skill.rescan", user=user, resource_type="skill", resource_id="all", request=request,
                 metadata={"checked": result["checked"], "worse": [w["id"] for w in result["worse"]]})
    return result


@router.post("/kill-switch")
def kill_switch(body: KillSwitchBody, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_permission("settings.manage"))):
    """外から入れたスキルを全部止める（同梱は残す）。止めたら次の実行から渡さない（動いている実行は既存の中断で止める）。"""
    if body.on and not body.confirm:
        raise HTTPException(status_code=400, detail="確認が必要です（confirm）")
    result = registry.set_kill_switch(body.on, user.username)
    audit.record(db, "skill.kill_switch", user=user, resource_type="skill", resource_id="all", request=request,
                 metadata={"on": result["on"]})
    return result


@router.post("/{skill_id}/grants")
def grants(
    skill_id: str,
    body: GrantsBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("settings.manage")),
):
    """許可の範囲（どの担い手に渡すか・台本も渡すか）を変える。次の実行から効く（動いている実行へは渡し済み）。"""
    try:
        result = registry.set_grants(skill_id, scope=body.scope, scripts=body.scripts, egress=body.egress,
                                     opencode_scripts=body.opencode_scripts)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.grants", user=user, resource_type="skill", resource_id=skill_id, request=request,
                 metadata={"grants": result.get("grants")})
    return result


# ---- スキルが使う部品（three.js）: 更新は押したときだけ。取り込み → 差分・検査 → 許可 → 入れ替え → 戻す（route: skills-asset-fetch）
def _asset_of(skill_id: str, name: str) -> None:
    try:
        entry = registry.catalog_entry(skill_id)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    if name not in entry.assets:
        raise HTTPException(status_code=404, detail="このスキルにその部品はありません")


@router.get("/{skill_id}/assets/{name}")
def asset_status(skill_id: str, name: str, user: User = Depends(require_permission("settings.manage"))):
    _asset_of(skill_id, name)
    try:
        return {**assets.status(name), "report": assets.candidate(name)}
    except assets.AssetError as exc:
        raise _fail(exc) from exc


@router.post("/{skill_id}/assets/{name}/update")
async def asset_update(skill_id: str, name: str, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_permission("settings.manage"))):
    """新しい版を隔離へ取り、前の版との差分と静的な検査の結果を返す。入れ替えはしない。"""
    _asset_of(skill_id, name)
    try:
        result = await asyncio.to_thread(assets.update, name)
    except assets.AssetError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.asset_update", user=user, resource_type="skill", resource_id=f"{skill_id}:{name}", request=request,
                 metadata={"state": result["state"], "version": result.get("version"), "verdict": result.get("verdict")})
    return result


@router.post("/{skill_id}/assets/{name}/approve")
def asset_approve(skill_id: str, name: str, body: AssetApproveBody, request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_permission("settings.manage"))):
    _asset_of(skill_id, name)
    try:
        result = assets.approve(name, version=body.version, acknowledge=body.acknowledge, by=user.username)
    except assets.AssetError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.asset_approve", user=user, resource_type="skill", resource_id=f"{skill_id}:{name}", request=request,
                 metadata={"version": result["version"], "acknowledged": body.acknowledge,
                           "sha256": {f["name"]: f["sha256"] for f in result["files"]}})
    return result


@router.post("/{skill_id}/assets/{name}/discard")
def asset_discard(skill_id: str, name: str, user: User = Depends(require_permission("settings.manage"))):
    _asset_of(skill_id, name)
    try:
        return assets.discard(name)
    except assets.AssetError as exc:
        raise _fail(exc) from exc


@router.post("/{skill_id}/assets/{name}/rollback")
def asset_rollback(skill_id: str, name: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_permission("settings.manage"))):
    _asset_of(skill_id, name)
    try:
        result = assets.rollback(name)
    except assets.AssetError as exc:
        raise _fail(exc) from exc
    audit.record(db, "skill.asset_rollback", user=user, resource_type="skill", resource_id=f"{skill_id}:{name}", request=request,
                 metadata={"version": result["version"]})
    return result


@router.get("/{skill_id}/capture")
async def capture(skill_id: str, refresh: bool = False, user: User = Depends(require_permission("settings.manage"))):
    """台本（capture.py）が箱の中で動くか。無ければ「この担い手では使えない」を返す（調べるだけ。何も取得しない）。"""
    try:
        registry.catalog_entry(skill_id)
    except registry.SkillError as exc:
        raise _fail(exc) from exc
    return await asyncio.to_thread(capture_support.probe, refresh=refresh)


@router.post("/{skill_id}")
def apply(
    skill_id: str,
    body: SkillActionBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("settings.manage")),
):
    try:
        if body.action in {"install", "update"}:
            # 更新は入れ直しと同じ。版ごとに別の場所へ置くので、失敗しても
            # 前のものが残る。
            result = registry.install(skill_id, by=user.username)
        elif body.action == "enable":
            result = registry.set_enabled(skill_id, True)
        elif body.action == "disable":
            result = registry.set_enabled(skill_id, False)
        else:
            result = registry.remove(skill_id)
    except registry.SkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit.record(db, f"skill.{body.action}", user=user, resource_type="skill",
                 resource_id=skill_id, request=request)
    return result
