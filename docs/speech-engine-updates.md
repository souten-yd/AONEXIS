# ASR・TTS の実行部品の更新（2026-12-19）

利用者の依頼（2026-12-19）: Models の「TTS / ASR」の更新（v0.405・#1132）は、ASR の Hugging Face モデル 3 つだけがボタンで入れ替えられた。
TTS（Irodori-MF・irodori-cpu）と ASR のエンジンの部品（whisper.cpp・sherpa-onnx）も、同じ体験（確認 → 取得 → 検証 → **手元で評価** → 入れ替え → 動かなければ自動で元へ）にする。
実装は `backend/app/speech/engine_updates.py`（流れ）・`evaluate.py`（物差しと合格の線）・`updates.py`（確認・一覧・自動の判断）・`pins.py`（採用した版の印）。

## 今の入れ方（実物で確かめた 2026-12-19）と、入れ替えに要る手順

| 部品 | 今の入れ方 | 置き場所（data/runtimes 以下） | 使うランタイム | 更新の手順（新しい版を別の場所へ並べ、印を向け替える） | 前の版・戻し方 |
|---|---|---|---|---|---|
| asr-sherpa（sherpa-onnx 2.0.1） | `asr.ensure_sherpa`: `python -m venv` + `pip install sherpa-onnx==・sherpa-onnx-core==・numpy==`（`asr.HAAS_PACKAGES`）。署名は無い。完成の印 `venv-ready`（版の一覧） | `asr-haas/v1/venv`（約 124 MB）。Haas・Parakeet・言語判定・入力フィルターが共用 | ASR の Haas-ja・Parakeet・日英自動（`asr_sherpa_worker.py` を 1 回ごとに起こす。常駐しない） | PyPI の版の表から全 wheel の SHA-256 を取り、**`asr-haas/v1/venv-<版>`** を作って `pip install --require-hashes --only-binary=:all:` → 現行・新しい版の python で同じ音を聞き取らせて比べる → 合格したら `_haas_gate` の中で印（`asr-sherpa`）を向け替え、導入済みの全エンジンで読み込み確認 | 前の venv はそのまま残る（既定の `venv` は常に残す）。戻すのは印を既定へ向けるだけ |
| asr-whisper（whisper.cpp v1.9.1） | `asr.install_whisper`: `git clone --branch <タグ>` + `cmake`（静的・`whisper-cli` だけ）。署名は無く、版は固定タグ。モデル `ggml-large-v3-turbo.bin`（1.6 GB）は SHA-256 固定 | `whisper.cpp/v<版>/bin/whisper-cli`・`models/`・`install-revision`（版ごとの場所） | ASR の「whisper」（控え。Haas が失敗したとき・選んだとき） | GitHub API でタグの指す**コミット**を取り、`git clone` した HEAD と照合 → `whisper.cpp/v<新>/` へビルド（数分）→ モデルは旧の場所からハードリンク（無理ならコピー）して SHA-256 を照合 → 同じ音を現行・新しいバイナリに通して比べる → 合格したら印（`asr-whisper`）を向け替え | 旧 `v<版>/` は残る（既定の版は常に残す）。戻すのは印を既定へ向けるだけ。モデルの上流の変更は取り替えない（固定ハッシュ） |
| tts-irodori-cpu（0.1.5） | `irodori_native._prepare`: GitHub Release の tar（SHA-256 固定）+ `SHA256SUMS` を **`ssh-keygen -Y verify` で署名検証**（鍵 2 つをコードに固定）+ 取り出した実行ファイルの SHA-256 固定。GGUF（1.6 GB）は HF のコミット固定 | `irodori-cpu/irodori-cpu`・`Irodori-TTS-…gguf`・`verified-<版>-<コミット>`・`active.voice.gguf`（見本音声） | TTS「irodori-cpu」（`irodori-cpu worker` を 1 回ごとに起こす）。キャスト・マイク録音の声 | GitHub API の Release（配布物の大きさ・digest）→ tar・SHA256SUMS・署名を取得 → **コード固定の鍵で署名を検証** → 署名つきの表の tar の SHA-256 と照合 → 実行ファイルを `irodori-cpu-<版>` へ取り出す（SHA-256 を記録）。GGUF が変わっていれば `<コミット8桁>-<名前>` へ取得 → 現行・新しいので同じ文を作り、ASR（Haas-ja）で聞き直して比べる。**登録済みの見本音声（active.voice.gguf）でも 1 文**（新しい版で読めなければ落とす）→ 合格したら印（`tts-irodori-cpu`）を `_gate` の中で向け替え、`ready()` と合成の確認 | 旧の実行ファイル・モデルは残る。巻き戻しは印を前の版へ向ける |
| tts-irodori-mf（モデル群 3 リポジトリ） | `irodori._prepare`: git の SOURCE（コード）を fetch + `uv sync --frozen` で venv + HF の 3 リポジトリ（コミット・サイズ・SHA-256 固定） | `tts-irodori/model`（本体 4.8 GB。平らな置き場）・`hf/hub/models--*/snapshots/<コミット>`（コーデック・silentcipher）・`mf`・`venv` | TTS「irodori-mf」（`irodori_worker.py` の常駐 worker、90 秒で自動終了） | 変わったリポジトリだけ取得（変わらない大きなファイルは旧から引き継ぎ）→ `.update-next/`（`mf`・`venv` は旧を共有、`model`・`hf` は新しいもの）を作り、**別プロセスの worker で現行・新しいモデルを起こして**同じ文を合成 → 聞き直し・音の長さ・読み込み時間を比べる → 合格したら `_gate` の中で `model` ↔ `model-prev` を入れ替え・新しいスナップショットを置き・`refs/main` を向け替え、印を保存して合成の確認 | `model-prev`・旧スナップショットが残る。**コード（SOURCE）と venv は更新しない**（新しいモデルが今のコードと合わなければ評価で落ちる） |
| asr-haas / asr-parakeet / asr-lid | （v0.405 から変更なし）HF のモデル | | | 取得 → 検証 → 読み込み確認 → 入れ替え → 戻す | `.update-prev` |
| tts-supertonic-3 | 上流は archived | `data/archives/supertonic-3`（保管庫） | | **更新しない・保管庫に触らない** | |

