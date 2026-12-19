# 機械ごとの役割と部品の管理（司令塔の画面から）

2026-12-05 利用者「Mac で全部やるのも考えられるが、推論 PC のアプリを別 PC のリソースを使ってやるとかあるかも」「機械ごとの（部品を）Mac から管理できるようにして。
例えば reranker などはニュースの分析などに必要なので入れておこうとか、それは Mac で統括するから不要などの判断をしたい」。

設計だけ（コードは変えない）。前提の調査: `~/ControlDeck-評価/2026-12-05-API サーバ化の点検.md`（以下「点検」）、`docs/design-server-mode.md`、
`node-agent/README.md`、`~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md`。ルートマップ（`docs/ROUTE-MAP.md`・`backend/app/route_map.py`）と
機能マップ（`docs/FEATURE-MAP.md`）を先に読んだ上で、**新しい登録簿・新しい画面系統は作らず、既存のノードの登録簿と機能の仕組みを広げる**形にした（5 節）。

並行して別の担い手が作っている 3 件（本設計はこれらと合う形）:
(1) 本番のメモリの伸びの切り分け、(2) ゲートウェイに embeddings と rerank の口、(3) ノードの状態の口（GPU・VRAM・空き）と probe の整合。
該当箇所には「並行(1)(2)(3)」と書く。

## 0. 要点
- **どの機械も同じアプリ**。機械ごとに「役割」（部品の束の既定）を選び、さらに部品ごとに **常駐 / 要るときだけ / 入れない** を調整する。
- 司令塔は 2 つを持つ。**①機械ごとの部品の構成（プロファイル）** と **②機能ごとの割り当て**（機能 → 使う機械の第 1・第 2 候補）。
  ①は「その機械に何を置くか」、②は「その機能をどの機械の部品に頼むか」。reranker を推論 PC に常駐させるか（①）、ニュースの分析はそれを使うか Mac のを使うか（②）は別の判断。
- 依存を満たさない選び方は **画面で止めて理由を出す**。判定は 1 つの関数（`machine_plan.check`）で、画面と適用の両方が同じものを読む。
- 反映は **司令塔 → 機械の鍵つき口**（Tailscale か TLS の中・監査つき）。機械は受けた構成で起動の形を変える。部品の入・切の多くは再起動不要、
  ルーター・常駐ループの組み替えは再起動（機械が自分の暇なときに行う）。
- **司令塔に届かないとき、機械は最後に適用した構成のまま動く**。勝手に増やさず、止めもしない。
- 守る資料の決まり（trust=home_lan の登録ノードだけ手元）は**そのまま**。割り当てで第 2 候補にクラウドや external は選べない。判定シートが決めた区分を後段が読む形も変えない。

## 1. 部品（サービス）の一覧

ここでの「部品」は、機械の上で動き得る **常駐の処理か、呼ばれて起きる処理**。ソフトとして導入する「機能（オプション）」
（`features/registry.py`）とは別の層（導入＝ディスクに置く／部品＝動かす。5 節）。

### 1.1 凡例・数字の出どころ
- 「実測」は点検・各評価・memory にある値。**「見積り」は資料からの推定で、実測が要る**。
- メモリは RSS（RAM）か VRAM を区別して書く。VRAM の見積りは RAM の必要量ではない（CPU 実行のとき別に測る）。
- 「同じ機械に要るか」: **同機** = その機械の中でしか成立しない／**どこでも可** = ネットワーク越しでよい（鍵・暗号化の上で）／**守る資料** = 手元（home_lan＋鍵＋暗号化）の機械に限る。

### 1.2 一覧
| # | 部品（id） | 役目 | 依存 | 置き場所の制約 | メモリ・VRAM | 常駐の CPU | 根拠 |
|---|---|---|---|---|---|---|---|
| P1 | `core`（本体: 認証・設定・監査・ノード登録・ゲートウェイ） | 全機械で動く骨格 | なし | 全機械 | RSS 約 241 MB（常駐ゼロの下限）〜 404 MB（本番の再起動直後） | 低 | 点検の実測 |
| P2 | `llm-runtime`（チャットの LLM。llama.cpp・Strata・Maya・Radiance・Sly・Ollama） | チャットの生成・載せ替え・同時実行 | core・GPU（`resources/broker`） | GPU を持つ機械（Linux x86）。Mac は MLX/llama.cpp Metal の別ノードで代替（未対応・点検 §5） | VRAM はモデル次第（各評価の memory 参照）。RAM は小さい | 低（待機）・生成中は GPU | 点検・既存の評価 |
| P3 | `embedding`（bge-m3。llama-server） | 知識検索・ニュースの分析・RAG の埋め込み | core。**知識 DB の索引と同じモデル・次元** | どこでも可（並行(2)で口ができるまでは同機の 127.0.0.1 直） | RSS 1.87 GB（実測） | 低 | 点検 |
| P4 | `reranker`（ruri-v3-310m・ONNX・MIGraphX fp16） | 検索結果の並べ替え | core・GPU（なければ CPU の控え） | どこでも可（並行(2)） | GPU: VRAM 1.27 GB・ファイル 0.63 GB（実測）／CPU の控え xsmall 0.15 GB・0.7〜1.2 秒、ruri int8 は 8〜12 秒 | 低 | memory `reranker-gpu-ruri-fp16` |
| P5 | `asr`（Haas-ja 既定 sherpa-onnx CPU・英語は Parakeet TDT v2 int8・VAD） | 音声入力 | core | 守る資料の音声は手元の機械だけ。どこでも可（口は今 無い＝音声は画面側 API） | Parakeet RSS 1.5 GB（実測）。日本語 ASR・VAD は未測定（見積り: 0.3〜1 GB） | 呼ばれたとき | memory `asr-filter-and-english-eval` |
| P6 | `tts`（Supertonic 3） | 読み上げ | core | どこでも可 | 未測定（要実測）。合成は速い・前後 0.4 秒の無音あり | 呼ばれたとき | memory `supertonic-silence-padding` |
| P7 | `vlm`（手元の vision。図表・文書の読み取り） | 取り込みの図表読み・目ボタン | core・GPU。local_only 文書は手元だけ（規格は不可） | 守る資料は手元の機械だけ | VRAM はモデル次第（未測定） | 呼ばれたとき | memory `local-vlm-for-local-only-docs` |
| P8 | `mediaforge`（画像・3D・動画） | 画像生成など | core・GPU（貸し出し broker） | GPU のある機械。**音楽と同時は不可**（順番待ち） | RSS 88 MB（常駐）＋生成時 GPU。画像生成は cpu_offload が既定 | 低 | 点検・memory |
| P9 | `sonicforge`（音楽・効果音） | 音楽・SE の生成 | core・GPU | 同上 | RSS 82 MB＋生成時 GPU | 低 | 同上 |
| P10 | `cli-box`（Codex・Claude Code・OpenCode の箱＋`sandbox_gateway`＋`egress_proxy`） | Nexarch の担い手の実行 | core・podman/systemd-run・作業場（worktree）・箱用のログイン | **同機**（今は箱・作業場・ログインが同じ機械に閉じる。点検 §9。別機械化は Executor 抽象が要る） | 待機はほぼ 0（要るときだけ起動）。1 つあたり `sandbox_gateway` 約 45 MB・`egress_proxy` 25 MB（実測）＋CLI 本体 0.2〜1 GB（見積り） | 要るときだけ | 点検 §9 |
| P11 | `news-ingest`（取得・ニュースの取り込み。`news_loop`） | 取得・下ごしらえ・外部への通信 | core・CPU LLM（news-cpu-llm）・（任意）web-extract | **司令塔**（外への取得は 1 か所で）。守る資料は載せない | RSS は P1 に含む＋web-extract 182 MB（実測） | 30 分ごと | 点検 |
| P12 | `news-analysis`（ニュースの分析） | 分析・横断・Noesis への送り | **embedding と reranker**（どの機械の物でも可）・要約の LLM | 計算は分散可。**入力は公開文献だけ**（守る資料を載せない）。Noesis へ送るのは司令塔 | 本体は P1 内。部品の分は P3・P4・P2 が持つ | 低 | route_map `news`・点検 |
| P13 | `noesis-sync`（Noesis との同期・hub_jobs） | QNAP が正本の複製・差分 | core・Noesis（QNAP） | 司令塔 | Noesis 647 MB（実測・別プロセス） | 低 | 点検 |
| P14 | `board-outbox`（掲示板の送り箱・つまずき・スキル台帳） | 開発の記録を Noesis へ | core | **司令塔だけ**が書く。**ペア済みのノードは、決まった種類の書き込み（状態の札 kind=machine）だけ、司令塔が代わりに書く形で参加する**（2026-12-19 改め。ノードは板の鍵を持たない。`models_mgmt/node_board.py`） | 小（P1 内） | 低 | 点検 §3・本書「推論ノードの代理」 |
| P15 | `knowledge-db`（知識 DB・会話・文書） | 正本のデータ | core・embedding（検索時） | **司令塔だけ**（正本は 1 か所） | DB 71 MB・knowledge 1.3 GB はディスク（点検） | 低 | 点検 |
| P16 | `workflows`（ワークフロー・Project Lab・scheduler） | 実行の台本・定期処理 | core・使う部品 | 司令塔 | P1 の増分 約 +80 MB（ルーターの import） | 低 | 点検 §2 |
| P17 | `nexarch`（チーム管理・commander・OpenCode 画面） | AI チームの管理 | core・P10（担い手の箱）・board | 司令塔 | P1 の増分に含む | 低 | 点検 |
| P18 | `ui`（画面の配信 `frontend/dist`） | ブラウザ・iPhone | core | 司令塔（他の機械は API だけでよい） | ほぼ 0（ファイル配信） | 0 | 点検 §2 |
| P19 | `fan-control`（AMD ファン） | 温度・ファン | sysfs・helper（特権） | **同機**・GPU のある Linux のみ（Mac は無関係） | 小 | 低 | design-amd-smart-fan |
| P20 | `auto-update`（本体・機能の自動更新） | 版を上げる | core | 機械ごと。**司令塔が管理する機械では司令塔が版を指示し、自走の更新は止める**（3.4） | 小 | 低 | 点検 |
| P21 | `os-server-mode`（デスクトップ停止・常駐の整理・MALLOC） | OS の RAM を空ける | helper（特権）・Linux | **同機**・推論 PC 向け（Mac は使わない） | 数百 MB を空ける | 0 | design-server-mode |
| P22 | `node-agent`（別のリポジトリ ControlDeckNode・ゲーム用 PC 向けの代理） | ゲーム中・配信中（SteamShine）の中断・llama-swap・遠隔の操作（電源・更新・戻し・ログ・診断・モデル）・自己回復（watchdog・ループで lkg へ戻す） | なし（標準ライブラリだけ） | SteamOS のゲーム用 PC（代理を入れた Linux ならどれでも） | 芯 VmRSS 約 25 MB（うち専有 RssAnon 約 12.5 MB・2026-12-19 実測）。操作は必要時起動の別プロセス | 低 | ControlDeckNode の README・CONTRACT.md |
| P23 | `power`（WoL の送信・サスペンド・電源を切る・再起動） | 起こす・眠らせる | 同一 LAN の中継（WoL）・代理の `/control/power`（利用者の権限の systemctl。helper も sudo も使わない） | WoL は**司令塔側**・電源は**対象機械側の代理**（2026-12-19 実装。使われていないときの自動の眠りは can_suspend・既定は切） | 小 | 0 | 点検 §4（2026-12-19 に代理で実装。実機は未確認装） |

