"""ルートマップの妥当性検証（静的。コードは実行しない）。`./deck.sh route-verify`。

目的: 地図（app/route_map.py）が「コードの実際と合っているか」を機械で確かめる。
  1. owner の実在、callers・tools・kinds の実在と、逆向き（地図にだけあって、コードから消えたもの）
  2. 守りの主張の裏付け: guards の各印について、owner のファイル（とそれが import する app の module）に
     その守りの実装（印ごとの目印）が見つかること。見つからない主張は「主張が裏付けられない」で不合格
  3. 守りなしのルートの一覧（不合格にしない）
  5. loopback の LLM ランタイムへの呼び出しの網羅（2026-12-01）: runtime_provider の呼び出し口（provider_for_request・provider_for_base_url・post_json）を
     import するファイル、または LLM の経路（/chat/completions・/embeddings・/rerank）を組み立てる文字列を持つファイルは、area=llm のルートの owner か、
     LLM_CALL_ALLOWED（理由つき）でなければ不合格。地図に無い道から 127.0.0.1 のランタイムを叩く関数が増えるのを止める
  4. 外部への出口の網羅: 通信の呼び出し（httpx・requests・urlopen・aiohttp）を持つファイルのうち、
     guarded_client / ensure_external_allowed を通らず、地図の egress の owner でもないものは「地図の外の出口」で不合格
      （内部だけの宛先のものは ALLOWED_EGRESS に理由つきで載せる）

既知の不合格は KNOWN_GAPS に（理由と直す担当の課題つきで）明示する。黙って許さない: 直ったのに残っている項目も不合格にする。
根拠: 2026-11-29 利用者「ルートマップに妥当性検証を」。
"""
from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from app import route_map

REPO = route_map.REPO
APP = REPO / "backend" / "app"

# ------------------------------------------------------------ 守りの印 → 実装の目印（owner の本文に探す）
GUARD_MARKERS: dict[str, tuple[str, ...]] = {
    "local_only": ("require_local_target", "local_only=True", "require_local_for", "require_local_endpoint", "local_only"),
    "confidential": ("confidential_request_kwargs", "in_confidential_scope", "ensure_external_allowed",
                     "refuse_confidential_cloud", "protection.", "confidential"),
    # オフライン・機密判定だけでは DNS / IP / リダイレクトの宛先検査の裏付けにならない。
    "ssrf_guard": ("guarded_client", "guarded_transport", "guarded_sync_client", "pinned_client", "pinned_get_sync", "pinned_stream_sync",
                   "allowed_endpoint"),
    "destination_policy": ("check_destination",),
    "auth": ("require_permission", "require_admin", "_team_for", "require_user", "get_current_user",
             "compare_digest", "hmac.", "Bearer", "authorization"),
    "content_fingerprint": ("content_guard", "refuse_protected_content"),
    "audit": ("audit.record", "record_audit", "audit_log", "audit_event"),
    "path_check": ("realpath", "is_relative_to", "resolve("),
    # 「値を持たない」という否定の主張は静的には証明できない。暗号化・0600・伏せ字の実装が在ることだけを裏付けにする
    "no_secrets": ("secretbox", "crypto", "settings_keys", "keystore", "0600", "chmod", "redact", "mask_secret"),
    "peer_allowlist": ("peer_allowed", "allowed_peers", "ip_network"),
    "loopback": ("127.0.0.1", "is_loopback", "require_loopback", "localhost"),
    # 許可・設定・承認は実装が多様（外部送信の許可・権限・Add-on の許可など）。広い目印で「何か無いか」だけ見る
    "approval": ("ensure_external_allowed", "require_permission", "require_admin", "approv", "allowed_origins",
                 "consent", "confirm", "enabled", "allow"),
}

# 入口（router など）に守りが在る印。owner を import する側のファイルも「呼び出し側の守り」として探す
ENTRANCE_GUARDS = ("auth", "audit", "approval", "path_check")

# ------------------------------------------------------------ 外部への出口の検出
NETWORK_CALLS = {"httpx.Client", "httpx.AsyncClient",
                 # 一回きりの呼び出しと、もっと下の層。2026-12-23 まで数えておらず、素の httpx.stream での外部の取得を見逃していた
                 *(f"httpx.{verb}" for verb in ("get", "post", "put", "patch", "delete", "head", "options", "request", "stream",
                                                "HTTPTransport", "AsyncHTTPTransport")),
                 "socket.create_connection", "asyncio.open_connection", "websockets.connect", "smtplib.SMTP", "smtplib.SMTP_SSL",
                 "http.client.HTTPConnection", "http.client.HTTPSConnection", "urllib.request.urlretrieve", "snapshot_download",
                 "hf_hub_download",
                 "urllib.request.urlopen", "urlopen",
                 "requests.get", "requests.post", "requests.put", "requests.delete", "requests.request",
                 "requests.head", "requests.patch", "requests.Session", "aiohttp.ClientSession"}
GUARD_CALLS = {"guarded_client", "guarded_transport", "guarded_sync_client", "pinned_client", "pinned_get_sync",
               "pinned_stream_sync"}
# ensure_external_allowed は「秘密の会話・オフラインでは外へ出さない」関所で、宛先（内部アドレス・リダイレクト）は検査しない。
# 2026-12-01 まではこれだけで出口の検査を通ったことにしていたので、素の httpx で任意の宛先へ出る呼び出しを見逃していた。
# いまは宛先の検査（guarded_* / pinned_*）を通る呼び出しだけを「検査済み」とする
# 出口の検査を実装する側（定義そのもの）は対象外
# The registered LLM adapter applies a different policy. Record only the scoped,
# reviewed calls, not every file that happens to call something named check_destination.
POLICY_EGRESS_CALLS = {
    ("backend/app/models_mgmt/runtime_provider.py", "post_json"),
    ("backend/app/models_mgmt/runtime_provider.py", "OpenAICompatibleRuntimeProvider._stream_lines"),
}

EGRESS_IMPLEMENTERS = {"backend/app/security/offline.py"}

