# 計画: シミュレーション開発の知識を第二の脳へ（2026-12-12）

## 0. 利用者の決定

| 日付 | 決定 |
|---|---|
| 2026-11-30 | 最終ゴールは**第二の脳**。関連情報を網羅的に検索できることと、回答の質を上げることへの寄与で、優先順位を決める |
| 2026-12-12 | 「流体シミュレーションを作って」「電磁気解析ソフト」「モータ制御・センサレス制御のシミュレーション」などの注文に応えたい。パワエレをはじめとした技術データを集め、アプリの正確さを担保し、計算式を取り出したい |
| 2026-12-12 | 理論・参照の実装・検証用のベンチマークの 3 層で進める（「それで進めて」）。**第二の脳として使う**（前にも言ったこと） |
| 2026-12-12 | 国会図書館は古すぎるので、構築と取得はやめた（`docs/HANDOFF-knowledge-atlas.md`） |

## 1. 形: 別の目録を作らず、Noesis の網に入れる

- 3 層の知識は、全部 **Noesis に入れて概念でつなぐ**。
  - ① 理論: 式・前提・離散化・制御則
  - ② 参照の実装: OSS の該当箇所
  - ③ 検証用のベンチマーク: 問題の定義・基準値・許容誤差
  - 自分の物: 作ったシミュレーション・合否・メモ・考え
- 引く道は 1 つ。AI アシスタント・DeepResearch・OpenCode／Nexarch の開発は、どれも同じ検索（Noesis の知識の検索と atlas の概念の網）で引く。
- 注文で作ったシミュレーションと、そのベンチマークの合否は、Noesis へ戻す。使うほど網が育つ。
- 例: 「センサレス制御」の概念から、次の 4 つがたどれる。
  - 拡張誘起電圧の観測器の式
  - VESC・SimpleFOC の観測器の箇所
  - 基準のモータ定数と、推定誤差の測り方
  - 過去に作った模擬の結果

## 2. 正確さの担保: ベンチマークの合格を完了の条件に

- 注文の流れ: ①で式を選ぶ → ②を手本に書く → ③の基準値と比べる → 合格したものだけを渡す。
- 許容誤差は、問題ごとに根拠つきで持つ。根拠が無い問題は「参考」で、合否には使わない。
  - 解析解の問題: 収束次数と誤差
  - 実測の問題: 文献の幅
- センサレス制御の推定誤差には、公開の基準値がほとんど無い（調査）。シミュレーションの中では真の位置・速度が分かるので、「真の値 − 推定値」をその場で測る形を検証にする。
- 合否は機械が決める（Nexarch の Lean の検証の段と同じ考え方）。

## 3. 最初に入れるもの（調査の結果。詳細と確認の度合いは `docs/research-sim-knowledge.md`）

### 3.1 検証用のベンチマーク（各分野 5 問）

**流体**
- ポアズイユ・クエット流れの厳密解
- Taylor–Green 渦 2D
- 蓋駆動キャビティ（Ghia 1982）
- DFG 円柱 2D-1: C_D=5.57953523384・C_L=0.010618948146・Δp=0.11752016697。司令塔が FeatFlow の公式ページで一致を確かめた
- DFG 円柱 2D-2
- 次点: 自然対流キャビティ（熱）・Sod の衝撃波管（圧縮）

**電磁気**
- TEAM 7（渦電流・実測値つき）
- 導体球・円柱の渦電流の解析解
- 無限長導線・同軸線路
- 平行平板・誘電体球
- Mie 散乱

**モータ制御**
- PMSM の dq の電圧方程式とトルクの式（定常の検算・MTPA・電圧円）
- SVPWM の線形変調域の上限
- Modelica の電動機の標準例（BSD）で作る基準の波形
- 公開のモータ定数の組
- センサレスの「真の値 − 推定値」の測り方

### 3.2 参照の実装（写してよい・読むだけ、の区分を必ず持つ）