### 1.3 依存の読み方（機能が使う能力）
部品を直接選ぶのでなく、機能は「**能力**」を要求する。能力 → 部品:
`chat`→P2、`embed`→P3、`rerank`→P4、`asr`→P5、`tts`→P6、`vision`→P7、`image`→P8、`music`→P9、`cli-box`→P10。
これにより「どの機械の物でもよい能力」と「同じ機械に要る能力」を分けて検査できる（2.4）。

| 能力 | 別の機械の物でよいか | 条件 |
|---|---|---|
| chat | 可 | 既存の node_router が振り分け済み（守る資料は手元のノードだけ） |
| embed | 可（並行(2)の口ができてから） | **索引を作ったモデル・次元と同じ**であること。違えば再索引が要るので画面で止める |
| rerank | 可（並行(2)） | モデルの違いは検索の質に響くので、評価の基準値（`docs/reranker-evaluation.md`）を満たす版に限る |
| asr / tts | 可（口は今無い。段 5 以降） | 守る資料の音声は手元の機械だけ |
| vision | 可（口は今無い） | local_only 文書は手元だけ。規格（prohibited）は不可 |
| image / music | 可（Add-on の口） | 同時実行の制約は機械ごと（P8・P9 は 1 台で同時不可） |
| cli-box | **不可（当面）** | 箱・作業場・ログインが同じ機械に閉じる（点検 §9）。Executor 抽象ができるまで「同機」固定 |
| fan-control / os-server-mode / power(sleep) | **同機のみ** | 機械の性質に付く部品。割り当ての対象にしない |

### 1.4 音声（ASR・TTS）を機械の部品として扱う

利用者の追加（2026-12-05「TTS・ASR なども」）。ゲートウェイには別の担い手が `audio/transcriptions`（ASR）・`audio/speech`（TTS）の口を足している。
**この口ができれば、ASR・TTS は chat と同じ道（node_router）で別の機械へ振り分けられる**。それまでは同機の直叩き
（`workflows/asr.py`・`speech/supertonic.py`・`speech/router.py`）。部品は P5（asr）・P6（tts）、加えて **P5v（音声の前処理: VAD・雑音除去）** を分けて持つ。

| 使い手（機能） | 経路（今） | 遅れの敏感さ | 守る資料に触れるか |
|---|---|---|---|
| AI アシスタントの音声入力・読み上げ（`chat/asr`・speech router） | 画面 → 同機の ASR・TTS | **高い**（話し終えてから返事が出るまでの体感。読み上げは途切れると聞こえに出る） | 秘密の会話は手元の機械だけ（confidential_scope） |
| 時計のコンパニオン（`companion/talk.py`: ASR → 会話 → TTS） | 機器 → 司令塔の `/companion` → 同機の ASR・LLM・TTS | **最も高い**（時計は **65 秒で切れる**。約 40 秒で終わらなければ「受け付けました」を返して裏で続ける〔`WAIT_SECONDS=40`〕。声は機器ごとに選べる） | 持ち主だけ・手元の LLM だけ（秘密の会話も可の決定。12/05） |
| Noesis の音声 | （音声の口は Noesis には今 無い。QNAP は音声をやめる決定〔QnapAssistant 統合〕） | 低い | 該当なし（将来、会議の文字起こし等を足すなら取り込みの非同期） |

**置き場所の考え方（遅れ優先）**
1. **ASR と TTS は、会話の LLM と「同じ機械か、同じ LAN で RTT が数十 ms の機械」に置く**。会話は ASR→LLM→TTS を直列に通るので、機械をまたぐ回数が増えるほど体感の遅れと 65 秒の枠の余裕が減る。
2. **時計の会話は、第 1 候補を「司令塔と同じ機械」（Mac）か「会話の LLM がある機械」にする**。ASR（CPU・RSS 0.3〜1.5 GB）と TTS（Supertonic・合成が速い）は CPU で足りるので、GPU を取り合う推論 PC より **常時起きている司令塔に置く方が眠り・ビジー・載せ替えの影響を受けない**（既定）。LLM が推論 PC なら、時計の 65 秒の枠は「LLM の生成」が大半を占めるので、ASR・TTS を司令塔に寄せるのは枠の余裕を減らさない。
3. **読み上げは「文ごとに鳴らすと前後 0.4 秒の無音が出て途切れる」**（実測 memory）。TTS は **文をまとめて合成し、再生側へ 1 本で渡す**形にし、TTS の機械が遠いと途切れが増えるので、**TTS は再生に近い機械（司令塔）を第 1 候補**にする。
4. **ASR の第 2 候補は、推論 PC の CPU（遅い・RSS 1.5 GB）でなく、遅延 EMA が低い別の機械**。node_router の遅延（`latency_stats.Stat`）を割り当ての検査の「遅れの警告」に使う（2.4 の `latency`）。
5. **眠る機械には置かない**: ゲーム用 PC（使えるときだけ）や WoL で眠る推論 PC を、時計・音声入力の第 1 候補にしない（起こすのに 120 秒かかり、65 秒の枠を超える）。割り当ての検査で block（`latency_sensitive_asleep`）。
6. 守る資料を含む音声（秘密の会話・守る資料を読んだ会話）は、どの機能でも **is_hand の機械だけ**。

