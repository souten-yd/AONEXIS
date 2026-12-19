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
対象: backend/app/main.py の全 router（app/models_mgmt/router.py・app/features/router.py ほか）。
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


def _routes():
    from app.main import app

    return _flatten(app.routes)


def test_nested_routers_are_checked():
    """Add-on の実行の口（入れ子の router の中）も検査の対象に入っていること。"""
    paths = {r.path for r in _routes()}
    assert "/api/v1/addon-runtime/{addon_id}/jobs/{job_id}/staged" in paths
    assert "/api/v1/addon-runtime/{addon_id}/ai/models" in paths


def _literals(path: str) -> int:
    return sum(1 for seg in path.split("/") if seg and "{" not in seg)


def test_no_broad_route_steals_a_narrower_one():
    routes = _routes()
    words = sorted({seg for r in routes for seg in r.path.split("/") if seg and "{" not in seg})

    def hit(r, path, method):
        return method in (r.methods or set()) and r.path_regex.match(path) is not None

    stolen = set()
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
                if first is not r and _literals(first.path) < _literals(r.path):
                    stolen.add(f"{method} {r.path} は {first.path} に取られる（例: {path}）")
    assert not stolen, "\n".join(sorted(stolen))