| 区分 | 流体 | 電磁気 | モータ制御 |
|---|---|---|---|
| 写してよい（MIT・BSD・Apache・CC BY） | CFD Python・PhiFlow・lettuce・PyFR | NGSolve/TEAM-problems（MIT・司令塔が確認）・MFEM・scikit-fem・pyleecan | gym-electric-motor・SimpleFOC・ODrive・Modelica Standard Library |
| 読んで学ぶだけ（GPL・AGPL・LGPL） | OpenFOAM・Dedalus・OpenLB・Basilisk・Palabos（AGPL）・SU2（LGPL） | Elmer・GetDP・openEMS・Meep・FEniCSx（LGPL） | VESC（GPL-3。観測器・高周波注入・始動の実装が最も豊富） |

- 読むだけの物は、考え方を引いてよい。コードはアプリへ写さない。区分は Noesis の文書の meta に持ち、開発の道具が写すときに見る。

### 3.3 理論
- CFD Python（CC BY 4.0）・PyFR の文書（CC BY 4.0）。
- MIT OCW・TU Delft OCW（CC BY-NC-SA）。家の中だけで使い、クラウドの LLM へ出さない。
  - TU Delft は基盤の入れ替えで URL が変わり、一部は消える。時期は 2026 年末〜2027 年 2 月と資料で揺れている。先に手元へ写す。
- Wikipedia（日本語のダンプは取得済み。式は英語版が多い）。

## 4. 守ること

- 基準値の数値は事実として持ち、出典を必ず付ける。利用条件の書かれていない資料（TEAM の PDF・DFG のページ）は、ファイル自体を再配布しない。数値・URL・取り方だけを持つ。
- 有料誌の原典（Ghia・de Vahl Davis・Armaly）は、二次情報の数表しか確かめていない。原典と突き合わせるまで「参考」にする。
- OSS の写しは `/data2tb/archives/sim-refs/` に置く。浅い clone で、版を固定する。
- 外へのリクエストに個人情報を入れない。

## 5. 段取り

| 段 | 中身 | 担い手 | 完了の条件 |
|---|---|---|---|
| S0 | Noesis の文書の型を決める: ベンチマーク（定義・基準値・許容誤差・出典・区分）と、参照の実装（repo・ファイル・区分）。分野の置き場（software の分野・新しい engineering の分野など）も決める | Opus | 型と置き場が ARCHITECTURE に書かれている |
| S1 | 3 分野の最初の 15 問をベンチマークの文書にする（原文で確かめた値だけ）。合否を判定する小さな道具（数表と出力を比べる）を作る | Sonnet → Opus が確認 | 15 問が Noesis にあり、判定の道具の試験が通る |
| S2 | 参照の実装の写しと索引（写してよい物を先に） | Sonnet | 写しと区分が Noesis から引ける |
| S3 | 理論: TU Delft OCW の写し（消える前に）・MIT OCW の工学・CFD Python・Wikipedia の式 | Sonnet | 家の中だけの区分で入っている |
| S4 | 開発の流れ: 開発の依頼の文を網に通し、近さ（絶対の点数）で関連する知識と検証の候補を Nexarch／OpenCode の依頼へ足す。**決まった言葉では発動しない・分野を固定しない**（2026-12-12 利用者） | Opus＋Sonnet | 物差し（40 問）で普通の依頼に誤って足さず、技術の依頼で出てほしい物が出る |
| S5 | 物差し: 実際の問い 30 個で、必要な理論・実装・検証が上位 10 件に引けた割合を測り、何を深く入れるかを決める | Opus | 評価が `~/ControlDeck-評価/` にある |

## 6. S0 の決定と S1 の結果（2026-12-12）

### S0 の決定

