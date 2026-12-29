"""目的: 段が終わった後で新しい OA 本文取得を始めない。
評価: 合成 async Event の実収集器。外部通信なし。
対象: file:backend/app/workflows/research_gather.py
根拠: 2026-12-28 #1250 の短本文代替先取得回帰。
"""
import asyncio

import pytest

from app.workflows.research_gather import Gatherer
from app.workflows.research_sources import Ask


@pytest.mark.parametrize("resolve_first", [False, True])
def test_no_new_oa_after_collection_return(resolve_first):
    async def run():
        seen = []
        release = asyncio.Event()
        started = asyncio.Event()
        stage_returned = False

        async def fetch(url, limit):
            seen.append((url, stage_returned))
            if url.endswith("/first"):
                started.set()
                await release.wait()
                return "short"
            return "content " * 100

        async def resolve(_doi):
            started.set()
            await release.wait()
            return ["https://example.test/first", "https://example.test/alternate"]

        async def search(*args):
            return []

        meta = {"doi":"10.1234/synthetic"} if resolve_first else {
            "oa_urls":["https://example.test/first","https://example.test/alternate"]}
        async with Gatherer(search, fetch, papers=1, resolve=resolve) as g:
            assert g.add([{"kind":"paper", "title":"Synthetic archive", "url":"https://example.test/article",
                           "snippet":"x"*400, "meta":meta}], Ask("openalex", "synthetic")) == 1
            rnd = await g.collect([], pages=0, stage_s=0.05)
            assert started.is_set() and rnd.pages == 0 and rnd.late == 1
            stage_returned = True
            release.set()
            for _ in range(10):
                await asyncio.sleep(0)
            assert seen == ([] if resolve_first else [("https://example.test/first", False)]), repr(seen)
    asyncio.run(run())
