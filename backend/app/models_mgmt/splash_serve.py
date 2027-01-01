"""Splash に同梱の python で動く小さな入口（AONEXIS 本体からは import しない）。

使い方: <本体>/python/bin/python3 -I -B splash_serve.py <鍵のファイル> <本体のフォルダ> <splash の引数…>
鍵を起動の引数や常駐の指示書に残さないよう、ここで読んで環境変数で渡す（Splash は SPLASH_API_KEY を読む）。
"""
import os
import runpy
import sys

if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        os.environ["SPLASH_API_KEY"] = handle.read().strip()
    if not os.environ["SPLASH_API_KEY"]:
        sys.exit("鍵が空です")
    # -I が入れる物（標準の部品と、同梱の python に入った物）に、本体のフォルダだけを足す。この入口の隣（AONEXIS）は見せない
    sys.path.insert(0, sys.argv[2])
    sys.argv = ["install.launcher", *sys.argv[3:]]
    runpy.run_module("install.launcher", run_name="__main__", alter_sys=True)
