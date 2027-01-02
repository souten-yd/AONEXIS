"""API の入口のうち、画面にも配備の道具にも呼び手が見つからない物の台帳。理由の無い入口を増やさない。

目的: 画面を作り直すと、古い画面だけが呼んでいた入口が残る（2026-11-30 に 19 本、2026-12-23 に 21 本を消した）。残った入口は、守り・試験・
地図の手間だけを増やす。新しく足した入口に呼び手が無ければ落とし、外から使う・画面はまだ無いなどの理由をここへ書かせる。
根拠: 2026-12-23 利用者「ルートの適正化を徹底」。調べた経緯は docs/route-consolidation.md 9 節。
対象: file:backend/app/main.py（全 router）, file:backend/app/feature_map.py（collect_api）
評価: 入口の道の決まった語（値の所で切った断片）が、全部そろって出てくるファイルが 1 つも無い入口を「呼び手なし」とする。GET 以外は、そのファイルに
メソッドの名前も要る。ゆるい照合なので「呼び手あり」は証明ではない（続きのある道や似た語があれば通る。例: /home-notices は …/dismiss の呼び出しで通る）。逆の「呼び手なし」は、変数で道を組む画面を
VARIABLE_PATHS で補えば当たる。台帳は増えても、使われるようになって残っていても落ちる。
"""
from __future__ import annotations

import re
from pathlib import Path

from app import feature_map

REPO = Path(feature_map.REPO)
# 呼び手を探す所: 画面・Service Worker・配備の道具
CALLER_ROOTS = ("frontend/src", "frontend/public/sw.js", "deploy", "deck.sh", "tools", "scripts")
SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".mts", ".py", ".sh", ".swift", ".html"}

# 画面が道の一部を変数で組む入口: 道の頭 → 組んでいるファイル。残りの語はそのファイルに要る
VARIABLE_PATHS = {
    "/project-lab/projects/{project_id}/cast": "frontend/src/api/projectCast.ts",
    "/models/radiance/instances": "frontend/src/pages/Models.tsx",
    "/models/sly-radiance/instances": "frontend/src/pages/Models.tsx",
    "/models/mlx/instances/{alias}/log": "frontend/src/features/models/ProcessModelSheet.tsx",
    "/models/splash/instances/{alias}/log": "frontend/src/features/models/ProcessModelSheet.tsx",
    "/models/mlx/instances": "frontend/src/pages/Models.tsx",
    "/models/splash/instances": "frontend/src/pages/Models.tsx",
    "/files/copy": "frontend/src/pages/Files.tsx",
    "/files/move": "frontend/src/pages/Files.tsx",
    "/gitrepos/{repo_id}/update": "frontend/src/pages/GitHub.tsx",
    "/commander/workdir/directory": "frontend/src/features/commander/NewConsoleSheet.tsx",
    "/workflows/{workflow_id}/enable": "frontend/src/pages/Workflows.tsx",
    "/workflows/{workflow_id}/disable": "frontend/src/pages/Workflows.tsx",
    "/system/reboot": "frontend/src/layouts/AppLayout.tsx",
    "/system/shutdown": "frontend/src/layouts/AppLayout.tsx",
    "/chat/conversations/{conv_id}/opencode/": "frontend/src/features/workflows/OpenCodeChanges.tsx",
    "/knowledge/translate-queue": "frontend/src/api/knowledge.ts",
    "/news/items/{item_id}/reader/": "frontend/src/api/news.ts",
    "/standby/": "frontend/src/api/standby.ts",
    "/system/backups/": "frontend/src/features/settings/ExternalBackup.tsx",
}

