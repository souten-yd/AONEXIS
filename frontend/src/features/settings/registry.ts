/** 設定の地図（2026-12-04 利用者「Settings の中身や AI 項目の名前や設定も改めて刷新して」）。
 *
 * 設定は「まとまり › カテゴリ › 面 › 項目」の 4 段。カテゴリは左の一覧（携帯は横の札）、面はカテゴリの中の切り替え。
 * どちらも URL（/settings/<面の id>。最初の面の id はカテゴリの id と同じ）を持つ。
 *
 * AI は 6 つに分ける（設計 docs/design-settings-ux.md）:
 *   AI を使う作業（何を動かすか・入切はここだけ）／モデル（何を使うか）／計算の場所（どこで動かすか）／API キー（外へつなぐ鍵）／機能ごとの AI（どう使うか）／守りと費用（何を外へ出さないか・いくらまで）
 *
 * ここに書くのは場所と名前と検索の語だけ。中身（部品）は pages/Settings.tsx が面の id で選ぶ。
 * 名前を変えた・場所を移した項目は、前の名前を `was` に残す（検索で前の名前からも辿れる・移った先で知らせる）。 */

export type Can = (permission: string) => boolean;
export type GroupId = "personal" | "ai" | "system";
export type CategoryId = "account" | "companion" | "appearance" | "news" | "aitasks" | "models" | "compute" | "keys" | "usage" | "guard"
  | "notifications" | "gpu" | "features" | "users" | "system";
export type FaceId = CategoryId | "nodes" | "placement" | "modelshare" | "runpod" | "cloud" | "research" | "library" | "dev" | "team" | "hardware" | "machine" | "extensions" | "skills";
export type IconName = "switches" | "user" | "palette" | "news" | "sparkle" | "chip" | "key" | "chat" | "shield" | "bell" | "fan" | "plugin" | "users" | "update" | "watch";

export interface SettingsFace {
  id: FaceId;
  label: string;
  /** 面の題名の下に出す 1 行。 */
  summary: string;
  allowed: (can: Can) => boolean;
}

export interface SettingsCategory {
  id: CategoryId;
  group: GroupId;
  label: string;
  summary: string;
  icon: IconName;
  /** 検索で拾う語（カテゴリの名前に当たらないとき、左の一覧に「一致: …」と出す）。 */
  keywords: string[];
  allowed: (can: Can) => boolean;
  /** 面が 2 つ以上あるカテゴリだけ。最初の面の id はカテゴリの id と同じ。 */
  faces?: SettingsFace[];
}

export const SETTINGS_GROUPS: { id: GroupId; label: string }[] = [
  { id: "personal", label: "自分と端末" },
  { id: "ai", label: "AI" },
  { id: "system", label: "この PC の管理" },
];

const manage: SettingsFace["allowed"] = (can) => can("settings.manage");
const runs: SettingsFace["allowed"] = (can) => can("workflows.run");
const manageOrRuns: SettingsFace["allowed"] = (can) => can("settings.manage") || can("workflows.run");

