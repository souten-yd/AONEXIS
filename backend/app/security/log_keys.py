"""ログの 1 行から、URL に入っている鍵を消す。

道そのものに鍵が入る口（Webhook・下見・画面の配信）は、アクセスログの行に鍵がそのまま残る。ログを読めるだけの人や、
ログの写しを受け取った人が、その口を使えないようにする。口の数え漏れは tests/test_log_keys.py が本体のルートから見張る。
"""
from __future__ import annotations

import logging
import re

MARK = "…"
# 鍵の 1 つ前までの道。* は 1 段ぶんの何か。前に何が付いても当てる（ほかの機械の下見 /at/<機械>/… も同じ行で消える）
PATHS = ("/hooks/", "/project-lab/preview/", "/project-view/r/*/", "/project-view/w/*/")
_PATH = re.compile("(" + "|".join(re.escape(path).replace(r"\*", r"[^/?\s]+") for path in PATHS) + r")[^/?\s\"]+")
# 鍵らしい名前の query の値（Add-on の画面や、外の道具が付けてくる物）
_QUERY = re.compile(r"([?&](?:[\w.%-]*(?:token|secret|passw|api[_-]?key|signature|credential|ticket)[\w.%-]*|key|sig|auth|code)=)[^&\s\"]+", re.I)


def hide(text: str) -> str:
    return _QUERY.sub(rf"\1{MARK}", _PATH.sub(rf"\1{MARK}", text))


class HideKeys(logging.Filter):
    """uvicorn の行（HTTP と WebSocket）に当てる。形はそのままで、鍵の所だけを替える。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True