- **置き場**: Noesis の新しい分野 **engineering**（理論・ベンチマーク・作った結果）と、既存の **software**（参照の実装）。別の目録は作らない。
- **本は YAML**: ベンチマークの本は `backend/app/simbench/benchmarks/*.yaml`（1 問 1 ファイル）。形は `backend/app/simbench/catalog.py` の Pydantic が検査する。Noesis へ送るのは**後の段**（S1 では送らない）。
- **入口は判定シート**: 資料は intake 1 つ・判定シート 1 枚を通る決まりのまま。ライセンスが非営利に限る資料（CC BY-NC-SA など）は「家の中だけ」の区分にし、クラウドの LLM へ出さない。
- **状態は 2 つ**: `verified`（一次の出典、または解析解の導出で基準値を確かめ、許容に根拠がある。合否に使う）と `reference`（二次情報だけ、または許容の根拠が無い。参考で合否に使わない）。
- 利用条件の書かれていない資料（TEAM の PDF・DFG のページ）は同梱せず、数値・URL・取り方だけを持つ。

### S1 の結果

- 15 問（流体・電磁気・モータ制御 5 問ずつ）。verified は 9 問、reference は 6 問。
  - verified: ポアズイユ・Taylor–Green 2D・DFG 2D-1・DFG 2D-2・渦電流の円柱（解析解）・同軸線路・平行平板と誘電体球・PMSM の dq の式・SVPWM の上限・GEM の既定定数。
  - reference: 蓋駆動キャビティ（Ghia の転記は二次のみ）・TEAM 7（原本 PDF が画像で未照合・許容の根拠なし）・Mie（一次の出典なし）・Modelica の標準例（波形を未生成）・センサレスの誤差（公開の基準なし。測り方だけ）。
- 合否の判定 `backend/app/simbench/judge.py`: 量ごとの差・許容・合否と全体（pass / fail / reference）。数表は点ごとの差の max_abs か rms（問題が持つ）、センサレスは真の値 − 推定値の 最大・RMS・定常の偏差。reference は全体に入れない。
- CLI: `./deck.sh simbench list|show <id>|judge <id> <出力の JSON>`。試験: `backend/tests/test_simbench.py`。
- 次の段: S2（参照の実装）、Noesis への送り込み（engineering・software）。reference の 6 問は、原典との突き合わせか許容の根拠が揃ったら verified に上げる（`missing` に足りないものを書いてある）。

## 7. S2 の結果（2026-12-12）

### 作ったもの
- **Noesis**（feat/engineering-shard）: 分野 `engineering`（技術・公開・index_only）を BUILTIN に足した。文書の種類 `benchmark`・`code_ref` を DOC_KINDS に足した。`POST /atlas/mentions` の `shard` を books・engineering・software に広げた（概念の札の `books` の数・年代・定義には books の言及だけを使い、他の分野の言及は `mentions` に shard つきで出る）。Noesis の版上げは司令塔。
- **ControlDeck**: `./deck.sh simbench push` と `./deck.sh simrefs push`（`--dry-run`・`--no-link`・`--no-lookup`・`--repo`）。通信は hub_link.call の 1 本。写しの中のコードは読むだけで実行しない。

### 送る文書の形
- ベンチマーク: 分野 engineering・種類 benchmark・ident `simbench:<id>`。本文＝問題の定義・パラメータ・比べる量と基準値と許容（根拠つき）・（解析解の導出）・（足りないもの）・出典・利用条件・使い方。meta＝YAML をそのまま辞書にした `simbench`・`status`・`domain`・`concepts`（日英）・`cost`。
- 参照の実装の索引: 分野 software・種類 code_ref・ident `simref:<owner>/<repo>:<path>`（行の範囲があれば `#L開始-終了`）。本文＝見出し（題・repo・コミット・ファイル・ライセンスと区分・選んだ理由・概念の札）＋原文の抜粋（既定で 40000 字まで。ノートブックは説明とコードのセルだけ）。meta＝repo・commit・path・lines・license・license_spdx・**copy_class**・**read_only**・domain・why・concepts。read_only の文書は本文の先頭と abstract の先頭に「読んで学ぶだけ。アプリへ写さない（GPL の義務が生じる）」。
- 判定シート: 種類 public_source（公開・AI 利用可・Noesis へ可）を通す。policy の decision に copy_class・ライセンスも入れる。シートの答えが違えば 1 件も送らない。