export const SETTINGS_CATEGORIES: SettingsCategory[] = [
  { id: "account", group: "personal", label: "アカウント", summary: "パスワード・二要素認証・パスキー・ログイン中の端末", icon: "user",
    keywords: ["パスワード", "二要素", "TOTP", "パスキー", "顔認証", "指紋", "セッション", "ログアウト", "端末"], allowed: () => true },
  { id: "companion", group: "personal", label: "コンパニオン機器", summary: "時計（StopWatch・CoreS3）の登録・USB での登録・診断・時計のアプリ", icon: "watch",
    keywords: ["コンパニオン", "StopWatch", "CoreS3", "M5Stack", "腕時計", "時計", "機器", "組み付け", "USB", "ランチャー", "ChaosWatch", "ChaosHead", "SplashBox", "ファームウェア"],
    allowed: runs },
  { id: "appearance", group: "personal", label: "表示と操作", summary: "テーマ・色・画面の動き・フリックなどの操作・メニューに出す項目", icon: "palette",
    keywords: ["履歴", "グラフ", "Home", "ホーム", "祝い", "分", "テーマ", "ダーク", "ライト", "アクセント", "色", "OLED", "動き", "アニメーション", "ナビゲーション", "モバイル", "メニュー", "表示", "非表示", "隠す",
      "操作性", "フリック", "スワイプ", "ジェスチャー", "画面を消さない", "スリープ", "消灯", "読み上げ", "先頭", "スクロール", "便利", "よく使う機能", "切り分け"], allowed: () => true },
  { id: "news", group: "personal", label: "ニュースと Noesis", summary: "チャンネル・取得先・表示と好み・記事をためる・Noesis とのつなぎ", icon: "news",
    keywords: ["ニュース", "チャンネル", "検索テーマ", "RSS", "ソース", "放送局", "紙面", "コンパクト", "テロップ", "ON AIR", "ミュート", "おすすめ", "アーカイブ", "書き出し", "Google ニュース"], allowed: () => true },

  { id: "aitasks", group: "ai", label: "AI を使う作業", summary: "AI を使う作業の入・切を 1 枚で。ニュース・Noesis・会話・開発・調査", icon: "switches",
    keywords: ["入り切り", "入切", "オン", "オフ", "止める", "まとめて", "自動", "作業", "ニュース", "日刊", "週刊", "まとめ", "下ごしらえ", "一言要約", "Noesis", "メイン", "正本", "OpenRouter", "翻訳", "OpenCode", "Nexarch", "LLM"],
    allowed: manage },
  { id: "models", group: "ai", label: "モデル", summary: "どの AI を使うか。会話・検索・声のモデルと、起動と停止のしかた", icon: "sparkle",
    keywords: ["モデル", "LLM", "VLM", "Embed", "Reranker", "埋め込み", "並べ替え", "TTS", "ASR", "声", "音声", "ランタイム", "llama.cpp", "Strata", "Radiance", "Maya", "コンテキスト", "思考", "量子化", "自動で止める", "アンロード"],
    allowed: manageOrRuns },
  { id: "compute", group: "ai", label: "計算の場所", summary: "AI をどこで動かすか。この PC・別の機械・外部の GPU・クラウドの AI", icon: "chip",
    keywords: ["計算", "場所", "GPU", "推論", "機械", "ノード", "Mac", "ゲーム用 PC", "SteamOS", "振り分け", "LAN", "Tailscale", "WireGuard", "RunPod", "ランポッド", "Pod", "Serverless", "クラウド", "Frontier", "フロンティア", "OpenRouter", "ゲートウェイ", "サーバーモード", "VRAM"],
    allowed: manageOrRuns,
    faces: [
      { id: "compute", label: "この PC", summary: "この PC の GPU で動かすときの設定の場所です。", allowed: manageOrRuns },
      { id: "nodes", label: "別の機械", summary: "AI の仕事を振り分けられる別の機械（Mac mini・ゲーム用 PC など）の登録・状態・チャットの主の機械", allowed: manage },
      { id: "placement", label: "用途ごとの割り当て", summary: "作業の種類ごとに、どの機械（この PC・ゲーム PC など）で動かすかを選ぶ", allowed: manage },
      { id: "modelshare", label: "モデルの共有", summary: "この PC のモデルのフォルダを、家の LAN と Tailscale の中だけに読み取り専用で公開する。入・切とフォルダごとの公開", allowed: manage },
      { id: "runpod", label: "外部の GPU（RunPod）", summary: "RunPod の API キー・1 日の上限・使わない Pod の自動停止・接続の確認", allowed: manage },
      { id: "cloud", label: "クラウドの AI", summary: "OpenRouter など、外の会社の AI を使うかどうかと、その状態", allowed: manage },
    ] },
  { id: "keys", group: "ai", label: "API キー", summary: "外のサービスへつなぐ鍵。クラウドの AI・特許の公開データ・調査・外部の GPU・開発", icon: "key",
    keywords: ["キー", "API", "鍵", "RunPod", "OpenRouter", "OpenAI", "Anthropic", "Gemini", "EPO", "USPTO", "特許庁", "JPO", "トークン", "Reddit", "Stack Exchange", "フォーラム", "OpenCode Zen"],
    allowed: manage },
  { id: "usage", group: "ai", label: "機能ごとの AI", summary: "チャット・調査・資料・開発・AI チームが、AI をどう使うか", icon: "chat",
    keywords: ["AI アシスタント", "AI の記憶", "記憶", "メモリ", "覚えて", "忘れる", "名前", "表示名", "圧縮", "コンテキスト", "Deep Research", "調査", "レポート", "根拠", "出典", "Knowledge", "資料", "取り込み", "品質", "翻訳",
      "開発", "作業場", "OpenCode", "役割", "隔離", "箱", "自動レビュー", "権限", "関門", "PR", "Nexarch", "AI チーム", "チームリーダー", "担い手"],
    allowed: manageOrRuns,
    faces: [
      { id: "usage", label: "チャットと記憶", summary: "アシスタントの名前・長い会話の自動圧縮・会話をまたぐ記憶", allowed: runs },
      { id: "research", label: "調査", summary: "Deep Research が集める根拠の量・かけてよい時間", allowed: runs },
      { id: "library", label: "資料（Knowledge）", summary: "資料の取り込みの品質・翻訳・検索に使うモデル", allowed: runs },
      { id: "dev", label: "開発（OpenCode）", summary: "OpenCode と AI アシスタントでの開発に使う設定です。", allowed: manageOrRuns },
      { id: "team", label: "AI チーム（Nexarch）", summary: "チームリーダーと役割の既定・同時に動かす数・上限で止まったときの動き", allowed: runs },
    ] },
  { id: "guard", group: "ai", label: "守りと費用", summary: "外の AI へ何を送ってよいか・守る資料・費用の上限を 1 枚で見渡します", icon: "shield",
    keywords: ["守り", "守る資料", "資料の区分", "判定シート", "規格", "未公開", "機密", "秘密", "プライバシー", "外部への送信", "送ってよい", "学習", "ZDR", "費用", "上限", "ドル", "予算", "残高", "月の上限", "1 日の上限"],
    allowed: manage },

  { id: "notifications", group: "system", label: "通知", summary: "通知チャンネルとアラートルール", icon: "bell",
    keywords: ["通知", "アラート", "Discord", "Slack", "メール", "Webhook", "CPU"], allowed: (can) => can("system.view") },
  { id: "gpu", group: "system", label: "GPU とファン", summary: "発熱を抑えるクロック・電圧、電力・静音、ファンの制御と温度", icon: "fan",
    keywords: ["GPU 設定", "GPU", "クロック", "周波数", "電圧", "アンダーボルト", "電力", "静音", "VRAM", "R9700", "ホットスポット", "温度管理", "ファン", "温度", "回転数", "PID", "カーブ", "CPU ファン"],
    allowed: (can) => can("settings.manage") || can("workflows.edit"),
    faces: [
      { id: "gpu", label: "性能と電力", summary: "発熱を抑えるクロック・電圧、電力・静音", allowed: (can) => can("settings.manage") || can("workflows.edit") },
      { id: "hardware", label: "ファンと温度", summary: "ファンの制御・温度の上限・Home に出す CPU ファン", allowed: manage },
    ] },
  // 2026-12-20 利用者「オプション機能が散乱してきたので、整理して。別のタブを作ってもいい」: 4 つの面に分けた。
  //   オプション機能＝導入する物（分類と状態で絞れる）／この PC の動き＝入・切だけの機械の設定／拡張機能／スキル。
  //   前の URL（/settings/features?tab=skills・?tab=extensions・/settings?extension=…）は pages/Settings.tsx が新しい面へ回す。
  { id: "features", group: "system", label: "機能と拡張", summary: "オプション機能の導入・更新、この PC の動き（サーバーモード・画面表示・リモートデスクトップ）、拡張機能、スキル", icon: "plugin",
    keywords: ["オプション機能", "アドオン", "拡張機能", "導入", "アンインストール", "OpenCode", "Maya", "Strata", "llama.cpp", "MediaForge", "SonicForge", "TaleForge", "スキル", "画面表示", "ディスプレイ", "gdm", "RAM を解放", "リモートデスクトップ", "RDP", "リモート", "自動更新", "サーバーモード"],
    allowed: manage,
    faces: [
      { id: "features", label: "オプション機能", summary: "あとから入れる機能・エンジン・道具です。分類と状態で絞り、札から導入・更新・入切・その機能の設定へ進めます。", allowed: manage },
      { id: "machine", label: "この PC の動き", summary: "この PC そのものの入・切です。サーバーモード（RAM を空ける）・画面表示・リモートデスクトップ。", allowed: manage },
      { id: "extensions", label: "拡張機能", summary: "manifest で足す拡張機能（Add-on）の導入・権限・状態です。", allowed: manage },
      { id: "skills", label: "スキル", summary: "AI に持たせるスキルの追加・更新・だれに使わせるかです。", allowed: manage },
    ] },
  { id: "users", group: "system", label: "ユーザーと権限", summary: "ユーザーの追加・ロール・権限", icon: "users",
    keywords: ["ユーザー", "ロール", "権限", "管理者", "アカウント追加"], allowed: (can) => can("users.manage") },
  { id: "system", group: "system", label: "更新とバックアップ", summary: "本体の更新・バックアップ・監査ログ", icon: "update",
    keywords: ["更新", "アップデート", "リリース", "バックアップ", "復元", "監査ログ", "ログ"], allowed: (can) => can("settings.manage") || can("audit.view") },
];

