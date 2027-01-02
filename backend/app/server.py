"""uvicorn 起動エントリ。待受ホスト/ポートを config.yaml（server.host/port）から読む。

環境変数 CONTROL_DECK_HOST / CONTROL_DECK_PORT があれば優先する。
これにより systemd ユニットにホストをハードコードせず、設定で LAN/Tailscale 公開を制御できる。
"""
from __future__ import annotations

import copy
import os
from typing import Any

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from app import guarded
from app.config import get_config
from app.platforms import host as platform_host
from app.maintenance import memory_guard, signal_origin, watchdog
from app.standby import swap
from app import datahome

# 停止の合図を受けてから、残っている接続を切って落ちるまでの上限（秒）。
#
# uvicorn の既定は「待ち続ける」である。LLM ゲートウェイは応答を流したまま
# 数分保つので、restart のたびに接続が空くのを待ち、systemd の
# DefaultTimeoutStopSec（90秒）に負けて SIGKILL される。
# 実測 2026-09-14 07:12:58 に SIGTERM、07:13:57 にまだ chat/completions が
# 1 本流れており、07:14:28 に Killing process ... with signal SIGKILL。
#
# SIGKILL は shutdown handler を 1 つも走らせない（lease の返却も、prompt 状態の
# 書き出しも、監査の書き終わりも飛ぶ）。上限を切れば、残りを切ってでも
# 自分の後始末をしてから落ちる。90 秒より十分手前に置く。
GRACEFUL_SHUTDOWN_SECONDS = 30


def log_config() -> dict[str, Any]:
    """uvicorn の行の書き方。URL に入る鍵は消す（security/log_keys.py）。
    journal が時刻を付けない OS（ログはファイル）では、行に時刻を入れる。無いと、いつの行か分からず期間で読めない。"""
    config = copy.deepcopy(LOGGING_CONFIG)
    config["filters"] = {"keys": {"()": "app.security.log_keys.HideKeys"}}
    for item in config["handlers"].values():
        item["filters"] = ["keys"]
    if not platform_host.has_systemd:
        for item in config["formatters"].values():
            item["fmt"] = f"%(asctime)s {item['fmt']}"
    return config


def main() -> None:
    # glibc の arena の数は、thread を作る前に絞る（本番は MALLOC_ARENA_MAX を持たず、thread ごとに arena が膨らんでいた）
    memory_guard.limit_arenas()
    watchdog.dump_on_abort()
    # 停止の合図の見張りは、他の thread を作る前に置く。block は呼んだ thread の
    # mask であり、以後に作る thread が引き継ぐためで、順序を違えると引き継がな
    # かった thread に配送されて素通りする。
    signal_origin.install()
    platform_host.extend_path()      # Mac の常駐から Homebrew の道具（tmux など）を見えるようにする
    datahome.armed = True
    datahome.wait(datahome.problem)  # 前はあった data が見えない（外付けが外れた）なら、空の data を作らずに待つ
    swap.at_startup()                # 控えとの入れ替えの途中なら、DB を開く前に、決まった方へ最後まで進める
    datahome.wait(datahome.key_problem)   # 前はあった鍵が無いなら、新しい鍵を作らずに待つ
    cfg = get_config()
    host = os.environ.get("CONTROL_DECK_HOST") or cfg.server.host
    port = int(os.environ.get("CONTROL_DECK_PORT") or cfg.server.port)
    if guarded.active():
        guarded.serve(log_level="info", log_config=log_config(), timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
        return
    uvicorn.run("app.main:app", host=host, port=port, log_level="info", log_config=log_config(),
                timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)


if __name__ == "__main__":
    main()