遅れに敏感な物の一覧（検査 `latency` が見る属性 `latency: realtime|interactive|batch`）:
- `realtime`: 時計の会話（ASR・TTS）・音声入力・読み上げ → 眠る機械・busy になり得る機械・external を第 1 にできない（warn/block）。
- `interactive`: チャット・知識の検索（embed・rerank）→ 第 2 候補で救う。
- `batch`: ニュースの分析・索引づくり・翻訳・DeepResearch・評価・バックアップ → どの機械でもよい（眠りは起こして使う）。

### 1.5 追加の部品（機械に置き得る物の洗い出し）

利用者の追加（2026-12-05「他にもあれば」）。コードを確かめて **実在** と **将来**（ゲートウェイの口がまだ無い物・本体に無い物）に分ける。
資源の凡例: G=GPU/VRAM・C=CPU・R=RAM・D=ディスク・N=外への通信。守る資料: ○=触れる（手元の機械だけ）・×=触れない（公開のみ）・△=区分による（判定シートが決める）。
「自然な置き場」: 司=司令塔（Mac）・推=推論 PC・ゲ=ゲーム用 PC・Q=QNAP・RP=RunPod（公開の重みだけ・家の秘密は渡さない）。

**画像・文書・言語の処理（実在）**
| # | 部品 | 実在の根拠 | 資源 | 遅れ | 守る資料 | 自然な置き場 |
|---|---|---|---|---|---|---|
| P24 | `vlm-chat`（画像の理解・チャットへの画像添付） | `workflows/chat_attachments.py`・手元の vision | G・R | 高（対話） | △（local_only は手元のみ） | 推（G 要）・司の Metal は将来 |
| P25 | `doc-read`（PDF 解析・表・OCR。`knowledge/pdf_ingest.py`・`pdf_tables.py`・`docextract.py`・`pdfium_guard`） | 本体にある | C・R | 低（バッチ） | ○ | 同機（取り込み先の機械）。守る資料は手元のみ |
| P26 | `doc-vlm`（文書専用 VLM: PaddleOCR-VL・MinerU2.5。専用 venv／像に閉じる） | `news/catalog.json`・`pdf_tables.py` に参照。取得は許可済み（12/04） | G or C | 低 | ○（local_only 可・規格 prohibited は不可） | 推（専用 venv） |
| P27 | `translate`（翻訳。`news/translate.py`・`doc_translate.py`・queue） | 本体にある | C/G（LLM 経由） | 低 | △（公開は OpenRouter 無料可・規格と未公開特許はローカルだけ） | 推（または司の LLM）。守る資料は手元のみ |
| P28 | `extract`（要約・抽出・知識グラフの関係の抽出。Noesis のニュースの抽出・`knowledge/` の関係） | 本体にある | G（LLM）・C | 低 | △ | 推。公開は他機も可 |
| P29 | `deep-research`（多数の LLM 呼び出し・検索・取得。`workflows/deep_research.py`） | 本体にある | G（LLM）・N | 低（長い） | △（外部検索を含む。秘密の会話では外部を断つ） | 司（段取り）＋推（LLM）。LLM の呼び出しだけ別の機械へ |
| P30 | `web-search-fetch`（検索・取得・egress の守り。SearXNG・`web_collector`・`web-extract`・`web-robots`） | features にある | C・R・N | 低 | ×（外へ出す）。取得は守る資料を載せない | **司令塔 1 か所**（外への口を 1 つに）。web-extract 182 MB（実測） |
| P31 | `index-build`（知識の索引づくり＝埋め込みの一括。`knowledge/ingest.py`） | 本体にある | G or C・R | 低（バッチ） | △ | 推（P3 を使う）。**P3 と同じモデルを必ず使う**（embed_mismatch） |
| P32 | `speech-pre`（VAD〔Silero VAD v5〕・雑音除去〔GTCRN。英語で害なので既定 off〕） | `workflows/asr.py` | C（小） | 高 | ○ | ASR と同じ機械（P5 とセット） |
| P33 | `diarization`（話者の分離） | **無い**（`diariz` の実装は見当たらない） | — | — | — | **将来**（Noesis の音声が出てから） |

**メディアの生成**
| # | 部品 | 実在の根拠 | 資源 | 遅れ | 守る資料 | 置き場 |
|---|---|---|---|---|---|---|
| P8・P9（再掲） | `mediaforge`（画像・3D）・`sonicforge`（音楽・効果音） | Add-on | G・R | 低（生成の待ち） | ○ | 推（GPU 要）。同時に 1 つ（音楽と画像は不可） |
| P34 | `image-gen-openai`（画像生成の OpenAI 互換の口） | **無い**（口は Add-on 経由・ゲートウェイ外） | — | — | — | **将来** |
| P35 | `game-studio`（ゲームの Studio Add-on） | **本体に無い**（grep で実体が見つからない。Add-on の外） | — | — | — | **将来**（入るなら Add-on の residency と同じ扱い） |

**開発・運用（本体の機能）**
| # | 部品 | 実在の根拠 | 資源 | 遅れ | 守る資料 | 置き場 |
|---|---|---|---|---|---|---|
| P36 | `opencode-run`（OpenCode のチャットの実行。`integrations/opencode/chat_server.py`・箱） | あり | R（0.3〜0.6 GB 見積り）・C | 中 | ○（守る資料は箱に見せない） | 同機（箱・作業場）＝CLI の担い手と同じ |
| P37 | `nexarch-leader`（チームのリーダー・`commander/team_runner.py`） | あり | R | 中 | ○ | 司（管理）。実行は P10 の機械 |
| P38 | `gate`（関門＝試験の実行。`./deck.sh tests`・`tools/testharness`） | あり | C・R（重い。load 12 の実績） | 低（バッチ） | × | 推（CPU の余裕がある機械）。**1〜2 本ずつ** |
| P39 | `build`（npm・pio〔PlatformIO〕等のビルド。`maintenance/devices.py`・`integrations/opencode/usb.py`・Android SDK） | あり（pio は devices/usb の周辺） | C・R・D・N（初回のみ） | 低 | × | CLI の担い手と同じ機械 |
| P40 | `eval`（評価・DeepResearch の物差し。`models_mgmt/runpod_eval.py`・`tools/llm-route-eval`・`diagnostics`） | あり | G（LLM 呼び出し）・C | 低 | △（審判は手元の LLM。クラウドは守りで誤検知した例） | 推（審判の LLM が近い所） |
| P41 | `backup`（バックアップ。`knowledge/backup.py`・Noesis の世代のバックアップ） | あり | D・C | 低 | ○ | データのある機械（司令塔・QNAP）。**別の機械へ移すときは暗号化の中** |
| P42 | `metrics`（計測・負荷の記録・診断。`monitoring/`・`diagnostics/recorder`・`load.sqlite3`） | あり | C・D（小） | 低 | × | 機械ごと（同機）。司令塔へ要約を集める（3.3） |
| P43 | `runpod-manage`（RunPod の作成〜削除・保護。`models_mgmt/runpod*.py`） | あり | N | 低 | ×（公開の重みだけ） | **司令塔**（家から始める通信だけ）。Pod は「機械」として登録簿に入る（`provider`） |
| P44 | `companion-port`（時計のコンパニオンの口。`companion/*`） | あり | C・R（小）・LAN の Wi-Fi | **最も高い**（65 秒） | ○（持ち主だけ） | **司令塔**（機器の LAN から近い・常時起きている）。会話の ASR・TTS・LLM を第 1 に寄せる（1.4） |
| P45 | `launcher-dist`（ランチャーのアプリ配布。route_map にあり） | あり | D・N（LAN） | 低 | × | 司令塔 |