/** 前の URL → いまの面。古いリンク・ブックマークを切らない。
 *  2026-11-29: 操作性 → 表示と操作。2026-12-04: AI の記憶／AI アシスタント → 機能ごとの AI › チャットと記憶。
 *  （温度管理 hardware・推論の機械 nodes・RunPod runpod・開発 dev は、面の id としてそのまま生きている。） */
export const FACE_ALIASES: Record<string, FaceId> = { experience: "appearance", assistant: "usage", memory: "usage", chat: "usage", knowledge: "library", nexarch: "team", opencode: "dev", frontier: "cloud", privacy: "guard", cost: "guard" };

/** 2026-12-04 に名前か場所が変わった面。前の名前で来た人に「ここへ移りました」と 1 行で知らせる。 */
export const MOVED_FACES: Partial<Record<FaceId, { was: string; wasPath: string[] }>> = {
  usage: { was: "AI アシスタント", wasPath: ["memory", "assistant"] },
  nodes: { was: "推論の機械", wasPath: ["nodes"] },
  runpod: { was: "外部の GPU（RunPod）", wasPath: ["runpod"] },
  dev: { was: "開発（作業場）", wasPath: ["dev"] },
};

export interface ResolvedPlace { category: SettingsCategory; face: SettingsFace | null }

