"""モデルのフォルダの読み取り専用の共有（推論 PC → 家の LAN・Tailscale の推論ノード）。

別プロセスの小さな HTTP サーバー（`python -m app.model_share serve`・systemd --user の control-deck-model-share.service）。
GET と HEAD だけ。公開してよい重みだけを出す（認証は無し・接続元を allowed_peers で絞る。利用者の決定 2026-12-19）。
設定は settings.py（config.yaml の既定＋画面で変えた settings.json）。一覧・除外・パスの検査は policy.py。
"""
