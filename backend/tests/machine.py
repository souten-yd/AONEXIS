"""試験がどの機種で意味を持つかの目印。その機種に無い仕組みの試験は、失敗ではなく、理由の付いたスキップにする。

使い分け（利用者 2026-12-23「機種ごとに無効な試験はスキップするように」）:
- その OS にしか無い仕組み（/proc・systemd・AMD の GPU・launchd など）を本当に動かす試験 → linux_only・mac_only に理由を書く。
- 道具が入っていれば動く試験 → needs。
- 置き場所や道具の都合で落ちるだけの試験は、スキップせず直す（Unix ソケットの名前の長さは conftest の socket_dir）。
両方の OS で落ちる試験には使わない（直すか、`./deck.sh tests failures` で扱う）。
"""
from __future__ import annotations

import shutil
import sys

import pytest


def linux_only(reason: str):
    return pytest.mark.skipif(not sys.platform.startswith("linux"), reason=f"Linux だけの試験: {reason}")


def mac_only(reason: str):
    return pytest.mark.skipif(sys.platform != "darwin", reason=f"Mac だけの試験: {reason}")


def needs(tool: str):
    return pytest.mark.skipif(shutil.which(tool) is None, reason=f"この機械に {tool} が入っていない")
