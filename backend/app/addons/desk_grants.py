"""相手の側: 貸している Add-on の画面へ、借り手が選んだファイルを渡す・書き出しを返す（/llm/v1/lend/desk/grants。約束は docs/one-desk.md「借りた Add-on の画面」）。

借り手の画面で選んだファイルの grant を、Add-on はこの機械の AONEXIS へ引き替えに来る。だから grant は、この機械で作る:
- 読む物: 今ある預かり（lending の uploads）で届いたファイルを、箱へリンクして、読む許可にする（預かりが先に片づいても、期限まで読める）。
- 書き出し: 空の箱を書き出し先にする。確定した物は借り手が取りに来て、取ったら消す。
箱は data/addon-lending/screens/<借り手>/<箱>。場所を決めるのはこの機械だけで、借り手の字は path にならない。許可（desk）を取り消すと全部消え、
読む物の箱は grant の期限（1 時間）で、書き出しの箱は借り手が閉じるか 3 日で消す。
鍵・許可・版の見かたは desk.py と同じ。取りに来る頼みは「使っている」に数えない（書き出しを待つ間、この機械を起こしたままにしない）。
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import Field

from app.addon_runtime import grants
from app.addons import desk, lending, registry
from app.addons.lending import LendError, Session
from app.addons.lending_router import Borrower, LendRoute, Strict, _content, _gateway_key, _read

_BOX = re.compile(r"[0-9a-f]{32}")
DATA = "data"                            # 読む物の、箱の中での名前（Add-on に見せる名前は grant が持つ）
READ = ".read"                           # 読む物の箱の印（空のフォルダ。書き出しはファイルしか置かないので、書き出しの箱には作れない）


class NewGrant(Strict):
    addon: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    upload_id: str = Field(default="", pattern=r"^([0-9a-f]{32})?$")      # あれば読む許可、無ければ書き出しの許可


def _tag(borrower_id: str) -> str:
    """この借り手の画面の grant の印（grants の job_id の欄。取り消しで、まとめて消す）。"""
    return f"screen:{borrower_id}"


def _make(session: Session, body: NewGrant) -> dict[str, Any]:
    capability, permission = ("files.pick", "files.view") if body.upload_id else ("files.export", "files.edit")
    try:
        current = registry.status(body.addon)
    except registry.AddonRegistryError as exc:
        raise LendError(404, "addon_not_lent", "この Add-on は貸し出されていません") from exc
    if not current["enabled"] or capability not in current["granted_capabilities"]:
        raise LendError(403, "capability_not_granted", "この Add-on は、ファイルの受け渡しを宣言していません")
    if permission not in session.permissions:
        raise LendError(403, "lend_not_allowed", "許可した管理者に、ファイルを使う権限がありません")
    box = uuid.uuid4().hex
    folder = lending._folder("screens", session.id, box)  # noqa: SLF001
    try:
        if body.upload_id:
            data, name = lending.ready_uploads(session.id, {"": body.upload_id})[""]
            if data.stat().st_size > grants.MAX_TRANSFER_BYTES:
                raise LendError(413, "upload_too_large", f"Add-on へ渡せるのは {grants.MAX_TRANSFER_BYTES // 1024 ** 3} GiB までです")
            os.link(data, folder / DATA)
            (folder / READ).mkdir()
            grant = grants.create_lent(body.addon, session.owner_user_id, folder / DATA, "read", job_id=_tag(session.id), name=name)
        else:
            grant = grants.create_lent(body.addon, session.owner_user_id, folder, "export", job_id=_tag(session.id), name="export")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    lending._audit("desk.grant", borrower=session.id, addon=body.addon, name=session.name, kind="read" if body.upload_id else "export")  # noqa: SLF001
    return {"grant_id": grant, "box": box, "expires_at": time.time() + grants.GRANT_TTL_SECONDS}


def _folder(session: Session, box: str) -> Path:
    folder = grants.lending_root() / "screens" / session.id / box
    if not _BOX.fullmatch(box) or not folder.is_dir():
        raise LendError(404, "box_not_found", "この書き出し先は、もうありません")
    return folder


def _files(session: Session, box: str) -> list[dict[str, Any]]:
    """箱へ確定した書き出し（形は、貸し出しの files と同じ）。"""
    return lending._collect({box: _folder(session, box)}, time.time() - grants.GRANT_TTL_SECONDS - 60)  # noqa: SLF001


def _one(session: Session, box: str, file_id: str) -> tuple[Path, dict[str, Any]]:
    item = next((item for item in _files(session, box) if item["id"] == file_id), None)
    if item is None:
        raise LendError(404, "file_not_found", "この書き出しは、もうありません")
    return _folder(session, box) / item["name"], item


def _drop(session: Session, box: str, file_id: str) -> None:
    if not file_id:
        return shutil.rmtree(_folder(session, box), ignore_errors=True)
    path, item = _one(session, box, file_id)
    path.unlink(missing_ok=True)
    grants.forget_committed(item["asset_id"])


async def clear(borrower_id: str) -> None:
    """許可が無くなった。この借り手の箱と grant を消す。"""
    def remove() -> None:
        grants.purge_lent(_tag(borrower_id))
        shutil.rmtree(grants.lending_root() / "screens" / borrower_id, ignore_errors=True)
    await asyncio.to_thread(remove)


def sweep() -> None:
    """古い箱を消す。読む物の箱は、grant の期限（1 時間）が過ぎたら、もう読めないので消す（大きな資料を 3 日置かない）。
    書き出しの箱は、取りに来なかった物を 3 日待つ。"""
    now = time.time()
    for folder in (grants.lending_root() / "screens").glob("*/*"):
        keep = grants.GRANT_TTL_SECONDS + 60 if (folder / READ).is_dir() else lending.KEEP_SECONDS
        if folder.stat().st_mtime < now - keep:
            shutil.rmtree(folder, ignore_errors=True)


lending.on_revoke(clear, "desk")
lending.on_sweep(sweep)

router = APIRouter(prefix="/llm/v1/lend/desk/grants", tags=["one-desk"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])


@router.post("", status_code=201)
async def make_grant(request: Request, session: Borrower) -> dict[str, Any]:
    desk.need_desk(session)
    desk._need_same_version(request)  # noqa: SLF001
    body = NewGrant.model_validate_json(await _read(request, 16 * 1024))
    desk.need_lent(session, {"addon_id": body.addon})
    return await asyncio.to_thread(_make, session, body)


@router.get("/{box}")
async def box_files(box: str, session: Borrower) -> dict[str, Any]:
    desk.need_desk(session)
    return {"files": await asyncio.to_thread(_files, session, box)}


@router.get("/{box}/files/{file_id}")
def box_file(box: str, file_id: str, session: Borrower) -> FileResponse:
    desk.need_desk(session)
    return _content(*_one(session, box, file_id))


@router.delete("/{box}")
async def drop_box(box: str, session: Borrower, file: str = "") -> dict[str, bool]:
    """受け取った 1 つ（file）か、箱ごと（もう待たない）を消す。片づけなので、desk を切った後でも受ける。"""
    await asyncio.to_thread(_drop, session, box, file)
    return {"ok": True}