# 内部だけへ出るファイル（理由つき）。外へ出うるものは入れず、KNOWN_GAPS に書く。
ALLOWED_EGRESS: dict[str, str] = {
    "backend/app/diagnostics/selftest.py": "宛先は 127.0.0.1:ポート（登録したランタイムの health）",
    "backend/app/maintenance/egress_proxy.py": "箱からの外向きの中継そのもの。decide（許可した名前とポートだけ）→ 名前解決 → public_addresses（公開のアドレスだけ）→ その IP へ接続",
    "backend/app/monitoring/fan_tune.py": "宛先は管理下の llama-server（登録の instance の base_url）だけ",
    "backend/app/news/imagegen_worker.py": "取得は Hugging Face の公式の部品だけ（リポジトリと版をコードに固定。リダイレクトは huggingface_hub が追う）",
    "backend/app/remote_desktop/guacd.py": "宛先は 127.0.0.1 の guacd だけ",
    "backend/app/remote_desktop/service.py": "宛先は管理者が登録したリモート接続先（待ち受けの有無だけを見る。認証情報は送らない）",
    "backend/app/addon_runtime/retrieval_ai.py": "宛先は loopback だけ（retrieval endpoint must be loopback の検査）",
    "backend/app/applications/webview.py": "宛先は 127.0.0.1:登録ポート（管理アプリの画面の中継）",
    "backend/app/project_lab/webview.py": "宛先は 127.0.0.1:登録ポート（Project Lab のプレビューの中継）",
    "backend/app/news/cpu_llm.py": "宛先は 127.0.0.1 の CPU 用 llama-server だけ（モデルの取得は egress の pinned_stream_sync）",
    "backend/app/simbench/ocr_cpu.py": "宛先は 127.0.0.1 の CPU 用 llama-server だけ（講座の --ocr-device cpu。取得はしない）",
    "backend/app/workflows/chat_persist.py": "宛先は 127.0.0.1 の llama.cpp の /slots だけ",
    "backend/app/workflows/searxng.py": "宛先は同じ機械の SearXNG の healthz",
    "backend/app/maintenance/sandbox.py": "宛先は 127.0.0.1（箱のゲートウェイ・本体の health）だけ",
    "backend/app/maintenance/sandbox_gateway.py": "箱からの中継。宛先はホストの loopback のゲートウェイ・MCP だけ（外部は中継が断つ）",
    "backend/app/skills/scan/llm.py": "宛先は本番の LLM ゲートウェイ（loopback）で、cloud:・auto・空のモデルは送る直前に断る（require_local_model）。機密の印つき",
    "backend/app/maintenance/visual_review.py": "宛先は本番の LLM ゲートウェイ（loopback）で、外部・cloud のモデルは選ばない（pick_models）",
    "backend/app/models_mgmt/container_runtime.py": "宛先は 127.0.0.1:ポート（コンテナランタイムの health）",
    "backend/app/models_mgmt/router.py": "宛先は 127.0.0.1:ポート（/metrics）",
    "backend/app/models_mgmt/capacity.py": "宛先は 127.0.0.1:ポート（/metrics）。models_mgmt/router.py から切り出した（ホームの要約と共有）",
    "backend/app/models_mgmt/strata_gateway.py": "宛先は 127.0.0.1:ポート（Strata の health・metrics）",
    "backend/app/models_mgmt/llama.py": "宛先は 127.0.0.1:ポート（llama-server の health・slots）",
    "backend/app/models_mgmt/ai_gateway.py": "上流は loopback の中継だけ（ip_address(...).is_loopback の検査）",
    "backend/app/models_mgmt/providers.py": "宛先は 127.0.0.1 のローカルの LLM の探索",
    "backend/app/models_mgmt/gateway.py": "宛先は登録済みのランタイムとミラーの上流（利用者の設定）。外部モデルは cloud.py の経路",
    "backend/app/models_mgmt/gateway_infer.py": "宛先は管理下の埋め込み・reranker のランタイム（127.0.0.1 のポート。登録の instance から決める）だけ。ノードへは node_router の http_client",
    "backend/app/integrations/opencode/chat_server.py": "宛先は 127.0.0.1 の OpenCode serve・ゲートウェイ（trust_env=False）",
    "backend/app/integrations/opencode/addon_mcp_bridge.py": "宛先は本体の MCP（loopback。橋は箱の外のホストで動く）",
    "backend/app/addons/ops_tools.py": "宛先は 127.0.0.1（本体・Noesis の health。URL は引数で渡せない固定のパス）だけ",
    "backend/app/addons/health.py": "宛先は loopback か addons.allowed_origins（利用者が許した origin）だけ（approved_health_url）",
    "backend/app/addons/execution.py": "宛先は登録済み Add-on の runtime（loopback か allowed_origins）",
    "backend/app/addons/proxy.py": "宛先は登録済み Add-on の runtime（loopback か allowed_origins）",
    "backend/app/skills/execution.py": "宛先は approved_health_url（loopback か allowed_origins）",
    "backend/app/resources/addon_provider.py": "宛先は登録済み Add-on の資源の入口（loopback か allowed_origins）",
}


# LLM のランタイムを叩く呼び出し口（import したらその道を使う）と、LLM の経路の文字列の末尾
LLM_CALL_NAMES = {"provider_for_request", "provider_for_base_url", "post_json"}
LLM_PATH_SUFFIXES = ("/chat/completions", "/embeddings", "/rerank")
# 地図の llm の owner でなくてよい LLM 呼び出し（理由つき）。LLM の利用の道ではないもの・別の領域の道で守られているもの
LLM_CALL_ALLOWED: dict[str, str] = {
    "backend/app/security/chat_local.py": "provider_for_base_url は登録された種類を照合するだけ。生成は既存の llm-gw-assistant / llm-direct-local を通る",
    "backend/app/monitoring/fan_tune.py": "ファンの調律の負荷（llama を直接叩く・負荷の発生が目的で LLM の利用ではない。docs/design-llm-route-optimization.md 付録 G）",
    "backend/app/flow_app/bundle/flowapp/runner.py": "生成した App の実行器（別プロセス・設定の base_url。地図は external 領域の ext-flowapp-llm）",
    "backend/app/maintenance/sandbox_gateway.py": "箱からの中継（sbx 領域。通すのはゲートウェイの chat だけで、本番のゲートウェイが llm-gw-opencode として検査する）",
}