**機械でない所（置き場）**
- **QNAP（Noesis の正本）**: `noesis-sync`（P13）の相手。読み書き最小・LLM は機密に触れない。4B 程度の LLM を載せる計画（QnapAssistant）は将来。ControlDeck の部品としては管理せず、**Noesis の登録（ピア）に任せる**。この設計では「機械の一覧」に **QNAP を kind=peer の読み取り専用の行**（状態・版・同期の遅れ）で出すだけに留める。
- **RunPod**: 登録簿に Pod として出る機械（`provider` あり）。部品は llm-runtime（P2）だけ・公開の重みだけ・外部扱い。管理は P43（司令塔）。

### 1.6 能力の表の拡張
1.3 の能力に次を足す（`parts_catalog` の `capability`）:
`ocr`/`doc-read`→P25・P26、`translate`→P27、`extract`→P28、`research`→P29、`web`→P30、`index`→P31、`vad`→P32、`gate`→P38、`build`→P39、`eval`→P40、`backup`→P41。
別の機械の物でよいか: chat・embed・rerank・asr・tts・vision・translate・extract・index・eval は可（守る資料は手元のみ）。doc-read・doc-vlm は **取り込み先の機械の近く**（ファイルを送る量が大きい。守る資料は手元のみ）。web は司令塔の 1 か所に固定。build・gate は CLI の担い手と同機（作業場）。backup はデータのある機械。

## 2. 管理の形

### 2.1 3 つの層
```
役割（プリセット）  ──展開──▶  機械の部品の構成（プロファイル）  ──▶  各部品の状態 resident / on_demand / off
                                                    ▲
機能ごとの割り当て（能力 → 機械の順位表）────────── 検査（machine_plan.check）で整合を保つ
```
- **役割**は部品の束の既定値（画面で選ぶ・あとから部品ごとに上書き可）。機械は複数の役割を持てる（例: 推論 PC = LLM サーバ＋メディア＋CLI の担い手）。
- **プロファイル**が実際に効く構成。役割は「入力の既定」にすぎず、保存するのは部品ごとの状態。
- **割り当て**は機械をまたぐ。機能（画面上の名前）→ 能力 → 候補の順位表。

### 2.2 役割のプリセット
`resident`（常駐）/`on_demand`（要るときだけ）/`off`（入れない）。表中の `—` は off。

| 部品 | 司令塔 | LLM サーバ | CLI の担い手 | メディア | ニュースの加工 |
|---|---|---|---|---|---|
| core・auto-update(P1・P20) | 常駐 | 常駐 | 常駐 | 常駐 | 常駐 |
| ui(P18) | 常駐 | — | — | — | — |
| knowledge-db・workflows・nexarch(P15〜17) | 常駐 | — | — | — | — |
| board-outbox・noesis-sync・news-ingest(P11・13・14) | 常駐 | — | — | — | — |
| llm-runtime(P2) | 要るとき（Mac は別ノード） | 常駐 | — | — | — |
| embedding(P3)・reranker(P4) | 要るとき | 常駐 | — | — | 常駐（または割り当てで他機を指す） |
| asr・tts・vision(P5〜7) | 要るとき | 要るとき | — | — | — |
| mediaforge・sonicforge(P8・9) | — | — | — | 要るとき | — |
| cli-box(P10) | — | — | 要るとき | — | — |
| news-analysis(P12) | 常駐 | — | — | — | 常駐 |
| fan-control・os-server-mode(P19・21) | — | 常駐（GPU 機のみ） | 任意 | 任意 | 任意 |

「司令塔」の列は、Mac mini 単独で全部やる最小構成（利用者の案 A）の既定。推論 PC を足せば、LLM・埋め込み・reranker・メディアは推論 PC へ割り当てを移せる（案 B）。

### 2.3 機能ごとの割り当て
画面の単位は「機能」（利用者が分かる名前）。1 つの機能は 1 つ以上の能力を要求し、能力ごとに **第 1・第 2 候補**（機械）を選ぶ。
候補は `[machine_id, ...]` の順位表で、前から使い、使えなければ次（node_router の cooldown・busy を使う。なければ「失敗」であって、勝手にクラウドへ逃がさない）。

| 機能 | 要求する能力 | 既定の第 1 | 既定の第 2 |
|---|---|---|---|
| チャット | chat | 推論 PC | ゲーム用 PC |
| 知識の検索 | embed・rerank | 推論 PC | 司令塔 |
| ニュースの分析 | embed・rerank・chat（要約） | 推論 PC | 司令塔（CPU） |
| 音声入力・読み上げ | asr・tts | 司令塔 | 推論 PC |
| 画像・音の生成 | image・music | 推論 PC | なし |
| Nexarch の箱 | cli-box | 推論 PC | 司令塔 |
| 時計の会話（65 秒の枠） | asr・tts（＋chat） | **司令塔**（ASR・TTS）＋推論 PC（LLM） | 推論 PC |
| AI アシスタントの音声入力・読み上げ | asr・tts | 司令塔 | 推論 PC |
| 翻訳・要約・抽出 | translate・extract | 推論 PC | 司令塔（LLM を遠隔） |
| 文書の取り込み（図表の読み取り） | doc-read・doc-vlm・index | 推論 PC | なし（守る資料は手元のみ） |
| DeepResearch | research（chat・web） | 司令塔（段取り・web）＋推論 PC（LLM） | 推論 PC |

利用者の例「reranker はニュースの分析に要るので入れておく／Mac で統括するから不要」は次の 2 操作で表せる。
(a) 推論 PC の reranker を **常駐 / 入れない** に切り替える（①）。(b) 「ニュースの分析」の rerank の第 1 候補を 推論 PC → 司令塔 にする（②）。
(a) を「入れない」にしたのに (b) が推論 PC を指したままなら、検査で止める（2.4）。

### 2.4 検査（machine_plan.check）
入力は（全機械のプロファイル・割り当て・ノードの状態）。出力は `[{severity: block|warn, code, machine, part, message, fix}]`。**block があれば反映できない**。

| code | 条件 | 重さ | 画面に出す理由と直し方の例 |
|---|---|---|---|
| `dep_missing` | 割り当ての候補の機械に、その能力の部品が `off`、または機械に無い | block | 「推論 PC の reranker が入れない設定です。常駐にするか、第 1 候補を司令塔にしてください」 |
| `dep_same_machine` | 同機が要る部品（P10・P19・P21 など）を別の機械へ割り当てた | block | 「Nexarch の箱は、箱・作業場・ログインを持つ同じ機械でしか動きません」 |
| `embed_mismatch` | 候補の機械の embedding のモデル・次元が知識 DB の索引と違う | block | 「同じモデル（bge-m3 ・1024 次元）でなければ検索できません。または再索引が要ります」 |
| `not_hand` | 守る資料を扱う機能の候補が、手元でない機械（external・鍵なし・平文 HTTP） | block | 「この機械は手元の判定を満たしません（鍵・暗号化・明示の昇格）」 |
| `no_fallback` | 第 2 候補が無く、第 1 が down／眠り | warn | 「推論 PC が眠ると『ニュースの分析』が止まります」 |
| `capacity` | 同じ機械の常駐の合計メモリ・VRAM が、機械が申告した合計を超える見込み（実測・見積り値で足し算） | warn（見積りのとき）／block（実測で超過） | 「VRAM 27 + 1.3 + 14 = 42GB で 32GB を超える見込みです（見積りを含む）」 |
| `latency_sensitive_asleep` | 遅れに敏感（realtime）な能力の第 1 候補が、眠る・busy になり得る・external・遅延 EMA が枠を超える機械 | block（眠る・external）／warn（遅延） | 「時計の会話は 65 秒で切れます。ゲーム用 PC は眠るので第 1 にできません。司令塔の ASR・TTS を選んでください」 |
| `restart_required` | 反映に再起動が要る変更 | info | 「適用すると推論 PC が 1〜2 分再起動します。使用中の処理がない時間に行います」 |
| `would_stop_in_use` | 反映すると今動いている処理（ジョブ・ストリーム）が止まる | block（強制の確認で解除可） | 「推論 PC の mediaforge は生成中です」 |

