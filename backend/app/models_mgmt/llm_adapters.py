"""ローカル LLM ランタイムの共通の型（Adapter）と登録表。

統合の計画 docs/PLAN-llm-gateway-unification.md 段 2。**既存のモジュール（llama.py・strata_gateway.py・
maya_s.py・radiance.py・sly_radiance.py）を包むだけ**で、振る舞いは変えない。
ランタイムごとに散らばっていた「GPU をどれだけ抱えるか（28GiB の決め打ち）」「実エンドポイントの形」
「プロンプトの余裕（文脈の窓の残り）」をここへ寄せる。ランタイムを足すときは Adapter を 1 つ書いて
`register` するだけにする（段 3 以降で選び方・admission もこの表を使う）。

管理外の扱い（段 1 の注意）: `local_llm.ensure_ready_by_base_url` は管理外の宛先に False、
`llama.ensure_ready_by_base_url` は True（素通し）を返す。違いは呼び出し側で揃えている
（`runtime_lifecycle.ensure_managed_runtime_ready` が先に `instance_for_port` で管理外を通す）。
この段では揃え方を変えず、試験（test_llm_adapters.py）で固定する。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

# Strata・Maya-S・コンテナ系（Radiance・Sly）が抱える GPU の目安。重みはディスクからの MoE 配信で、
# ファイルの大きさは常駐量にならないので固定の見積りを使う（実際は約 28GiB）。以前は
# resource_provider.py の 3 か所に同じ値が決め打ちされていた。
LARGE_RUNTIME_BYTES = 28 * 1024**3


@runtime_checkable
class RuntimeAdapter(Protocol):
    """ローカル LLM ランタイムの共通の口。"""

    runtime: str
    managed: bool          # ControlDeck が起動・停止を持つか
    fits_output: bool      # ゲートウェイが prompt_room で出力の長さを縮めるか

    def gpu_footprint(self, instance: dict, *, include_mmproj: bool = True) -> int: ...

    def chat_endpoint(self, instance: dict) -> tuple[str, str]: ...

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None: ...


def file_bytes(instance: dict, keys: tuple[str, ...] = ("model_path", "mmproj_path")) -> int:
    """instance の重みファイルの合計の大きさ。読めないものは 0。"""
    total = 0
    for key in keys:
        path = str(instance.get(key) or "")
        if not path:
            continue
        try:
            total += Path(path).stat().st_size
        except OSError:
            continue
    return total


class _BaseAdapter:
    runtime = ""
    managed = True
    fits_output = False
    large = False  # True なら重みの大きさでなく LARGE_RUNTIME_BYTES を抱えるとみなす

    def gpu_footprint(self, instance: dict, *, include_mmproj: bool = True) -> int:
        if self.large:
            return LARGE_RUNTIME_BYTES
        return file_bytes(instance, ("model_path", "mmproj_path") if include_mmproj else ("model_path",))

    def cold_load_peak(self, instance: dict, footprint: int) -> int:
        """停止中のモデルを載せるときの GPU のピークの見積り（既定の式）。
        根拠の記録は無い初期の決め打ち（重みの 1.75 倍・または +2GiB の大きい方）。llama.cpp 以外はこのまま（変える根拠が無い）。"""
        return max(footprint + 2 * 1024**3, int(footprint * 1.75))

    def upstream_model_id(self, instance: dict) -> str:
        return str(instance["alias"])

    def chat_endpoint(self, instance: dict) -> tuple[str, str]:
        """(実インスタンスの base_url, 上流へ送るモデル名)。gateway.resolve_internal_target と同じ形。"""
        return f"http://127.0.0.1:{int(instance['port'])}/v1", self.upstream_model_id(instance)

    def auth_headers(self) -> dict[str, str]:
        """このランタイムのサーバーが求める鍵（無ければ空）。"""
        return {}

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        return None  # 文脈の窓の残りを数えないランタイム

    # 以降は local_llm の同名関数が使う module への薄い委譲（既存の module_for と同じ実体）。
    def module(self):
        from app.models_mgmt import local_llm
        return local_llm.module_for(self.runtime)

    def installed(self) -> bool:
        return bool(self.module().installed())

    def instances(self) -> list[dict]:
        from app.models_mgmt import local_llm
        return local_llm.list_instances(runtime=self.runtime)


class LlamaAdapter(_BaseAdapter):
    runtime = "llama.cpp"

    def gpu_footprint(self, instance: dict, *, include_mmproj: bool = True) -> int:
        """GPU へ載る量の見積り。優先順: 登録の上書き（gpu_footprint_gb）> ファイルの大きさ − lazy で載らないテンソル + 別 GGUF の MTP/ドラフト。"""
        try:
            override = float(instance.get("gpu_footprint_gb") or 0)
        except (TypeError, ValueError):
            override = 0.0
        if override > 0:
            return int(override * 1024**3)
        # CPU だけで動かす（n_gpu_layers=0・--device none）モデルは GPU を使わない。重みの大きさを GPU の予約に数えると、
        # 空の GPU でも「他が使っている」ことになり、総量ぎりぎりの要求が通らなくなる（2026-12-19 の bge-m3 1.08GiB）。
        try:
            if int(instance.get("n_gpu_layers", 999)) == 0:
                return 0
        except (TypeError, ValueError):
            pass
        from app.models_mgmt import gguf_tensors
        total = file_bytes(instance, ("model_path", "mmproj_path") if include_mmproj else ("model_path",))
        path = str(instance.get("model_path") or "")
        if path:
            total = max(0, total - gguf_tensors.lazy_tensor_bytes(path))
        return total + file_bytes(instance, ("spec_draft_model_path",))

    def cold_load_peak(self, instance: dict, footprint: int) -> int:
        """llama.cpp は GGUF を mmap で読み、重みを一度に倍にはしない。ピーク = GPU へ載る量 + KV・計算用の余白。
        余白は 2GiB と重みの 15% の大きい方。実測（2026-12-04・Qwen4-35B-A3B Q4_K_M）は載せている最中も含め約 25.7GB で、
        載る量 21.9GB + MTP 1.3GB = 23.2GB に対する上乗せは約 2.5GB。この余白（5.5GB）はそれを覆う。
        足りずに落ちたら oom_recommendation が次の見積りを上げる。"""
        return footprint + max(2 * 1024**3, int(footprint * 0.15))

    def installed(self) -> bool:
        return bool(self.module().is_installed())


class StrataAdapter(_BaseAdapter):
    runtime = "strata"
    large = True

    def upstream_model_id(self, instance: dict) -> str:
        return "strata"  # Strata は alias でなくこの名前で受ける

    def installed(self) -> bool:
        from app.models_mgmt import strata
        return bool(strata.installed())


class MayaSAdapter(_BaseAdapter):
    runtime = "maya-s"
    large = True
    fits_output = True  # prompt + 出力が文脈を超えると断られるので、出力側を縮める

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        from app.models_mgmt import maya_s
        return await maya_s.prompt_room(messages, port=int(instance["port"]))


class RadianceAdapter(_BaseAdapter):
    runtime = "radiance"
    large = True
    # radiance.prompt_room はあるが、ゲートウェイは縮めに使っていない（振る舞いを変えない）。

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        from app.models_mgmt import radiance
        return await radiance.prompt_room(str(instance["alias"]), messages)


class SlyRadianceAdapter(_BaseAdapter):
    runtime = "sly-radiance"
    large = True
    fits_output = True  # vLLM も Maya-S と同じく、文脈を超える出力を断る

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        from app.models_mgmt import sly_radiance
        return await sly_radiance.prompt_room(str(instance["alias"]), messages)


class MlxAdapter(_BaseAdapter):
    runtime = "mlx"
    fits_output = True  # 「プロンプト＋出力の上限」が文脈を超える要求を断る

    def gpu_footprint(self, instance: dict, *, include_mmproj: bool = True) -> int:
        try:
            return sum(path.stat().st_size for path in Path(str(instance.get("model_path") or "")).glob("*.safetensors"))
        except OSError:
            return 0

    def cold_load_peak(self, instance: dict, footprint: int) -> int:
        """重みは safetensors を mmap で読む（llama.cpp と同じ式。実機の測定はまだ）。"""
        return footprint + max(2 * 1024**3, int(footprint * 0.15))

    def auth_headers(self) -> dict[str, str]:
        from app.models_mgmt import mlx
        return mlx.auth_headers()

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        from app.models_mgmt import mlx
        return await mlx.prompt_room(str(instance["alias"]), messages)


class SplashAdapter(_BaseAdapter):
    runtime = "splash"
    measures_memory = False  # 使う量は、いつも起動の引数の上限（--max-memory）で見る
    fits_output = True  # 「プロンプト＋出力の上限」が文脈を超える要求を断る

    def gpu_footprint(self, instance: dict, *, include_mmproj: bool = True) -> int:
        from app.models_mgmt import splash
        return splash.start_bytes(instance)

    def cold_load_peak(self, instance: dict, footprint: int) -> int:
        """読み込みの間も、起動の引数で決めた上限（--max-memory）を超えない。"""
        return footprint

    def auth_headers(self) -> dict[str, str]:
        from app.models_mgmt import splash
        return splash.auth_headers()

    async def prompt_room(self, instance: dict, messages: list) -> tuple[int, int] | None:
        from app.models_mgmt import splash
        return await splash.prompt_room(str(instance["alias"]), messages)


_ADAPTERS: dict[str, Any] = {}


def register(adapter: Any) -> Any:
    """Adapter を登録表へ入れる（同じ runtime は置き換え）。"""
    _ADAPTERS[str(adapter.runtime)] = adapter
    return adapter


def get(runtime: str) -> Any | None:
    return _ADAPTERS.get(str(runtime))


def adapters(*, managed_only: bool = False) -> list[Any]:
    return [a for a in _ADAPTERS.values() if a.managed or not managed_only]


def measures_memory(runtime: str) -> bool:
    """載せたときの使用量の実測（model_fit）を見積りに使うランタイムか。重みを降ろして待つ物は、その間の小さい値を覚えてしまうので使わない。"""
    return bool(getattr(get(runtime), "measures_memory", True))


def is_large(runtime: str) -> bool:
    """重みの大きさでなく固定の目安（LARGE_RUNTIME_BYTES）で見積もるランタイムか。"""
    return bool(getattr(get(runtime), "large", False))


def cold_load_peak(instance: dict, footprint: int) -> int:
    """停止中のモデルを載せるときのピークの見積り。登録の無いランタイムは既定の式。"""
    adapter = get(str(instance.get("runtime")))
    if adapter is None or not hasattr(adapter, "cold_load_peak"):
        return max(footprint + 2 * 1024**3, int(footprint * 1.75))
    return adapter.cold_load_peak(instance, footprint)


def gpu_footprint(instance: dict, *, include_mmproj: bool = True) -> int:
    """instance が抱える GPU の目安。登録の無いランタイムは llama.cpp と同じく重みファイルの大きさ。"""
    adapter = get(str(instance.get("runtime")))
    if adapter is None:
        return file_bytes(instance, ("model_path", "mmproj_path") if include_mmproj else ("model_path",))
    return adapter.gpu_footprint(instance, include_mmproj=include_mmproj)


for _adapter in (LlamaAdapter(), StrataAdapter(), MayaSAdapter(), RadianceAdapter(),
                 SlyRadianceAdapter(), MlxAdapter(), SplashAdapter()):
    register(_adapter)
