"""全ランタイム共通のモデル目録（Models の「モデル登録」の目録）の唯一の情報源。

2026-11-28 利用者「目録はまず大きな種類（Qwen・Hy4・Inkling など）を選ばせ、検閲・無検閲、量子化を選べる
ように。載るかどうかと容量を調査して、Strata・Maya・Radiance それぞれの目録を作って。llama.cpp は目録を
やめて従来のファイル選択に戻す」。調べた結果と出どころは docs/research-model-catalog-20261128.md。

形: ランタイム → 系列（画面の 1 枚のカード・group）→ 検閲あり／無検閲 → 量子化（variant）。
- Strata: 本体の目録をその場で読む（strata_live。読めなければ手の表 strata_catalog）。本体の判定
  （fits / slower / tight / no）をそのまま使う。無検閲版は量子化の作りと大きさを確かめた第三者の HF の行。
- Maya: 本体の probe（maya_s.catalog）をその場で読む（読めなければ調査の表）。取得は Maya の
  「ダウンロードして登録」（acquire="maya"）。
- Radiance・Sly-Radiance: 作者の公開している文章の LLM を、HF のファイル一覧で大きさを確かめて載せる。
- llama.cpp: 目録なし（手元のファイルを選んで登録する）。
- MLX（Mac だけ）: 32GB の Mac で実用になるものを、版（commit）と大きさを HF の API で確かめて載せる。
  選び方と根拠は docs/research-mac-llm-runtimes.md。
- Splash（Mac だけ）: 表と取得は splash_catalog.py。

大きさ・必要メモリの単位は GB（10^9 バイト。Strata・Maya・HF の表示と同じ）。推測の値は書かない。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from app.platforms import host
from app.models_mgmt import strata_flash

logger = logging.getLogger("control_deck.models.runtime_catalog")

# ランタイムの定義。どの OS でどれを、どの順に出すかは下の HOST_RUNTIMES だけが持つ。feature は「この OS で使えるか」を聞く機能の id
RUNTIMES: tuple[dict, ...] = (
    {"id": "llama", "name": "llama.cpp", "formats": ("gguf",), "acquire": "hf", "feature": "llama-cpp"},
    {"id": "radiance", "name": "Radiance", "formats": ("rad",), "acquire": "hf", "feature": "radiance"},
    {"id": "sly-radiance", "name": "Sly-Radiance", "formats": ("safetensors",), "acquire": "hf", "feature": "sly-radiance",
     "notice": "上流の開発は終了（2026-12-11）。新しいモデルは Radiance へ"},
    {"id": "strata", "name": "Strata", "formats": ("strata-quant", "gguf"), "acquire": "runtime", "feature": "strata"},
    {"id": "maya", "name": "Maya", "formats": ("maya-quant",), "acquire": "maya", "feature": "maya-s"},
    {"id": "mlx", "name": "MLX", "formats": ("safetensors",), "acquire": "hf", "feature": "mlx",
     "notice": "速さはまだ実機で測っていません。大きさと必要なメモリーは公開の値からの計算です"},
    {"id": "splash", "name": "Splash", "formats": ("gguf",), "acquire": "hf",
     "notice": "文章だけで動かします。実機で速さを測ったのは Qwen4-35B-A3B の UD-Q4_K_XL だけです。ほかの要るメモリーは、公開の値からの計算です"},
)

# OS ごとの並びと、ひとことの案内（空なら画面に出さない）。ここに無いランタイムは、その OS では出さない。
HOST_RUNTIMES: dict[str, tuple[tuple[str, str], ...]] = {
    "linux": (("llama", ""), ("radiance", ""), ("sly-radiance", ""), ("strata", ""), ("maya", "")),
    "macos": (
        ("splash", "大きな MoE も、専門家の層を SSD から読んで速く動かす"),
        ("strata", "大きな MoE を SSD も使って動かす"),
        ("mlx", "Apple シリコン向けに変換したモデルを目録から取得"),
        ("llama", "手元の GGUF ファイルを選んで動かす"),
        ("maya", ""),
    ),
}


def host_runtimes() -> tuple[dict, ...]:
    """この OS の画面に出すランタイム（並びの順）。"""
    specs = {spec["id"]: spec for spec in RUNTIMES}
    return tuple({**specs[name], "summary": summary} for name, summary in HOST_RUNTIMES[host.name]
                 if name != "splash" or _installed(name))        # Splash の本体は AONEXIS からは入れられないので、ある機械だけに出す


def unavailable(runtime: str) -> str:
    """この OS で使えない理由（features/host_support の表）。使えるなら空。"""
    from app.features import host_support

    feature = next((spec.get("feature", "") for spec in RUNTIMES if spec["id"] == runtime), "")
    return host_support.unsupported(feature) if feature else ""

# Maya-M Derisked の repo（公式 docs/MODELS.md の owner は peasantsmith）。
MAYA_DERISKED_REPO = "peasantsmith/GLM-5.3-Flash-Maya-M-Derisked-IQ2_S-GGUF"
STRATA_GSQ_REPO = "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF"
MAYA_HEADROOM_GB = 8     # Maya の「載る」: 必要メモリが RAM＋VRAM からこの分を引いた値以下


@dataclass(frozen=True)
class Entry:
    runtime: str
    id: str
    name: str
    kind: str = "model"            # "model" | "drafter"
    format: str = "gguf"           # gguf | safetensors | rad | strata-quant | maya-quant
    repo: str = ""                 # HF の repo id（空 = HF 以外の経路）
    quantization: str = ""
    size_gib: float | None = None   # ダウンロード量（GB）。None = 未確認（推測しない）
    memory_gib: float | None = None  # 必要メモリの目安（GB。ランタイム本体の値）
    uncensored: bool = False
    supported: bool = True
    note: str = ""                 # 開発者向けのメモ（画面はエキスパートだけ）
    acquire: str = "none"          # "hf" | "runtime"（初回の起動でランタイムが取る）| "maya" | "none"
    source: str = "catalog"
    family: str = ""               # 登録先の系列（Strata の family・Maya の tier）
    files: tuple[str, ...] = ()
    revision: str = "main"         # HF の版（commit）。目録で中身を固定する行だけ入れる
    # 画面のまとめ（系列のカード）と表示
    group: str = ""
    group_name: str = ""
    label: str = ""                # 量子化の名前（カードの中の行）
    maker: str = ""                # 第三者の版のとき作った人（例: SC117）
    fit: str | None = None         # ランタイム本体の判定（Strata・Maya）。None なら大きさから計算
    recommended: bool = False      # ランタイム本体のおすすめ（Strata）
    tags: tuple[str, ...] = ()
    registered: str = ""           # 登録済みの名前（Maya の probe）
    folder_name: str = ""          # Maya の取得先のフォルダ名
    reason: str = ""               # 取得・登録できない理由（利用者向け・日本語で短く。supported=False のとき）
    source_url: str | None = None  # 出典の URL。None なら repo が HF の id のときだけ repo から作る（推測しない）
    checked: str | None = None     # 行の内容を確かめた日（YYYY-MM-DD）。確かめた日が分からない行は None
    # 載るかの判断の根拠（model_fit）。fit_basis: runtime（ランタイムの判定）| measured（実測）| estimate（目安）| unknown
    fit_basis: str = ""
    need_vram_gib: float | None = None   # VRAM に置く量（RAM と分けて数える）
    need_ram_gib: float | None = None    # RAM に置く量
    disk_short: bool = False             # メモリには載るが、取得に要るディスクの空きが足りない（Strata の verdict=disk）
    update: bool = False                 # 登録済みのモデルに新しい版がある（Strata の update）
    update_hint: str = ""
    hint: str = ""                       # 量子化の行に添える、利用者向けのひとこと

    def api_row(self, fit: str) -> dict:
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "format": self.format,
            "repo": self.repo, "quantization": self.quantization,
            "size_gib": self.size_gib, "memory_gib": self.memory_gib,
            "uncensored": self.uncensored, "supported": self.supported, "note": self.note,
            "acquire": self.acquire, "source": self.source, "fit": fit,
            "family": self.family, "files": list(self.files), "reason": self.reason,
            "source_url": self.source_url or (f"https://huggingface.co/{self.repo}" if self.repo else None),
            "checked": self.checked,
            "fit_basis": self.fit_basis, "need_vram_gib": self.need_vram_gib, "need_ram_gib": self.need_ram_gib,
            "disk_short": self.disk_short, "update": self.update,
        }


# ---------------------------------------------------------------- Radiance（StillDeadcode の .rad・文章の LLM）
# 大きさは HF のファイル一覧（2026-11-28）。動く版は README の「Needs radiance」と本番の 2.3.0 で確認。
_R = "StillDeadcode/"
_QWEN4_RADIANCE_CHECKED = "2026-12-20"   # Qwen4 の IQR-V4（HF の tree の lfs.size を GiB に丸めた・README の表の VRAM の目安）
# PLE（n-gram の表）は 19.07 GiB で、ngram-placement: disk なら VRAM に載らず、ディスクから流す
QWEN4_PLE_GIB = 19.07
_QWEN4_IQR_V4 = (("iq2r", 32.42, 13.4), ("iq2r-l", 33.95, 14.9), ("iq3r-s", 36.83, 17.8), ("iq3r", 37.95, 18.9),
                 ("iq3r-l", 39.40, 20.3), ("iq4r-s", 39.65, 20.6), ("iq4r", 40.52, 21.5), ("iq4r-l", 41.77, 22.7),
                 ("iq5r-s", 43.02, 24.0), ("iq5r", 44.26, 25.2), ("iq6r-s", 45.51, 26.4), ("iq6r", 46.75, 27.7),
                 ("iq6r-l", 48.00, 28.9), ("iq7r", 49.91, 30.8), ("iq8r", 54.50, 35.4))
RADIANCE_LATEST_TAG = "2.11.0"        # Docker Hub stilldeadcode/radiance の最新（2026-12-19）
_RADIANCE_CHECKED = "2026-11-28"     # HF のファイル一覧で大きさを確かめた日
_SLY_CHECKED = "2026-11-27"          # sly_radiance_catalog.py の冒頭の確認日
_STRATA_UNCENSORED_CHECKED = "2026-12-05"   # 白名単と量子化の作り・大きさを確かめた日
_IQR_V4 = (("iq2r", 10.9), ("iq2r-l", 12.0), ("iq3r-s", 13.2), ("iq3r", 14.3), ("iq3r-l", 15.4),
           ("iq4r-s", 16.5), ("iq4r", 17.6), ("iq4r-l", 18.7), ("iq5r-s", 19.6), ("iq5r", 20.9),
           ("iq6r-s", 23.0), ("iq6r", 24.2), ("iq6r-l", 25.9), ("iq7r", 27.5), ("iq8r", 29.6))
# (id, group, 系列名, 量子化の名前, repo, file, GB, 無検閲, tags[, 確認日[, VRAM の目安 GiB（PLE を除く）]])
_RADIANCE: tuple[tuple, ...] = (
    *[(f"radiance-qwen38-27b-{q}-v4", "qwen38-27b", "Qwen3.8-27B", f"{q.upper()}（IQR-V4）",
       _R + "qwen3.8-27b-iqr-v4", f"qwen3.8-27b-{q}-v4.rad", gb, False, ()) for q, gb in _IQR_V4],
    ("radiance-qwen38-27b-mxfp4", "qwen38-27b", "Qwen3.8-27B", "MXFP4", _R + "qwen3.8-27b-mxfp4",
     "qwen3.8-27b-mxfp4.rad", 19.4, False, ()),
    ("radiance-qwen38-27b-fp8", "qwen38-27b", "Qwen3.8-27B", "FP8", _R + "qwen3.8-27b-fp8",
     "qwen3.8-27b-fp8.rad", 30.8, False, ()),
    ("radiance-qwen38-27b-iq8r-dflash", "qwen38-27b", "Qwen3.8-27B", "IQ8R＋先読み（DFlash）",
     _R + "qwen3.8-27b-iq8r-dflash", "qwen3.8-27b-iq8r-dflash.rad", 30.9, False, ()),
    ("radiance-qwen38-27b-uncensored-fp8", "qwen38-27b", "Qwen3.8-27B", "FP8", _R + "qwen3.8-27b-uncensored-fp8",
     "qwen3.8-27b-uncensored-fp8.rad", 30.8, True, ()),
    ("radiance-qwen38-27b-uncensored-iq8r", "qwen38-27b", "Qwen3.8-27B", "IQ8R", _R + "qwen3.8-27b-uncensored-iq8r",
     "qwen3.8-27b-uncensored-iq8r.rad", 30.9, True, ()),
    ("radiance-swift15-27b-fp8", "swift15-27b", "Swift 1.5（Qwen3.8-27B）", "FP8", _R + "swift1.5-qwen3.8-27b-fp8",
     "swift1.5-qwen3.8-27b-fp8.rad", 30.8, False, ()),
    ("radiance-swift15-27b-iq8r", "swift15-27b", "Swift 1.5（Qwen3.8-27B）", "IQ8R", _R + "swift1.5-qwen3.8-27b-iq8r",
     "swift1.5-qwen3.8-27b-iq8r.rad", 30.9, False, ()),
    ("radiance-qwen38-next-flash-fp8-iq4r-moe", "qwen38-flash-next", "Qwen3.8-Flash-Next", "FP8＋IQ4R（MoE）",
     _R + "qwen3.8-next-flash-fp8-iq4r-moe", "qwen3.8-next-flash-fp8-iq4r-moe.rad", 122.0, False, ()),
    ("radiance-qwen38-next-flash-iqr-v4", "qwen38-flash-next", "Qwen3.8-Flash-Next", "IQR-V4",
     _R + "qwen3.8-next-flash-iqr-v4", "qwen3.8-next-flash-iqr-v4.rad", 121.7, False, ()),
    ("radiance-qwen38-next-flash-uncensored-fp8-iq4r-moe", "qwen38-flash-next", "Qwen3.8-Flash-Next",
     "FP8＋IQ4R（MoE）", _R + "qwen3.8-next-flash-uncensored-fp8-iq4r-moe",
     "qwen3.8-next-flash-uncensored-fp8-iq4r-moe.rad", 122.0, True, ()),
    ("radiance-qwen38-next-flash-uncensored-iqr-v4", "qwen38-flash-next", "Qwen3.8-Flash-Next", "IQR-V4",
     _R + "qwen3.8-next-flash-uncensored-iqr-v4", "qwen3.8-next-flash-uncensored-iqr-v4.rad", 121.7, True, ()),
    ("radiance-swift15-flash-next-fp8-iq4r-moe", "swift15-flash-next", "Swift 1.5（Qwen3.8-Flash-Next）",
     "FP8＋IQ4R（MoE）", _R + "swift1.5-qwen3.8-next-flash-fp8-iq4r-moe",
     "swift1.5-qwen3.8-next-flash-fp8-iq4r-moe.rad", 122.0, False, ()),
    ("radiance-qwen36-35b-a3b-fp8", "qwen36-35b", "Qwen3.6-35B-A3B", "FP8", _R + "qwen3.6-35b-a3b-fp8",
     "qwen3.6-35b-a3b-fp8.rad", 37.2, False, ()),
    ("radiance-qwen36-35b-a3b-iq8r", "qwen36-35b", "Qwen3.6-35B-A3B", "IQ8R", _R + "qwen3.6-35b-a3b-iq8r",
     "qwen3.6-35b-a3b-iq8r.rad", 37.6, False, ()),
    ("radiance-inkling2-mini-iq4r-v4", "inkling-2-mini", "Inkling-2-Mini", "IQ4R-V4", _R + "inkling-2-mini-iq4r-v4",
     "inkling-2-mini-iq4r-v4.rad", 15.5, False, ("画像も読む",)),
    ("radiance-qwen4-35b-a3b-iq8r-df2", "qwen4-35b-a3b", "Qwen4-35B-A3B", "IQ8R（RTN）＋先読み（DFlash2）",
     _R + "qwen4-35b-a3b-iq8r-rtn", "qwen4-35b-a3b-iq8r-df2-1215.rad", 54.2, False, ("画像も読む", "Radiance 2.5.0〜"),
     _QWEN4_RADIANCE_CHECKED, 35.1),
    # IQR-V4 の 15 段（ファイル名は -1215 付き）。(段, 大きさ GiB, PLE を除いた VRAM の目安 GiB)。出典は HF の README の表と tree
    *[(f"radiance-qwen4-35b-a3b-{q}-v4-df2", "qwen4-35b-a3b", "Qwen4-35B-A3B", f"{q.upper()}（IQR-V4）＋先読み（DFlash2）",
       _R + "qwen4-35b-a3b-iqr-v4", f"qwen4-35b-a3b-{q}-v4-df2-1215.rad", gib, False,
       ("画像も読む", "Radiance 2.6.0〜", *(("32 GB の 1 枚向けのおすすめ",) if q == "iq6r-s" else ())),
       _QWEN4_RADIANCE_CHECKED, vram) for q, gib, vram in _QWEN4_IQR_V4],
    ("radiance-gemma4-26b-a4b-dflash-fp8", "gemma4-26b", "Gemma4-26B-A4B", "FP8＋先読み（DFlash）",
     _R + "gemma4-26b-a4b-dflash-fp8", "gemma4-26b-a4b-dflash-fp8.rad", 36.4, False, ()),
    ("radiance-gemma4-26b-a4b-dflash-i8", "gemma4-26b", "Gemma4-26B-A4B", "I8＋先読み（DFlash）",
     _R + "gemma4-26b-a4b-dflash-i8", "gemma4-26b-a4b-dflash-i8.rad", 36.7, False, ()),
    ("radiance-minicpm5-2b-fp8", "minicpm5-2b", "MiniCPM5-2B", "FP8", _R + "minicpm5-2b-fp8",
     "minicpm5-2b-fp8.rad", 3.3, False, ()),
    ("radiance-minicpm5-2b-iq8r", "minicpm5-2b", "MiniCPM5-2B", "IQ8R", _R + "minicpm5-2b-iq8r",
     "minicpm5-2b-iq8r.rad", 3.3, False, ()),
    ("radiance-minicpm5-2b-bf16", "minicpm5-2b", "MiniCPM5-2B", "BF16", _R + "minicpm5-2b-bf16",
     "minicpm5-2b-bf16.rad", 5.5, False, ()),
    ("radiance-translategemma-27b-i8", "translategemma-27b", "TranslateGemma-27B", "I8", _R + "translategemma-27b-i8",
     "translategemma-27b-i8.rad", 30.3, False, ("翻訳",)),
    ("radiance-flint-iq8r", "flint", "Flint", "IQ8R", _R + "flint-iq8r", "flint-iq8r.rad", 40.7, False, ("試験的",)),
    ("radiance-ling30-tiny-iq8r", "ling30-tiny", "Ling-3.0-tiny", "IQ8R", _R + "ling-3.0-tiny-iq8r",
     "ling-3.0-tiny-iq8r.rad", 8.5, False, ("試験的",)),
    ("radiance-muse-glimmer-30b-iq8r-dflash", "muse-glimmer-30b", "Muse-Glimmer-30B", "IQ8R＋先読み（DFlash）",
     _R + "muse-glimmer-30b-iq8r-dflash", "muse-glimmer-30b-iq8r-dflash.rad", 38.3, False, ("試験的",)),
)

# ---------------------------------------------------------------- Strata の無検閲版（白名単の作り手の HF だけ）
# 2026-12-05 利用者「無検閲は有名どころだけ」: uncensored_whitelist.WHITELIST の作り手（repo の先頭）だけ載せる。
# Strata が動かす量子化は GSQ-RCO・Unsloth UD-*・Q8_0 だけなので、huihui-ai の GSQ-RCO（Swift 版）と Inkling の
# GSQ-RCO だけ。huihui-ai の unsloth-* は Unsloth 本体の SHA256 検査に通らない（作者の README）。
# AtomicChat の Qwen4 は 0.2.37 から Strata 本体の量子化になったので、strata_catalog の行（ad-uncensored-*）で出す。
# (id, 系列, 量子化, repo, files, GB, 作った人)。必要メモリ・判定は Strata 本体の同じ量子化の行から取る。
# Swift 版は files を空にして量子化名（フォルダ swift-IQ2_XS など）で全片を選ぶ（取得時に HF の一覧で全片を確かめる）。
_HH_QWEN = "huihui-ai/Huihui-Qwen3.8-Flash-Next-abliterated-v2-GGUF"
_HH_INKLING = "huihui-ai/Huihui-Inkling-2-Mini-abliterated-GGUF"


_STRATA_UNCENSORED: tuple[tuple, ...] = (
    ("huihui-swift-abliterated-iq2_xs", "swift", "iq2_xs", _HH_QWEN, (), 68.2, "huihui-ai"),
    ("huihui-swift-abliterated-iq3_xxs", "swift", "iq3_xxs", _HH_QWEN, (), 76.0, "huihui-ai"),
    ("huihui-swift-abliterated-iq3_s", "swift", "iq3_s", _HH_QWEN, (), 83.7, "huihui-ai"),
    ("huihui-inkling2-mini-abliterated-gsq-rco-iq3_s", "inkling-2-mini", "gsq-rco-iq3_s", _HH_INKLING,
     ("GSQ-RCO/Huihui-Inkling-2-Mini-abliterated-GSQ-RCO-IQ3_S.gguf",), 11.4, "huihui-ai"),
)

# 2026-12-12 に追加した Strata の行の出典。本体（live）の行にも手の表の行にも付ける。
# GSQ-RCO は Strata 0.2.29 の README「GSQ-RCO builds in the app」と docs/QWEN4_35B.md 14 節（ISTA-DASLab）。
_STRATA_ISTA_QWEN4 = "https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
_STRATA_QWEN4_DOC = "https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata"      # .strata の 3 段の置き場（Strata の README）
_STRATA_UNSLOTH_QWEN4 = "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF"
_STRATA_UKIS_QWEN4 = "https://huggingface.co/ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF"
_STRATA_SC117_QWEN4 = "https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-GSQ-RCO-GGUF"
_STRATA_CATALOG_CHECKED = "2026-12-19"   # Strata 0.2.34 の README・docs・terminal/strata_control の表で確かめた日
_STRATA_CHECKED_0240 = "2026-12-23"      # 同じく 0.2.40
_STRATA_CHECKED_0248 = "2027-01-01"      # 同じく 0.2.48
_STRATA_SOURCES: dict[tuple[str, str], tuple[str, str]] = {
    **{("qwen4-35b-a3b", q): (_STRATA_ISTA_QWEN4, "2026-12-12") for q in ("gsq-rco-iq2_s", "gsq-rco-iq3_xxs", "gsq-rco-iq3_s")},
    **{("qwen4-35b-a3b", q): (_STRATA_ISTA_QWEN4, _STRATA_CATALOG_CHECKED)
       for q in ("gsq-rco-q3_k_xxs", "gsq-rco-q3_k", "gsq-rco-q3_k_xl", "gsq-rco-q4_k_s")},
    **{("qwen4-35b-a3b", q): (_STRATA_UNSLOTH_QWEN4, _STRATA_CHECKED_0248)
       for q in ("ud-iq2_xs", "ud-q2_k_xl", "ud-iq3_xxs", "ud-iq4_xs", "ud-q4_k_m", "ud-q4_k_xl", "ud-q5_k_xl", "ud-q6_k_xl", "ud-q8_k_xl")},
    **{("qwen4-35b-a3b", q): (_STRATA_UKIS_QWEN4, _STRATA_CATALOG_CHECKED)
       for q in ("ukisai-gsq-rco-iq2_s", "ukisai-gsq-rco-iq3_xxs", "ukisai-gsq-rco-iq3_s")},
    **{("qwen4-35b-a3b", q): (_STRATA_SC117_QWEN4, _STRATA_CATALOG_CHECKED)
       for q in ("gsq-rco-iq3_xxs-abliterated", "gsq-rco-iq2_s-abliterated")},
    **{("qwen4-35b-a3b", q): (_STRATA_QWEN4_DOC, _STRATA_CATALOG_CHECKED) for q in ("compact", "balanced", "ultra")},
    **{("hy4-flash", q): (f"https://huggingface.co/{repo}", _STRATA_CHECKED_0248) for repo, quants in (
        ("ISTA-DASLab/Hy4.1-flash-GSQ-RCO-GGUF", ("gsq-rco-iq2_xxs", "gsq-rco-iq2_s", "gsq-rco-q2_k_xl", "gsq-rco-q3_k_s")),
        ("AngelSlim/Hy4.1-flash-GGUF", ("iq2_ch", "iq2_ah", "q4_k_m")),
        ("Xylolabs/Hy4.1-flash-GGUF", ("iq2_m", "iq3_xxs", "iq3_s", "iq4_xs"))) for q in quants},
    ("qwen4-35b-a3b", "gsq-rco-q2_k_xl"): (_STRATA_ISTA_QWEN4, _STRATA_CHECKED_0240),
    **{("qwen4-35b-a3b", f"ad-uncensored-{q}"): ("https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF", _STRATA_CHECKED_0240)
       for q in ("iq2_xxs", "iq2_xs", "iq3_s", "iq4_xs", "q4_k_m", "q5_k_m", "q6_k", "q8_0")},
    **{("glimmer", f"gsq-rco-{q}"): ("https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF", _STRATA_CHECKED_0240)
       for q in ("iq2_xs", "iq2_s", "iq3_xxs", "iq3_s")},
    **{("glimmer", q): ("https://huggingface.co/unsloth/Muse-Glimmer-1.5-30B-GGUF", _STRATA_CHECKED_0240)
       for q in ("nvfp4", "ud-q4_k_xl", "ud-iq4_xs", "ud-q5_k_xl", "ud-q6_k_xl", "q8_0", "bf16")},
    ("glimmer", "int4-q4_k"): ("https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF", _STRATA_CHECKED_0240),
    **{(strata_flash.FAMILY, q): (f"https://huggingface.co/{pack[0]}", "2026-12-30")
       for q, pack in strata_flash.PACKS.items()},
    **{("nemochonk", q): ("https://huggingface.co/strata-engine/NemoChonk-Nano-95B-A7B-Preview-Strata", _STRATA_CHECKED_0240)
       for q in ("ultra", "compact")},
    **{("nemochonk", f"gsq-rco-{q}"): ("https://huggingface.co/ISTA-DASLab/NemoChonk-Nano-95B-A7B-Preview-GSQ-RCO-GGUF", "2026-12-26")
       for q in ("iq3_s", "iq3_xxs", "iq2_s", "iq2_xs", "iq2_xxs")},
    **{("deepseek41", f"gsq-rco-{q}"): ("https://huggingface.co/ISTA-DASLab/DeepSeek-V4.1-Flash-1214-GSQ-RCO-GGUF", _STRATA_CHECKED_0240)
       for q in ("iq1_s", "iq1_m", "iq2_xxs")},
}

# Strata の系列の画面の名前と説明（Strata の題は英語なので、ここで言い換える）
_STRATA_MODEL: dict[str, tuple[str, str]] = {
    "qwen": ("Qwen3.8-Flash-Next", "Strata の標準。GSQ-RCO で小さく速い"),
    "swift": ("Swift 1.5", "思考を短くした Qwen3.8-Flash-Next の fine-tune"),
    "coder": ("Qwen3.8-Flash-Next Coder", "コード向け。コード以外と英語以外の言語は弱い"),
    "unsloth": ("Qwen3.8-Flash-Next（Unsloth 版）", "Unsloth の量子化。大きめで精度寄り"),
    "gyro": ("Qwen3.8-Flash-Next（Gyro 版）", "小さいが遅め。メモリの少ない PC 向け"),
    "qwen36": ("Qwen3.6-35B-A3B", "35B（有効 3B）の MoE。Flash-Next より小さい"),
    "ornith": ("Ornith-1.5-35B-A3B", "Qwen3.6-35B-A3B と同じ形の 35B MoE"),
    "hy4-flash": ("Tencent Hy4.1-Flash", "Tencent の MoE。n-gram の表は SSD から読む。Strata 0.2.45〜"),
    "inkling-2-mini": ("Inkling-2-Mini", "Thinking Machines の 26B MoE（有効 3.4B）。画像も読む・思考の深さを選べる"),
    "qwen4-35b-a3b": ("Qwen4-35B-A3B", "Qwen の 35B（有効 3B）MoE。Strata 0.2.26〜の専用エンジン。.strata の 3 段（Compact・Balanced は v3）・"
                      "Unsloth の UD-*・ISTA-DASLab の GSQ-RCO と K 量子（0.2.32〜）・UkisAI の Swift 版"),
    "ling-3.2-air": ("Ling-3.2-Air", "inclusionAI の MoE。画像も読む・ビルドは 1 つ（約 89GB）。Strata 0.2.25〜"),
    "glimmer": ("Muse Glimmer 1.5", "Meta の 30B（MoE ではない）。画像も読む・思考は切れない。DFlash-2 の下書きつき。Strata 0.2.38〜"),
    strata_flash.FAMILY: ("Mistral 5 Flash", "Mistral AI の NemoChonk-Flash-422B-A24B。Linux の AMD ROCm 用。文章のみ。"),
    "nemochonk": ("Mistral 5 Nano", "Mistral AI の 95B（有効 7B）MoE（NemoChonk-Nano-95B-A7B-Preview）。画像も読む。"
                  "ISTA-DASLab の GSQ-RCO は Strata 0.2.44〜"),
    "deepseek41": ("DeepSeek-V4.1-Flash-1214", "DeepSeek の MoE の 1214 版。ダウンロードは 224GB から（110.6GB の表は SSD から読む）。Strata 0.2.40〜"),
}
# Strata の verdict の "disk" は「ディスクの空きが足りない」で、メモリの判定ではない（メモリは mem_verdict）。
# 以前は "disk" を「ぎりぎり」に写しており、メモリに余裕がある 51GB のモデルが「ぎりぎり」と出ていた（2026-12-19）。
_STRATA_FIT = {"fits": "fits", "slower": "slow", "tight": "tight", "no": "no", "unknown": "unknown"}


def _strata_row_fit(row: dict) -> tuple[str, bool]:
    """Strata 本体の行 → (メモリの判定, ディスクが足りないか)。verdict が disk のときは mem_verdict を使う。"""
    verdict = str(row.get("verdict") or "")
    if verdict == "disk":
        return _STRATA_FIT.get(str(row.get("mem_verdict") or ""), "unknown"), True
    return _STRATA_FIT.get(verdict, "unknown"), False

# Maya のモデルの説明（Maya 本体の docs/MODELS.md から）
_MAYA_MODEL: dict[str, str] = {
    "GLM-5.3-Flash": "Z.ai の 321B MoE（有効 18B）。AMD では画像も読む",
    "DeepSeek-V4.1-Flash-1214": "1214 版。UD は Unsloth の重みと Maya の 1214 専用 n-gram 表を使用",
    "MiniMax-M3.1-Flash": "MiniMax の MoE。Maya の量子化で 128 GB の PC に収まる",
    "Hy4-Flash": "Tencent の MoE。n-gram の表（63 GB）は SSD から読む",
    "Qwen4-35B-A3B": "Qwen の 35B（有効 3B）MoE。Maya v1.2.0〜。推奨の FITQ-4.0bpw は 1 つのファイル（約 30 GB）",
    "Mistral 5 Nano": "Mistral AI の 95B（有効 7B）MoE（NemoChonk-Nano-95B-A7B-Preview）。画像も読む・MTP 内蔵。"
                      "Maya v1.2.23〜。Maya-L は無劣化（60 GB）、Maya-M（IQ3_S・45.9 GB）・Maya-S（IQ2_M・38.6 GB）は v1.2.25〜",
}
_RADIANCE_MODEL: dict[str, str] = {
    "radiance:qwen4-35b-a3b": "IQR-V4 の 15 段（Radiance 2.6.0 以上）。大きさの 19 GB は PLE の表でディスクから流す（VRAM には載らない）。"
                              "32 GB の 1 枚は IQ6R-S がおすすめ（IQ5R まで楽に載る）。16 GB は expert_tiered（エキスパートを RAM に置く）が前提。"
                              "Sly-Radiance は Qwen4 に未対応なので、Qwen4 は Radiance で",
}


def _radiance_entries() -> list[Entry]:
    return [Entry(
        runtime="radiance", id=row[0], name=f"{row[2]} {row[3]}", format="rad", repo=row[4], quantization="",
        size_gib=row[6], uncensored=row[7], acquire="hf", source="hf", files=(row[5],),
        group=f"radiance:{row[1]}", group_name=row[2], label=row[3], tags=row[8],
        checked=row[9] if len(row) > 9 else _RADIANCE_CHECKED,
        memory_gib=row[10] if len(row) > 10 else None, recommended=row[0].endswith("qwen4-35b-a3b-iq6r-s-v4-df2"),
    ) for row in _RADIANCE]


def _sly_entries() -> list[Entry]:
    from app.models_mgmt import sly_radiance_catalog

    groups = {"swift-heretic": "Swift-1.5 heretic MXFP4（標準）", "quark-awq": "Quark AWQ MXFP4（AMD）",
              "nvfp4": "NVFP4（Unsloth）", "paroquant": "ParoQuant"}
    out = []
    for item in sly_radiance_catalog.ENTRIES:
        drafter = item.kind == "drafter"
        out.append(Entry(
            runtime="sly-radiance", id=item.id, name=item.name, kind=item.kind,
            format="safetensors", repo=item.repo, quantization=item.quantization,
            size_gib=item.size_gib, uncensored=item.uncensored,
            supported=item.supported, note=item.note,
            acquire="hf" if (item.supported and item.repo) else "none", source="catalog",
            group="sly:dflash2" if drafter else ("sly:qwen38-27b" if item.id in groups else f"sly:{item.id}"),
            group_name="先読み DFlash2" if drafter else ("Qwen3.8-27B" if item.id in groups else item.name),
            label="W4A16" if drafter else groups.get(item.id, "標準"),
            tags=("先読み",) if drafter else (), checked=_SLY_CHECKED,
        ))
    return out


def _with_source(entry: Entry) -> Entry:
    """手で足した Strata の行に出典 URL と確認日を付ける（本体の行には付けない＝分からない）。"""
    from dataclasses import replace

    url, checked = _STRATA_SOURCES.get((entry.family, entry.quantization), (None, None))
    return replace(entry, source_url=url, checked=checked) if url else entry


def _llama_entries() -> list[Entry]:
    """llama.cpp の目録（2026-12-12 に Qwen4-35B-A3B だけ足した。他のモデルは手元のファイルを選ぶ）。

    unsloth の UD-IQ4_XS・UD-Q4_K_XL（各 2 ファイル）と、白名単の AtomicChat の無検閲 AD-IQ4_XS。大きさは HF の tree
    の lfs.size（2026-12-12）。画像用の mmproj は別ファイルなので載せない。MiniCPM5 は載せない（決定）。"""
    unsloth = "unsloth/Qwen4-35B-A3B-GGUF"
    atomic = "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF"
    base = dict(runtime="llama", format="gguf", acquire="hf", source="hf", group="llama:qwen4-35b-a3b",
                group_name="Qwen4-35B-A3B", checked="2026-12-12", tags=("画像も読む",))
    rows = []
    for quant, gb in (("UD-IQ4_XS", 32.0), ("UD-Q4_K_XL", 36.2)):
        rows.append(Entry(id=f"llama-qwen4-35b-a3b-{quant.lower()}", name=f"Qwen4-35B-A3B {quant}", repo=unsloth,
                          quantization=quant, size_gib=gb, label=quant, maker="unsloth",
                          files=tuple(f"{quant}/Qwen4-35B-A3B-{quant}-0000{i}-of-00002.gguf" for i in (1, 2)), **base))
    rows.append(Entry(id="llama-qwen4-35b-a3b-uncensored-ad-iq4_xs", name="Qwen4-35B-A3B 無検閲 AD-IQ4_XS", repo=atomic,
                      quantization="AD-IQ4_XS", size_gib=35.4, label="AD-IQ4_XS", maker="AtomicChat", uncensored=True,
                      files=tuple(f"Qwen4-35B-A3B-Uncensored-AD-IQ4_XS-0000{i}-of-00002.gguf" for i in (1, 2)), **base))
    # 2026-12-19 利用者「無検閲のモデルも目録に加えてほしい」: 白名単の OpenUncensored（作り手）と、その再量子化の bartowski。
    # 大きさは HF の tree の lfs.size（GiB・2026-12-19）。単一ファイルの物だけ。画像用 mmproj・MTP は別ファイルなので載せない。
    base = dict(base, checked="2026-12-19")
    for maker, repo, prefix, quants in (
        ("OpenUncensored", "OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF", "Qwen4-35B-A3B-Uncensored-",
         (("Q4_K_M", 33.53), ("Q6_K", 47.51), ("Q8_0", 55.32))),
        ("bartowski", "bartowski/OpenUncensored_Qwen4-35B-A3B-Uncensored-GGUF", "OpenUncensored_Qwen4-35B-A3B-Uncensored-",
         (("IQ3_M", 29.3), ("IQ4_XS", 30.01), ("Q4_K_M", 34.75), ("Q6_K", 49.68))),
    ):
        for quant, gb in quants:
            rows.append(Entry(id=f"llama-qwen4-35b-a3b-uncensored-{maker.lower()}-{quant.lower()}",
                              name=f"Qwen4-35B-A3B 無検閲 {quant}（{maker}）", repo=repo, quantization=quant, size_gib=gb,
                              label=quant, maker=maker, uncensored=True, files=(f"{prefix}{quant}.gguf",),
                              source_url=f"https://huggingface.co/{repo}", **base))
    return rows


# ---------------------------------------------------------------- MLX（Apple シリコンの Mac）
_MLX_CHECKED = "2027-01-01"
# (id, repo, 版, 全ファイルの合計バイト, 重みのバイト, KV（32,768 トークン・16bit）のバイト, 名前, 量子化, ライセンス, 向き, 印, おすすめ)
# バイトは HF の API（blobs=true）の値。KV は同じ版の config.json から mlx.kv_bytes で計算した値。
_LMS, _MLXC = "lmstudio-community/", "mlx-community/"
_IMAGE = ("画像も読む",)
_MLX: tuple[tuple, ...] = (
    ("mlx-qwen3.5-9b", _LMS + "Qwen3.5-9B-MLX-4bit", "b455506b0f574c74616dbcd56879bde38fafcff3",
     5_977_082_681, 5_950_221_142, 1_073_741_824, "Qwen3.5-9B", "4bit", "Apache-2.0",
     "会話・画像・道具。ほかのアプリと並べて使える大きさ", _IMAGE, True),
    ("mlx-qwen3.8-27b", _LMS + "Qwen3.8-27B-MLX-4bit", "6067b15cf581666a4aecf6af3afaba4bb5efc20c",
     16_081_501_977, 16_054_541_599, 2_147_483_648, "Qwen3.8-27B", "4bit", "Apache-2.0",
     "コード・長い仕事・画像。32GB ではほかの大きなアプリを閉じて使う", _IMAGE, True),
    ("mlx-qwen3.5-4b", _MLXC + "Qwen3.5-4B-MLX-4bit", "32f3e8ecf65426fc3306969496342d504bfa13f3",
     3_061_132_920, 3_034_300_695, 1_073_741_824, "Qwen3.5-4B", "4bit", "Apache-2.0",
     "小さく軽い。短い会話・要約・画像", _IMAGE, True),
    ("mlx-muse-glimmer-1.5-30b", _LMS + "Muse-Glimmer-1.5-30B-MLX-4bit", "1b47fc5b30bc9a64650fb3ac3ee30451957fdca4",
     17_404_967_633, 17_376_243_624, 517_996_544, "Muse Glimmer 1.5", "4bit", "Apache-2.0",
     "道具・コード・画像。32GB でぎりぎりの大きさ", _IMAGE, False),
    ("mlx-inkling-2-mini", _LMS + "Inkling-2-Mini-MLX-4bit", "af9152e595415dd13dce300f88fcadbc845fb659",
     17_292_386_884, 17_265_873_720, 3_221_225_472, "Inkling-2-Mini", "4bit", "Apache-2.0",
     "会話・画像の MoE。32GB でぎりぎりの大きさ", _IMAGE, False),
    ("mlx-gemma-4-26b-a4b", _LMS + "gemma-4-26B-A4B-it-QAT-MLX-4bit", "aa5e2e50376f54254d503276ca2222ea8569b95e",
     15_641_263_625, 15_608_838_574, 1_551_892_480, "Gemma 4 26B A4B", "4bit（QAT）", "Apache-2.0",
     "会話・画像の MoE（有効 4B）", _IMAGE, False),
    ("mlx-gpt-oss-20b", _MLXC + "gpt-oss-20b-MXFP4-Q8", "773a7da77e569019bb0fd17a554b263738d669a3",
     12_104_218_243, 12_076_207_568, 808_452_096, "gpt-oss-20b", "MXFP4", "Apache-2.0",
     "道具・考える仕事。文章だけ", (), False),
    ("mlx-ministral-3-14b", _MLXC + "Ministral-3-14B-Instruct-2512-4bit", "95b6f345475c8c8c92b7959d02f4ad86d3ba8384",
     8_458_567_190, 8_424_582_838, 5_368_709_120, "Ministral 3 14B", "4bit", "Apache-2.0",
     "会話・道具・画像。思考なし", _IMAGE, False),
    ("mlx-gemma-4-12b", _LMS + "gemma-4-12B-it-MLX-4bit", "f45bda5639cf187cd5f127a5484813f5f1e3a6ad",
     6_773_394_640, 6_741_039_479, 2_483_027_968, "Gemma 4 12B", "4bit", "Apache-2.0",
     "会話・画像", _IMAGE, False),
    ("mlx-gemma-4-e4b", _LMS + "gemma-4-E4B-it-MLX-4bit", "ce713a0013bb7090305edfb8e3773a07ccae35c1",
     6_861_844_944, 6_829_300_498, 506_462_208, "Gemma 4 E4B", "4bit", "Apache-2.0",
     "小さめの会話・画像", _IMAGE, False),
    ("mlx-gemma-4-e2b", _LMS + "gemma-4-E2B-it-MLX-4bit", "31512dab743c73974a99795270031a6f85072d94",
     4_372_360_872, 4_339_886_573, 249_561_088, "Gemma 4 E2B", "4bit", "Apache-2.0",
     "いちばん小さい部類の会話・画像", _IMAGE, False),
    ("mlx-qwen4-35b-a3b", _LMS + "Qwen4-35B-A3B-MLX-4bit", "6a3a6ed7b4200b658fb10b690d869272e93cb598",
     32_173_180_700, 32_135_506_387, 671_088_640, "Qwen4-35B-A3B", "4bit", "Apache-2.0",
     "会話・コードの MoE（有効 3B）。48GB 以上の Mac 向け", _IMAGE, False),
    # 2027-01-01 に足した行。小さい常駐・コード用と、48GB 以上の Mac 向け
    ("mlx-granite-4.2-3b", "ibm-granite/granite-4.2-3b-q4-mlx", "0c6f39b1827afd5eb2c1c3b13751929857434953",
     2_066_182_986, 2_059_005_430, 2_684_354_560, "Granite 4.2 3B", "4bit", "Apache-2.0",
     "小さい常駐向け。道具・要約・思考の強さを選べる。文章だけ", (), False),
    ("mlx-qwen3.5-2b", _LMS + "Qwen3.5-2B-MLX-4bit", "d6e65f9fd475d078d015ee4aa3f26d683b2f1c1a",
     1_749_091_164, 1_722_271_715, 402_653_184, "Qwen3.5-2B", "4bit", "Apache-2.0",
     "いちばん軽い画像つき。短い会話・画像の説明", _IMAGE, False),
    ("mlx-minicpm5-15b-a2.5b", "openbmb/MiniCPM5-15B-A2.5B-MLX", "233b013dd0f63b6797f6df964957da157bc35287",
     9_230_959_146, 9_220_689_496, 939_524_096, "MiniCPM5-15B-A2.5B", "4bit", "Apache-2.0",
     "道具・コード・考える仕事の MoE（有効 2.5B）。文章だけ", (), False),
    ("mlx-mellum2.1-12b-a2.5b", _MLXC + "Mellum2.1-12B-A2.5B-Thinking-6bit", "0c4927ce10ab23ff85db09c5bbede49dbebe1cb1",
     9_880_304_125, 9_873_101_418, 513_802_240, "Mellum2.1 12B A2.5B Thinking", "6bit", "Apache-2.0",
     "コード用の小さい MoE（有効 2.5B）。思考つき・文章だけ", (), False),
    ("mlx-gemma-4-31b", _LMS + "gemma-4-31B-it-MLX-4bit", "6dafa401f876e1a1cfe3b846c9d26312c560d282",
     18_444_444_812, 18_412_016_832, 6_207_569_920, "Gemma 4 31B", "4bit", "Apache-2.0",
     "会話・画像の大きい版。48GB 以上の Mac 向け", _IMAGE, False),
    ("mlx-qwen3.8-27b-8bit", _LMS + "Qwen3.8-27B-MLX-8bit", "241ebb5f1d60b122fd653da658836a55feb9e2b0",
     29_528_178_639, 29_501_218_261, 2_147_483_648, "Qwen3.8-27B", "8bit", "Apache-2.0",
     "コード・長い仕事・画像の高精度版。48GB 以上の Mac 向け", _IMAGE, False),
    ("mlx-qwen4-35b-a3b-6bit", _LMS + "Qwen4-35B-A3B-MLX-6bit", "dfa8277d25d54c21478c56b30eb0a84b2d77ff9a",
     46_047_005_219, 46_009_330_906, 671_088_640, "Qwen4-35B-A3B", "6bit", "Apache-2.0",
     "会話・コードの MoE（有効 3B）の高精度版。64GB 以上の Mac 向け", _IMAGE, False),
    ("mlx-qwen4-35b-a3b-uncensored", "AtomicChat/Qwen4-35B-A3B-Uncensored-MLX-AD-3bit", "2b0061e56a8c382724a0bd681b47ff2903dea741",
     26_971_174_768, 26_950_208_541, 671_088_640, "Qwen4-35B-A3B 無検閲", "AD-3bit", "Apache-2.0",
     "無検閲の会話・コードの MoE。48GB 以上の Mac 向け", _IMAGE, False),
)


def _mlx_entries() -> list[Entry]:
    from app.models_mgmt import mlx, uncensored_whitelist

    rows = []
    for entry_id, repo, revision, total, weights, kv, name, quant, licence, use, tags, recommended in _MLX:
        rows.append(Entry(
            runtime="mlx", id=entry_id, name=f"{name} {quant}", format="safetensors", repo=repo, revision=revision, quantization=quant,
            size_gib=round(total / 1e9, 2), memory_gib=round(mlx.need_bytes(weights, kv) / 1e9, 1), acquire="hf", source="hf",
            group=f"mlx:{entry_id.removeprefix('mlx-')}", group_name=name, label=quant, maker=repo.split("/")[0],
            note=f"ライセンス {licence}。必要なメモリーは重み＋文脈 32,768 の会話の記憶＋計算用", tags=tags, recommended=recommended,
            uncensored=uncensored_whitelist.looks_uncensored(repo), checked=_MLX_CHECKED))
    return rows


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _fallback_detail(memory_gib: float | None, ram: float | None, vram: float | None) -> dict:
    """手の表（本体が読めないとき）の行の根拠は「目安」。RAM と VRAM に分けた量も出す。"""
    from app.models_mgmt import model_fit

    if memory_gib is None:
        return {"fit_basis": model_fit.BASIS_UNKNOWN}
    split = model_fit.judge_by_total(memory_gib, ram, vram, basis=model_fit.BASIS_ESTIMATE)
    return {"fit_basis": model_fit.BASIS_ESTIMATE, "need_vram_gib": split["need_vram_gib"],
            "need_ram_gib": split["need_ram_gib"]}


def _strata_hand_entry(family, quant, ram: float | None, vram: float | None) -> Entry:
    """手の表の 1 行。本体が読めないときと、入っている Strata が古くて本体の目録にまだ無い物に使う。"""
    from app.models_mgmt import strata_catalog

    name = _STRATA_MODEL.get(family.id, (family.short_name, ""))[0]
    reason = strata_catalog.unusable(family.id, quant.id)
    return _with_source(Entry(
        runtime="strata", id=f"{family.id}/{quant.id}", name=f"{name} · {quant.label}",
        format="strata-quant", repo=STRATA_GSQ_REPO if family.id == "qwen" else "",
        quantization=quant.id, size_gib=quant.download_gib, memory_gib=strata_catalog.memory_need(family.id, quant.id),
        uncensored=family.uncensored or quant.uncensored, maker=quant.maker, note=family.note,
        supported=not reason, reason=reason, acquire="runtime", family=family.id,
        group=f"strata:{family.id}", group_name=name, label=quant.label,
        # 判定はダウンロード量でなく必要メモリで 1 か所（strata_catalog.fit。本体の判定と同じ考え）
        fit=_STRATA_FIT.get(strata_catalog.fit(family.id, quant.id, ram or 0.0, vram or 0.0), "unknown"),
        **_strata_need(family.id, quant.id, ram, vram)))


def _strata_need(family: str, quant: str, ram: float | None, vram: float | None) -> dict:
    """手の表から出す、要るメモリの内訳と根拠。GPU と RAM が同じ機械は 1 つの量だけ。"""
    from app.models_mgmt import model_fit, strata_catalog

    need = strata_catalog.memory_need(family, quant)
    if host.unified_memory and need is not None:
        return {"fit_basis": model_fit.BASIS_ESTIMATE, "need_vram_gib": None, "need_ram_gib": need}
    return _fallback_detail(need, ram, vram)


def _strata_entries() -> list[Entry]:
    """Strata 本体の目録（読めなければ手の表）＋第三者の無検閲版。"""
    from app.models_mgmt import model_fit, strata_catalog, strata_live, uncensored_whitelist

    nvidia = strata_catalog.has_nvidia_gpu()
    ram, vram = strata_catalog.machine_gib()
    out: list[Entry] = []
    official: dict[tuple[str, str], Entry] = {}
    live = None
    try:
        live = strata_live.rows()
    except Exception:  # noqa: BLE001 - 目録の表示で止まらない（手の表へ戻る）
        logger.warning("Strata の目録を読めませんでした。手の表を使います", exc_info=True)
    if live:
        for row in live:
            family = str(row["family"])
            if family == strata_flash.FAMILY:
                continue  # Flash は確認済みの配布元だけを手の表から出す
            if row.get("offered") is False or row.get("custom"):
                continue                                    # 提供の終わった量子化・自分のビルドは出さない
            if not strata_catalog.visible(family, nvidia):
                continue                                    # NVIDIA だけの系列
            quant = str(row["model"]).casefold()
            if not strata_catalog.quant_visible(family, quant, nvidia):
                continue        # 目録が知っていて出さない行（提供を終えた・NVIDIA の要る・白名単の外の無検閲）。知らない行は従来どおり出す
            name, _desc = _STRATA_MODEL.get(family, (str(row.get("family_title") or family), ""))
            tags = tuple(t for t, on in (("画像も読む", row.get("images")), ("試験的", row.get("experimental"))) if on)
            fit_value, disk_short = _strata_row_fit(row)
            known_row = strata_catalog.get_quant(family, quant)
            if known_row is None and uncensored_whitelist.looks_uncensored(f"{quant} {row.get('about')} {row.get('credit')}"):
                continue                                    # 手の表に無い無検閲は、作り手を白名単で確かめるまで出さない
            # 入れてある行は本体が download_gb=0 を返す。手の表に値があればそれを使う（無ければ「未確認」のまま）。
            download = float(row.get("download_gb") or 0) or (known_row.download_gib if known_row else None) or None
            entry = Entry(
                runtime="strata", id=f"{family}/{quant}", name=f"{name} · {row['model']}", format="strata-quant",
                repo=STRATA_GSQ_REPO if family == "qwen" else "", quantization=quant,
                size_gib=download, memory_gib=float(row.get("memory_gb") or 0) or None,
                supported=strata_catalog.is_valid(family, quant), note=str(row.get("about") or ""),
                acquire="runtime", family=family, group=f"strata:{family}", group_name=name, label=str(row["model"]),
                fit=fit_value, recommended=bool(row.get("recommended")), tags=tags,
                fit_basis=model_fit.BASIS_RUNTIME if fit_value != "unknown" else model_fit.BASIS_UNKNOWN,
                need_vram_gib=_num(row.get("need_vram_gb")), need_ram_gib=_num(row.get("need_ram_gb")),
                disk_short=disk_short, update=bool(row.get("update")), update_hint=str(row.get("update_hint") or ""))
            if known_row is not None and known_row.uncensored:
                entry = replace(entry, uncensored=True, maker=known_row.maker)     # 白名単の作り手の無検閲だけがここへ来る
            if known_row is not None and host.unified_memory:
                # 本体の判定は SSD から読む分も「載る」に数える（32GB に 224GB の DeepSeek も fits）。Mac は手の表の置く量で決める
                entry = replace(entry, memory_gib=known_row.metal_gb,
                                fit=_STRATA_FIT[strata_catalog.fit(family, quant, ram or 0.0)], **_strata_need(family, quant, ram, vram))
            entry = _with_source(entry)
            out.append(entry)
            official[(family, quant)] = entry
    for family in strata_catalog.families():
        if not strata_catalog.visible(family.id, nvidia) or family.manual:
            continue
        for quant in family.quantizations:
            if (family.id, quant.id) in official or not strata_catalog.quant_visible(family.id, quant.id, nvidia):
                continue                                    # 提供を終えた行・NVIDIA の要る行・白名単の外の無検閲
            if live and family.id != strata_flash.FAMILY and not strata_catalog.needs_update(family.id, quant.id):
                continue                                    # 今の本体が出していない物は出さない
            entry = _strata_hand_entry(family, quant, ram, vram)
            out.append(entry)
            official[(family.id, quant.id)] = entry
    for entry_id, family, quant, repo, files, gb, maker in _STRATA_UNCENSORED:
        base = official.get((family, quant))
        if base is None:
            continue                                        # 本体に同じ量子化が無い（この PC で出ない系列）
        out.append(Entry(
            runtime="strata", id=entry_id, name=f"{base.group_name} 無検閲 · {base.label}", format="gguf", repo=repo,
            quantization=quant.upper(), size_gib=gb,
            memory_gib=base.memory_gib, uncensored=True, acquire="hf", source="hf", family=family, files=files,
            group=base.group, group_name=base.group_name, label=base.label, maker=maker, fit=base.fit,
            tags=base.tags, checked=_STRATA_UNCENSORED_CHECKED, fit_basis=base.fit_basis,
            need_vram_gib=base.need_vram_gib, need_ram_gib=base.need_ram_gib, disk_short=base.disk_short))
    return out


def _maya_reason(item: dict) -> str:
    """Maya の probe の行が取得・登録できない理由（利用者向け・短く）。取れる行は空。

    maya_s.py の取得の拒否（multi_repo・error・blockers・folder_error・未公開）と同じ条件を、押す前に見せる。
    """
    if item.get("multi_repo"):
        return "ファイルが複数の repo にあるため、この画面からは取得できません"
    if item.get("error"):
        return "この量子化の情報を Maya から読めません"
    blockers = [str(b) for b in item.get("blockers") or [] if b]
    if blockers:
        return "; ".join(blockers)[:160]
    if item.get("folder_error"):
        return str(item["folder_error"])[:160]
    if item.get("published", True) is False or float(item.get("size_gb") or 0) <= 0:
        return "まだ公開されていません"
    return ""


def _maya_entries() -> list[Entry]:
    """Maya 本体の probe（量子化・大きさ・必要メモリ・登録済み）。読めなければ空（画面は「読めない」と出す）。

    probe は subprocess で重いので maya_s.catalog_cached（6 時間・失敗は 10 分は試さない）を通す。
    """
    from app.models_mgmt import maya_s, model_fit

    try:
        if not maya_s.installed():
            return []
        data = maya_s.catalog_cached()
    except Exception:  # noqa: BLE001 - 目録の表示で止まらない
        logger.warning("Maya の目録を読めませんでした", exc_info=True)
        return []
    memory = data.get("memory") or {}
    capacity = float(memory.get("ram_gb") or 0) + float(memory.get("vram_gb") or 0)
    out = []
    for item in data.get("quants") or []:
        model = str(item.get("model") or "")
        tier = str(item.get("tier") or "")
        need = item.get("memory_gb")
        fit, basis, need_vram, need_ram = "unknown", model_fit.BASIS_UNKNOWN, None, None
        if isinstance(need, (int, float)) and capacity:
            # Maya は使うエキスパートを GPU と RAM に置き、残りを SSD から読む: 超えても動くが遅い（「載らない」とは言わない）。
            # 必要メモリと機械の RAM・VRAM は Maya 自身の probe の値（ランタイムの判定）。
            split = model_fit.judge_by_total(float(need), float(memory.get("ram_gb") or 0), float(memory.get("vram_gb") or 0),
                                             headroom_gib=MAYA_HEADROOM_GB)
            fit = "fits" if split["fit"] == "fits" else "slow"
            basis, need_vram, need_ram = split["basis"], split["need_vram_gib"], split["need_ram_gib"]
        reason = _maya_reason(item)
        out.append(Entry(
            runtime="maya", id=str(item["setup_id"]), name=f"{model} · {tier}", format="maya-quant",
            repo=str(item.get("repo") or ""), quantization=str(item.get("quant") or tier),
            size_gib=float(item.get("size_gb") or 0) or None, memory_gib=float(need) if isinstance(need, (int, float)) else None,
            uncensored="derisked" in str(item["setup_id"]), supported=not reason,
            note=reason, reason=reason, acquire="maya", family=str(item.get("family") or ""),
            group=f"maya:{model.casefold()}", group_name=model, label=tier, fit=fit,
            registered=str(item.get("registered") or ""), folder_name=str(item.get("folder_name") or ""),
            recommended=bool(item.get("recommended")), fit_basis=basis, need_vram_gib=need_vram,
            need_ram_gib=need_ram))
    return out


def _raw_entries(runtime: str) -> list[Entry]:
    if runtime == "radiance":
        return _radiance_entries()
    if runtime == "sly-radiance":
        return _sly_entries()
    if runtime == "strata":
        return _strata_entries()
    if runtime == "maya":
        return _maya_entries()
    if runtime == "llama":
        return _llama_entries()
    if runtime == "mlx":
        return _mlx_entries()
    if runtime == "splash":
        from app.models_mgmt import splash_catalog

        return splash_catalog.entries()
    return []


def entries_for(runtime: str) -> list[Entry]:
    """目録の行。無検閲の行は作り手（repo の先頭）が白名単にあるものだけ（2026-12-05 利用者）。"""
    from app.models_mgmt import uncensored_whitelist

    return [e for e in _raw_entries(runtime) if uncensored_whitelist.allowed(uncensored=e.uncensored, repo=e.repo or e.maker)]   # repo の無い行（Strata 本体の取得）は作り手で照合


def get_entry(runtime: str, entry_id: str) -> Entry | None:
    return next((e for e in entries_for(runtime) if e.id == entry_id), None)


def fit_detail(entry: Entry, ram_gib: float | None, vram_gib: float | None) -> dict:
    """載るかの判断とその根拠。順: ランタイムの判定（Strata の verdict・Maya の probe）→ 実測 → 目安（大きさから）→ 不明。
    RAM と VRAM は分けて返す（need_vram_gib・need_ram_gib）。"""
    from app.models_mgmt import model_fit

    if entry.kind != "model" or not entry.supported:
        return {"fit": "unknown", "basis": model_fit.BASIS_UNKNOWN, "need_vram_gib": None, "need_ram_gib": None}
    if entry.fit and entry.fit_basis in (model_fit.BASIS_RUNTIME, model_fit.BASIS_ESTIMATE):
        return {"fit": entry.fit, "basis": entry.fit_basis, "need_vram_gib": entry.need_vram_gib,
                "need_ram_gib": entry.need_ram_gib}
    if entry.fit:        # 根拠の無い従来の行は値だけを通す
        return {"fit": entry.fit, "basis": entry.fit_basis or model_fit.BASIS_UNKNOWN,
                "need_vram_gib": entry.need_vram_gib, "need_ram_gib": entry.need_ram_gib}
    if entry.registered:
        measured = model_fit.measured_bytes({"runtime": entry.runtime if entry.runtime != "maya" else "maya-s",
                                             "alias": entry.registered})
        if measured is not None and vram_gib:
            gib = round(measured / model_fit.GIB, 1)
            return {"fit": "fits" if gib <= vram_gib else "slow", "basis": model_fit.BASIS_MEASURED,
                    "need_vram_gib": gib, "need_ram_gib": None}
    if entry.runtime == "radiance" and entry.memory_gib:
        # PLE をディスクに置く前提の目安（README の est. VRAM）。KV は含むので余裕の 1.15 倍は掛けない
        return model_fit.judge_by_size(entry.memory_gib, ram_gib, vram_gib, margin=1.0)
    if entry.runtime == "mlx" and entry.memory_gib:
        # MLX は全部を GPU から見えるメモリーに置く。あふれた分を遅い方へ逃がせないので、載るか載らないかだけ
        judged = model_fit.judge_by_size(entry.memory_gib * 1e9 / model_fit.GIB, None, vram_gib, margin=1.0)
        return {**judged, "need_vram_gib": None if judged["fit"] == "unknown" else entry.memory_gib, "need_ram_gib": None}
    return model_fit.judge_by_size(entry.size_gib, ram_gib, vram_gib)


def refusal(entry: Entry) -> str:
    """取得を断る理由（この OS で使えない・メモリーに載らない）。取得できるなら空。"""
    from app.models_mgmt import model_fit

    if reason := unavailable(entry.runtime):
        return reason
    if entry.runtime not in ("mlx", "splash") or _fit_for(entry, None, model_fit.machine()["vram_total"] / model_fit.GIB) != "no":
        return ""
    return f"この Mac のメモリーでは動きません（約 {entry.memory_gib:.0f}GB 必要です）"


def _fit_for(entry: Entry, ram_gib: float | None, vram_gib: float | None) -> str:
    """載るかの目安（画面の PC に載るか）。根拠つきの詳細は fit_detail。"""
    return fit_detail(entry, ram_gib, vram_gib)["fit"]


def fit_by_size(size: float | None, ram: float | None, vram: float | None) -> str:
    """Radiance・Sly は重みを GPU に置く: 大きさ×1.15 が VRAM に収まれば載る、RAM と合わせて収まれば遅い。"""
    from app.models_mgmt import model_fit

    return model_fit.judge_by_size(size, ram, vram)["fit"]


def _installed(runtime: str) -> bool:
    try:
        if runtime == "llama":
            from app.models_mgmt import llama

            return bool(llama.installed_backends())
        if runtime == "radiance":
            from app.models_mgmt import radiance

            return radiance.installed()
        if runtime == "sly-radiance":
            from app.models_mgmt import sly_radiance

            return sly_radiance.installed()
        if runtime == "strata":
            from app.models_mgmt import strata

            return strata.installed()
        if runtime == "maya":
            from app.models_mgmt import maya_s

            return maya_s.installed()
        if runtime == "mlx":
            from app.models_mgmt import mlx

            return mlx.installed()
        if runtime == "splash":
            from app.models_mgmt import splash

            return splash.installed()
    except Exception:  # noqa: BLE001 - 目録の表示で止まらない
        return False
    return False


# ---------------------------------------------------------------- 系列ごとのまとめ（画面の 1 枚のカード）

def _description(runtime: str, first: Entry) -> str:
    if runtime == "strata":
        return _STRATA_MODEL.get(first.family, ("", ""))[1]
    if runtime == "maya":
        return _MAYA_MODEL.get(first.group_name, "")
    if runtime == "radiance":
        return _RADIANCE_MODEL.get(first.group, "")
    if runtime == "sly-radiance" and first.kind == "drafter":
        return "Qwen3.8-27B のどの量子化とも組める先読みのモデル"
    if runtime == "mlx":
        return next((row[9] for row in _MLX if row[0] == first.id), "")
    if runtime == "splash":
        from app.models_mgmt import splash_catalog

        return splash_catalog.description(first.id)
    return ""


def models_for(runtime: str, ram: float | None, vram: float | None, entries: list[Entry] | None = None) -> list[dict]:
    """ランタイムの目録を系列ごとにまとめる（画面の 1 枚のカード → 検閲あり／無検閲 → 量子化）。"""
    groups: dict[str, list[Entry]] = {}
    for entry in (entries if entries is not None else entries_for(runtime)):
        groups.setdefault(entry.group or entry.id, []).append(entry)
    out = []
    for index, (key, group) in enumerate(groups.items()):
        variants = []
        for entry in group:
            detail = fit_detail(entry, ram, vram)
            variants.append({
                "id": entry.id, "label": entry.label or entry.quantization or "標準", "quantization": entry.quantization,
                "acquire": entry.acquire if entry.supported else "none",
                "size_gib": entry.size_gib, "memory_gib": entry.memory_gib, "fit": detail["fit"],
                "fit_basis": detail["basis"], "need_vram_gib": detail["need_vram_gib"], "need_ram_gib": detail["need_ram_gib"],
                "disk_short": entry.disk_short, "update": entry.update, "update_hint": entry.update_hint,
                "supported": entry.supported,
                # 使えない理由は利用者向けの文だけ（開発者のメモはカードの note_expert へ）
                "reason": "" if entry.supported else (entry.reason or "このランタイムではまだ使えません"),
                "repo": entry.repo, "format": entry.format, "kind": entry.kind, "family": entry.family,
                "files": list(entry.files), "state": "registered" if entry.registered else "available",
                "registered": entry.registered, "folder_name": entry.folder_name,
                "uncensored": entry.uncensored, "maker": entry.maker, "recommended": entry.recommended,
                "note": entry.hint,
            })
        first = group[0]
        sizes = [v["size_gib"] for v in variants if v["size_gib"] is not None]
        notes = list(dict.fromkeys(e.note for e in group if e.note))
        tags = list(dict.fromkeys(t for e in group for t in e.tags))
        out.append({
            "id": key, "name": first.group_name or first.name, "description": _description(runtime, first),
            "note_expert": " / ".join(notes)[:600], "tags": tags,
            "uncensored": all(v["uncensored"] for v in variants),
            "has_uncensored": any(v["uncensored"] for v in variants),
            "has_censored": any(not v["uncensored"] for v in variants),
            "gated": False, "kind": first.kind,
            "recommended": any(v["recommended"] for v in variants),
            "recommended_variant": next((v["id"] for v in variants if v["recommended"]), ""),
            "size_min_gib": min(sizes) if sizes else None, "size_max_gib": max(sizes) if sizes else None,
            "variants": variants, "_order": index,
        })
    # 本体がおすすめを出さないとき（この PC の判定が無い・手の表）は、Strata の標準（GSQ-RCO の Qwen3.8-Flash-Next）。
    # それが載らず出ていない機械（メモリの小さい Mac）では Muse
    if runtime == "strata" and not any(m["recommended"] for m in out):
        shown = {m["id"]: m for m in out}
        if standard := shown.get("strata:qwen") or shown.get("strata:glimmer"):
            standard["recommended"] = True
    # おすすめ → 載るものがある → 本体の目録の順
    out.sort(key=lambda m: (not m["recommended"], not any(v["fit"] == "fits" for v in m["variants"]), m["_order"]))
    for item in out:
        item.pop("_order")
    return out


def _room() -> dict | None:
    """いまモデルに使える量と、この機械の上限（GB。目録の「メモリ」と同じ 10^9 の単位）。読めなければ None。"""
    from app.models_mgmt import vram_gate

    room = vram_gate.room_bytes()
    return {"free_gb": round(room[0] / 1e9, 1), "limit_gb": round(room[1] / 1e9, 1)} if room else None


def api_payload() -> dict:
    """GET /api/v1/models/catalog の本体（同期処理なので endpoint は def にする）。"""
    from app.models_mgmt import model_fit

    machine = model_fit.machine()
    ram = round(machine["ram_total"] / model_fit.GIB, 1) or None      # RAM は /proc/meminfo の MemTotal
    vram = round(machine["vram_total"] / model_fit.GIB, 1) or None
    try:
        from app.models_mgmt import libraries

        download_root = str(libraries.default_models_dir())
    except Exception:  # noqa: BLE001 - 置き場が読めなくても目録は出す（Maya の取得だけ押せない）
        download_root = ""
    def download_root_of(runtime: str) -> str:
        if runtime != "splash":
            return download_root
        from app.models_mgmt import splash, splash_catalog

        return str(splash_catalog.hf_home()) if splash.installed() else ""

    blocks = []
    for spec in host_runtimes():
        reason = unavailable(spec["id"])
        entries = [] if reason else entries_for(spec["id"])       # 1 回だけ作る（Maya の probe は重い）
        rows = []
        for entry in entries:
            detail = fit_detail(entry, ram, vram)
            row = entry.api_row(detail["fit"])
            row.update(fit_basis=detail["basis"], need_vram_gib=detail["need_vram_gib"], need_ram_gib=detail["need_ram_gib"])
            rows.append(row)
        blocks.append({
            "id": spec["id"], "name": spec["name"], "installed": _installed(spec["id"]), "notice": spec.get("notice", ""),
            "formats": list(spec["formats"]), "acquire": spec["acquire"], "entries": rows,
            "models": models_for(spec["id"], ram, vram, entries), "download_root": download_root_of(spec["id"]),
            **({"summary": spec["summary"]} if spec["summary"] else {}), **({"unavailable": reason} if reason else {}),
            **({"room": _room()} if spec["id"] in ("mlx", "splash") else {}),
        })
    return {"runtimes": blocks, "hardware": {"ram_total_gib": ram, "vram_total_gib": vram,
                                                 "ram_available_gib": round(machine["ram_available"] / model_fit.GIB, 1) or None}}
