"""専用 venv（音声・MLX）へ pip で入れる部品の lock（版とハッシュ）。2026-12-19 点検の提案 1。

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
    # MLX の LLM サーバー（models_mgmt/mlx.py）。Apple シリコンの Mac だけなので、値は最初から macOS arm64・cp312 の wheel
    "mlx": (
        ("annotated-doc", "0.0.7", "6bc31bbbec6dfaaedc1676dbc11dbda96fe22a2b5c400e9ebad113fec44a9dc6"),
        ("annotated-types", "0.8.0", "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0"),
        ("anyio", "4.16.0", "c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026"),
        ("certifi", "2026.11.20", "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f"),
        ("cffi", "2.1.1", "f81b3b8f3d4e343550fa4baa0e479bba9f2d29ce9c2e9b51d1ce1718d7442fcf"),
        ("charset-normalizer", "3.5.3", "92bf85ecec3ad6374ae50d870bd1deb34de12bc1158b5fd09036d4c435c6f58c"),
        ("click", "8.5.1", "8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37"),
        ("cryptography", "51.0.1", "bd30acaa76c9f3a0037cb2a9250558bf207b98b9fc97dc1322654986f8a789c2"),
        ("datasets", "5.2.0", "4be9e2882caaf5db13eadc39e93f3da2a995187b99acebac1595bf6c58dfa927"),
        ("dill", "0.4.1", "1e1ce33e978ae97fcfcff5638477032b801c46c7c65cf717f95fbc2248f79a9d"),
        ("fastapi", "0.168.4", "93a769d406576581ac037d6f4b6a16f065b6a010f4749175a11a20506cafaf66"),
        ("filelock", "4.7.0", "4683ff145006a0a568ae9ebcacedab5b7c36974ff1852beb8d24eb543b68769b"),
        ("fsspec", "2026.9.0", "8dd6e646e99ea382bd85f97a45e6b526a442d79423a7dc673f1e2756d05fcb5f"),
        ("h11", "0.16.0", "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86"),
        ("hf-xet", "1.8.2", "64917f32e5e92494afec745d5cdaddf0cd9a3dbb7939eeb1b223c5a5e108457e"),
        ("httpcore", "1.0.9", "2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55"),
        ("httpcore2", "2.18.1", "7efa2a2bb6ee1c499859276252e65083b7ac434f9781a96c9a6d7178b9eec252"),
        ("httpx", "0.29.0", "6734dcf742ced6e8018e45d3f9f7728975b6b3e1085a24f3e2c056069d858bd1"),
        ("httpx2", "2.18.1", "72412b3d2491b60287ed0d261b197e3b1b884212a2054925cc486a8f3d878372"),
        ("huggingface-hub", "2.8.0", "e70940e7dda7b2c49d5bfe521d380501322ba9b96c33745318ffd902793c5ad6"),
        ("idna", "3.22", "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4"),
        ("jinja2", "3.1.6", "85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67"),
        ("kernels", "0.19.3", "8f2bcbc0bae608f8b768fbccf95c5ecdb083c13fc5146a83d3df6f2a08048b38"),
        ("llguidance", "1.11.0", "6debd09cfb54460a4022ea188c105677eae1c2a90195d0e0cc206c56e507893f"),
        ("markdown-it-py", "4.4.0", "54aabf22be5c222fb6267aa11bed4c616658c7cee1ba0dc9bd87a1e3258395ad"),
        ("markupsafe", "3.0.4", "0930db9bdc62d22944e10b066448bb65dc9abe9112880c7cab8da54db4284d5f"),
        ("mdurl", "0.1.2", "84008a41e51615a49fc9966191ff91509e3c40b939176e643fd50a5c2196b8f8"),
        ("miniaudio", "1.73", "cbce1b8d95c20781d161c229ae8d7f5b6bbc649cd1b2c72823f9f2c883787a8e"),
        ("mlx", "0.33.0", "a5bfc218a80489e212fbb80759775671f40faf520176df9369ee72070ef03b6f"),
        ("mlx-audio", "0.6.13", "2d559691548c70a1460f9308ba44cf8c4d2d3c7bf6fbfca81d32b774f6915a12"),
        ("mlx-metal", "0.33.0", "badd3decd5bbd9ddd905a6f35e5ac6111a72a43294acd0679b5414ab9dafc6e0"),
        ("mlx-vlm", "0.8.6", "96b50f5ee39253498aef57fd5ae76c029422df498e103646a4b5780a4f94b8c6"),
        ("multiprocess", "0.70.19", "3a56c0e85dd5025161bac5ce138dcac1e49174c7d8e74596537e729fd5c53c28"),
        ("numpy", "2.5.5", "a3856a97e48ed8371c680fb04120b99fbcc29f2076ebe6dc3deb34f77947c5ca"),
        ("opencv-python", "5.1.0.95", "0b62fb3c71086ea96369e0f47e3b11949345b2f301b88dff97c92c5118176d7b"),
        ("opentelemetry-api", "1.46.2", "fabde235081afc2c5a5203d5df75e15297720295c423a6258ac729b60d6ac15e"),
        ("packaging", "26.4", "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
        ("pandas", "3.1.2", "88f565b046befa51b6729a4c1e919302209cf4026ef0414264f01514842b0984"),
        ("pillow", "13.0.0", "fc481f742ccda20e9ed760b8f978dff50f2a4e9bc253ac167fb0a05b0783ef52"),
        ("pyarrow", "27.0.0", "27d86f60b8cbeff852a6f5715cf36e94072017877940cb2246323e6356961fef"),
        ("pycparser", "3.12", "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e"),
        ("pydantic", "2.14.4", "653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc"),
        ("pydantic-core", "2.50.5", "a9bcf23628860d5a90cacdc188ee3b7d0547a38eb985214f03e7002a6ca0e558"),
        ("pygments", "2.21.1", "25abec17e464ad42ce80606a0f2f9d9097c59868e168ec41f28620c1d74f15e6"),
        ("python-dateutil", "4.0.0", "a5e246f79eb80475e691bf93862cead98decd8a498cf53ba0516fcdc0f50dc1c"),
        ("python-multipart", "0.0.37", "d5b93904aa435d764f9fe8136daf870671aeaba51655be8c1112131bfe8369cd"),
        ("pyyaml", "6.0.5", "33484b3c959ab405a3b120f664b0d8eb6aeae302b4e3fe3eab0e558d9eac7b5c"),
        ("regex", "2026.12.19", "8720ddeef8f3565e3d65b56f02c4d880d561160c3af0e33ca4d0243cf4170365"),
        ("requests", "2.34.2", "2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0"),
        ("rich", "15.0.0", "33bd4ef74232fb73fe9279a257718407f169c09b78a87ad3d296f548e27de0bb"),
        ("safetensors", "0.8.0", "c80201d22cbf405b80647a60ada77bba06c8fba2da2743ba1e89cdcc39a81f25"),
        ("scipy", "1.18.1", "7bbf207c4453ce1ad2e00b17313852b33310b83090c2311bdaf97f93c0380d12"),
        ("sentencepiece", "0.2.3", "9b39b16b889c9d3be4f00f1a0a4283ee81ad8af745d48023e5ab18c724019c08"),
        ("shellingham", "1.5.4", "7ecfff8f2fd72616f7481040475a65b2bf8af90a56c89140852d1120324e8686"),
        ("sounddevice", "0.5.6", "e3aef00ad8b1d1740eb66d9a7671eab88a4d2b8fa4ab33498d742e63b65c309c"),
        ("starlette", "1.11.2", "90b90d0111f9dee1411d613b4a57efb31e6cd8c3f506efddd5f7b15dd32e1aa1"),
        ("tokenizers", "0.23.3", "68649e97d5b43c44c031d8d848874a6eecae8f8fe40ea989aa777a5a83aca716"),
        ("tomlkit", "0.15.3", "a83ce6de3b648e68dd9b50aabadad749ba823eb58b1d026f3c0a283c4767a9c1"),
        ("tqdm", "4.70.2", "5420da0446299e28e4ffacbf567e78f76c304202c830ce2d8333284137ec592e"),
        ("transformers", "5.27.1", "fa82934c056b7cbec8f5db14b2a9ed6ea80ca9e61594f35e434ce208ed5f3ca8"),
        ("truststore", "0.10.5", "9aaaedaefaf06d8b206278cf8b5012bc897f485a874503501e12d776df78951c"),
        ("typer", "0.29.5", "4faa8363dddaf3637e17aa3c172ae6d8e036da07cf8956d405e9acaff78d737b"),
        ("typing-extensions", "4.16.0", "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"),
        ("typing-inspection", "0.4.5", "bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39"),
        ("tzdata", "2026.6", "0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec"),
        ("urllib3", "2.8.1", "12e17a1ecf5a4b92c85b50e43c624b039033bf0ffadb98f77cd8e53fa57b0435"),
        ("uvicorn", "0.58.0", "438461e63406d4d7688c70cfe5b83ac9bbb3dae0554e653fe4d154c64665603e"),
        ("websockets", "17.4", "bcad49104711f88b2b7c3ba166de172857d837248205e541b044a552558fecc3"),
        ("xxhash", "4.1.0", "163e47667ae6449ddbcb58aff4b9a32e937473cdca927fe74e0685919b226d88"),
    ),
}

# macOS の版ごとに wheel が分かれる部品の、ほかの版（26・15）の wheel。pip は機械に合う 1 つを選ぶ。
_OTHER_WHEELS = {
    ("mlx", "0.33.0"): ("ee09bb5d64c33fac8fbd19dbe3ce5af2f97eedd9bf1402ad0fda36cf6dc887f5",
                        "974ab0b9e187299e15bae3d12faf7978d6980e062e4df0bceb66fdb7981144ce"),
    ("mlx-metal", "0.33.0"): ("a9d7fdb8586e99280ab25e3d9b978a00951f8147e8f23e2cec54c85bbd299fb7",
                              "fa23fed91f314ab5582aafc3aef731d16b4f0ac311322363fa604817cdbaa193"),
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
    lines = []
    for package, version, digest in LOCKS[name]:
        allowed = (hashes.get((package, version), digest), *_OTHER_WHEELS.get((package, version), ()))
        lines.append(f"{package}=={version} " + " ".join(f"--hash=sha256:{value}" for value in allowed) + "\n")
    return "".join(lines)


def lock_pins(name: str) -> tuple[str, ...]:
    return tuple(f"{package}=={version}" for package, version, _ in LOCKS[name])