# egress の owner のファイルの中でも、呼び出し（それを含む関数）ごとに内部だけ・検査済みと言えるもの（理由つき。キーは "ファイル::関数"）
ALLOWED_CALLS: dict[str, str] = {
    "backend/app/alerts/notify.py::_get_socket": "接続先は _send_email が検査したアドレス（_pinned）に固定",
    "backend/app/maintenance/cli_box.py::start_assistant": "宛先は 127.0.0.1（箱の中継が待ち受けたかの確認）",
    "backend/app/web_collector/egress.py::guarded_transport": "出口の検査そのものの定義（GuardedBackend へ差し替える）",
    "backend/app/web_collector/egress.py::open_guarded": "出口の検査そのものの定義（検査済みの IP へ接続）",
    "backend/app/features/release_bundle.py::_wait_health": "更新したサービス自身の health（同じ機械）",
    "backend/app/features/release_bundle.py::health": "導入したサービス自身の health_url（同じ機械）",
    "backend/app/maintenance/self_update.py::_health_check": "宛先は 127.0.0.1:本体のポートだけ",
    "backend/app/models_mgmt/maya_s.py::health": "宛先は 127.0.0.1:ポートだけ",
    "backend/app/models_mgmt/maya_s.py::prompt_room": "宛先は 127.0.0.1:ポートだけ",
    "backend/app/news/hub_discovery.py::_probe_url": "宛先は 127.0.0.1:8790 だけ",
    "backend/app/models_mgmt/radiance.py::prompt_room": "宛先は 127.0.0.1:ポートだけ",
    "backend/app/models_mgmt/sly_radiance.py::prompt_room": "宛先は 127.0.0.1:ポートだけ",
    "backend/app/web_collector/egress.py::guarded_sync_client": "出口の検査そのものの定義（GuardedSyncBackend が名前解決→全アドレス検査→検査済みの IP へ接続）",
    "backend/app/alerts/webpush.py::send_to": "送る前に send_one が allowed_endpoint（既知の push service の許可リスト）で検査する",
}


@dataclass(frozen=True)
class Gap:
    reason: str
    issue: str  # 直す担当の課題
    risk: str   # 危険度（高・中・低）


# 既知の不合格。キーは (ルート id か ファイル, 検査の名前)。直ったら消す（残っていると不合格になる）。
_PUBLIC = "公開情報の取得で機密は送らない。ただし guarded_client を通らず、オフラインの設定・内部アドレス拒否が効かない"
_ISSUE_CALL = "route-verify 課題: この呼び出しを guarded_client へ寄せる（または許可の理由を ALLOWED_CALLS に書く）"
_ISSUE_EGRESS = "route-verify 課題: 地図の外の出口を guarded_client へ寄せ、egress のルートとして地図に足す"
KNOWN_GAPS: dict[tuple[str, str], Gap] = {
    # --- 判定は関所へ集めた（access_gate・caller_tier）。次は「関所の外に残る呼び出し」で、判定ではなく実行元の本人確認・LLM の出口・
    #     Nexarch の閉じたチームの名前の判定。理由と次の手を書いて残す（2026-12-20）
    ("backend/app/workflows/chat_persist.py", "knowledge-gate:judge-exception"): Gap(
        "chat_local.registered / serving / require_local_choice（実行元の本人確認＝この PC のユニットのリスナーの確認と、鍵の会話で外部を断る例外化）。断るかの判定は access_gate.refuse_external_model、区分は caller_tier",
        "段 B: 本人確認を caller_tier の verify へ移す", "低"),
    ("backend/app/models_mgmt/runtime_provider.py", "knowledge-gate:judge-exception"): Gap(
        "chat_local.serving（managed_chat の要求の送信前の本人確認）。LLM の出口の検査 check_destination は関所 llm-destination（送信の直前の検査。区分の規則は caller_tier と同じ）",
        "段 B: check_destination の区分を caller_tier へ寄せる", "低"),
    ("backend/app/companion/talk.py", "knowledge-gate:judge-exception"): Gap(
        "offline.local_target（機器の会話の既定の行き先を手元の LLM にする）", "段 B: 機器の会話も 409 と理由にそろえる", "低"),
    ("backend/app/memory/service.py", "knowledge-gate:judge-exception"): Gap(
        "offline.local_target・chat_local.registered（記憶を作る LLM が確認済みのローカルか。記憶は知識の入口ではない）", "段 B: caller_tier の verify へ", "低"),
    ("backend/app/commander/teams.py", "knowledge-gate:judge-exception"): Gap(
        "local_model_problem（Nexarch の閉じたチームで使えるモデルの名前の判定。Zen・Go のモデルは接続先の URL を持たず caller_tier の接続先の区分で決められない）。CLI の種類の区分は caller_tier.tier_of_actor",
        "段 B: Zen・Go のモデルを caller_tier の外部として表に持つ", "中"),
    # --- 呼び出しごとの検査（egress の owner でも、出口の検査を通らない呼び出し）
    # --- 守りの主張が裏付けられないもの
}


# ------------------------------------------------------------ 結果
@dataclass
class Finding:
    target: str    # ルート id かファイル
    check: str
    ok: bool
    detail: str
    evidence: str = ""  # path:line
    known: bool = False
    gap: Gap | None = None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _code_lines(text: str):
    """コメントだけの行を除いて (行番号, 行) を返す。"""
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield number, line


def find_marker(text: str, markers) -> tuple[str, int] | None:
    for number, line in _code_lines(text):
        for marker in markers:
            if marker in line:
                return marker, number
    return None