共通: 取得が済んでから切り替える。動いている推論・Job は止めず、各部品の門（`_haas_gate`・`irodori_native._gate`・`irodori._gate`）が空くのを待って切り替える。
更新の取得量は「更新」ボタンの確認に出す（`bytes`）。空き容量が足りなければ始めない。ビルドや署名の確認に失敗しても、置いた場所は片付け、印は変えない。
署名の鍵（irodori-cpu）はコードに固定したものだけを使い、更新でも変えない。v0.2.0 の `SHA256SUMS` は 3 機種の行を含み、固定の鍵で署名が通ることを 2026-12-19 に確かめた（読むだけ）。

## 評価（物差しと合格の線）

「現行の版」と「新しい版」に **同じ入力** を通して比べる（`evaluate.py`）。物差しは既存のものを使う。
文字誤り率 CER は台詞の読み上げの検査（`project_lab.cast_flow.asr_judge`）と同じで、SonicForge の `speech_check`（読み上げた音を ASR で書き起こして台本と比べる）の考え方に合わせた。

- ASR の部品（sherpa-onnx・whisper.cpp）: 手元の TTS（Supertonic 3 → irodori-cpu）で決まった日本語 2 文・英語 1 文を作って 16 kHz にし（キャッシュして使い回す）、現行と新しい版で書き起こす。
- TTS の部品（irodori-cpu・Irodori-MF）: 決まった日本語 2 文（irodori-cpu は見本音声があれば＋1 文）を、現行と新しい版で作り、音の長さ・実効値・かかった秒を測り、採用中の ASR（Haas-ja）で聞き直して CER を出す。

