"""音声の部品を入れ替える前の評価（物差しと合格の線）。

2026-12-19 利用者「TTS とエンジンの部品も、ボタンと自動更新で入れ替えられるように。手元で評価してから切り替える」。
部品（whisper.cpp・sherpa-onnx・irodori-cpu・Irodori-MF のモデル）は、ソースのビルド・署名・venv と対になっているので、
新しい版を取って置き換えるだけでは、音が壊れたり遅くなったりしても気づけない。そこで **現行の版と新しい版に同じ入力を通して比べ**、
合格したときだけ切り替える（落ちた版は入れず、理由を画面に出す）。

物差しは既にあるものを使う（再発明しない）:
  - 聞き直しの近さ: 文字誤り率 CER = `project_lab.cast_flow.asr_judge`（台詞の読み上げの検査と同じ。SonicForge の speech_check と同じ考え方で、
    「読み上げた音を ASR で書き起こし、台本と比べる」）。
  - ASR を評価する音: 手元の TTS（Supertonic 3 → irodori-cpu の順）で決まった文を作り、キャッシュして使い回す（現行と新しいのに同じ音）。
  - TTS を評価する聞き手: 採用中の ASR（Haas-ja）。

合格の線（定数。意図は下の各行）:
  CER_FLOOR        0.25   新しい版の CER がこれを超えたら落とす（壊れ・取り違いの検知。cast_flow の線 0.15 より緩い: 合成音は読み癖で揺れる）
  CER_REGRESSION   0.05   現行の CER より 0.05 超えて悪くなったら落とす（劣化の検知。現行が元から悪い文で止まらないよう差で見る）
  VOICE_REGRESSION 0.10   見本音声つきの読み上げは、声の複製の揺れが大きいので差の許しを広げる
  SPEED_FACTOR     1.5    かかった秒の合計が現行の 1.5 倍＋文ごとに SPEED_SLACK_S 秒を超えたら落とす（遅くなる更新を入れない）
  LENGTH_RATIO     0.7〜1.4  同じ文の音の長さが現行の 0.7〜1.4 倍から外れたら落とす（読み落とし・暴走・声の混入）
  MIN_RMS          0.005  音の実効値（満点 1.0）がこれ未満なら「ほぼ無音」で落とす
  LOAD_FACTOR      2.0    モデルの読み込み＋最初の 1 文が現行の 2 倍＋30 秒を超えたら落とす（Irodori-MF）
結果は data/updates/speech-eval.json に部品ごとに残し（画面の「評価」）、同じ版を毎日やり直さない（自動のとき）。"""
from __future__ import annotations

import array
import asyncio
import hashlib
import io
import math
import shutil
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config import data_dir
from app.features.auto_update import _read, _write
from app.platforms import host

CER_FLOOR = 0.25
CER_REGRESSION = 0.05
VOICE_REGRESSION = 0.10
SPEED_FACTOR = 1.5
SPEED_SLACK_S = 2.0
LENGTH_RATIO = (0.7, 1.4)
MIN_RMS = 0.005
LOAD_FACTOR = 2.0
LOAD_SLACK_S = 30.0

SENTENCES: dict[str, tuple[str, ...]] = {
    "ja": ("今日は天気が良いので、公園まで散歩に行きます。", "明日の会議は午後三時に始まります。"),
    "en": ("The weather is nice today, so I am going for a walk in the park.",),
}


class Rejected(RuntimeError):
    """評価に落ちたので入れなかった（元の版のまま。理由は評価の記録と画面に出る）。"""


class EvalUnavailable(RuntimeError):
    """評価に使う部品（音を作る TTS・聞き直す ASR）が無くて、評価できない。評価できない版は入れない。"""


@dataclass
class Sample:
    lang: str
    text: str
    heard: str = ""
    cer: float = 1.0
    seconds: float = 0.0          # 聞き取り・合成にかかった秒
    audio_seconds: float = 0.0    # 音の長さ（TTS の評価）
    rms: float = 0.0
    voice: bool = False           # 見本音声を使った読み上げ
    label: str = ""

    def row(self) -> dict:
        return {key: (round(value, 3) if isinstance(value, float) else value) for key, value in asdict(self).items()}


