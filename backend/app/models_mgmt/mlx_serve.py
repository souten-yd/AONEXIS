"""MLX の専用 venv の python で動く小さな入口（AONEXIS 本体からは import しない）。

使い方: <venv>/bin/python -I mlx_serve.py <鍵のファイル> <mlx_vlm.server の引数…>
鍵を起動の引数や常駐の指示書に残さないよう、ここで読んで環境変数で渡す。モデルに同梱の Python は動かさない。
"""
import os
import runpy
import sys

if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        os.environ["MLX_VLM_SERVER_API_KEY"] = handle.read().strip()
    if not os.environ["MLX_VLM_SERVER_API_KEY"]:
        sys.exit("鍵が空です")
    os.environ.pop("MLX_TRUST_REMOTE_CODE", None)
    sys.argv = ["mlx_vlm.server", *sys.argv[2:]]
    runpy.run_module("mlx_vlm.server", run_name="__main__", alter_sys=True)