「**守る資料**」の扱い:
- 守る資料をどの機能が扱うかは **判定シート（`knowledge/policy_sheet.py`）が決めた区分**（手元のみ・公開可など）。割り当て画面はそれを読むだけで、区分を決め直さない。
- 割り当ての候補になれる機械は、**区分ごとに計算で絞る**: 守る資料を扱う機能は `nodes.is_hand`（鍵・暗号化・利用者が明示して昇格した home_lan）を満たす機械だけ。画面でも選択肢に出さない。
- 実行時にも node_router が同じ判定を再度行い、守る資料は手元の機械が全部落ちていても**クラウドへ逃がさず 503**（今の挙動を変えない）。
- 公開文献だけ（ニュースの分析など）は external のノードも候補にできる（設計上の許可）。ただし利用者が「手元の機械だけ」を機能ごとに選べる。

## 3. 遠隔での適用

### 3.1 流れ
```
司令塔 画面                   司令塔 backend                         機械（同じアプリ）
  選ぶ ──▶ 検査（check）──▶ プロファイルを保存 (revision +1)
                              │  署名（Ed25519）＋ 本文ハッシュ
                              └─ PUT /llm/node/admin/profile ──────▶ 鍵・署名・revision を検査
                                  （Bearer: 機械の管理鍵・暗号化の中）      │ 保存（原子的・0600）
                                                                          ├ 再起動なしの変更 → その場で適用
                                                                          └ 再起動が要る変更 → 暇な時に自分で再起動
                              ◀── 結果 {applied_revision, pending_restart, per_part:[ok|failed]}
  状態を表示（適用済み／再起動待ち／失敗）
```
- **ポーリングでなく司令塔から送る**（家から始める通信。機械が司令塔へ通信を開く必要はない）。ただし機械が起きたとき・再接続時は、司令塔が probe で `applied_revision` の差を見つけ、差があれば再送する（冪等）。
- 構成は **宣言的**（目標の状態を送る）で、命令（「止めろ」）の列にしない。機械は目標との差だけを反映する。

### 3.2 口の形（並行(3)と合わせる）
- 読み取り: **`GET /api/v1/llm/node/status`**（並行(3)の作る口。GPU・VRAM・載っているモデル・枠・busy・版）に、次を**足す**: `role`・`profile_revision`・`applied_revision`・`pending_restart`・`parts[]`（`{id, mode, state: running|stopped|failed, rss_mb, vram_mb}`）。
  probe（nodes.py の `/health`・`/slots`）は同じ口の `busy`・`slots` へ寄せる（並行(3)の整合のとおり）。**この設計のために別の状態の口は作らない**。
- 書き込み: **`PUT /api/v1/llm/node/admin/profile`**（プロファイルの宣言）・`POST /llm/node/admin/parts/{id}/{start|stop|unload}`（臨時の操作）・`POST /llm/node/admin/restart`。ゲートウェイの `/llm/v1/` とは別の prefix で、**別の鍵（管理鍵）**にする（チャットの鍵＝ゲートウェイ鍵の漏れで機械の構成を書き換えられないように。点検 §4「鍵の種類の区別なし」の解消）。
- 鍵: 管理鍵は機械ごとに別（機械の上で `data/` に sha256 だけ保存・司令塔の `nodes.json` に暗号化保存。`nodes.api_key_of` と同じ仕組み）。作り直しは機械の画面か CLI。
- 取り込みの確認（pairing）: 機械で一度「司令塔に管理させる」を押すと 6 桁の組み付け番号（10 分・1 回・5 回誤りで 10 分停止。`companion` と同じ仕組み）を出し、司令塔が入力 → 管理鍵・司令塔の公開鍵の固定（pin）を交換する。以後、署名つき構成だけ受ける。

### 3.3 通信と安全
- **暗号化**: Tailscale か WireGuard の内側、または TLS（証明書の sha256 のピン。`nodes.py` に実装済みの `_PinnedStream`）。**平文の HTTP では管理口を受け付けない**（管理口は loopback と暗号化の中だけで listen・それ以外は拒否）。点検 §6 のとおり uvicorn は今は平文なので、段階では **Tailscale 前提**（段 7 の小で手順書）。TLS 終端は後続。
- **署名**: プロファイルは司令塔が Ed25519 で署名し、機械は pairing で固定した公開鍵で検査（node-agent の署名つき配布と同じ型）。Bearer 鍵だけに頼らず、**鍵が漏れても構成を偽造できない**。`revision` は単調増加で、古い構成（ロールバック攻撃）は拒否。
- **許す変更の範囲**: 機械は `parts_catalog` にある部品の状態だけ受ける。任意のコマンド・パスは受けない（helper の sudoers の考え方と同じ。`control-deck-hw-helper` は変えない）。
- **監査**: 両側で `audit` に残す（誰が・どの機械へ・どの revision・差分の部品・結果）。**鍵・本文は残さない**。司令塔側は機械ごとの履歴を画面に出す。機械側の出来事は probe で司令塔へ要約を返す（集約の口は今ない＝この設計で足す最小の項目）。
- **権限**: 画面の操作は `settings.manage` ＋ **再認証**（passkey か TOTP。スマホからの反映は確認の 1 段を足す）。

### 3.4 機械側の動き
1. **起動時**: `data/machine-profile.json`（最後に適用した構成）を読み、**そこにある部品だけ**を import・起動する。`server.role` 相当（点検の作業 1「サーバー専用の起動の形」）をこのプロファイルの派生にする（`main.py` のルーター・ループを `parts` で選ぶ。`CONTROL_DECK_ISOLATED`・`NO_MACHINE_TASKS`・`NEWS_AUTO` の粗い環境変数は、プロファイルから導く互換の別名にし、新しい独立のスイッチは作らない）。
2. **再起動が要らない**: 部品の `resident ↔ on_demand ↔ off` のうち、外部のプロセス・ランタイム（embedding・reranker・ASR・TTS・MediaForge・SonicForge・LLM のランタイム）の起動・停止・解放、`idle_unload` の値、機械の割り当ての変更。既存の Add-on の有効化・residency・broker の仕組みを呼ぶだけ。
3. **再起動が要る**: 本体の**ルーターと常駐ループの有無**（knowledge・nexarch・news・board を載せる／外す）、`ui` の配信、`os-server-mode` の入切（OS の再起動は要らないが gdm が止まる）。機械は `pending_restart` を立て、**使用中の処理（ジョブ・生成・ストリーム）がない時間**に自分で `systemctl --user restart`（または helper の既存の経路）する。司令塔が「今すぐ」を選ぶこともできる（`would_stop_in_use` の確認つき）。
4. **司令塔に届かないとき**（既定）:
   - **最後に適用した構成のまま動き続ける**。勝手に部品を増やさない・止めない・自己判断で構成を変えない。
   - 構成が無い初回（pairing 前）は、導入時に決めた最小の既定（役割のプリセットの「LLM サーバ」＝core＋llm-runtime＋ゲートウェイだけ。守る資料に触れる部品は入れない）。
   - 自走の `auto-update` は、**司令塔が管理する機械では止める**（版の照合を司令塔が行う。点検 4 節「更新: ×」の解消の続き。管理されていない単独の機械は今のまま）。
   - 司令塔が戻ったら probe が `applied_revision` の差を検出し、**差分だけを再送**（冪等）。
5. **失敗時**: 適用が一部失敗したら、成功した部品は残し、失敗した部品を `failed` で返す（全部巻き戻さない＝不安定になるため）。次の送信まで再試行しない。画面に理由を出す。

### 3.5 電源（既存の継ぎ足し）
起こす（WoL）は司令塔側が既に持つ（`node_wake.py`）。眠らせる（サスペンド）は点検の作業 5 のとおり対象の機械側に足す（部品 P23）。
プロファイルの `power` は `nodes.py` の `normalize_power` を**そのまま使い**（別の入れ物を作らない）、機械の上の部品の構成と並べて画面に出す。

## 4. 画面の案

見本（Pillow で作った構成図。値は例）:
- `machine-roles-mock-1-machines.png` … 機械の一覧と、選んだ機械の部品の表（デスクトップ）。
- `machine-roles-mock-2-assignments.png` … 機能ごとの割り当て。
- `machine-roles-mock-3-phone.png` … スマホ幅（縦 1 列・タブで切替）。

（画像はリポジトリに入れない。作業場の scratchpad に `machine-roles-mock-*.png` として保存済み。）

