"""試験の道具: アプリの入口を全部並べる（入れ子の router の中も、載せた先の始まりまで含む道で）。

FastAPI の公開の列挙（iter_route_contexts）だけを使う。内部の形（_IncludedRouter.effective_candidates の中身）を直に読んでいた間、
FastAPI 0.168.5 で入口が 4 つしか見えなくなり、入口の守りの試験が CI で確かめられなくなった（2026-12-26）。
"""
from collections.abc import Iterator


def routes_of(routes) -> Iterator:
    """入口を 1 つずつ（path・methods・path_regex・dependant を持つ）。WebSocket は methods が無い。静的ファイルの置き場（Mount）は入口に数えない。"""
    from fastapi.routing import iter_route_contexts

    for found in iter_route_contexts(routes):
        if type(found.original_route).__name__ != "Mount":
            yield getattr(found, "starlette_route", None) or found       # 古い版では、WebSocket の載せた先の道はこの中にだけある
