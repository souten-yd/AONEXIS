"""ログの 1 行から、URL に入っている鍵を消す。

道そのものに鍵が入る口（Webhook・下見・画面の配信）は、アクセスログの行に鍵がそのまま残る。ログを読めるだけの人や、
ログの写しを受け取った人が、その口を使えないようにする。口の数え漏れは tests/test_log_keys.py が本体のルートから見張る。
"""
from __future__ import annotations

import logging
import re

MARK = "…"
# 鍵の 1 つ前までの道。* は 1 段ぶんの何か。前に何が付いても当てる（ほかの機械の下見 /at/<機械>/… も同じ行で消える）。
# hooks はありふれた言葉なので、本体の道だけ（登録アプリや Add-on の画面の道の途中にある hooks の次は、鍵ではない）
PATHS = ("/api/v1/hooks/", "/api/v1/at/*/hooks/", "/project-lab/preview/", "/project-view/r/*/", "/project-view/w/*/")
_PATH = re.compile("(" + "|".join(re.escape(path).replace("/", "/+").replace(r"\*", r"[^/?\s]+") for path in PATHS) + r")[^/?\s\"]+")
# 鍵らしい名前の query の値（Add-on の画面や、外の道具が付けてくる物）。max_tokens のような数は残す
_QUERY = re.compile(r"([?&](?!max_?(?:\w+_)?tokens=)(?:[\w.%-]*(?:token|secret|passw|pwd|jwt|api[_-]?key|auth[_-]?key|authorization|signature|credential|ticket)[\w.%-]*|key|sig|auth|code|session|t?otp)=)[^&\s\"]+", re.I)


def in_path(path: str) -> bool:
    """道そのものに鍵が入る口か。"""
    return _PATH.search(path) is not None


def hide(text: str) -> str:
    return _QUERY.sub(rf"\1{MARK}", _PATH.sub(rf"\1{MARK}", text))


class HideKeys(logging.Filter):
    """uvicorn の行（HTTP と WebSocket）に当てる。形はそのままで、鍵の所だけを替える。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True
