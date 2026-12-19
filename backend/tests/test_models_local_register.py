"""目的: ローカル GGUF のスキャンと別名の提案（models_mgmt/libraries.py）が、許可ルートの中だけを、深さと件数を限って探すこと。
根拠: Ollama の撤去（2026-12-19）で、モデルのライブラリ（libraries.py）が使う共有の部品を ollama.py から libraries.py へ移した。
移したあとも、許可ルートの外・ファイル指定を断る安全の決まりが変わらないことを固定する。
対象: feature:models, file:backend/app/models_mgmt/libraries.py
"""
import pytest

from tests.conftest import CSRF_HEADERS, _sandbox


def _mk(path, size=16):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"G" * size)


def test_scan_gguf_finds_files_with_depth_limit():
    from app.models_mgmt.libraries import scan_gguf

    base = _sandbox / "gguf-scan"
    _mk(base / "a.gguf", 8)
    _mk(base / "sub" / "b.GGUF", 8)
    _mk(base / "sub" / "note.txt", 4)
    _mk(base / "d1" / "d2" / "d3" / "d4" / "deep.gguf", 8)  # 深さ 4 → 除外

    found = scan_gguf(str(base))
    names = {f["name"] for f in found}
    assert names == {"a.gguf", "b.GGUF"}
    assert all(f["size"] == 8 for f in found)


def test_scan_gguf_rejects_outside_roots_and_files():
    from app.files.service import FileAccessError
    from app.models_mgmt.libraries import scan_gguf

    with pytest.raises(FileAccessError):
        scan_gguf("/etc")
    target = _sandbox / "gguf-scan" / "a.gguf"
    with pytest.raises(ValueError):
        scan_gguf(str(target))  # ファイル指定はエラー


def test_suggest_model_name():
    from app.models_mgmt.libraries import suggest_model_name

    assert suggest_model_name("Qwen2.5-7B-Instruct-Q4_K_M.gguf") == "qwen2.5-7b-instruct-q4_k_m"
    assert suggest_model_name("日本語モデル.gguf") == "local-model"
