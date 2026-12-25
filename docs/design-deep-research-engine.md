# AIアシスタント／ワークフローノード共有 Deep Research 強化設計

> 2026-12-25: 調べる流れ（計画・検索・評価・執筆・照合）は [`design-research-renewal.md`](design-research-renewal.md) の 1 本に置き換え、この文書が述べる
> 反復の流れ（`_count_coverage`・`_share_chars`・固定 6 章の書き方・照合の追加の検索）は消した。以下は当時の設計と実測の記録。
> GitHub の構造調査（§4）・モデル個別の CTX（§5）・情報源（§6）は、今も使っている。

## 1. 問題と目標

従来のDeep Searchは、LLMが検索語を3件生成し、Web検索結果の先頭8ページを一度だけ収集して、そのまま1回要約していた。
探索結果を評価して次の検索へ進む制御、学術ソース、GitHubコード解析、反証探索、引用品質検証がないため、実態は
「検索結果付き要約」であり、数件の資料を表示して終わる場合があった。

強化後は次を満たす調査エージェントとする。

- 調査目的を複数の検証可能な問いへ分解する
- 最低2ラウンド探索し、結果から不足・矛盾・追加検索語を再計画する
- Web、学術メタ検索、直接URL、GitHub公開コードを横断する
- 検索結果の一覧だけでなく本文、abstract、リポジトリ構造、主要ファイルを読む
- 根拠の量ではなく、問いのcoverage、source diversity、引用可能性で終了を判断する
- 長文レポートと、調査履歴・取得上限・未解決事項を保存する

## 2. 参考にする公開動作

OpenAIのDeep researchは、計画、複数段階の探索、途中の方針転換、ソースの分析、引用付き構造化レポートを
一連のagentic processとして説明している。また実行中のplan/activity/source表示と、長時間の非同期実行を提供する。
Claude Researchも、複数検索が前の結果を受けて次の調査対象を決め、異なる観点とopen questionを系統的に探索すると説明する。