# 頭がこれの入口は、丸ごと外との約束（相手はこのリポジトリの外）
OUTSIDE = {
    "/addon-runtime/": "Add-on の実行部品が自分の鍵で呼ぶ（Host との契約）",
    "/addon-frame/": "Add-on の画面の中継（中身は Add-on が決める）",
    "/appview/": "管理アプリの画面の中継（中身はアプリが決める）",
    "/project-view/": "Project Lab の画面の中継。URL は開くたびに発行する",
    "/at/{machine}/": "ほかの機械の画面の API の中継。道は相手の口と同じ（docs/one-desk.md）",
    "/companion/device/": "持ち歩く機器（M5 など）のファームウェアが機器の鍵で呼ぶ",
    "/llm/": "OpenAI 互換のゲートウェイ（外のクライアント・peer・箱の中継）",
    "/hooks/": "外のサービスからの webhook",
    "/addons/agent-mcp": "MCP（OpenCode・外の担い手が Bearer で呼ぶ）",
    "/commander/leader-mcp": "MCP（Nexarch のリーダーが呼ぶ）",
    "/resources": "Add-on・外の道具が GPU の順番を取る（docs/design-ai-resource-broker.md）",
}

# 1 本ずつの理由。「外」=相手がリポジトリの外、「画面なし」=ほかに同じ仕事の口が無く、運用・これからの画面が使う
UNCALLED = {
    "GET /addons/execution-contributions": "外: Add-on の道具の一覧（契約。implementation-status 2026-11-30）",
    "POST /addons/{addon_id}/agent-tools/{contribution_id}/invoke": "外: Add-on の道具の実行（契約）",
    "DELETE /apps/{app_id}/icon": "画面なし: 登録したアイコンを外す唯一の口（画面は差し替えだけ）",
    "PUT /companion/apps/{app_id}/data": "外: 機器のアプリの作り手がデータを置く",
    "GET /companion/saves": "画面なし: 機器のセーブの控えの一覧（書くのは機器の口）",
    "GET /companion/saves/{app}/{rev}": "画面なし: 控えの中身",
    "POST /companion/saves/{app}/{rev}/restore": "画面なし: 控えへ戻す唯一の口",
    "GET /diagnostics/llm-usage": "画面なし: LLM の使用の内訳を期間を変えて見る（route_map の llm-trace-record の読み出し口）",
    "GET /diagnostics/malware-scan": "画面なし: 検査の履歴を期間を変えて見る（docs/design-malware-scan.md）",
    "GET /inference-nodes/capacity": "外: ノードの空き枠（route_map の契約）",
    "GET /knowledge/assets/{sha256}": "外: 文書の Markdown の中の画像の URL（backend が文に埋める）",
    "GET /knowledge/collections/{name}/export": "画面なし: 資料集の書き出し（守る資料は断る）の唯一の口",
    "POST /knowledge/collections/{name}/import": "画面なし: 書き出しの取り込みの唯一の口",
    "PUT /knowledge/ingest/tuning": "画面なし: 取り込みの並列数の調整（画面を作らないと決めて文書に書いた）",
    "GET /knowledge/patent-fields": "画面なし: 特許の分野の表",
    "POST /knowledge/patent-fields": "画面なし: 特許の分野の付け直し",
    "GET /link/info": "外: ほかの機械の AONEXIS が、つなぐ前に名前と窓の様子を見る（link/join.py。docs/connect-machines.md）",
    "POST /link/pair": "外: ほかの機械の AONEXIS が、画面に出た 6 桁を送る（同上）",
    "GET /models/hf/settings": "画面なし: Hugging Face の鍵の有無",
    "PUT /models/hf/settings": "画面なし: Hugging Face の鍵を入れる唯一の口",
    "GET /models/strata/start-timings": "画面なし: 起動の時間の記録（docs/ISSUES.md）",
    "POST /models/successors/check": "画面なし: 新しい世代の確認を今すぐ走らせる（ふだんは 1 日 1 回の自動）",
    "GET /news/hub/docs-sync": "画面なし: ハブとの資料の同期の状態（自動で動く）",
    "POST /news/hub/docs-sync": "画面なし: 同期を今すぐ走らせる",
    "GET /news/hub/watch": "画面なし: ハブの見張りの状態",
    "GET /news/images/hub/{name}": "外: 記事の画像の URL（応答の中で渡す）",
    "GET /news/images/{item_id}.webp": "外: 記事の画像の URL（応答の中で渡す）",
    "GET /openapi.json": "外: 管理者が API の一覧（OpenAPI の形）を道具へ渡す。だれでも読めた /openapi.json の代わり（security/hosts_router.py）",
    "GET /opencode/reports": "画面なし: OpenCode の報告（docs/PLAN-opencode-dev-environment.md）",
    "GET /opencode/reports/{report_id}": "画面なし: 同上",
    "DELETE /opencode/reports/{report_id}": "画面なし: 同上",
    "GET /opencode/reports/{report_id}/images/{name}": "外: 報告の画像の URL",
    "GET /patents/cases/{case_id}/surveys": "画面なし: 先行技術の調査の版（本体の調査が書く）",
    "POST /patents/cases/{case_id}/surveys": "画面なし: 同上",
    "GET /patents/cases/{case_id}/surveys/{survey_id}": "画面なし: 同上",
    "POST /patents/cases/{case_id}/surveys/{survey_id}/approve": "画面なし: 調査の承認の唯一の口",
    "POST /placement/preview": "外: 仕事を配る前に、どの機械を選ぶかと理由を見る（約束の口。docs/distributed-work.md の「口」）",
    "POST /runpod/auto/prepare": "画面なし: お任せの借り方（MCP の runpod_auto と同じ仕事。docs/implementation-status.md）",
    "POST /runpod/auto/release/{item_id}": "画面なし: お任せで借りた物を返す",
    "PATCH /runpod/endpoints/{endpoint_id}": "画面なし: 運用の口（台数・時間の変更）",
    "POST /runpod/endpoints/{endpoint_id}/models": "画面なし: 運用の口",
    "GET /runpod/run-models": "画面なし: 運用の口",
    "PUT /runpod/run-models": "画面なし: 運用の口",
    "GET /runpod/templates": "画面なし: 運用の口",
    "POST /runpod/templates": "画面なし: 運用の口",
    "DELETE /runpod/templates/{template_id}": "画面なし: 運用の口（残すと費用の元になる物を消す）",
    "GET /runpod/volumes": "画面なし: 運用の口",
    "POST /runpod/volumes": "画面なし: 運用の口",
    "POST /runpod/volumes/cleanup-unused": "画面なし: 運用の口（使っていない置き場を消す）",
    "DELETE /runpod/volumes/{volume_id}": "画面なし: 運用の口",
    "GET /skills/ledger": "画面なし: スキルの台帳の移し替え（段を分けて手で進める）",
    "POST /skills/ledger/finalize": "画面なし: 同上",
    "POST /skills/ledger/migrate": "画面なし: 同上",
    "POST /skills/ledger/switch": "画面なし: 同上",
    "POST /workflow-runner/executions/{execution_id}/approval": "画面なし: 実行だけの権限の人が人の確認に答える口（編集者の口は /workflow-executions/{id}/approve）",
    "POST /workflows/{workflow_id}/dry-run": "外: Add-on の E2E の台本が使う（契約）",
    "PUT /workflows/{workflow_id}/test-cases/{case_id}": "画面なし: 試しの入力を直す唯一の口",
    "GET /placement/asks": "画面はまだ: 段 2 の画面（まかせ方・自分で決めた物・聞く帯）が呼ぶ。出来たら消す",
    "POST /placement/asks/{ask_id}": "画面はまだ: 段 2 の画面（まかせ方・自分で決めた物・聞く帯）が呼ぶ。出来たら消す",
    "GET /placement/pins": "画面はまだ: 段 2 の画面（まかせ方・自分で決めた物・聞く帯）が呼ぶ。出来たら消す",
    "GET /placement/prefs": "画面はまだ: 段 2 の画面（まかせ方・自分で決めた物・聞く帯）が呼ぶ。出来たら消す",
    "PUT /placement/prefs": "画面はまだ: 段 2 の画面（まかせ方・自分で決めた物・聞く帯）が呼ぶ。出来たら消す",
}