### 4.1 構成
設定 →「機械」（今の「推論ノード」の節 `InferenceNodesSettings.tsx` を、この画面の「機械」に統合する。新しいページは増やさない）。3 つのタブ:
1. **機械**: 機械のカード（名前・役割・状態〔稼働・眠り・起動中・busy・ダウン〕・電源〔起こす／眠らせる〕・RAM・VRAM・版・applied_revision の遅れ）。カードを選ぶと下に **部品の表**。
2. **割り当て**: 機能ごとの表（必要な能力・第 1・第 2 候補・守る資料の区分・検査の結果の印）。
3. **履歴**: 適用の監査（いつ・誰が・どの機械へ・差分・結果）。エキスパートで開く。

### 4.2 部品の表（機械ごと）
列: 部品名｜入れ方（常駐／要るときだけ／入れない。選択式）｜状態｜メモリ・VRAM（実測は黒・見積りは「約」つきの薄色）｜使っている機能（どの割り当てから使われているか）。
- **使っている機能**を出す理由: 「入れない」にしたとき何が止まるかが、押す前に分かる。
- 変更は**すぐ反映せず下書き**（右下の「未反映の変更 n 件」の枠）。「反映する」を押すと検査 → 適用。検査で block があれば押せず、理由と直し方を横に出す（`machine-roles-mock-1` 下部）。
- 「要るときだけ」の部品は、実行中でなければ停止の状態を出し、呼ばれたら起きる（今の「呼ばれたらロードする方式」は変えない）。

### 4.3 割り当ての表
行は機能、列は 能力｜第 1 候補｜第 2 候補｜守る資料｜検査。候補は機械の選択で、**そこに使える機械だけを出す**（部品が off の機械は灰色にして理由を出す・守る資料の機能に手元でない機械は出さない）。

### 4.4 スマホ幅
- 1 列。上に機械のカード（横にスワイプ）、下に選んだ機械の部品を**カードの縦並び**（入れ方は右端の小さい選択）。
- 反映・取り消しは画面下に固定。タブは「機械｜割り当て｜履歴」。割り当ては行を開くと 能力ごとに第 1・第 2 の選択が出る（表を横に広げない）。
- 状態の「要対応」（適用の失敗・眠り中で届かない・容量の超過）は常に出す。部品の詳細・履歴はエキスパートで開く（利用者の決まり: 普段使うものだけを出す）。
- 操作の手本は Claude アプリ（メニューは指に付いて出す）。

## 5. 既存との整理（同じ機能に別のルートを作らない）

| 既存 | 扱い |
|---|---|
| ノードの登録簿（`models_mgmt/nodes.py`・`nodes_api.py`・`data/nodes.json`・`/inference-nodes`） | **これが機械の登録簿**。レコードに `roles`・`parts`（モード）・`profile_revision`・`admin_key`（暗号化）・`pubkey_pin` を足す。新しい登録簿（`machines.json` 等）は作らない。trust・is_hand・probe・cooldown・WoL・power は**そのまま**。ルートマップの `llm-node-registry`・`llm-node-egress`・`llm-node-wake` を拡張する（`inference_nodes` の説明に「構成の適用」を足す） |
| 司令塔自身 | 登録簿の `local`（`nodes.LOCAL_ID`）を「この機械」の行として機械の一覧に出す（`local_view()`）。構成の適用は自分自身には直接の関数呼び出し（口を経由しない） |
| ゲートウェイ（`gateway.py`）と並行(2)(3) | embed・rerank の口（並行(2)）は**能力ごとの宛先の解決**に node_router を使う（chat と同じ道）。割り当て表はその解決の入力の「順位表」で、新しい振り分けは作らない。状態の口（並行(3)）は 3.2 のとおり拡張するだけ |
| Remote（`/remote`・`pages/Remote.tsx`・`display_power`・`remote_desktop`・`server_mode`） | **名前の通り「この機械の遠隔デスクトップと画面表示と OS の RAM」で、役割の管理ではない**。そのまま残し、サーバーモード（P21）は「機械 → 部品の表」の 1 行（os-server-mode）として**同じ API（`/settings/server-mode`）を呼ぶ**。入口を 2 つにしない（Remote の画面は「この機械の端末の操作」の置き場に絞る。段 4 で整理） |
| 設定の features（`features/registry.py`・設定 → 機能と拡張） | **導入（ディスクに置く・更新する）の画面として残す**。「導入した」と「動かす（常駐・要るとき・なし）」を分け、動かす方は部品の表が持つ。`restore_enabled_services`・Add-on の有効化は部品の状態の読み・書き先を共通にする（二重の状態を作らない。部品の `mode` の正本は 1 つ＝プロファイル、Add-on の enabled はその派生） |
| `server_mode`（`design-server-mode.md`） | 部品 P21 として吸収。helper・sudoers・`CONTROL_DECK_ISOLATED` 系は変えない。プロファイルが「LLM サーバ」なら os-server-mode を既定で提案（自動で入れない） |
| node-agent（ゲーム用 PC） | 機械の 1 種として登録簿へ入れる。**管理口は最小**（標準ライブラリだけ・SteamOS）: `node/status` を `/status` と同じ内容で返し、プロファイルは「llm-runtime の mode・ゲーム中の動き」だけ受ける。同じ口の形（宣言的な構成・署名・revision）で、機械側の実装は別（`nodeagent.py` を拡張）。`/status` の契約は並行(3)の状態の口と**同じ項目**に揃える（別の形を残さない） |
| ルートマップ・機能マップ | 段 1 で `route_map.py` に `machine-profile-apply`（backend→機械の管理口・egress・auth/audit/confidential）・`machine-admin-api`（機械側の受け口）を足し、`ui-api-machines` を `ui-api-models` と別の束で足す。`feature_map.py` の `FEATURES` に新しいパスを書き、`./deck.sh feature-map` で作り直す。ルートの動作評価（route_verify）と試験を同時に出す（AGENTS.md の「ルートマップを必ず参照」） |
| 判定シート（`knowledge/policy_sheet.py`）・content_guard・standards_license | **変えない**。区分は判定シートが決め、割り当て・振り分けはそれを読むだけ。守る資料を載せる機能は、候補を `is_hand` の機械に絞る（2.4） |
| `CONTROL_DECK_CONFIG` | 本番を向いているので、機械側の構成の保存先（`data/machine-profile.json`）は `data_dir()` 経由のみ。試験は `env -u CONTROL_DECK_CONFIG`（隔離の決まり） |

## 6. 段取り

「サーバー専用の起動の形」（点検 7 節 #1）は、この設計の **プロファイルで起動を選ぶ部分と同じ仕事**。別々に作らず、段 1 に統合する。

