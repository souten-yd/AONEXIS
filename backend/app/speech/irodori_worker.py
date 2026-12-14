"""Irodori v5 Small-MF. Run only in the isolated CPU environment."""
import json
import sys
import os
import select
from pathlib import Path

# Reserve the pipe for acknowledgements. Libraries may print to stdout.
reply = os.fdopen(os.dup(1), "wb", buffering=0)
os.dup2(2, 1)

import soundfile as sf
import torch

sys.path.insert(0, str(Path.cwd() / "mf"))
from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey, SamplingRequest


def chunks(text: str):
    while len(text) > 90:
        end = max(text.rfind(mark, 30, 90) for mark in "。！？、\n ") + 1 or 90
        yield text[:end].strip()
        text = text[end:].strip()
    if text:
        yield text


def main() -> None:
    torch.set_num_threads(6)
    runtime = InferenceRuntime.from_key(RuntimeKey(
        checkpoint="model/model.safetensors", model_device="cpu", codec_device="cpu"))
    if not runtime.is_meanflow or not runtime.watermarker.ready:
        raise RuntimeError("MeanFlow or SilentCipher unavailable")
    while select.select([sys.stdin], [], [], 90)[0]:
        line = sys.stdin.buffer.readline()
        if not line:
            return
        synthesize(runtime, json.loads(line))
        reply.write(b"ok\n")


def synthesize(runtime: InferenceRuntime, request: dict) -> None:
    audio = []
    for text in chunks(request["text"]):
        result = runtime.synthesize(SamplingRequest(
            text=text, ref_wav=request.get("reference"), style_caption=request["style"] or None,
            num_steps=request["steps"], duration_scale=1 / request["speed"], seed=1234,
        ), log_fn=None)
        audio.append(result.audio.detach().float().cpu().reshape(-1))
    sf.write(request["output"], torch.cat(audio).numpy(), result.sample_rate, subtype="PCM_16")


if __name__ == "__main__":
    main()
