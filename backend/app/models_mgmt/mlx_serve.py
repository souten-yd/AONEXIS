"""MLX の専用 venv の python で動く小さな入口（AONEXIS 本体からは import しない）。

使い方: <venv>/bin/python -I mlx_serve.py <鍵のファイル> <mlx_vlm.server の引数…>
鍵を起動の引数や常駐の指示書に残さないよう、ここで読んで環境変数で渡す。モデルに同梱の Python は動かさない。
"""
import os
import runpy
import sys


def only_installed_code() -> None:
    """この process で動かせるコードを、Python 本体とこの venv に入れた物だけにする。

    サーバーは trust_remote_code を切って渡すが、部品によってはモデルに同梱のコードを許し直す（mlx-vlm 0.8.6 の inkling。
    2026-12-27 に偽のモデルで確認）。置き場は設定ファイルの絶対パスでも指せて、同じ場所の別の書き方（大文字と小文字・
    /System/Volumes/Data）もあるので、断る場所ではなく許す場所を並べる。"""
    inside = tuple(os.path.realpath(folder) + os.sep for folder in (sys.prefix, sys.base_prefix))

    def guard(event: str, args: tuple) -> None:
        if event == "exec":                         # ファイルから読んだコード。<string> などは、動いているコードが作った物
            name = getattr(args[0], "co_filename", "")
            name = "" if name.startswith("<") and name.endswith(">") else name
        elif event == "import":                     # .so は exec を通らず、ここへ場所が来る
            name = args[1]
        elif event == "open" and isinstance(args[0], str) and args[0].endswith(".pyc"):       # 中の co_filename は偽れる
            name = args[0]
        else:
            return
        if name and not os.path.realpath(name).startswith(inside):
            raise PermissionError(f"入れた部品ではない Python は動かしません（モデルに同梱のコードなど）: {name}")

    sys.addaudithook(guard)         # 足した hook は、後から動くコードには外せない


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        os.environ["MLX_VLM_SERVER_API_KEY"] = handle.read().strip()
    if not os.environ["MLX_VLM_SERVER_API_KEY"]:
        sys.exit("鍵が空です")
    os.environ.pop("MLX_TRUST_REMOTE_CODE", None)
    only_installed_code()
    sys.argv = ["mlx_vlm.server", *sys.argv[2:]]
    runpy.run_module("mlx_vlm.server", run_name="__main__", alter_sys=True)