| 段 | 内容 | 大きさ | 試験 | Mac |
|---|---|---|---|---|
| **S0** 部品の目録 | `parts_catalog.py`（部品 id・能力・依存・同機が要るか・メモリの実測／見積り）と `machine_plan.check`（純粋関数）。画面なし・副作用なし。1.2 の表を実装の表にする | 小〜中（2 日） | 検査の全 code の単体試験（依存・同機・埋め込みの不一致・手元の判定・容量） | 前 |
| **S1** プロファイルで起動の形を選ぶ | `data/machine-profile.json`・`main.py` のルーター・ループの選択・環境変数の互換の別名・役割のプリセット。**測定: 役割ごとの RSS**（隔離起動。並行(1)の結果と合わせて数字を直す） | 大（3〜5 日） | 役割ごとに起動して不要なルートが 404・必要な物が動く／isolated との互換・RSS の測定の記録 | 前 |
| **S2** 状態の口を部品つきにする | 並行(3)の `/llm/node/status` に `role`・`parts[]`・`applied_revision` を足す。nodes.py の probe が読む（`view` へ） | 小（1 日） | 状態の形の契約の試験・probe の整合 | 前 |
| **S3** 管理口と pairing | `/llm/node/admin/*`・管理鍵（ゲートウェイ鍵と別）・署名つきの宣言・revision・監査・平文の拒否。司令塔側 `nodes.apply_profile`。ルートマップに追加 | 大（3〜5 日） | 署名・古い revision・鍵違い・平文・中断の再送・監査に鍵が無いこと。実機は推論 PC と開発機の 2 台（Tailscale） | 前（Mac なしで可） |
| **S4** 画面（機械・部品・割り当て・履歴） | 4 節。`InferenceNodesSettings` の統合・スマホ幅・検査の表示 | 大（3〜5 日。見た目の磨きは Claude が実画面で） | E2E（`./deck.sh e2e`・18765）で 390px 幅も・検査が止める操作・下書き→反映 | 前 |
| **S5** 割り当てを振り分けに使う | embed・rerank・asr・tts を node_router の順位表で解決。並行(2)の口ができてから。守る資料は手元の機械だけ・全部落ちても 503 | 中（2〜3 日） | 第 1 落ち→第 2・全落ち→503・守る資料の経路・知識検索の評価の基準値（物差し）を割り当て変更の前後で比較 | 前（口ができてから） |
| **S6** 司令塔が版を管理 | 管理される機械の自走更新を止め、司令塔が版を見て指示（点検 #6）。`auto-update` の P20 | 中（1〜2 日） | 版の照合・失敗時のロールバック | 前 |
| **S7** CLI の箱の遠隔 | Executor 抽象・箱の起動の鍵つき API・作業場の転送・成果物の戻し・監査集約（点検 §9。1〜2 週間）。`cli-box` を別機械へ割り当て可に | 大（1〜2 週間） | 箱の分離の試験は同機のまま回帰・遠隔の分は専用 | 後でも可 |
| **S8** Mac を司令塔の役割で起動 | launchd・計測の分岐・Python 依存・知識 DB の移行（点検 #11）。部品のうち Mac で動くのは P1・P11〜18・（任意で P3・P4 の CPU 版・MLX/Metal の LLM をノードとして） | 大（1 週間） | 実機。割り当ての既定（司令塔 = Mac）を実測で確定 | **届いてから** |
| **S9** 実機の確認 | WoL（Mac→推論 PC・Tailscale 越しは中継）・サスペンド・守る資料の経路・司令塔が落ちたときの機械の動き | 中（1〜2 日） | 実機の確認の手順書 | **届いてから** |

| **S10**（将来）音声の振り分け | 別の担い手が足す `audio/transcriptions`・`audio/speech` を割り当ての順位表で解決（時計・音声入力）。遅れの検査 `latency`・時計の 65 秒枠の実測（機械をまたいだ ASR→LLM→TTS の合計） | 中（2 日） | 第 1 落ち→第 2・65 秒を超える構成の警告・読み上げの途切れの確認（実機） | 前（口ができてから） |
| **S11**（将来）VLM・文書の遠隔 | VLM の画像入力の振り分け（口が無い）・文書専用 VLM の別機械化・画像生成の OpenAI 互換の口（P34）・GameStudio（P35。本体に無い） | 大 | 守る資料の経路を実データの写しで | 後 |
| **S12**（将来）バッチの分散 | translate・extract・index・DeepResearch の LLM 呼び出し・eval・gate を、遅れに敏感でない能力として他機へ（負荷と実効果を測って、価値が出るものだけ採る） | 中 | 測定（効果と処理時間）で採否 | 後 |

Mac が届く前にできる: S0〜S6（推論 PC と開発機の 2 台で Tailscale 越しの実証ができる）。届いてから: S8・S9（および Mac を第 2 候補にした割り当ての実測）。
S7 は独立で、利用者の優先に応じていつでも。

進め方の決まり: 各段で route_map・feature_map・ISSUES を更新し、関門は 1〜2 本ずつ。本番の更新は「本番の checkout で pull しない」の決まりどおり。守る資料の経路は、合成データでなく**実データの写しの検査**で確かめる（実データの写しで確かめる決まり）。

## 7. 未確認・要実測
- P5（日本語 ASR・VAD）・P6（Supertonic）・P7（VLM）・P24〜P45 の大半（実測が無い。資源の欄は分類で、数字は S1 の測定後）の RSS・VRAM は**未測定**。S1 の測定で確定する。
- CLI の箱の本体（Claude Code 0.5〜0.9 GB など）は見積り。
- 並行(1)（本番の 0.4→2.3 GB）の原因が分かれば、P1 の RSS の目安が変わる（役割ごとの RSS の測定は並行(1)の手法を使う）。
- Mac mini の搭載メモリ・MLX 系ランタイムの同時実行性能は未確認（点検 §5）。割り当ての既定（司令塔 = Mac の第 2 候補にどこまで載せるか）はそのあとで決める。
- 部品を実行中に落とす操作（`would_stop_in_use`）の検出は、ジョブ（`jobs/`）・生成・ストリームごとの「使用中」を取る口が機械側に要る（S3 で確認）。

## 8. 決めてほしいこと
1. **管理鍵**: ゲートウェイの鍵とは別の鍵にする案でよいか（推奨）。署名（Ed25519）まで付けるか、Tailscale＋Bearer だけにするか。
2. **反映の確認**: スマホからの反映に再認証（passkey）を要求するか。
3. **再起動の方針**: 再起動が要る変更は「機械が暇なとき自動で」か「画面で毎回確認」か。
4. **既定の割り当て**（Mac が届いたとき）: 埋め込み・reranker は 推論 PC を第 1・Mac の CPU を第 2 にしてよいか。知識 DB の埋め込みを推論 PC に依存させる（眠ると検索が止まる）ことの許容。
5. **ニュースの分析**: 公開文献だけなので external のノードも候補に出してよいか（手元の機械だけに限る案もある）。
6. **役割の名前**: 司令塔・LLM サーバ・CLI の担い手・メディア・ニュースの加工、で足りるか（「音声」を独立にするか）。
7. **画面の置き場所**: 設定 →「機械」に今のノードの節を統合してよいか（Remote は端末の操作に絞る）。
8. CLI の箱の遠隔（S7・大）を、Mac が届いたあとにするか、先に着手するか。

## 利用者の決定（2026-12-06）

- 知識検索の埋め込み・reranker: **Mac を第 1・推論 PC を第 2**。常時起きている Mac にも置き、検索は止めない。大量の索引づくりだけ推論 PC を起こして使う。
- 時計の会話の ASR・TTS: **既定は Mac（司令塔）**（常時起きている・65 秒の枠）。
- ニュースの分析（公開の文献だけ）: **external のノード（RunPod など）も候補に出してよい**。守る資料は今までどおり手元（trust=home_lan）の機械だけ。
- CLI の箱の遠隔（S7）: **Mac が届いてから**着手。
- 司令塔が決めた残り（利用者の任せ）: 管理鍵はゲートウェイの鍵と別にし、まず Tailscale＋Bearer（Ed25519 の署名は後の段）。再起動の要る変更は、機械が暇なときに自動で行い、画面に知らせる。役割の名前は 5 つで始め、音声は「LLM サーバ」の部品として持つ（独立が要れば後で分ける）。設定の「推論ノード」を「機械」に統合し、Remote は端末操作に絞る。


## 推論ノードの代理（node-agent）の遠隔操作・自己回復・連携（2026-12-19）

根拠: 利用者 2026-12-19「メインサーバーと事前に接続済みの場合は、WOL や、電源操作、terminal からの API サーバアプリの開発や更新などの自動化や、メインサーバーからの操作もできるようにして」「Noesis の掲示板を共有して」「超軽量だが高機能とし、自動起動や、異常時自動リセットや、ループに入ると以前動いていたバージョンに完全復帰して異常状態を上位サーバーへ通知する」「メモリ利用率を低く」「SteamShine と競合しないように」「必要機能以下は最低限の起動」。
約束（API・鍵・証明書・出来事・診断の形）の正本は ControlDeckNode（souten-yd/ControlDeckNode）の `CONTRACT.md`。代理は移した（ControlDeck に残るのはノードの管理・画面・`./deck.sh node`・route_map）。

