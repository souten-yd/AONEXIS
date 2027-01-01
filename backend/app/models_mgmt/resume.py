"""再開できるモデル取得 Job の runner と、Job 基盤への登録。

再起動で中断された Job を続きから作り直す仕組みは Job 基盤（app/jobs/service.py）に
1 つだけ置く。このモジュールは、モデル取得の Job をそこへ載せる（登録は読み込み時）。

保存する引数（resume）は JSON にできる平らな値だけにする。HF のトークンのような
秘密値は入れない（トークンは取得のたびに設定から読む）。
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from app.jobs import service as jobs

Runner = Callable[[jobs.Job], Awaitable[Any]]


def huggingface_download_runner(params: dict[str, Any]) -> Runner:
    """HuggingFace から GGUF を取る Job を、保存した引数から作り直す。"""
    from app.models_mgmt import hf

    if params.get("splash"):
        return _splash_runner(params)

    repo = str(params.get("repo") or "")
    files = [str(item) for item in params.get("files") or []]
    # 大きさは保存した引数ではなく、作り直した Job の開始時に HF の API から読む
    # （fetch_sizes の付いた引数だけ。古い記録は従来どおり渡された値を使う）。
    fetch_sizes = bool(params.get("fetch_sizes"))
    # files=[] は目録の行から始まった「repo の最上位ファイル全部」。展開は hf.download が
    # fetch_sizes の分岐で行うので、記録の時点では空でよい（取得時に決まる）。
    if not repo or not (files or fetch_sizes):
        raise ValueError("HuggingFace取得の repo または files がありません")
    library_id = str(params.get("library_id") or "")
    revision = str(params.get("revision") or "main")
    expected_bytes = int(params.get("expected_bytes") or 0)
    # 量子化のサブフォルダ（GGUF の分割片）は引数として残す。秘密値は入れない。
    quantization = str(params.get("quantization") or "")
    register = params.get("register")
    register = dict(register) if isinstance(register, dict) else None

    async def run(job: jobs.Job) -> dict:
        # 古い記録（量子化無し）には引数を足さない（既存の呼び出し形を壊さない）。
        extra = {"quantization": quantization} if quantization else {}
        return await hf.download(
            job, repo, files, library_id=library_id, revision=revision,
            expected_bytes=expected_bytes, fetch_sizes=fetch_sizes,
            register=register, **extra,
        )

    return run


def _splash_runner(params: dict[str, Any]) -> Runner:
    """Splash の目録の行。何をどこへ取るかは目録が持つので、引数は行の id と版だけ。"""
    async def run(job: jobs.Job) -> dict:
        from app.models_mgmt import splash_catalog

        return await splash_catalog.acquire(job, str(params["splash"]), revision=str(params.get("revision") or ""),
                                            register=params.get("register"))

    return run


def huggingface_download_title(params: dict[str, Any]) -> str:
    if params.get("splash"):
        from app.models_mgmt import runtime_catalog

        # 画面は、再開した取得を名前で目録の行に結び付ける（同じ repo に、いくつもの行がある）
        if (entry := runtime_catalog.get_entry("splash", str(params["splash"]))) is not None:
            return f"モデル取得: {entry.name}"
    return f"HuggingFace取得: {params.get('repo', '')}"


def strata_start_runner(params: dict[str, Any]) -> Runner:
    """Strata の初回起動（重みの取得を含む）Job を、保存した引数から作り直す。"""
    alias = str(params.get("alias") or "")
    if not alias:
        raise ValueError("Strata起動の alias がありません")

    on_conflict = "switch" if params.get("on_conflict") == "switch" else "wait"

    async def run(job: jobs.Job) -> dict:
        job.set_progress("Strataモデルを取得・起動しています。容量と環境により時間がかかります", 0, 1)
        from app.models_mgmt import provider_adapters

        await provider_adapters.load_model(
            "strata", alias, on_conflict=on_conflict,
            progress=lambda text: job.set_progress(text, 0, 1))
        job.set_progress("起動完了", 1, 1)
        return {"alias": alias, "loaded": True}

    return run


def strata_start_title(params: dict[str, Any]) -> str:
    return f"Strata初回起動: {params.get('alias', '')}"


def _hf_cleanup(params: dict[str, Any]) -> None:
    """取り消しのとき HF 取得の途中ファイルを消す（実処理は hf.py。遅延読み込み）。"""
    from app.models_mgmt import hf, splash_catalog

    if params.get("splash"):
        splash_catalog.discard(str(params["splash"]))
    else:
        hf.cleanup_partial_files(params)


jobs.register_resumable(
    "model.hf_download",
    huggingface_download_runner, title=huggingface_download_title,
    cleanup=_hf_cleanup, keep_partial=True,       # 何十 GB にもなる。もう一度始めれば続きから取れる（hf.py の決まり）
)
jobs.register_resumable("model.strata.start", strata_start_runner, title=strata_start_title)


# ---------------------------------------------------------------- Maya の「ダウンロードして登録」
# 2026-11-28: 本体の自動更新（5 分ごと・強制）の再起動で、走っていた Maya の取得（hf download）が止められ、
# 続きが取られなかった（利用者「自動再開機能は有効なのに効いていない」）。hf download は途中のファイル
# （.incomplete）から続きを取れるので、同じ引数で作り直す。


def maya_download_runner(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    async def run(job: jobs.Job) -> dict:
        from app.models_mgmt import maya_s

        state = await maya_s.download_and_register_stream(
            job, setup_id=str(params["setup_id"]), folder=str(params["folder"]),
            context=int(params.get("context") or 65536), gpu_index=int(params.get("gpu_index") or 0),
            replace=str(params.get("replace") or ""))
        job.set_progress("ダウンロードして登録しました", 3, 3)
        return state

    return run


def maya_download_title(params: dict[str, Any]) -> str:
    return f"Mayaダウンロード {params.get('setup_id', '')}"


jobs.register_resumable("model.maya-s.download", maya_download_runner, title=maya_download_title)