- [OpenAI: Deep research in ChatGPT](https://help.openai.com/en/articles/10500283-deep-research-fa)
- [OpenAI API: Deep research guide](https://developers.openai.com/api/docs/guides/deep-research)
- [OpenAI: Research with ChatGPT](https://openai.com/academy/search-and-deep-research/)
- [Anthropic: Using Research on Claude](https://support.anthropic.com/en/articles/11088861-using-research-on-claude-ai)
- [SearXNG: Search API](https://docs.searxng.org/dev/search_api)
- [pypdf: Extract text from a PDF](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)

本実装は外部サービスの内部実装を複製せず、この公開されている設計特性をローカルLLMと公開検索で再構成する。

## 3. 調査ステートマシン

```text
PLAN
  ↓
SEARCH round N ─→ FETCH/FAN-OUT ─→ NORMALIZE/DEDUP ─→ ASSESS
  ↑                                                      │
  └──────── gaps / contradictions / next queries ────────┘
                                                         │ sufficient or limit
                                                         ↓
SELECT EVIDENCE → SYNTHESIZE → VERIFY CITATIONS → REVISE(if needed) → COMPLETE
```

### PLAN

LLMへJSON Schemaを指定し、目的、4〜8個のサブ質問、初期検索語、調査観点を生成する。
構造化出力を利用できないruntimeでは、元の質問、最新動向、比較、限界・反証を含む決定論的planへfallbackする。

### SEARCH / FETCH

- 各検索語をWeb検索し、ラウンドごとに最大3語は学術串刺し検索も行う。
- prompt中の直接URLは検索順位に関係なく候補へ入れる。
- Web結果はスニペットだけで終えず、公開ページ本文を取得する。
- 本文を読む順は、その周で新しく見つけた資料から、検索語ごとに 1 件ずつ順番に取る（先の検索語だけで取得の枠が埋まらないように）。
- URL、またはURLがない場合は正規化タイトルで重複排除する。
- 同じdomainだけで結果が埋まらないよう、最終根拠では通常domainを最大4件に制限する。
- private/loopback/link-local宛ては取得せず、検索結果を使ったSSRFを防ぐ。

### ASSESS

各ラウンド後に、サブ質問ごとの答えの状態（covered / partial / none）と根拠の番号、未解決の問い、矛盾、次の検索語をJSONで評価する。
充足率はモデルに採点させず、`_count_coverage` が数える（covered = 1・partial = 0.5。covered は別の組織（登録ドメイン）の根拠が 2 件以上、
partial は実在する番号が 1 件以上あるときだけ認める）。80% 以上で、根拠の無い問いが残っていなければ「十分」とする。2026-12-23 の実測では、
採点を任せた 4 本・13 周がすべて 0%・不十分で、止める判断が一度も効いていなかった。評価に見せる根拠は、ページの先頭でなく問いに
関連する塊にする。評価の呼び出しが失敗したときは、率を作らず「評価できない（資料の数で判断）」と出す。
最低2ラウンドかつ12件以上の根拠が揃うまでは、LLMが十分と判定しても終了しない。
終了条件は「十分」判定、ラウンド上限、探索枠の消化、または新規検索語がなくなった場合とする。「十分」の使い方は調べ方ごとに違う
（`research_budget.Budget.until`）: 広く浅くは「十分」では止めず、新しい資料が出なくなるまで続ける（検索が断られた・失敗した周は「出なくなった」と読まない）。一次資料を掘るは、一次資料が付いた問いだけを covered と数える。

## 4. GitHub構造調査

GitHubリポジトリURLをpromptまたは検索結果から検出した場合、公開REST APIを読み取り専用で使用する。

1. repository metadataからdefault branch、説明、主要言語、更新時刻を取得
2. recursive treeからディレクトリ/ファイル構造を取得
3. README、manifest、lock/config、主要entry point、テスト、CIを優先選択
4. 調査語とpathの一致度、ファイル種別、サイズで最大12ファイルを選択
5. raw contentを取得し、ファイルpath付きの独立した根拠として登録
6. PythonはAST、TypeScript/JavaScriptは保守的な構文抽出で、関数、クラス、主要変数、import/export、
   API route、観測できる呼び出しを静的索引化
7. manifest・主要実装・テスト・CI・静的索引を横断し、既存機能の組み合わせで実現できる統合機能、
   接続点、依存関係、制約、追加実装をレポートで評価
8. treeがtruncated、rate limit、取得失敗の場合はcoverage limitへ明記

GitHubのrecursive treeは最大100,000 entries / 7MBでtruncatedになり得る。公開リソースの未認証REST APIは
IP単位のrate limitがあるため、1リポジトリあたりmetadata/treeの2要求と、選択ファイルだけのraw取得に抑える。

- [GitHub: REST API endpoints for Git trees](https://docs.github.com/en/rest/git/trees)
- [GitHub: REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)

## 5. 有限資源とコンテキスト制御

既定値は次の通り。時間をかけても無制限探索にはしない。広く浅くだけは別の値（候補 240・資料 55・1 件 1,500 字・2 周・全体 10 分など）を
`research_budget.Flow` で持ち、書き方も別（`research_broad.write`）。理由と実測は `docs/design-research-shape.md` §8。

| 資源 | 上限 |
|---|---:|
| 探索ラウンド | 4（最低2） |
| 検索枠 | 48（探索37、検証11） |
| 発見候補 | 120 |
| ページ本文取得 | 32 |
| GitHub repository | 3 |
| GitHub主要ファイル | 12/repository |
| 最終根拠 | 36 |
| 1根拠の保存抜粋 | 6,000文字 |
| 最終LLM根拠context | 90,000文字 |
| レポート総出力 | 既定32,768 token（設定上限262,144） |

最終根拠は、本文を読めた資料を先に、検索語（観点）ごとに順番に選ぶ。LLM に渡す字数は 1 件ずつ決める（`_share_chars`）: まず全件に
枠の 6 割を等分した分（800〜1,500 字）を渡し、残りを先の資料から全文（6,000 字まで）になるまで使う。短くする資料は、先頭からでなく
問いに関連する塊を残す。長い順に 6,000 字ずつ詰めると、36 件を選んでも 17 件しか LLM に届かなかった（2026-12-23 実測。
直した後の同じ問いの 1 本では、36 件すべてが届き、引用は 17 件から 27 件になった）。選んだ件数・届いた件数・全文で届いた件数は `citation_metrics.evidence` に残す。

最終根拠は既存の会話内文献レジストリへ登録し、後続ターンでは`[R1]`等で必要な文献だけを再展開する。

### モデル個別Deep Research CTX

Deep Researchだから一律256Kへ変更する共通policyは持たない。Model画面の各モデル個別設定だけに専用CTXを置く。

- Ollama: `deep_research_num_ctx`（未設定時は同じモデルの通常`num_ctx`）
- llama.cpp: `deep_research_ctx_size`（0/未設定時は同じinstanceの通常`ctx_size`）
- runtime共通policy: 根拠文字数`evidence_context_chars`とHTTP待機上限`timeout_seconds`だけを保持
  （レポート総出力`max_report_tokens`は、章ごとの枠で書く今の流れでは効き目が無いため2026-12-25に外した）

Ollamaはrequest単位の`num_ctx`を使い、通常値と異なる場合は完了後に実行前のロード状態と通常optionsへ戻す。
管理中llama.cppはserver起動時にCTXが固定されるため、値が異なる場合だけ開始前に専用CTXで再ロードし、
成功・失敗・キャンセルのいずれでも`finally`で通常`ctx_size`と実行前の稼働状態へ復元する。同値なら再ロードしない。
外部OpenAI互換endpointはrequest単位変更を保証できないため変更せず、理由をmetadataへ記録する。

## 6. Source portfolio

planは問いごとに`web / academic / github / patent / market / direct`を選ぶ。

- academic: OpenAlex、Crossref、arXiv、Europe PMC、DOAJを並列検索し（DBLPはロボット確認の応答しか返らないため2026-12-25にやめた）、titleで重複排除
- patent: PatentsViewを検索し、発明のabstract、出願/公開情報、assigneeを一次根拠化。APIキーは既存の暗号化
  Workflow Secret `PATENTSVIEW_API_KEY`を利用し、値をログやmessage metaへ出さない
- market: SEC EDGARの企業開示を一次情報として検索
- direct: prompt内URLを検索順位に関係なく本文取得。HTML/textに加え、20MiB以下・最大80ページのPDFを抽出
- github: repository metadata/tree/主要ファイル/静的symbol索引

各sourceの失敗は握り潰さずcoverage limitへ型名と対象を保存する。別sourceの成功があれば調査自体は継続する。

## 7. レポート品質

最終promptは、エグゼクティブサマリー、調査範囲、サブ質問別分析、コード/構造分析、矛盾、限界、結論を要求する。
コード対象では関数・変数の役割、データフロー、外部依存、API境界、テスト済み範囲、機能間統合の実現可能性を
根拠path付きで評価する。静的解析結果とLLMによる推論を区別し、動的dispatch等の未確認事項は断定しない。
根拠にない推測は禁止し、事実主張には一時引用番号を必須とする。保存前に会話内文献IDへ変換する。

生成後に次を決定論的に検証する。

- 存在しない引用番号がない
- 根拠を伴う段落の割合（citation coverage）
- 引用された異なる資料数
- レポート文字数

coverageが55%未満、または主要根拠数に対して引用source diversityが不足する場合は、同じ根拠だけを使って1回修正する。
検証値はmessage metaへ保存し、UIとテストから評価可能にする。

最終レポートは単発8,192 token生成に依存せず、固定6章を独立生成する。各章末尾の完結markerが無い場合は
その章の続きだけを最大8回生成し、末尾重複を除去して結合する。総token予算は章へ均等配分し、前半章だけで
使い切らない。完結章数と未完結の可能性がある章名をmetadata/UIへ出し、短い改稿結果で長い草稿を置換しない。

調査の LLM 呼び出しは、JSON だけでなく本文を書かせるときも思考を切る（2026-12-23）。思考が章の出力の枠を使い切ると、本文が
0 字の章ができるため。モデルごとに選んだ思考の深さは使わない。切る引数（`chat_template_kwargs`）は、この PC・自分のゲートウェイ・登録した
ノード・LAN の私設アドレスにだけ送る（`thinking.template_arguments_ok`）。クラウドと登録の無い外部の URL は、知らない引数を 400 で断ることがあるため送らない。
切る引数を送れない相手と、強さだけを受ける会話の型（最短の思考を頼む）には、思考の分の枠（8,000 トークン。窓の 1/8 まで）を答えの枠とは
別に足す。足した後の値は、分かっている出力の上限で切り、上限が分からない外部の相手では 8,192 までにする。引数か枠を断られたら、
両方を外して 1 回だけやり直す（入力が文脈の長さを超えたとき・外した後の混雑や障害では、送り直さない）。返事の先頭の `<think>` の中身は除く。
本文・コード・JSON の文字列に出てくる印は説明として残す（始まりの印が欠けた思考は、`</think>` だけの行の直後に見出しが続くときだけ除く）。
章全体を ```` ```markdown ```` で囲んだ返事は、外側の囲みを外して使う。それでも本文（文字か数字のある地の文）が無い章は、枠を 3 倍にして 1 回だけ書き直す。
空のままなら「書けなかった章」として、報告の冒頭とその章の場所・`citation_metrics.missing_sections`・進捗（`synthesize_missing`）・
検証の blocker（`missing_sections`）に出し、検証の状態を passed にしない。全章が書けなければ調査を失敗にする。続きを書かせる呼び出しだけが失敗した章は、書けた所までを残し、
「途中で終わった章」として報告の冒頭と `citation_metrics.cut_sections` に出す。

検証の時間の予算（`verify_minutes`）は、根拠の無い主張のための追加の検索（翻訳・検索・本文の取得）と、その後の再照合にも効く。どちらも、
残りの時間か予算の 1/4 の大きい方を上限にする（検証の全体は、最長で予算の約 1.5 倍）。検索語と URL は 1 回だけ実行し、結果は同じものを求めた主張と、
同じ出典を引く主張で分け合う。元の出典の本文が取れたときは、番号を増やさず、その出典の本文の後ろへ足す（差し替えると、支持済みの主張の根拠が消えることがある）。各主張は
自分のために探した資料とだけ照合する。追加の検索が時間切れで終わらなかった件数は `stats.followup.not_searched`・進捗（`verify_research`）・
警告（`followup_time_limit`）に出す。追加の検索か再照合が時間切れの数値は、根拠が無いとは決めず、本文に残して「未照合の数値」に数える。時間切れの主張は元の引用先での判定を残し、「追加で見つけた資料とは未照合」と
検証の結果・`stats.recheck`・進捗（`verify_rechecked`）・警告（`recheck_not_checked`）に出す。

資料から渡す部分（`candidate_passages`）は、問いとの一致の高い文から枠まで入れ、最後に文書の順へ並べる。比の検査は逆数も一致とみなす。1 文に倍率が 2 つ以上あるか、
倍率の主語が 2 値の量と違うときは、読み違えかもしれないので blocker でなく警告にする。

計画の LLM が失敗して固定の検索語に落ちたときは、理由を `plan_fallback`・進捗（`plan_fallback`）・調査の制約・報告の冒頭に残す。計画の確認で止まったときは、確認待ちの記録に持たせて再開の後へ引き継ぐ。
出力の形（JSON Schema）は `runtime_provider.normalize_response_format` が、strict の要求を断るランタイムのある語（`uniqueItems` など、
文法で守れない語）を外して送る。外した制約が要るときは受け取る側のコードで確かめる。

## 8. 進捗・中断・永続化

既存のserver jobを維持し、WebSocket切断後も調査を続行する。plan、各round、検索、本文取得、coverage評価、
GitHub解析、統合、引用検証をprogress eventとして表示・checkpointする。ジョブキャンセル時は現在のprovider生成を停止し、
取得済み部分と状態をDBへ残す。

## 9. 評価

- unit: 2ラウンド以上、次検索語へのpivot、重複排除、上限、引用検証、fallback
- integration: assistant jobのprogress/sources/meta、会話内文献ID変換、履歴復元
- GitHub fixture: metadata/tree/raw取得からmanifest・source・test・CIが選択されること
- live: 実LLM + Web/学術検索で、従来の8件/1回要約を超えて探索し、長文引用レポートを保存すること
- UI: 320pxとPC幅でround進捗、資料数、完了後の文献カードにoverflowがないこと

### 9.1 実機評価結果（2026-07-17）

Ollama Qwen3.6-27B Q5_K_Mのモデル個別設定を`deep_research_num_ctx=262144`として、公開GitHub repositoryを含むコード評価を実行した。
4ラウンド、検索24回、発見81件、GitHub 1 repository、最終23件を使い、1,206.7秒で5,860文字の
レポートを生成した。引用101箇所、引用資料12件、不正引用0、引用段落率100%だった。

初回評価では最終長文生成が従来の固定300秒HTTP timeoutへ到達した。Deep Research専用timeoutを1,800秒へ
伝播するよう修正し、同じ規模の再評価を完了できた。公開repositoryのdefault branchが作業treeより古かったため、
モデルが現行AI実装を未実装と判定する差異も観測した。GitHub調査は公開取得時点の根拠であり、ローカル未公開差分を
推測で補わない。

## 10. 共有ノード化とローカル資料（2026-07-19）

旧`research.deep`は、AIアシスタントとは別にサブ質問を生成し、短いsnippetを集めて1回要約する旧実装だった。
ノードの存在だけで高品質な反復調査と誤認し得るため、この実装は廃止し、アシスタントの`run_deep_research`、
LLM runtime provider、Deep Research専用CTX、SearXNG、本文/PDF取得、GitHub adapterをそのまま共有する。

> **2026-12-25**: 検索深度の4段はやめ、深さ（しっかり・とことん）と形（自動・表・つながりの図）の表（`research_budget.TABLE`）が、round・検索回数・資料の数・時間を決める。ノードの保存済みの`depth`は読み替える（exhaustiveはとことん、ほかはしっかり）。個別上書きの扱いは以下のまま。詳しくは`design-research-renewal.md`。

検索深度はquick（2 round/8 search）、standard（3/24）、deep（4/48）、exhaustive（最大6/72）を用意し、
ノードではround、検索呼出し、根拠context、report tokenを有限範囲で個別上書きできる。アシスタントも同じ深度と
source portfolioを設定画面で選択する。通常はstandardで入力・出力を確認してからdeep/exhaustiveへ上げる。

検索枠は下見・探索・検証を合算し、個別指定の上限は72回。探索では検索先ごとに1回、検証の追加検索ではWebと学術を組み合わせた1つの検索語を1回と数える。HTTPリクエスト総数とは異なる。
詳細では下見1回と4周分のWeb・学術（各周6＋3回）を確保し、従来の検証枠11回を保つ。徹底では探索56回、検証16回。検証を無効にした場合は全枠を探索に使える。数値の再検証には探索の余りも使える。自動調整が有効な場合は簡単な問いや概説で上限を下げる。

source portfolioへ`rag`と`local_code`を追加する。アシスタントの添付PDF・文書は会話別RAG collectionへ登録済みのため、
再アップロードせずDeep Researchの各roundから検索できる。ローカルprojectは`files.allowed_roots`を正とし、
`Path.resolve()`後に許可root外、symlink、秘密ファイル、依存物/build directoryを拒否する。最大5,000 entriesから
manifest/source/test/CIを優先して最大12ファイルだけ読み、コードは一切実行しない。取得したpath、静的symbol、API route、
観測可能な呼出しを、公開GitHubとは別の`Local code`根拠として記録する。

OpenAIの公開Deep Research guideが示すWeb/file/vector/MCP系の根拠探索、長時間background実行、tool trajectory、inline citation、
tool call上限と同様に、ControlDeckではserver job、source portfolio、progress event、有限budget、引用検証へ対応付ける。
外部仕様をコピーせず、ローカルLLM・SearXNG・RAG・許可rootコードというControlDeckの運用境界に合わせて実装する。

## 2026-12-18 論文の本文の場所の取り方（一次資料への到達・第 1 弾）

根拠: `~/ControlDeck-評価/2026-12-18-調査の一次資料到達と5段階.md`。本文を取れない主因は、本文 URL が無いこと・本文を取る枠が 1 周 3 件だけなこと・Unpaywall が架空の連絡先で常に 422 だったこと。

- 場所は連絡先なしで引ける OpenAlex の情報を使う。順は ①OA の PDF（出版社・リポジトリ）②arXiv の版（locations の arXiv・DOI `10.48550/arXiv.`）③OA の HTML（`oa_url`・landing page）。OA でない場所は入れない。検索結果の論文は `meta.oa_urls` に持ち、DOI しか無い論文は `external_search.oa_lookup` が OpenAlex を 1 回引く。
- Unpaywall は利用者が連絡先（エキスパートの設定・既定は空）を入れたときだけ。空なら呼ばず、OpenAlex の `mailto` も付けない。架空の連絡先は送らず、保存もできない。
- 取りに行く件数は深さの表（しっかり 1 周 3 件・とことん 6 件。設定 `dr_oa_fetch` は 2026-12-25 にやめた）。要旨で関連を絞った順の上位だけ本文を取る順は変えない。1 件につき最大 3 つの場所を試し、出版元の壁は回避しない。
- 検索元の失敗は黙らず診断（取得上の制限）に残す。dblp は Anubis のロボット確認を返すため使えず（回避しない）、2026-12-25 に情報源から外した。OpenAlex の 429 は 1 回だけやり直す。
