"""どの分野の文章にも出る語の、小さな表（自作。外の資料から取っていない）。

「見つける」段（research_discover）で、候補の語が分野の固有の概念か、ただの一般語かを見分ける相手に使う。
決まり: 分野・製品・制度の名前は入れない。特定の問いで邪魔だった語も入れない（その問いの成績だけが良くなり、数字が甘くなる）。
足すのは、分野の違う 3 つ以上の問いで候補に残った語だけにする。
"""
from __future__ import annotations

# 文をつなぐ語。語の並びの端に来たら、名前の一部ではない
EN_LINK = frozenset("""
a about above across after again against all almost along already also although always am among an and another any anyone anything are aren around as at away
be became because become been before began being below best better between both but by came can cannot come comes could did do does doing done down due during
each either else enough etc even ever every everything few first for from further gave get gets getting give given gives go goes going gone good got great had has have
having he her here him his how however i if in indeed instead into is it its itself just keep kept know known last later least less let like likely made make makes
making many may me might more most much must my need needs neither never new next no none nor not nothing now of off often on once one only onto or other others our out
over own per perhaps put rather really said same say says see seen several shall she should since so some something soon still such sure take taken takes tell than that
the their them then there therefore these they thing things this those though three through throughout thus to today together too took toward towards two under until up
upon us use used uses using usually very via want was way ways we well went were what whatever when where whether which while who whole whom whose why will with within
without won would yet you your yours vs versus don doesn didn isn wasn can't it's here's let's you'll we're
""".split())

