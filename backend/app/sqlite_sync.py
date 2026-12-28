"""SQLite の「まとめ書き（checkpoint）」を、装置の中まで書き切らせる設定（docs/design-resilience-and-security.md 3.1）。

WAL では、まとめ書きの同期が本当に届いていれば、停電で失うのは直前の書き込みだけで、DB は壊れない。macOS の普通の fsync は
装置の中まで届かないので、まとめ書きのときだけ F_FULLFSYNC を使わせる。ほかの OS では何も変わらない（SQLite が無視する）。
毎回の書き込みを書き切る `fullfsync` は使わない（実測 2026-12-28、内蔵・1 KB を 3,000 回: 0.1 秒 → 10 秒。書き込みの量は同じ）。
この設定の実測: 書き込みの量は変わらず、まとめ書きに当たった 1 回だけ 8 ms ほど延びる。

WAL を使う DB を足したら、開く所でこの 1 行を流す（tests/test_sqlite_sync.py が、流していない所を見つける）。
"""
CHECKPOINT_SYNC = "PRAGMA checkpoint_fullfsync=ON"