### 段の範囲
| 段 | 中身 | 状態 |
|---|---|---|
| 1 | 遠隔の電源（WoL・suspend・poweroff・reboot）・更新（署名つき／開発用）・戻し・ログ・診断・出来事を板と通知へ・自己回復（watchdog・子の起こし直し・ループで lkg へ完全復帰・悪い版の印）・メモリ（必要時起動・遅延 import）・SteamShine との競合の回避・`./deck.sh node` | 作った（実機は未確認） |
| 2 | モデルの一覧・登録・消去・載せる・外す（作った）。板の仕事を空いているノードが受ける（`node_board.task_candidates` の土台だけ）・LLM の足りない口（埋め込みなどは代理の llama-server が `/v1/embeddings` を持てば中継で通る。役の申告 `?kind=infer` は未） | 一部 |
| 3 | ランタイム（llama.cpp・llama-swap）の導入と更新・モデルの転送・API サーバー優先の動き方（gamescope）・板の仕事の claim の配線 | 設計だけ（下） |

### ControlDeck と連携するのに要る機能の洗い出し
| 機能 | ControlDeck 側の仕組み | 要否 | 理由 | 段 |
|---|---|---|---|---|
| 健康確認の形を probe に合わせる | nodes.probe（/v1/models・/health・/status） | 要る（済） | 既存の `controldeck-node/1` に `ops` を足しただけ | 1 |
| 出来事を拾う | node_ops.after_probe（健康確認のたび） | 要る | 代理は司令塔の宛先・鍵を持たない（向きは司令塔→代理だけ）。代理が出られなくても届き、司令塔が止まっていてもディスクに残る | 1 |
| 通知 | alerts.events の `node_alert` | 要る | ループの戻し・更新の戻し・子の諦め・電源の断りは人の対応が要る | 1 |
| 掲示板 | board/outbox（kind=machine） | 要る | 利用者の依頼。代理は板の鍵を持たず司令塔が代わりに書く | 1 |
| 監査 | audit（司令塔）＋代理の audit.jsonl | 要る | 両側に残す（AGENTS.md 絶対のルール 6） | 1 |
| selftest | diagnostics/selftest の「推論ノード」 | 要る | 異常の記録を読むだけ（代理へ問い合わせない） | 1 |
| 時刻の同期の確認 | /diag の `clock`（ntp_synced・time） | 要る（軽い） | TLS・出来事の時刻の比べ。診断の処理（必要時）で timedatectl を読むだけ | 1 |
| 証明書の期限 | /diag の `cert.not_after` | 要る（軽い） | 自己署名 10 年。回し替えは手順（CONTRACT 1 節） | 1（回し替えの自動は後で） |
| 鍵の回し替え | nodes.update の api_key | 後で | 今は代理で genkey→登録へ。自動の回し替えは鍵を 2 つ受ける期間が要る | 3 |
| 版の指示に従う（自走の更新を止める） | P20 auto-update | 要る（済） | 代理は自分で更新を取りに行かない。司令塔が送った版だけ入れる | 1 |
| 埋め込み・reranker の口 | gateway_infer・`/v1/models?kind=infer` | 後で | 代理の llama-server が embeddings を持てば中継で通るが、役の申告が未 | 2 |
| GPU の貸し出し（broker）との関係 | resources/broker | 要らない | ノードの GPU は broker の外（代理と llama-swap が自分の機械の GPU を持つ。ゲームが最優先） | — |
| 使用量と負荷の記録の送り | latency_stats・capacity | 一部 | 遅延・空き枠は既存の健康確認で取れる。トークンの使用量の送りは要らない（ゲートウェイが数える） | — |
| 機能ごとの割り当ての受け取り（プロファイル） | 本書 3.x の宣言的な構成 | 後で | 代理は llm-runtime だけ。モード・ゲーム中の動きの受け取りは段 3 | 3 |
| 使われていないときの自動の眠り | node_ops.idle_tick（can_suspend） | 要る（既定は切） | P23 | 1 |
| ランタイムの導入・更新 | — | 後で | 下の設計 | 3 |
| モデルの転送 | — | 後で | 下の設計 | 3 |

### 必要時起動（芯を最小に）
- 常に動くのは芯だけ: 受付の口・鍵の照合・健康確認・ゲーム（配信）中の判断・子の見張り・watchdog の ping。1 本の selectors の輪＋見張りの 1 本（接続ごとのスレッドは作らない）。
- 電源・更新・戻し・ログ・診断・モデルの管理は、要求のたびに `agentops.py` を別のプロセスで起こし、終われば閉じる（同時に 2 本まで）。更新・戻しの入れ替えは systemd-run の一時の unit（代理の外）。
- import は芯に要る物だけ（http.server・http.client・dataclasses・pathlib・argparse を読まない。ssl・hashlib は要るとき）。

### 自己回復（SteamShine の unit に倣い、違う所は理由つき。ControlDeckNode の README「常駐の作り」）
- `Type=notify`・`WatchdogSec=60`・`Restart=on-failure`・`StartLimitIntervalSec=600`・`StartLimitBurst=5`・`OnFailure=controldeck-node-recover.service`・`MemoryHigh=64M`・`MemoryMax=128M`。
- `ExecStartPre=guard.sh pre`: 前の回が異常で止まった（印が残る）回数を版ごとに数え、10 分に 3 回で最後に正常だった版へ設定の控えごと戻し、悪い版の印を付ける。guard.sh は版のフォルダの外にあり壊れた版のコードを読まない。
- 推論の子は自分の scope（代理の MemoryMax が効かない）。応答なし・落ちた・メモリの枯渇で子だけ起こし直す。

### 段 3 の設計（作っていない）
**ランタイム（llama.cpp・llama-swap）の導入と更新**: 司令塔が公開の Release を取り（版を固定・SHA-256 を台帳に）、確かめた物を `/control/runtime/install`（代理の口・本文はバイト列・ヘッダに版と sha256）で送る。代理は agentops で sha256 を照らし、`~/controldeck-node/runtimes/<名前>/<版>/` へ展開し、`current` を切り替えて llama-swap を起こし直す。起きなければ前の版へ戻す（代理の版と同じ lkg の考え方。runtimes にも lkg の印）。ノードが直接外から取るのは `CONTROLDECK_ALLOW_FETCH` を入にした機械だけ（install.sh fetch と同じ）。展開・ハッシュは systemd-run の一時の unit（芯のメモリを増やさない）。
**モデルの転送**: 司令塔（または NAS）が HTTP の Range で読める口を用意し、代理が systemd-run の一時の unit で取りに行く（代理→司令塔の向きが要るので、出られない環境では司令塔から代理へ押す `PUT /control/models/upload`〔中断から続けるための Content-Range〕を代わりに使う）。sha256 を照らしてから models_dir へ置き、登録は models_add。転送中はゲーム・配信で止め、終わってから続ける。
**板の仕事の claim**: `node_board.task_candidates` で受けてよいノードを選び（守る資料は is_hand だけ・ゲーム中は除く・寝ていて起こせるノードは後ろ）、board/swarm_claim の claim_next・期限・延長をそのまま使って司令塔がノードの代わりに取る（ノードは板の鍵を持たない）。寝ていれば node_wake で起こしてから振る。結果は司令塔が書き戻す。振り分けは node_router の第 1・第 2 候補と同じ順（使えるもの→起こすもの）。PLAN-board-and-skills.md「ノードの仕事の共有」。
**API サーバー優先の動き方（gamescope を合図まで起こさない）**: 調べた範囲（SteamShine の `steamshine-gamescope-session-guard.sh`）では、利用者の権限で `~/.config/systemd/user/gamescope-session.service.d/` の drop-in により stock の Game Mode の起動を保留できる（/usr は書き換えない）。ただし **SteamShine が同じ drop-in で ExecStart を差し替えており、2 つ目の drop-in は片方を上書きして SteamShine の handoff を壊す**。合図（キーボード・コントローラーの evdev は `input` グループの権限が要るか未確認・BT の接続は bluetoothctl/DBus・Moonlight の接続は SteamShine の serverinfo）を受けて起こす部分も、SteamShine の lease（`stock-session-handoff.lease`）の仕組みに乗るのが安全。よって**代理側では作らない**。作るなら SteamShine の guard に「API サーバー優先」の条件（合図があるまで保留・失敗が続けば通常へ・決まったボタンで通常へ）を足す形で、SteamShine のリポジトリで行う（利用者の判断待ち）。使い心地の目標: 合図からゲームの画面まで 10 秒以内（いまの起動の時間を実機で測って比べる）。逃げ道: 合図が無くても起動の失敗が続けば通常へ・電源ボタンの長押しや決まったボタンの組み合わせで通常へ。
