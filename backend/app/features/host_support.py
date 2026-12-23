"""機能ごとの「この OS で使えるか・更新できるか」。Linux では Mac 専用の物だけが理由を返す（ほかは空＝従来どおり）。

導入・更新の配布物やスクリプトが Linux 専用の機能は、Mac では導入も更新も出さず、短い理由だけを出す。
`reason()` があるものは、画面のボタン・まとめて導入・自動更新のどれからも外れる（registry の `host_note`）。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import sys
from pathlib import Path

from app.platforms import host

# 上流には Mac で動く物もあるが、AONEXIS の導入の手順が Linux 用だけのもの
_NOT_YET = "AONEXIS からの導入は、まだ Mac に対応していません"
# Mac では導入も更新もできないもの（AONEXIS の手順か配布物が Linux 用だけ・Linux の仕組みに頼る）
_MAC_UNSUPPORTED = {
    "maya-s": "この Mac では使えません（Mac 版は試験的で、128GB 以上のメモリーが要ります）",
    "android-sdk": _NOT_YET,
    "radiance": "AMD の GPU 用です。Mac では使えません",
    "sly-radiance": "AMD の GPU 用です。Mac では使えません",
    "supertonic-3": "Mac では使いません。読み上げは irodori-cpu です（Models の TTS / ASR）",
    "box-playwright": "Linux の箱の中で使う道具です。Mac では使えません",
    "lean-toolchain": "配る物が Linux 用だけなので、Mac ではまだ導入できません",
    "system-zstd": "Linux 用のランタイムの展開に使います。Mac では要りません",
    "system-nct6775": "Linux のドライバです。Mac では要りません",
}
_NPM_KINDS = ("npm", "npm-global", "opencode-plugin", "opencode-mcp")


def is_mac() -> bool:
    return host.name == "macos"


def listed(feature_id: str) -> bool:
    """この OS の一覧に出すか。ほかの OS 専用の物（registry の host）は出さず、名指しされても断る（unsupported）。"""
    from app.features import registry

    return registry.FEATURES[feature_id].get("host", host.name) == host.name


def unsupported(feature_id: str) -> str:
    """この OS では動かない理由。動くなら空。"""
    if not is_mac():
        return "" if listed(feature_id) else "Apple シリコンの Mac 専用です"
    from app.features import registry

    spec = registry.FEATURES[feature_id]
    if spec["kind"] == "release-bundle":
        if f"{host.name}-{platform.machine().lower()}" in spec.get("platforms", ()):
            return ""
        return "Linux 用だけが公開されています。Mac では使えません"
    return _MAC_UNSUPPORTED.get(feature_id, "")


def reason(feature_id: str) -> str:
    """AONEXIS から導入・更新できない理由（動かないもの＋今の環境では入れられないもの）。できるなら空。"""
    if note := unsupported(feature_id):
        return note
    if not is_mac():
        return ""
    from app.features import registry

    kind = registry.FEATURES[feature_id]["kind"]
    if kind == "system-browser":
        return "" if registry.executable(feature_id) else "Mac の Chrome にはまだ対応していません"
    if kind in _NPM_KINDS and shutil.which("npm") is None:
        return f"Node.js が必要です（{host.install_command('node')}）"
    if kind == "npm-global":
        return _npm_global_reason(registry._managed_executable(feature_id))
    return ""


def _npm_global_reason(executable) -> str:
    """Homebrew の npm の置き場は brew で入れた物と同じ。brew の物を npm で上書きしようとすると毎回失敗する。"""
    if executable.exists() and {"Cellar", "Caskroom"} & set(executable.resolve().parts):
        return "Homebrew で入れた物です。更新は brew upgrade で行います"
    if executable.parent.is_dir() and not os.access(executable.parent, os.W_OK):
        return "npm の置き場に書き込めません（管理者が入れた Node.js です）"
    return ""


def python() -> str | None:
    """機能の専用 venv を作る python。Mac の /usr/bin/python3 は古い（3.9）ので、AONEXIS 自身の python を使う。"""
    return sys.executable if is_mac() else shutil.which("python3")


def stale_venv(venv: Path) -> bool:
    """Mac で、別の版の Python（前の版が使った /usr/bin/python3 の 3.9 など）で作った venv か。残すと導入が失敗し続ける。"""
    if not is_mac() or not venv.is_dir():
        return False
    try:
        made = re.search(r"^version\s*=\s*(\d+\.\d+)", (venv / "pyvenv.cfg").read_text(encoding="utf-8"), re.MULTILINE)
    except OSError:
        return True
    return made is None or made[1] != f"{sys.version_info.major}.{sys.version_info.minor}" or not (venv / "bin" / "python").exists()