### 選んだ箇所（`backend/app/simbench/refs.yaml`・手で持つ表）
- 17 repo・101 箇所（repo ごと 4〜8）。流体 29（CFD Python 6・PhiFlow 4・lettuce 8・PyFR 5・OpenFOAM 6）・電磁気 33・モータ制御 39。copyable 12 repo（75 箇所）・read_only 5 repo（26 箇所。VESC・OpenFOAM・Elmer・Meep・openEMS）。
- 例: VESC の観測器・PLL・SVM・弱め界磁・HFI（foc_math.c・mcpwm_foc.c の行の範囲）／SimpleFOC の loopFOC・setPhaseVoltage・電流制御の自動設計／gym-electric-motor の PMSM／NGSolve の TEAM 7・13・23・24／MFEM の ex3（curl-curl）・tesla／scikit-fem の ex33（Nédélec）・ex46（導波管）／CFD Python の Step 4・10・11・12／lettuce の BGK・TRT・D2Q9・Taylor–Green／OpenFOAM の icoFoam。

### 概念へのつなぎ方
- 概念の札は**日英の組**（YAML の `concepts.ja[i]` と `concepts.en[i]` が同じ概念。長さが違えば形の検査・送る前の検査で止まる）。1 つの組が 1 行の言及になる: 名前＝ja（日英が同じ綴りなら別名なし）・`aliases`＝[en]。先頭のチャンク（chunk_ord 0・札が載っている）に、role=mention・basis=tag・confidence 0.8・review_status=pending・引用なしで結ぶ。
- Noesis（`POST /atlas/mentions` の `aliases`・20 まで）: 名前で既存の概念が見つからなければ別名でも探し（正規化キー・寄せた記録・別名の表の完全一致）、見つかった・作った概念へ無い別名を EntityAlias に足す。日と英が 1 つの概念にそろい、「センサレス制御」と「sensorless control」が割れない。aliases の無い従来の言及は動きが変わらない。
- 名寄せ（辞書）: 組の ja・en の両方で `GET /atlas/concepts/lookup` を引き、辞書（Wikipedia 由来の concept_dict）に当たれば日の題 → 英の題 → 別名の順でその `entity_id` を付ける（aliases も渡すので、辞書の概念へ対訳が別名として足る）。自前の札は辞書の口（`/atlas/concepts/bulk`）へ入れない（出どころを混ぜない）。
- 実際の Noesis の入口へ 116 文書と言及を通した確認では、一意の名前 約 600 が概念 284（別名 273）にそろった。再送は全件更新で増えない。報告の `matched_title`・`matched_alias`・`unmatched` で辞書に当たった割合が分かる。
- 引用（quote）は付けないので、概念の札の「定義」には混ざらない。

### 次の段
- 本番の Noesis へ送る（司令塔）: Noesis を版上げして常駐へ入れた後、`./deck.sh simbench push`・`./deck.sh simrefs push`（先に `--dry-run`）。
- S3（理論）。S4（開発の流れが概念の網を引く）。

## 8. S4 の結果（2026-12-12）: 開発の文脈（汎用の部品）

利用者「シュミレーションというワード固定とかはやめてね」（2026-12-12）。S4 は「シミュレーションの技能」ではなく、**どんな開発の依頼にも付く汎用の部品**として作った。**決まった言葉・分野・正規表現で発動しない**。

