"""音声の専用 venv へ pip で入れる部品の lock（版とハッシュ）。2026-12-19 点検の提案 1。

初回の導入でも `pip install --require-hashes --only-binary=:all: --no-deps -r <lock>` で、依存も含む全部を SHA-256 で照合する
（取り違い・差し替え・中間の依存の混入を拒む）。更新（speech/engine_updates.py）は上流の版の表の値で別に照合する。
- 対象: CPython 3.12・Linux x86_64 または macOS 14 以降の arm64。wheel は 1 つだけ（別の環境の wheel は入らない＝ハッシュが合わず失敗する）。
- 値の出どころ: PyPI の JSON（https://pypi.org/pypi/<名前>/<版>/json の urls[].digests.sha256）。依存の一覧は、実際に入った
  venv の `pip freeze` と各 METADATA の Requires-Dist を読んで決めた（取得はしていない）。
- 版を上げるとき: scripts/gen_venv_lock.py <名前>==<版> ... で行を作り、ここと、固定の版（asr.HAAS_PACKAGES・haas15.PACKAGES）を
  一緒に直す。試験（test_speech_venv_locks.py）が、固定の版と lock の版の一致・行ごとのハッシュを見張る。
"""
from __future__ import annotations

from app.platforms import host

# 名前 -> ((パッケージ, 版, SHA-256) ...)
LOCKS: dict[str, tuple[tuple[str, str, str], ...]] = {
    # sherpa-onnx の venv（Haas-ja v1.0・Parakeet・言語判定・入力フィルターで共用）。asr.HAAS_PACKAGES の初期値に対応
    "sherpa": (
        ("sherpa-onnx", "2.0.1", "c7780d8af6921c18e8e920376b32d7707294e5cd3838f4762cf746ab919bcc40"),
        ("sherpa-onnx-core", "2.0.1", "f4ee0ab91c4ae596e0e49d7de32522a946295e038a652f1c1884d89014ee4ec2"),
        ("numpy", "2.5.5", "704d819265e5d1064d932968e9ee85fff2103ccc78c05b878c06943ba27b8507"),
    ),
    # Haas-ja v1.5 の venv。haas15.PACKAGES（onnxruntime・numpy）と、onnxruntime の依存（flatbuffers・packaging・protobuf）
    "haas15": (
        ("onnxruntime", "1.32.0", "99e1074c4b2197accd5073052a465361be17b89c093b8ffb6e6bd8f986c52df8"),
        ("numpy", "2.5.5", "704d819265e5d1064d932968e9ee85fff2103ccc78c05b878c06943ba27b8507"),
        ("flatbuffers", "26.12.11", "d66fbef33012bcb895eed8254f91ced8c3d5ef4ed6019ae3fe96195edd53e6b3"),
        ("packaging", "26.4", "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
        ("protobuf", "7.37.1", "4bd055200f6efc2ce1a7bdfc73c9849092b2c12b3a3f6be4d39cc1d1c4a7331d"),
    ),
}


# PyPI の cp312 / macosx_arm64。共通の wheel は同じハッシュを使う。
_MAC_HASHES = {
    ("sherpa-onnx", "2.0.1"): "89841ea2b253275f11135a232b671123f46a145536d82bf66cf07087fd93a4d1",
    ("sherpa-onnx-core", "2.0.1"): "82ab505a835e616f568ba6804555969e1b5699341d2b18eb27f0083b068b61ff",
    ("numpy", "2.5.5"): "a3856a97e48ed8371c680fb04120b99fbcc29f2076ebe6dc3deb34f77947c5ca",
    ("onnxruntime", "1.32.0"): "d52510bbbcc880c13b826f7d75cdf33ac5cf0bb864d960000fc29ce73f0cb83e",
    ("protobuf", "7.37.1"): "e68478a816f168492354ee05fea56fd114ecf3d19014a9e8bd2afb15ecb82713",
}


def lock_text(name: str) -> str:
    """pip の requirements 形式（版・ハッシュ付き）"""
    hashes = _MAC_HASHES if host.apple_silicon else {}
    return "".join(f"{package}=={version} --hash=sha256:{hashes.get((package, version), digest)}\n" for package, version, digest in LOCKS[name])


def lock_pins(name: str) -> tuple[str, ...]:
    return tuple(f"{package}=={version}" for package, version, _ in LOCKS[name])
