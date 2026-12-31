"""部品（npm・pip・配布元のスクリプト・モデルのエンジン）を動かすときに渡す環境変数。

本体の環境には、起動の設定や、利用者が端末で置いた鍵（ANTHROPIC_API_KEY など）が入り得る。部品の導入は、よその人が書いた手順
（npm の後処理・sdist の setup.py・配布元の install.sh）を動かすので、全部は渡さず、要る物だけを選んで渡す。
足りない変数が見つかったら、呼ぶ側で足さずにここへ足す。鍵の入る変数は足さない。
HF_TOKEN は渡さない: ここを通る部品に、鍵の要るモデルを自分で取りに行く物は無い（モデルは AONEXIS が取り、部品には手元のファイルを渡す）。
要る部品ができたら、その部品だけに part_env(HF_TOKEN=…) で渡す。PYTORCH_ は鍵ではなく GPU の調整なので、ほかの調整と同じく渡す。"""
from __future__ import annotations

import os

# 配布の束の導入（release_bundle.py）が使う、いちばん狭い組
BASE = ("HOME", "HTTP_PROXY", "HTTPS_PROXY", "LANG", "LC_ALL", "NO_PROXY", "PATH", "SSL_CERT_DIR", "SSL_CERT_FILE",
        "http_proxy", "https_proxy", "no_proxy")
_NAMES = frozenset((
    *BASE, "ALL_PROXY", "all_proxy", "USER", "LOGNAME", "SHELL", "LC_CTYPE", "TZ", "TMPDIR", "DEVELOPER_DIR", "SDKROOT",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    # 置き場と取得元（社内の写しなど）
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT", "PIP_CACHE_DIR", "PIP_CONFIG_FILE", "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
    "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_PYTHON_INSTALL_BIN", "UV_PYTHON_PREFERENCE", "UV_NO_CONFIG", "PYTHONPYCACHEPREFIX",
    "NPM_CONFIG_USERCONFIG", "NPM_CONFIG_CACHE", "NPM_CONFIG_PREFIX", "NPM_CONFIG_REGISTRY", "NVM_DIR",
    "npm_config_userconfig", "npm_config_cache", "npm_config_prefix", "npm_config_registry",
    "PLAYWRIGHT_DOWNLOAD_HOST", "HF_HOME", "HF_HUB_CACHE", "HF_ENDPOINT",
    # 組み立て
    "CC", "CXX", "CFLAGS", "CXXFLAGS", "LDFLAGS", "LD_LIBRARY_PATH", "LIBRARY_PATH", "CPATH", "PKG_CONFIG_PATH", "CMAKE_PREFIX_PATH", "MAKEFLAGS",
))
# GPU と計算の調整。利用者が機械に合わせて置く物で、欠けると動かないか遅くなる
_PREFIXES = ("ROCM_", "ROCR_", "HIP_", "HSA_", "AMD_", "GPU_", "CUDA_", "NVIDIA_", "VK_", "RADV_", "MESA_", "GGML_", "LLAMA_CACHE", "LLAMA_ARG_", "OMP_", "PYTORCH_",
             "STRATA_", "MAYA_")
_SECRET = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def part_env(**extra: str) -> dict[str, str]:
    """部品へ渡す環境変数。extra は、その部品にだけ足す・上書きする分。"""
    kept = {name: value for name, value in os.environ.items()
            if name in _NAMES or (name.startswith(_PREFIXES) and not any(word in name for word in _SECRET))}
    return {**kept, **extra}