- **部品**: `backend/app/knowledge/dev_context.py` の `build(task_text, *, consumer)`。依頼の文をそのまま既存の串刺し検索（`unified_search.search`・新しい検索の道なし。types は general/paper/book/research）へ通し、返った**点数（score.final）の近さだけ**で選ぶ。守り（秘密・案件・規格）は consumer・`federated.noesis_allowed`・会話の鍵に任せ、自前の判定を持たない。種類の見分けは文書の ident の形（`simbench:`・`simref:`）だけ。
- **選び方（2026-12-12 に直した・絶対の近さ）**: 最初は検索の点（`score.final`＝順位の逆数）の下限と相対で選んだが、本番の測定で不合格だった。順位から作る点は相対で、何を問われても 1 位が出る（React の依頼に ODrive の FOC が付く・DFG が出ない）。さらに Noesis の文書の行の順は分野（software→books→engineering）ごとで関連の順ではなく、依頼のような長い文は語の検索が全部の語を要求して 0〜数件になる。そこで:
  1. **候補**は同じ `unified_search.search` から取る（新しい検索の道は作らない）。`Params.noesis_kinds=("doc",)` で Noesis の文書の行を深く（`federated.fetch_doc_candidates`: 文全体＋語ごとの検索の和・分野ごとに上位 12・最大 150。`noesis_tools.doc_rows` を使うだけで、守りの判定は増やしていない＝公開・AI 利用可の行しか返らず、会話の鍵・consumer は unified_search がこれまでどおり判定する）。種類の絞り（general・paper・book・research）で engineering・software の文書は落ちていない（落ちていたのは順位の打ち切り）。
  2. 候補を**依頼の文との絶対の近さ**で測り直す: 既存の reranker（`rt.rerank_scores`。GPU の ruri。0〜1 に近い値を返す）と既存の埋め込み（`context.query_vector`・bge-m3 のコサイン。文書の題＋抜粋・覚える）。reranker が使えなければ何も足さない。
  3. しきい値（物差しで決めた。`RERANK_HIGH=0.004`・`RERANK_LOW=0.001`・`EMBED_MIN=0.74`）: reranker の点 ≥ 0.004、または reranker ≥ 0.001 かつ埋め込み ≥ 0.74。根拠: 普通の開発の依頼（React・CLI・DB・M5 など 20 件）の reranker の最大は 0.0030、埋め込みの最大は 0.73 で、0.004 はその上。「〜を作って」の言い方では近い文書でも reranker が 0.001〜0.003 に下がる（センサレス・弱め界磁・back-EMF）ので、埋め込みが近いものだけを足す第二の条件を付けた。弱め界磁の依頼の期待物は埋め込みが 0.742 とぎりぎりで、候補の組み合わせによって落ちる（1 件の取りこぼし）。
  4. 参照の実装 最大 3・概念や文書 最大 3・完了の条件 最大 2。
- **物差し**: `backend/tests/fixtures/dev_context_cases.json`（技術の依頼 20・普通の依頼 20。「シミュレーション」の語が無い依頼を含む）を `./deck.sh devctx eval [--show]` で測る（本番の検索を読むだけ・書き込みなし）。`./deck.sh devctx show "<依頼>"` で 1 件の出力を見る。しきい値を変えたら測り直してこの表を更新する。

  | | 直す前（点の順位） | 直した後 |
  |---|---|---|
  | 再現（技術の依頼で出てほしい物が出た） | 10/20（50%） | 19/20（95%） |
  | 精度（足した物のうち正しかった） | 40/51（78%） | 63/65（97%） |
  | 普通の依頼で何も足さなかった | 4/20（20%） | 19/20（95%）。誤りの 1 件は「ログを JSON で出す」に DFG の「結果を JSON にして」が当たった |
  | 平均の時間 | 1,283 ms | 833 ms（常駐の中。CLI の単発は reranker の読み込みで約 5 秒） |
- **完了の条件**: 目録 `simbench.catalog` で **verified** のベンチマークだけ。`./deck.sh simbench judge <id> <結果の JSON>` の使い方つき。**reference は「参考（合否に使わない）」として知識の欄にだけ**。
- **参照の実装**: 区分（`copy_class`）を写しの MANIFEST（`simbench/refs.py`）か文書の注記から読み、read_only（確認できないときも）は「読んで学ぶだけ・写さない」と明記する。
- **出力**: (a) 担い手に渡す文（「## 関連する知識（第二の脳）」「## 検証の候補（完了の条件）」・上限 2,500 字・出典の ident つき）、(b) 構造化した結果（選んだ文書・点数・かかった時間・状態 ok/empty/failed/timeout）。検索が失敗・遅い（全体 4 秒）ときは空で続ける。
- **組み込み**（設定 `dev_context`・既定は入。OpenCode の設定 `settings.json`・`PUT /feature/opencode/workflow`）: ① AI アシスタント→OpenCode（`chat_persist._run_chat_job`。直接・自動の引き渡しの両方）: 調べた結果の次・展開した圧縮ファイルの前に足す（順序は `_code_preface`）。② Nexarch の依頼書の下書き（`agent_mcp._with_dev_context`）: 完了の条件を acceptance の**後ろ**・関連する知識を background の後ろへ足す（既存の欄は消さない。下書きなので利用者がカードで直せる）。
- 担い手の固定の指示（developer.md など）は変えない。試験 `backend/tests/test_dev_context.py`（言い回しが違っても同じ結果・語で発動しないことを含む）。


