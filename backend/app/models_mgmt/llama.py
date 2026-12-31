"""llama.cpp ランタイム管理（第一級のローカル LLM プロバイダー）。

- 指定リリースから backend（Vulkan/ROCm/CUDA）を選んで導入。
- systemd ユーザーユニットで llama-server を常駐（Web プロセスの子にしない）。
- OpenAI 互換エンドポイント（http://127.0.0.1:<port>/v1）として登録し、
  既存のチャット/ワークフロー/RAG から OpenAI 互換の口で使える。

方針: バグ取りは深追いしない。バイナリが起動しない環境では experimental として
明示し、他機能に影響を与えない。
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections import deque
from contextlib import suppress
from pathlib import Path

import httpx
from app.http_tls import shared_ssl_context

from app.config import data_dir
from app.features.part_env import part_env
from app.models_mgmt import release_assets
from app.platforms import host
from app.security import malware_scan

logger = logging.getLogger("control_deck.llama")

RELEASE_REPO = "souten-yd/llama-builder"
# 導入経験のない環境向けの下限。実際の導入・更新は常に最新リリースを解決する
# （latest_tag()）。ここは GitHub へ届かないときの退避先でしかない。
DEFAULT_TAG = "llama-gpu-b10001"
# リリースタグの形。llama-builder は常に llama-gpu-<upstream tag> を発行する。
TAG_PREFIX = "llama-gpu-"
UNIT_PREFIX = "cdapp-llama"  # cdapp- 始まりで systemd ヘルパーの検証を満たす
# 版ディレクトリの保持数。直前の1版はロールバック先として残す。
RETAIN_VERSIONS = 2

# backend 種別 → リリース asset 名のマッチ規則
BACKEND_PATTERNS = {
    "vulkan": re.compile(r"linux.*vulkan.*\.tar\.gz$", re.I),
    "rocm": re.compile(r"linux.*rocm.*\.tar\.gz$", re.I),
    "cuda": re.compile(r"linux.*cuda.*\.tar\.gz$", re.I),
    "metal": re.compile(r"macos.*metal.*\.tar\.gz$", re.I),
}
# llama.cpp としてユーザーに提示するバックエンド。CUDA(NVIDIA)は当面対象外。
SELECTABLE_BACKENDS = ("rocm", "vulkan", "metal")
# ROCm ビルドは ROCm 10 系へ統一した（llama-builder の linux-rocm-r9700 は
# amdrocm-core-dev10.0-gfx1201 でビルドされる）。ホストの ROCm ユーザースペースが
# 別メジャーだと共有ライブラリを解決できないため、導入前に警告する材料として持つ。
ROCM_SERIES_MAJOR = 10
BACKEND_LABELS = {
    "rocm": f"ROCm {ROCM_SERIES_MAJOR}（AMD）",
    "vulkan": "Vulkan（汎用GPU）",
    "cuda": "CUDA（NVIDIA）",
    "metal": "Metal（この Mac）",
}
NO_HOST_BUILD = "この版に Mac 用はまだありません"
ALIAS_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# 投機デコードの種別。正はバイナリの --spec-type（detect_spec_types() が読む）で、
# ここは保存値の検証に使う既知の上位集合。b10793 で dflash / dspark / eagle3 と
# ngram の各方式が増えた。dflash2 は Muse Glimmer 1.5 の先読みで、b13489 以降にある。
# 未知の値を unit 引数へ通さないためのゲートでもある。
SPEC_TYPES = (
    "none",
    "draft-simple", "draft-eagle3", "draft-mtp", "draft-dflash", "draft-dflash2", "draft-dspark",
    "ngram-simple", "ngram-map-k", "ngram-map-k4v", "ngram-mod", "ngram-cache",
)


def parse_spec_types(value: str) -> list[str]:
    """--spec-type の値を分解して検証する。カンマ区切りで複数指定できる。

    上流ドキュメントの通り「draft系 + draftless系」を混ぜられる。未知の値は弾く。
    """
    parts = [item.strip() for item in str(value or "none").split(",") if item.strip()]
    if not parts:
        return ["none"]
    unknown = [item for item in parts if item not in SPEC_TYPES]
    if unknown:
        raise ValueError(f"未知の投機デコード種別です: {', '.join(unknown)}")
    if "none" in parts and len(parts) > 1:
        raise ValueError("none は他の種別と同時に指定できません")
    return parts


# 別途ドラフトGGUFが要る方式。MTPはターゲット自身のMTP層を使い、ngram系はモデル不要。
SPEC_TYPES_NEEDING_DRAFT_MODEL = (
    "draft-simple", "draft-eagle3", "draft-dflash", "draft-dflash2", "draft-dspark",
)
# ドラフト側KVキャッシュ型。空文字はターゲット側と同じ（引数を渡さない）。
DRAFT_CACHE_TYPES = ("", "f32", "f16", "bf16", "q8_0", "q4_0")

# モデルの読み込み方。b10793 で --mmap / --no-mmap / --mlock / --direct-io が
# まとめて deprecated になり --load-mode へ集約された（起動時に警告が出る）。
# 空文字は「指定しない」= バイナリ既定の auto。
LOAD_MODES = ("", "auto", "none", "mmap", "mlock", "mmap+mlock", "dio")
MAX_INSTANCES = 8
MAX_VISION_PROJECTORS = 32


def runtimes_dir() -> Path:
    return data_dir() / "runtimes" / "llama.cpp"


def current_link() -> Path:
    return runtimes_dir() / "current"


def server_path() -> Path:
    """現在版の llama-server バイナリの想定パス。"""
    return current_link() / "llama-server"


def _lib_dir() -> Path:
    """共有ライブラリ（libllama-server-impl.so 等）のディレクトリ。バイナリと同じ場所。"""
    return current_link()


AUX_THREADS = 4      # 埋め込み・reranker の既定のスレッド数（threads=-1＝全論理コアのとき）


def _threads_for(inst: dict, key: str) -> int:
    """llama-server へ渡すスレッド数。埋め込み・reranker（補助のモデル）で -1（全論理コア）のときは AUX_THREADS にする。
    根拠: 2026-12-13 実測。bge-m3 が CPU に逃げているとき、16（全コア）だと負荷のある機械でコアを取り合い、11 トークンの問い 1 つに 2.6〜2.8 秒、
    4 だと約 30 ms（本番の検索の待ちの上限は 0.35 秒）。LLM（role=llm）は今までどおり。"""
    value = int(inst.get(key, -1) if inst.get(key) is not None else -1)
    if value == -1 and inst.get("role") in ("embedding", "reranker"):
        return AUX_THREADS
    return value


def _config_path() -> Path:
    return data_dir() / "llama-runtime.json"


DEFAULT_INSTANCE = {
        "model_path": "",
        # llm: チャット/生成 / embedding: /v1/embeddings 専用 / reranker: /v1/rerank 専用
        "role": "llm",
        # VLM用 multimodal projector（GGUF）。設定時のみ --mmproj を付ける
        "mmproj_path": "",
        # 画像 1 枚に最低これだけトークンを割く。0 でモデル既定に任せる。
        #
        # モデル既定のままだと、画面の写しのような横長の絵は割り当てが薄くなる。
        # 実測: 960x540 の写しは約 480 トークンで、Qwen3-VL が起動時に出す警告
        # （Qwen-VL models require at minimum 1024 image tokens to function
        # correctly on grounding tasks）の下限の半分しかない。どこに何が写って
        # いるかを読ませる用途——画面の写しを見て直す、位置関係を確かめる——では
        # ここが効くので、既定をその下限に合わせる。
        #
        # 上げるとそのぶん文脈を食う。要らない instance は 0 にして外す。
        "image_min_tokens": 1024,
        "port": 8080,
        "n_gpu_layers": 999,   # 全層 GPU（VRAM 不足時は下げる）
        "ctx_size": 4096,
        # 一度やった prefill を捨てずに取っておく量（MiB）。0 で llama.cpp の
        # 既定（8192）に任せる。
        #
        # 実測: Qwen3.8-27B（ctx 262144）の会話 1 本の状態は 6〜13 GiB あり、
        # 8 GiB の枠に収まらない。ログには2種類の負けが出ていた——大きすぎて
        # 「入れてもらえず skip」が 12 回（中央 10,644 MiB、最大 22,635 MiB）、
        # 収まっても次が来て「追い出し」が 28 回（中央 4,767 MiB）。結果、次の
        # ターンは prompt を丸ごと詰め直すことになる（実測で n_prompt_tokens
        # 191,244 に対し cache 0）。
        #
        # 前方一致が崩れているのではない。llama.cpp が「頭が変わったので全部
        # 読み直す」ときは forcing full prompt re-processing を出すが、この
        # ログには 1 件も無い。単に入らないだけである。
        "cache_ram_mib": 0,
        # 0は通常CTXと同じ。異なる値の場合だけDeep Research開始前後に再ロードする。
        "deep_research_ctx_size": 0,
        # 最大同時リクエスト数（server slots）。kv_unified と併用すると
        # CTXを固定分割せず、共有プールから必要な分だけ取る。
        "n_parallel": 1,
        # 単一の共有KVバッファを全sequenceで使う。無効にすると各slotへ
        # ctx_size/n_parallel が固定割当てされ、1本で大きく使えなくなる。
        "kv_unified": True,
        "kv_placement": "auto",
        "flash_attn": False,
        "n_predict": 2048,
        "batch_size": 2048,
        "ubatch_size": 512,
        "cache_type_k": "f16",
        "cache_type_v": "f16",
        "threads": -1,
        "threads_batch": -1,
        # 旧 --mmap / --mlock。--load-mode を持つバイナリでは load_mode が優先される。
        "mmap": True,
        "mlock": False,
        # --load-mode。空なら従来どおり mmap/mlock から組み立てる（古いバイナリ互換）。
        "load_mode": "",
        "spec_type": "none",
        # 先読み幅。大きいほど速いわけではなく、外した分の検証コストが効く。
        # Qwen3.8-27B + draft-mtp の実測（日本語/コード）では 8 以上で素の生成より
        # 遅くなり、2〜6 が良く 4 前後が頭打ち。バイナリ既定も 3。
        "draft_max": 4,
        # backend 別の先読み数。空なら draft_max を使う。実測で最適値が違った
        # （Vulkan は 6、ROCm は 2）ので、片方に合わせると他方が 2 割損をする。
        "draft_max_by_backend": {"vulkan": 6, "rocm": 2},
        # draft-simple / eagle3 / dflash / dspark で使うドラフトGGUF。
        # MTP と ngram 系は不要（前者はターゲットのMTP層、後者はモデルを使わない）。
        "spec_draft_model_path": "",
        "gpu_footprint_gb": 0.0,  # GPU へ載る量の見積りの上書き（0 は自動）
        # ドラフトをVRAMへ載せる層数。-1 は auto（引数を渡さずバイナリ既定に任せる）。
        "spec_draft_ngl": -1,
        # 先読みの下限と、採用に必要な最小確率。0 はバイナリ既定と同じ。
        "draft_min": 0,
        "draft_p_min": 0.0,
        # ドラフト側KVキャッシュ型。空ならターゲットと同じ扱い（引数を渡さない）。
        "spec_draft_cache_type_k": "",
        "spec_draft_cache_type_v": "",
        # 思考（reasoning）。auto/off/low/medium/high/xhigh/custom。
        # unit の引数になるため、変更の反映には再起動が要る。
        "think": "auto",
        "think_budget_tokens": 0,
        "cpu_moe": False,
        "n_cpu_moe": 0,
        "temperature": 0.8,
        "top_k": 40,
        "top_p": 0.95,
        "min_p": 0.05,
        "repeat_penalty": 1.0,
        "seed": -1,
        "alias": "llama",
        "auto_start": False,
        "idle_exclude": False,
        "last_used_at": "",
        # 所属エンドポイント。空なら読込時に port から解決して補完する。
        "endpoint_id": "",
        # 一覧の並び順＝優先度。1始まりで小さいほど優先。0は未設定（末尾扱い）。
        "order": 0,
}

# エンドポイント = 127.0.0.1 の待受ポート。複数モデルを束ね、常に1つだけ稼働させる。
DEFAULT_ENDPOINT = {"id": "", "label": "", "port": 8080, "active_alias": ""}
MAX_ENDPOINTS = 8

DEFAULT_CONFIG = {
    "tag": "",
    "backend": "",          # vulkan / rocm / cuda
    "sha256": "",
    "installed_at": "",
    # legacy互換mirror。正はinstances[selected_alias]。
    "instance": dict(DEFAULT_INSTANCE),
    "instances": {},
    "endpoints": {},
    "selected_alias": "",
}


def detect_vision_projectors(model_path: str) -> list[str]:
    """モデルと同じディレクトリにある mmproj GGUF を決定的に返す。

    呼び出し元は先に files.resolve() でモデルパスを許可ルート内へ正規化する。
    検出だけで VISION を有効化せず、登録画面で利用者が明示的に選ぶための候補にする。
    """
    model = Path(model_path)
    candidates: list[Path] = []
    try:
        for child in model.parent.iterdir():
            name = child.name.lower()
            if child == model or child.is_symlink() or not child.is_file():
                continue
            if child.suffix.lower() == ".gguf" and "mmproj" in name:
                resolved = child.resolve()
                if resolved.parent == model.parent:
                    candidates.append(resolved)
    except OSError:
        return []
    ordered = sorted(candidates, key=lambda item: (item.name.lower(), item.name))
    return [str(path) for path in ordered[:MAX_VISION_PROJECTORS]]


def _endpoint_id_for_port(port: int) -> str:
    return f"ep-{int(port)}"


def _migrate_endpoints(cfg: dict) -> None:
    """instance の port からエンドポイントを補完する（冪等）。

    移行前は port が instance 内で一意だったので 1:1 で無損失に投影できる。
    order 未設定のものは既存の並び順（JSON の挿入順）で 1..N を振る。
    """
    endpoints: dict = cfg["endpoints"]
    by_port = {int(e.get("port", 0)): eid for eid, e in endpoints.items()}
    for alias, instance in cfg["instances"].items():
        endpoint_id = str(instance.get("endpoint_id") or "")
        if endpoint_id and endpoint_id in endpoints:
            continue
        port = int(instance.get("port", 8080) or 8080)
        endpoint_id = by_port.get(port) or _endpoint_id_for_port(port)
        if endpoint_id not in endpoints:
            endpoints[endpoint_id] = {**DEFAULT_ENDPOINT, "id": endpoint_id,
                                      "label": f"ポート {port}", "port": port}
            by_port[port] = endpoint_id
        instance["endpoint_id"] = endpoint_id
    # port は endpoint を正とする派生値。呼び出し側の互換のため各 instance へ写す。
    for instance in cfg["instances"].values():
        endpoint = endpoints.get(str(instance.get("endpoint_id") or ""))
        if endpoint:
            instance["port"] = int(endpoint.get("port", 8080))
    unordered = [a for a, i in cfg["instances"].items() if not int(i.get("order") or 0)]
    if unordered:
        used = {int(i.get("order") or 0) for i in cfg["instances"].values()}
        next_order = 1
        for alias in unordered:
            while next_order in used:
                next_order += 1
            cfg["instances"][alias]["order"] = next_order
            used.add(next_order)


def list_endpoints(instances: list[dict] | None = None) -> list[dict]:
    """エンドポイント一覧。所属モデルと稼働状況を添える。instances はすでに取った list_instances()（systemctl を二重に起動しない）。"""
    cfg = get_config()
    if instances is None:
        instances = list_instances()
    result = []
    for endpoint_id, endpoint in cfg["endpoints"].items():
        members = [i for i in instances if str(i.get("endpoint_id")) == endpoint_id]
        running = next((i for i in members if i.get("loaded")), None)
        result.append({
            **endpoint,
            "base_url": f"http://127.0.0.1:{endpoint.get('port', 8080)}/v1",
            "aliases": [str(i["alias"]) for i in members],
            "running_alias": str(running["alias"]) if running else "",
        })
    result.sort(key=lambda e: int(e.get("port", 0)))
    return result


def save_endpoint(endpoint_id: str, patch: dict) -> dict:
    """エンドポイントを作成／更新する。port は全エンドポイントで一意。"""
    if not ALIAS_RE.fullmatch(endpoint_id):
        raise ValueError("エンドポイントIDは英数字・._:-の1〜128文字で指定してください")
    cfg = get_config()
    exists = endpoint_id in cfg["endpoints"]
    if not exists and len(cfg["endpoints"]) >= MAX_ENDPOINTS:
        raise ValueError(f"エンドポイントは最大{MAX_ENDPOINTS}件です")
    endpoint = dict(cfg["endpoints"].get(endpoint_id, DEFAULT_ENDPOINT))
    endpoint.update({key: value for key, value in patch.items() if key in DEFAULT_ENDPOINT})
    endpoint["id"] = endpoint_id
    port = int(endpoint.get("port", 8080))
    if not 1024 <= port <= 65535:
        raise ValueError("ポートは1024〜65535で指定してください")
    for other_id, other in cfg["endpoints"].items():
        if other_id != endpoint_id and int(other.get("port", 0)) == port:
            raise ValueError(f"ポート {port} はエンドポイント '{other_id}' が使用中です")
    endpoint["label"] = str(endpoint.get("label") or f"ポート {port}")
    cfg["endpoints"][endpoint_id] = endpoint
    for instance in cfg["instances"].values():
        if str(instance.get("endpoint_id")) == endpoint_id:
            instance["port"] = port
    _write_config(cfg)
    return endpoint


def delete_endpoint(endpoint_id: str) -> None:
    cfg = get_config()
    if endpoint_id not in cfg["endpoints"]:
        raise KeyError("エンドポイントが見つかりません")
    members = [a for a, i in cfg["instances"].items() if str(i.get("endpoint_id")) == endpoint_id]
    if members:
        raise ValueError(f"このエンドポイントには {len(members)} 件のモデルが紐づいています: {', '.join(members)}")
    cfg["endpoints"].pop(endpoint_id)
    _write_config(cfg)


def instances_on_endpoint(endpoint_id: str) -> list[dict]:
    """同一エンドポイントのモデルを優先度順で返す。"""
    return [i for i in list_instances() if str(i.get("endpoint_id")) == endpoint_id]


def instance_for_port(port: int) -> dict | None:
    """ポートから「今そのポートを代表しているモデル」を1件に決める。

    同一ポートを複数モデルで共有できるようにしたため、単純な先頭一致では
    誤ったモデルを掴む。稼働中 → 最後に起動したもの → 最優先、の順で解決する。
    list_instances() は優先度順に並んでいるので、最後は先頭を採ればよい。
    """
    members = [i for i in list_instances() if int(i.get("port", 0) or 0) == int(port)]
    if not members:
        return None
    running = next((i for i in members if i.get("loaded")), None)
    if running:
        return running
    if len(members) > 1:
        # 停止中で候補が複数あるときだけ、最後に起動したモデルを手掛かりにする。
        endpoint_id = str(members[0].get("endpoint_id") or "")
        active = str(get_config()["endpoints"].get(endpoint_id, {}).get("active_alias") or "")
        match = next((i for i in members if str(i.get("alias")) == active), None)
        if match:
            return match
    return members[0]


def resolve_instance_by_port(port: int) -> str | None:
    instance = instance_for_port(port)
    alias = str(instance.get("alias") or "") if instance else ""
    return alias or None


def endpoint_ports() -> set[int]:
    """管理下の待受ポート。エンドポイント未定義の設定でも instance 側から拾う。"""
    ports = {int(e.get("port", 0)) for e in get_config()["endpoints"].values()}
    ports |= {int(i.get("port", 0) or 0) for i in list_instances()}
    return {p for p in ports if p}


def get_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = _config_path()
    if p.exists():
        try:
            saved = json.loads(p.read_text())
            cfg.update({k: v for k, v in saved.items() if k in cfg and k not in ("instance", "instances")})
            if isinstance(saved.get("instance"), dict):
                cfg["instance"].update({
                    key: value for key, value in saved["instance"].items()
                    if key in cfg["instance"]
                })
            if isinstance(saved.get("instances"), dict):
                for alias, raw in list(saved["instances"].items())[:MAX_INSTANCES]:
                    if not ALIAS_RE.fullmatch(str(alias)) or not isinstance(raw, dict):
                        continue
                    instance = dict(DEFAULT_INSTANCE)
                    instance.update({key: value for key, value in raw.items() if key in instance})
                    instance["alias"] = str(alias)
                    cfg["instances"][str(alias)] = instance
            if isinstance(saved.get("endpoints"), dict):
                for endpoint_id, raw in list(saved["endpoints"].items())[:MAX_ENDPOINTS]:
                    if not ALIAS_RE.fullmatch(str(endpoint_id)) or not isinstance(raw, dict):
                        continue
                    endpoint = dict(DEFAULT_ENDPOINT)
                    endpoint.update({key: value for key, value in raw.items() if key in endpoint})
                    endpoint["id"] = str(endpoint_id)
                    cfg["endpoints"][str(endpoint_id)] = endpoint
        except (json.JSONDecodeError, OSError):
            pass
    # 旧単一instanceを初回読込時にcatalogへ投影（ファイル保存は次の更新時）。
    if not cfg["instances"] and cfg["instance"].get("model_path"):
        alias = str(cfg["instance"].get("alias") or "llama")
        if not ALIAS_RE.fullmatch(alias):
            alias = "llama"
        cfg["instance"]["alias"] = alias
        cfg["instances"][alias] = dict(cfg["instance"])
    _migrate_endpoints(cfg)
    selected = str(cfg.get("selected_alias") or "")
    if selected not in cfg["instances"]:
        legacy_alias = str(cfg["instance"].get("alias") or "")
        selected = legacy_alias if legacy_alias in cfg["instances"] else next(iter(cfg["instances"]), "")
    cfg["selected_alias"] = selected
    if selected:
        cfg["instance"] = dict(cfg["instances"][selected])
    return cfg


def _write_config(cfg: dict) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def save_config(patch: dict) -> dict:
    """旧単一instance API互換。instance patchは選択中catalogへ反映する。"""
    cfg = get_config()
    instance_patch: dict | None = None
    for k, v in patch.items():
        if k == "instance" and isinstance(v, dict):
            instance_patch = v
        elif k in cfg and k not in ("instances", "selected_alias"):
            cfg[k] = v
    _write_config(cfg)
    if instance_patch is not None:
        selected = cfg.get("selected_alias") or str(cfg["instance"].get("alias") or "llama")
        return save_instance(str(selected), instance_patch)
    return cfg


def list_instances() -> list[dict]:
    cfg = get_config()
    from app.applications import systemd as sd

    result = []
    for alias, instance in cfg["instances"].items():
        status = sd.query_status(unit_name(alias))
        # 旧単一unitで稼働中の設定は、catalogを初めて保存/起動するまで
        # 選択中instanceの状態として扱う。移行直後に「停止中」と誤表示しない。
        if alias == cfg.get("selected_alias") and status.get("status", "UNKNOWN") == "UNKNOWN":
            legacy = sd.query_status(f"{UNIT_PREFIX}.service")
            if legacy.get("status") in ("RUNNING", "STARTING", "FAILED"):
                status = legacy
        state = status.get("status", "UNKNOWN")
        # 起動に失敗して再試行待ちのループ（sub_state=auto-restart）は「起動中」ではない。
        # モデル読込中と区別できないと、UIが延々と「読み込み待ち」を出し続ける。
        if state == "STARTING" and status.get("sub_state") == "auto-restart":
            state = "FAILED"
        result.append({
            **_with_effective_draft_max(instance),
            "alias": alias,
            "runtime": "llama.cpp",
            "selected": alias == cfg.get("selected_alias"),
            "unit": unit_name(alias),
            "loaded": state in ("RUNNING", "STARTING"),
            "runtime_status": state,
            # 失敗時だけログ末尾を読む（通常のポーリングでI/Oを増やさない）。
            "last_error": _log_tail(alias) if state == "FAILED" else "",
            "base_url": f"http://127.0.0.1:{instance.get('port', 8080)}/v1",
        })
    # 一覧の並び＝優先度。自動起動・オンデマンド起動・既定モデルの選択もこの順を使う。
    result.sort(key=lambda i: (int(i.get("order") or 10_000), str(i["alias"]).lower()))
    return result


def get_instance(alias: str | None = None) -> dict:
    cfg = get_config()
    selected = alias or cfg.get("selected_alias")
    if not selected or selected not in cfg["instances"]:
        # 未登録の旧初期状態だけlegacy mirrorを返す。
        if alias is None and cfg["instance"].get("model_path"):
            return dict(cfg["instance"])
        raise KeyError("llama.cppモデル設定が見つかりません")
    return _with_effective_draft_max(cfg["instances"][selected])


def _kv_placement_flag(instance: dict) -> str:
    placement = instance.get("kv_placement", "auto")
    if placement == "auto":
        return ""
    if placement not in ("vram", "ram"):
        raise ValueError("KV キャッシュ配置は auto・vram・ram から指定してください")
    if placement == "vram" and int(instance.get("n_gpu_layers", 999)) == 0:
        raise ValueError("CPU 専用モデルでは KV キャッシュの VRAM 優先は使用できません")
    flag = "--kv-offload" if placement == "vram" else "--no-kv-offload"
    if is_installed():
        flags = set(re.findall(r"--[a-z][a-z0-9-]+", _help_text_sync()))
        if flag not in flags:
            raise ValueError("現在の llama.cpp はこの KV キャッシュ配置に対応していません")
    return flag


def save_instance(alias: str, patch: dict) -> dict:
    """alias単位で型付き設定を保存する。

    ポートは複数モデルで共有できる（同一エンドポイントに束ねる）。共有した場合は
    起動時に排他制御し、外部クライアントは同じendpointのままモデルだけ差し替わる。
    """
    if not ALIAS_RE.fullmatch(alias):
        raise ValueError("aliasは英数字・._:-の1〜128文字で指定してください")
    cfg = get_config()
    exists = alias in cfg["instances"]
    if not exists and len(cfg["instances"]) >= MAX_INSTANCES:
        raise ValueError(f"llama.cppモデル設定は最大{MAX_INSTANCES}件です")
    instance = dict(cfg["instances"].get(alias, DEFAULT_INSTANCE))
    instance.update({key: value for key, value in patch.items() if key in DEFAULT_INSTANCE})
    _store_draft_max(instance, patch)
    _kv_placement_flag(instance)
    new_alias = str(instance.get("alias") or alias)
    if not ALIAS_RE.fullmatch(new_alias):
        raise ValueError("aliasは英数字・._:-の1〜128文字で指定してください")
    if new_alias != alias and new_alias in cfg["instances"]:
        raise ValueError(f"alias '{new_alias}' は登録済みです")

    # 所属エンドポイントを決める。port 直接指定は互換のため受け付け、
    # 該当エンドポイントが無ければ作る。
    endpoint_id = str(instance.get("endpoint_id") or "")
    if endpoint_id and endpoint_id not in cfg["endpoints"]:
        raise ValueError(f"エンドポイント '{endpoint_id}' が見つかりません")
    if not endpoint_id:
        port = int(instance.get("port", 8080) or 8080)
        endpoint_id = next(
            (eid for eid, e in cfg["endpoints"].items() if int(e.get("port", 0)) == port), "",
        )
        if not endpoint_id:
            if len(cfg["endpoints"]) >= MAX_ENDPOINTS:
                raise ValueError(f"エンドポイントは最大{MAX_ENDPOINTS}件です")
            if not 1024 <= port <= 65535:
                raise ValueError("ポートは1024〜65535で指定してください")
            endpoint_id = _endpoint_id_for_port(port)
            cfg["endpoints"][endpoint_id] = {**DEFAULT_ENDPOINT, "id": endpoint_id,
                                             "label": f"ポート {port}", "port": port}
    instance["endpoint_id"] = endpoint_id
    instance["port"] = int(cfg["endpoints"][endpoint_id].get("port", 8080))

    # 同じGGUFの重複登録は禁止しない。ポートが一意だった頃は「同じファイルで2つの
    # サーバーが立つ」ことを避ける意味があったが、エンドポイント内は排他起動になったため
    # 同時に動くことはない。同じGGUFを別CTX・別量子化設定で持って切り替えるのは
    # 複製機能の主目的なので、ここで弾くと用途を塞いでしまう。
    # 識別子としての一意性は alias で担保する。
    instance["alias"] = new_alias
    if not int(instance.get("order") or 0):
        used = {int(i.get("order") or 0) for a, i in cfg["instances"].items() if a != alias}
        order = 1
        while order in used:
            order += 1
        instance["order"] = order
    if new_alias != alias:
        if exists:
            stop_instance(alias)
            from app.applications import systemd as sd

            sd.remove_unit(unit_name(alias))
        cfg["instances"].pop(alias, None)
    cfg["instances"][new_alias] = instance
    # 既定チャット先は新規登録時と、まだ何も選ばれていない時だけ引き継ぐ。
    # 既存モデルの設定を保存しただけで選択が奪われると、利用中のモデルが黙って切り替わる。
    if not cfg.get("selected_alias") or (not exists and str(instance.get("role", "llm")) == "llm"):
        cfg["selected_alias"] = new_alias
        cfg["instance"] = dict(instance)
    elif cfg.get("selected_alias") == new_alias:
        cfg["instance"] = dict(instance)
    _write_config(cfg)
    _sync_endpoint_units(endpoint_id)
    return cfg


def reorder_instances(aliases: list[str]) -> list[dict]:
    """一覧の並び＝優先度を設定する。指定漏れは後ろへ残す。"""
    cfg = get_config()
    unknown = [a for a in aliases if a not in cfg["instances"]]
    if unknown:
        raise KeyError(f"未知のモデルです: {', '.join(unknown)}")
    order = 1
    for alias in aliases:
        cfg["instances"][alias]["order"] = order
        order += 1
    for alias in cfg["instances"]:
        if alias not in aliases:
            cfg["instances"][alias]["order"] = order
            order += 1
    _write_config(cfg)
    for endpoint_id in cfg["endpoints"]:
        _sync_endpoint_units(endpoint_id)
    return list_instances()


def duplicate_instance(alias: str, new_alias: str, *, endpoint_id: str | None = None) -> dict:
    """設定を複製する。既定では同じエンドポイントに載せる（切替用途）。"""
    cfg = get_config()
    if alias not in cfg["instances"]:
        raise KeyError("llama.cppモデル設定が見つかりません")
    if new_alias in cfg["instances"]:
        raise ValueError(f"alias '{new_alias}' は登録済みです")
    source = dict(cfg["instances"][alias])
    source.update({
        "alias": new_alias,
        "auto_start": False,      # 複製がいきなり自動起動を奪わない
        "last_used_at": "",
        "order": 0,               # save_instance が末尾へ採番する
        "endpoint_id": endpoint_id or str(source.get("endpoint_id") or ""),
    })
    return save_instance(new_alias, source)


def select_instance(alias: str) -> dict:
    cfg = get_config()
    if alias not in cfg["instances"]:
        raise KeyError("llama.cppモデル設定が見つかりません")
    cfg["selected_alias"] = alias
    cfg["instance"] = dict(cfg["instances"][alias])
    _write_config(cfg)
    return cfg


def delete_instance(alias: str, *, delete_file: bool = False) -> dict:
    """設定を削除する。delete_file 指定時は GGUF 本体も消す。

    本体削除は取り消せないため、許可ルート内であることと、他のモデル設定から
    参照されていないことを確認してから行う。
    """
    cfg = get_config()
    if alias not in cfg["instances"]:
        raise KeyError("llama.cppモデル設定が見つかりません")
    model_path = str(cfg["instances"][alias].get("model_path") or "")
    still_used = [
        other for other, item in cfg["instances"].items()
        if other != alias and str(item.get("model_path") or "") == model_path
    ]
    stop_instance(alias)
    from app.applications import systemd as sd

    sd.remove_unit(unit_name(alias))
    endpoint_id = str(cfg["instances"][alias].get("endpoint_id") or "")
    cfg["instances"].pop(alias)
    if cfg.get("selected_alias") == alias:
        cfg["selected_alias"] = next(iter(cfg["instances"]), "")
    cfg["instance"] = dict(cfg["instances"].get(cfg["selected_alias"], DEFAULT_INSTANCE))
    _write_config(cfg)
    if endpoint_id:
        _sync_endpoint_units(endpoint_id)

    result = {"gguf_deleted": False, "reason": ""}
    if not delete_file:
        return result
    if not model_path:
        result["reason"] = "モデルファイルが設定されていません"
        return result
    if still_used:
        result["reason"] = f"他のモデル設定が同じファイルを参照しています: {', '.join(still_used)}"
        return result
    from app.files import service as files

    try:
        resolved = files.resolve(model_path)
    except (PermissionError, FileNotFoundError) as exc:
        result["reason"] = str(exc)
        return result
    try:
        resolved.unlink()
        result["gguf_deleted"] = True
    except OSError as exc:
        result["reason"] = f"削除できませんでした: {exc}"
    return result


def sync_instance_unit(alias: str) -> None:
    """1件のunitを書き出し、所属エンドポイント全体のauto-startを整える（起動はしない）。"""
    try:
        endpoint_id = str(get_instance(alias).get("endpoint_id") or "")
    except KeyError:
        return
    _sync_endpoint_units(endpoint_id or "")


def _sync_endpoint_units(endpoint_id: str) -> None:
    """エンドポイント内の全unitを書き出し、auto-start を最優先の1件だけに絞る。

    同じポートを複数モデルで共有できるため、auto_start が複数あっても
    boot 時に同時起動させるとポート競合で後発が落ちる。優先度（order）の
    最上位だけを enable し、他は明示的に disable する。
    """
    if not is_installed():
        return
    from app.applications import systemd as sd

    members = instances_on_endpoint(endpoint_id) if endpoint_id else []
    from app.models_mgmt.runtime_policy import get_policy, prefer_models
    policy = get_policy()
    members = prefer_models(members, "llama.cpp", policy)
    preferred = policy.preferred_models.get("llama.cpp", "")
    # In exclusive mode, independent endpoints must not race to load different
    # chat models at boot. Helper models (embedding/reranker) remain independent.
    exclusive_winner = preferred if policy.coexistence == "exclusive" and any(
        str(i["alias"]) == preferred and str(i.get("role") or "llm") == "llm"
        and i.get("auto_start") and Path(str(i.get("model_path") or "")).is_file()
        for i in list_instances()) else ""
    auto_start_winner = next(
        (str(i["alias"]) for i in members
         if i.get("auto_start") and Path(str(i.get("model_path") or "")).is_file()
         and (not exclusive_winner or str(i.get("role") or "llm") != "llm"
              or str(i["alias"]) == exclusive_winner)),
        None,
    )
    for instance in members:
        alias = str(instance["alias"])
        if not Path(str(instance.get("model_path") or "")).is_file():
            continue
        name = unit_name(alias)
        sd.write_unit(name, _unit_content(alias))
        sd.set_enabled(name, alias == auto_start_winner)


def _usable(backend: str) -> bool:
    """この OS で動く種類か。GPU の使い方が決まっている OS（Mac の Metal）では、ほかの OS 用の種類を扱わない。"""
    return not host.gpu_api or backend == host.gpu_api


def active_usable() -> bool:
    """今つないでいる種類がこの OS で動くか（Linux から写したデータの Mac では、置いてあっても動かない）。"""
    return not host.gpu_api or _usable(str(get_config().get("backend") or host.gpu_api))


def is_installed() -> bool:
    return server_path().exists() and os.access(server_path(), os.X_OK) and active_usable()


# ---- 環境検出 / バックエンド切り替え ----


def detect_backends() -> dict:
    """このマシンで実際に使える GPU バックエンドを検出する。

    使えないものは選択肢に出さない/警告するために使う。
    - rocm: /dev/kfd（AMD ROCm カーネルドライバ）+ rocminfo/ライブラリ
    - vulkan: vulkaninfo または libvulkan
    - cuda: nvidia-smi または /usr/local/cuda
    - metal: macOS なら常に使える。そのとき他は調べない（配布物が Linux 用なので動かない）
    """
    if host.gpu_api == "metal":
        return {"rocm": False, "vulkan": False, "cuda": False, "metal": True}
    rocm = os.path.exists("/dev/kfd") and (
        shutil.which("rocminfo") is not None or os.path.isdir("/opt/rocm")
    )
    vulkan = shutil.which("vulkaninfo") is not None or _has_lib("libvulkan.so")
    cuda = shutil.which("nvidia-smi") is not None or any(
        os.path.isdir(p) for p in ("/usr/local/cuda", "/opt/cuda")
    )
    return {"rocm": rocm, "vulkan": vulkan, "cuda": cuda}


def _has_lib(name: str) -> bool:
    import subprocess

    try:
        out = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, timeout=5).stdout
        return name in out
    except Exception:
        return False


def _draft_max_for_backend(inst: dict) -> int:
    """先読みの長さ。backend で最適値が違う。

    実測（Qwen3.8-27B UD-Q4_K_M、R9700 / gfx1201、210W、MTP 込みの生成 tok/s）:

        先読み数    n=2      n=4      n=6      n=8
        Vulkan     47.04    47.92    49.41    43.23     最適 6
        ROCm       47.62    38.45    35.77    38.82     最適 2

    ROCm は伸ばすほど落ちる。下書きの検証が Vulkan より重く、外れたときに捨てる
    量が得を上回るためと見られる。同じ値で両方を回すと、どちらかが 2 割損をする
    ——実際、両方を 4 で測って「ROCm は生成が 2 割遅い」と誤って判断した。

    backend 別の値が入っていればそれを使う。無ければ従来どおり draft_max。
    """
    backend = str(get_config().get("backend") or "")
    per_backend = inst.get("draft_max_by_backend")
    if isinstance(per_backend, dict):
        value = per_backend.get(backend)
        if isinstance(value, int) and value > 0:
            return value
    return int(inst.get("draft_max", 16))


def _with_effective_draft_max(instance: dict) -> dict:
    """読み出す側へ、いまの backend で実際に使う先読み上限を返す。

    draft_max_by_backend が入っていると draft_max は使われない。それを画面へ
    そのまま出すと、値を変えても効かない項目を見せることになる——実際にそれで
    誤った（画面は 4、走っていたのは rocm の 2）。読み出しの時点で実効値へ
    寄せて、見えている数字と動いている数字を一致させる。
    """
    resolved = dict(instance)
    resolved["draft_max"] = _draft_max_for_backend(instance)
    return resolved


def _store_draft_max(instance: dict, patch: dict) -> None:
    """書き込む側で、いまの backend の欄へ入れる。

    読みを実効値へ寄せたので、書きも同じ場所へ向けないと往復で値が消える。
    backend ごとに適正が違うのがそもそもの理由なので（ROCm は伸ばすほど落ちる）、
    片方を変えてもう片方を巻き込まないことが要る。
    """
    if "draft_max" not in patch:
        return
    backend = str(get_config().get("backend") or "")
    if not backend:
        return
    per_backend = instance.get("draft_max_by_backend")
    per_backend = dict(per_backend) if isinstance(per_backend, dict) else {}
    per_backend[backend] = int(instance.get("draft_max", 4))
    instance["draft_max_by_backend"] = per_backend


def _backend_root(backend: str, tag: str) -> Path:
    return runtimes_dir() / tag / backend / "extracted"


def current_tag() -> str:
    """current が指している版。未導入なら既定タグ。"""
    return str(get_config().get("tag") or "") or DEFAULT_TAG


def installed_tags() -> list[str]:
    """展開済みの版タグ（新しい順）。ロールバック候補になる。"""
    root = runtimes_dir()
    if not root.is_dir():
        return []
    tags = [child.name for child in root.iterdir()
            if child.is_dir() and not child.is_symlink() and child.name.startswith(TAG_PREFIX)]
    return sorted(tags, key=_tag_sort_key, reverse=True)


def _tag_sort_key(tag: str) -> tuple[int, str]:
    """llama-gpu-b10687 の数値部で比較する（b9544 < b10001 を正しく扱う）。"""
    match = re.search(r"b(\d+)", tag)
    return (int(match.group(1)) if match else 0, tag)


def installed_backends(tag: str = "") -> list[str]:
    """ダウンロード済み（展開済み）の backend 一覧。切り替え候補になる。"""
    resolved = tag or current_tag()
    out = []
    for b in BACKEND_PATTERNS:
        if _usable(b) and _find_binary(_backend_root(b, resolved), "llama-server") is not None:
            out.append(b)
    return out


def host_rocm_version() -> str:
    """ホストの ROCm ユーザースペース版。取得できなければ空。

    版ごとの置き方が二通りある。

      7.x   /opt/rocm -> /opt/rocm-7.2.1 で、その直下に .info/version
      10    /opt/rocm/core-10.0/.info/version（/opt/rocm の下に版を並べる）

    新しい置き方を見ないと、ROCm 10 を入れてあるのに「ホストは 7.2.1 です」と
    言い続ける。並存させている以上、新しいほうを答える——ROCm 10 のビルドは
    ROCm 10 のライブラリを明示して呼ぶので、そちらが入っていれば動く。

    一度読んだら覚える。版は動作中に変わらないうえ、ここは画面を描くたびに
    呼ばれる。毎回 /opt/rocm を走査すると、その I/O が他の処理の間合いを崩す
    ——実際、資源の排他を測る試験がこれで落ちた。
    """
    global _HOST_ROCM_VERSION
    if _HOST_ROCM_VERSION is None:
        _HOST_ROCM_VERSION = _read_host_rocm_version()
    return _HOST_ROCM_VERSION


_HOST_ROCM_VERSION: str | None = None


def _read_host_rocm_version() -> str:
    candidates: list[Path] = []
    try:
        candidates = sorted(
            (item / ".info" / "version" for item in Path("/opt/rocm").glob("core-*")),
            key=lambda item: item.parent.parent.name, reverse=True,
        )
    except OSError:
        candidates = []
    for path in (*candidates, Path("/opt/rocm/.info/version"),
                 Path("/opt/rocm/.info/version-rocm")):
        try:
            value = path.read_text(encoding="ascii", errors="ignore").strip()
        except OSError:
            continue
        match = re.match(r"^(\d+(?:\.\d+)*)", value)
        if match:
            return match.group(1)
    return ""


def backend_warning(backend: str) -> str:
    """ROCm 10 統一に伴う、ホスト環境との不一致の説明（空なら問題なし）。"""
    if backend != "rocm":
        return ""
    version = host_rocm_version()
    if not version:
        return (f"ROCm ビルドは ROCm {ROCM_SERIES_MAJOR} 系へ統一されています。"
                "ホストの ROCm を検出できないため、起動時にライブラリ解決へ失敗する可能性があります")
    if int(version.split(".")[0]) != ROCM_SERIES_MAJOR:
        return (f"ROCm ビルドは ROCm {ROCM_SERIES_MAJOR} 系へ統一されています。"
                f"ホストの ROCm は {version} のため、ROCm {ROCM_SERIES_MAJOR} 系へ更新するか"
                " Vulkan バックエンドを使ってください")
    return ""


def switch_backend(backend: str, tag: str = "") -> dict:
    """導入済みの別 backend へ current を張り替える（再ダウンロード不要）。"""
    tag = tag or current_tag()
    server = _find_binary(_backend_root(backend, tag), "llama-server")
    if server is None:
        raise RuntimeError(f"{backend} は未導入です。先に導入してください")
    server.chmod(0o755)
    link = current_link()
    if link.is_symlink() or link.exists():
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(server.parent, target_is_directory=True)
    save_config({"tag": tag, "backend": backend})
    return {"backend": backend, "server": str(server_path())}


def runtime_status() -> dict:
    cfg = get_config()
    inst = cfg["instance"]
    instances = list_instances()
    detected = detect_backends()
    installed = installed_backends()
    # 選択肢: rocm/vulkan のうち検出された（=このマシンで動く）+ 導入済み。
    # CUDA(NVIDIA) は当面 llama.cpp の選択肢に出さない。
    selectable = sorted(
        {b for b in SELECTABLE_BACKENDS if detected.get(b)} | {b for b in installed if b in SELECTABLE_BACKENDS}
    )
    return {
        "installed": is_installed(),
        "tag": cfg.get("tag", ""),
        "backend": cfg.get("backend", ""),  # 現在 current が指す backend
        "sha256": cfg.get("sha256", ""),
        "server_path": str(server_path()) if is_installed() else None,
        "port": inst.get("port"),
        "model_path": inst.get("model_path", ""),
        "alias": inst.get("alias", "llama"),
        "instance": dict(inst),
        "instances": instances,
        "selected_alias": cfg.get("selected_alias", ""),
        "base_url": f"http://127.0.0.1:{inst.get('port', 8080)}/v1" if is_installed() else None,
        "experimental": True,  # ビルド環境依存のため実験的
        "detected_backends": detected,       # {rocm/vulkan/cuda: bool}
        "installed_backends": installed,     # 導入済み（切り替え可能）
        "selectable_backends": selectable,   # UI に出す選択肢
        "backend_labels": dict(BACKEND_LABELS),
        "installed_tags": installed_tags(),   # ロールバック候補（新しい順）
        "rocm_series_major": ROCM_SERIES_MAJOR,
        "host_rocm_version": host_rocm_version(),
        "warning": backend_warning(str(cfg.get("backend") or "")),
    }


# ---- リリース asset ----


async def latest_tag() -> str:
    """llama-builder の最新リリースタグ。取得できなければ現行版へ落とす。"""
    try:
        release = await release_assets.fetch_release(RELEASE_REPO)
    except release_assets.ReleaseError:
        return current_tag()
    return release["tag"] or current_tag()


async def list_assets(tag: str = "") -> list[dict]:
    """リリースの asset（backend 判別付き）を返す。tag 未指定は最新。"""
    try:
        release = await release_assets.fetch_release(RELEASE_REPO, tag=tag)
    except release_assets.ReleaseError as exc:
        raise RuntimeError(str(exc)) from exc
    return [{**asset, "tag": release["tag"]} for asset in _classify_assets(release["assets"])]


def _classify_assets(assets: list[dict]) -> list[dict]:
    """asset 名から backend を判別して付与する（判別できないものは落とす）。"""
    classified = []
    for asset in assets:
        backend = next((b for b, pat in BACKEND_PATTERNS.items() if pat.search(asset["name"])), None)
        if backend is not None:
            classified.append({**asset, "backend": backend})
    return classified


def _pick_asset(assets: list[dict], backend: str) -> dict | None:
    return next((a for a in assets if a["backend"] == backend), None)


async def available_update() -> dict:
    """導入済みタグと最新リリースを突き合わせる。取得失敗は例外にしない。"""
    installed = str(await asyncio.to_thread(lambda: get_config().get("tag") or ""))
    result = {"installed_tag": installed, "latest_tag": "", "published_at": "",
              "update_available": False, "backends": await asyncio.to_thread(installed_backends), "error": ""}
    try:
        release = await release_assets.fetch_release(RELEASE_REPO)
    except release_assets.ReleaseError as exc:
        result["error"] = str(exc)
        return result
    result["latest_tag"] = release["tag"]
    result["published_at"] = release["published_at"]
    result["update_available"] = bool(
        installed and release["tag"] and _tag_sort_key(release["tag"]) > _tag_sort_key(installed)
    )
    if host.gpu_api and not await asyncio.to_thread(is_installed):
        result["update_available"] = False      # 写したデータの Linux 用の版。更新する物が無い
    if host.gpu_api and _pick_asset(_classify_assets(release["assets"]), host.gpu_api) is None:
        # 失敗ではない（自動更新で毎日通知しない）。Mac 用が付いた版が出るまで「更新あり」にしない
        result["update_available"] = False
        result["note"] = NO_HOST_BUILD
    return result


async def _fetch_backend(job, backend: str, tag: str, assets: list[dict],
                         checksums: dict[str, str]) -> dict:
    """1 backend 分をダウンロード・検証・展開する（current は張り替えない）。"""
    if not _usable(backend):
        raise RuntimeError(f"{BACKEND_LABELS.get(backend, backend)} 版はこの機械では動きません")
    asset = _pick_asset(assets, backend)
    if asset is None and host.gpu_api:
        raise RuntimeError(f"{NO_HOST_BUILD}（{tag}）")
    if asset is None:
        available = sorted({a["backend"] for a in assets})
        raise RuntimeError(f"{tag} に {BACKEND_LABELS.get(backend, backend)} 版がありません（利用可能: {available}）")
    dest_root = runtimes_dir() / tag / backend
    dest_root.mkdir(parents=True, exist_ok=True)
    archive = dest_root / asset["name"]
    expected = checksums.get(asset["name"], "")
    if job is not None:
        job.log(f"{tag} / {BACKEND_LABELS.get(backend, backend)}: {asset['name']}"
                f"（{asset['size'] // 1024 // 1024}MB{'・SHA256照合あり' if expected else ''}）")
    try:
        digest = await release_assets.download_asset(
            job, asset, archive, expected_sha256=expected,
            label=f"ダウンロード中（{BACKEND_LABELS.get(backend, backend)}）",
        )
        # 展開の前に ClamAV（あれば）と記録。公開 SHA256 が無いときは「照合できていない」と記録に残す
        await asyncio.to_thread(malware_scan.scan_release_archive, archive, source=f"llama.cpp:{tag}/{backend}",
                                has_published_hash=bool(expected))
        if job is not None:
            job.set_progress(f"展開中（{BACKEND_LABELS.get(backend, backend)}）")
        extracted = release_assets.extract_archive(archive, dest_root / "extracted")
    except (release_assets.ReleaseError, malware_scan.MalwareBlocked) as exc:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise RuntimeError(str(exc)) from exc
    finally:
        archive.unlink(missing_ok=True)
    if _find_binary(extracted, "llama-server") is None:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise RuntimeError("アーカイブ内に llama-server が見つかりません")
    return {"backend": backend, "tag": tag, "sha256": f"sha256:{digest}"}


async def install_stream(job, backend: str, tag: str = ""):
    """指定 backend の llama.cpp を導入する（ジョブ本体）。進捗を job に記録する。

    tag 未指定なら llama-builder の最新リリースを解決する。ROCm ビルドは
    ROCm 10 系へ統一されているため、ホストが別メジャーなら警告を残す。
    """
    resolved_tag = tag or await latest_tag()
    release = await release_assets.fetch_release(RELEASE_REPO, tag=resolved_tag)
    assets = _classify_assets(release["assets"])
    checksums = await release_assets.fetch_checksums(release["assets"])
    result = await _fetch_backend(job, backend, resolved_tag, assets, checksums)
    switch_backend(backend, resolved_tag)
    save_config({"sha256": result["sha256"], "installed_at": _now_iso()})
    release_assets.invalidate_cache(RELEASE_REPO)
    warning = backend_warning(backend)
    if job is not None:
        job.log(f"導入完了: {BACKEND_LABELS.get(backend, backend)} 版 llama-server → {current_link()}")
        if warning:
            job.log(f"注意: {warning}")
    return {**result, "version": resolved_tag, "server": str(server_path()), "warning": warning}


async def update_stream(job, tag: str = ""):
    """導入済み backend をまとめて最新リリースへ更新する（ジョブ本体）。

    現在 current が指している backend は最後に張り替えるので、更新後も同じ
    バックエンドのまま最新版になる。取得・展開が終わってから current を
    差し替えるため、途中で失敗しても現行版はそのまま使える。
    """
    previous = str(get_config().get("tag") or "")
    active = str(get_config().get("backend") or "")
    targets = [b for b in installed_backends(previous) if b in SELECTABLE_BACKENDS] if previous else []
    if not targets:
        raise RuntimeError("AONEXIS が導入した llama.cpp がありません")
    resolved_tag = tag or await latest_tag()
    if resolved_tag == previous:
        return {"backend": active, "tag": previous, "version": previous,
                "previous_version": previous, "updated": False,
                "backends": targets, "warning": backend_warning(active)}
    release = await release_assets.fetch_release(RELEASE_REPO, tag=resolved_tag, use_cache=False)
    assets = _classify_assets(release["assets"])
    checksums = await release_assets.fetch_checksums(release["assets"])
    results = []
    for backend in targets:
        results.append(await _fetch_backend(job, backend, resolved_tag, assets, checksums))
    # 起動中のモデルは古い版のバイナリを掴んだままなので、次回起動から新版になる。
    activate = active if active in targets else targets[0]
    switch_backend(activate, resolved_tag)
    digest = next((r["sha256"] for r in results if r["backend"] == activate), "")
    save_config({"sha256": digest, "installed_at": _now_iso()})
    # 重複したまま切ると保持数が目減りし、ロールバック先の直前版まで消える。
    ordered = dict.fromkeys([resolved_tag, *installed_tags()])
    keep = list(ordered)[:RETAIN_VERSIONS]
    removed = release_assets.prune_versions(runtimes_dir(), [*keep, "current"])
    release_assets.invalidate_cache(RELEASE_REPO)
    warning = backend_warning(activate)
    if job is not None:
        job.log(f"更新完了: {previous} → {resolved_tag}（{', '.join(targets)}）")
        if removed:
            job.log(f"古い版を削除しました: {', '.join(removed)}")
        if warning:
            job.log(f"注意: {warning}")
        job.log("稼働中のモデルは次回起動から新しいバイナリになります")
    return {"backend": activate, "tag": resolved_tag, "version": resolved_tag,
            "previous_version": previous, "updated": True, "backends": targets,
            "warning": warning, "pruned": removed}


def _find_binary(root: Path, name: str) -> Path | None:
    for p in root.rglob(name):
        if p.is_file():
            return p
    return None


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat()


# ---- インスタンス（systemd） ----


def unit_name(alias: str | None = None) -> str:
    if alias is None:
        alias = str(get_config().get("selected_alias") or "")
    if not alias:
        return f"{UNIT_PREFIX}.service"  # 未移行状態の互換名
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", alias).strip("-.")[:32] or "model"
    digest = hashlib.sha256(alias.encode("utf-8")).hexdigest()[:8]
    return f"{UNIT_PREFIX}-{safe}-{digest}.service"


# ---- 会話の KV を、退避のあいだ RAM に預ける ----
#
# add-on が GPU を要ると LLM は降りる。降りると KV が消えるので、戻ったとき
# 会話全体を読み直す。実測で 72,800 トークンの再取り込みに 165 秒かかった。
# 生成そのものより、この読み直しのほうが高い。
#
# llama.cpp は slot の KV をファイルへ書き出せる（--slot-save-path）。置き先を
# tmpfs にすれば実体は RAM で、ディスクを経由せずプロセスの死を跨げる。実測:
# 72,800 トークン = 2.0GB、保存 0.62 秒、復元 0.44 秒、復元後に処理された
# プロンプトは 7 トークンだけだった。
#
# 預けるのは「戻ってくると分かっている退避」だけである。手動やアイドルで降ろす
# ときは、次にいつ来るか分からないものに RAM を割かない。

# 既定では預けない。実機で測ったところ、預けた状態はほぼ活かせなかった。
#
# 復元した slot には文脈チェックポイントが無く、llama.cpp は前方一致が途中で
# 崩れたときに巻き戻せない。1 トークンでも食い違えば全部を読み直す。chat 経路
# は必ず食い違う——思考は reasoning_content へ分離されて client は返さないし、
# インライン（--reasoning-format none）にしても応答テキストの正規化で先頭の
# 空白が落ちる。実測: 追記だけの再送なら 19,022 → 6 トークンになるが、chat の
# 往復では 19,103 トークンを読み直した。
#
# 仕組み自体は動く（保存 0.5〜2.1 秒 / 復元 0.06〜0.44 秒）ので、上流が復元
# した slot の巻き戻しに対応したら、この既定を反転すれば効く。それまでは
# 退避のたびに 1〜2 秒と RAM 1.6GB を払う理由が無い。
KV_SNAPSHOT_ENABLED = os.environ.get("CONTROL_DECK_LLM_KV_SNAPSHOT", "0") == "1"
KV_SNAPSHOT_ROOT = host.ram_dir / "control-deck" / "llm-kv" if host.ram_dir else None      # None: RAM の置き場所が無いので預けない
# これ未満は読み直しても数秒で終わる。預ける手間のほうが高い。
KV_SNAPSHOT_MIN_TOKENS = 4096
# 1 回の退避で預ける合計の上限。
KV_SNAPSHOT_MAX_BYTES = 8 * 1024**3
# 預けた後に残っていてほしい空き。tmpfs は RAM を食い、逼迫すれば swap へ
# 落ちる——落ちた時点で速さの理由が消えるので、そうなる前に預けない。
KV_SNAPSHOT_MIN_AVAILABLE_BYTES = 6 * 1024**3


def _kv_dir(alias: str, *, create: bool = False) -> Path | None:
    if KV_SNAPSHOT_ROOT is None:
        return None
    safe = "".join(character if character.isalnum() or character in "._-" else "_" for character in alias)
    path = KV_SNAPSHOT_ROOT / (safe or "llama")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _kv_fingerprint(inst: dict) -> str:
    """この状態を戻してよい相手かどうかの印。

    モデルが違えば当然戻せない。ctx や KV の量子化が変われば、書き出した形と
    受け取る形が合わない。合わないものは黙って捨てる。
    """
    model = Path(str(inst.get("model_path") or ""))
    try:
        stamp = model.stat()
        model_mark = f"{model}:{stamp.st_size}:{int(stamp.st_mtime)}"
    except OSError:
        model_mark = str(model)
    parts = [
        model_mark,
        str(inst.get("ctx_size", 4096)),
        str(inst.get("n_parallel", 1)),
        str(inst.get("cache_type_k", "f16")),
        str(inst.get("cache_type_v", "f16")),
        str(inst.get("n_gpu_layers", 999)),
    ]
    placement = inst.get("kv_placement", "auto")
    if placement != "auto":
        parts.append(str(placement))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def _kv_room_available(target: Path, wanted_bytes: int) -> bool:
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return False
    if usage.free - wanted_bytes < KV_SNAPSHOT_MIN_AVAILABLE_BYTES:
        return False
    mem = host.memory()
    return mem is not None and mem.available - wanted_bytes >= KV_SNAPSHOT_MIN_AVAILABLE_BYTES


def discard_prompt_state(alias: str) -> None:
    """預かっている状態を捨てる。次にいつ来るか分からない降ろし方のとき。"""
    if (directory := _kv_dir(alias)) is not None:
        shutil.rmtree(directory, ignore_errors=True)


def save_prompt_state(alias: str) -> int:
    """退避の直前に、会話の KV を tmpfs へ預ける。預けた合計バイトを返す。

    失敗しても退避は止めない。預けられなければ、従来どおり読み直すだけである。
    """
    if not KV_SNAPSHOT_ENABLED or KV_SNAPSHOT_ROOT is None:
        return 0
    try:
        inst = get_instance(alias)
    except KeyError:
        return 0
    base = f"http://127.0.0.1:{inst.get('port', 8080)}"
    directory = _kv_dir(alias, create=True)
    for stale in directory.glob("*.bin"):
        with suppress(OSError):
            stale.unlink()
    saved: list[dict] = []
    total = 0
    try:
        with httpx.Client(verify=shared_ssl_context(), timeout=30) as client:
            slots = client.get(f"{base}/slots").json()
            if not isinstance(slots, list):
                return 0
            # 空いている slot は、抱えているトークン数を返さない（返すのは
            # 処理中の slot だけ）。数を見てから選ぶことはできないので、書き
            # 出してみて、小さすぎるものを捨てる。空の slot の保存は一瞬で
            # 終わる。
            for slot in slots:
                slot_id = slot.get("id")
                if not isinstance(slot_id, int) or slot.get("is_processing"):
                    continue
                if not _kv_room_available(directory, KV_SNAPSHOT_MAX_BYTES - total):
                    logger.info("prompt state not preserved for %s: not enough room", alias)
                    break
                filename = f"slot-{slot_id}.bin"
                answer = client.post(
                    f"{base}/slots/{slot_id}?action=save",
                    json={"filename": filename},
                    timeout=300,
                ).json()
                tokens = int(answer.get("n_saved") or 0)
                written = int(answer.get("n_written") or 0)
                if tokens < KV_SNAPSHOT_MIN_TOKENS or written <= 0:
                    with suppress(OSError):
                        (directory / filename).unlink()
                    continue
                total += written
                saved.append({"slot": slot_id, "filename": filename, "tokens": tokens})
                if total >= KV_SNAPSHOT_MAX_BYTES:
                    break
    except (httpx.HTTPError, ValueError, KeyError):
        logger.info("prompt state could not be saved for %s", alias, exc_info=True)
        discard_prompt_state(alias)
        return 0
    if not saved:
        discard_prompt_state(alias)
        return 0
    (directory / "meta.json").write_text(
        json.dumps({"fingerprint": _kv_fingerprint(inst), "slots": saved, "bytes": total, "saved_at": time.time()}),
        encoding="utf-8",
    )
    logger.info("preserved prompt state for %s: %d slot(s), %d bytes", alias, len(saved), total)
    return total


async def restore_prompt_state(alias: str) -> int:
    """載せ直した直後に、預けた状態を戻す。戻したトークン数を返す。

    一度戻したら捨てる。同じものを二度戻す先は無く、抱え続ける理由も無い。
    """
    directory = _kv_dir(alias)
    if directory is None:
        return 0
    meta_path = directory / "meta.json"
    if not meta_path.is_file():
        return 0
    try:
        inst = get_instance(alias)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError):
        discard_prompt_state(alias)
        return 0
    if meta.get("fingerprint") != _kv_fingerprint(inst):
        logger.info("prompt state for %s no longer matches this instance; discarding", alias)
        discard_prompt_state(alias)
        return 0
    base = f"http://127.0.0.1:{inst.get('port', 8080)}"
    restored = 0
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=120) as client:
            for entry in meta.get("slots", []):
                answer = await client.post(
                    f"{base}/slots/{int(entry['slot'])}?action=restore",
                    json={"filename": str(entry["filename"])},
                )
                restored += int(answer.json().get("n_restored") or 0)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        logger.info("prompt state could not be restored for %s", alias, exc_info=True)
    finally:
        discard_prompt_state(alias)
    if restored:
        logger.info("restored prompt state for %s: %d token(s)", alias, restored)
    return restored


def _unit_content(alias: str | None = None, *, margin_mib: int | None = None) -> str:
    from app.applications.systemd import _escape_exec_arg

    inst = get_instance(alias)
    if not inst.get("model_path"):
        raise RuntimeError("モデルファイルが未設定です")
    kv_dir = _kv_dir(str(inst.get("alias") or "llama"))
    args = [
        str(server_path()),
        "--model", inst["model_path"],
        "--host", "127.0.0.1",
        "--port", str(inst.get("port", 8080)),
        "--n-gpu-layers", str(inst.get("n_gpu_layers", 999)),
        # 層を GPU に載せない指定（CPU で動かす）でも、llama.cpp は大きな行列の計算を自動で GPU へ回す（op offload）。
        # 2026-11-20 実測: bge-m3 は -ngl 0 だけだと資料 32 件 1.2 秒（GPU を使っていた）、GPU を使わせないと 20.9 秒。
        # CPU を選んだものは GPU に一切触らせない（VRAM を使わず、LLM の邪魔をしない）
        *(["--device", "none"] if int(inst.get("n_gpu_layers", 999)) == 0 else []),
        "--ctx-size", str(inst.get("ctx_size", 4096)),
        "--parallel", str(inst.get("n_parallel", 1)),
        "--alias", inst.get("alias", "llama"),
        "--n-predict", str(inst.get("n_predict", 2048)),
        "--batch-size", str(inst.get("batch_size", 2048)),
        "--ubatch-size", str(inst.get("ubatch_size", 512)),
        # 退避のときに会話の KV を書き出す先。tmpfs なので実体は RAM で、
        # プロセスが死んでも残り、再起動後に戻せる。
        *(["--slot-save-path", str(kv_dir)] if kv_dir else []),
        "--cache-type-k", str(inst.get("cache_type_k", "f16")),
        "--cache-type-v", str(inst.get("cache_type_v", "f16")),
        "--threads", str(_threads_for(inst, "threads")),
        "--threads-batch", str(_threads_for(inst, "threads_batch")),
        "--temp", str(inst.get("temperature", 0.8)),
        "--top-k", str(inst.get("top_k", 40)),
        "--top-p", str(inst.get("top_p", 0.95)),
        "--min-p", str(inst.get("min_p", 0.05)),
        "--repeat-penalty", str(inst.get("repeat_penalty", 1.0)),
        "--seed", str(inst.get("seed", -1)),
    ]
    from app.models_mgmt.runtime_policy import vram_margin_mib

    margin = vram_margin_mib() if margin_mib is None else margin_mib
    # 資料検索の補助（埋め込み・並べ替え）は、大きな LLM が VRAM を使い切っていることが多い。
    # 共通の VRAM マージンが 0 でも、補助は空いている分だけ GPU に載せ、残りは CPU で動かす（--fit）。
    helper = str(inst.get("role") or "") in ("embedding", "reranker")
    if helper and not margin and int(inst.get("n_gpu_layers", 999)) in (999, -1) \
            and (not is_installed() or "--fit-target" in _help_text_sync()):
        margin = 512
    if margin and int(inst.get("n_gpu_layers", 999)) != 0:
        if is_installed() and "--fit-target" not in _help_text_sync():
            raise RuntimeError("VRAMマージンの自動適用には --fit-target 対応の llama.cpp が必要です。ランタイムを更新してください")
        if int(inst.get("n_gpu_layers", 999)) not in (999, -1):
            raise RuntimeError("VRAMマージンの自動適用にはGPU層数を自動（999）にしてください。固定層数を使う場合は共通VRAMマージンを0にしてください")
        if int(inst.get("n_gpu_layers", 999)) in (999, -1):
            args[args.index("--n-gpu-layers") + 1] = "auto"
        args += ["--fit", "on", "--fit-target", str(margin)]
    try:
        kv_placement_flag = _kv_placement_flag(inst)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    if kv_placement_flag:
        args.append(kv_placement_flag)
    cache_ram = int(inst.get("cache_ram_mib") or 0)
    if cache_ram > 0:
        args += ["--cache-ram", str(cache_ram)]
    # b10001 以降は --flash-attn が on|off|auto の値必須（旧フラグ形式はエラーで即終了する）
    # reranker は flash-attn を入れる。切ると R9700 で 15 文書の並べ替えが 18.5 秒、入れると 1.2 秒（点数は同じ。
    # 2026-11-20 実測）。全体の既定（off）は導入時のまま意図なく残っていたもので、会話の回答を 20 秒以上待たせていた
    # 埋め込みも入れる: bge-m3 の資料 64 件の保存が 3.80 → 1.34 秒、ベクトルは同じ（コサイン 0.99999 以上。2026-11-20 実測）
    flash = bool(inst.get("flash_attn")) or str(inst.get("role", "")) in ("reranker", "embedding")
    args += ["--flash-attn", "on" if flash else "off"]
    # 共有KV。無効時は各slotへ ctx_size/n_parallel を固定割当てする。
    args += ["--kv-unified" if inst.get("kv_unified", True) else "--no-kv-unified"]
    # 空き容量を観測して受け入れを制御するため常時有効化する（読み取り専用）。
    args += ["--metrics"]
    # --load-mode を持つバイナリでは deprecated な --mmap/--no-mmap/--mlock を使わない。
    # 明示指定が無ければ、既存の mmap/mlock 設定を等価な load-mode へ写す。
    load_mode = str(inst.get("load_mode") or "")
    if load_mode and load_mode not in LOAD_MODES:
        raise RuntimeError(f"未知の読み込みモードです: {load_mode}")
    if supports_load_mode():
        resolved = load_mode or _load_mode_from_legacy(inst)
        if resolved:
            args += ["--load-mode", resolved]
    else:
        if not inst.get("mmap", True):
            args += ["--no-mmap"]
        if inst.get("mlock"):
            args += ["--mlock"]
    role = str(inst.get("role", "llm"))
    if role == "llm" and inst.get("mmproj_path"):
        args += ["--mmproj", str(inst["mmproj_path"])]
        # 既存の instance はこの鍵を持たないので、既定を当てて拾わせる。
        # `or` で潰すと、明示的に外した 0 と未設定が同じ扱いになる。
        try:
            image_min_tokens = int(
                inst.get("image_min_tokens", DEFAULT_INSTANCE["image_min_tokens"]) or 0
            )
        except (TypeError, ValueError):
            image_min_tokens = 0
        if image_min_tokens > 0:
            args += ["--image-min-tokens", str(image_min_tokens)]
    if role == "embedding":
        # 埋め込み専用（BGE-M3等）。/v1/embeddings を提供する
        args += ["--embedding", "--pooling", "mean"]
    elif role == "reranker":
        # 再ランク専用（Qwen3-Reranker等）。/v1/rerank を提供する
        args += ["--rerank"]
    if role == "llm":
        # 思考（reasoning）はモデル個別設定。auto は何も指定せずモデル既定に任せる。
        # b10001 は --reasoning on|off|auto と --reasoning-budget N（-1=無制限 / 0=即終了）を持つ。
        from app.models_mgmt import gguf_tensors, thinking

        think = thinking.spec(inst.get("think"), inst.get("think_budget_tokens"))
        if think.mode == "off":
            args += ["--reasoning", "off"]
        elif think.mode != "auto":
            args += ["--reasoning", "on", "--reasoning-budget", str(thinking.effective_budget(think))]
        if think.mode != "auto" and gguf_tensors.effort_only_template(str(inst["model_path"])):
            # 思考を切れず、強さだけを受けるモデル（既定が最も長い）。切を選んだら一番短い強さにする
            args += ["--chat-template-kwargs", json.dumps({"reasoning_effort": think.reasoning_effort or "low"})]
    spec_type = str(inst.get("spec_type", "none"))
    try:
        spec_parts = parse_spec_types(spec_type)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    if spec_parts != ["none"] and role == "llm":
        # --draft-max は削除済み。後継は --spec-draft-n-max
        args += ["--spec-type", ",".join(spec_parts),
                 "--spec-draft-n-max", str(_draft_max_for_backend(inst))]
        draft_model = str(inst.get("spec_draft_model_path") or "")
        needing = [item for item in spec_parts if item in SPEC_TYPES_NEEDING_DRAFT_MODEL]
        # MTP は通常ターゲット自身の MTP 層を使うが、MTP 層を別の GGUF で配るモデル（Qwen4 の mtp-*.gguf）は
        # その GGUF を --spec-draft-model で渡す（2026-12-04 実測 +40〜50%）。指定が無ければ従来どおり渡さない
        separate_mtp = "draft-mtp" in spec_parts and bool(draft_model)
        if needing or separate_mtp:
            if not draft_model:
                raise RuntimeError(f"{', '.join(needing)} にはドラフトGGUFの指定が必要です")
            args += ["--spec-draft-model", draft_model]
            ngl = int(inst.get("spec_draft_ngl", -1))
            if ngl >= 0:  # -1 は auto。バイナリ既定に任せる
                args += ["--spec-draft-ngl", str(ngl)]
        if int(inst.get("draft_min", 0) or 0) > 0:
            args += ["--spec-draft-n-min", str(int(inst["draft_min"]))]
        if float(inst.get("draft_p_min", 0.0) or 0.0) > 0:
            args += ["--spec-draft-p-min", str(float(inst["draft_p_min"]))]
        for key, flag in (("spec_draft_cache_type_k", "--spec-draft-type-k"),
                          ("spec_draft_cache_type_v", "--spec-draft-type-v")):
            value = str(inst.get(key) or "")
            if value:
                args += [flag, value]
    if inst.get("cpu_moe"):
        args += ["--cpu-moe"]
    elif int(inst.get("n_cpu_moe", 0)) > 0:
        args += ["--n-cpu-moe", str(inst["n_cpu_moe"])]
    log_dir = data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    from app.models_mgmt import amd_gpu
    from app.models_mgmt.runtime_policy import get_policy

    preflight_commands = amd_gpu.preflight_argvs(get_policy().amd_gpu)
    lines = [
        "[Unit]",
        f"Description=Control Deck llama.cpp server ({inst.get('alias', 'llama')})",
        "After=network.target",
        # 起動に失敗し続けるときは 5 分に 5 回で諦める（延々と起動し直して journal と GPU を占めない）。
        # 2026-11-16〜17: 並べ替えのモデルが、--fit で見積もった直後に大きな LLM が VRAM を取り、
        # 確保に失敗して Restart=on-failure で 2 日に 51 回起動し直していた。
        # 止まった unit は診断の「常駐の異常終了」と「失敗した unit」に出る。
        "StartLimitIntervalSec=300",
        "StartLimitBurst=5",
        "",
        "[Service]",
        "Type=simple",
        # 共有ライブラリ（libllama-server-impl.so 等）はバイナリと同じ場所にある
        f'Environment="LD_LIBRARY_PATH={_lib_dir()}"',
    ]
    # ROCm既知バグ: HIPストリームが2本以上あるとアイドルでもGPU busy 100%・
    # 高消費電力が続く（ROCm/ROCm#2625）。spec-type等が追加ストリームを作ると発症する。
    # HWキューを1本に制限すると解消し、生成速度への影響は実測で無し。
    # HIP専用の環境変数のためVulkan等の他バックエンドでは無視される。全unitへ適用する。
    lines.append('Environment="GPU_MAX_HW_QUEUES=1"')
    for preflight in preflight_commands:
        lines.append("ExecStartPre=" + " ".join(_escape_exec_arg(a) for a in preflight))
    # llama-server は --slot-save-path の置き場が無いと起動を拒否する（usage を
    # 出して exit 1）。unit 自身に作らせる。python 側で作ると、unit を書くだけの
    # 処理に副作用が付き、テストが偽の alias で書くたび実際の tmpfs が汚れる。
    if kv_dir:
        lines.append("ExecStartPre=" + " ".join(_escape_exec_arg(a) for a in ["/bin/mkdir", "-p", str(kv_dir)]))
    lines += [
        "ExecStart=" + " ".join(_escape_exec_arg(a) for a in args),
        "Restart=on-failure",
        "RestartSec=3",
        "TimeoutStopSec=20",
        "KillSignal=SIGTERM",
        f"StandardOutput=append:{log_dir}/{unit_name(str(inst.get('alias'))).removesuffix('.service')}.log",
        f"StandardError=append:{log_dir}/{unit_name(str(inst.get('alias'))).removesuffix('.service')}.log",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def _log_tail(alias: str, max_chars: int = 300) -> str:
    """instanceログ末尾の要点（起動失敗理由をUIへ返すため）。"""
    path = data_dir() / "logs" / f"{unit_name(alias).removesuffix('.service')}.log"
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ""
    error_lines = [ln for ln in lines[-40:] if re.search(r"error|failed|abort", ln, re.I)]
    tail = error_lines[-2:] if error_lines else lines[-2:]
    return " / ".join(tail)[-max_chars:]


def sync_vram_margin(margin_mib: int) -> None:
    """Refresh persisted boot units without restarting or changing enablement."""
    from app.applications import systemd as sd

    if not is_installed():
        return
    # Validate every unit before writing any, including fixed-layer incompatibility.
    units = [(unit_name(str(item["alias"])), _unit_content(str(item["alias"]), margin_mib=margin_mib))
             for item in list_instances() if item.get("model_path")]
    for name, content in units:
        sd.write_unit(name, content)


def start_instance(alias: str | None = None) -> tuple[bool, str]:
    from app.applications import systemd as sd

    if not is_installed():
        return False, "llama.cpp が未導入です"
    try:
        inst = get_instance(alias)
    except KeyError as exc:
        return False, str(exc)
    alias = str(inst.get("alias") or alias or "llama")
    if not Path(inst.get("model_path", "")).is_file():
        return False, "モデルファイルが存在しません"
    mark_used_by_base_url(f"http://127.0.0.1:{inst.get('port', 8080)}/v1")
    try:
        from app.models_mgmt.runtime_policy import ensure_gpu_profile

        ensure_gpu_profile(force=True)
    except RuntimeError as exc:
        return False, str(exc)
    name = unit_name(alias)
    content = _unit_content(alias)
    sd.write_unit(name, content)
    sd.reset_failed(name)
    sd.set_enabled(name, bool(inst.get("auto_start")))
    # 旧単一unitが残っている場合はport競合を避ける。catalog unit以外には触れない。
    if name != f"{UNIT_PREFIX}.service":
        sd.stop(f"{UNIT_PREFIX}.service")
    # 同一エンドポイント（＝同じポート）の他モデルを先に止める。
    # 止めずに起動すると後発が bind に失敗し、原因の分かりにくい起動失敗になる。
    endpoint_id = str(inst.get("endpoint_id") or "")
    if endpoint_id:
        for other in instances_on_endpoint(endpoint_id):
            other_alias = str(other["alias"])
            if other_alias != alias and other.get("loaded"):
                logger.info("エンドポイント %s のモデルを切り替えます: %s -> %s",
                            endpoint_id, other_alias, alias)
                sd.stop(unit_name(other_alias))
    # 稼働中なら必ず restart する。
    # unit ファイルとの差分で判定していたが、save_instance が先に unit を書き出すため
    # ここでは常に「変更なし」となり、start（稼働中は no-op）に落ちて設定が反映されなかった。
    # この関数は「設定を適用して起動する」意図で呼ばれるので、稼働中は作り直すのが正しい。
    # 単なる起動保証（ensure_ready）は health 済みなら手前で返るため、無駄な再起動にはならない。
    active = sd.query_status(name).get("status") in ("RUNNING", "STARTING")
    port = int(inst.get("port") or 8080)
    taken = not active and _answers(port)          # 別のプログラムが同じ口で答えている。下の「答えたら起動できた」に使わない
    ok, err = sd.restart(name) if active else sd.start(name)
    if not ok:
        return ok, err
    # Type=simple は起動成功が即返るため、引数エラー等の即時クラッシュを検知できない。
    # 短時間監視し、クラッシュ（FAILED / 終了 / 自動再起動）を検出したらログ末尾を添えて
    # 失敗として返す。ExecStartPre 実行中（STARTING）は待つ。
    # モデルを読み終えて答えたら、それ以上は見張らない（小さなモデルは 1 秒ほどで使えるのに、いつも 3 秒待っていた）。
    stable = 0
    for _ in range(10):
        for _ in range(4):
            time.sleep(0.25)
            if not taken and _answers(port):
                _set_active_alias(endpoint_id, alias)
                return True, ""
        state = sd.query_status(name)
        crashed = state.get("status") in ("FAILED", "STOPPED") or state.get("sub_state") == "auto-restart"
        if crashed:
            detail = _log_tail(alias)
            return False, "llama-server が起動直後に停止しました" + (f": {detail}" if detail else "")
        if state.get("status") == "RUNNING":
            stable += 1
            if stable >= 3:
                _set_active_alias(endpoint_id, alias)
                return True, ""
        else:
            stable = 0
    _set_active_alias(endpoint_id, alias)
    return True, ""


def _answers(port: int) -> bool:
    """この口が、モデルを読み終えた llama-server として答えるか（/health が 200）。"""
    try:
        return httpx.get(f"http://127.0.0.1:{port}/health", timeout=1, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


def _set_active_alias(endpoint_id: str, alias: str) -> None:
    """エンドポイントで最後に起動したモデルを記録する。

    停止後も「そのポートを代表するモデル」を決めるために使う
    （resolve_instance_by_port の 2 番目の手掛かり）。
    """
    if not endpoint_id:
        return
    cfg = get_config()
    if endpoint_id not in cfg["endpoints"]:
        return
    if cfg["endpoints"][endpoint_id].get("active_alias") == alias:
        return
    cfg["endpoints"][endpoint_id]["active_alias"] = alias
    _write_config(cfg)


def stop_instance(alias: str | None = None, *, preserve_state: bool = False) -> tuple[bool, str]:
    """instance を止める。

    `preserve_state` は「戻ってくると分かっている退避」であることを表す。その
    ときだけ会話の KV を tmpfs へ預け、次の起動で戻す。手動やアイドルで降ろす
    ときは預けない——次にいつ来るか分からないものに RAM を割かない。
    """
    from app.applications import systemd as sd

    selected = str(get_config().get("selected_alias") or "")
    resolved = str(alias or selected or "llama")
    instance = None
    was_loaded = False
    try:
        instance = get_instance(resolved)
        was_loaded = any(
            str(item.get("alias") or "llama") == resolved and bool(item.get("loaded"))
            for item in list_instances()
        )
    except (KeyError, OSError):
        pass
    if was_loaded:
        if preserve_state:
            try:
                save_prompt_state(resolved)
            except Exception:  # noqa: BLE001 - 預けられなくても退避は止めない
                logger.exception("prompt state preservation failed for %s", resolved)
        else:
            discard_prompt_state(resolved)
    current = sd.stop(unit_name(resolved))
    # catalog移行前の旧単一unitも、選択中モデルの停止操作に含める。
    if resolved == selected:
        legacy = sd.stop(f"{UNIT_PREFIX}.service")
        if legacy[0]:
            current = legacy
    if current[0] and was_loaded and instance is not None:
        try:
            from app.resources.broker import broker as resource_broker

            resource_broker.telemetry.record_unload(residency_key(instance))
        except Exception:  # noqa: BLE001 - telemetry must never block a stop
            logger.exception("llama unload telemetry recording failed")
    return current


async def health(alias: str | None = None) -> dict:
    """llama-server の /health を叩く。"""
    try:
        inst = get_instance(alias)
    except KeyError:
        return {"ok": False, "status_code": None}
    url = f"http://127.0.0.1:{inst.get('port', 8080)}/health"
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3) as client:
            r = await client.get(url)
        return {"ok": r.status_code == 200, "status_code": r.status_code}
    except httpx.HTTPError:
        return {"ok": False, "status_code": None}


def residency_key(instance: dict) -> str:
    """Stable non-path identity shared by load telemetry and resource leases."""
    identity = hashlib.sha256(
        str(instance.get("model_path") or instance.get("alias") or "llama").encode("utf-8")
    ).hexdigest()[:16]
    return f"llama:{identity}"


def find_role_instance(role: str) -> dict | None:
    """指定roleの最初のinstance設定を返す（未登録ならNone）。"""
    for item in list_instances():
        if str(item.get("role", "llm")) == role and item.get("model_path"):
            return item
    return None


# 抱えている相手が区切りに達するのを待つ上限。生成 1 枚ぶんより短くする。
# 仕事を終えて場所だけ抱えている lease はすぐ返る。走っている生成は返らないので、
# ここで長く待っても chat が止まるだけである。
_GPU_RECLAIM_WAIT_SEC = 5.0


async def _reclaim_gpu_before_load(alias: str, own: str = "") -> None:
    """LLM を載せる前に、GPU を抱えている add-on へ返却を頼む。

    own はこのモデルの residency_key。載せるきっかけになった依頼は、先に自分の席（lease）を取ってから来る。
    それを相手に数えると、自分が返すのを自分で待ち、起動のたびに上限の 5 秒を使い切る（2026-12-28 実測）。
    """
    import asyncio

    try:
        from app.resources.broker import broker as resource_broker
    except Exception:  # noqa: BLE001 - broker が無い構成でも読み込みは進める
        return
    try:
        marked = await resource_broker.request_release("gpu0", reason=f"llm_load:{alias}", keep=own)
        if not marked:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _GPU_RECLAIM_WAIT_SEC
        while loop.time() < deadline:
            if not [item for item in resource_broker.leases.current() if item.device_id == "gpu0" and item.residency_key != own]:
                return
            await asyncio.sleep(0.1)
        logger.info("llama %s: GPU を抱えている lease が %.1fs で返らなかった", alias, _GPU_RECLAIM_WAIT_SEC)
    except Exception:  # noqa: BLE001 - 回収は最善努力。失敗しても読み込みは続ける
        logger.exception("llama %s: GPU 返却要求に失敗した", alias)


async def ensure_ready(alias: str, *, timeout_seconds: int = 240) -> bool:
    """instanceを必要ならオンデマンド起動し、/health 200（モデル読込完了）まで待つ。

    チャット・埋め込み・再ランクの全経路で共通に使う（要求による自動ロード）。
    """
    import asyncio

    try:
        inst = get_instance(alias)
        # 利用時刻を記録し、使用中のembedding/rerankerがidle unloadで落ちないようにする
        mark_used_by_base_url(f"http://127.0.0.1:{inst.get('port', 8080)}/v1")
    except KeyError:
        return False
    if (await health(alias)).get("ok"):
        return True
    if str(inst.get("role") or "llm") != "llm":
        return await _bring_up(alias, inst, timeout_seconds)       # 小さな補助は、大きなモデルの起動の順番に並ばない
    from app.models_mgmt import model_turn

    try:
        async with model_turn.starting("llama.cpp", keep=alias) as turn:
            turn.ready = await _bring_up(alias, inst, timeout_seconds)
    except model_turn.TurnRefused as exc:
        logger.warning("%s を起動できませんでした: %s", alias, exc)
        return False
    return turn.ready


async def _bring_up(alias: str, inst: dict, timeout_seconds: int) -> bool:
    import asyncio

    loop = asyncio.get_running_loop()
    if str(inst.get("role") or "llm") == "llm":
        # LLM を載せる前に、GPU の補助（埋め込み・reranker）を止める（OOM を防ぐ。large_model_lifecycle.release_gpu_helpers）
        from app.models_mgmt import large_model_lifecycle

        await large_model_lifecycle.release_gpu_helpers()
    elif str(inst.get("role") or "") == "embedding" and int(inst.get("n_gpu_layers", 999)) != 0:
        # 埋め込みを GPU に載せる前に、GPU の reranker を先に載せる（reranker が先・埋め込みが後。cpu_reranker.warm_gpu_reranker）
        from app.workflows import cpu_reranker

        await cpu_reranker.warm_gpu_reranker()
    # ここから先は実際に VRAM へ載せる。載せる前に、同じ device を抱えている
    # add-on へ返却を頼む。broker に許可を求めずに載せる作りなので、頼まないと
    # 仕事を終えて場所だけ抱えている相手の上へ重ねて載ることになる。
    #
    # 待つのは短くする。返すかどうかは相手の区切り次第で、生成の最中なら返って
    # こない。そこで待ち続けると、chat が生成の終わりまで止まる。返らなければ
    # 従来どおり載せに行く（今までと同じ振る舞い）。
    await _reclaim_gpu_before_load(alias, residency_key(inst))
    started_at = loop.time()
    listen_at: float | None = None
    start_task = asyncio.create_task(asyncio.to_thread(start_instance, alias))
    while not start_task.done():
        state = await health(alias)
        if listen_at is None and state.get("status_code") is not None:
            listen_at = loop.time()
        await asyncio.sleep(0.25)
    ok, error = await start_task
    if not ok:
        logger.warning("llama instance %s の自動起動に失敗: %s", alias, error)
        return False
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        state = await health(alias)
        now = loop.time()
        if listen_at is None and state.get("status_code") is not None:
            listen_at = now
        if state.get("ok"):
            # A server that becomes ready before a non-200 health observation has
            # an indistinguishable listen/load boundary. Keep the total measured
            # cost exact and conservatively assign it to process startup.
            observed_listen = listen_at if listen_at is not None else now
            try:
                from app.resources.broker import broker as resource_broker

                resource_broker.telemetry.record_load_measurement(
                    residency_key(inst),
                    process_start_sec=max(0.0, observed_listen - started_at),
                    model_load_sec=max(0.0, now - observed_listen),
                )
            except Exception:  # noqa: BLE001 - telemetry must never block LLM readiness
                logger.exception("llama cold-load telemetry recording failed")
            try:
                # 預けてあれば戻す。戻せば、呼び出し側が同じ会話を送ったときに
                # 前方一致して読み直しが消える（実測 165 秒 → 0.44 秒）。
                await restore_prompt_state(alias)
            except Exception:  # noqa: BLE001 - 戻せなくても読み込みは成立している
                logger.exception("prompt state restore failed for %s", alias)
            return True
        await asyncio.sleep(0.5)
    logger.warning("llama instance %s のモデル読込が時間内に完了しませんでした", alias)
    return False


async def ensure_ready_by_base_url(base_url: str, *, timeout_seconds: int = 240) -> bool:
    """base_urlのportが管理instanceならensure_readyする。対象外はTrue（素通し）。"""
    from urllib.parse import urlsplit

    try:
        port = urlsplit(base_url).port
    except ValueError:
        return True
    alias = resolve_instance_by_port(port) if port else None
    if alias is None:
        return True
    return await ensure_ready(alias, timeout_seconds=timeout_seconds)


async def ensure_role_ready(role: str, *, timeout_seconds: int = 240) -> str | None:
    """指定roleのinstanceを起動保証し、base_urlを返す（未登録/失敗はNone）。"""
    instance = find_role_instance(role)
    if instance is None:
        return None
    if await ensure_ready(str(instance["alias"]), timeout_seconds=timeout_seconds):
        return str(instance["base_url"])
    return None


def mark_used_by_base_url(base_url: str) -> str | None:
    """Control Deck経由の生成直前にinstanceの最終利用時刻を記録する。"""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(base_url)
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    alias = resolve_instance_by_port(port)
    if alias is None:
        return None
    cfg = get_config()
    if alias not in cfg["instances"]:
        return None
    cfg["instances"][alias]["last_used_at"] = _now_iso()
    if cfg.get("selected_alias") == alias:
        cfg["instance"] = dict(cfg["instances"][alias])
    _write_config(cfg)
    return alias


def _has_connected_clients(port: int) -> bool:
    """そのportへ接続中の *外部* clientがあるか。

    OpenCodeのような外部clientはControl Deckを経由しないため`last_used_at`が
    更新されない。利用中のinstanceを止めてしまわないよう、実接続を直接見る。

    自分自身の接続は数えない。HTTP clientは応答後も接続を保持するので、
    数えると「1度でもチャットしたら二度と降ろせない」になる。実測: AI
    アシスタントで1往復した後、解放は常に clients_connected で拒否され、
    画像生成は insufficient_capacity で落ちていた。
    ControlDeck自身の要求は release_on_request が drain で待つので、
    ここで重ねて見る必要がない。見ているのは外から来ている人だけである。
    """
    try:
        import os

        import psutil

        mine = {os.getpid()}
        try:
            mine.update(child.pid for child in psutil.Process().children(recursive=True))
        except psutil.Error:
            pass
        # server 側の socket（laddr.port == port）の pid は常に llama 自身なので、
        # そこからは誰が繋いでいるか分からない。client 側（raddr.port == port）を
        # 見る。そちらの pid が接続元である。
        from app.platforms import host

        # pid が読めない接続は外部として扱う。読めないことを「自分の
        # ものだ」と解釈すると、他人が使っている model を降ろしてしまう。
        return bool(host.client_pids(port) - mine)
    except Exception:  # noqa: BLE001 - 監視の失敗でunloadを止めない
        return False


def _opencode_session_uses(port: int, *, window_seconds: float, require_attached: bool = False) -> bool:
    """OpenCodeのTUIが「実際に使われている」か。

    セッションが存在するだけで保持し続けると、放置したTUIのせいでinstanceが
    永久にアンロードされない。tmuxのpane活動時刻を見て、idle判定と同じ窓に
    入っているものだけを利用中とみなす。
    """
    try:
        from app.features.registry import opencode_enabled

        if not opencode_enabled():
            return False
        from urllib.parse import urlsplit

        from app.integrations.opencode.provider import resolve_backend_port
        from app.terminals.manager import manager as terminals

        # ゲートウェイ経由だと base_url は ControlDeck のポートになるため、
        # 転送先まで解決した実ポートで判定する。直結時は従来どおり。
        if resolve_backend_port() != port:
            return False
        now = time.time()
        for session in terminals.list_sessions():
            if not session.get("alive", True):
                continue
            if "opencode" not in str(session.get("program") or "").lower():
                continue
            if require_attached and not session.get("attached"):
                continue
            activity = float(session.get("activity_at") or 0)
            if activity and now - activity <= window_seconds:
                return True
        return False
    except Exception:  # noqa: BLE001 - 監視の失敗でunloadを止めない
        return False


def _opencode_endpoint_needing_revive(window_seconds: float) -> int | None:
    """Read feature, terminal and runtime state outside the event loop."""
    from app.integrations.opencode.provider import get_settings, is_gateway_url, resolve_backend_port

    # Gateway requests start their own endpoint. Do not run an unnecessary
    # feature --version subprocess from the periodic monitor in this case.
    if is_gateway_url(str(get_settings().get("base_url") or "")):
        return None
    from app.features.registry import opencode_enabled

    if not opencode_enabled():
        return None
    port = resolve_backend_port()
    if not port or not _opencode_session_uses(int(port), window_seconds=window_seconds, require_attached=True):
        return None
    if any(int(item.get("port") or 0) == int(port) and item.get("loaded") for item in list_instances()):
        return None
    return int(port)


async def _revive_endpoint_for_opencode(window_seconds: float) -> None:
    """直結設定のOpenCode TUIが生きているのにendpointが落ちていたら起こし直す。

    直結だと停止中は「呼んでも応答がない」状態になるため、セッションがある間は起動を
    保つ。ゲートウェイ経由ならリクエスト時にオンデマンド起動されるので、使っていない
    間に起こし直さない（意図しないモデルのロードを増やさない）。
    """
    import asyncio

    try:
        port = await asyncio.to_thread(_opencode_endpoint_needing_revive, window_seconds)
        if port is None:
            return
        logger.info("OpenCodeセッションのためllama.cppを再起動します: port=%s", port)
        await ensure_ready_by_base_url(f"http://127.0.0.1:{int(port)}/v1")
    except Exception:  # noqa: BLE001 - 監視ループを落とさない
        logger.exception("OpenCode endpoint revive failed")


async def idle_unload_loop() -> None:
    """共通runtime policyに従い、Control Deck利用のないllama instanceを停止する。"""
    import asyncio
    from datetime import datetime

    while True:
        try:
            await asyncio.sleep(60)
            from app.models_mgmt.runtime_policy import get_policy

            policy = await asyncio.to_thread(get_policy)
            if not policy.idle_unload_enabled:
                continue
            from app.models_mgmt import llm_trace

            for item in await asyncio.to_thread(list_instances):
                if not item.get("loaded") or item.get("idle_exclude"):
                    continue
                raw = str(item.get("last_used_at") or "")
                try:
                    last = datetime.fromisoformat(raw).timestamp()
                except ValueError:
                    # 利用時刻不明の既存unitを勝手に止めない。
                    continue
                # P2: 直近に降ろしてすぐ読み直されたモデルは待ちを伸ばす（上限つき。使われなくなれば元へ）
                wait_minutes = llm_trace.effective_idle_minutes(str(item["alias"]), policy)
                if last >= time.time() - wait_minutes * 60:
                    continue
                port = int(item.get("port") or 0)
                # Control Deck経由でない利用（OpenCode等）を止めない。使用中なら時計を進める。
                if port and (
                    await asyncio.to_thread(_has_connected_clients, port)
                    or await asyncio.to_thread(
                        _opencode_session_uses, port, window_seconds=wait_minutes * 60,
                    )
                ):
                    await asyncio.to_thread(mark_used_by_base_url, f"http://127.0.0.1:{port}/v1")
                    continue
                await asyncio.to_thread(stop_instance, str(item["alias"]))
                from app.models_mgmt import local_llm as _local_llm

                _local_llm.invalidate_instances()      # P1: 解放したので、使い回している一覧を捨てる
                logger.info("idle llama.cpp instance unloaded: %s", item["alias"])
                # P2: 解放の履歴を残す（次の待ちを伸ばすかの材料）
                llm_trace.idle_release("llama.cpp", str(item["alias"]), policy.idle_unload_minutes)
            await _revive_endpoint_for_opencode(policy.idle_unload_minutes * 60)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("llama idle unload loop error")


# --help の出力は版ごとに固定。起動のたびに読み直さず、実体のパスで memo 化する。
_HELP_CACHE: dict[str, str] = {}


def _help_text_sync() -> str:
    """--help を同期で読む（unit生成など同期経路用）。実体パスで memo 化する。"""
    import subprocess

    if not is_installed():
        return ""
    key = str(server_path().resolve())
    if key in _HELP_CACHE:
        return _HELP_CACHE[key]
    try:
        result = subprocess.run(
            [str(server_path()), "--help"], capture_output=True, timeout=15, check=False,
            env=part_env(LD_LIBRARY_PATH=str(_lib_dir())),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (result.stdout or b"").decode(errors="replace")
    _HELP_CACHE.clear()  # 保持するのは現行版だけ
    _HELP_CACHE[key] = text
    return text


async def _help_text() -> str:
    """稼働バイナリの --help を返す（取得失敗時は空）。"""
    import asyncio

    if not is_installed():
        return ""
    key = str(server_path().resolve())
    if key in _HELP_CACHE:
        return _HELP_CACHE[key]
    try:
        env = part_env(LD_LIBRARY_PATH=str(_lib_dir()))
        proc = await asyncio.create_subprocess_exec(
            str(server_path()), "--help",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    except Exception:
        return ""
    text = out.decode(errors="replace")
    _HELP_CACHE.clear()  # 版が変わったら捨てる（保持するのは現行版だけ）
    _HELP_CACHE[key] = text
    return text


async def detect_options() -> list[str]:
    """稼働バイナリの --help から利用可能なオプション（--xxx）を抽出する（UI 用）。

    実在しないオプションを UI に出さないため。取得失敗時は空。
    """
    text = await _help_text()
    return sorted(set(re.findall(r"(--[a-z][a-z0-9\-]+)", text))) if text else []


def _load_mode_from_legacy(instance: dict) -> str:
    """旧 mmap/mlock 設定を --load-mode の値へ写す。既定どおりなら空（指定しない）。"""
    mmap_on = bool(instance.get("mmap", True))
    mlock_on = bool(instance.get("mlock", False))
    if mmap_on and mlock_on:
        return "mmap+mlock"
    if mlock_on:
        return "mlock"
    if not mmap_on:
        return "none"
    return ""  # mmap のみ = バイナリ既定の auto と同じ


def supports_load_mode() -> bool:
    """稼働バイナリが --load-mode を持つか。

    unit 生成（同期）から呼ぶため、実体パスで memo 化した --help を同期で読む。
    版ごとに1回だけプロセスを起こす。読めなければ「持たない」に倒し、
    従来の --mmap / --mlock を使う（古いバイナリでも起動できる側へ倒す）。
    """
    return "--load-mode" in _help_text_sync()


async def detect_spec_types() -> list[str]:
    """稼働バイナリが受け付ける --spec-type の値を返す。

    種別は版ごとに増える（b10793 で dflash / dspark / eagle3 等が追加された）。
    UI へはバイナリが実際に持つものだけを出し、こちらのハードコードで古くならない
    ようにする。読めなければ既知の上位集合へ落とす。
    """
    flags_text = await _help_text()
    if not flags_text:
        return list(SPEC_TYPES)
    match = re.search(r"--spec-type\s+([a-z0-9,\-]+)", flags_text)
    if not match:
        return list(SPEC_TYPES)
    found = [value for value in match.group(1).split(",") if value in SPEC_TYPES]
    return found or list(SPEC_TYPES)


# ---- 空き容量（KVプール）の観測と受け入れ制御 ----

# 実測: ctx_size の 97% まで詰めると "Context size has been exceeded" で
# 実行中のリクエストごと失敗する。74% は問題なく通った。
# 枯渇は待機ではなく即エラーなので、安全側の余白を既定で確保する。
KV_HEADROOM_RATIO = 0.85


# エンドポイント別の (観測時刻, 生成トークン累計) の履歴。
# llama.cpp の predicted_tokens_seconds は「直近に完了した1リクエストの速度」で、
# 並列で回したときの全体量が見えないうえ、完了までずっと0のままになる。
# 累計の差分から全slot合算のスループットを出し、並列化の効果を見えるようにする。
_THROUGHPUT_SAMPLES: dict[int, deque[tuple[float, float]]] = {}
# 動いていない間に画面へ残す、直前に測った速さ（(port, "decode"|"prefill") → tok/s。decode は 1 本あたり）。
_LAST_RATE: dict[tuple[int, str], float] = {}
# 直前の1点だけを基準にすると、画面を複数開いてポーリング間隔が詰まったときに
# 「差分が短すぎて計算できない」が続く。一定の窓で最古の点と比べる。
#
# 窓は見に来る間隔より広く取る。狭いと、前回の点が毎回窓から出て捨てられ、
# 手元に1点しか残らないので常に 0 になる。画面は 3 秒ごとに見に来るが、携帯の
# 回線や tunnel 越しではその倍以上に開く。実測（2026-09-06、12 秒間隔で観測）
# では KV が 85,503 → 86,055 と動いているのに tok/s は 0.0 のままだった。
THROUGHPUT_WINDOW_SECONDS = 45.0
THROUGHPUT_MIN_INTERVAL_SECONDS = 2.0
# これ以上間が空いたら、その間の平均は実態を表さないので測り直す。
THROUGHPUT_STALE_SECONDS = 120.0


# 流れを見て分かる段階。slot の状態には出ない。
#
# llama.cpp は推論の中身を reasoning_content として流す。/slots が返すのは
# is_processing と n_decoded だけで、推論と本文の区別は付かない。ゲートウェイが
# 中継の途中で見て、ここへ置く。
_STREAM_PHASE: dict[int, str] = {}


def set_stream_phase(port: int, phase: str | None) -> None:
    if phase is None:
        _STREAM_PHASE.pop(int(port), None)
    else:
        _STREAM_PHASE[int(port)] = phase


def stream_phase(port: int) -> str | None:
    return _STREAM_PHASE.get(int(port))


def _throughput(port: int, tokens_total: float) -> float:
    """生成トークン累計の差分から、全slot合算の tok/s を出す。

    呼び出し間隔に依存しないよう、窓の中で最も古い観測点と比較する。
    """
    now = time.monotonic()
    samples = _THROUGHPUT_SAMPLES.setdefault(int(port), deque(maxlen=64))
    # 大きく巻き戻ったらサーバー再起動とみなして基準を捨てる。
    if samples and tokens_total < samples[-1][1] * 0.5:
        samples.clear()
    # 窓から出た点は捨てる。ただし最後の1点は残す。
    #
    # 全部捨てると手元に1点しか無くなり 0 を返すしかない。見に来る間隔が窓より
    # 広い相手にはそれが毎回起きるので、生成中でもずっと 0 のままになる。
    # 残しておけば、間隔が広い相手にも「その間の平均」を返せる。
    while len(samples) > 1 and now - samples[0][0] > THROUGHPUT_WINDOW_SECONDS:
        samples.popleft()
    # 残した1点が古すぎるときは、それを基準に平均しても実態とかけ離れる。
    # 生成が止まっていた時間まで割り算に入るためで、ここは捨てて測り直す。
    if samples and now - samples[-1][0] > THROUGHPUT_STALE_SECONDS:
        samples.clear()
    samples.append((now, tokens_total))
    if len(samples) < 2:
        return 0.0
    oldest_at = samples[0][0]
    elapsed = now - oldest_at
    if elapsed < THROUGHPUT_MIN_INTERVAL_SECONDS:
        return 0.0
    # 窓全体の平均にしない。動いていない間（累計が増えない間隔）まで割り算に入れると、数秒の生成や
    # 前処理が窓の 45 秒で薄まり、実際の 1/3〜1/10 に見える（前処理は 1,000 tok/s が 100 台になる）。
    # 累計が増えた間隔だけの合計で割り、「動いている間の速さ」を返す。
    moved_tokens = moved_seconds = 0.0
    for (t0, v0), (t1, v1) in zip(samples, list(samples)[1:]):
        if v1 > v0 and t1 > t0:
            moved_tokens += v1 - v0
            moved_seconds += t1 - t0
    return moved_tokens / moved_seconds if moved_seconds > 0 else 0.0


async def endpoint_capacity(port: int) -> dict:
    """エンドポイントのKVプール使用状況。

    kv_unified では ctx_size が「全sequenceで共有するプール総量」になる。
    /slots の n_ctx は各slotの上限であって予約ではないため、
    使用量は稼働中slotの prompt + 生成済みトークンの合計で見る。
    """
    result = {
        "port": int(port), "available": False, "slots": 0, "busy": 0,
        "ctx_total": 0, "ctx_used": 0, "ctx_free": 0, "usable": 0,
        "deferred": 0, "accepting": False,
        "tokens_per_second": 0.0, "tokens_per_second_single": 0.0,
        "prefill_tokens_per_second": 0.0, "prefilling": 0,
        "prompt_tokens": 0, "prompt_tokens_done": 0, "phase": "idle",
    }
    base = f"http://127.0.0.1:{int(port)}"
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=3) as client:
            slots_response = await client.get(f"{base}/slots")
            slots = slots_response.json()
            if not isinstance(slots, list) or not slots:
                return result
            used = 0
            busy = 0
            decoding = 0
            # いま何をしているか。前処理と生成は速さの桁が違う（実測 ROCm で
            # 前処理 約 1,000 tok/s、生成 約 50 tok/s）ので、同じ「tok/s」として
            # 出すと読めない。どちらの最中かを添える。
            prefilling = 0
            prompt_total = 0
            prompt_done = 0
            for slot in slots:
                if not slot.get("is_processing"):
                    continue
                busy += 1
                decoded = 0
                nxt = slot.get("next_token")
                if isinstance(nxt, list) and nxt:
                    decoded = int(nxt[0].get("n_decoded") or 0)
                decoding += decoded
                used += int(slot.get("n_prompt_tokens") or 0) + decoded
                if decoded == 0:
                    # まだ一つも作っていない＝プロンプトを読んでいる最中である。
                    prefilling += 1
                    prompt_total += int(slot.get("n_prompt_tokens") or 0)
                    prompt_done += int(slot.get("n_prompt_tokens_processed") or 0)
            total = int(slots[0].get("n_ctx") or 0)
            usable = int(total * KV_HEADROOM_RATIO)
            result.update({
                "available": True, "slots": len(slots), "busy": busy,
                "ctx_total": total, "ctx_used": used,
                "ctx_free": max(0, usable - used), "usable": usable,
                "accepting": busy < len(slots) and used < usable,
            })
            try:
                metrics = (await client.get(f"{base}/metrics")).text
                values: dict[str, float] = {}
                for line in metrics.splitlines():
                    if not line.startswith("llamacpp:"):
                        continue
                    key, _, raw = line.partition(" ")
                    try:
                        values[key] = float(raw)
                    except ValueError:
                        continue
                result["deferred"] = int(values.get("llamacpp:requests_deferred", 0))
                # 合算と1本あたりを分けて出す。並列にすると1本は遅くなるが合算は伸びる、
                # という並列化の効き方をそのまま見せる。
                # tokens_predicted_total はリクエスト完了時にしか増えないので、
                # 生成中のslotが持つ n_decoded を足して進行分まで含めた累計にする。
                rate = _throughput(port, values.get("llamacpp:tokens_predicted_total", 0.0) + decoding)
                generating = busy - prefilling
                # 合算は「いま生成している間」だけ出す。生成していないときに窓の残りを出すと、前処理中や
                # 終わった後に古い値が現在の速さに見える。
                result["tokens_per_second"] = round(rate, 1) if generating > 0 else 0.0
                # 1本あたりは合算を「生成している slot の数」で割る（前処理中の slot で割ると実際より遅く出る）。
                # llama.cpp の predicted_tokens_seconds は完了するまで0のままで、生成中に見えない。
                # 動いていない間は直前の値を残す（画面は「前回」と添える）。
                if rate > 0:
                    _LAST_RATE[(int(port), "decode")] = rate / max(1, generating)
                result["tokens_per_second_single"] = round(_LAST_RATE.get((int(port), "decode"), 0.0), 1)
                # 前処理の速さは別に数える。tokens_predicted_total は生成した数
                # なので、読んでいる最中は 0 のままで動かない。
                result["prefilling"] = prefilling
                result["prompt_tokens"] = prompt_total
                result["prompt_tokens_done"] = prompt_done
                # 流れから分かる段階を優先する。prefill かどうかは slot から
                # 分かるが、推論と本文の区別は流れにしか出ない。
                streamed = stream_phase(port)
                result["phase"] = (
                    "prefill" if prefilling and prefilling == busy
                    else streamed if busy and streamed
                    else "generate" if busy
                    else "idle"
                )
                # 生成とは別の観測列で数える。負の port を鍵にするのは、実在の
                # port と衝突しないためである。
                prefill_rate = _throughput(
                    -int(port),
                    values.get("llamacpp:prompt_tokens_total", 0.0) + prompt_done,
                )
                # 読んでいる間は計測中の値、読み終わったら直前に測った値（画面は「前回」と添える）。
                if prefill_rate > 0:
                    _LAST_RATE[(int(port), "prefill")] = prefill_rate
                result["prefill_tokens_per_second"] = round(_LAST_RATE.get((int(port), "prefill"), 0.0), 1)
            except (httpx.HTTPError, ValueError, IndexError):
                pass
    except (httpx.HTTPError, ValueError, TypeError):
        return result
    return result


async def await_capacity(port: int, needed_tokens: int = 0, *, timeout_seconds: float = 120) -> dict:
    """KVプールに空きが出るまで待つ。

    llama.cpp はプールが尽きると待たずに 500 を返し、しかも**実行中の他の
    リクエストごと**失敗させる。投げる前に空くのを待つ方が、全体の失敗を防げる。
    slot が空いていても総量が足りなければ待つ。
    """
    import asyncio

    deadline = asyncio.get_event_loop().time() + timeout_seconds
    last = await endpoint_capacity(port)
    if not last.get("available"):
        return last  # 管理外/停止中は素通し（呼び出し側が従来どおり扱う）
    while asyncio.get_event_loop().time() < deadline:
        if last["busy"] == 0:
            return last  # 誰も使っていないなら待つ意味がない
        if last["accepting"] and last["ctx_free"] >= needed_tokens:
            return last
        await asyncio.sleep(1)
        last = await endpoint_capacity(port)
        if not last.get("available"):
            return last
    logger.warning("KVプールの空き待ちがtimeoutしました: port=%s needed=%s", port, needed_tokens)
    return last


def release_reason(item: dict, *, include_helpers: bool = False) -> str:
    """Why an explicit release must be refused, or "" when it may proceed.

    An explicit release is not the idle unload, and must not reuse the idle
    unload's 30-minute "somebody used this recently" window.

    The idle loop asks "did anyone touch this lately?" because nobody asked for
    the memory, so the safe answer is to keep the model warm. An explicit
    release is the opposite situation: a consumer needs that memory *now* for
    its own work. On a single GPU, honouring a 30-minute recency window would
    mean that while an OpenCode session is open no add-on can ever obtain the
    GPU, and the capability would be dead in exactly the case it exists for.
    Measured on this machine: the resident model holds 31,495,229,440 bytes of
    VRAM, and coming back costs 10.038 s through ensure_ready.

    What still refuses:
      the caller drains in-flight gateway requests first, so no running
      inference is ever cut (that guard lives in the resource provider)
      a live TCP connection means somebody is mid-stream right now
      idle_exclude is the operator's explicit "never release this"
      non-llm roles (embedding / reranker), unless include_helpers says the
      caller has already found that releasing the LLMs was not enough. Keeping
      a 1.16GB helper resident must not be the reason a 33.35GB workload
      cannot run on a 34.2GB card.
    """
    role = str(item.get("role", "llm"))
    if role != "llm" and not (include_helpers and role in {"embedding", "reranker"}):
        return "not_an_llm_instance"
    if item.get("idle_exclude"):
        return "idle_excluded"
    port = int(item.get("port") or 0)
    if not port:
        return "unknown_port"
    if _has_connected_clients(port):
        return "clients_connected"
    return ""


async def release_loaded_llms(
    *, include_helpers: bool = False, preserve_state: bool = False
) -> tuple[bool, str, int]:
    """Unload every llm instance that nobody is using right now.

    ``include_helpers`` extends this to the embedding and reranker instances.
    They are excluded by default because they are small and RAG leans on them
    constantly, so evicting them for every turn would be pure churn. But small
    is not free: a 1.16GB embedding model resident on a 34.2GB card leaves
    33.05GB, and an image model measured at 33.35GB then cannot be admitted at
    all. Observed exactly that — bge-m3 loaded, FLUX refused with
    insufficient_capacity while the GPU looked idle. Keeping a helper resident
    must not be the reason a real workload cannot run.

    In-flight requests are drained by the caller before this runs. Whatever is
    released comes back on demand through ensure_ready, so a consumer that
    needs the model again pays a reload rather than losing its work.

    The returned byte count is the size of the model files that were unloaded.
    Actual VRAM released is larger because the KV cache goes with it: measured
    16,464,440,224 bytes of model against 31,495,229,440 bytes of VRAM.
    """
    import asyncio

    wanted = {"llm", "embedding", "reranker"} if include_helpers else {"llm"}
    running = [item for item in list_instances() if item.get("loaded")]
    running = [item for item in running if str(item.get("role", "llm")) in wanted]
    if not running:
        return True, "already_released", 0

    for item in running:
        reason = release_reason(item, include_helpers=include_helpers)
        if reason:
            return False, reason, 0
    released_model_bytes = 0
    for item in running:
        try:
            released_model_bytes += Path(str(item.get("model_path") or "")).stat().st_size
        except OSError:
            pass
        ok, detail = await asyncio.to_thread(
            functools.partial(
                stop_instance, str(item.get("alias") or "llama"), preserve_state=preserve_state
            )
        )
        if not ok:
            logger.warning("explicit llama release failed for %s: %s", item.get("alias"), detail)
            return False, "stop_failed", 0
    return True, "released", released_model_bytes
