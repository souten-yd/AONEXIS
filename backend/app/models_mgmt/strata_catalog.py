"""Strata 0.2.34 までの系列・量子化の目録（唯一の情報源）。

表示名・大きさ・メモリの目安・エンジン・思考・GPU の制限をここだけに持ち、
gateway・router・表示名・HF 検索・画面（API 経由）はここから読む。
出典: Strata 公式 README と docs/MODELS.md（0.2.22、2026-11-26 に確認）。0.2.25〜0.2.27 の Ling-3.2-Air・Qwen4-35B-A3B は
リリースノート（https://github.com/Niko1221/Strata/releases/tag/v0.2.26 ほか）と本番の Strata 本体（control 0.1.74.4）の目録の値
（2026-12-05 に読み取り専用で確認）。0.2.28・0.2.29 の GSQ-RCO（Qwen4-35B-A3B・ISTA-DASLab）は
README の v0.2.29 と docs/QWEN4_35B.md 14 節（2026-12-12 に確認）。
小さい unsloth 6 種は README の表に無いが、同梱の gguf_fingerprints.json に載るので
「大きさは未確認」（None）として含める。公式の目録に無い OrcaRouter は無検閲・手作業の
案内行として含め、登録には使えない（manual=True）。

2026-12-19 に 0.2.30〜0.2.34 へ合わせた（出典は上流の GitHub を読み取りだけで確認）:
- Qwen4-35B-A3B の Compact・Balanced は 0.2.30 で v3 のファイルになった（15.3GB・24.9GB。0.2.30 のリリースノート）。
  ダウンロード量は terminal/strata_control/qwen4_fit.py の BUILD_BYTES から出した。必要メモリは公式に v3 の値が無いので None。
- Qwen4 の GGUF の行を上流の表（terminal/strata_control/qwen4_family.py の GGUF_QUANTS）の全部にそろえた:
  Unsloth の UD-Q4_K_M・Q5_K_XL・Q6_K_XL・Q8_K_XL（0.2.27〜0.2.31）、ISTA-DASLab の K 量子（Q3_K_XXS・Q3_K・Q3_K_XL・Q4_K_S・0.2.32）、
  UkisAI の Swift の GSQ-RCO（0.2.31）、SC117 の無検閲 GSQ-RCO（0.2.31・白名単の外なので画面に出ない）。
  GSQ-RCO-Q2_K_XL は上流が Intel Arc だけの行なので載せない。
  ダウンロード量・必要メモリは同じ表のファイルの大きさから、既存の UD 行（UD-Q4_K_XL の 38.1GB・36.2GB）と同じ計算で出した:
  必要メモリ = 1 つ目のファイル + PLE の表、ダウンロード = それに画像の部品 0.90GB と（UD は）MTP の部品 0.97GB。
- Hy4-Flash の AngelSlim GGUF 2 種（0.2.25〜・NVIDIA だけ）を足した。
- Inkling-2-Mini の Unsloth の 9 種は 0.2.23 から「提供を終えた」行（入れてある物だけ動く）なので画面に出さない（legacy）。
- DeepSeek V4.1 Flash は Strata 0.2.13 までで、今は動かさない（docs/DEEPSEEK41.md）。retired にして出さない。
- Mistral は Strata の系列に無い（上流の converter に変換の部品があるだけ）。Maya の Mistral 5 Nano は maya_probe.py。

「載るか」は RAM + VRAM の合計とメモリの目安（RAM+VRAM）だけを比べる軽い判定。
合計が目安の 1.1 倍以上なら「fits」、目安以上なら「tight」、足りなければ「no」、
目安が不明なら「unknown」。実際の KV・セッション量は strata_memory の概算を使う。
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from pathlib import Path

GIB = 1024 ** 3
NVIDIA_VENDOR = "0x10de"

FITS = "fits"
TIGHT = "tight"
NO_FIT = "no"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Quantization:
    """1 つの `--model` の値。download_gib / memory_gib が None は「未確認」。"""

    id: str
    label: str
    download_gib: float | None
    memory_gib: float | None
    legacy: bool = False            # 上流が「提供を終えた」行。入れてある物は動くので登録の検査は通すが、画面に出さない
    nvidia_only: bool = False       # この量子化だけ NVIDIA の GPU が要る（系列の他の量子化は要らない）
    uncensored: bool = False        # この量子化だけ無検閲（系列は検閲あり）。作り手 maker が白名単の外なら出さない
    maker: str = ""


@dataclass(frozen=True)
class Family:
    """1 つの `--family` の値。"""

    id: str
    name: str                       # 画面に出す表示名
    short_name: str                 # 登録済みモデルの一覧など、短い名前が必要な所
    engine: str                     # "qwen" = strata-engine（Qwen 用引数が効く）/"other" = 別エンジン
    thinking: bool
    quantizations: tuple[Quantization, ...]
    note: str = ""
    requires_nvidia: bool = False
    uncensored: bool = False
    manual: bool = False            # 手作業の変換が要る。目録には出すが登録できない
    maker: str = ""                 # 無検閲の系列の作り手（HF の組織名）。白名単の外は画面に出さない
    retired: bool = False           # 上流が動かさなくなった系列。新しい登録は断り、画面に出さない


def _q(quant_id: str, download: float | None, memory: float | None, **flags) -> Quantization:
    return Quantization(quant_id, quant_id.upper(), download, memory, **flags)


# Qwen3.8-Flash-Next（GSQ-RCO）の量子化。Swift 1.5 はメモリの目安が同じ。
_QWEN = (
    _q("q2_0", 66.0, 37.6),
    _q("iq2_xs", 70.0, 39.2),
    _q("iq3_xxs", 76.0, 47.0),
    _q("iq3_s", None, 54.8),
)
_SWIFT = tuple(replace(item, download_gib=None) for item in _QWEN)
_UNSLOTH = (
    _q("ud-iq1_m", None, None), _q("ud-q2_0", None, None), _q("ud-iq2_xs", None, None),
    _q("ud-q2_k_xl", None, None), _q("ud-iq3_xxs", None, None), _q("ud-q3_k_xl", None, None),
    _q("ud-iq4_xs", 94.0, 72.0), _q("ud-q4_k_xl", 111.0, 88.0), _q("ud-q5_k_xl", 158.0, 108.0),
    _q("ud-q6_k_xl", 169.0, 118.0), _q("q8_0", 188.0, 136.0),
    _q("ud-iq4_xs-v31", 93.7, 61.4),       # Strata 0.2.23（Unsloth Dynamic v3.1 の新しいファイル）
)
# Inkling はファイルがそのまま GPU と RAM に載る（公式の表の「File size」）。メモリの目安はファイルの大きさにする。
# 0.2.23 から画面に出る（提供している）のは Strata の SQ-20・SQ-15・SQ-10・GSQ-RCO の IQ3_S・Unsloth の UD-Q4_K_XL だけ
# （terminal/strata_control/inkling_fit.py の ORDER）。ほかの Unsloth の 9 種は上流が「提供を終えた」行で、入れてある物だけ動く。
_INKLING = (
    _q("sq-20", 19.3, 19.3), _q("sq-15", 14.3, 14.3), _q("sq-10", 10.5, 10.5),
    _q("ud-q8_k_xl", 22.9, 22.9, legacy=True), _q("ud-q4_k_xl", 17.6, 17.6),
    _q("ud-q4_k_m", 16.6, 16.6, legacy=True),
    _q("ud-iq4_xs", 15.7, 15.7, legacy=True), _q("ud-q3_k_xl", 13.6, 13.6, legacy=True),
    _q("ud-iq3_xxs", 11.7, 11.7, legacy=True),
    _q("ud-q2_k_xl", 9.1, 9.1, legacy=True), _q("ud-iq2_xxs", 8.5, 8.5, legacy=True),
    _q("ud-iq1_m", 8.0, 8.0, legacy=True), _q("ud-iq1_s", 7.8, 7.8, legacy=True),
    _q("gsq-rco-iq3_s", 12.6, 11.4),       # Strata 0.2.23（ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF）
)

# Qwen4-35B-A3B（Strata 0.2.26〜・専用エンジン。0.2.32 からは AMD 以外は主のエンジン strata の 1 本）。
# 値の出し方（上流の terminal/strata_control/qwen4_fit.py・qwen4_family.py の確かめ済みの大きさから。2026-12-19）:
#   .strata の 3 段: ダウンロード = 本体 + PLE の Q4（11.52GB）+ MTP（0.375GB）。Compact・Balanced は 0.2.30 から v3
#   （15.26GB・24.87GB）。必要メモリは公式に v3 の値が無いので None（v2 は 27.5・38.7 だった）。Ultra は v2 のまま。
#   GGUF: 必要メモリ = 1 つ目のファイル + PLE の表、ダウンロード = それ + 画像の部品 0.90GB（+ UD は MTP の部品 0.97GB。
#   GSQ-RCO は MTP がファイルの中）。PLE の表は IQ4_NL 11.52GB・Q5_1 15.36GB・Q8_0 21.76GB（量子化ごとに違う）。
# GSQ-RCO-Q2_K_XL（ISTA・UkisAI）は上流が Intel Arc だけの行なので載せない。
# SC117 の無検閲版は Strata 本体の目録にある（0.2.31〜）が、SC117 は白名単の外なので画面に出ない（uncensored・maker）。
_SC117 = dict(uncensored=True, maker="SC117")
_QWEN4 = (
    Quantization("compact", "Compact", 27.2, None), Quantization("balanced", "Balanced", 36.8, None),
    Quantization("ultra", "Ultra", 40.0, 44.1),
    _q("ud-q4_k_xl", 38.1, 36.2), _q("ud-iq4_xs", 33.9, 32.0), _q("ud-iq3_xxs", 30.6, 28.7),
    _q("ud-q4_k_m", 37.1, 35.2), _q("ud-q5_k_xl", 45.1, 43.2), _q("ud-q6_k_xl", 54.1, 52.2),
    _q("ud-q8_k_xl", 64.2, 62.3),
    # ISTA-DASLab の GSQ-RCO（Strata 0.2.29〜でアプリの一覧に出る）。id は Inkling の gsq-rco-iq3_s と同じ綴り。
    _q("gsq-rco-iq2_s", 36.0, 35.1), _q("gsq-rco-iq3_xxs", 38.2, 37.3), _q("gsq-rco-iq3_s", 39.3, 38.4),
    # ISTA-DASLab の K 量子の 4 種（0.2.32〜・NVIDIA・AMD・Intel Arc・Mac）。
    _q("gsq-rco-q3_k_xxs", 37.1, 36.2), _q("gsq-rco-q3_k", 39.3, 38.4), _q("gsq-rco-q3_k_xl", 41.4, 40.5),
    _q("gsq-rco-q4_k_s", 43.6, 42.7),
    # UkisAI の Swift（思考が短い fine-tune）の GSQ-RCO（0.2.31〜・コミュニティの対応）。id は上流の綴り（Flash-Next の swift- と分ける）。
    _q("ukisai-gsq-rco-iq2_s", 36.0, 35.1), _q("ukisai-gsq-rco-iq3_xxs", 38.2, 37.3),
    _q("ukisai-gsq-rco-iq3_s", 39.3, 38.4),
    _q("gsq-rco-iq3_xxs-abliterated", 38.2, 37.3, **_SC117), _q("gsq-rco-iq2_s-abliterated", 36.0, 35.1, **_SC117),
)

_FAMILIES: tuple[Family, ...] = (
    Family("qwen", "Qwen3.8-Flash-Next（ISTA-DASLab GSQ-RCO・推奨）", "Qwen3.8-Flash-Next",
           "qwen", True, _QWEN),
    Family("coder", "Qwen3.8-Flash-Next Coder（コード向け）", "Qwen3.8-Flash-Next Coder",
           "qwen", True, (_q("iq1_m", None, 32.0),), "コード以外と英語以外の言語は弱い"),
    Family("swift", "Swift 1.5（思考が短い fine-tune）", "Swift 1.5",
           "qwen", True, _SWIFT),
    Family("unsloth", "Qwen3.8-Flash-Next（Unsloth）", "Qwen3.8-Flash-Next",
           "qwen", True, _UNSLOTH),
    Family("gyro", "Gyro（agentionai・小さいが遅い）", "Gyro",
           "qwen", True, (_q("gyro-s", 58.5, 27.6), _q("gyro-m", 92.0, 35.0)), "AMD は実験的"),
    Family("qwen36", "Qwen3.6-35B-A3B（Unsloth）", "Qwen3.6-35B-A3B",
           "other", True, (_q("ud-q4_k_xl", 22.9, 32.0), _q("ud-q6_k_xl", 32.6, 44.0),
                           _q("q8_0", 37.8, 52.0)), "ファイルで選ぶ別の経路。Qwen 用の引数は渡さない"),
    # Strata 0.2.23 で増えた系列（本体の目録・2026-11-28 調査。docs/research-model-catalog-20261128.md）。
    # Qwen3.6 と同じ別のエンジン（Strata の own_path_fit.py: OWN_PATH_FAMILIES['ornith']）。
    Family("ornith", "Ornith-1.5-35B-A3B", "Ornith-1.5-35B-A3B",
           "other", True, (_q("q4_k_m", 21.7, 21.2), _q("q5_k_m", 25.3, 24.6), _q("q6_k", 29.2, 28.2),
                           _q("q8_0", 37.8, 36.2))),
    Family("hy4-flash", "Tencent Hy4-Flash", "Tencent Hy4-Flash",
           "other", True, (_q("sq-64", 62.0 + 67.6, 64.0 + 8.0),
                           _q("sq-96", 89.6 + 67.6, 96.0),
                           _q("sq-128", 113.7 + 67.6, 128.0),
                           # AngelSlim の GGUF 2 種（0.2.25〜）。Strata の CUDA エンジンだけ＝NVIDIA の GPU が要る。
                           # ダウンロード = 2 つのファイル + 画像の部品 1.04GB（terminal/strata_control/hy4_gguf.py の FILES）、
                           # 必要メモリ = 同じファイルの ram_need_gb（128・96）。
                           _q("q4_k_m_mtp_q8_0", 165.9, 128.0, nvidia_only=True),
                           _q("q4_k_m_mtp_q8_0_prune25", 142.5, 96.0, nvidia_only=True)),
           "Engram の 67.6GB は SSD から読む。AngelSlim の GGUF 2 種は NVIDIA だけ（MTP つき・エキスパートは 1/4 を削った版が prune25）"),
    Family("inkling-2-mini", "Inkling 2 Mini（Thinking Machines）", "Inkling-2-Mini",
           "other", True, _INKLING,
           "0.2.22 で思考の段（none/minimal/low/medium/high/xhigh/max・0〜0.99）に対応。既定 low。"
           "渡し方は Qwen と同じ経路で、実機での効きは未確認"),
    # Strata 0.2.26 の Qwen4-35B-A3B（専用エンジン。Qwen3.8 用の引数は渡さない）。
    Family("qwen4-35b-a3b", "Qwen4-35B-A3B", "Qwen4-35B-A3B",
           "other", True, _QWEN4,
           ".strata は文脈 512K まで・Unsloth の GGUF は 1M まで。MTP の下書きとループは任意（0.2.27 で投機デコードを切れる）。"
           "Compact・Balanced は 0.2.30 から v3 のファイル（必要メモリは未確認）。GSQ-RCO の K 量子の 4 種は 0.2.32 から"),
    # Strata 0.2.25 の inclusionAI Ling-3.2-Air（専用エンジン strata-ling32・画像も読む・ビルドは 1 つ）。
    Family("ling-3.2-air", "inclusionAI Ling-3.2-Air", "Ling-3.2-Air",
           "other", True, (Quantization("sq-96", "SQ-96", 88.7, 86.5),),
           "既定の文脈 128K・MTP は自動。メモリの目安は VRAM と RAM の合計"),
    Family("deepseek41", "DeepSeek V4.1 Flash", "DeepSeek-V4.1-Flash",
           "other", True, (_q("ista-das-coder", None, None), _q("ist-das-2.00bpw", None, None)),
           "Strata 0.2.13 まで。今の Strata は動かさない（docs/DEEPSEEK41.md）。DeepSeek は Maya で動く",
           False, False, False, "", True),
    Family("nvfp4", "NVFP4（NVIDIA だけ）", "NVFP4",
           "qwen", True, (_q("nvfp4", None, None), _q("nvfp4-nvidia", None, None),
                          _q("nvfp4-qad", None, None)), "NVIDIA の GPU が要る", True),
    Family("orca", "OrcaRouter Qwen3.8-Flash-Next-Uncensored IQ3_XXS（85.2GB・RAM 約 50GiB）",
           "OrcaRouter Uncensored", "other", True, (_q("iq3_xxs", 85.2, 50.0),),
           "公式の目録に無い。docs/ORCA.md の手作業の変換が要る（M6 で自動化）",
           False, True, True, "OrcaRouter"),
)


def families() -> tuple[Family, ...]:
    """目録の全行（画面では案内だけの行も含む）。"""
    return _FAMILIES


def get(family_id: str) -> Family | None:
    return next((item for item in _FAMILIES if item.id == family_id), None)


def get_quant(family_id: str, model_id: str) -> Quantization | None:
    item = get(family_id)
    return next((q for q in item.quantizations if q.id == model_id), None) if item else None


def has_family(family_id: str) -> bool:
    return get(family_id) is not None


def quantizations(family_id: str) -> tuple[Quantization, ...]:
    item = get(family_id)
    return item.quantizations if item else ()


def quant_ids(family_id: str) -> frozenset[str]:
    return frozenset(item.id for item in quantizations(family_id))


def is_valid(family_id: str, model_id: str) -> bool:
    """登録できる系列・量子化の組か。手作業の行・上流が動かさなくなった系列・未知の id・
    白名単の外の作り手の無検閲の量子化は断る。legacy（提供を終えた）行は入れてある物のために通す。"""
    item = get(family_id)
    if not item or item.manual or item.retired:
        return False
    quant = next((q for q in item.quantizations if q.id == model_id), None)
    return quant is not None and not _quant_blocked_by_whitelist(quant)


def is_other_engine(family_id: str) -> bool:
    item = get(family_id)
    return bool(item) and item.engine == "other"


def has_thinking(family_id: str) -> bool:
    item = get(family_id)
    return bool(item) and item.thinking


def short_name(family_id: str) -> str:
    item = get(family_id)
    return item.short_name if item else family_id


def has_nvidia_gpu() -> bool:
    """安価に NVIDIA の有無を判定する。sysfs の vendor を優先し、無ければ nvidia-smi を見る。

    monitoring.gpu.detect_provider() は起動のたびに外部 CLI を呼んでログを残すので、目録の
    表示判定には使わない（AMD の sysfs vendor と同じ読み方をした既存コードに合わせる）。
    """
    for device in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
        try:
            if (device / "vendor").read_text(encoding="ascii").strip().lower() == NVIDIA_VENDOR:
                return True
        except OSError:
            continue
    return shutil.which("nvidia-smi") is not None


def _quant_blocked_by_whitelist(quant: Quantization) -> bool:
    if not quant.uncensored:
        return False
    from app.models_mgmt import uncensored_whitelist

    return not uncensored_whitelist.is_whitelisted(quant.maker)


def quant_visible(family_id: str, model_id: str, nvidia: bool | None = None) -> bool:
    """この量子化を画面の選択肢に出すか。提供を終えた行（legacy）・NVIDIA の要る行（NVIDIA が無い PC）・
    白名単の外の作り手の無検閲は出さない。系列の出す・出さない（visible）は別に見る。"""
    item = get(family_id)
    if item is None:
        return False
    quant = next((q for q in item.quantizations if q.id == model_id), None)
    if quant is None:
        return True                 # 目録が知らない行は止めない（登録できるかは is_valid が見る）
    if quant.legacy or _quant_blocked_by_whitelist(quant):
        return False
    if quant.nvidia_only and not (has_nvidia_gpu() if nvidia is None else nvidia):
        return False
    return True


def visible(family_id: str, nvidia: bool | None = None) -> bool:
    """この PC の画面に出すか。NVIDIA が要る行は NVIDIA が無ければ出さない。"""
    item = get(family_id)
    if item is None or item.retired:
        return False
    if item.requires_nvidia and not (has_nvidia_gpu() if nvidia is None else nvidia):
        return False
    if item.uncensored:
        from app.models_mgmt import uncensored_whitelist

        return uncensored_whitelist.is_whitelisted(item.maker)        # 白名単の外の無検閲は出さない
    return True


def fit(family_id: str, model_id: str, ram_gib: float, vram_gib: float = 0.0) -> str:
    """RAM + VRAM の合計とメモリの目安を比べた結果（FITS / TIGHT / NO_FIT / UNKNOWN）。"""
    wanted = next((q.memory_gib for q in quantizations(family_id) if q.id == model_id), None)
    if wanted is None or not ram_gib:
        return UNKNOWN          # 目安が無い・この PC の RAM を読めない（「載らない」と誤って出さない）
    capacity = float(ram_gib) + float(vram_gib)
    if capacity >= wanted * 1.1:
        return FITS
    if capacity >= wanted:
        return TIGHT
    return NO_FIT


def machine_gib() -> tuple[float | None, float | None]:
    """この PC の RAM 総量と最大 GPU の VRAM 総量（GiB）。取得不能は None。"""
    from app.models_mgmt import strata_memory

    hardware = strata_memory.hardware()
    ram = hardware.get("ram_total")
    gpu = hardware.get("gpu") or {}
    vram = gpu.get("total")
    return (round(ram / GIB, 1) if ram else None, round(vram / GIB, 1) if vram else None)


def api_payload() -> dict:
    """GET /api/v1/models/strata/catalog の本体。同期処理なので endpoint は def にする。"""
    ram, vram = machine_gib()
    nvidia = has_nvidia_gpu()
    rows = []
    for item in _FAMILIES:
        rows.append({
            "id": item.id, "name": item.name, "short_name": item.short_name,
            "engine": item.engine, "thinking": item.thinking,
            "visible": visible(item.id, nvidia), "manual": item.manual,
            "uncensored": item.uncensored, "note": item.note,
            # 出さない行（提供を終えた・NVIDIA の要る行・白名単の外の無検閲）は選択肢から外す
            "quantizations": [{
                "id": q.id, "label": q.label,
                "download_gib": q.download_gib, "memory_gib": q.memory_gib,
                "fit": fit(item.id, q.id, ram or 0.0, vram or 0.0),
                "uncensored": item.uncensored or q.uncensored, "manual": item.manual,
            } for q in item.quantizations if quant_visible(item.id, q.id, nvidia)],
        })
    return {"families": rows, "hardware": {"ram_total_gib": ram, "vram_total_gib": vram}}
