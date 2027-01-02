"""ほかの機械の様子を言う言葉（1 か所の表。docs/design-one-computer.md の 8.1）。

画面・断りの文・早見表は、ここの言葉だけを使う。休んでいるかどうかは、この AONEXIS が休ませた記録（power_log）でだけ言い切る。
"""
from __future__ import annotations

from typing import Any

REST = {
    "resting": "休んでいます",
    "silent": "応答がありません（休んでいるか、電源が切れています）",
    "unreachable": "届きません（起こしましたが、応答しませんでした）",
}
NO_WAKE = {                            # 起こさない訳（placement/wake.py の答えと、asks.py の「いいえ」）
    "declined": "「いいえ」と答えたので、しばらく起こしません",
    "skip": "起こさずに、と頼まれたので、起こしません",
    "unwakeable": "この機械から起こす設定はありません",
    "never": "起こさない設定です",
    "ask": "起こす前に聞く設定です",
    "off": "自動で起こす設定が切です",
    "kept": "この機械は、自動では起こさない設定です",
    "games": "ゲームをする機械なので、起こすのは、人の待つ仕事がほかの機械では足りないときだけです",
    "unsure": "ゲームをする機械かを、まだ確かめていないので、起こすのを控えます（その機械の AONEXIS を更新して 1 度つなぐと分かります）",
    "background": "人の待っていない仕事では起こしません",
    "limit": "この 24 時間に {limit} 回起こしたので、もう起こしません（機械を傷めないため。「起こす」を押せば起こせます）",
    "missed": "この 24 時間に {limit} 回、起こそうとしても起きなかったので、しばらく起こしません（電源が入れば、また起こします）",
    "addon": "この拡張機能の頼みで、この 24 時間に {addon} 回起こそうとしたので、しばらく起こしません（起こせなかった回も数えます）",
    "failed": "さっき起こせなかったので、少し待ってから起こします",
}
WAKES, ASKS = "使うと起こします", "使う前に、起こしてよいか聞きます"


def rest(node: dict[str, Any], answered_at: float = 0.0) -> str:
    """応答しない機械の様子（REST の鍵）。answered_at は、最後に答えた時刻。"""
    log = [row for row in node.get("power_log") or [] if isinstance(row, dict)]
    last = log[-1] if log else {}
    seen = max(float(last.get("at") or 0), float(answered_at or 0), float(node.get("seen_at") or 0))
    if float(node.get("wake_failed_at") or 0) > seen and node.get("wake_fails"):
        return "unreachable"
    return "resting" if last.get("what") == "sleep" and float(last.get("at") or 0) >= seen - SLACK_S else "silent"


SLACK_S = 180.0                        # 休むよう頼んでから応答が切れるまで。その間の返事は「起きた」と読まない


def say(state: str, why: str = "") -> str:
    """様子の 1 文に、訳か次の動きを続ける。"""
    return f"{REST[state]}。{why}" if why else REST[state]