### S4 の司令塔の確認（2026-12-12）
- 物差しに無い 7 問を本番で試した。
  - 普通の開発の依頼 3 問（CSV・M5 の画面・Rust の HTTP）は、何も足さなかった。
  - 「マイクロストリップ線路の特性インピーダンス」に同軸線路、「誘導電動機のベクトル制御」に PMSM の定数が、検証として近く出た。
- そこで、完了の条件の欄を「検証の候補」にした。依頼の対象と同じ問題なら合格を完了の条件にし、違う問題なら使わない理由を 1 行で書く。近さだけで押し付けない。
- Noesis への語ごとの同時の問い合わせは 4 本までにした（QNAP の読み書きを抑える）。

## 9. S3 の道具（2026-12-13）: 大学の公開講座を Noesis へ

### 何を・どの区分で
- 資料: `/data2tb/archives/tudelft-ocw/`（TU Delft OCW の写し。102 講座・PDF 1,653。読むだけ）。CC BY-NC-SA 4.0 が大半、一部 CC BY-SA。
- 区分: 判定シートの新しい規則 `c-noncommercial-open`・`u-noncommercial-open`（事実 `noncommercial_open`＝非営利に限って再利用できる公開資料）。決定は **区分 public・ai_use local_only・本文を保存・Noesis の公開の分野へ可・クラウドの LLM と書き出しは不可**。`Decision.public_local_only_for_noesis()` で読む（`public_for_noesis` は変えない）。根拠は 2026-12-12 利用者「家の中だけで使い、クラウドの LLM へ出さない」・2026-12-13「講座は推奨から順に全部入れて」。判定が違えば 1 件も送らない。
- 文書: 分野 `engineering`・種類 `lecture`（Noesis 側に種類を足す）。PDF 1 つ＝1 文書（ident `ocw:tudelft/<slug>/<ファイル名>`。使えない文字・長すぎる名前は詰め、元の名前の短い hash を足す）＋講座ごとの概要 1 文書（`…/_course`。講座のページの HTML の本文）。題は「講座名 — ファイルの題」。meta は source・course（slug・title・url）・file・item・license（ファイルごと）・programs・themes・levels・pages。人名（教員）は meta に入れない。
- 文字の取り出し: `docextract.extract(text_only=True)`（段組・読む順は既存。表・図の切り出しをしない分だけ速い）。チャンクはページの境界を優先（先頭に `[p.N]`）。文字の取れない PDF（空白を除き 200 字未満）は送らず数える（OCR はしない）。読めない PDF・PDF 以外（zip・xls など）・ライセンスが CC に読めないファイルも送らず数える。概念への言及は付けない（深い取り出しは物差しで測ってから）。