# 分野によらず出る名詞・動詞・形容詞。2 語以上の並びが全部これなら、ただの言い回し
EN_COMMON = EN_LINK | frozenset("""
ability able abstract accept access account achieve act action actions active activity actual add added additional address adopt adoption advanced advantage advice affect
age ago agree aim allow allows amount analysis annual answer answers apply approach appropriate april area areas article articles ask aspect assess assessment associated
august author authors availability available average avoid aware background bad balance base based baseline basic basis begin benefit benefits big blog board body book books
bottom brand break bring broad browser budget build building built business businesses buy calculate call called careful case cases category cause causes center central
certain challenge challenges change changes chapter chart cheap check choice choose chosen city claim class clear click close code collection column combination combine
comment comments common community companies company compare compared comparison complete completely complex comprehensive concept concepts concern conclusion condition
conditions conference confirm consider contact contain content contents context continue control cookie cookies copyright core correct cost costs could countries country
course cover create created critical current currently customer customers cut daily data date day days deal december decision deep default define defined definition degree
deliver demand department depend depending depth describe described description design designed detail detailed details determine develop developed developer developers
development device difference differences different difficult direct direction directly discover discuss discussion document documentation documents domain download
draft drive early easily easy edit edition effect effective effects efficiency efficient effort eight email employees enable enables end engineering ensure enter
enterprise entire entry environment equal error errors especially essential establish evaluate evaluation event events evidence exact example examples excellent except
exist existing expect expected expensive experience experiment experiments expert explain explained explore extra face fact factor factors faq fast faster feature
features february feedback field fields figure file files final finally find finding findings fine five fix flexible flow focus follow followed following follows force
form format forward found foundation four framework free frequently friday full fully function functions fundamental future gain gap general generally generate generation
global goal goals google government group groups grow growing growth guide guides half hand handle happen hard head health heavy help helpful helps hidden high higher
highest highly history hold home hour hours house human idea ideal ideas identify image images impact implement implementation implementing implications importance
important improve improved improvement improvements include included includes including income increase increased increases increasing independent index individual
industries industry influence information initial inside insight insights install integrate integration interest interesting interface internal international internet
introduce introduced introduction investigate investment involve involved issue issues item items january job join journal july june key kind knowledge label lack language
large larger latest launch law layer lead leader leaders leading learn learning leave led left legal length level levels license life light limit limitation limitations
limited line link links list literature little live load local location log login long longer look looking loss lot low lower machine main maintain major making manage
managed management manager manner manual manufacturer map march mark market markets material materials matter maximum mean meaning means measure measures mechanism
mechanisms media medium meet meeting member members mention menu message method methodology methods metric metrics middle million mind minimum minute minutes miss mistake
mistakes mobile mode model models modern moment monday money month monthly months move multiple name names national natural nature navigation near nearly necessary network
news newsletter nine normal note notes notice november novel number numbers object objective observed obtain october offer offers office official old online open operate
operating operation operational operations opinion opportunities opportunity option options order org organization organizations original outcome outcomes output overall
overview owner page pages paper papers part particular particularly parties partner partners party pass past path pattern patterns pay people percent perform performance
period person personal perspective phase phone photo physical pick picture place plan planning plans platform platforms play point points policies policy poor popular
position positive possible post posted posts potential potentially power practical practice practices predict prepare present presented pressure prevent previous price
prices pricing primary print prior priority privacy private problem problems procedure process processes processing produce product production products professional
profile program programs progress project projects proper properly property propose proposed protect protection prove provide provided provider providers provides providing
public publication publications publish published purchase purpose push quality quarter question questions quick quickly quite range rate rates raw reach read reader
reading ready real reality reason reasons receive recent recently recommend recommendations recommended record records reduce reduced reduces reducing reduction
reference references region register regular related relationship relative release released relevant reliable remain remove replace report reported reports
representation request require required requirement requirements requires research researchers resource resources respond response responsibility rest result results
return review reviews right rights rise risk risks road role roles room rule rules run running safe safety sales sample saturday save scale scenario schedule school
science scope score screen search second section sector secure security select selected selection self sell send sense separate september series serious serve server
service services session set sets setting settings setup seven share shared shift short show showed showing shown shows sign significant significantly similar simple
simply single site situation six size skip small smart software solution solutions solve source sources space special specialized specific specifically specification
speed spend stage standard standards start started starting state statement states status stay step steps stop storage store story strategies strategy strong structure
student study studies style subject submit subscribe success successful suggest suggests suitable summary sunday supply support supported supports sure surface survey
switch system systems table tag tags target task tasks team teams technical technique techniques technologies technology template ten term terms test tested testing
tests text theory third thought thursday ticket time times tip tips title tool tools top topic topics total track trade tradeoff traditional traffic training transfer
transform transition treat trend trends trial true trust try trying tuesday turn tutorial type types typical typically ultimate understand understanding unique unit
united university unlike update updated updates upper usage useful user users valid value values variety various version versions video videos view views visit visual
volume wait walk warning wednesday week weekly weeks weight wide widely window wish word words work workflow workflows working works world write writing written wrong
year years young zero abstract arxiv doi pdf html http https www com net jan feb mar apr jun jul aug sep sept oct nov dec et al fig inc ltd llc corp japan japanese
english american european china chinese america europe usa uk eu tokyo
ai api app apps ceo faq id it os pc pr sns ui url ux ok amend analyze analyse arise attempt capability capabilities combined contribute conduct crucial decrease
demonstrate derive discovery enhance enhanced examine exhibit explore facilitate fail gather highlight illustrate indicate mainly mitigate newly
notable occur outline overcome plain promote rapid rapidly recognize regarding remarkable rely reveal root serious strengthen substantial tackle
utilize validate verify vital worker workers adult adults child children man men woman women
""".split())

