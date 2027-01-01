"""Splash（Apple シリコンの Mac）のモデルの目録と、目録からの取得。

取得は、ほかのランタイムと同じ通り道（hf.fetch: 続きから・大きさ・sha256・マルウェアの検査・空きの確認・外への通信の守り）を使う。違うのは置き場だけ:
  1. 足りないファイルだけを models/hf/.aonexis/<行の id>/ へ取り、照合する（ここまでは、Splash が動いていてもよい）
  2. Splash が止まっている間に、Hugging Face のキャッシュの形（blobs・snapshots・refs）へ移す。もうある物は書き替えない
  3. Splash の「準備」（models.py prepare）を通信なしで動かし、起動に使う組み立てを作らせる
起動も準備も、目録に書いた版（commit）を指定する。指定しないと、Splash は、前に入れた版をオフラインで使い続ける。版ごとに組み立てが分かれるので、
前の版とその登録はそのまま残る。大きさと sha256 は Hugging Face の API、必要なメモリーは GGUF の頭の部分（2027-01-01）。選び方と根拠は
docs/research-mac-llm-runtimes.md。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.models_mgmt import hf, splash, vram_gate

logger = logging.getLogger("control_deck.splash")

CHECKED = "2027-01-01"
KEEP_GIB = 3                     # 重みのほかに要る量（会話の記憶と作業領域）の目安
WAIT_SECONDS = 5.0               # Splash が止まるのを待つ間の、見る間隔
PREPARE_LIMIT_SECONDS = 2 * 3600
STOP_TO_CONTINUE = "取得できました。Splash を止めると、続き（モデルの準備）を自動で進めます"


@dataclass(frozen=True)
class File:
    path: str
    size: int
    digest: str                  # 64 桁は sha256。40 桁は git の blob の sha1（小さいファイル）。キャッシュの blobs の名前と同じ


@dataclass(frozen=True)
class Source:
    repo: str
    commit: str
    files: tuple[File, ...]


@dataclass(frozen=True)
class Model:
    id: str
    family: str
    variant: str
    source: Source
    draft: Source                # 先読みのモデル。Splash は、どのモデルにもこれを組み合わせる
    weights: float               # GPU に置く重み（GiB。SSD から読む PLE の表を除く）
    experts: float               # そのうち専門家の層。載らない分は SSD から読める（0 は、全部を載せる密なモデル）
    draft_gib: float
    licence: str
    note: str = ""
    min_version: str = ""        # これより古い Splash では動かない

    @property
    def name(self) -> str:
        """Splash でのモデルの名前。"""
        return f"{self.source.repo}:{self.variant}"


_FAMILIES = {
    "qwen4": ("Qwen4-35B-A3B", "会話・コード・道具の MoE（有効 3B）"),
    "qwen38": ("Qwen3.8-27B", "コード・長い仕事。全部をメモリーに置く"),
    "qwen36": ("Qwen3.6-35B-A3B", "速さを優先する会話の MoE（有効 3B）"),
    "inkling": ("Inkling-2-Mini", "会話の MoE。Qwen とは別の系統"),
    "bonsai": ("Ternary Bonsai 2.5 27B", "27B を 2bit まで小さくした版。ほかのアプリと並べて使いやすい"),
    "muse": ("Muse Glimmer 1.5", "道具・コード。全部をメモリーに置く"),
    "nemochonk": ("NemoChonk Nano 95B", "会話の大きい MoE（有効 7B）。試験版"),
}
RECOMMENDED = "splash-qwen4-35b-a3b-ud-q4-k-m"

_QWEN4_DRAFT = Source("incoai/Qwen4-35B-A3B-DFlash2", "c57d1bbcaafd9d1f76926faeec721d46328d4272", (
    File("config.json", 2_072, "b2daeb1fd1a7ba4cd3949be7a999338747fe97ee"),
    File("model.safetensors", 790_326_328, "9b707b7f542bedc150929ccaa303f1d9a86214d9ea8dabdb24f09189373881a1"),
))
_QWEN38_DRAFT = Source("incoai/Qwen3.8-27B-DFlash2", "d66211060e653c1629d7570274dc1460eff0a71f", (
    File("config.json", 1_239, "79279cc5665bced6f3cdaa2095a2ffe819497b2e"),
    File("model.safetensors", 3_848_817_896, "67fc76d68dc5a9415511a4f394ef744d67510cd20e93b37cc2cc7d28e4bab65c"),
))
_QWEN36_DRAFT = Source("incoai/Qwen3.6-35B-A3B-DFlash2", "16e70c84c925519c27cbb3b5874709d081820ce6", (
    File("config.json", 1_291, "8608b21225ca5368677b627f61eb2441c572e875"),
    File("model.safetensors", 1_052_513_456, "d1f16c0ff85afbe6166fabfae998af3ec16fa11da87da4391b5e0e0a7c796a4d"),
))
_INKLING_DRAFT = Source("incoai/Inkling-2-Mini-DFlash2", "4f9088ea66c21f2b99ed657d1941c306b03e84d2", (
    File("config.json", 1_311, "757cd692eced9a0d8a23f13462fa9e4313f4524a"),
    File("model.safetensors", 989_975_616, "217980ab00d116693fa5946df7bbfd967caf5fac1f529afd541fbd470ddb54ee"),
))
_MUSE_DRAFT = Source("meta-models/Muse-Glimmer-1.5-30B-assistant", "f8417c127ef82fd30337acd210ea2a89c9f9f65c", (
    File("config.json", 1_173, "243fe24c7aef7599f28188d6f3226f8e83a8742b"),
    File("model.safetensors", 5_544_328_424, "8efd4ed1bdafd9f0b606a58a5c6d7fe36ae56cc0b64989140a0c5f1a8cbeecfa"),
))
_NEMOCHONK_DRAFT = Source("tlwu/NemoChonk-Nano-95B-A7B-DFlash2", "9ab9d4aa5aa89e631f4f2e8b640e96e03943abd6", (
    File("config.json", 1_234, "0fe04eac3c148445bcd13c8a433a2bc02abe501b"),
    File("model.safetensors", 1_119_685_744, "928390b772c95b052c76b27d497ac7e5ba568f4556c11dc439517a38f58bcf53"),
))

MODELS: tuple[Model, ...] = (
    Model("splash-qwen4-35b-a3b-ud-q4-k-m", "qwen4", "UD-Q4_K_M", Source("unsloth/Qwen4-35B-A3B-GGUF", "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda", (
        File("UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf", 23_664_328_800, "d37d19099ff3c2eebc58c0bea9e0919fb4a1a4697d61e6081660762489b5f433"),
        File("UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf", 11_520_258_240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
    )), _QWEN4_DRAFT,
          weights=22.03, experts=19.28, draft_gib=0.74, licence="Apache-2.0", note="公式: 24GB の M6 で 57〜72 tok/s"),
    Model("splash-qwen4-35b-a3b-ud-q2-k-xl", "qwen4", "UD-Q2_K_XL", Source("unsloth/Qwen4-35B-A3B-GGUF", "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda", (
        File("UD-Q2_K_XL/Qwen4-35B-A3B-UD-Q2_K_XL-00001-of-00002.gguf", 16_161_538_144, "ba1ed0ef5fb65487e798b3cda07960e525329a6de4f99370507962f0cf124e70"),
        File("UD-Q2_K_XL/Qwen4-35B-A3B-UD-Q2_K_XL-00002-of-00002.gguf", 11_520_258_240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
    )), _QWEN4_DRAFT,
          weights=15.04, experts=12.78, draft_gib=0.74, licence="Apache-2.0", note="ほかのアプリと並べて使う軽い版"),
    Model("splash-qwen4-35b-a3b-ud-q4-k-xl", "qwen4", "UD-Q4_K_XL", Source("unsloth/Qwen4-35B-A3B-GGUF", "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda", (
        File("UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", 25_096_552_544, "a890a0e126b81d9718d67d35f848c6e92d63d25e34984d4d2d663cedb40fd9ce"),
        File("UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf", 11_520_258_240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
    )), _QWEN4_DRAFT,
          weights=23.36, experts=20.44, draft_gib=0.74, licence="Apache-2.0", note="2026-12-28 に量子化し直された版。実測は、この前の版"),
    Model("splash-qwen3.8-27b-ud-iq4-xs", "qwen38", "UD-IQ4_XS", Source("unsloth/Qwen3.8-27B-GGUF", "4af51b3542f775b0a8e4b310bfb3f17e01c306c9", (
        File("Qwen3.8-27B-UD-IQ4_XS.gguf", 14_352_911_264, "4b194b34ecec99fdfb74caef84445ccd01c987de87d96ae8ca50dc434b4b0a38"),
    )), _QWEN38_DRAFT,
          weights=13.36, experts=0, draft_gib=3.58, licence="Apache-2.0", note="32GB に載る範囲で精度が高い版"),
    Model("splash-qwen3.8-27b-ud-iq3-xxs", "qwen38", "UD-IQ3_XXS", Source("unsloth/Qwen3.8-27B-GGUF", "4af51b3542f775b0a8e4b310bfb3f17e01c306c9", (
        File("Qwen3.8-27B-UD-IQ3_XXS.gguf", 10_934_860_704, "c0b7c3038681ed2e3040456c1dd45f9858b6c2290bed172c70388a94874f3eee"),
    )), _QWEN38_DRAFT,
          weights=10.17, experts=0, draft_gib=3.58, licence="Apache-2.0", note="公式: 24GB の M6 で 43.5 tok/s"),
    Model("splash-qwen3.6-35b-a3b-ud-q2-k-xl", "qwen36", "UD-Q2_K_XL", Source("unsloth/Qwen3.6-35B-A3B-GGUF", "a483e9e6cbd595906af30beda3187c2663a1118c", (
        File("Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf", 12_290_628_576, "96b9c0af5c77a4ecaabe3983175112b5ece763261c1ece12b2494b692a70dad7"),
    )), _QWEN36_DRAFT,
          weights=11.44, experts=9.8, draft_gib=0.98, licence="Apache-2.0", note="公式: 24GB の M6 で 145 tok/s"),
    Model("splash-inkling-2-mini-ud-q4-k-m", "inkling", "UD-Q4_K_M", Source("unsloth/Inkling-2-Mini-GGUF", "8078d149286eec7193795413b9e0643da6d11fa1", (
        File("Inkling-2-Mini-UD-Q4_K_M.gguf", 16_610_544_608, "78fcedcf93c5d1bfe83e225513b71392bb52259be0eaa5f8899c856a2e5834ae"),
    )), _INKLING_DRAFT,
          weights=15.46, experts=13.76, draft_gib=0.92, licence="Apache-2.0", note="公式の目安は 36GB の Mac"),
    Model("splash-bonsai-2.5-27b-pq2-0", "bonsai", "PQ2_0", Source("prism-ml/Ternary-Bonsai-2.5-27B-GGUF", "28a7093cc25bc151cc2b284c5570f12ce343fdcf", (
        File("Ternary-Bonsai-2.5-27B-PQ2_0.gguf", 7_253_354_848, "103a11c94324029d8bae3f8152f30bba414730064cfb77438f8589db72e1aa85"),
    )), _QWEN38_DRAFT,
          weights=6.74, experts=0, draft_gib=3.58, licence="Apache-2.0", note="密な 27B でいちばん小さい"),
    Model("splash-muse-glimmer-1.5-30b-int4-q4-k", "muse", "INT4-Q4_K", Source("meta-models/Muse-Glimmer-1.5-30B-GGUF", "916bf4e6737f6e99751310a7d4c569f21da516aa", (
        File("Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf", 15_686_273_440, "ded20b3bb3e98b9872a53e6e4c59b4b2e4c77d793c9559ac5c534d415addeb91"),
    )), _MUSE_DRAFT,
          weights=14.6, experts=0, draft_gib=5.16, licence="Apache-2.0", note=""),
    Model("splash-nemochonk-nano-95b-a7b-ud-iq2-xxs", "nemochonk", "UD-IQ2_XXS", Source("unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF", "230bd63684ec5070de38c6feecec8ce2767de429", (
        File("NemoChonk-Nano-95B-A7B-Preview-UD-IQ2_XXS.gguf", 26_760_020_512, "72a642e0b534291b6af359d08813d31d674d33cd0c5312ee035c0dc081b55839"),
    )), _NEMOCHONK_DRAFT,
          weights=24.9, experts=21.7, draft_gib=1.04, licence="mistral-5-ecosystem-open-weight-license", min_version="1.9.3", note="公式: 24GB の M6 で 50〜60 tok/s。中国語の長文で堂々巡りする例がある"),
    Model("splash-qwen4-35b-a3b-uncensored-ud-q4-k-m", "qwen4", "UD-Q4_K_M", Source("SC117/Qwen4-35B-A3B-abliterated-UD-GGUF", "b54d403283ee53ad944207ef271b902c9ee4799e", (
        File("UD-Q4_K_M/Qwen4-35B-A3B-abliterated-UD-Q4_K_M-00001-of-00002.gguf", 23_664_328_800, "93808e18f16e4b34ed3a40d016f1eaa4464e520ccc4b247cba1d842d71137f4a"),
        File("UD-Q4_K_M/Qwen4-35B-A3B-abliterated-UD-Q4_K_M-00002-of-00002.gguf", 11_520_258_240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
    )), _QWEN4_DRAFT,
          weights=22.03, experts=19.28, draft_gib=0.74, licence="Apache-2.0", note="主力の版と同じ構造"),
    Model("splash-inkling-2-mini-uncensored-ad-q4-k", "inkling", "AD-Q4_K", Source("AtomicChat/Inkling-2-Mini-Uncensored-GGUF", "4b457daad93cca8209d082d2fd50b6e09849460a", (
        File("Inkling-2-Mini-Uncensored-AD-Q4_K.gguf", 16_525_559_776, "36e99f1f56ca33cb356f19d7e3822938f65af1cde978ad13170238928d4c955f"),
    )), _INKLING_DRAFT,
          weights=15.38, experts=13.76, draft_gib=0.92, licence="Apache-2.0", note=""),
)


# ---- 目録の行 --------------------------------------------------------------------------------

def _known(name: str) -> Model | None:
    """Splash での名前（版つきも）か、目録の行の id から。"""
    plain = name.partition("@")[0]
    return next((model for model in MODELS if name == model.id or plain == model.name), None)


def memory_limit(model: Model) -> tuple[int, str]:
    """（勧めるメモリーの上限 GB, 載るか）。

    全部を載せるモデルは、重みと会話の記憶が入る大きさ。MoE は、専門家の層を SSD から読めるので、既定の上限から始める（大きくするほど速い）。"""
    most, small = splash.most_bytes(), int(splash.DEFAULT_MAX_MEMORY[:-1])
    sizes = [size for size in splash.MEMORY_SIZES if most is None or size * vram_gate.GIB <= most]
    whole = model.weights + model.draft_gib + KEEP_GIB
    want = next((size for size in splash.MEMORY_SIZES if size >= whole), splash.MEMORY_SIZES[-1])
    if model.experts:
        floor = whole - model.experts
        want = min(want, small)
        want = max((size for size in sizes if floor <= size <= want), default=want)
    if most is None:
        return want, "unknown"
    if want not in sizes:
        return want, "no"
    return want, "tight" if not model.experts and want == sizes[-1] else "fits"


def suggested_memory(name: str) -> str:
    """このモデルの登録に勧める、メモリーの上限。目録に無いモデルは既定。"""
    model = _known(name)
    return f"{memory_limit(model)[0]}G" if model else splash.DEFAULT_MAX_MEMORY


def version_problem(name: str) -> str:
    """入っている Splash が古くて動かせないときの理由。動かせるなら空。"""
    model, release = _known(name), splash._release()  # noqa: SLF001 - 同じランタイムの部品
    if model is None or release is None or not model.min_version or _numbers(release[2]) >= _numbers(model.min_version):
        return ""
    return f"Splash {model.min_version} 以降が要ります（入っているのは {release[2]}）。Splash を {model.min_version} 以降へ更新してください"


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _hint(model: Model, fit: str) -> str:
    if model.experts:
        return "載らない分は SSD から読む。メモリーの上限を上げるほど速い"
    return "全部をメモリーに置く" + ("。ほかのアプリに残る分が少ない" if fit == "tight" else "")


def entries() -> list:
    """目録の行（runtime_catalog.Entry）。Splash の無い機械では空。"""
    from app.models_mgmt import uncensored_whitelist
    from app.models_mgmt.runtime_catalog import Entry

    if not splash.installed():
        return []
    rows = []
    for model in MODELS:
        name, _use = _FAMILIES[model.family]
        uncensored = uncensored_whitelist.looks_uncensored(model.source.repo)
        limit, fit = memory_limit(model)
        reason = version_problem(model.id)
        files = (*model.source.files, *model.draft.files)
        rows.append(Entry(
            runtime=splash.RUNTIME, id=model.id, name=f"{name}{' 無検閲' if uncensored else ''} {model.variant}", repo=model.source.repo,
            revision=model.source.commit, quantization=model.variant, size_gib=round(sum(file.size for file in files) / 1e9, 1), memory_gib=limit,
            uncensored=uncensored, acquire="hf", source="hf", files=tuple(file.path for file in model.source.files), supported=not reason, reason=reason,
            group=f"splash:{model.family}", group_name=name, label=model.variant, maker=model.source.repo.split("/")[0], fit=fit,
            fit_basis="unknown" if fit == "unknown" else "estimate", recommended=model.id == RECOMMENDED, checked=CHECKED, hint=_hint(model, fit),
            note="。".join(filter(None, (f"{model.variant}（{model.source.repo.split('/')[0]}）: ライセンス {model.licence}", model.note,
                                        f"先読み {model.draft.repo}")))))
    return rows


def description(entry_id: str) -> str:
    model = _known(entry_id)
    return _FAMILIES[model.family][1] if model else ""


def listing(entry_id: str) -> list[dict]:
    """取得するファイル（本体と先読み）。目録に書いた値だけで、通信しない。"""
    model = _known(entry_id)
    return [{"path": file.path, "size": file.size} for source in (model.source, model.draft) for file in source.files] if model else []


def local_state(entry_id: str) -> dict:
    """カードを開いたときに重ねる、手元の状態。local_path は登録に使う名前、download_gib はこれから取る量。"""
    model = _known(entry_id)
    if model is None:
        return {}
    have = installed(model)
    if have is not None:
        alias = next((alias for alias, cfg in splash._read().items() if cfg.get("model") == have["model"]), "")  # noqa: SLF001
        return {"state": "registered" if alias else "downloaded", "local_path": have["model"], "download_gib": 0.0}
    return {"state": "available", "local_path": "",
            "download_gib": round(sum(file.size for source in (model.draft, model.source) for file in source.files
                                      if not _blob(source, file).is_file() and _elsewhere(file) is None) / 1e9, 1)}


def installed(model: Model) -> dict | None:
    """この行の版が、もう使える形で手元にあれば、その行（splash.found_models）。"""
    return next((row for row in splash.found_models() if row["model"].partition("@")[0] == model.name
                 and (row["revision"], row["draft_revision"]) == (model.source.commit, model.draft.commit)), None)


# ---- 置き場 ----------------------------------------------------------------------------------

def hf_home() -> Path:
    release = splash._release()  # noqa: SLF001
    if release is None:
        raise hf.HfError("Splash が見つかりません")
    return release[0] / "models" / "hf"


def _staging(entry_id: str) -> Path:
    return hf_home() / ".aonexis" / entry_id


def _repo_home(source: Source) -> Path:
    return hf_home() / "hub" / f"models--{source.repo.replace('/', '--')}"


def _blob(source: Source, file: File) -> Path:
    return _repo_home(source) / "blobs" / file.digest


def _complete(path: Path, file: File) -> bool:
    return path.is_file() and not path.is_symlink() and path.stat().st_size == file.size


def _elsewhere(file: File) -> Path | None:
    """ほかの repo の同じ中身（名前が中身の sha256）。表や先読みは、いくつもの版で同じ物が使われる。"""
    return next((path for path in (hf_home() / "hub").glob(f"models--*/blobs/{file.digest}") if _complete(path, file)), None)


def _missing(model: Model) -> list[tuple[Source, list[File]]]:
    """これから staging にそろえるファイル。ほかの repo に同じ中身があれば、取らずに固いリンクで持ってくる（照合は取った物と同じに行う）。"""
    staging = _staging(model.id)
    for folder in (staging.parent, staging):
        if folder.is_symlink():
            raise hf.HfError("取得の途中の置き場がリンクになっているため、使えません")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = []
    for source in (model.draft, model.source):
        files = [file for file in source.files if not _complete(_blob(source, file), file)]
        for file in files:
            target = staging / Path(file.path).name
            if not target.exists() and (same := _elsewhere(file)) is not None:
                try:
                    os.link(same, target)
                except OSError:
                    logger.info("同じ中身のファイルをリンクできないので、取得します: %s", target.name)
        if files:
            out.append((source, files))
    return out


def discard(entry_id: str) -> None:
    """取り消し: 取得の途中の置き場を消す。キャッシュへ移した物と、隔離した物には触らない。"""
    model = _known(entry_id)
    if model is None or splash._release() is None:  # noqa: SLF001
        return
    staging = _staging(model.id)
    if not staging.is_symlink() and not staging.parent.is_symlink():
        shutil.rmtree(staging, ignore_errors=True)


def _place(model: Model) -> None:
    """照合の済んだファイルを、Hugging Face のキャッシュの形へ移す。もうある blob・版・refs は書き替えない。refs/main は最後。"""
    staging = _staging(model.id)
    for source in (model.draft, model.source):
        home = _repo_home(source)
        for file in source.files:
            blob, staged = _blob(source, file), staging / Path(file.path).name
            if not _complete(blob, file):
                if not _complete(staged, file):
                    raise hf.HfError(f"取得したファイルがそろっていません: {staged.name}")
                if len(file.digest) == 40 and _git_digest(staged) != file.digest:      # sha256 の物は、取得の後の検査で照合済み
                    staged.unlink()
                    raise hf.HfError(f"中身が目録と合いません: {staged.name}")
                blob.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, blob)
            link = home / "snapshots" / source.commit / file.path
            link.parent.mkdir(parents=True, exist_ok=True)
            target = os.path.relpath(blob, link.parent)
            if not (link.is_symlink() and os.readlink(link) == target):
                fresh = link.with_name(f".{link.name}.aonexis")
                fresh.unlink(missing_ok=True)
                fresh.symlink_to(target)
                os.replace(fresh, link)
    for source in (model.draft, model.source):
        main = _repo_home(source) / "refs" / "main"
        if not main.exists():
            main.parent.mkdir(parents=True, exist_ok=True)
            fresh = main.with_name(".main.aonexis")
            fresh.write_text(source.commit, encoding="utf-8")
            os.replace(fresh, main)
    shutil.rmtree(staging, ignore_errors=True)


def _git_digest(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 - git の blob の名前の決まり


# ---- 取得と準備 --------------------------------------------------------------------------------

def _prepare(model: Model, stop: threading.Event) -> None:
    """Splash の「準備」を、通信なしで 1 回動かす。中断されたら止める（Splash は、できあがった組み立てだけを置く）。"""
    from app.features.part_env import part_env

    release = splash._release()  # noqa: SLF001
    if release is None:
        raise hf.HfError("Splash が見つかりません")
    home = release[1]
    args = [str(home / "python" / "bin" / "python3"), "-I", "-B", str(home / "install" / "models.py"), "--model", model.name,
            "--revision", model.source.commit, "--draft-revision", model.draft.commit, "--language-only", "prepare", "--json-progress"]
    environment = splash._environment()  # noqa: SLF001
    Path(environment["TMPDIR"]).mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(args, env=part_env(**environment, HF_HUB_CACHE=str(hf_home() / "hub")), cwd=environment["TMPDIR"],
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + PREPARE_LIMIT_SECONDS
        try:
            while process.poll() is None:
                if stop.wait(0.2):
                    raise hf.HfError("準備を中断しました")
                if time.monotonic() > deadline:
                    raise hf.HfError("Splash の準備が終わりませんでした")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        output.seek(max(0, output.seek(0, os.SEEK_END) - 65536))
        lines = output.read().decode("utf-8", errors="replace").splitlines()
    if process.returncode:
        raise hf.HfError(f"Splash がモデルを準備できませんでした（{_reason(lines)}）")


def _reason(lines: list[str]) -> str:
    """準備の出力の、最後の失敗の理由。"""
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "error":
            return str(event.get("message"))[:300]
    return next((line.strip()[:300] for line in reversed(lines) if line.strip()), "理由は出ませんでした")


def _install(model: Model, stop: threading.Event) -> bool:
    """置いて、準備する。Splash が動いていれば、何もせず False。"""
    with splash.preparing() as free:
        if free:
            _place(model)
            _prepare(model, stop)
        return free


async def _install_when_stopped(job, model: Model) -> None:
    stop = threading.Event()
    while True:
        work = asyncio.create_task(asyncio.to_thread(_install, model, stop))
        try:
            if await asyncio.shield(work):
                return
        except asyncio.CancelledError:
            stop.set()                       # 別のスレッドは止まらない。Splash の準備を終わらせてから、取り消しを伝える
            await asyncio.wait({work})
            raise
        job.set_progress(STOP_TO_CONTINUE, 0, None)
        await asyncio.sleep(WAIT_SECONDS)
        job.set_progress("モデルを準備しています", 0, None)


async def acquire(job, entry_id: str, *, revision: str, register: dict | None = None) -> dict:
    """目録の 1 行を取得して、登録できる形にする（resume.py の model.hf_download から呼ぶ）。"""
    model = _known(entry_id)
    if model is None or model.source.commit != revision:
        raise hf.HfError("目録の版が変わりました。この取得を取り消してから、もう一度取得してください")
    if reason := await asyncio.to_thread(version_problem, entry_id):
        raise hf.HfError(reason)
    try:
        if await asyncio.to_thread(installed, model) is None:
            missing = await asyncio.to_thread(_missing, model)
            total = sum(file.size for _source, files in missing for file in files)
            done = 0
            for source, files in missing:
                size = sum(file.size for file in files)
                await hf.fetch(job, source.repo, source.commit, [file.path for file in files], _staging(model.id), expected_bytes=size,
                               listed=[{"path": file.path, "size": file.size, "lfs": {"oid": file.digest}} for file in files],
                               before=done, total=total, recheck=True)
                done += size
            job.set_progress("モデルを準備しています", 0, None)
            await _install_when_stopped(job, model)
    except asyncio.CancelledError:
        if not hf._keep_partial(job):  # noqa: SLF001 - 取り消しのときだけ消す、同じ決まり
            await asyncio.to_thread(discard, model.id)
        raise
    have = await asyncio.to_thread(installed, model)
    if have is None:
        raise hf.HfError("準備は終わりましたが、Splash の記録にこのモデルが見つかりません")
    result = {"repo": model.source.repo, "files": [have["model"]], "registered": ""}
    if register:
        job.set_progress("モデルを登録中", 1, 1)
        result["registered"] = await asyncio.to_thread(hf._register_dispatch, register, result["files"])  # noqa: SLF001
    job.set_progress("完了", 1, 1)
    return result