def _call_marker(text: str, markers) -> tuple[str, int] | None:
    """A docstring, imported name, definition or other text is not a call site."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    calls = sorted((node for node in ast.walk(tree) if isinstance(node, ast.Call)), key=lambda node: node.lineno)
    # Prefer transport-level evidence over a separate allow-list call in the same
    # owner (e.g. the inference node module also validates Wake-on-LAN settings).
    for marker in markers:
        for node in calls:
            if _dotted(node.func).split(".")[-1] == marker:
                return marker, node.lineno
    return None


def _imported_app_files(text: str, root: Path) -> list[Path]:
    """owner のファイルが import する app の module のファイル（1 段）。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 and node.module.startswith("app"):
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names if a.name.startswith("app"))
    files: list[Path] = []
    for name in sorted(names):
        base = root / "backend" / Path(*name.split("."))
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                files.append(candidate)
    return files


def importers(root: Path) -> dict[str, list[Path]]:
    """app のファイル（リポジトリからの相対）→ それを import している app のファイル。"""
    index: dict[str, list[Path]] = {}
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        for target in _imported_app_files(_read(path), root):
            index.setdefault(_rel(target, root), []).append(path)
    return index


def func_calls(source: str, func: str, markers) -> bool:
    """関数単位の確認: source の中の関数 func の本文に、markers のどれかが現れるか。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func:
            segment = ast.get_source_segment(source, node) or ""
            return any(marker in segment for marker in markers)
    return False


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def network_call_files(root: Path, app_dir: Path | None = None) -> dict[str, tuple[int, set[str]]]:
    """通信の呼び出し（ast の Call）を持つファイル → (最初の行, 呼び出しの名前の集合)。出口の検査の呼び出しも名前に含める。"""
    app_dir = app_dir or root / "backend" / "app"
    found: dict[str, tuple[int, set[str]]] = {}
    for path in sorted(app_dir.rglob("*.py")):
        if path.name == "route_verify.py" or path.name == "route_map.py":
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        line = 0
        names: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted(node.func)
            if name in NETWORK_CALLS or name.endswith(".urlopen"):
                line = line or node.lineno
                names.add(name)
            elif name.split(".")[-1] in GUARD_CALLS:
                names.add("guard")
        if line:
            found[_rel(path, root)] = (line, names)
    return found


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def unguarded_calls(path: Path, root: Path) -> list[tuple[str, int, str]]:
    """ファイルの中の通信の呼び出しごとに、それを含む関数（無ければ module 直下）が出口の検査を呼んでいるかを見る。
    検査を呼ばない呼び出しを (関数名, 行, 呼び出しの名前) で返す。"""
    try:
        tree = ast.parse(_read(path))
    except SyntaxError:
        return []
    out: list[tuple[str, int, str]] = []

    def scope_calls(node: ast.AST):
        for nested in ast.iter_child_nodes(node):
            if isinstance(nested, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(nested, ast.Call):
                yield nested
            yield from scope_calls(nested)

    def walk(node: ast.AST, func: ast.AST | None, context: tuple[str, ...] = ()) -> None:
        for child in ast.iter_child_nodes(node):
            scoped = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            inner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            qualified = (*context, child.name) if scoped else context
            if isinstance(child, ast.Call):
                name = _dotted(child.func)
                if name in NETWORK_CALLS or name.endswith(".urlopen"):
                    scope = func if func is not None else tree
                    calls = list(scope_calls(scope))
                    guarded = any(_dotted(n.func).split(".")[-1] in GUARD_CALLS for n in calls)
                    reviewed_policy = (
                        (_rel(path, root), ".".join(context)) in POLICY_EGRESS_CALLS
                        and any(k.arg == "follow_redirects" and isinstance(k.value, ast.Constant) and k.value.value is False
                                for k in child.keywords)
                        and any(_dotted(n.func) == "check_destination" and n.lineno < child.lineno for n in calls)
                    )
                    if not guarded and not reviewed_policy:
                        out.append((getattr(func, "name", "<module>"), child.lineno, name))
            walk(child, inner, qualified)

    walk(tree, None)
    return out


def guard_users(root: Path, calls: set[str]) -> dict[str, int]:
    """出口の検査（guarded_client など）を呼ぶファイル → 最初の行。"""
    users: dict[str, int] = {}
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        rel = _rel(path, root)
        if rel in EGRESS_IMPLEMENTERS or path.name in ("route_verify.py", "route_map.py"):
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _dotted(node.func).split(".")[-1] in calls:
                users[rel] = node.lineno
                break
    return users


# ------------------------------------------------------------ 検査
def check_owners(routes, root: Path) -> list[Finding]:
    out: list[Finding] = []
    for route in routes:
        for path in route.owner:
            ok = (root / path).is_file()
            out.append(Finding(route.id, "owner_exists", ok, f"owner: {path}" + ("" if ok else "（ファイルがありません）"),
                               path if ok else ""))
    return out


def check_name_sets(routes, actual: dict[str, set[str]]) -> list[Finding]:
    """callers・tools・kinds の双方向（地図→コード＝実在、コード→地図＝逆向き）。actual は {callers|tools|kinds: 実際の集合}。"""
    out: list[Finding] = []
    for field, label in (("callers", "gateway_caller"), ("tools", "mcp_tool"), ("kinds", "notify_kind")):
        if field not in actual:
            continue
        real = actual[field]
        mapped: dict[str, str] = {}
        for route in routes:
            for name in getattr(route, field):
                mapped[name] = route.id
        for name, route_id in sorted(mapped.items()):
            ok = name in real
            out.append(Finding(route_id, f"{label}_exists", ok,
                               f"{name}" + ("" if ok else "（コードに無い＝消えたルートが地図に残っている）")))
        for name in sorted(real - set(mapped)):
            out.append(Finding("(地図)", f"{label}_on_map", False, f"{name}（コードにあるが地図に無い）"))
    return out


def check_guards(routes, root: Path) -> list[Finding]:
    out: list[Finding] = []
    callers = importers(root)
    for route in routes:
        texts: list[tuple[str, str]] = []
        entrance: list[tuple[str, str]] = []
        owned: list[tuple[str, str]] = []
        for path in route.owner:
            full = root / path
            text = _read(full)
            if not text:
                continue
            texts.append((path, text))
            owned.append((path, text))
            for extra in _imported_app_files(text, root):
                texts.append((_rel(extra, root), _read(extra)))
            for caller in callers.get(path, []):
                entrance.append((_rel(caller, root), _read(caller)))
        for guard in route.guards:
            markers = GUARD_MARKERS.get(guard, ())
            hit = None
            needs_call = guard in {"ssrf_guard", "destination_policy"}
            evidence = owned if needs_call else texts + (entrance if guard in ENTRANCE_GUARDS else [])
            for path, text in evidence:
                found = (_call_marker if needs_call else find_marker)(text, markers)
                if found:
                    hit = (path, *found)
                    break
            if hit:
                where = "" if hit[0] in route.owner else "（owner の import か呼び出し側）"
                kind = "呼び出し" if needs_call else "目印"
                out.append(Finding(route.id, f"guard:{guard}", True, f"{kind} {hit[1]}{where}", f"{hit[0]}:{hit[2]}"))
            else:
                out.append(Finding(route.id, f"guard:{guard}", False,
                                   f"主張が裏付けられない（{'owner の実行呼び出し' if needs_call else 'owner とその import'}に {' / '.join(markers)} が無い）"))
    return out


def unguarded(routes) -> list[str]:
    return [route.id for route in routes if not route.guards]


def check_egress(routes, root: Path, *, allowed=None, guard_calls=GUARD_CALLS, allowed_calls=None) -> list[Finding]:
    allowed = ALLOWED_EGRESS if allowed is None else allowed
    allowed_calls = ALLOWED_CALLS if allowed_calls is None else allowed_calls
    egress_owners = {p for r in routes if r.channel == "egress" for p in r.owner}
    out: list[Finding] = []
    users = guard_users(root, guard_calls)
    for path, line in sorted(users.items()):
        if path not in egress_owners:
            out.append(Finding(path, "guard_user_is_egress_owner", False,
                               "出口の検査を使うが、地図の egress ルートの owner でない", f"{path}:{line}"))
    for path, (line, names) in sorted(network_call_files(root).items()):
        names = names - {"guard"}
        if path in allowed:
            out.append(Finding(path, "egress_internal_only", True, f"許可: {allowed[path]}", f"{path}:{line}"))
            continue
        if path in users or path in egress_owners:
            # owner であること・検査を使うことでは許さない。呼び出しごと（それを含む関数）に検査を通るかを見る
            seen: set[str] = set()
            for func, call_line, name in unguarded_calls(root / path, root):
                if func in seen:
                    continue
                seen.add(func)
                if f"{path}::{func}" in allowed_calls:
                    out.append(Finding(f"{path}::{func}", "egress_call_internal_only", True,
                                       f"許可: {allowed_calls[f'{path}::{func}']}", f"{path}:{call_line}"))
                    continue
                out.append(Finding(f"{path}::{func}", "egress_call_unguarded", False,
                                   f"{name} が宛先の検査（guarded_* / pinned_*）を通らない関数 {func} の中にある",
                                   f"{path}:{call_line}"))
            continue
        if False:
            out.append(Finding(path, "egress_internal_only", True, f"許可: {allowed[path]}", f"{path}:{line}"))
        else:
            out.append(Finding(path, "egress_outside_map", False,
                               f"地図の外の出口: {', '.join(sorted(names))}（guarded_client を通らず egress の owner でもない）",
                               f"{path}:{line}"))
    return out


def check_egress_claims(routes) -> list[Finding]:
    """channel=egress のルートで ssrf_guard も approval も無い（守りの主張が無いまま外へ出る）ものを不合格にする。"""
    return [Finding(r.id, "egress_without_claim", False, "egress だが guards に ssrf_guard も approval も無い") 
            for r in routes if r.channel == "egress" and not {"ssrf_guard", "approval"} & set(r.guards)]


def llm_call_files(root: Path) -> dict[str, tuple[int, str]]:
    """LLM のランタイムを叩く道を持つファイル → (最初の行, 根拠)。models_mgmt の中（ランタイムの層そのもの）は対象外。"""
    found: dict[str, tuple[int, str]] = {}
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        rel = _rel(path, root)
        if path.name in ("route_verify.py", "route_map.py") or rel.startswith("backend/app/models_mgmt/"):
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("runtime_provider"):
                hit = next((a.name for a in node.names if a.name in LLM_CALL_NAMES), "")
                if hit:
                    found[rel] = (node.lineno, f"{hit} を使う")
                    break
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith(LLM_PATH_SUFFIXES) \
                    and len(node.value) < 200 and " " not in node.value:
                found[rel] = (node.lineno, f"LLM の経路 {node.value.rsplit('/', 1)[-1]} を組み立てる")
                break
    return found


def check_llm_calls(routes, root: Path, *, allowed=None) -> list[Finding]:
    """LLM のランタイムを叩く道を持つファイルは、地図の llm の owner か、理由つきの許可でなければ不合格にする。"""
    allowed = LLM_CALL_ALLOWED if allowed is None else allowed
    owners = {p for r in routes if r.area == "llm" for p in r.owner}
    out: list[Finding] = []
    for path, (line, why) in sorted(llm_call_files(root).items()):
        if path in owners:
            out.append(Finding(path, "llm_call_is_mapped", True, "地図の llm ルートの owner", f"{path}:{line}"))
        elif path in allowed:
            out.append(Finding(path, "llm_call_is_mapped", True, f"許可: {allowed[path]}", f"{path}:{line}"))
        else:
            out.append(Finding(path, "llm_call_is_mapped", False,
                               f"{why}が、地図の llm ルートの owner でない（route_map.py に道を足すか、LLM_CALL_ALLOWED に理由を書く）",
                               f"{path}:{line}"))
    return out


def check_tmux(routes, root: Path) -> list[Finding]:
    owners = {p for r in routes if r.channel == "tmux" for p in r.owner}
    out: list[Finding] = []
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        rel = _rel(path, root)
        if path.name in ("route_verify.py", "route_map.py"):
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _dotted(node.func).split(".")[-1] == "inject_input":
                if rel not in owners:
                    out.append(Finding(rel, "tmux_inject_is_owner", False, "inject_input を呼ぶが tmux ルートの owner でない", f"{rel}:{node.lineno}"))
                break
    return out


def actual_name_sets() -> dict[str, set[str]]:
    from app.addons import agent_mcp
    from app.alerts import events
    from app.models_mgmt import cloud

    return {
        "callers": set(cloud.CALLERS),
        "tools": {value for name, value in vars(agent_mcp).items()
                  if name.endswith("_TOOL") and isinstance(value, str) and value.startswith("control_deck.")},
        "kinds": {kind.id for kind in events.KINDS},
    }


# ------------------------------------------------------------ 知識の入口が資料の関所（access_gate）を呼んでいるか（AST）
# 利用者の決まり（2026-12-20）: 守る資料の判定は knowledge/access_gate の 1 か所。入口のファイルが関所を **呼んでいる**ことを、
# 文字列でなく構文木の呼び出しで確かめる（語がコメントや文字列にあるだけでは合格にしない）。
# キー: 入口のファイル。値: そのファイルが呼ぶべき access_gate の関数（どれか 1 つでよい）。
KNOWLEDGE_ENTRANCES: dict[str, tuple[str, ...]] = {
    "backend/app/knowledge/unified_search.py": ("decide", "allowed"),      # 串刺し検索（画面・MCP・Deep Research・開発の文脈）
    "backend/app/knowledge/documents.py": ("allowed",),                    # 文書の検索（チャット・特許・Nexarch のリーダー）
    "backend/app/knowledge/context.py": ("locked_scope", "classify"),      # LLM へ渡す資料の組み立て
    "backend/app/knowledge/store.py": ("allowed",),                        # 全分野の横断
    "backend/app/knowledge/federated.py": ("decide",),                     # Noesis へ問うか
    "backend/app/knowledge/noesis_tools.py": ("allowed",),                 # Noesis の行を渡してよいか（MCP・画面）
}
# 知識を LLM の文脈へ取り出す関数。呼び出しは必ず consumer（呼び手の区分）を名乗る（名乗りを省ける既定値で外部へ出さない）
ENTRANCE_CALLS = {"search_and_build", "search_documents", "search_all"}


def calls_access_gate(source: str, names) -> bool:
    """構文木に ``access_gate.<名>(…)``（または from import した名の呼び出し）があるか。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    wanted = set(names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            dotted = _dotted(node.func)
            if dotted.startswith("access_gate.") and dotted.split(".", 1)[1] in wanted:
                return True
    return False


def entrance_calls_without_consumer(path: Path) -> list[tuple[int, str]]:
    """consumer を名乗らない知識の取り出し（search_and_build・search_documents・search_all）の呼び出し。"""
    try:
        tree = ast.parse(_read(path))
    except SyntaxError:
        return []
    bad: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted(node.func).rsplit(".", 1)[-1]
            if name in ENTRANCE_CALLS and not any(k.arg == "consumer" for k in node.keywords) and not any(k.arg is None for k in node.keywords):
                bad.append((node.lineno, name))
    return bad


def check_knowledge_gate(root: Path = REPO) -> list[Finding]:
    findings: list[Finding] = []
    for rel, names in KNOWLEDGE_ENTRANCES.items():
        ok = calls_access_gate(_read(root / rel), names)
        findings.append(Finding(rel, "knowledge-gate:calls", ok,
                                "資料の関所 access_gate を呼んでいる" if ok else f"access_gate.{'/'.join(names)} を呼んでいません（判定を自前で書かず関所を通す）",
                                rel))
    app_dir = root / "backend" / "app"
    for path in sorted(app_dir.rglob("*.py")):
        rel = _rel(path, root)
        if rel.startswith("backend/app/knowledge/") and path.name in ("documents.py", "context.py", "store.py"):
            continue      # 定義の側（呼び出しの形は関数の内部）
        for line, name in entrance_calls_without_consumer(path):
            findings.append(Finding(rel, "knowledge-gate:consumer", False, f"{name} を consumer なしで呼んでいます（呼び手の区分を名乗る）", f"{rel}:{line}"))
    return findings


# ------------------------------------------------------------ 判定の論理が関所の外に残っていないか（AST）
# 利用者の決定（2026-12-20）「一箇所のゲートウェイにて全ての判定を行う」: 「守る資料か・ローカルか・出してよいか」の判定は
# knowledge/access_gate と security/caller_tier にだけ置き、各所は結果を読むだけにする。次の名前の関数を、関所・呼び手の区分
# （access_gate.・caller_tier.）以外の接頭辞で呼んでいたら不合格（旧い窓口 protection.・documents.allowed_for・intake.protected_for・
# standards_license の evaluate / allowed を直に呼ぶ所）。例外は KNOWN_GAPS に理由つきで書く。
JUDGE_NAMES = {"allowed_for", "protected_for", "is_local_model", "is_local_endpoint", "is_protected_doc", "is_protected_collection",
               "require_local_for", "require_local_endpoint", "is_secret_doc", "is_secret_collection", "is_public_us_gov_standard",
               "protected_collections", "sources_protected",
               # カテゴリの表（資料 → 区分）の当てはめ。表を読んで区分を決めるのは関所だけ（管理者の画面・API は report・save_table を通る）
               "match_category", "category_facts", "row_matches", "default_categories", "validate_categories", "use_for", "processing_of",
               "effective_processing", "effective_action"}
JUDGE_PREFIXES_OK = {"access_gate", "caller_tier"}
JUDGE_LICENSE_PREFIXES = {"sl", "standards_license"}
JUDGE_HOME_FILES = {"backend/app/knowledge/access_gate.py", "backend/app/security/caller_tier.py", "backend/app/knowledge/protection.py",
                    "backend/app/knowledge/standards_license.py"}


def judge_calls_outside_gate(path: Path) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(_read(path))
    except SyntaxError:
        return []
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        dotted = _dotted(node.func)
        if "." not in dotted:
            continue
        prefix, name = dotted.rsplit(".", 1)
        head = prefix.split(".")[-1]
        if name in JUDGE_NAMES and head not in JUDGE_PREFIXES_OK:
            out.append((node.lineno, dotted))
        elif name in ("evaluate", "allowed") and head in JUDGE_LICENSE_PREFIXES:
            out.append((node.lineno, dotted))
    return out


# 判定そのものではなく「実行元の本人確認」「LLM の出口の検査」など、関所の外に残る呼び出し。KNOWN_GAPS に理由つきで書く
JUDGE_EXCEPTION_CALLS = {("chat_local", "registered"), ("chat_local", "serving"), ("chat_local", "require_local_choice"),
                         ("chat_local", "target"), ("offline", "local_target"), ("teams", "local_model_problem")}


def judge_exception_files(root: Path = REPO) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        rel = _rel(path, root)
        if rel in JUDGE_HOME_FILES:
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):      # 関数をそのまま渡す（to_thread(chat_local.registered, …)）使い方も数える
                parts = _dotted(node).split(".")
                if len(parts) >= 2 and (parts[-2], parts[-1]) in JUDGE_EXCEPTION_CALLS:
                    out.setdefault(rel, []).append(f"{parts[-2]}.{parts[-1]}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "local_model_problem":
                out.setdefault(rel, []).append("local_model_problem")
    return out


def check_judge_in_gate(root: Path = REPO) -> list[Finding]:
    findings: list[Finding] = []
    app_dir = root / "backend" / "app"
    bad_files: dict[str, list[str]] = {}
    for path in sorted(app_dir.rglob("*.py")):
        rel = _rel(path, root)
        if rel in JUDGE_HOME_FILES:
            continue
        for line, dotted in judge_calls_outside_gate(path):
            bad_files.setdefault(rel, []).append(f"{dotted}@{line}")
    for rel, items in bad_files.items():
        findings.append(Finding(rel, "knowledge-gate:judge", False, "判定を関所の外で呼んでいます: " + ", ".join(items[:4]), rel))
    if not bad_files:
        findings.append(Finding("backend/app", "knowledge-gate:judge", True, "判定の呼び出しは access_gate・caller_tier だけ", ""))
    for rel, names in judge_exception_files(root).items():
        findings.append(Finding(rel, "knowledge-gate:judge-exception", False,
                                "関所の外に残る呼び出し: " + ", ".join(sorted(set(names))), rel))
    return findings


def check_categories_in_gate(root: Path = REPO) -> list[Finding]:
    """カテゴリの表（資料 → 区分。管理者が設定で変える）が、関所 1 か所だけで決まるか（2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように・一箇所のゲートウェイに集約」）。
    - 表の既定 access_rules.json の categories は、最後が条件なしの行・区分名が既知・id が重ならない。
    - policy_sheet に区分を決める関数・表（access_class / ACCESS_CLASS）を戻さない。
    - access_rules.json のファイル名を実行する文字列として持つのは関所だけ（別の所が表を読んで区分を決めない）。"""
    import json

    findings: list[Finding] = []
    rules_path = root / "backend" / "app" / "knowledge" / "access_rules.json"
    try:
        rows = json.loads(rules_path.read_text(encoding="utf-8")).get("categories")
    except (OSError, ValueError):
        rows = None
    classes = ("public", "protected", "patent_idea", "license_prohibited")
    try:
        presets = json.loads(rules_path.read_text(encoding="utf-8")).get("presets")
    except (OSError, ValueError):
        presets = None
    keys = {"store_fulltext", "fts", "embed", "local_vlm", "noesis_sync", "noesis_query"}
    ok = (isinstance(rows, list) and bool(rows) and rows[-1].get("when") == {} and all(r.get("class") in classes for r in rows)
          and len({r.get("id") for r in rows}) == len(rows)
          and isinstance(presets, dict) and all(isinstance(presets.get(c), dict) and set(presets[c]) == keys for c in classes))
    findings.append(Finding("backend/app/knowledge/access_rules.json", "knowledge-gate:categories", ok,
                            "カテゴリの表は最後が条件なしの行・区分名が既知・id が重ならない・区分ごとの取得の処理の雛形がそろう" if ok else "カテゴリの表が壊れています（最後の行は when が空・class は既知・id は一意・presets は全区分×6 項目）",
                            "backend/app/knowledge/access_rules.json"))
    sheet = _read(root / "backend" / "app" / "knowledge" / "policy_sheet.py")
    back = bool(re.search(r"^def access_class\(|^ACCESS_CLASS\b\s*[:=]|^USE\b\s*[:=]|^OLD_USE\b", sheet, re.M))
    findings.append(Finding("backend/app/knowledge/policy_sheet.py", "knowledge-gate:categories-sheet", not back,
                            "区分・使い道（取得の処理と保護の方針）は access_rules.json の categories・presets だけ" if not back else "policy_sheet に区分・使い道を決める表・関数（ACCESS_CLASS・USE など）が戻っています（access_gate が決める）",
                            "backend/app/knowledge/policy_sheet.py"))
    stray: list[str] = []
    for path in sorted((root / "backend" / "app").rglob("*.py")):
        rel = _rel(path, root)
        if rel in JUDGE_HOME_FILES or rel in ("backend/app/route_verify.py", "backend/app/route_map.py"):
            continue
        try:
            tree = ast.parse(_read(path))
        except SyntaxError:
            continue
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
                      and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
        if any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.strip() == "access_rules.json" and id(n) not in docstrings
               for n in ast.walk(tree)):
            stray.append(rel)
    findings.append(Finding("backend/app", "knowledge-gate:categories-reader", not stray,
                            "資料の区分の表を読むのは access_gate だけ" if not stray else "関所の外で access_rules.json を読んでいます: " + ", ".join(stray[:4]),
                            stray[0] if stray else ""))
    return findings


