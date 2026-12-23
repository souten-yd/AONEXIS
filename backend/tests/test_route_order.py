"""API の口の並び順: より大まかな口が、後ろの細かい口の要求を取らないこと。

目的: FastAPI は登録した順に最初に合った口へ送る。値を取る口（{x}・{x:path}）を細かい口より前に置くと、細かい口の
要求を黙って取ってしまう。2026-12-19 に 2 件、利用者の画面で見つかった:
  - Maya のモデル登録の削除 DELETE /features/maya-s/models/{alias} が、汎用の段のモデルの口
    /features/{feature_id}/models/{tier}（11/24）に取られ「この機能には段ごとのモデルがありません」で必ず断られた。
  - ruri の読み込み・アンロード POST /models/retrieval/cpu/{id}/{load|unload} が、/models/{model:path}/load
    （Ollama の何でも受ける口。同日に Ollama ごと撤去した）に取られ、動いていない Ollama へつないで 500。
評価: 全部の口について、値の所へ「仮の値」と「ほかの口に出てくる決まった語」を入れた道を作り、最初に当たる口が
その口自身であることを確かめる。先に当たったのが、その口より決まった語が少ない（より大まかな）口なら不合格。
決まった語の口が値の口より先にある（/apps/discover-project と /apps/{app_id}）のは意図どおりなので合格にする。
対象: backend/app/main.py の全 router（app/models_mgmt/router.py・app/features/router.py ほか）、WebSocket の口、設定で付く
router（OpenCode・Add-on の MCP。付いていない環境でも並べて見る。2026-12-23）。
"""
from __future__ import annotations

import re


def _flatten(items) -> list:
    """入れ子の router（app/addon_runtime/router.py が 9 つの router を中に持つなど）も中まで開く。
    1 段だけ開いていた間（2026-12-19 まで）、Add-on の実行の口など約 100 の口が検査の外だった。"""
    out = []
    for item in items:
        if type(item).__name__ == "_IncludedRouter":
            out += _flatten(item.effective_candidates())
        elif hasattr(item, "path_regex") and getattr(item, "methods", None):
            # 口だけ（静的ファイルの置き場 Mount は methods を持たない。frontend/dist があるときだけ現れる。2026-12-19）
            out.append(item)
    return out


class _Socket:
    """WebSocket の口を、HTTP の口と同じ形（path・path_regex・methods）で見る。"""

    def __init__(self, path: str) -> None:
        from starlette.routing import compile_path

        self.path, self.methods, self.path_regex = path, {"WEBSOCKET"}, compile_path(path)[0]


def _sockets(items, prefix: str = "") -> list:
    out = []
    for item in items:
        if type(item).__name__ == "_IncludedRouter":
            out += _sockets(item.original_router.routes, prefix + (item.include_context.prefix or ""))
        elif type(item).__name__ == "APIWebSocketRoute":
            out.append(_Socket(prefix + item.path))
    return out


def _routes():
    from fastapi import FastAPI

    from app.addons.agent_mcp import router as agent_mcp
    from app.integrations.opencode.router import router as opencode
    from app.main import app

    have = {(m, r.path) for r in _flatten(app.routes) for m in r.methods}
    optional = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    for router in (opencode, agent_mcp):
        optional.include_router(router, prefix="/api/v1")
    extra = [r for r in _flatten(optional.routes) if not any((m, r.path) in have for m in r.methods)]
    # 画面の受け皿（frontend/dist があるときだけ付く）は、本体では設定で付く router よりも後ろ。同じ並びにして見る
    main = _flatten(app.routes)
    screens = [r for r in main if r.path == "/{full_path:path}"]
    return [r for r in main if r not in screens] + extra + _sockets(app.routes) + screens


def test_nested_routers_are_checked():
    """Add-on の実行の口（入れ子の router の中）も検査の対象に入っていること。"""
    paths = {r.path for r in _routes()}
    assert "/api/v1/addon-runtime/{addon_id}/jobs/{job_id}/staged" in paths
    assert "/api/v1/addon-runtime/{addon_id}/ai/models" in paths
    assert "/api/v1/opencode/run" in paths                                        # 設定で付く router
    assert any("WEBSOCKET" in r.methods for r in _routes())


def test_no_two_routes_answer_the_same_requests():
    """目的: 値の名前だけが違う同じ形の口（/x/{id} と /x/{name}）を 2 つ作らないこと。後の口は決して呼ばれない。
    根拠: 2026-12-23 ルートの整理。機能マップの api_duplicate は文字が同じ道だけを見るので、名前違いは素通りしていた。"""
    seen: dict[tuple[str, str], str] = {}
    twice = []
    for r in _routes():
        shape = re.sub(r"\{[^}:]+(:[a-z]+)?\}", lambda m: "{" + (m.group(1) or "") + "}", r.path)
        for method in (r.methods or set()) - {"HEAD"}:
            if (method, shape) in seen:
                twice.append(f"{method} {r.path} は {seen[(method, shape)]} と同じ要求に答える（後の口は届かない）")
            seen.setdefault((method, shape), r.path)
    assert not twice, "\n".join(twice)


def _literals(path: str) -> int:
    return sum(1 for seg in path.split("/") if seg and "{" not in seg)


# 決まった語の数が同じで、重なる 1 つの組み合わせだけ先の口が取るもの（取られる道は実際には出てこない）。増やすときは理由を書く
SAME_WEIGHT_OVERLAPS = {
    # /skills/libraries/assets/{name}: 「libraries」という名前のスキルを入れたときだけ、その絵の要求が棚の口へ行く（絵が出ないだけ）
    ("GET", "/api/v1/skills/{skill_id}/assets/{name}", "/api/v1/skills/libraries/{owner}/{repo}"),
    # /workflow-runner/executions/runs: workflow_id は数なので「executions」にならない
    ("GET", "/api/v1/workflow-runner/{workflow_id}/runs", "/api/v1/workflow-runner/executions/{execution_id}"),
}


def test_no_broad_route_steals_a_narrower_one():
    routes = _routes()
    words = sorted({seg for r in routes for seg in r.path.split("/") if seg and "{" not in seg})

    def hit(r, path, method):
        return method in (r.methods or set()) and r.path_regex.match(path) is not None

    stolen, overlaps = set(), set()
    for r in routes:
        params = re.findall(r"\{[^}]+\}", r.path)
        parts = re.split(r"(\{[^}]+\})", r.path)
        samples = set()
        for idx in range(-1, len(params)):
            for w in (words if idx >= 0 else ["zz9"]):
                n, out = -1, []
                for part in parts:
                    if part.startswith("{"):
                        n += 1
                        out.append(w if n == idx else "zz9")
                    else:
                        out.append(part)
                samples.add("".join(out))
        for method in (r.methods or set()) - {"HEAD"}:
            for path in samples:
                if not hit(r, path, method):
                    continue
                first = next(o for o in routes if hit(o, path, method))
                if first is not r and _literals(first.path) == _literals(r.path):
                    overlaps.add((method, r.path, first.path))
                if first is not r and _literals(first.path) < _literals(r.path):
                    stolen.add(f"{method} {r.path} は {first.path} に取られる（例: {path}）")
    assert not stolen, "\n".join(sorted(stolen))
    assert overlaps == SAME_WEIGHT_OVERLAPS, f"決まった語の数が同じ口どうしの重なりが変わりました: {overlaps ^ SAME_WEIGHT_OVERLAPS}"