@dataclass
class Verdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


# ---- 測る部品 ----

def wav_stats(data: bytes) -> tuple[float, float]:
    """(音の長さ秒, 実効値 0〜1)。16 bit PCM の WAV だけ読む。"""
    with wave.open(io.BytesIO(data), "rb") as source:
        if source.getsampwidth() != 2:
            raise ValueError("16 bit PCM の WAV ではありません")
        rate, channels, frames = source.getframerate(), source.getnchannels(), source.readframes(source.getnframes())
    samples = array.array("h")
    samples.frombytes(frames[: len(frames) // 2 * 2])
    if not samples or not rate:
        return 0.0, 0.0
    square = sum(value * value for value in samples) / len(samples)
    return len(samples) / channels / rate, math.sqrt(square) / 32768


def cer(text: str, heard: str) -> float:
    """文字誤り率（台詞の読み上げの検査 cast_flow.asr_judge と同じ物差し。聞こえなければ 1.0）。"""
    from app.project_lab import cast_flow

    verdict = cast_flow.asr_judge(text, heard)
    return 1.0 if verdict["cer"] is None else float(verdict["cer"])


async def to_16k(source: Path, target: Path) -> None:
    """ASR の入力の形（16 kHz・16 bit・1 ch）へ変える（本物の入力の変換 workflows/asr.transcribe と同じ ffmpeg）。"""
    ffmpeg = shutil.which("ffmpeg")
    own = None if ffmpeg else host.wav_argv(source, target, 16000)
    if not ffmpeg and not own:
        raise EvalUnavailable("評価の音の変換に ffmpeg が必要です")
    argv = own or [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-ar", "16000", "-ac", "1",
                   "-c:a", "pcm_s16le", str(target)]
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    if await process.wait() != 0 or not target.is_file():
        raise EvalUnavailable("評価の音を変換できませんでした")


def _dir() -> Path:
    path = data_dir() / "updates" / "speech-eval"
    path.mkdir(parents=True, exist_ok=True)
    return path


async def reference_audio(lang: str) -> list[tuple[str, Path]]:
    """ASR の評価に使う音（決まった文を手元の TTS で作り、16 kHz の WAV で保存して使い回す）。返す: [(文, WAV), ...]。"""
    from app.speech import irodori_native, supertonic

    out: list[tuple[str, Path]] = []
    for text in SENTENCES[lang]:
        wav = _dir() / f"{lang}-{hashlib.sha256(text.encode()).hexdigest()[:10]}.wav"
        if not wav.is_file():
            if supertonic.ready():
                data = await supertonic.synthesize(text, lang=lang)
            elif lang == "ja" and irodori_native.ready():
                data = await irodori_native.synthesize(text, speed=1.0, steps=4, style="")
            else:
                raise EvalUnavailable("評価の音を作る TTS（Supertonic 3 か irodori-cpu）がありません")
            raw = wav.with_suffix(".src.wav")
            raw.write_bytes(data)
            try:
                await to_16k(raw, wav)
            finally:
                raw.unlink(missing_ok=True)
        out.append((text, wav))
    return out


# ---- 判定（入力は測った値だけ。純粋な関数） ----

def _speed_reason(label: str, base_seconds: float, cand_seconds: float, count: int) -> str:
    limit = SPEED_FACTOR * base_seconds + SPEED_SLACK_S * count
    if cand_seconds > limit:
        return f"{label}が遅くなります（{cand_seconds:.1f} 秒。現行 {base_seconds:.1f} 秒の {SPEED_FACTOR} 倍＋余裕を超えました）"
    return ""


def judge_asr(base: list[Sample], cand: list[Sample], *, strict: bool = False) -> Verdict:
    """聞き取りの評価。同じ音を現行と新しい版に通した結果を比べる。
    strict は世代をまたぐ入れ替え（別のリポジトリ）用: 現行より悪くならないこと（新しい版の CER ≤ 現行）。
    例: Parakeet v3 は多言語版で英語は v2 の方が良い（実測）。同じリポジトリの更新は 0.05 までの劣化を許す。"""
    reasons: list[str] = []
    for old, new in zip(base, cand, strict=True):
        name = new.label or new.lang
        if not new.heard.strip():
            reasons.append(f"{name}: 何も聞き取れませんでした")
        elif new.cer > CER_FLOOR:
            reasons.append(f"{name}: 聞き取りの誤りが {new.cer:.0%} です（上限 {CER_FLOOR:.0%}）")
        elif new.cer > old.cer + (0.0 if strict else CER_REGRESSION):
            reasons.append(f"{name}: 現行（{old.cer:.0%}）より聞き取りが悪くなります（{new.cer:.0%}）")
    if slow := _speed_reason("聞き取り", sum(s.seconds for s in base), sum(s.seconds for s in cand), len(base)):
        reasons.append(slow)
    return Verdict(not reasons, reasons, {"before": [s.row() for s in base], "after": [s.row() for s in cand]})


def judge_tts(base: list[Sample], cand: list[Sample], *, base_load: float = 0.0, cand_load: float = 0.0) -> Verdict:
    """読み上げの評価。同じ文を現行と新しい版で作り、音の長さ・無音・聞き直した近さ・速さを比べる。"""
    reasons: list[str] = []
    for old, new in zip(base, cand, strict=True):
        name = new.label or new.text[:12]
        if new.rms < MIN_RMS or new.audio_seconds <= 0:
            reasons.append(f"{name}: ほぼ無音の音になりました")
            continue
        ratio = new.audio_seconds / old.audio_seconds if old.audio_seconds else 1.0
        if not LENGTH_RATIO[0] <= ratio <= LENGTH_RATIO[1]:
            reasons.append(f"{name}: 音の長さが現行の {ratio:.2f} 倍です（{LENGTH_RATIO[0]}〜{LENGTH_RATIO[1]} 倍の外）")
        allowed = VOICE_REGRESSION if new.voice else CER_REGRESSION
        floor = CER_FLOOR + (0.15 if new.voice else 0.0)
        if not new.heard.strip():
            reasons.append(f"{name}: 聞き直しても何も聞き取れませんでした")
        elif new.cer > floor:
            reasons.append(f"{name}: 聞き直した誤りが {new.cer:.0%} です（上限 {floor:.0%}）")
        elif new.cer > old.cer + allowed:
            reasons.append(f"{name}: 現行（{old.cer:.0%}）より聞き直しの誤りが増えます（{new.cer:.0%}）")
    if slow := _speed_reason("読み上げ", sum(s.seconds for s in base), sum(s.seconds for s in cand), len(base)):
        reasons.append(slow)
    if base_load and cand_load > LOAD_FACTOR * base_load + LOAD_SLACK_S:
        reasons.append(f"モデルの読み込みが遅くなります（{cand_load:.0f} 秒。現行 {base_load:.0f} 秒）")
    return Verdict(not reasons, reasons, {"before": [s.row() for s in base], "after": [s.row() for s in cand],
                                         "load_before": round(base_load, 1), "load_after": round(cand_load, 1)})


# ---- 結果の保存（画面の「評価」。自動の更新が同じ版を毎日やり直さないためにも使う） ----

def _path() -> Path:
    return data_dir() / "updates" / "speech-eval.json"


def record(component_id: str, version: str, verdict: Verdict) -> dict:
    saved = _read(_path())
    row = {"version": version, "ok": verdict.ok, "reasons": verdict.reasons[:8], "at": time.time(),
           "metrics": verdict.metrics}
    saved[component_id] = row
    _write(_path(), saved)
    return row


def last(component_id: str) -> dict | None:
    row = _read(_path()).get(component_id)
    return row if isinstance(row, dict) else None


def rejected(component_id: str, version: str) -> bool:
    """この版を前に評価して落としたか（自動の更新が、落ちた版を毎日試さないため。手動の更新は再評価できる）。"""
    row = last(component_id)
    return bool(row and row.get("version") == version and not row.get("ok"))