def check_macos(root: Path = REPO) -> list[Finding]:
    """Mac での形（app/route_map_macos.py）: 全部の線が分類されている・置き換えの持ち主に目印がある・Mac だけの線の持ち主が在る・
    Mac に無い線について、画面が理由を出すか出さないかを決めている所がある・証拠の記録が今の線と試験を指している。"""
    from app import route_map_macos as macos

    findings = [Finding(p.split(":")[0], "macos:data", False, p) for p in macos.validate()]
    if not findings:
        findings.append(Finding("backend/app/route_map_macos.py", "macos:data", True, f"{len(macos.LINES)} 本をすべて分類している"))

    def marked(target: str, check: str, path: str, marker: str) -> None:
        text = _read(root / path) if (root / path).is_file() else ""
        hit = find_marker(text, (marker,)) if marker else ("", 0) if text else None
        findings.append(Finding(target, check, hit is not None, "" if hit else f"{path} に目印「{marker}」がありません",
                                f"{path}:{hit[1]}" if hit and marker else path))

    for route, line in macos.lines():
        for path in line.owner:
            marked(route.id, "macos:owner", path, line.marker)
        for path in route.owner if line.kind == "only" else ():
            marked(route.id, "macos:owner", path, "")
        if line.kind == "absent":
            if line.screen:
                marked(route.id, "macos:screen", *line.screen)
            else:
                findings.append(Finding(route.id, "macos:screen", False, f"画面に、Mac で使えない理由が出ない（{line.screen_note}）"))
        for name in line.tests:
            if not (root / "backend" / "tests" / f"{name}.py").is_file():
                findings.append(Finding(route.id, "macos:tests", False, f"試験 {name} がありません"))
    known = {route.id for route, _ in macos.lines()}
    gone = sorted(set(macos.load_evidence()["routes"]) - known)
    findings.append(Finding("backend/app/route_map_macos_evidence.json", "macos:evidence", not gone,
                            f"無い線の証拠が残っています: {gone}" if gone else "記録はすべて今の線を指している"))
    return findings


