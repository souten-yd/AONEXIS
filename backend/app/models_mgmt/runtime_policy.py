"""LLM runtime横断の選択・共通運用ポリシー。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from app.config import data_dir


class ChatDefaults(BaseModel):
    # 思考(reasoning)はモデル個別設定へ移した（models_mgmt/thinking.py）。
    # モデルごとに適正な深さが違い、共通設定で一律に縛ると調整できなくなるため。
    # 旧 reasoning キーが残った設定ファイルは pydantic が無視するのでそのまま読める。
    timeout_seconds: int = Field(default=300, ge=10, le=1800)


class DeepResearchSettings(BaseModel):
    # True: 根拠の量とレポートの長さを、使うモデルのコンテキスト長から決める（context_budget）。
    # False: 下の 2 つの固定値を使う（2026-11-18 から既定は True）
    auto_from_context: bool = True
    evidence_context_chars: int = Field(default=90000, ge=12000, le=500000)
    max_report_tokens: int = Field(default=32768, ge=8192, le=262144)
    timeout_seconds: int = Field(default=1800, ge=300, le=7200)

    @model_validator(mode="before")
    @classmethod
    def keep_custom_values(cls, data):
        """この項目が無かった頃に、根拠の量かレポートの長さを手で変えていたなら、自動にしない（上書きしない）。"""
        if isinstance(data, dict) and "auto_from_context" not in data and (
                data.get("evidence_context_chars", 90000) != 90000 or data.get("max_report_tokens", 32768) != 32768):
            return {**data, "auto_from_context": False}
        return data


class ModelLibrary(BaseModel):
    """モデルファイルの保存先。

    ボリュームはマウント名ではなく UUID で参照し、相対サブパスを持つ。マウント名は
    ユーザーが変えられ、デバイス名もハードウェア構成で変わるため直書きしない。
    volume_uuid が空のエントリは従来どおり絶対 path を使う（後方互換）。
    """

    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    label: str = Field(min_length=1, max_length=128)
    volume_uuid: str = Field(default="", max_length=64)
    subpath: str = Field(default="", max_length=512)
    path: str = Field(default="", max_length=1024)
    default: bool = False


class AmdGpuSettings(BaseModel):
    enabled: bool = False
    profile: Literal["quiet", "balanced", "full", "custom"] = "quiet"
    power_limit_watts: int = Field(default=210, ge=1, le=2000)
    # auto     GPU に任せる（負荷で上下する）
    # minimum  最低段に張り付かせる
    # limit    0 段目から level までを許す（上限を決めるだけで、下も使う）
    # maximum  最高段に張り付かせる
    #
    # limit は「上限」であって「固定」ではない。level に最大段を指定しても全域が
    # 使えるだけで、auto と変わらない。上げっぱなしにしたいときは maximum を使う。
    #
    # ただし推論のためには要らない。実測（R9700 / gfx1201）では、auto でも負荷が
    # かかれば最高段（1258 MHz）まで上がり、生成は 50.37 対 50.26 tok/s で差が
    # 無かった。maximum の効果は「無負荷でも上げ続ける」ことだけで、idle が
    # 12W から 17W に増える。既定は auto でよい。
    memory_clock_mode: Literal["auto", "minimum", "limit", "maximum"] = "auto"
    memory_clock_level: int = Field(default=0, ge=0, le=63)
    core_clock_mode: Literal["auto", "limit", "maximum"] = "auto"
    core_clock_level: int = Field(default=0, ge=0, le=63)


class CompactionSettings(BaseModel):
    """会話の自動圧縮（AIアシスタントと OpenCode で共通）。発火点は compaction.threshold が決める。"""
    enabled: bool = True
    # auto: コンテキスト長に応じた割合（短い窓ほど早め）＋上限。percent: 窓に対する固定割合。
    mode: Literal["auto", "percent"] = "auto"
    percent: int = Field(default=80, ge=40, le=95)
    # auto の上限トークン。窓が広くても、これを超える会話は読み直しが遅く精度も落ちるため畳む。0 = 上限なし。
    max_tokens: int = Field(default=262144, ge=0, le=4_194_304)


class AddonGpuSettings(BaseModel):
    """Add-on（MediaForge / SonicForge）が GPU を要るときに、常駐 LLM をどう譲るか。

    auto:      LLM が推論していなければ降ろして GPU を貸す。推論中なら待たずに RAM へ回す。
    swap:      必ず GPU を貸す。走っている推論は終わるまで待ち、新しい LLM 要求は生成が終わるまで待たせる。
    llm_first: LLM は降ろさない。Add-on は RAM（CPU）で動くか、空くまで待つ。

    どれでも、走っている推論は切らない。貸した LLM は生成が終わると載せ直す（restore）。
    """
    mode: Literal["auto", "swap", "llm_first"] = "auto"
    restore: bool = True
    # 生成が終わってから載せ直すまでの間。続けて来る生成（画像を何枚も）の間に載せ直さないため。
    restore_delay_sec: int = Field(default=15, ge=0, le=600)
    # 貸している間、LLM 要求を待たせる上限。Add-on が抜けなくなっても会話が止まり続けないため。
    max_lend_sec: int = Field(default=1800, ge=60, le=7200)


class SwapSchedulerSettings(BaseModel):
    """モデルの載せ替えの調停（swap_scheduler.py）。

    aging_seconds: 別のモデルの要求が待つほど優先度が上がる速さ。小さいほど早く載せ替える
      （点数 = (待っている数 + 最古の待ち秒 / aging_seconds) ÷ 載せ替えの見込み秒）。
    prefetch: 次に載せるモデルの重みを、メモリに余裕があるときだけ先にページキャッシュへ読む。
    """
    aging_seconds: int = Field(default=30, ge=5, le=600)
    prefetch: bool = True


# 撤去したランタイム。古い設定に残っていても読み替える（RuntimePolicy._retire_removed_runtimes）。
RETIRED_RUNTIMES = ("ollama", "lucebox")


class RuntimePolicy(BaseModel):
    selected_runtime: Literal["llama.cpp", "strata", "maya-s", "radiance", "sly-radiance", "mlx", "splash"] = "llama.cpp"
    # llama.cppのみROCm/Vulkanを選択。Strataは任意導入の専用ランタイム。
    selected_backend: Literal["rocm", "vulkan", "metal", ""] = ""
    coexistence: Literal["exclusive", "coexist"] = "exclusive"
    idle_unload_enabled: bool = False
    # P1（docs/design-llm-route-optimization.md）: ゲートウェイの要求の中でインスタンスの一覧を 1 秒使い回す。
    # 状態が変わる操作（起動・停止・載せ替え・アイドル解放）で捨て、接続の失敗は 1 回だけ引き直してやり直す。既定は切。
    gateway_reuse_instances: bool = False
    idle_unload_minutes: int = Field(default=30, ge=1, le=1440)
    # P2（docs/design-llm-route-optimization.md）: アイドルで降ろした同じモデルを 15 分以内に読み直すことが続いたら、
    # そのモデルのアイドルの待ちを自動で伸ばす（上限 idle_extend_max_minutes）。使われなくなれば元へ戻る。
    # 載せ替え・Add-on への貸し出し・Strata の更新の前の解放はアイドルの待ちを見ないので、伸ばしても邪魔をしない。既定は入。
    idle_adaptive_extend: bool = True
    idle_extend_max_minutes: int = Field(default=90, ge=1, le=1440)
    # P4（docs/design-llm-route-optimization.md）: ゲートウェイの HTTP を通らない内部の直結（アシスタント・ニュース・特許・
    # ナレッジ・Workflow）と Add-on 用 AI ゲートウェイの生成も、ゲートウェイと同じ受け入れ（実行中の数・載せ替えの順番・
    # 貸し出し中/専有中の待ち）を通す。HTTP は通さない。既定は切（切でも「入なら待ったか」を llm.admit.shadow.* に数える）。
    internal_admission: bool = False
    # 入のとき、載せ替えの順番待ち・貸し出し中/専有中の待ちの上限（秒）。超えたら断る（モデルを載せる時間は含めない）。
    internal_admission_max_wait_sec: int = Field(default=600, ge=10, le=7200)
    max_loaded_models: int = Field(default=1, ge=1, le=16)
    vram_margin_gib: float = Field(default=3, ge=0, le=256, allow_inf_nan=False)
    # 画像生成などGPUを使う他の処理はVRAMが空いていなければRAM(host)へ載るので、
    # LLMを退避させる経路そのものを持たない。明示的な解放要求だけ受け付ける。
    gateway_only: bool = True
    drain_timeout_sec: int = Field(default=120, ge=1, le=600)
    # 既定モデルの指定は selected_runtime + preferred_models（ランタイム別の優先モデル）で持つ。
    # 単一の default_model_ref は gateway.resolve_instance のフォールバック（起動中 → 優先 → 登録順）で
    # 置き換わったため未使用。旧 model-runtime-policy.json に残っても pydantic が読み捨てる。
    preferred_models: dict[Literal["llama.cpp", "strata", "maya-s", "radiance", "sly-radiance", "mlx", "splash"],
                           Annotated[str, Field(max_length=512)]] = Field(default_factory=dict)
    assistant_name: str = Field(default="AIアシスタント", min_length=1, max_length=64)
    chat: ChatDefaults = Field(default_factory=ChatDefaults)
    deep_research: DeepResearchSettings = Field(default_factory=DeepResearchSettings)
    compaction: CompactionSettings = Field(default_factory=CompactionSettings)
    addon_gpu: AddonGpuSettings = Field(default_factory=AddonGpuSettings)
    swap_scheduler: SwapSchedulerSettings = Field(default_factory=SwapSchedulerSettings)
    amd_gpu: AmdGpuSettings = Field(default_factory=AmdGpuSettings)
    # 空なら libraries.py が data_dir/models/gguf の既定1件を合成する（後方互換）。
    model_libraries: list[ModelLibrary] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _retire_removed_runtimes(cls, raw):
        """撤去したランタイム（Ollama・Lucebox）の古い設定を、既定のランタイムへ読み替える。

        selected_runtime が撤去済みの名前なら既定（llama.cpp）へ、preferred_models の撤去済みの名前の鍵は捨てる。
        ほかの設定（モデルの上限・共存・アイドルなど）は残す。エラーにしない。
        """
        if not isinstance(raw, dict):
            return raw
        raw = dict(raw)
        if raw.get("selected_runtime") in RETIRED_RUNTIMES:
            raw["selected_runtime"] = "llama.cpp"
            raw["selected_backend"] = ""
        preferred = raw.get("preferred_models")
        if isinstance(preferred, dict):
            raw["preferred_models"] = {k: v for k, v in preferred.items() if k not in RETIRED_RUNTIMES}
        return raw


def _path() -> Path:
    return data_dir() / "model-runtime-policy.json"


def _derived_default() -> RuntimePolicy:
    """既存llama設定がある環境は、その選択を初期値として引き継ぐ。この Mac で Splash を使っていれば Splash。"""
    from app.models_mgmt import splash

    if splash.node() is not None:
        return RuntimePolicy(selected_runtime="splash")
    try:
        from app.models_mgmt import llama

        cfg = llama.get_config()
        backend = str(cfg.get("backend") or "")
        if llama.is_installed() and backend in llama.SELECTABLE_BACKENDS:
            return RuntimePolicy(selected_runtime="llama.cpp", selected_backend=backend)
    except Exception:
        pass
    return RuntimePolicy()


def get_policy() -> RuntimePolicy:
    path = _path()
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("selected_backend") in ("rocm10", "rocm7"):
                raw["selected_backend"] = ""
            return RuntimePolicy.model_validate(raw)
        except (OSError, ValueError):
            pass
    return _derived_default()


def save_policy(policy: RuntimePolicy) -> RuntimePolicy:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(policy.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return policy


def vram_margin_mib() -> int:
    """Common minimum headroom, rounded up to whole MiB."""
    import math

    return math.ceil(get_policy().vram_margin_gib * 1024)


def with_margin_arg(args: list[str], flag: str, *, gib: bool = False, gb10: bool = False) -> list[str]:
    """Replace duplicate reserve flags, keeping a larger per-model reserve.

    gib: the flag takes GiB (MiniMax's --reserve-gb). gb10: GB of 10^9 bytes (Hy4-Flash's --reserve-gb — Maya
    v1.1.73's set_vram_reserve: mib * 1048576 / 1e9), written as Maya's own setup writes it.
    """
    import math

    if gib:
        margin = vram_margin_mib() / 1024
    elif gb10:
        margin = vram_margin_mib() * 1048576 / 1e9
    else:
        margin = vram_margin_mib()
    result: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == flag or arg.startswith(flag + "="):
            if arg == flag and index + 1 >= len(args):
                raise ValueError(f"{flag} の値がありません")
            value = arg.split("=", 1)[1] if "=" in arg else args[index + 1]
            value = float(value)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{flag} の値が不正です")
            margin = max(margin, value)
            index += 1 if "=" in arg else 2
        else:
            result.append(arg)
            index += 1
    if gib:
        return result + [flag, format(margin, "g")]
    if gb10:
        return result + [flag, f"{margin:.3f}".rstrip("0").rstrip(".")]
    return result + [flag, str(math.ceil(margin))]


def prefer_models(items: list[dict], runtime: str, policy: RuntimePolicy | None = None) -> list[dict]:
    """Stable preference among eligible candidates; never changes eligibility."""
    alias = (policy or get_policy()).preferred_models.get(runtime, "")
    return sorted(items, key=lambda item: str(item.get("alias") or item.get("name") or "") != alias)


async def startup_models() -> list[dict]:
    from app.models_mgmt import local_llm

    items = await asyncio.to_thread(local_llm.llm_instances)
    rows = [{"runtime": i["runtime"], "alias": str(i["alias"]),
             "name": str(i.get("name") or i["alias"]),
             "ready": i.get("runtime") != "strata" or bool(i.get("activated"))}
            for i in items]
    from app.models_mgmt import splash

    if (item := await asyncio.to_thread(splash.model)) is not None:
        rows.append({"runtime": splash.RUNTIME, "alias": item["alias"], "name": item["name"], "ready": True})
    return rows


def ensure_gpu_profile(*, force: bool = False, base_url: str = "") -> dict:
    """すべてのLLMロード/生成経路から呼ぶ共通preflight。"""
    from app.models_mgmt import amd_gpu

    result = amd_gpu.apply_profile(get_policy().amd_gpu, force=force)
    if base_url:
        from app.models_mgmt import llama

        llama.mark_used_by_base_url(base_url)
    return result


MAX_OUTPUT_TOKENS = 262_144
DEFAULT_OUTPUT_TOKENS = 8_192


def model_output_tokens(base_url: str, model: str) -> int:
    """runtime/model個別の出力上限を解決する。外部・未設定だけ内部既定へ戻す。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import llama

    configured: int | None = None
    parsed = urlsplit(base_url)
    if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        instance = llama.instance_for_port(parsed.port) if parsed.port else None
        if instance is not None:
            try:
                configured = int(instance.get("n_predict"))
            except (TypeError, ValueError):
                configured = None
    # llama.cppの-1は実質無制限なのでplatform安全上限へ正規化。
    if configured is not None and configured <= 0:
        return MAX_OUTPUT_TOKENS
    return min(MAX_OUTPUT_TOKENS, max(64, configured or DEFAULT_OUTPUT_TOKENS))


async def environment() -> dict:
    from app.models_mgmt import amd_gpu, llama, strata, strata_gateway

    policy = get_policy()
    windows = await asyncio.to_thread(_compaction_windows)
    # ldconfig・systemctl・ファイル走査を含むので、まとめて event loop の外で走らせる
    detected, installed_list, llama_status, strata_installed = await asyncio.to_thread(_probe_local_runtimes)
    installed = set(installed_list)
    health_states = await asyncio.gather(*(
        llama.health(str(item["alias"])) for item in llama_status.get("instances", [])
    )) if llama_status["installed"] else []
    any_llama_running = any(state.get("ok") for state in health_states)
    runtimes = []
    for backend, label in (("rocm", f"llama.cpp / ROCm {llama.ROCM_SERIES_MAJOR}"),
                           ("vulkan", "llama.cpp / Vulkan"), ("metal", "llama.cpp / Metal（この Mac）")):
        if not detected.get(backend) and backend not in installed:
            continue
        # Vulkan is not offered here any more (ROCm is the supported path); an existing
        # Vulkan install still shows so it can be selected or left.
        if backend == "vulkan" and backend not in installed:
            continue
        runtimes.append({
            "id": f"llama.cpp:{backend}", "runtime": "llama.cpp", "backend": backend,
            "label": label, "available": bool(detected.get(backend)),
            "installed": backend in installed,
            "selected": policy.selected_runtime == "llama.cpp" and policy.selected_backend == backend,
            "running": any_llama_running and llama_status.get("backend") == backend,
            "warning": llama.backend_warning(backend),
            "addon_id": "llama-cpp", "coexist": True,
        })
    # Strata appears only once the optional managed terminal has been installed.
    if strata_installed:
        instances = await asyncio.to_thread(strata_gateway.list_instances)
        runtimes.append({
            "id": "strata", "runtime": "strata", "backend": "",
            "label": "Strata（ローカルLLM / R9700）",
            "available": bool(strata.available()), "installed": True,
            "selected": policy.selected_runtime == "strata",
            "running": any(item.get("loaded") for item in instances),
            "warning": "モデルは明示的に登録・初回起動してください",
            "addon_id": "strata", "experimental": True, "coexist": False,
        })
    from app.models_mgmt import maya_s
    maya_state = await asyncio.to_thread(maya_s.runtime_status)
    if maya_state["installed"]:
        runtimes.append({"id": "maya-s", "runtime": "maya-s", "backend": "",
                         "label": "Maya（R9700）", "available": True,
                         "installed": True, "selected": policy.selected_runtime == "maya-s",
                         "running": await asyncio.to_thread(maya_s.is_running), "addon_id": "maya-s",
                         "warning": "選択だけではモデルを起動しません", "experimental": True,
                         "coexist": False})
    from app.models_mgmt.container_runtime import LABELS
    from app.models_mgmt.large_model_lifecycle import container_modules
    for container, module in container_modules().items():
        if await asyncio.to_thread(module.installed):
            container_items = await asyncio.to_thread(module.list_instances)
            form = {"radiance": ".rad", "sly-radiance": "HF 形式のフォルダ", "mlx": "MLX 形式のフォルダ"}[container]
            runtimes.append({"id": container, "runtime": container, "backend": "",
                             "label": f"{LABELS[container]}（{'この Mac' if container == "mlx" else 'R9700'}）",
                             "available": True, "installed": True,
                             "selected": policy.selected_runtime == container,
                             "running": any(item.get("loaded") for item in container_items),
                             "addon_id": container, "experimental": True, "coexist": False,
                             "warning": "" if container_items else f"モデル（{form}）を登録してください"})
    from app.models_mgmt import splash
    splash_item = await asyncio.to_thread(splash.model)
    if splash_item is not None:
        runtimes.insert(0, {"id": splash.RUNTIME, "runtime": splash.RUNTIME, "backend": "", "label": "Splash（この Mac）",
                            "available": True, "installed": True, "selected": policy.selected_runtime == splash.RUNTIME,
                            "running": splash_item["loaded"], "addon_id": "", "warning": "", "coexist": True})
    gpu_caps = await asyncio.to_thread(amd_gpu.capabilities)
    if gpu_caps:
        pwr = gpu_caps["power"]
        gpu_caps["presets"] = {
            "quiet": {"power_limit_watts": pwr["min_watts"],
                      "memory_clock_mode": "limit" if gpu_caps["memory"]["supported"] else "auto",
                      "memory_clock_level": max(0, len(gpu_caps["memory"]["levels"]) - 2),
                      "core_clock_mode": "auto", "core_clock_level": 0},
            "balanced": {"power_limit_watts": round((pwr["min_watts"] + pwr["max_watts"]) / 2),
                         "memory_clock_mode": "auto", "memory_clock_level": 0,
                         "core_clock_mode": "auto", "core_clock_level": 0},
            "full": {"power_limit_watts": pwr["default_watts"], "memory_clock_mode": "auto",
                     "memory_clock_level": 0, "core_clock_mode": "auto", "core_clock_level": 0},
        }
    return {
        "platform": "macOS" if detected.get("metal") else "Linux", "gpu": "AMD" if detected.get("rocm") else "Apple" if detected.get("metal") else "GPU",
        "runtimes": runtimes, "policy": policy.model_dump(), "amd_gpu": gpu_caps,
        "startup_models": await startup_models(),
        "compaction_windows": windows,
        "context_budgets": _context_budgets(windows),

        "addon_gpu_state": await asyncio.to_thread(_addon_gpu_state),
    }


def _probe_local_runtimes() -> tuple[dict, list[str], dict, bool]:
    """このマシンの llama.cpp・Strata の導入状況。同期の I/O と subprocess を含む。"""
    from app.models_mgmt import llama, strata

    return llama.detect_backends(), llama.installed_backends(), llama.runtime_status(), strata.installed()


def _addon_gpu_state() -> dict:
    try:
        from app.models_mgmt.resource_provider import provider

        return provider().lending_state()
    except Exception:  # noqa: BLE001 - 画面の表示で environment を落とさない
        return {"lending": False, "lent": [], "since": 0, "waiting_llm_requests": 0}


def _compaction_windows() -> list[dict]:
    """Each chat model's per-request window, for the compaction preview on the Models page."""
    from app.models_mgmt import compaction, local_llm

    try:
        rows = local_llm.llm_instances()
    except Exception:  # noqa: BLE001 - the preview is optional
        return []
    out = []
    for item in rows:
        window = compaction.window_of(item)
        if window > 0:
            out.append({"alias": str(item.get("alias") or ""), "runtime": str(item.get("runtime") or ""),
                        "name": str(item.get("display_name") or item.get("alias") or ""), "window": window})
    return out


def _context_budgets(windows: list[dict]) -> list[dict]:
    """モデルごとに、コンテキスト長から決まる各機能の量（モデル画面の一覧）。"""
    from app.models_mgmt import context_budget

    return [{**row, **context_budget.for_window(row["window"]).as_dict()} for row in windows]


def normalize_gpu_profile(policy: RuntimePolicy) -> RuntimePolicy:
    """presetを実機能力から具体値へ解決して、サーバー保存値を自己完結させる。"""
    from app.models_mgmt import amd_gpu

    settings = policy.amd_gpu
    if not settings.enabled or policy.selected_runtime in ("splash", "mlx"):      # AMD の GPU を使わない
        return policy
    caps = amd_gpu.capabilities()
    if caps is None:
        raise ValueError("電力・VRAM周波数制御に対応するAMD GPUがありません")
    pwr = caps["power"]
    if settings.profile == "quiet":
        settings.power_limit_watts = pwr["min_watts"]
        settings.memory_clock_mode = "limit" if caps["memory"]["supported"] else "auto"
        settings.memory_clock_level = max(0, len(caps["memory"]["levels"]) - 2)
        settings.core_clock_mode = "auto"
        settings.core_clock_level = 0
    elif settings.profile == "balanced":
        settings.power_limit_watts = round((pwr["min_watts"] + pwr["max_watts"]) / 2)
        settings.memory_clock_mode = "auto"
        settings.memory_clock_level = 0
        settings.core_clock_mode = "auto"
        settings.core_clock_level = 0
    elif settings.profile == "full":
        settings.power_limit_watts = pwr["default_watts"]
        settings.memory_clock_mode = "auto"
        settings.memory_clock_level = 0
        settings.core_clock_mode = "auto"
        settings.core_clock_level = 0
    elif settings.profile == "custom":
        # customは実機DPM level内でMCLK/SCLKを個別指定できる。
        # preset（balanced/full）へ戻した時は各分岐で必ずautoへ戻す。
        pass
    if not pwr["min_watts"] <= settings.power_limit_watts <= pwr["max_watts"]:
        raise ValueError(f"AMD GPU電力上限は{pwr['min_watts']}〜{pwr['max_watts']}Wで指定してください")
    if settings.memory_clock_mode != "auto" and not caps["memory"]["supported"]:
        raise ValueError("このAMD GPUはVRAM周波数levelの変更に対応していません")
    levels = caps["memory"]["levels"]
    if settings.memory_clock_mode == "limit" and not any(
        item["level"] == settings.memory_clock_level for item in levels
    ):
        raise ValueError("VRAM周波数levelが実機の範囲外です")
    core_levels = caps["core"]["levels"]
    if settings.core_clock_mode == "limit" and not any(
        item["level"] == settings.core_clock_level for item in core_levels
    ):
        raise ValueError("GPUコア周波数levelが実機の範囲外です")
    return policy


async def apply_selection(policy: RuntimePolicy) -> None:
    """排他モードのruntime切替。サービス削除はせず、競合モデルだけ解放する。"""
    if policy.selected_runtime == "splash":
        from app.models_mgmt import splash

        if await asyncio.to_thread(splash.model) is None:
            raise ValueError("この機械で動く Splash がありません")
        return          # 別の常駐（Splash）が持つので、ほかのランタイムは触らない
    from app.models_mgmt import llama, strata, strata_gateway

    def _release_llama() -> None:
        instances = llama.list_instances()
        for item in instances:
            if item.get("loaded"):
                llama.stop_instance(str(item["alias"]))

    def _release_strata() -> None:
        for item in strata_gateway.list_instances():
            if item.get("loaded"):
                ok, reason = strata_gateway.stop_instance(str(item["alias"]))
                if not ok:
                    raise RuntimeError(reason or "Strataモデルを停止できませんでした")

    from app.models_mgmt import maya_s
    from app.models_mgmt.large_model_lifecycle import container_modules

    def _release_containers(keep: str = "") -> None:
        # Radiance / Sly-Radiance / MLX: one model holds the memory; free every other runtime's.
        for container, module in container_modules().items():
            if container == keep or not module.installed():
                continue
            for item in module.list_instances():
                if item.get("loaded"):
                    ok, reason = module.stop_instance(str(item["alias"]))
                    if not ok:
                        raise RuntimeError(reason or "モデルを停止できませんでした")

    if policy.selected_runtime in container_modules():
        module = container_modules()[policy.selected_runtime]
        if not module.installed():
            raise ValueError(f"{policy.selected_runtime}は未導入です。オプション機能から導入してください")
        if policy.coexistence == "exclusive":
            await asyncio.to_thread(_release_llama)
            await asyncio.to_thread(_release_strata)
            await asyncio.to_thread(_release_containers, policy.selected_runtime)
            if maya_s.installed():
                ok, reason = await asyncio.to_thread(maya_s.stop_instance)
                if not ok:
                    raise RuntimeError(reason)
        return  # Selection never starts a model; a request or 「ロード」 does.
    if policy.coexistence == "exclusive":
        await asyncio.to_thread(_release_containers)
    if policy.selected_runtime == "maya-s":
        if not maya_s.installed():
            raise ValueError("Maya-Sは未導入です")
        if policy.coexistence == "exclusive":
            await asyncio.to_thread(_release_llama)
            await asyncio.to_thread(_release_strata)
        return  # Selection never loads or downloads Maya weights.
    if policy.coexistence == "exclusive" and maya_s.installed():
        ok, reason = await asyncio.to_thread(maya_s.stop_instance)
        if not ok:
            raise RuntimeError(reason)

    if policy.selected_runtime == "strata":
        if not strata.installed():
            raise ValueError("Strataは未導入です。オプション機能から導入してください")
        if policy.coexistence == "exclusive":
            _release_llama()
        return

    if policy.selected_runtime == "llama.cpp":
        if policy.selected_backend not in llama.installed_backends():
            raise ValueError(f"llama.cpp / {policy.selected_backend} は未導入です")
        current = llama.get_config().get("backend")
        if current != policy.selected_backend:
            running = [str(item["alias"]) for item in llama.list_instances() if item.get("loaded")]
            for alias in running:
                llama.stop_instance(alias)
            llama.switch_backend(policy.selected_backend)
            for alias in running:
                ok, detail = llama.start_instance(alias)
                if not ok:
                    raise RuntimeError(detail or f"backend切替後の起動に失敗しました: {alias}")
        if policy.coexistence == "exclusive":
            await asyncio.to_thread(_release_strata)
    elif policy.coexistence == "exclusive":
        instances = llama.list_instances()
        _release_llama()
        if not instances and (await llama.health()).get("ok", False):
            llama.stop_instance()
        await asyncio.to_thread(_release_strata)


async def _wait_llama_health(alias: str, seconds: int = 90) -> bool:
    from app.models_mgmt import llama

    for _ in range(seconds):
        if (await llama.health(alias)).get("ok"):
            return True
        await asyncio.sleep(1)
    return False


async def prepare_deep_research_context(base_url: str, model: str) -> dict:
    """モデル個別のDeep Research CTXを適用し、復元に必要な状態を返す。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import llama

    result = {
        "enabled": False,
        "model": model,
        "requested_tokens": None,
        "applied": False,
        "runtime": "unknown",
        "request_context_tokens": None,
        "previous_tokens": None,
        "changed": False,
        "was_loaded": False,
        "reason": "",
    }
    parsed = urlsplit(base_url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        result["reason"] = "外部OpenAI互換runtimeはrequest単位CTX変更を保証できません"
        return result
    instance = llama.instance_for_port(parsed.port) if parsed.port else None
    if instance is None:
        result["reason"] = "管理対象runtimeではありません"
        return result
    result["runtime"] = "llama.cpp"
    alias = str(instance.get("alias") or "")
    current = int(instance.get("ctx_size") or 0)
    requested = int(instance.get("deep_research_ctx_size") or 0)
    result.update({"model": alias, "requested_tokens": requested or None,
                   "previous_tokens": current, "was_loaded": bool(instance.get("loaded"))})
    if requested <= 0:
        result["reason"] = "モデル個別設定なし（通常CTXを使用）"
        return result
    result["enabled"] = True
    if current == requested:
        result.update({"applied": True, "reason": "通常CTXと同じため再ロード不要"})
        return result

    try:
        llama.save_instance(alias, {"ctx_size": requested})
        ok, detail = await asyncio.to_thread(llama.start_instance, alias)
        if not ok:
            raise RuntimeError(detail or "llama.cppの再起動に失敗")
        if not await _wait_llama_health(alias):
            raise RuntimeError("要求CTXで再ロード後、health確認がtimeout")
        result.update({"applied": True, "changed": True,
                       "reason": "モデル個別Deep Research CTXでllama.cppを再ロード"})
        return result
    except Exception as exc:
        llama.save_instance(alias, {"ctx_size": current})
        if result["was_loaded"]:
            await asyncio.to_thread(llama.start_instance, alias)
        else:
            llama.stop_instance(alias)
        result["reason"] = f"適用失敗のため復元: {type(exc).__name__}"
        return result


async def restore_deep_research_context(state: dict) -> dict:
    """Deep ResearchでCTXを変更した場合だけ、実行前の通常モデル状態へ戻す。"""
    from app.models_mgmt import llama

    restored = {"restored": False, "restore_reason": "変更なし"}
    if not state.get("changed"):
        return restored
    try:
        if state.get("runtime") == "llama.cpp":
            alias = str(state.get("model") or "")
            previous = int(state.get("previous_tokens") or 0)
            llama.save_instance(alias, {"ctx_size": previous})
            if state.get("was_loaded"):
                ok, detail = await asyncio.to_thread(llama.start_instance, alias)
                if not ok:
                    raise RuntimeError(detail or "通常CTXへの再起動に失敗")
                if not await _wait_llama_health(alias):
                    raise RuntimeError("通常CTXへ再ロード後、health確認がtimeout")
            else:
                llama.stop_instance(alias)
            restored.update({"restored": True, "restore_reason": "通常モデルCTXへ復元"})
            return restored
    except Exception as exc:
        restored["restore_reason"] = f"復元失敗: {type(exc).__name__}"
    return restored