### MIT OCW（`--source mit`・2026-12-13 利用者「MIT OCW を入れて」）
- 資料: `/data2tb/archives/mit-ocw/`（`catalog.json` は 2,587 講座の目録・手元は `courses/<slug>/` の写し）。`meta.json`（slug・title・url・numbers・departments・topics・year・license・license_cc）と `site/`（公式サイトの写し）。**TU Delft と同じ判定シート・文字の取り出し・文書の形・送り方を通る**（別の道を作らない。`ocw_push.py` に `source` を足しただけ）。
- 文書: PDF の台帳は `site/resources/<名前>/data.json`（title・file・file_type・license の URL・parent_title）、実体は `site/static_resources/<hash>_<名前>.pdf`。ident は `ocw:mit/<slug>/<リソース名>.pdf`（詰め方は同じ）・題は「講座名（番号・年）— ファイルの題」・meta は source=mit-ocw・course（slug・title・url・numbers・departments・year）・topics・file・item・license・pages。人名（instructors）は入れない。概要 1 文書（`…/_course`）は `site/data.json` の course_description と `site/pages/**/data.json` の本文（下書き・Hugo の記法は除く）。
- 入れないもの: 動画・字幕・画像・zip（PDF 以外。PDF 以外として数える）・動画の書き起こしの PDF（題が `3play …`・末尾が transcript）・ライセンスが CC に読めない PDF（CC0・欠け。`no_license`）・`license_cc` が偽か講座のライセンスが CC に読めない講座（講座ごと `skipped`）・文字の取れない PDF（`no_text`）。同じ中身（sha1）の PDF は講座の中で 1 つ（`duplicates`）。
- 順番は学科: `ocw_order.yaml` の `mit_tiers`（第 1 段＝6・2・16・10・22、第 2 段＝18・8・3・1・12・20、その他＝第 3 段。複数の学科にまたがる講座は一番上の段）。段の中は年の新しい順（年なしは末尾）・同じ年は slug 順。
- 試験: `test_ocw_push.py` の `test_mit_*`（ident・題・meta・重複・送らない講座・順番・dry-run が通信しない）。

### どう流すか
- 順番の表 `backend/app/simbench/ocw_order.yaml`（第 1 段＝電気・制御・計測・信号・エネルギー、第 2 段＝流体・熱・数学・力学・物性）。第 3 段は写しにあって表に無い講座を slug の順に自動で並べる。
- `./deck.sh ocw plan [--source tudelft|mit] [--course slug]… [--from-tier 1|2|3] [--limit-courses N] [--jobs N]` は送らずに、段ごと・講座ごとの文書の数・文字なしの数・文字数を出す。
- `./deck.sh ocw push …（同じ指定）[--dry-run]` は講座ごとに文書を作って `POST /knowledge/documents` だけで送る（通信は `hub_link.call` の 1 本）。何度流しても同じ（時刻・乱数なし。Noesis が unchanged）。止まったら同じ命令を流し直す。本番へは司令塔が、先に `--dry-run`・少数の講座で確かめてから流す。

### 文字の取れない PDF を手元の VLM で読む（`--ocr`・2026-12-13）
- `ocw plan|push --ocr`（既定は切＝今までどおり数えて送らない）。文字なしの PDF のページを `pdf_ingest.render_page`（150dpi・大きすぎれば 110dpi）で画像にし、`pdf_ingest.vlm_ask`（手元の VLM だけ・行き先の保証は 1 か所）で文字（式は LaTeX・表は Markdown）に起こして本文にする。local_only の文書の図は手元の VLM へ渡してよい（2026-12-04）。
- 上限: `--ocr-max-pages`（既定 60・先頭から）・`--ocr-page-timeout`（既定 240 秒・超えたページは飛ばす）・`--ocr-max-docs N`（新しく VLM を使う PDF の数。覚えたページだけで足りる PDF は数えない）。VLM が使えず 3 ページ続けて答えが無ければ、その PDF は文字なしのまま数え、実行の間は読まない。
- 続きから: 読んだページは `data/ocw-ocr/<PDF の sha1>/p<n>.json` に覚える（本文は報告・ログに出さない）。ident は文字なしのときと同じ（後から OCR で入れ直しても同じ文書が更新される）。meta に `ocr: {"model", "pages"}`。
- GPU を使う（本番の LLM と取り合う）ので夜に `--ocr-max-docs` を付けて流す。試験: `test_ocw_push.py` の `test_ocr_*`。