def _apply_known(findings: list[Finding], known: dict[tuple[str, str], Gap]) -> list[Finding]:
    seen: set[tuple[str, str]] = set()
    for f in findings:
        key = (f.target, f.check)
        if not f.ok and key in known:
            f.known, f.gap = True, known[key]
            seen.add(key)
    for key, gap in known.items():
        if key not in seen:
            findings.append(Finding(key[0], key[1], False,
                                    "KNOWN_GAPS に残っているが、もう不合格ではありません（直ったので KNOWN_GAPS から消してください）"))
    return findings


def verify(routes=None, root: Path = REPO, *, actual=None, known=None, allowed=None, allowed_calls=None) -> list[Finding]:
    routes = route_map.ROUTES if routes is None else routes
    findings = check_owners(routes, root)
    findings += check_name_sets(routes, actual_name_sets() if actual is None else actual)
    findings += check_guards(routes, root)
    findings += check_egress(routes, root, allowed=allowed, allowed_calls=allowed_calls)
    findings += check_egress_claims(routes)
    findings += check_llm_calls(routes, root)
    findings += check_tmux(routes, root)
    findings += check_knowledge_gate(root)
    findings += check_judge_in_gate(root)
    findings += check_categories_in_gate(root)
    findings += check_macos(root)
    return _apply_known(findings, KNOWN_GAPS if known is None else known)