| 項目 | 合格の線 | 意図 |
|---|---|---|
| 聞こえた文 | 空でない | 壊れ・無音の検知 |
| CER の上限 | 0.25 以下（見本音声つきは 0.40） | 取り違い・崩れ |
| CER の悪化 | 現行 + 0.05 以内（見本音声つきは + 0.10） | 劣化（元から悪い文で止まらないよう差で見る） |
| 速さ | かかった秒の合計が現行の 1.5 倍 + 文ごと 2 秒以内 | 遅くなる更新を入れない |
| 音の長さ（TTS） | 現行の 0.7〜1.4 倍 | 読み落とし・暴走・声の混入 |
| 無音（TTS） | 実効値 0.005 以上 | ほぼ無音 |
| 読み込み（Irodori-MF） | 現行の 2 倍 + 30 秒以内 | 起動の悪化 |
| 新しい版が動かない | 例外はそのまま「落ちた」 | 例: 見本音声が新しい版で読めない |

聞き手・音を作る側（Haas-ja・Supertonic 3 など）が無いときは「評価できない」として更新しない。評価に落ちた版は入れず、理由を画面（Models の TTS / ASR の上部）・診断「音声モデルの更新」・通知に出す。
結果は `data/updates/speech-eval.json`。自動更新は、前に評価で落とした版を毎日やり直さない（手動の「更新」は再評価する）。評価の線は `evaluate.py` の定数で、実機の数字を見て調整する。

## 実機で確かめる手順（Opus が行う。自動の試験は偽物の取得・ビルドだけ）

前提: 本番の ControlDeck に載ってから（マージ・Release・本番の自動更新）。実際の取得・ビルドを伴うので、利用者のいない時間に、他の評価・推論が無いことを確かめてから。

1. 画面: Models → TTS / ASR で「更新を確認」。whisper.cpp v1.9.6・irodori-cpu v0.2.0・sherpa-onnx 2.0.4 に「新しい版」と大きさが出ること。エキスパートで部品ごとの現行・最新が見えること。
2. 部品を 1 つずつ（`POST /api/v1/speech/updates/run-jobs` の `components`、または画面の「更新」。全部まとめず、1 本ずつ）:
   - `asr-sherpa`: `asr-haas/v1/venv-2.0.4` ができ、評価の結果（`speech-eval.json`）で CER・秒が現行と並ぶこと。切り替え後、本物の音声入力（日本語・英語・日英自動）が文字になること。`speech-pins.json` に `asr-sherpa` の印、「前の版へ戻す」で既定の venv に戻ること。
   - `asr-whisper`: `whisper.cpp/v1.9.6/` のビルド（数分・git と cmake が要る）、モデルがハードリンクされていること（`ls -i`）。whisper を選んだ状態の音声入力が動くこと。
   - `tts-irodori-cpu`: 署名の検証が通ること（通らなければ理由が出て入らない）。見本音声を登録している状態で「見本音声つき」の評価が通ること（v0.2.0 が v0.1.5 の voice ファイルを読めるかはここで初めて分かる。読めなければ落ちて、理由に見本音声の作り直しが出る）。キャストの声・マイク録音の声で読み上げられること。
   - `tts-irodori-mf`: モデルが変わっているときだけ動く（取得 数 GB）。メモリ（現行と新しいモデルを順に読み込む）に余裕があること。
3. 失敗の確かめ: 評価の定数（例: `CER_REGRESSION` を負の値）を一時的に厳しくして「評価に落ちたので入れていません」が画面・診断・通知に出ること、置き場所（`venv-<版>`・`v<版>/`・`irodori-cpu-<版>`）が片付くこと。確かめたら定数を戻す。
4. 自動更新: 切にしたまま、時刻を近くして入にし、使われている間は待つこと・落ちた版を翌日やり直さないことをログで確かめる。確かめたら元の設定へ戻す。
5. 後片付け: 一時の評価ファイル（`data/updates/speech-eval/work-*`）が残っていないこと。ローカル評価で入れた一時のモデル・フォルダは都度消す。
