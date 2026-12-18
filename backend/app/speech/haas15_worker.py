"""Haas-ja v1.5（公式の ONNX の道）で 1 つの WAV（16 kHz・16 bit・1 ch）を文字にする。

専用の venv（onnxruntime・numpy だけ）の python -I で動かす（本体へ読み込まない。asr_sherpa_worker.py と同じ形）。標準入力に JSON:
  {"audio": path, "model_dir": path, "code_dir": path, "mode": "verbatim" | "intended", "threads": n}
標準出力の最後の行に JSON: {"text"}。公式のコード（third-intelligence/Haas-ASR のコミット固定・code_dir に置く）の
`OnnxTranscriber(dir, provider="cpu", threads=n).transcribe(wav, mode=...)` を呼ぶ。"""
import json
import sys
import wave

import numpy as np


def main() -> None:
    request = json.loads(sys.stdin.read())
    sys.path.insert(0, request["code_dir"])
    from pathlib import Path

    from ondevice.onnx.run import OnnxTranscriber

    with wave.open(request["audio"], "rb") as source:
        if source.getframerate() != 16000 or source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise SystemExit("16 kHz・16 bit・1 ch の WAV だけ読めます")
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    engine = OnnxTranscriber(Path(request["model_dir"]), provider="cpu", threads=int(request.get("threads") or 4))
    mode = request.get("mode") if request.get("mode") in engine.modes else None
    print(json.dumps({"text": engine.transcribe(samples, mode=mode)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
