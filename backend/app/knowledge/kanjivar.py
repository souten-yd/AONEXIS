"""旧字体（旧字形・拡張新字体の元の字）→ 新字体の 1 字ずつの対応（検索の正規化用）。

戦前・戦後すぐの資料（公有の古い本の OCR 本文など）は旧字体で書かれていて、新字体の問い（「変圧器」）で
引けない。語の辞書を足し継ぐのではなく、**文字の対応表**で本文（索引）と問いの両方を同じ新字体へ寄せる（textproc.normalize・
search_index.fold がこの関数を通す）。

対応表は data/kyuji_shinji.json（{"變":"変", ...}。Noesis も同じファイルを使う）。出どころ: OpenCC（Apache-2.0）の JPVariants（旧字体→日本の新字体）を、手元に入っている辞書から 1 字ずつ書き出した（403 字。
2026-12-11・外部への取得なし）。1 字→1 字の対応だけを残し、中国語の簡体字になるもの（濾→沪・蔣→蒋）や語を変えるもの（菸→煙・纔→才）は除いた。
文字数が変わらない（1 字→1 字）ので、位置・長さ・座標は変わらない。
"""
from __future__ import annotations

import json
from pathlib import Path

_PATH = Path(__file__).with_name("data") / "kyuji_shinji.json"
SHINJITAI: dict[int, str] = {ord(k): v for k, v in json.loads(_PATH.read_text(encoding="utf-8")).items()}


def to_shinjitai(text: str) -> str:
    """旧字体を新字体へ寄せる（1 字ずつ・長さは変わらない）。"""
    return text.translate(SHINJITAI) if text else ""


# OCR の「判読できない字」の印。古い本の OCR は数式・外字・潰れた字を 〓（GETA MARK）にする
GETA = "\u3013"


def count_geta(text: str) -> int:
    """判読できない字（〓）の数。章・本の品質（優先度の「質」・数式の読み直しの対象）に使う。"""
    return (text or "").count(GETA)


def geta_ratio(text: str) -> float:
    """本文に占める 〓 の割合（空の本文は 0）。"""
    return count_geta(text) / len(text) if text else 0.0