def failures(findings: list[Finding]) -> list[Finding]:
    """新しい不合格（既知でないもの）。"""
    return [f for f in findings if not f.ok and not f.known]


def summary(findings: list[Finding], routes=None) -> dict:
    routes = route_map.ROUTES if routes is None else routes
    kinds: dict[str, list[int]] = {}
    for f in findings:
        base = f.check.split(":")[0]
        row = kinds.setdefault(base, [0, 0, 0])
        row[0 if f.ok else (1 if f.known else 2)] += 1
    return {"kinds": kinds, "unguarded": unguarded(routes),
            "known": sorted((f.target, f.check, f.gap.risk, f.gap.reason) for f in findings if f.known and f.gap)}


def render_summary(findings: list[Finding], routes=None) -> list[str]:
    """docs/ROUTE-MAP.md の先頭に出す要約（行の番号など動きやすいものは入れない）。"""
    data = summary(findings, routes)
    total = len(findings)
    bad = sum(v[2] for v in data["kinds"].values())
    known = sum(v[1] for v in data["kinds"].values())
    lines = ["## 検証の結果（`./deck.sh route-verify`）", "",
             "- 静的な一覧・守りの目印を照合する。SSRF・LLM 宛先方針は owner の呼び出し箇所を見るが、分岐順や実リクエストごとの権限・接続を証明するものではない。",
             f"- 検査 {total} 件: 合格 {total - bad - known}・既知の不合格 {known}・新しい不合格 {bad}",
             "- 守りの印を付けていないルート: " + (", ".join(f"`{i}`" for i in data["unguarded"]) or "なし"),
             "", "| 検査 | 合格 | 既知の不合格 | 新しい不合格 |", "|---|---|---|---|"]
    lines += [f"| `{name}` | {v[0]} | {v[1]} | {v[2]} |" for name, v in sorted(data["kinds"].items())]
    if data["known"]:
        lines += ["", "既知の不合格（`route_verify.KNOWN_GAPS`。直ったら消す）:", ""]
        lines += [f"- `{target}` {check}（危険度 {risk}）: {reason}" for target, check, risk, reason in data["known"]]
    return lines + [""]


def render_table(findings: list[Finding]) -> str:
    rows = ["| ルート/ファイル | 検査 | 合否 | 根拠 |", "|---|---|---|---|"]
    for f in findings:
        mark = "合格" if f.ok else ("既知の不合格" if f.known else "不合格")
        rows.append(f"| {f.target} | {f.check} | {mark} | {f.evidence or '-'} {f.detail} |")
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    problems = route_map.validate()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    findings = verify()
    show_all = "--all" in argv
    shown = findings if show_all else [f for f in findings if not f.ok]
    print(render_table(shown) if shown else "（不合格なし）")
    print("")
    print("守りなしのルート（不合格にはしない）: " + (", ".join(unguarded(route_map.ROUTES)) or "なし"))
    fails = failures(findings)
    known = [f for f in findings if f.known]
    for f in known:
        print(f"既知 [{f.gap.risk}] {f.target} {f.check}: {f.gap.reason}（担当: {f.gap.issue}）")
    print(f"検査 {len(findings)} 件 / 既知の不合格 {len(known)} 件 / 新しい不合格 {len(fails)} 件")
    print("合格" if not fails else "不合格")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
