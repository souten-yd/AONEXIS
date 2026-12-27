"""MLX の専用 venv の python で動く小さな入口（AONEXIS 本体からは import しない）。

使い方: <venv>/bin/python -I mlx_serve.py <鍵のファイル> <mlx_vlm.server の引数…>
鍵を起動の引数や常駐の指示書に残さないよう、ここで読んで環境変数で渡す。モデルに同梱の Python は動かさない。
"""
import os
import runpy
import sys


def refuse_model_code(*folders: str) -> None:
    """folders の中のファイルから来たコードを、この process では動かせなくする。

    MLX_TRUST_REMOTE_CODE を切るだけでは足りない。mlx-vlm 0.8.6 の Gemma 4 などの部品は、既定で同梱のコードを許して
    transformers へ渡す（2026-12-27 に偽のモデルで確認）。transformers は HF_HOME の中へ写してから動かすので、そこも断る。"""
    inside = tuple(os.path.realpath(folder) + os.sep for folder in folders)

    def guard(event: str, args: tuple) -> None:
        if event == "exec" and os.path.realpath(getattr(args[0], "co_filename", "")).startswith(inside):
            raise PermissionError("モデルに同梱の Python は動かしません")

    sys.addaudithook(guard)         # 足した hook は、後から動くコードには外せない


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        os.environ["MLX_VLM_SERVER_API_KEY"] = handle.read().strip()
    if not os.environ["MLX_VLM_SERVER_API_KEY"]:
        sys.exit("鍵が空です")
    os.environ.pop("MLX_TRUST_REMOTE_CODE", None)
    refuse_model_code(sys.argv[sys.argv.index("--model") + 1], os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"))
    sys.argv = ["mlx_vlm.server", *sys.argv[2:]]
    runpy.run_module("mlx_vlm.server", run_name="__main__", alter_sys=True)
