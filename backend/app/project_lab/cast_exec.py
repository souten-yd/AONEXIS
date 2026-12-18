"""「声と立ち絵」が使う外部の担い手（SonicForge・MediaForge・手元の VLM）への口。

作業列（cast_flow）はここの `executors` だけを呼ぶ。試験は `executors` を偽物に差し替える
（本番の Add-on は試験で使わない）。実体は既存の道の薄い写し:
  声      : execution.invoke(workflow_executors, sonic-forge, sonic.voice.cast)   同期で結果を返す
  声の削除・一覧・作り直し: agent tool sonic.voice.delete / list / create（clone。Job 経由）
  立ち絵  : agent tool media.generate（image.edit / image.generate。券 grant で今の絵を渡す。
            workflow 版は券を取り込まないため、終わるまで待って asset_id を返す agent 版を使う）
  取り出し: execution.fetch_asset（Add-on の asset 読み出し口）
  説明文  : knowledge.pdf_ingest.vlm_ask（ゲートウェイ vision.analyze・ローカルだけ・クラウドへは出ない）
"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

from app.addon_runtime import grants as runtime_grants
from app.addons import execution

SONIC = "sonic-forge"
MEDIA = "media-forge"
SONIC_ASSET = execution.ASSET_CONTENT_PATHS[SONIC]
MEDIA_ASSET = execution.ASSET_CONTENT_PATHS[MEDIA]


def availability(permissions: set[str], *, image: bool = False) -> str | None:
    """声（SonicForge の sonic.voice.cast）、立ち絵なら MediaForge（media.generate）が、いま使えるか。
    使えなければ利用者へ見せる理由、使えるなら None。作業を列へ積む前に呼ぶ（積んでから executor が失敗しない）。
    同期（レジストリの読み取り）。呼び出し側が to_thread へ出す。試験は差し替える。"""
    checks = [("SonicForge（声）", SONIC, "workflow_executors", "sonic.voice.cast")]
    if image:
        checks.append(("MediaForge（立ち絵）", MEDIA, "agent_tools", "media.generate"))
    for label, addon, kind, contribution in checks:
        try:
            execution.find_for_user(kind, addon, contribution, permissions)
        except execution.AddonExecutionError as exc:
            hint = {"addon_not_found": "入っていません", "addon_disabled": "無効です",
                    "contribution_unavailable": "いまは使えません（止まっている・契約が合わない）"}.get(exc.code, "使えません")
            return f"{label}が{hint}。設定の機能から入れて、有効にして起動してください"
    return None


class ExecError(RuntimeError):
    """利用者に見せてよい失敗の理由。"""


def _wrap(exc: execution.AddonExecutionError) -> ExecError:
    return ExecError(f"{exc} ({exc.code})")


class Executors:
    """実体。`user` は {"id": int, "permissions": set[str]}。"""

    async def voice_cast(self, user: dict[str, Any], payload: dict[str, Any], *, subject: str) -> dict[str, Any]:
        try:
            return await execution.invoke(
                "workflow_executors", SONIC, "sonic.voice.cast",
                {"input": payload, "correlation": {"execution_id": None, "node_id": None}},
                subject=subject, actor_user_id=user["id"], permissions=user["permissions"],
            )
        except execution.AddonExecutionError as exc:
            raise _wrap(exc) from exc

    async def _agent(self, addon: str, contribution: str, user: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
        try:
            job = await execution.create_agent_tool_job(
                addon, contribution, args, owner_user_id=user["id"], permissions=user["permissions"])
            return await execution.wait_agent_tool_job(job)
        except execution.AddonExecutionError as exc:
            raise _wrap(exc) from exc

    async def voice_list(self, user: dict[str, Any]) -> list[dict[str, Any]]:
        result = await self._agent(SONIC, "sonic.voice.list", user, {})
        output = result.get("output") if isinstance(result, dict) else None
        voices = output.get("voices") if isinstance(output, dict) else None
        return [v for v in voices if isinstance(v, dict)] if isinstance(voices, list) else []

    async def voice_delete(self, user: dict[str, Any], voice_id: str) -> None:
        try:
            await self._agent(SONIC, "sonic.voice.delete", user, {"voice_id": voice_id})
        except ExecError as exc:
            if "voice_not_found" in str(exc):
                return   # 既に無いなら目的は果たしている
            raise

    def read_grant(self, user: dict[str, Any], path: Path) -> str:
        """今の立ち絵を MediaForge へ渡す読み取り grant（本体の中から作る。agent 用 project_input_grant と同じ道）。"""
        try:
            return runtime_grants.create(MEDIA, user["id"], str(path), "read")["grant_id"]
        except (runtime_grants.GrantError, OSError, ValueError) as exc:
            raise ExecError(f"今の立ち絵を Add-on へ渡せません: {exc}") from exc
        except Exception as exc:  # files.FileAccessError など（許可された場所の外）
            raise ExecError(f"今の立ち絵を Add-on へ渡せません: {exc}") from exc

    async def voice_clone(self, user: dict[str, Any], *, name: str, path: Path, ref_text: str,
                          model: str = "") -> dict[str, Any]:
        """保管した見本の音から、同じ名前で声を作り直す（sonic.voice.create の clone・Irodori）。

        見本は ControlDeck が Irodori で作った合成音声。読み取り grant は本体の中から作る（image と同じ道）。
        """
        try:
            grant = runtime_grants.create(SONIC, user["id"], str(path), "read")["grant_id"]
        except Exception as exc:  # noqa: BLE001 - grant・許可された場所の外など
            raise ExecError(f"保管した見本の音を Add-on へ渡せません: {exc}") from exc
        args: dict[str, Any] = {"name": name, "method": "clone", "languages": ["ja"], "reference_grant": grant,
                                "rights_confirmed": True, "engine": "tts.irodori"}
        if ref_text:
            args["reference_text"] = ref_text
        if model:
            args["model"] = model
        result = await self._agent(SONIC, "sonic.voice.create", user, args)
        output = result.get("output") if isinstance(result, dict) else None
        return output if isinstance(output, dict) else {}

    async def transcribe(self, user: dict[str, Any], path: Path) -> str:
        """プロジェクトの音 1 本を SonicForge の ASR（sonic.transcribe）で書き起こす。作り直さず聞き取りだけ。"""
        try:
            grant = runtime_grants.create(SONIC, user["id"], str(path), "read")["grant_id"]
        except Exception as exc:  # noqa: BLE001 - grant・許可された場所の外など
            raise ExecError(f"音を Add-on へ渡せません: {exc}") from exc
        result = await self._agent(SONIC, "sonic.transcribe", user, {
            "task": "speech.asr.transcribe", "input": {"grant_id": grant}, "content_language": "ja", "quality": "balanced"})
        output = result.get("output") if isinstance(result, dict) else None
        found = _transcript_text(output)
        if found is None:
            raise ExecError("ASR の答えから文字を取り出せませんでした")
        return found

    async def image_job(self, user: dict[str, Any], *, operation: str, intent: str, seed: int,
                        grant_id: str | None, size: tuple[int, int] | None = None) -> str:
        """画像 1 枚を作り、asset_id を返す（終わるまで待つ）。size は (幅, 高さ)。
        渡さないと MediaForge は 1024×1024 で描く（縦長の立ち絵が正方形になる・2026-12-09）。"""
        constraints: dict[str, Any] = {"seed": seed}
        if size:
            constraints["width"], constraints["height"] = size
        args: dict[str, Any] = {"operation": operation, "intent": intent, "constraints": constraints}
        if operation == "image.edit":
            constraints["edit_mode"] = "reference"
            args["inputs"] = [{"grant_id": grant_id}]
        result = await self._agent(MEDIA, "media.generate", user, args)
        output = result.get("output") if isinstance(result, dict) else None
        asset = output.get("asset_id") if isinstance(output, dict) else None
        if not isinstance(asset, str):
            ids = output.get("asset_ids") if isinstance(output, dict) else None
            asset = ids[0] if isinstance(ids, list) and ids else None
        if not isinstance(asset, str):
            raise ExecError("画像の asset を受け取れませんでした")
        return asset

    async def fetch(self, user: dict[str, Any], addon: str, asset_id: str, *, subject: str) -> bytes:
        template = SONIC_ASSET if addon == SONIC else MEDIA_ASSET
        try:
            return await execution.fetch_asset(addon, template, asset_id, subject=subject,
                                               actor_user_id=user["id"])
        except execution.AddonExecutionError as exc:
            raise _wrap(exc) from exc

    async def describe(self, prompt: str, image: bytes, model: str = "") -> tuple[str, str]:
        """手元の VLM に画像と指示を渡す。(答え, 使ったモデル名)。使えなければ ExecError。"""
        from app.knowledge import pdf_ingest

        png = _as_png(image)
        answer, used = await pdf_ingest.vlm_ask(prompt, png, None, max_tokens=900)
        if not answer:
            raise ExecError("手元の VLM が使えません（モデルを起動してから、もう一度）")
        return answer, used

    async def llm_text(self, system: str, prompt: str, model: str = "") -> tuple[str, str]:
        """手元の LLM（ゲートウェイの text.generate・ローカルだけ・クラウドへは出ない）で文を作る。(答え, モデル名)。

        止まっているモデルは、ゲートウェイが呼ばれたときに載せる（ControlDeck の既存の決まり）。
        model を指定すると、ゲートウェイが選んだモデルの代わりにそれを使う（宛先の検査は同じ）。
        """
        import dataclasses

        from app.addon_runtime.ai import _complete_with_host_admission
        from app.models_mgmt.ai_gateway import AITargetUnavailable, require_local_target, resolve_ai_target
        from app.models_mgmt.runtime_provider import RuntimeChatRequest
        from app.patents.service import _JobRequest

        try:
            target = await resolve_ai_target("text.generate")
            await asyncio.to_thread(require_local_target, target)
        except (AITargetUnavailable, OSError) as exc:
            raise ExecError("手元の LLM が使えません（ゲートウェイのモデルを確かめてください）") from exc
        if model:
            target = dataclasses.replace(target, model=model)
        request = RuntimeChatRequest(
            base_url=target.base_url, model=target.model, temperature=0.4, max_tokens=700, thinking=False,
            disable_thinking=True, timeout_seconds=300, local_only=True,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}])
        try:
            answer, _ = await _complete_with_host_admission(target, request, _JobRequest(None))
        except Exception as exc:  # noqa: BLE001
            raise ExecError("手元の LLM が答えませんでした") from exc
        if not (answer or "").strip():
            raise ExecError("手元の LLM の答えが空でした")
        return answer.strip(), str(target.model)


def _transcript_text(output: object) -> str | None:
    """sonic.transcribe の output から書き起こしの文字を取り出す（text / transcript / segments[].text のどれでも）。"""
    if isinstance(output, str):
        return output
    if not isinstance(output, dict):
        return None
    for key in ("text", "transcript"):
        if isinstance(output.get(key), str):
            return output[key]
    for key in ("result", "transcription", "output"):
        inner = _transcript_text(output.get(key))
        if inner is not None:
            return inner
    segments = output.get("segments")
    if isinstance(segments, list):
        parts = [str(x.get("text") or "") for x in segments if isinstance(x, dict)]
        return "".join(parts)
    return None


def _as_png(data: bytes) -> bytes:
    if data.startswith(b"\x89PNG"):
        return data
    try:
        from PIL import Image

        buffer = io.BytesIO()
        Image.open(io.BytesIO(data)).convert("RGB").save(buffer, "PNG")
        return buffer.getvalue()
    except Exception as exc:  # noqa: BLE001
        raise ExecError("画像を VLM へ渡せる形に変えられません") from exc


executors: Executors = Executors()