# 日本語の一般語。複合語を「一般語だけで出来ているか」に分けて見るので、短い形で持つ
JA_COMMON = frozenset("""
安全 安心 安定 以下 以外 以上 以前 以内 以降 意見 意味 意義 意識 移行 維持 一覧 一括 一種 一定 一度 一般 一部 一方 一緒 一次 一番 印刷 引用 運営 運用 影響 栄養 映像 英語 営業 延長 応用 応募 応答 横断 屋内 屋外 温度
下記 可能 株式 仮定 価格 価値 加入 加工 科学 課題 過去 過程 画像 画面 画期 会員 会議 会社 会計 解決 解釈 解消 解説 解析 回数 回答 回避 改善 改正 改定 改良 海外 開催 開始 開発 外部 外国 概念 概要 概算 該当 各社 各種 各国 拡大 拡張 確認 確保 確実 確立 学習 学校 学生 活用 活動 完了 完全 完成 官公庁 管理 簡単 簡易 観点 観察 関係 関連 関心 関与 環境 感覚 監視 監督
企業 企画 基準 基本 基礎 基盤 期間 期限 期待 機会 機関 機器 機械 機構 機能 気軽 記事 記入 記載 記録 規格 規模 規則 規定 規制 技術 義務 議論 疑問 逆転 急増 急速 給付 強化 強力 共通 共有 協力 協議 供給 競争 教育 業界 業者 業種 業務 極端 近年 緊急 金額 具体 具体的 区分 空間 工夫 組合 組織
傾向 契約 形式 形成 形態 経営 経過 経験 経済 経路 計画 計算 計測 系統 結果 結論 決定 件数 健康 検索 検査 検出 検証 検討 権利 見解 見積 見直 研究 研修 県内 原因 原則 原理 原料 厳選 厳格 減少 現在 現実 現状 現場 限界 限定 言語 個人 個別 固定 個所 雇用 御社 交換 交渉 効果 効率 向上 公開 公式 公的 公表 公募 口座 好評 工事 工程 広告 広報 広範 構成 構造 構築 考案 考慮 考察 行政 行動 行為 講座 購入 項目 高度 高額 高品質 高性能 高速 高齢 国家 国際 国内 今回 今後 今年 混乱 困難 根拠
左右 作業 作成 作品 作用 削減 削除 昨年 最近 最後 最高 最終 最初 最小 最新 最大 最低 最適 最前線 再度 再生 再開 採用 採択 際立 財務 作者 参加 参考 参照 産業 算出 残り 仕事 仕組 仕様 使用 使命 司会 市場 市販 市民 支援 支持 支出 支払 支給 施策 施設 施行 指示 指針 指定 指摘 指標 私達 視点 試験 試算 資格 資金 資源 資産 資本 資料 事業 事業者 事件 事故 事項 事実 事前 事態 事務 事例 時間 時期 時代 時点 自社 自身 自体 自治体 自動 自分 自由 次回 次世代 持続 識別 質問 失敗 実施 実現 実行 実際 実績 実装 実態 実務 実例 実証 実用 写真 社員 社会 社内 者数 主体 主張 主要 主流 手間 手法 手順 手続 手段 手数料 首都 取得 取引 取組 種類 趣旨 受付 受理 受講 需要 収集 収益 収入 周知 周辺 終了 習得 集中 集計 住所 住民 重視 重点 重要 重大 従業員 従来 充実 宿泊 出力 出典 出版 出荷 出来 順位 順番 準備 初回 初期 初心者 所在地 所得 所有 書籍 書類 女性 助言 徐々 商品 商業 商標 小型 小規模 少数 消費 消費者 紹介 詳細 証明 証拠 象徴 障害 状況 状態 場合 場所 場面 条件 情報 上記 上限 上昇 上位 乗用 常時 常識 職員 職種 食品 信頼 信用 新規 新型 新着 新製品 新聞 審査 申請 申込 診断 進化 進行 進歩 親子 人気 人材 人間 人数 人口 人物
推移 推奨 推進 推測 推定 水準 数字 数値 数量 世界 世代 世帯 制限 制作 制定 制度 制約 性質 性能 成功 成果 成長 成分 政策 政府 整備 整理 正確 正式 正常 正解 生活 生産 生成 精度 製造 製作 製品 製法 請求 責任 責任者 積極 接続 設計 設置 設定 設備 説明 節約 絶対 先進 先行 先頭 専門 専門家 専用 戦略 選択 選定 選び方 選考 選出 全国 全社 全体 全般 全部 全面 前回 前後 前提 前年 善意 相互 相談 相当 相場 総合 総額 総数 送信 送料 創業 想定 操作 早期 装置 増加 増大 蔵書 側面 促進 測定 速報 速度 属性 続出 存在
多数 多様 多額 多角 妥当 対応 対策 対象 対処 対比 対話 体験 体制 体系 待機 代替 代表 代金 大学 大規模 大手 大幅 大量 大切 大人 題材 達成 単位 単価 単純 単独 短期 短縮 団体 担当 担当者 段階 男性 知識 知見 地域 地方 地球 地図 値段 値上 置換 秩序 着手 注意 注意点 注目 注文 著作権 著者 中心 中間 中級 中小 中長期 抽出 長期 長所 調査 調整 調達 直接 直後 直近 追加 追跡 通常 通信 通知 通販 提案 提供 提示 提出 提携 定員 定期 定義 定番 定評 低下 低減 停止 訂正 程度 適応 適切 適用 適正 徹底 展開 展示 展望 店舗 添付 転換 伝達 電子 電話 都市 都道府県 努力 度合 統一 統計 統合 投資 投稿 東京 当社 当然 当日 登場 登録 登壇 到達 導入 同時 同様 同意 動画 動向 動作 特集 特定 特徴 特性 特別 独自 独立 読者 突破 届出 内容 内部 納期 難易度 二次 日常 日程 日本 日時 入手 入門 入力 任意 認識 認定 熱心 年間 年代 年度 年齢 能力 背景 配置 配信 配布 配慮 販売 販売店 範囲 判断 判定 半分 反応 反対 比較 比率 非常 費用 必須 必要 必要性 標準 表示 表現 評価 評判 品質 不安 不足 不要 不明 付与 付録 普及 普通 負担 負荷 部材 部署 部品 部分 部門 複雑 複数 物質 物件 分解 分割 分析 分布 分類 分野 文化 文献 文書 文章 平均 平日 並行 変化 変換 変更 変動 返信 返却 編集 便利 保管 保護 保守 保証 保存 補足 報告 報告書 報道 方向 方向性 方式 方針 方法 法人 法則 法律 法令 豊富 防止 訪問 募集 本格 本社 本人 本体 本質 本文 本記事 本研究 本日 本来 翻訳 万全 満足 未満 未来 魅力 民間 無料 無断 名称 名前 明確 明示 目安 目指 目次 目的 目標 問題 問題点 役員 役割 役立 約款 有効 有利 有料 有名 優先 優位 優秀 有識者 郵便 予算 予想 予測 予定 予防 予約 余裕 容易 容量 要因 要件 要求 要素 要点 要望 要約 用意 用語 用途 様子 様式 欲求 利益 利点 利用 利用者 理解 理由 理論 率直 流通 流行 留意点 料金 良好 領域 両方 量産 履歴 力学 例外 歴史 連携 連絡 連続 労働 老舗 論文 論点 話題 割合 割引 我々
北海道 青森 岩手 宮城 秋田 山形 福島 茨城 栃木 群馬 埼玉 千葉 神奈川 新潟 富山 石川 福井 山梨 長野 岐阜 静岡 愛知 三重 滋賀 京都 大阪 兵庫 奈良 和歌山 鳥取 島根 岡山 広島 山口 徳島 香川 愛媛 高知 福岡 佐賀 長崎 熊本 大分 宮崎 鹿児島 沖縄 横浜 名古屋 札幌 仙台 神戸
アイデア アイテム アカウント アクセス アップ アドバイス アプリ アプローチ イベント イメージ インターネット インタビュー インフラ ウェブ エネルギー エラー エンジニア オープン オプション オンライン カード カテゴリ カテゴリー ガイド ガイドライン カバー カメラ ギャップ キーワード クラウド クリック グループ グローバル ケース コード コスト コメント コラム コンテンツ コンピュータ コンピューター サーバ サーバー サービス サイズ サイト サポート サンプル システム シェア シナリオ シリーズ シンプル スケジュール スタート スタッフ ステップ ストア スピード スマート スマホ スマートフォン セキュリティ セット セミナー センター ソース ソフト ソフトウェア ソリューション タイプ タイミング タイトル タグ タスク ダウンロード チーム チェック チャンス ツール データ テーマ テキスト テクノロジー デザイン テスト デバイス デメリット トップ トピック トラブル トレンド ニーズ ニュース ネット ネットワーク ノウハウ パーセント パートナー バージョン パソコン パターン ビジネス ファイル フォーム フォロー プライバシー プライバシーポリシー ブラウザ プラットフォーム プラン フレームワーク プレスリリース ブログ プログラム プロジェクト プロセス プロダクト ページ ベース ポイント ホーム ポリシー マーケット マーケティング マニュアル メーカー メール メッセージ メディア メニュー メリット モデル ユーザ ユーザー ライセンス ランキング リスク リスト リリース リンク ルール レベル レポート ログイン ロードマップ ワーク
こと もの ため よう とき ところ みなさま あなた わたし これ それ ここ そこ はじめ まとめ おすすめ お知らせ お問い合わせ お客様 ご案内 ご利用 ご紹介
""".split())

# 語の前後に付くだけの 1 字（年・性・化 など）。これだけが残る複合語は一般語とみなす
JA_AFFIX = frozenset("第約各全本当同他再未非無不超新旧大小高低最前後上下内外中左右年月日時分秒円件個人名社者員店台回度度目点品物費料率量額数値性化的型式系法書表部課局省庁国県市区町村別用向毎間側際版編章節項号等類種力先元面線地場所等")
