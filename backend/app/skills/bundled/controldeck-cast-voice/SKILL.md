---
name: controldeck-cast-voice
description: Use when creating character voices (and standing portraits) for a story or game with AONEXIS Project Lab "声と立ち絵". Triggers on "キャラクターの声", "声を作って", "キャスト", "登場人物の声", "cast", project_cast_*. Write the characters and lines first, import them, request voices, hand the screen link to the user to listen and adopt, then build all lines.
license: MIT
metadata:
  author: AONEXIS
  version: "1.0.0"
---

# キャラクターの声づくり

道具は `project_cast_import`・`project_cast_status`・`project_cast_request`・`project_cast_lines`（プロジェクトは今のセッションのもの。引数で選ばない）。
**候補を選ぶ・聴いて採用するのは人の仕事**で、道具では採用できない。画面 `/project-lab/<プロジェクト>/cast` で利用者が行う。

## 手順

1. **人物を決める**: ストーリーの概略から人物ごとに id（英数字・`_.-`）・name・role・gender（男|女|中性）・age・性格・話し方を決める。実在の作品・人物・声を使わない（架空）。
2. **cast.json と台詞の一覧を書く**（プロジェクトの中、例 `cast/cast.json`・`cast/<id>-lines.json`）。形は `docs/project-lab-cast.md`。人物ごとに `caption`（声の説明文）・`ref_text`（見本として読ませる台詞）・`lines`（台詞の一覧のパス）・`source: {"by":"llm","model":"<自分のモデル名>"}`。台詞は `{id, speaker, text, kind}`（kind は line|monologue|cry）。
3. `project_cast_import {relative_path}`: `errors` が空になるまで直して呼び直す。`warnings`（歳と性別の書き出し・ref_text の字数）も直す。
4. `project_cast_request {person_id, fix:"voice", gender, age, note}` を声を作る人物ごとに出す（立ち絵も作るなら `both`）。GPU は 1 枚で列に並ぶので、まず 1〜3 人から。
5. `project_cast_status` で確認待ち（`review`）を見て、**利用者へ `url` を渡して聴いてもらう**。失敗（`error`）は理由を読んで note や caption を直し、画面で取り消してから出し直してもらう。
6. 利用者が採用したら、`project_cast_lines {action:"plan", mode:"rebuild"}` の見積り（人数・行数・秒）を利用者に見せ、了承を得てから `action:"start"` に **expect_people・expect_rows を同じ値で**渡して台詞を作る。
7. 後は `project_cast_status {status:"…"}` で要確認の行を見る。`mode:"review"` で要確認だけ読み直す。

## Irodori（声のモデル）の注意

- **日本語専用**。caption・ref_text・台詞は日本語の自然文。英語の説明文は使えない。
- **caption の先頭の一文に歳と性別**を書く（例: 43歳の男性。低くかすれた声で、短く言い切る。）。外しにくくなる。
- **ref_text は 15〜40 字の台詞**。短い・長いと候補が 4〜10 秒に入らない。
- **〈〉で囲んだ独白・鳴き声・記号の多い行**は止まらずに喋りやすいので、試す台詞から外れる（kind を monologue・cry にする）。数字・固有名詞は誤りやすい。
- 同じ文・声・seed は毎回同じ音。直すときは文か句読点を変える。
- 実在の人の声を参照にしない。

## やらないこと

- 勝手に大量の作業を積まない（start は見積りの値が要る）。
- 利用者の確認なしに採用扱いにしない。ゲームの素材の差し替えはしない。