export function facesOf(category: SettingsCategory, can: Can): SettingsFace[] {
  return (category.faces ?? []).filter((f) => f.allowed(can));
}

/** URL の :section から、開くカテゴリと面を決める。権限の無い面は、同じカテゴリの最初に開ける面へ。 */
export function resolvePlace(raw: string | undefined, can: Can): ResolvedPlace | null {
  if (!raw) return null;
  const id = FACE_ALIASES[raw] ?? raw;
  for (const category of SETTINGS_CATEGORIES) {
    if (!category.allowed(can)) continue;
    const faces = facesOf(category, can);
    if (category.id === id) return { category, face: faces.find((f) => f.id === id) ?? faces[0] ?? null };
    if (category.faces?.some((f) => f.id === id)) return { category, face: faces.find((f) => f.id === id) ?? faces[0] ?? null };
  }
  return null;
}

/** 面の場所の書き方（「AI › 計算の場所 › 別の機械」）。 */
export function placeLabel(category: SettingsCategory, face?: SettingsFace | null): string {
  const group = SETTINGS_GROUPS.find((g) => g.id === category.group)!.label;
  return [group, category.label, ...(face && category.faces ? [face.label] : [])].join(" › ");
}

/* ───────── 検索の目録 ─────────
 * 項目ごとの 1 行。label は画面に出る名前、face は置き場所、anchor はその枠（あれば開いた後にそこまで送る）、
 * expert はエキスパートで開く項目（結果から開くとエキスパートを入にする）、was は前の名前・前の場所、
 * to は Settings の外の画面（Models・Knowledge・Nexarch）。 */
export interface SettingsItem {
  label: string;
  face?: FaceId;
  /** Settings の外にある設定の行き先。 */
  to?: string;
  /** to のときの画面の名前。 */
  screen?: string;
  anchor?: string;
  expert?: boolean;
  was?: string;
  keywords?: string[];
}

