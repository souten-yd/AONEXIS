"""記録した時刻からの経過。機械の時計は戻ることがある（電池切れ・時刻合わせ）ので、記録が「未来」になっても待ち続けない。

`now - at` をそのまま比べると、時計が進んでいた間の記録が、時計がその時刻に追いつくまで「たった今」のまま残る
（眠らせた回数が減らない・電源ボタンを押せない・バックアップを作らない）。記録との見くらべは、必ずこの関数を通す。
同じプロセスの中だけの経過には time.monotonic を使う（こちらは戻らない）。
"""
from __future__ import annotations

import math

SKEW_S = 300.0        # ここまでの「未来」は時刻合わせの揺れとみなし、たった今（0 秒）と数える


def since(at: object, now: float) -> float:
    """記録の時刻 at から now までの秒。記録が無い・読めない・SKEW_S より先の未来なら inf（その記録は無い物として扱う）。"""
    try:
        gap = now - float(at) if at else math.inf  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return math.inf
    return gap if gap >= 0 else 0.0 if gap >= -SKEW_S else math.inf
