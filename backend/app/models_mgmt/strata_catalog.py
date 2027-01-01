"""Strata 0.2.48 までの系列・量子化の目録（唯一の情報源）。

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
- Mistral は Strata の系列に無い（上流の converter に変換の部品があるだけ）。Maya の Mistral 5 Nano は maya_probe.py。

2026-12-23 に 0.2.35〜0.2.40 へ合わせた（出典は上流の v0.2.40 の terminal/strata_control/*_family.py・*_fit.py・mac_fit.py と data/*-sources.json）:
- Muse Glimmer 1.5 30B（0.2.38〜）・Mistral 5 Nano（NemoChonk・0.2.35〜）・DeepSeek-V4.1-Flash-1214（0.2.39〜。公開の取得が直った 0.2.40 から出す）を足した。
  DeepSeek は 0.2.13 までの別のファイルの系列と id が同じなので、古い量子化の id は消した。
- Qwen4 に AtomicChat の無検閲 8 種（0.2.37〜・NVIDIA だけ）、GSQ-RCO-Q2_K_XL（NVIDIA・AMD・Intel Arc）、Abiray の無検閲（白名単の外）を足した。
2026-12-26 に Mistral 5 Nano（NemoChonk）を 0.2.44 へ合わせた: ISTA-DASLab の GSQ-RCO 5 種を足し、作り手の誤り（NVIDIA → Mistral AI）を直した。
無検閲の CHiPS（作り手が白名単の外）は載せない。

2027-01-01 に 0.2.45〜0.2.48 へ合わせた（出典は上流の v0.2.48 の qwen4_family.py・nemochonk_family.py・hy4_*.py とリリースノート。docs/research-mac-llm-runtimes.md）:
- Qwen4: Unsloth がファイルを差し替えた（v3.5）3 行の大きさを直し、UD-IQ2_XS・UD-Q2_K_XL を足した（新しいファイルを指すのは 0.2.46 から）。
  IQ2_S の 3 行は Mac でも動くようになった。0.2.45・0.2.46 は Mac の Qwen4 に不具合があるので、Mac では 0.2.48 を求める（metal_since）。
- Mistral 5 Nano: Mac は macOS 26 から。GSQ-RCO の 5 種も Mac で動く（上流のリリースノート）。
- Hy4-Flash: 4.1 の GGUF 11 種を足した。4.0 の 5 種は上流が「手元にある物だけ」にしたので画面に出さない（legacy）。

- `metal_gb` は、Mac（GPU と RAM が同じ）で GPU に置く量。None は上流の Metal のエンジンが読まない量子化で、Mac では出さない。

GPU と RAM が別の PC の「載るか」は RAM + VRAM の合計とメモリの目安（RAM+VRAM）だけを比べる軽い判定。
合計が目安の 1.1 倍以上なら「fits」、目安以上なら「tight」、足りなければ「no」、
目安が不明なら「unknown」。GPU と RAM が同じ Mac では足さず、metal_gb と GPU が使える量を比べる（_unified_fit）。実際の KV・セッション量は strata_memory の概算を使う。
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from app.platforms import host

GIB = 1024 ** 3
NVIDIA_VENDOR = "0x10de"
AMD_VENDOR = "0x1002"

FITS = "fits"
TIGHT = "tight"
SLOWER = "slower"               # 載りきらない分を SSD から読んで動く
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
    metal_gb: float | None = None   # Mac の GPU に置く量（重み + 下書き + 画像の部品か、128K の文脈の KV）。None = Mac では動かない
    since: tuple[str, str] | None = None    # 系列より後の版で増えた量子化（Strata 本体の版, 公開の版）
    metal_since: tuple[str, str] | None = None    # Mac だけ、もっと新しい版が要るとき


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
    since: tuple[str, str] | None = None    # この系列が動く最初の版（Strata 本体 control の版, 公開の版）
    streams: bool = False           # Mac で GPU に載りきらない分を SSD から読んで動く
    metal_macos: int = 0            # Mac で要る macOS の版（0 = Strata 自体の条件だけ）
    deepest: str = "high"           # 思考の深さ xhigh を Strata の共有設定（/settings）へ渡すときの語
    kv: tuple[str, ...] = ("int8", "k8v4", "q4_0", "fp16")            # 選べる KV の形式（先頭が既定）
    drafting: tuple[str, ...] = ("auto", "mtp", "dflash2", "off")     # 選べる投機デコード
    picture_gb: float | None = None                                   # 画像の部品の大きさ（取得にもメモリの目安にも入っている分）


def _q(quant_id: str, download: float | None, memory: float | None, **flags) -> Quantization:
    return Quantization(quant_id, quant_id.upper(), download, memory, **flags)


# Qwen3.8-Flash-Next（GSQ-RCO）の量子化。Swift 1.5 はメモリの目安が同じ。
_QWEN = (
    _q("q2_0", 66.4, 35, metal_gb=50.5),
    _q("iq2_xs", 68, 36.5),
    _q("iq3_xxs", 75.8, 43.9, metal_gb=59.9),
    _q("iq3_s", 83.6, 51.3, metal_gb=67.7),
)
_SWIFT = tuple(replace(item, download_gib=None, metal_gb=None) for item in _QWEN)      # 上流は Swift を Mac に出していない
_UNSLOTH = (
    _q("ud-iq1_m", 68, 35.8, metal_gb=52.1), _q("ud-q2_0", 70.5, 38.4, metal_gb=54.6), _q("ud-iq2_xs", 75.8, 43.3, metal_gb=59.9),
    _q("ud-q2_k_xl", 79.6, 47, metal_gb=63.7), _q("ud-iq3_xxs", 83.6, 51.3, metal_gb=67.7), _q("ud-q3_k_xl", 89.5, 57.2, metal_gb=73.6),
    _q("ud-iq4_xs", 93.7, 60.5), _q("ud-q4_k_xl", 111.3, 78, metal_gb=95.5), _q("ud-q5_k_xl", 158.3, 99.4, metal_gb=116.8),
    _q("ud-q6_k_xl", 169.2, 110.2, metal_gb=127.7), _q("q8_0", 188.2, 129.3),
    _q("ud-iq4_xs-v31", 93.7, 61.4, metal_gb=77.8),       # Strata 0.2.23（Unsloth Dynamic v3.1 の新しいファイル）
)
# Inkling はファイルがそのまま GPU と RAM に載る（公式の表の「File size」）。メモリの目安はファイルの大きさにする。
# 0.2.23 から画面に出る（提供している）のは Strata の SQ-20・SQ-15・SQ-10・GSQ-RCO の IQ3_S・Unsloth の UD-Q4_K_XL だけ
# （terminal/strata_control/inkling_fit.py の ORDER）。ほかの Unsloth の 9 種は上流が「提供を終えた」行で、入れてある物だけ動く。
_INKLING = (
    _q("sq-20", 20.6, 19.37, metal_gb=25.1), _q("sq-15", 15.5, 14.35, metal_gb=20.1), _q("sq-10", 11.7, 10.47, metal_gb=16.2),
    _q("ud-q8_k_xl", 24.1, 22.87, legacy=True), _q("ud-q4_k_xl", 18.8, 17.63, metal_gb=24.6),
    _q("ud-q4_k_m", 16.6, 16.6, legacy=True),
    _q("ud-iq4_xs", 15.7, 15.7, legacy=True), _q("ud-q3_k_xl", 13.6, 13.6, legacy=True),
    _q("ud-iq3_xxs", 11.7, 11.7, legacy=True),
    _q("ud-q2_k_xl", 9.1, 9.1, legacy=True), _q("ud-iq2_xxs", 8.5, 8.5, legacy=True),
    _q("ud-iq1_m", 8.0, 8.0, legacy=True), _q("ud-iq1_s", 7.8, 7.8, legacy=True),
    _q("gsq-rco-iq3_s", 12.6, 11.43, metal_gb=21.6),       # Strata 0.2.23（ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF）
)

# Qwen4-35B-A3B（Strata 0.2.26〜・専用エンジン。0.2.32 からは AMD 以外は主のエンジン strata の 1 本）。
# 値の出し方（上流の terminal/strata_control/qwen4_fit.py・qwen4_family.py の確かめ済みの大きさから。2026-12-19）:
#   .strata の 3 段: ダウンロード = 本体 + PLE の Q4（11.52GB）+ MTP（0.375GB）。Compact・Balanced は 0.2.30 から v3
#   （15.26GB・24.87GB）。必要メモリは 2026-12-19 に本番の Strata 本体（control 0.1.84）の目録の値（31.3・40.9）へ更新。Ultra は v2 のまま。
#   GGUF: 必要メモリ = 1 つ目のファイル + PLE の表、ダウンロード = それ + 画像の部品 0.90GB（+ UD は MTP の部品 0.97GB。
#   GSQ-RCO は MTP がファイルの中）。PLE の表は IQ4_NL 11.52GB・Q5_1 15.36GB・Q8_0 21.76GB（量子化ごとに違う）。
# GSQ-RCO-Q2_K_XL は ISTA の物だけ（0.2.37 から NVIDIA・AMD でも動く）。UkisAI の同じ量子化は Intel Arc だけなので載せない。
# 無検閲（uncensored・maker）は作り手が白名単にあるときだけ出る。AtomicChat は 0.2.37 から（上流の CUDA のエンジンだけが読む）。
# Mac の metal_gb は 128K の文脈・int8 の KV で GPU に置く量（qwen4_fit.py）。PLE の表は SSD から読むので入らない。
_V46 = ("0.1.98", "v0.2.46")
_MAC48 = dict(metal_gb=17.2, metal_since=("0.1.100", "v0.2.48"))
_SC117 = dict(uncensored=True, maker="SC117")
_ATOMIC = dict(uncensored=True, maker="AtomicChat", nvidia_only=True, since=("0.1.89", "v0.2.37"))
_QWEN4 = (
    Quantization("compact", "Compact", 27.2, 31.3, metal_gb=19.7), Quantization("balanced", "Balanced", 36.8, 40.9, metal_gb=29.3),
    Quantization("ultra", "Ultra", 40.0, 44.1, metal_gb=34.6),
    _q("ud-q4_k_xl", 38.5, 36.6, metal_gb=29.3), _q("ud-iq4_xs", 33.9, 32.0, metal_gb=24.7), _q("ud-iq3_xxs", 30.7, 28.8, metal_gb=21.5),
    _q("ud-q2_k_xl", 29.6, 27.7, metal_gb=20.4, since=_V46), _q("ud-iq2_xs", 26.4, 24.5, metal_gb=17.2, since=_V46),
    _q("ud-q4_k_m", 37.1, 35.2, metal_gb=27.9), _q("ud-q5_k_xl", 45.1, 43.2, metal_gb=32.0), _q("ud-q6_k_xl", 54.1, 52.2, metal_gb=34.6),
    _q("ud-q8_k_xl", 65.3, 63.4, metal_gb=45.8),
    # ISTA-DASLab の GSQ-RCO（Strata 0.2.29〜でアプリの一覧に出る）。id は Inkling の gsq-rco-iq3_s と同じ綴り。
    _q("gsq-rco-iq2_s", 36, 35.1, **_MAC48), _q("gsq-rco-iq3_xxs", 38.2, 37.3, metal_gb=19.4), _q("gsq-rco-iq3_s", 39.3, 38.4, metal_gb=20.4),
    # ISTA-DASLab の K 量子の 4 種（0.2.32〜・NVIDIA・AMD・Intel Arc・Mac）。
    _q("gsq-rco-q3_k_xxs", 37.1, 36.2, metal_gb=18.3), _q("gsq-rco-q3_k", 39.3, 38.4, metal_gb=20.4), _q("gsq-rco-q3_k_xl", 41.4, 40.5, metal_gb=22.6),
    _q("gsq-rco-q4_k_s", 43.6, 42.7, metal_gb=24.8),
    # UkisAI の Swift（思考が短い fine-tune）の GSQ-RCO（0.2.31〜・コミュニティの対応）。id は上流の綴り（Flash-Next の swift- と分ける）。
    _q("ukisai-gsq-rco-iq2_s", 36, 35.1, **_MAC48), _q("ukisai-gsq-rco-iq3_xxs", 38.2, 37.3, metal_gb=19.4),
    _q("ukisai-gsq-rco-iq3_s", 39.3, 38.4, metal_gb=20.4),
    _q("gsq-rco-iq3_xxs-abliterated", 38.2, 37.3, metal_gb=19.4, **_SC117), _q("gsq-rco-iq2_s-abliterated", 36, 35.1, **_SC117, **_MAC48),
    _q("gsq-rco-q2_k_xl", 37.1, 36.2, since=("0.1.89", "v0.2.37")),
    _q("ad-uncensored-iq2_xxs", 24.0, 23.1, **_ATOMIC), _q("ad-uncensored-iq2_xs", 25.1, 24.2, **_ATOMIC),
    _q("ad-uncensored-iq3_s", 32.0, 31.1, **_ATOMIC), _q("ad-uncensored-iq4_xs", 38.9, 38.0, **_ATOMIC),
    _q("ad-uncensored-q4_k_m", 40.8, 39.9, **_ATOMIC), _q("ad-uncensored-q5_k_m", 44.6, 43.7, **_ATOMIC),
    _q("ad-uncensored-q6_k", 55.0, 54.1, **_ATOMIC), _q("ad-uncensored-q8_0", 60.9, 60.0, **_ATOMIC),
    _q("gsq-rco-q4_k_s-abliterated", 43.7, 42.8, uncensored=True, maker="Abiray", since=("0.1.89", "v0.2.37")),
)


def _glimmer(quant_id: str, file_gb: float) -> Quantization:
    """Muse は 1 つの GGUF がそのまま載る。取得と Mac の置く量 = 本体 + 画像の部品 2.06GB + 下書き（DFlash-2）1.65GB。"""
    return _q(quant_id, round(file_gb + 3.7, 1), file_gb, metal_gb=round(file_gb + 3.7, 1))


# Muse Glimmer 1.5 30B（MoE ではない 30B。専用エンジン strata-glimmer）。大きさは glimmer_family.py の FILE_BYTES。
_GLIMMER = (
    _glimmer("gsq-rco-iq3_s", 13.4), _glimmer("gsq-rco-iq3_xxs", 12.6), _glimmer("gsq-rco-iq2_s", 11.8), _glimmer("gsq-rco-iq2_xs", 11.0),
    _glimmer("ud-q4_k_xl", 15.7), _glimmer("ud-iq4_xs", 15.7), _glimmer("int4-q4_k", 15.7), _glimmer("nvfp4", 16.4),
    _glimmer("ud-q5_k_xl", 21.8), _glimmer("ud-q6_k_xl", 26.2), _glimmer("q8_0", 29.6), _glimmer("bf16", 55.7),
)


def _nemo_gsq(bits: str, file_gb: float) -> Quantization:
    """ISTA-DASLab の GSQ-RCO（GGUF・0.2.44〜）。取得 = 本体 + 画像の部品 1.74GB + 下書き（DMTP5）1.08GB。
    Mac の置く量は .strata の 2 種と同じ数え方（本体 + 1.8GB）の推定。上流の実測は M5 Max の IQ2_XXS・IQ2_S だけ。"""
    return _q(f"gsq-rco-{bits}", round(file_gb + 2.8, 1), file_gb, metal_gb=round(file_gb + 1.8, 1), since=("0.1.96", "v0.2.44"),
              metal_since=("0.1.99", "v0.2.47"))


# Mistral 5 Nano（NemoChonk-Nano-95B-A7B・専用エンジン）。大きさは nemochonk_family.py の FILES・GSQRCO_FILES。
# 元のモデルと比べた質は、上流の表で IQ3_S 99.9%・IQ3_XXS 99.8%・IQ2_S 98.7%・IQ2_XS 95.0%・IQ2_XXS 95.8%。
_NEMOCHONK = (
    _nemo_gsq("iq3_s", 40.0), _nemo_gsq("iq3_xxs", 37.0), _nemo_gsq("iq2_s", 34.1), _nemo_gsq("iq2_xs", 31.1), _nemo_gsq("iq2_xxs", 28.1),
    Quantization("ultra", "Ultra", 53.6, 50.7, metal_gb=52.5), Quantization("compact", "Compact", 41.0, 38.2, metal_gb=40.0),
)

# Tencent Hy4.1-Flash の GGUF（0.2.44〜0.2.45〜。NVIDIA・AMD・Mac）。取得には Engram の表も入る。必要メモリは上流の表の RAM の段。
# 4.0 の 5 種は、上流が「手元にある物だけ動く」にした（新しくは取れない）。
_HY4 = (
    Quantization("gsq-rco-iq2_xxs", "GSQ-RCO-IQ2_XXS（ISTA-DASLab）", 172.8, 48, metal_gb=48.2, since=("0.1.97", "v0.2.45")),
    Quantization("gsq-rco-iq2_s", "GSQ-RCO-IQ2_S（ISTA-DASLab）", 182.5, 64, metal_gb=57.9, since=("0.1.97", "v0.2.45")),
    Quantization("gsq-rco-q2_k_xl", "GSQ-RCO-Q2_K_XL（ISTA-DASLab）", 187.3, 64, metal_gb=62.7, since=("0.1.97", "v0.2.45")),
    Quantization("gsq-rco-q3_k_s", "GSQ-RCO-Q3_K_S（ISTA-DASLab）", 197.1, 80, metal_gb=72.5, since=("0.1.97", "v0.2.45")),
    Quantization("iq2_ch", "IQ2_CH（AngelSlim）", 127.8, 64, metal_gb=66.5, since=("0.1.96", "v0.2.44")),
    Quantization("iq2_ah", "IQ2_AH（AngelSlim）", 136.7, 80, metal_gb=75.4, since=("0.1.96", "v0.2.44")),
    Quantization("q4_k_m", "Q4_K_M（AngelSlim）", 170.0, 128, metal_gb=108.8, since=("0.1.96", "v0.2.44")),
    Quantization("iq2_m", "IQ2_M（Xylolabs）", 93.6, 64, metal_gb=60.1, since=("0.1.97", "v0.2.45")),
    Quantization("iq3_xxs", "IQ3_XXS（Xylolabs）", 102.2, 64, metal_gb=68.7, since=("0.1.97", "v0.2.45")),
    Quantization("iq3_s", "IQ3_S（Xylolabs）", 109.6, 64, metal_gb=76.0, since=("0.1.97", "v0.2.45")),
    Quantization("iq4_xs", "IQ4_XS（Xylolabs）", 124.3, 96, metal_gb=90.7, since=("0.1.97", "v0.2.45")),
    _q("sq-64", 130.5, 61.84, legacy=True, metal_gb=67.3), _q("sq-96", 158.1, 89.43, legacy=True, metal_gb=94.9),
    _q("sq-128", 182.2, 113.06, legacy=True, metal_gb=118.5),
    _q("q4_k_m_mtp_q8_0", 165.9, 128.0, legacy=True, nvidia_only=True), _q("q4_k_m_mtp_q8_0_prune25", 142.5, 96.0, legacy=True, nvidia_only=True),
)

_FAMILIES: tuple[Family, ...] = (
    Family("qwen", "Qwen3.8-Flash-Next（ISTA-DASLab GSQ-RCO・推奨）", "Qwen3.8-Flash-Next",
           "qwen", True, _QWEN),
    Family("coder", "Qwen3.8-Flash-Next Coder（コード向け）", "Qwen3.8-Flash-Next Coder",
           "qwen", True, (_q("iq1_m", 58.4, 24.4),), "コード以外と英語以外の言語は弱い"),
    Family("swift", "Swift 1.5（思考が短い fine-tune）", "Swift 1.5",
           "qwen", True, _SWIFT),
    Family("unsloth", "Qwen3.8-Flash-Next（Unsloth）", "Qwen3.8-Flash-Next",
           "qwen", True, _UNSLOTH),
    Family("gyro", "Gyro（agentionai・小さいが遅い）", "Gyro",
           "qwen", True, (_q("gyro-s", 58.5, 27.6, metal_gb=42.6), _q("gyro-m", 92, 35, metal_gb=76.1)), "AMD は実験的"),
    Family("qwen36", "Qwen3.6-35B-A3B（Unsloth）", "Qwen3.6-35B-A3B",
           "other", True, (_q("ud-q4_k_xl", 22.9, 22.3), _q("ud-q6_k_xl", 32.6, 31.3),
                           _q("q8_0", 37.8, 36.2)), "ファイルで選ぶ別の経路。Qwen 用の引数は渡さない"),
    # Strata 0.2.23 で増えた系列（本体の目録・2026-11-28 調査。docs/research-model-catalog-20261128.md）。
    # Qwen3.6 と同じ別のエンジン（Strata の own_path_fit.py: OWN_PATH_FAMILIES['ornith']）。
    Family("ornith", "Ornith-1.5-35B-A3B", "Ornith-1.5-35B-A3B",
           "other", True, (_q("q4_k_m", 21.7, 21.2), _q("q5_k_m", 25.3, 24.6), _q("q6_k", 29.2, 28.2),
                           _q("q8_0", 37.8, 36.2))),
    Family("hy4-flash", "Tencent Hy4.1-Flash", "Tencent Hy4.1-Flash", "other", True, _HY4,
           "n-gram の表（Engram・35〜127GB）は SSD から読む。Mac の要る量は粗い推定"),
    Family("inkling-2-mini", "Inkling 2 Mini（Thinking Machines）", "Inkling-2-Mini",
           "other", True, _INKLING,
           "0.2.22 で思考の段（none/minimal/low/medium/high/xhigh/max・0〜0.99）に対応。既定 low。"
           "渡し方は Qwen と同じ経路で、実機での効きは未確認", drafting=("auto", "off")),
    # Strata 0.2.26 の Qwen4-35B-A3B（専用エンジン。Qwen3.8 用の引数は渡さない）。思考の xhigh は high より深い（0.2.34 で確認）。
    Family("qwen4-35b-a3b", "Qwen4-35B-A3B", "Qwen4-35B-A3B",
           "other", True, _QWEN4,
           ".strata は文脈 512K まで・Unsloth の GGUF は 1M まで。MTP の下書きとループは任意（0.2.27 で投機デコードを切れる）。"
           "Compact・Balanced は 0.2.30 から v3 のファイル。GSQ-RCO の K 量子の 4 種は 0.2.32 から",
           streams=True, deepest="xhigh"),
    Family("glimmer", "Muse Glimmer 1.5 30B（Meta）", "Muse Glimmer 1.5",
           "other", True, _GLIMMER,
           "思考は切れない（「使わない」は low になる）。文脈は 1M まで。画像の部品と下書き（DFlash-2）も一緒に取得する",
           since=("0.1.90", "v0.2.38"), deepest="xhigh", kv=("auto", "q4_0", "fp16"), drafting=("auto", "dflash2", "off"), picture_gb=2.1),
    # ダウンロードは本体 + 画像の部品 + 下書き（nemochonk_family.py）。Mac は macOS 26 から（0.2.47〜）。
    Family("nemochonk", "Mistral 5 Nano（Mistral AI NemoChonk-Nano-95B-A7B・Preview）", "Mistral 5 Nano",
           "other", True, _NEMOCHONK,
           "推奨は GSQ-RCO の IQ3_S。思考は low・high・max の 3 段（medium は high になる）。同時に答えるのは 1 件。文脈は 1M まで",
           since=("0.1.85", "v0.2.35"), metal_macos=26, deepest="max", kv=("auto", "q4_0"), drafting=("auto", "mtp", "off")),
    Family("nemochonk-flash", "Mistral 5 Flash（Mistral AI NemoChonk-Flash-422B-A24B・Preview）",
           "Mistral 5 Flash", "other", False,
           (Quantization("iq2_xxs", "IQ2_XXS（Xylolabs）", 120.3, 112.1, maker="Xylolabs"),
            Quantization("iq2_xs", "IQ2_XS（Xylolabs）", 138.2, 128.8, maker="Xylolabs"),
            Quantization("mxfp4", "MXFP4 / FP8（Mistral 公式）", 258.3, None, maker="mistralai")),
           "Linux・AMD ROCm 開発環境用。初回に専用エンジンをビルドし、既定のライブラリへ取得します。"
           "画像は「GPUで処理」を選ぶと初回ロード時に ggml-org の画像用ファイル（約1.86GB）を取得します。同時に 1 件。GGUF は AVX2・F16C・FMA 必須。メモリに収まらない分は SSD から読みます。"
           "先読みの自動設定は IQ2_XXS でのみ n-gram を使います。",
           kv=("int8", "q4_0"), drafting=("auto", "off")),
    # Strata 0.2.25 の inclusionAI Ling-3.2-Air（専用エンジン strata-ling32・画像も読む・ビルドは 1 つ）。
    Family("ling-3.2-air", "inclusionAI Ling-3.2-Air", "Ling-3.2-Air",
           "other", True, (Quantization("sq-96", "SQ-96", 88.7, 86.5, metal_gb=98.1),),
           "既定の文脈 128K・MTP は自動。メモリの目安は VRAM と RAM の合計"),
    # dsv41_family.py・dsv41_fit.py。ダウンロードに Engram 110.6GB（SSD から読む）と DSpark 8.5GB・画像の部品 0.5GB を含む。
    Family("deepseek41", "DeepSeek-V4.1-Flash-1214", "DeepSeek-V4.1-Flash-1214",
           "other", True, (_q("gsq-rco-iq1_s", 223.5, 103.8, metal_gb=112.8), _q("gsq-rco-iq1_m", 240.7, 121.0, metal_gb=130.1),
                           _q("gsq-rco-iq2_xxs", 258.4, 138.8, metal_gb=147.8)),
           "VRAM が 12GB 以上（GPU と RAM が同じ機械は 64GB 以上）要る。Engram の 110.6GB は SSD から読む",
           since=("0.1.92", "v0.2.40")),
    Family("nvfp4", "NVFP4（NVIDIA だけ）", "NVFP4",
           "qwen", True, (_q("nvfp4", None, None), _q("nvfp4-nvidia", None, None),
                          _q("nvfp4-qad", None, None)), "NVIDIA の GPU が要る", requires_nvidia=True),
    Family("orca", "OrcaRouter Qwen3.8-Flash-Next-Uncensored IQ3_XXS（85.2GB・RAM 約 50GiB）",
           "OrcaRouter Uncensored", "other", True, (_q("iq3_xxs", 85.2, 50.0),),
           "公式の目録に無い。docs/ORCA.md の手作業の変換が要る（M6 で自動化）",
           uncensored=True, manual=True, maker="OrcaRouter"),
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
    """登録できる系列・量子化の組か。手作業の行・未知の id・
    白名単の外の作り手の無検閲の量子化は断る。legacy（提供を終えた）行は入れてある物のために通す。"""
    item = get(family_id)
    if not item or item.manual:
        return False
    quant = next((q for q in item.quantizations if q.id == model_id), None)
    return quant is not None and not _quant_blocked_by_whitelist(quant)


def needs_update(family_id: str, model_id: str = "") -> str:
    """入っている Strata がこの系列・量子化より古いとき、要る公開の版（例 v0.2.38）。足りている・未導入（入れれば新しい）なら空。"""
    from app.models_mgmt import strata_live

    item, quant = get(family_id), get_quant(family_id, model_id)
    since = (host.unified_memory and quant and quant.metal_since) or (quant and quant.since) or (item and item.since)
    have = strata_live.control_version()
    if not since or not have:
        return ""
    return since[1] if have < tuple(int(part) for part in since[0].split(".")) else ""


def _on_this_gpu(item: Family, quant: Quantization) -> bool:
    """GPU と RAM が同じ Mac で動く量子化か。GPU が別の PC では見ない（従来どおり）。"""
    return not host.unified_memory or (quant.metal_gb is not None and host.os_major() >= item.metal_macos)


def unusable(family_id: str, model_id: str) -> str:
    """登録しても動かない理由（この Mac の GPU・Strata の版）。動くなら空。"""
    item, quant = get(family_id), get_quant(family_id, model_id)
    if item is None or quant is None:
        return ""
    if not _on_this_gpu(item, quant):
        if quant.metal_gb is not None:
            return f"macOS {item.metal_macos} 以降が要ります"
        return "この量子化は Mac の GPU では動きません"
    if family_id == "nemochonk-flash" and AMD_VENDOR not in gpu_vendors():
        return "Mistral 5 Flash には Linux と AMD GPU（ROCm）が必要です"
    tag = needs_update(family_id, model_id)
    return f"Strata を {tag} 以降へ更新すると使えます" if tag else ""


def is_other_engine(family_id: str) -> bool:
    item = get(family_id)
    return bool(item) and item.engine == "other"


def has_thinking(family_id: str) -> bool:
    item = get(family_id)
    return bool(item) and item.thinking


def short_name(family_id: str) -> str:
    item = get(family_id)
    return item.short_name if item else family_id


def gpu_vendors() -> set[str]:
    """この PC の GPU の作り手（sysfs の PCI の番号）。読めない OS・箱の中では空。"""
    found = set()
    for device in Path("/sys/class/drm").glob("card[0-9]*/device"):
        try:
            found.add((device / "vendor").read_text(encoding="ascii").strip().lower())
        except OSError:
            continue
    return found


def has_nvidia_gpu() -> bool:
    """安価に NVIDIA の有無を判定する。sysfs の vendor を優先し、無ければ nvidia-smi を見る。

    monitoring.gpu.detect_provider() は起動のたびに外部 CLI を呼んでログを残すので、目録の
    表示判定には使わない（AMD の sysfs vendor と同じ読み方をした既存コードに合わせる）。
    """
    return NVIDIA_VENDOR in gpu_vendors() or shutil.which("nvidia-smi") is not None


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
    # Mac では動く物・載る物だけを出す（載らない大きさを並べても選べない）
    return not host.unified_memory or (_on_this_gpu(item, quant) and _unified_fit(item, quant) != NO_FIT)


def visible(family_id: str, nvidia: bool | None = None) -> bool:
    """この PC の画面に出すか。NVIDIA が要る行は NVIDIA が無ければ出さない。"""
    item = get(family_id)
    if item is None:
        return False
    if item.requires_nvidia and not (has_nvidia_gpu() if nvidia is None else nvidia):
        return False
    if item.uncensored:
        from app.models_mgmt import uncensored_whitelist

        return uncensored_whitelist.is_whitelisted(item.maker)        # 白名単の外の無検閲は出さない
    return any(quant_visible(family_id, q.id, nvidia) for q in item.quantizations)


def _unified_fit(item: Family, quant: Quantization) -> str:
    """GPU と RAM が同じ Mac での判定。ほかのアプリも同じメモリを使うので、GPU が無理なく使える量までを FITS、
    上流の Metal のエンジンが使う上限（mac_fit.py の gpu_budget_gb）までを TIGHT にする。"""
    memory, comfortable = host.memory(), host.gpu_memory_limit()
    if quant.metal_gb is None or memory is None or comfortable is None:
        return UNKNOWN
    total = memory.total / 1e9
    leave = max(7.0, total * (0.3 if memory.total >= 64 * GIB else 0.15))
    if quant.metal_gb <= comfortable / 1e9:
        return FITS
    if quant.metal_gb <= min(total * 0.75, total - leave):
        return TIGHT
    return SLOWER if item.streams and quant.metal_gb <= total else NO_FIT


def memory_need(family_id: str, model_id: str, *, vision: bool = True) -> float | None:
    """この PC で要るメモリの目安（GB）。Mac は GPU に置く量で、画像の部品も入っている（使わないなら引く）。"""
    item, quant = get(family_id), get_quant(family_id, model_id)
    if item is None or quant is None:
        return None
    if not host.unified_memory:
        return quant.memory_gib
    spared = 0 if vision or quant.metal_gb is None else item.picture_gb or 0
    return round(quant.metal_gb - spared, 1) if spared else quant.metal_gb


def fit(family_id: str, model_id: str, ram_gib: float, vram_gib: float = 0.0) -> str:
    """RAM + VRAM の合計とメモリの目安を比べた結果（FITS / TIGHT / SLOWER / NO_FIT / UNKNOWN）。"""
    item, quant = get(family_id), get_quant(family_id, model_id)
    if item and quant and host.unified_memory:
        return _unified_fit(item, quant)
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


def picture_note(item: Family) -> str:
    """画像の読み取りの欄に出す、部品の取得の断り（登録の画面はどれもこの文を使う）。"""
    if item.id == "nemochonk-flash":
        return item.note
    if not item.picture_gb:
        return ""
    size = f"約 {item.picture_gb}GB"
    # GPU と RAM が別の PC のメモリの目安（memory_gib）は本体だけ。Mac の目安（metal_gb）には部品も入っている
    return (f"画像を読むための部品（{size}）を、最初のロードで一緒に取得します。" + (
        f"「使わない」にすると、取得もメモリも{size} 減ります" if host.unified_memory else
        "「使わない」にすると取得しません。メモリの目安に、この部品の分は入っていません"))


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
            "uncensored": item.uncensored, "note": item.note, "kv": item.kv, "drafting": item.drafting,
            "picture_note": picture_note(item),
            # 出さない行（提供を終えた・NVIDIA の要る行・白名単の外の無検閲）は選択肢から外す
            "quantizations": [{
                "id": q.id, "label": q.label,
                "download_gib": q.download_gib, "memory_gib": memory_need(item.id, q.id),
                "fit": fit(item.id, q.id, ram or 0.0, vram or 0.0),
                "uncensored": item.uncensored or q.uncensored, "manual": item.manual, "reason": unusable(item.id, q.id),
            } for q in item.quantizations if quant_visible(item.id, q.id, nvidia)],
        })
    return {"families": rows, "hardware": {"ram_total_gib": ram, "vram_total_gib": vram}}