export const SETTINGS_ITEMS: SettingsItem[] = [
  // 自分と端末
  { label: "パスワードを変える", face: "account", keywords: ["パスワード", "password"] },
  { label: "二要素認証（TOTP）", face: "account", keywords: ["二要素", "2FA", "認証アプリ"] },
  { label: "顔認証・指紋・パスキー", face: "account", keywords: ["パスキー", "passkey", "Face ID", "生体"] },
  { label: "ログイン中の端末", face: "account", keywords: ["セッション", "ログアウト", "失効"] },
  { label: "コンパニオン機器（時計）の登録・診断", face: "companion", was: "アカウント › コンパニオン機器", keywords: ["組み付け", "コード", "StopWatch", "CoreS3", "腕時計"] },
  { label: "USB でつないで登録", face: "companion", keywords: ["USB", "Wi-Fi", "prov"] },
  { label: "時計のアプリ（目録・取り込み）", face: "companion", keywords: ["ChaosWatch", "ChaosHead", "SplashBox", "ランチャー", "Release", "取り込み"] },
  { label: "テーマ・アクセントカラー・OLED 完全黒", face: "appearance", keywords: ["ダーク", "ライト", "色", "見た目"] },
  { label: "画面の動き", face: "appearance", keywords: ["アニメーション", "動きを減らす"] },
  { label: "フリックでメニューを開閉・題名で先頭へ", face: "appearance", was: "操作性", keywords: ["スワイプ", "ジェスチャー", "読み上げ中は画面を消さない"] },
  { label: "Home のグラフの履歴", face: "appearance", keywords: ["ホーム", "期間", "分"] },
  { label: "メニューに出す項目・よく使う機能", face: "appearance", keywords: ["ナビゲーション", "隠す", "固定"] },
  { label: "切り分け用の目印", face: "appearance", anchor: "[data-testid='debug-flags']", expert: true, keywords: ["デバッグ", "marquee", "live"] },
  { label: "ニュースのチャンネル・ソース・表示", face: "news", keywords: ["RSS", "検索テーマ", "テロップ", "アーカイブ"] },
  { label: "日刊・週刊のまとめの時刻と重点", to: "/settings/news", screen: "ニュースと Noesis › 記事", keywords: ["日刊", "週刊", "今朝のまとめ", "重点", "時刻"] },
  { label: "ニュースの表示・好み（デザイン・関心・ミュート）", to: "/settings/news?tab=display", screen: "ニュースと Noesis › 表示と好み", keywords: ["デザイン", "おすすめ", "関心", "ミュート", "文字の大きさ"] },
  { label: "Noesis とつなぐ", to: "/settings/news?tab=hub", screen: "ニュースと Noesis › Noesis", keywords: ["Noesis", "ハブ", "QNAP", "同期", "指紋", "写し"] },

  // AI › AI を使う作業
  { label: "自動で動く AI の作業をまとめて止める", face: "aitasks", anchor: "[data-testid='ai-auto-power']", keywords: ["入り切り", "入切", "一括", "全部止める", "オフ"] },
  { label: "作業ごとの AI の入・切（会話・開発・調査・ニュースなど）", face: "aitasks", anchor: "[data-testid='ai-tasks']", keywords: ["入り切り", "入切", "OpenCode", "Nexarch", "Knowledge", "Add-on", "ワークフロー", "翻訳"] },
  { label: "ニュースに使うモデル（まとめ・下ごしらえ・一言要約）", face: "aitasks", anchor: "[data-testid='ai-usage-news']", was: "ニュース › LLM", keywords: ["LLM", "OpenRouter", "無料のモデル", "日刊", "下ごしらえ", "一言要約"] },
  { label: "メインの Noesis と、Noesis が使う AI（AONEXIS・OpenRouter）", face: "aitasks", anchor: "[data-testid='noesis-main']", keywords: ["Noesis", "メイン", "正本", "OpenRouter", "行き先", "モデル"] },

  // AI › モデル
  { label: "会話と画像を読むモデル（LLM / VLM）", face: "models", keywords: ["LLM", "VLM", "ロード", "登録", "GGUF", "量子化", "コンテキスト", "CTX", "思考", "reasoning", "KV", "VISION", "投機デコード"] },
  { label: "検索に使うモデル（埋め込み・並べ替え）", face: "models", keywords: ["Embed", "Reranker", "埋め込み", "reranker", "ruri"] },
  { label: "声のモデル（読み上げ・聞き取り）", face: "models", keywords: ["TTS", "ASR", "音声", "マイク", "雑音除去", "入力フィルター", "Parakeet", "Supertonic", "whisper"] },
  { label: "既定のランタイム・起動するモデル", to: "/models?settings=1", screen: "Models › LLM 共通設定", keywords: ["ランタイム", "llama.cpp", "Strata", "Radiance", "Maya", "既定"] },
  { label: "使っていないモデルを自動で止める", to: "/models?settings=1", screen: "Models › LLM 共通設定", was: "アイドル時に自動アンロード", keywords: ["アイドル", "自動アンロード", "自動停止"] },
  { label: "モデルの保存場所・載せ替え・VRAM マージン", to: "/models?settings=1", screen: "Models › LLM 共通設定", expert: true, keywords: ["保存場所", "載せ替え", "VRAM マージン", "同時にロード", "排他"] },

  // AI › 計算の場所
  { label: "この PC の GPU をアドオンへ譲る（画像・音楽の生成）", to: "/models?settings=1", screen: "Models › LLM 共通設定", was: "Add-on への GPU の譲り方", keywords: ["譲り方", "MediaForge", "SonicForge", "貸す"] },
  { label: "別の機械を登録する", face: "nodes", anchor: "[data-testid='inference-nodes']", was: "推論の機械", keywords: ["推論の機械", "ノード", "Mac mini", "ゲーム用 PC", "SteamOS", "Tailscale", "WireGuard", "宛先", "証明書のピン", "Wake-on-LAN", "起こす", "6 桁", "ペアリング", "つなぐ"] },
  { label: "モデルを他の機械へ公開する", face: "modelshare", anchor: "[data-testid='model-share']", keywords: ["モデルの共有", "公開", "ゲーム用 PC", "借りる", "curl", "LAN", "Tailscale", "8789", "読み取り専用", "非公開", "フォルダ"] },
  { label: "公開する根・除外・接続元・口", face: "modelshare", expert: true, keywords: ["根", "除外", "glob", "接続元", "CIDR", "allowed_peers"] },
  { label: "作業ごとにどの機械で動かすか（用途ごとの割り当て）", face: "placement", anchor: "[data-testid='usage-placement']", keywords: ["用途", "割り当て", "ゲーム用 PC", "この PC だけ", "優先", "だけ", "TaleForge", "Nexarch", "OpenCode", "Add-on", "作業ごと", "振り分け"] },
  { label: "チャットの主の機械", face: "nodes", keywords: ["主の機械", "優先"] },
  { label: "直近の振り分け", face: "nodes", expert: true, keywords: ["振り分け", "履歴"] },
  { label: "RunPod のお任せ・全部止める", face: "runpod", anchor: "[data-testid='runpod-summary']", keywords: ["RunPod", "お任せ", "緊急停止"] },
  { label: "RunPod の 1 日の上限・自動停止", face: "runpod", anchor: "[data-testid='runpod-settings']", keywords: ["上限", "ドル", "自動停止", "Pod", "冷えた起動"] },
  { label: "RunPod の Pod・endpoint を手動で作る・消す", face: "runpod", anchor: "[data-testid='runpod-manual']", expert: true, keywords: ["Serverless", "vLLM", "手動"] },
  { label: "クラウドの AI を使う（プロバイダ・使うモデル）", face: "cloud", was: "Models › Frontier", keywords: ["Frontier", "フロンティア", "OpenRouter", "OpenAI", "Anthropic", "Gemini", "クラウド", "残高"] },

  // AI › API キー
  { label: "クラウドの AI のキー", face: "keys", anchor: "#keys-ai", keywords: ["OpenRouter", "OpenAI", "Anthropic", "Gemini", "API キー"] },
  { label: "特許・論文の公開データのキー", face: "keys", anchor: "#keys-patent", keywords: ["EPO", "USPTO", "特許庁", "JPO"] },
  { label: "調査のキー（Reddit・フォーラム）", face: "keys", anchor: "#keys-research", keywords: ["Reddit", "Stack Exchange", "Discourse"] },
  { label: "RunPod のキー", face: "keys", anchor: "#keys-gpu", keywords: ["RunPod"] },
  { label: "開発のキー（OpenCode Zen）", face: "keys", anchor: "#keys-dev", keywords: ["OpenCode Zen", "無料のモデル"] },

  // AI › 機能ごとの AI
  { label: "アシスタントの名前", face: "usage", was: "AI アシスタント", keywords: ["表示名", "呼び名"] },
  { label: "会話の自動圧縮", face: "usage", was: "AI アシスタント", keywords: ["圧縮", "コンテキスト", "要約"] },
  { label: "圧縮を始める大きさ（割合・トークン）", face: "usage", expert: true, keywords: ["圧縮", "割合", "トークン"] },
  { label: "AI の記憶（覚えていること・承認待ち・すべて消す）", face: "usage", anchor: "[data-memory-section]", was: "AI の記憶", keywords: ["記憶", "メモリ", "覚える", "忘れる"] },
  { label: "Deep Research の上限（根拠の量・制限時間）", face: "research", was: "AI アシスタント › Deep Research の上限", keywords: ["Deep Research", "根拠", "制限時間"] },
  { label: "調査の動かし方（同時に使う本数・照合の時間・計画の確認）", face: "research", anchor: "[data-testid='research-limits']", was: "API キー › 調査 › 調べる量", keywords: ["検証", "照合", "同時", "計画"] },
  { label: "機械での読み取りを断っているサイトも読む（robots.txt）", face: "research", anchor: "[data-testid='web-reading']", keywords: ["robots.txt", "Web", "ページを読む", "ダウンロード", "URL から保存", "スクレイピング", "禁止"] },
  { label: "モデルごとに入れる量", face: "research", expert: true, keywords: ["コンテキスト", "予算", "RAG"] },
  { label: "資料の取り込みの品質（速い・標準・高品質・最高）", face: "library", keywords: ["取り込み", "品質", "PDF", "VLM", "表"] },
  { label: "資料の翻訳の順番待ち", face: "library", keywords: ["翻訳", "キュー", "待避"] },
  { label: "会話の調査を資料へ自動で入れる", face: "library", keywords: ["調査", "自動", "資料"] },
  { label: "役割とモデル・子エージェント", face: "dev", anchor: "#dev-roles", was: "OpenCode 設定", keywords: ["計画", "開発担当", "最終検証", "評価", "子のモデル"] },
  { label: "開発ワークフロー（箱・自動レビュー・道具）", face: "dev", anchor: "#dev-workflow", was: "OpenCode 設定", keywords: ["隔離", "Superpowers", "GitHub", "Context7", "精密調査", "画面の機械検査"] },
  { label: "接続先（LLM endpoint）", face: "dev", anchor: "#dev-connection", expert: true, keywords: ["URL"] },
  { label: "ディスクの下限と自動保存", face: "dev", anchor: "#dev-connection" },
  { label: "作業場の権限モード・画面の記録の容量", face: "dev", anchor: "#dev-workspace", was: "開発（作業場）", keywords: ["許可", "記録", "容量"] },
  { label: "AI チームの既定（チームリーダー・役割・保存先）", face: "team", keywords: ["Nexarch", "チームリーダー", "担い手", "役割", "既定"] },
  { label: "AI チームのアカウント・自動で戻す・再開の文言", face: "team", keywords: ["アカウント", "Claude", "Codex", "自動再開", "使用率"] },

  // AI › 守りと費用
  { label: "外の AI へ送ってよい機能", face: "guard", anchor: "[data-testid='guard-egress']", was: "Models › Frontier › 外部への送信", keywords: ["外部への送信", "送信", "OpenCode", "Workflow", "ニュース"] },
  { label: "送った内容の扱い（保存しない・学習に使わせない）", face: "guard", anchor: "[data-testid='guard-egress']", was: "Models › Frontier › データの扱い", keywords: ["ZDR", "学習", "保存しない", "データの扱い"] },
  { label: "守る資料（規格・未公開の特許・自分のアイデア）", face: "guard", anchor: "[data-testid='guard-protected']", keywords: ["判定シート", "規格", "未公開", "機密", "手元の AI だけ"] },
  { label: "資料の区分（公開・守る資料・自分の案件・AI 利用不可をカテゴリごとに変える）", face: "guard", anchor: "[data-testid='guard-categories']", keywords: ["公開", "非公開", "カテゴリ", "区分", "自分の案件", "AI 利用不可", "関所", "判定"] },
  { label: "費用の上限（クラウドの AI・RunPod）", face: "guard", anchor: "[data-testid='guard-cost']", keywords: ["月の上限", "1 日の上限", "ドル", "予算", "残高", "使用額"] },

  // この PC の管理
  { label: "通知チャンネル・アラートルール", face: "notifications", keywords: ["Discord", "Slack", "メール", "Webhook"] },
  { label: "GPU のクロック・電圧・電力・静音", face: "gpu", was: "GPU 設定", keywords: ["周波数", "アンダーボルト", "電力"] },
  { label: "ファンの制御・温度の上限", face: "hardware", was: "温度管理", keywords: ["ファン", "温度", "回転数", "カーブ"] },
  { label: "ファンの効き具合（Kp・Ti）", face: "hardware", expert: true, keywords: ["PID", "Kp", "Ti"] },
  { label: "オプション機能の導入・更新・自動更新", face: "features", keywords: ["アドオン", "導入", "毎日", "今すぐすべて更新", "まとめて導入"] },
  { label: "アプリ（MediaForge・SonicForge・TaleForge）の導入・更新", to: "/settings/features?kind=addon", screen: "機能と拡張 › オプション機能 › アプリ", keywords: ["拡張アプリ", "アドオン", "Add-on", "MediaForge", "SonicForge", "TaleForge", "画像", "音楽", "朗読"] },
  { label: "LLM ランタイム（llama.cpp・Strata・Maya・Radiance）の導入・更新", to: "/settings/features?kind=runtime", screen: "機能と拡張 › オプション機能 › ランタイム", keywords: ["ランタイム", "エンジン", "llama.cpp", "Strata", "Maya", "Radiance", "Sly-Radiance", "GPU", "セットアップ"] },
  { label: "OpenCode と開発の道具の導入・更新", to: "/settings/features?kind=opencode", screen: "機能と拡張 › オプション機能 › 開発", keywords: ["OpenCode", "Superpowers", "Adversarial Review", "Auto Advisor", "Playwright MCP", "Context7", "ast-grep", "プラグイン"] },
  { label: "AI の CLI（Claude Code・Codex・Gemini）・Android SDK・Lean の導入・更新", to: "/settings/features?kind=cli", screen: "機能と拡張 › オプション機能 › AI の CLI", keywords: ["Claude Code", "Codex", "Gemini", "CLI", "Nexarch", "Android SDK", "Lean", "形式検証", "箱の Playwright"] },
  { label: "音声のエンジン（Supertonic）の導入", to: "/settings/features?kind=speech", screen: "機能と拡張 › オプション機能 › 音声", keywords: ["TTS", "ASR", "音声合成", "Supertonic"] },
  { label: "検索と収集の道具（本文抽出・SearXNG・RustXNG・ブラウザ）の導入・更新", to: "/settings/features?kind=search", screen: "機能と拡張 › オプション機能 › 検索", keywords: ["resiliparse", "Protego", "robots.txt", "SearXNG", "RustXNG", "検索の窓口", "検索サイトの結果の画面も読む", "Chrome", "Playwright のブラウザ", "Web 収集", "OCR", "tesseract"] },
  { label: "その他の道具（ニュースの画像生成・下ごしらえ・アプリビルド・OS のパッケージ）の導入", to: "/settings/features?kind=tools", screen: "機能と拡張 › オプション機能 › 道具", keywords: ["ニュースの画像生成", "下ごしらえ", "CPU の LLM", "アプリビルド", "単一バイナリ", "PyInstaller", "gh", "zstd", "マザーボードのファン"] },
  { label: "サーバーモード（RAM を空ける）", face: "machine", anchor: "[data-server-mode]", was: "機能と拡張 › オプション機能", keywords: ["サーバーモード", "RAM", "デスクトップを止める", "推論 PC"] },
  { label: "画面表示（RAM の解放）", face: "machine", was: "機能と拡張 › オプション機能", keywords: ["画面表示", "ディスプレイ", "gdm", "gnome-shell", "RAM を解放"] },
  { label: "リモートデスクトップ", face: "machine", was: "機能と拡張 › オプション機能", keywords: ["RDP", "xrdp", "リモート"] },
  { label: "スキル（追加・更新）", face: "skills", was: "機能と拡張 › オプション機能のタブ", keywords: ["スキル", "推奨", "SKILL.md"] },
  { label: "拡張機能", face: "extensions", was: "機能と拡張 › オプション機能のタブ", keywords: ["拡張", "manifest", "権限", "Add-on"] },
  { label: "ユーザーの追加・ロール・権限", face: "users", keywords: ["管理者", "ロール"] },
  { label: "本体の更新・バックアップ", face: "system", keywords: ["アップデート", "リリース", "復元"] },
  { label: "監査ログ", face: "system", expert: true, keywords: ["ログ", "だれが"] },
];