### CPU だけで読む（`--ocr-device cpu`・2026-12-14）
- 根拠: 利用者「GPU は別の評価で使う。CPU だけなら使ってよい」。`ocw push --ocr --ocr-device cpu`（既定は gpu＝今のまま）。実装は `backend/app/simbench/ocr_cpu.py`。
- 方式: **PaddleOCR-VL 1.8**（公式 GGUF・0.9B・`PaddlePaddle/PaddleOCR-VL-1.8-GGUF` の版 160d75ae・約 1.5GB）を本番の llama-server で CPU だけ動かし、プロンプト `OCR:` で 1 ページずつ書き起こす。置き場は `data/models/ocr-cpu/paddle18/`（取得は手動・HF の公式・版固定）。ページの結果の model は `cpu:paddleocr-vl-1.8`（GPU の VLM の結果と区別）。
- GPU を使わない作り（cpu_llm の流儀）: GPU を隠す環境変数・`--device none`・`-ngl 0`・`--no-mmproj-offload`・nice 10・起動のログに GPU の印が出たら失敗。回の初めに起動し終わりに必ず止める。画像は 127.0.0.1 の子プロセスだけへ。
- 測った値（GPU の VLM の結果がある 30 ページ・12 スレッド・機械の負荷 16〜20 の中）: 語の F1 は PaddleOCR-VL 0.88・Gemma 4 E2B+mmproj 0.84・tesseract 0.47。1 ページは Paddle 平均 32 秒（中央 27・最大 126）・RAM 約 3.6GB、Gemma 平均 52 秒（最大 248・2500 トークンの繰り返しが出る）・RAM 約 5.7GB、tesseract 0.4 秒。全量の見積りは評価ファイル（~/ControlDeck-評価/2026-12-14-講座のCPU読み取り.md）。
- 試験: `test_ocw_push.py` の `test_cpu_ocr_*`。

### 入っている文書は読み直さない（2026-12-14・`--full` で全部読み直す）
- 既定: push・plan の始めに Noesis の `GET /knowledge/manifest/engineering`（500 件ずつ・`hub_link.call`・読むだけ）から、この出どころの ident の集合を作り、**入っている PDF・概要は文字の取り出しも作成も送りもしない**（報告・plan の「飛ばした数」＝`already`）。
- 方式の理由: 目録が返すのは `meta_fp`（meta 全体の hash）で、meta 本体も version も読めない。PDF の大きさ・更新時刻を meta に持たせても、文字の取り出しの前には新しい `meta_fp` を作れず突き合わせられない。よって ident の有無で決める（PDF 1 つ＝ident 1 つ）。PDF や道具の版（VERSION）が変わって入れ直すときは `--full`。
- `--ocr`: 文字ありで入っている PDF は飛ばし、文字なしで目録に無い ident だけが取り出し→ OCR へ進む（文字なしは毎回 0.4 秒の取り出しだけ要る）。
- `--full`: 目録を読まず、今までどおり全部取り出して送る（Noesis が unchanged にする）。

### 家の中の道だけで引く（consumer の決まり）
- Noesis の文書の候補は `noesis_tools.doc_visible(d, consumer)` が決める。**cloud（MCP の道具・クラウドのモデル。既定）** は今までどおり公開・AI 利用可だけ。**human（画面）・local（手元の LLM だけが読む道）** は、公開の分野の `ai_use=local_only`（この講座）も通す。prohibited と区分が public でないものは誰にも通さない。`documents.allowed_for` と同じ決まり。
- consumer は呼び出し側が決める（会話の鍵・モデルの行き先。串刺し検索の `Params.consumer`・`dev_context.build(consumer=…)`）。串刺し検索は Noesis へ consumer をそのまま渡し、遅れて届いた答えの使い回し（late）の鍵も consumer ごとに分ける（画面で引いた家の中だけの行をクラウドへ使い回さない）。画面では Noesis の local_only の行に守る印が出る。
- 道具の読み（`noesis_tools._read_doc`・MCP）は cloud の扱いのまま（local_only は読めない）。
- 試験: `test_ocw_push.py` の `test_local_only_docs_never_reach_cloud_facing_search_paths`・`test_local_only_lectures_reach_only_the_home_consumers`・`test_unified_search_passes_the_consumer_to_noesis_and_keys_the_late_cache_by_it`。