def _callers() -> list[tuple[str, str]]:
    out = []
    for root in CALLER_ROOTS:
        base = REPO / root
        for path in [base] if base.is_file() else sorted(base.rglob("*")):
            if path.is_file() and path.suffix in SUFFIXES and "node_modules" not in path.parts:
                out.append((path.relative_to(REPO).as_posix(), path.read_text(encoding="utf-8", errors="replace")))
    return out


def uncalled(api: list[dict], callers: list[tuple[str, str]]) -> set[str]:
    texts = dict(callers)
    out = set()
    for row in api:
        method, path = row["method"], row["path"]
        if path.startswith(tuple(OUTSIDE)):
            continue
        verb = None if method in ("GET", "WEBSOCKET") else re.compile(rf"\b{method}\b")
        parts = [re.compile(re.escape(p.rstrip("/")) + r"(?![\w-])") for p in re.split(r"\{[^}]+\}", path) if p.strip("/")]
        found = any(all(p.search(text) for p in parts) and (verb is None or verb.search(text)) for text in texts.values())
        head = next((h for h in VARIABLE_PATHS if path.startswith(h)), None)
        if not found and head:
            text = texts.get(VARIABLE_PATHS[head], "")
            words = [w for w in re.split(r"/|\{[^}]+\}", path[len(head):] or path.rsplit("/", 1)[-1]) if w]
            found = all(re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", text) for w in words)
        if not found:
            out.add(f"{method} {path}")
    return out


def test_every_route_has_a_caller_or_a_written_reason():
    found = uncalled(feature_map.collect_api(), _callers())
    new, gone = sorted(found - set(UNCALLED)), sorted(set(UNCALLED) - found)
    assert not new, ("呼び手の見つからない入口が増えました。画面から呼ぶ・消す・同じ仕事の口へ寄せる、のどれかにし、外から使うなら UNCALLED へ理由を書いてください"
                     "（道を変数で組んでいるなら VARIABLE_PATHS へ）:\n" + "\n".join(new))
    assert not gone, "台帳に残っていますが、もう無いか呼び手があります。UNCALLED から消してください:\n" + "\n".join(gone)


def test_ledger_entries_and_variable_paths_are_real():
    """台帳の項目が今ある入口で、理由があり、変数で組む画面のファイルが在ること（消えた物を指したまま守りが抜けないように）。"""
    api = {f"{r['method']} {r['path']}" for r in feature_map.collect_api()}
    assert set(UNCALLED) <= api, sorted(set(UNCALLED) - api)
    assert all(len(reason) > 5 for reason in UNCALLED.values())
    paths = [r["path"] for r in feature_map.collect_api()]
    for head, file in VARIABLE_PATHS.items():
        assert (REPO / file).is_file() and any(p.startswith(head) for p in paths), head
    for head in OUTSIDE:
        assert any(p.startswith(head) for p in paths), head


def test_the_check_itself_finds_an_orphan():
    """照合が効いていること: 呼び手の無い口・メソッドの違う口を見つけ、変数で組む口は見つけない。"""
    api = [{"method": m, "path": p} for m, p in (
        ("GET", "/zz-orphan/{id}/tail"), ("DELETE", "/zz-used/{id}"), ("GET", "/zz-used/{id}"), ("POST", "/files/copy"))]
    callers = [("a.ts", "api(`/zz-used/${id}`)"), ("frontend/src/pages/Files.tsx", 'kind: "copy" … method: "POST"')]
    assert uncalled(api, callers) == {"GET /zz-orphan/{id}/tail", "DELETE /zz-used/{id}"}