export interface SearchHit { item: SettingsItem; category: SettingsCategory | null; face: SettingsFace | null; where: string; to: string; matched: string }

function norm(text: string): string {
  return text.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
}

/** 検索。語は空白で区切り、全部の語が（名前・前の名前・語・置き場所の名前の）どこかに当たる項目を返す。
 *  全角／半角・大文字／小文字・空白の有無は区別しない。名前に当たったものを先に並べる。 */
export function searchSettings(query: string, can: Can): SearchHit[] {
  const words = query.normalize("NFKC").toLowerCase().split(/\s+/).filter(Boolean).map(norm);
  if (words.length === 0) return [];
  const hits: (SearchHit & { rank: number })[] = [];
  for (const item of SETTINGS_ITEMS) {
    let category: SettingsCategory | null = null;
    let face: SettingsFace | null = null;
    let to = item.to ?? "";
    if (item.face) {
      const place = resolvePlace(item.face, can);
      // 権限が無くて別の面へ回された項目は出さない
      if (!place || (place.face ? place.face.id !== item.face : place.category.id !== item.face)) continue;
      ({ category, face } = place);
      if (!to) to = `/settings/${item.face}`;
    } else if (to.startsWith("/settings/")) {
      const place = resolvePlace(to.slice("/settings/".length).split("?")[0], can);
      if (!place) continue;
    } else if (to.startsWith("/models") && !(can("settings.manage") || can("workflows.run"))) continue;
    const where = category ? placeLabel(category, face) : (item.screen ?? "");
    const label = norm(item.label);
    const fields = [label, norm(item.was ?? ""), ...(item.keywords ?? []).map(norm), norm(where)];
    if (!words.every((w) => fields.some((f) => f.includes(w)))) continue;
    const inLabel = words.every((w) => label.includes(w));
    const matched = inLabel ? "" : (item.was && words.some((w) => norm(item.was!).includes(w)) ? `前の名前: ${item.was}`
      : (item.keywords ?? []).find((k) => words.some((w) => norm(k).includes(w))) ?? "");
    hits.push({ item, category, face, where, to, matched, rank: inLabel ? 0 : matched.startsWith("前の名前") ? 1 : 2 });
  }
  return hits.sort((a, b) => a.rank - b.rank);
}

/** 左の一覧の絞り込み（カテゴリの名前・説明・語・面の名前・その中の項目）。 */
export function categoryMatch(category: SettingsCategory, query: string, hits: SearchHit[]): { hit: boolean; word: string } {
  const q = norm(query);
  if (!q) return { hit: true, word: "" };
  if (norm(category.label).includes(q) || norm(category.summary).includes(q)) return { hit: true, word: "" };
  const face = category.faces?.find((f) => norm(f.label).includes(q));
  if (face) return { hit: true, word: face.label };
  const word = category.keywords.find((k) => norm(k).includes(q));
  if (word) return { hit: true, word };
  const inside = hits.find((h) => h.category?.id === category.id);
  return inside ? { hit: true, word: inside.item.label } : { hit: false, word: "" };
}
