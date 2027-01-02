/** 設定の地図（2026-12-26 利用者「設定の統廃合。分類や表示を整理整頓して、関連する設定を散りばめずに集めて」）。
 *
 * 設定は「まとまり › カテゴリ › 面 › 項目」の 4 段。カテゴリは左の一覧（携帯は横の札）、面はカテゴリの中の切り替え。
 * どちらも URL（/settings/<面の id>）を持つ。面の id は前から使っているものを残す（URL とブックマークが生きる）。
 *
 * 分けるのは「用事」で（設計 docs/design-settings-ux.md）。決まり:
 *   - 1 つの値に、変える部品は 1 つ。2 か所に出すなら同じ部品を使う。ほかの場所には、いまの値と行き先だけ。
 *   - 面を開いたら、その用事に要る物（入切・モデル・鍵の状態・上限）がそろっている。案内だけの面は作らない。
 *
 * 2027-01-02（docs/design-one-computer.md の段 2）: どこで動かすかは「おまかせ」。ふだん決めるのは「まかせ方」の 2 つだけで、
 * 前からある細かい面（早見表・仕事の配り方・別の機械）は、中身を変えずに、その下の「くわしく」へ移した（面の id と URL は前のまま）。
 *
 * ここに書くのは場所と名前と検索の語だけ。中身（部品）は pages/Settings.tsx が面の id で選ぶ。
 * 名前を変えた・場所を移した項目は、前の名前を `was` に残す（検索で前の名前からも辿れる・移った先で知らせる）。 */

export type Can = (permission: string) => boolean;
export type GroupId = "personal" | "ai" | "system";
export type CategoryId = "account" | "appearance" | "companion" | "prefs" | "aitasks" | "models" | "guard" | "news" | "gpu" | "notifications" | "features" | "system";
export type FaceId = CategoryId | "ai-map" | "usage" | "research" | "library" | "dev" | "team" | "nodes" | "placement" | "runpod" | "cloud" | "modelshare" | "keys"
  | "hardware" | "machine" | "schedule" | "extensions" | "skills" | "users";
export type IconName = "switches" | "user" | "palette" | "news" | "sparkle" | "chip" | "key" | "chat" | "shield" | "bell" | "fan" | "plugin" | "users" | "update" | "watch" | "dial";

export interface SettingsFace {
  id: FaceId;
  label: string;
  /** 面の題名の下に出す 1 行。 */
  summary: string;
  allowed: (can: Can) => boolean;
  /** 「くわしく」の面。ふだんは札に並べず、カテゴリの最初の面（まかせ方）の下の一覧から開く。 */
  detail?: boolean;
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
  /** 面が 2 つ以上あるカテゴリだけ。カテゴリの id と同じ id の面が、カテゴリの URL で開く面
   *  （AI の使い方だけは、最初の面が早見表 ai-map で、/settings/aitasks は今までどおり入り切りを開く）。 */
  faces?: SettingsFace[];
}

export const SETTINGS_GROUPS: { id: GroupId; label: string }[] = [
  { id: "personal", label: "自分" },
  { id: "ai", label: "AI とニュース" },
  { id: "system", label: "この機械" },
];

const manage: SettingsFace["allowed"] = (can) => can("settings.manage");
const runs: SettingsFace["allowed"] = (can) => can("workflows.run");
const manageOrRuns: SettingsFace["allowed"] = (can) => can("settings.manage") || can("workflows.run");
const gpuTuning: SettingsFace["allowed"] = (can) => can("settings.manage") || can("workflows.edit");
const everyone: SettingsFace["allowed"] = () => true;

export const SETTINGS_CATEGORIES: SettingsCategory[] = [
  { id: "account", group: "personal", label: "アカウント", summary: "パスワード・二要素認証・パスキー・ログイン中の端末", icon: "user",
    keywords: ["パスワード", "二要素", "TOTP", "パスキー", "顔認証", "指紋", "セッション", "ログアウト", "端末"], allowed: everyone },
  { id: "appearance", group: "personal", label: "表示と操作", summary: "テーマ・色・画面の動き・フリックなどの操作・ホーム・メニューに出す項目", icon: "palette",
    keywords: ["履歴", "グラフ", "Home", "ホーム", "祝い", "試験の失敗", "分", "テーマ", "ダーク", "ライト", "アクセント", "色", "OLED", "動き", "アニメーション", "ナビゲーション", "モバイル", "メニュー", "表示", "非表示", "隠す",
      "操作性", "フリック", "スワイプ", "ジェスチャー", "画面を消さない", "スリープ", "消灯", "読み上げ", "先頭", "スクロール", "便利", "よく使う機能", "切り分け"], allowed: everyone },
  { id: "companion", group: "personal", label: "時計", summary: "時計（StopWatch・CoreS3）などの機器の登録・USB での登録・診断・時計のアプリ", icon: "watch",
    keywords: ["コンパニオン", "StopWatch", "CoreS3", "M5Stack", "腕時計", "時計", "機器", "組み付け", "USB", "ランチャー", "ChaosWatch", "ChaosHead", "SplashBox", "ファームウェア"],
    allowed: runs },

  { id: "prefs", group: "ai", label: "まかせ方", summary: "どこで・どのモデルで動かすかは、おまかせです。決めるのは 2 つだけ。前に決めた細かい設定は「くわしく」に、そのまま残っています", icon: "dial",
    keywords: ["おまかせ", "まかせ方", "休んでいる機械", "起こす", "起こさない", "聞いてから", "家の外の AI", "外の AI", "自分で決めた物", "おまかせに戻す", "くわしく", "寝ている", "スリープ",
      "早見表", "サマリー", "一覧", "配線", "どこで動く", "機械", "配り方", "分散", "並列", "割り当て", "推論", "ノード", "Mac", "ゲーム用 PC", "SteamOS", "振り分け", "LAN", "Tailscale", "WireGuard", "電源", "控え", "貸す"],
    allowed: manageOrRuns,
    faces: [
      { id: "prefs", label: "まかせ方", summary: "", allowed: manageOrRuns },
      { id: "ai-map", label: "早見表", summary: "どの仕事が、いま頼むとどこで・どのモデルで動くかの一覧", allowed: manage, detail: true },
      { id: "placement", label: "仕事の配り方", summary: "AI・画像と音楽・AI チーム・試験・コマンドを、どの機械で動かすか。自動か、自分で決めるか", allowed: manage, detail: true },
      { id: "nodes", label: "別の機械", summary: "仕事を任せられる別の機械（Mac mini・ゲーム用 PC など）の登録・状態・電源と、ほかの機械へ貸す許可", allowed: manage, detail: true },
    ] },
  { id: "aitasks", group: "ai", label: "AI の使い方", summary: "作業ごとの AI の入・切とモデル、会話・調査・資料・開発・AI チームの使い方", icon: "switches",
    keywords: ["フロンティア", "OpenRouter", "Claude Code", "Codex", "RunPod", "入り切り", "入切", "オン", "オフ", "止める", "まとめて", "自動", "作業", "機械", "割り当て", "ニュース", "日刊", "週刊", "下ごしらえ", "一言要約", "Noesis", "メイン", "翻訳",
      "AI アシスタント", "AI の記憶", "記憶", "メモリ", "名前", "圧縮", "Deep Research", "調査", "根拠", "Knowledge", "資料", "取り込み", "品質", "開発", "OpenCode", "役割", "隔離", "権限", "Nexarch", "AI チーム", "チームリーダー", "担い手", "LLM"],
    allowed: manageOrRuns,
    faces: [
      { id: "aitasks", label: "入り切り", summary: "作業ごとの AI の入・切とモデル。動かす機械も見渡せます。", allowed: manage },
      { id: "usage", label: "チャットと記憶", summary: "アシスタントの名前・長い会話の自動圧縮・会話をまたぐ記憶", allowed: runs },
      { id: "research", label: "調査", summary: "Deep Research が集める根拠の量・かけてよい時間・読み取りの決まり", allowed: runs },
      { id: "library", label: "資料", summary: "資料（Knowledge）の取り込みの品質・翻訳の待ち・調査の自動保存", allowed: runs },
      { id: "dev", label: "開発", summary: "OpenCode と AI アシスタントでの開発に使う設定です。", allowed: manageOrRuns },
      { id: "team", label: "AI チーム", summary: "新しいチームの既定（進め方・守り・担い手・上限）と、アカウント", allowed: runs },
    ] },
  { id: "models", group: "ai", label: "AI を動かす場所", summary: "この機械のモデルと動かし方・外部の GPU・クラウドの AI・モデルの共有", icon: "chip",
    keywords: ["モデル", "LLM", "VLM", "Embed", "Reranker", "埋め込み", "並べ替え", "TTS", "ASR", "声", "音声", "ランタイム", "llama.cpp", "Strata", "Radiance", "Maya", "コンテキスト", "思考", "量子化", "自動で止める", "アンロード",
      "計算", "場所", "GPU", "推論", "機械", "配り方", "分散", "並列", "割り当て", "ノード", "Mac", "ゲーム用 PC", "SteamOS", "振り分け", "LAN", "Tailscale", "WireGuard", "RunPod", "ランポッド", "Pod", "Serverless", "クラウド", "Frontier", "フロンティア", "OpenRouter", "ゲートウェイ", "VRAM", "モデルの共有"],
    allowed: manageOrRuns,
    faces: [
      { id: "models", label: "この機械", summary: "この機械のモデルと、起動と停止・GPU の譲り方の決まりです。", allowed: manageOrRuns },
      { id: "runpod", label: "外部の GPU", summary: "RunPod の API キー・1 日の上限・使わない Pod の自動停止", allowed: manage },
      { id: "cloud", label: "クラウドの AI", summary: "OpenRouter など、外の会社の AI のプロバイダ・モデル・上限・送ってよい機能", allowed: manage },
      { id: "modelshare", label: "モデルの共有", summary: "この機械のモデルのフォルダを、家の LAN と Tailscale の中だけに読み取り専用で公開する", allowed: manage },
    ] },
  { id: "guard", group: "ai", label: "鍵・守り・費用", summary: "外の AI へ何を送ってよいか・守る資料・費用の上限と、外のサービスの鍵", icon: "shield",
    keywords: ["守り", "守る資料", "資料の区分", "判定シート", "規格", "未公開", "機密", "秘密", "プライバシー", "外部への送信", "送ってよい", "学習", "ZDR", "費用", "上限", "ドル", "予算", "残高", "月の上限", "1 日の上限",
      "キー", "API", "鍵", "RunPod", "OpenRouter", "OpenAI", "Anthropic", "Gemini", "EPO", "USPTO", "特許庁", "JPO", "トークン", "Reddit", "Stack Exchange", "フォーラム", "OpenCode Zen"],
    allowed: manage,
    faces: [
      { id: "guard", label: "守りと費用", summary: "外の AI へ何を送ってよいか・守る資料・費用の上限を 1 枚で見渡します", allowed: manage },
      { id: "keys", label: "API キー", summary: "外のサービスへつなぐ鍵。クラウドの AI・特許の公開データ・調査・外部の GPU・開発", allowed: manage },
    ] },
  { id: "news", group: "ai", label: "ニュースと Noesis", summary: "チャンネル・取得先・表示と好み・記事をためる・Noesis とのつなぎ", icon: "news",
    keywords: ["ニュース", "チャンネル", "検索テーマ", "RSS", "ソース", "放送局", "紙面", "コンパクト", "テロップ", "ON AIR", "ミュート", "おすすめ", "アーカイブ", "書き出し", "Google ニュース", "Noesis", "出どころ"], allowed: everyone },

  { id: "gpu", group: "system", label: "静かさと電力", summary: "発熱を抑えるクロックと電力・ファン・サーバーモードと画面", icon: "fan",
    keywords: ["GPU 設定", "GPU", "クロック", "周波数", "電圧", "アンダーボルト", "電力", "静音", "静か", "休ませる", "R9700", "ホットスポット", "温度管理", "ファン", "温度", "回転数", "PID", "カーブ", "CPU ファン",
      "サーバーモード", "画面表示", "ディスプレイ", "gdm", "RAM を解放", "リモートデスクトップ", "RDP", "リモート"],
    allowed: gpuTuning,
    faces: [
      { id: "gpu", label: "性能と電力", summary: "発熱を抑えるクロック・電圧、電力・静音", allowed: gpuTuning },
      { id: "hardware", label: "ファンと温度", summary: "ファンの制御・温度の上限・Home に出す CPU ファン", allowed: manage },
      { id: "machine", label: "サーバーモードと画面", summary: "この機械そのものの入・切です。サーバーモード（RAM を空ける）・画面表示・リモートデスクトップ。", allowed: manage },
    ] },
  { id: "notifications", group: "system", label: "予定と通知", summary: "決まった時刻に動くもの（自動の更新・まとめ・お休み）と、通知", icon: "bell",
    keywords: ["予定", "時刻", "自動", "自動更新", "日刊", "週刊", "取得しない時間帯", "夜", "お休み", "通知", "アラート", "Discord", "Slack", "メール", "Webhook", "CPU"], allowed: everyone,
    faces: [
      // 時刻の行は、行ごとに前と同じ権限で出し分ける（features/settings/ScheduleSettings.tsx）。
      { id: "schedule", label: "自動の予定", summary: "決まった時刻に動くもの・止まるものを 1 日の帯で見て、ここで変えます。", allowed: everyone },
      { id: "notifications", label: "通知", summary: "通知を受ける端末・通知の種類・通知先とアラートルール", allowed: (can) => can("system.view") },
    ] },
  { id: "features", group: "system", label: "機能と拡張", summary: "オプション機能の導入・更新、拡張機能、スキル", icon: "plugin",
    keywords: ["オプション機能", "アドオン", "拡張機能", "導入", "アンインストール", "OpenCode", "Maya", "Strata", "llama.cpp", "MediaForge", "SonicForge", "TaleForge", "スキル"],
    allowed: manage,
    faces: [
      { id: "features", label: "オプション機能", summary: "あとから入れる機能・エンジン・道具です。分類と状態で絞り、札から導入・更新・入切・その機能の設定へ進めます。", allowed: manage },
      { id: "extensions", label: "拡張機能", summary: "manifest で足す拡張機能（Add-on）の導入・権限・状態です。", allowed: manage },
      { id: "skills", label: "スキル", summary: "AI に持たせるスキルの追加・更新・だれに使わせるかです。", allowed: manage },
    ] },
  { id: "system", group: "system", label: "更新と管理", summary: "本体の更新・バックアップ・監査ログ・ユーザーと権限", icon: "update",
    keywords: ["更新", "アップデート", "リリース", "バックアップ", "復元", "監査ログ", "ログ", "ユーザー", "ロール", "権限", "管理者", "アカウント追加"],
    allowed: (can) => can("settings.manage") || can("audit.view") || can("users.manage"),
    faces: [
      { id: "system", label: "更新とバックアップ", summary: "本体の更新・バックアップ・監査ログ", allowed: (can) => can("settings.manage") || can("audit.view") },
      { id: "users", label: "ユーザーと権限", summary: "ユーザーの追加・ロール・権限", allowed: (can) => can("users.manage") },
    ] },
];

/** 前の URL → いまの面。古いリンク・ブックマークを切らない（面の id が今も同じものは、ここに書かなくても開ける）。
 *  2026-11-29: 操作性 → 表示と操作。2026-12-04: AI の記憶／AI アシスタント → チャットと記憶。
 *  2026-12-26: 計算の場所 → AI を動かす場所の「この機械」（2026-12-28 までの名前は「この PC」）。2026-12-28: 用途ごとの割り当て（placement）→ 同じ URL の「仕事の配り方」。
 *  2027-01-02: 早見表（ai-map）・仕事の配り方（placement）・別の機械（nodes）は「まかせ方 › くわしく」へ。面の id は同じなので、前の URL はそのまま開く。 */
export const FACE_ALIASES: Record<string, FaceId> = { experience: "appearance", assistant: "usage", memory: "usage", chat: "usage", knowledge: "library", nexarch: "team", opencode: "dev", frontier: "cloud", privacy: "guard", cost: "guard", compute: "models" };

/** 名前か場所が変わった面。前の URL で来た人に「ここへ移りました」と 1 行で知らせる。quiet は面の説明の「前の名前」を出さない。 */
export const MOVED_FACES: Partial<Record<FaceId, { was: string; wasPath: string[]; quiet?: boolean }>> = {
  usage: { was: "AI アシスタント", wasPath: ["memory", "assistant"] },
  nodes: { was: "推論の機械", wasPath: ["nodes"] },
  runpod: { was: "外部の GPU（RunPod）", wasPath: ["runpod"] },
  dev: { was: "開発（作業場）", wasPath: ["dev"] },
  models: { was: "計算の場所", wasPath: ["compute"], quiet: true },
};

export interface ResolvedPlace { category: SettingsCategory; face: SettingsFace | null }

/** Mac には調整できる GPU・ファンが無いので、一覧・検索・Ctrl+K のどれにも出さない面（サーバーモードと画面は残る）。 */
const NOT_ON_MAC: ReadonlySet<FaceId> = new Set<FaceId>(["gpu", "hardware"]);

export function facesOf(category: SettingsCategory, can: Can, mac = false): SettingsFace[] {
  return (category.faces ?? []).filter((f) => f.allowed(can) && !(mac && NOT_ON_MAC.has(f.id)));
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

/** 「くわしく」の面の集まりの名前。 */
export const DETAIL_LABEL = "くわしく";

/** 面の場所の書き方（「AI とニュース › まかせ方 › くわしく › 別の機械」）。カテゴリと同じ名前の面は、2 度は書かない。 */
export function placeLabel(category: SettingsCategory, face?: SettingsFace | null): string {
  const group = SETTINGS_GROUPS.find((g) => g.id === category.group)!.label;
  return [group, category.label, ...(face && category.faces && face.label !== category.label ? [...(face.detail ? [DETAIL_LABEL] : []), face.label] : [])].join(" › ");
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
  /** 面の権限より狭い項目（面が誰にでも開くとき、行ごとに出し分ける分）。 */
  allowed?: (can: Can) => boolean;
}

export const SETTINGS_ITEMS: SettingsItem[] = [
  // 自分
  { label: "パスワードを変える", face: "account", keywords: ["パスワード", "password"] },
  { label: "二要素認証（TOTP）", face: "account", keywords: ["二要素", "2FA", "認証アプリ"] },
  { label: "顔認証・指紋・パスキー", face: "account", keywords: ["パスキー", "passkey", "Face ID", "生体"] },
  { label: "ログイン中の端末", face: "account", keywords: ["セッション", "ログアウト", "失効"] },
  { label: "テーマ・アクセントカラー・OLED 完全黒", face: "appearance", keywords: ["ダーク", "ライト", "色", "見た目"] },
  { label: "画面の動き", face: "appearance", keywords: ["アニメーション", "動きを減らす"] },
  { label: "フリックでメニューを開閉・題名で先頭へ", face: "appearance", was: "操作性", keywords: ["スワイプ", "ジェスチャー", "読み上げ中は画面を消さない"] },
  { label: "Home のグラフの履歴", face: "appearance", keywords: ["ホーム", "期間", "分"] },
  { label: "ホームの祝い・試験の失敗をホームに出す", face: "appearance", anchor: "[data-testid='home-look-settings']", keywords: ["ホーム", "Home", "要対応", "テスト", "粒"] },
  { label: "メニューに出す項目・よく使う機能", face: "appearance", keywords: ["ナビゲーション", "隠す", "固定"] },
  { label: "不具合の切り分けの目印", face: "appearance", anchor: "[data-testid='debug-flags']", expert: true, was: "切り分け用の目印", keywords: ["デバッグ", "marquee", "live"] },
  { label: "コンパニオン機器（時計）の登録・診断", face: "companion", was: "アカウント › コンパニオン機器", keywords: ["組み付け", "コード", "StopWatch", "CoreS3", "腕時計"] },
  { label: "USB でつないで登録", face: "companion", keywords: ["USB", "Wi-Fi", "prov"] },
  { label: "時計のアプリ（目録・取り込み）", face: "companion", keywords: ["ChaosWatch", "ChaosHead", "SplashBox", "ランチャー", "Release", "取り込み"] },

  // まかせ方
  { label: "休んでいる機械を起こすか（自動で起こす・聞いてから・起こさない）", face: "prefs", anchor: "[data-pref='wake']", was: "寝ている機械を起こして使う・寝ていたら自動で起こす", keywords: ["起こす", "寝ている", "スリープ", "Wake-on-LAN", "自動", "重い仕事"] },
  { label: "家の外の AI を使うか（使わない・聞いてから・上限まで自動）", face: "prefs", anchor: "[data-testid='prefs']", keywords: ["外の AI", "クラウド", "RunPod", "OpenRouter", "外部", "送る", "上限", "お任せ", "外部への送信"] },
  { label: "自分で決めた物（前に決めた指定を見る・おまかせに戻す）", face: "prefs", anchor: "[data-testid='pins']", allowed: manage, keywords: ["指定", "割り当て", "戻す", "既定", "おまかせ", "固定"] },

  // まかせ方 › くわしく › 早見表
  { label: "AI の早見表（どの作業が、どのモデル・どの機械で動くか）", face: "ai-map", anchor: "[data-testid='ai-map-table']", keywords: ["早見表", "サマリー", "まとめ", "表", "一覧", "割り当て", "LLM", "モデル", "OpenCode", "AI アシスタント", "Nexarch", "OpenRouter", "フロンティア", "Claude", "Codex", "RunPod", "次の候補", "自動", "指定"] },
  { label: "場所ごとに、頼っている作業を見る（推論 PC を止めると何が止まるか）", face: "ai-map", anchor: "[data-testid='ai-map-places']", keywords: ["絞る", "推論 PC", "ゲーム PC", "この機械", "止まる", "ここだけ", "寝ている", "別の機械"] },
  { label: "確かめる AI の設定（鍵が無い・休んでいる機械だけの指定・切）", face: "ai-map", anchor: "[data-testid='ai-map-check']", keywords: ["確かめる", "鍵が無い", "休んでいる", "寝ている", "使えない", "要対応"] },

  // AI の使い方 › 入り切り
  { label: "自動で動く AI の作業をまとめて止める", face: "aitasks", anchor: "[data-testid='ai-auto-power']", was: "AI を使う作業", keywords: ["入り切り", "入切", "一括", "全部止める", "オフ"] },
  { label: "作業ごとの AI の入・切（会話・開発・調査・ニュースなど）", face: "aitasks", anchor: "[data-testid='ai-tasks']", was: "AI を使う作業", keywords: ["入り切り", "入切", "OpenCode", "Nexarch", "Knowledge", "Add-on", "ワークフロー", "翻訳"] },
  { label: "ニュースに使うモデル（まとめ・下ごしらえ・一言要約）", face: "aitasks", anchor: "[data-testid='ai-usage-news']", was: "ニュース › LLM", keywords: ["LLM", "OpenRouter", "無料のモデル", "日刊", "下ごしらえ", "一言要約"] },
  { label: "メインの Noesis と、Noesis が使う AI（AONEXIS・OpenRouter）", face: "aitasks", anchor: "[data-testid='noesis-main']", was: "AI を使う作業", keywords: ["Noesis", "メイン", "正本", "OpenRouter", "行き先", "モデル", "鍵を渡す"] },

  // AI の使い方 › ほかの面
  { label: "アシスタントの名前", face: "usage", was: "AI アシスタント・機能ごとの AI", keywords: ["表示名", "呼び名"] },
  { label: "会話の自動圧縮", face: "usage", was: "AI アシスタント・機能ごとの AI", keywords: ["圧縮", "コンテキスト", "要約"] },
  { label: "圧縮を始める大きさ（割合・トークン）", face: "usage", expert: true, was: "機能ごとの AI", keywords: ["圧縮", "割合", "トークン"] },
  { label: "AI の記憶（覚えていること・承認待ち・すべて消す）", face: "usage", anchor: "[data-memory-section]", was: "AI の記憶・機能ごとの AI", keywords: ["記憶", "メモリ", "覚える", "忘れる"] },
  { label: "Deep Research の上限（根拠の量・制限時間）", face: "research", was: "AI アシスタント › Deep Research の上限・機能ごとの AI", keywords: ["Deep Research", "根拠", "制限時間"] },
  { label: "調査の動かし方（同時に使う本数・照合の時間・計画の確認）", face: "research", anchor: "[data-testid='research-limits']", was: "API キー › 調査 › 調べる量・機能ごとの AI", keywords: ["検証", "照合", "同時", "計画"] },
  { label: "機械での読み取りを断っているサイトも読む（robots.txt）", face: "research", anchor: "[data-testid='web-reading']", was: "機能ごとの AI", keywords: ["robots.txt", "Web", "ページを読む", "ダウンロード", "URL から保存", "スクレイピング", "禁止"] },
  { label: "モデルごとに入れる量", face: "research", expert: true, was: "機能ごとの AI", keywords: ["コンテキスト", "予算", "RAG"] },
  { label: "資料の取り込みの品質（速い・標準・高品質・最高）", face: "library", anchor: "[data-testid='usage-library']", was: "機能ごとの AI", keywords: ["取り込み", "品質", "PDF", "VLM", "表"] },
  { label: "資料の翻訳の順番待ち", face: "library", anchor: "[data-testid='library-translate']", was: "機能ごとの AI", keywords: ["翻訳", "キュー", "待避"] },
  { label: "会話の調査を資料へ自動で入れる", face: "library", anchor: "[data-testid='usage-library']", was: "機能ごとの AI", keywords: ["調査", "自動", "資料"] },
  { label: "役割とモデル・子エージェント", face: "dev", anchor: "#dev-roles", was: "OpenCode 設定・機能ごとの AI", keywords: ["計画", "開発担当", "最終検証", "評価", "子のモデル"] },
  { label: "開発ワークフロー（箱・自動レビュー・道具）", face: "dev", anchor: "#dev-workflow", was: "OpenCode 設定・機能ごとの AI", keywords: ["隔離", "Superpowers", "GitHub", "Context7", "精密調査", "画面の機械検査"] },
  { label: "接続先（LLM endpoint）", face: "dev", anchor: "#dev-connection", expert: true, was: "機能ごとの AI", keywords: ["URL"] },
  { label: "ディスクの下限と自動保存", face: "dev", anchor: "#dev-connection", was: "機能ごとの AI" },
  { label: "作業場の権限モード・画面の記録の容量", face: "dev", anchor: "#dev-workspace", was: "開発（作業場）・機能ごとの AI", keywords: ["許可", "記録", "容量"] },
  { label: "AI チームの既定（チームリーダー・役割・保存先）", face: "team", was: "機能ごとの AI", keywords: ["Nexarch", "チームリーダー", "担い手", "役割", "既定"] },
  { label: "AI チームの全体の既定（聞かずに進める・Web の調査・通知・同時並列・スウォーム）", face: "team", was: "Nexarch の設定", keywords: ["Nexarch", "自律", "閉じたチーム", "git init", "引き継ぐ", "並列", "上限"] },
  { label: "AI チームのアカウント・自動で戻す・再開の文言", face: "team", was: "機能ごとの AI", keywords: ["アカウント", "Claude", "Codex", "自動再開", "使用率"] },

  // AI を動かす場所（別の機械・仕事の配り方の項目は「まかせ方 › くわしく」にある）
  { label: "会話と画像を読むモデル（LLM / VLM）", face: "models", was: "AI › モデル", keywords: ["LLM", "VLM", "ロード", "登録", "GGUF", "量子化", "コンテキスト", "CTX", "思考", "reasoning", "KV", "VISION", "投機デコード"] },
  { label: "検索に使うモデル（埋め込み・並べ替え）", face: "models", was: "AI › モデル", keywords: ["Embed", "Reranker", "埋め込み", "reranker", "ruri"] },
  { label: "声のモデル（読み上げ・聞き取り）", face: "models", was: "AI › モデル", keywords: ["TTS", "ASR", "音声", "マイク", "雑音除去", "入力フィルター", "Parakeet", "Supertonic", "whisper"] },
  { label: "既定のランタイム・起動するモデル", face: "models", anchor: "[data-testid='llm-common']", was: "Models › LLM 共通設定", keywords: ["ランタイム", "llama.cpp", "Strata", "Radiance", "Maya", "既定"] },
  { label: "使っていないモデルを自動で止める", face: "models", anchor: "[data-testid='llm-common']", was: "アイドル時に自動アンロード・Models › LLM 共通設定", keywords: ["アイドル", "自動アンロード", "自動停止"] },
  { label: "モデルの保存場所・載せ替え・VRAM マージン", face: "models", anchor: "[data-testid='llm-common']", expert: true, was: "Models › LLM 共通設定", keywords: ["保存場所", "載せ替え", "VRAM マージン", "同時にロード", "排他"] },
  { label: "この機械の GPU をアドオンへ譲る（画像・音楽の生成）", face: "models", anchor: "[data-testid='llm-common']", was: "Add-on への GPU の譲り方・Models › LLM 共通設定", keywords: ["譲り方", "MediaForge", "SonicForge", "貸す"] },
  { label: "別の機械を登録する", face: "nodes", anchor: "[data-testid='inference-nodes']", was: "推論の機械", keywords: ["推論の機械", "ノード", "Mac mini", "ゲーム用 PC", "SteamOS", "Tailscale", "WireGuard", "宛先", "証明書のピン", "6 桁", "ペアリング", "つなぐ"] },
  { label: "この機械を、ほかの AONEXIS につながせる（6 桁の番号を出す）", face: "nodes", anchor: "[data-testid='link-offer']", keywords: ["つなぐ", "6 桁", "ペアリング", "司令塔", "推論 PC", "接続"] },
  { label: "別の機械を起こす・眠らせる・電源を切る（Wake-on-LAN・使っていないとき）", face: "nodes", anchor: "[data-node-power]", expert: true,
    keywords: ["電源", "シャットダウン", "サスペンド", "スリープ", "寝かせる", "再起動", "WOL", "Wake on LAN", "起こし方", "自動で止める", "SwitchBot", "家のハブ", "推論 PC", "ゲーム用 PC"] },
  { label: "機械の状態・この機械の名前", face: "nodes", anchor: "[data-testid='machine-ledger']", was: "計算の場所 › 用途ごとの割り当て", keywords: ["台帳", "枠", "応答", "名前"] },
  { label: "この機械の Add-on・チームをほかの機械へ貸す（許可・貸す物・取り消し）", face: "nodes", anchor: "[data-testid='addon-lending']", keywords: ["貸す", "借りる", "Add-on", "アドオン", "MediaForge", "SonicForge", "Nexarch", "チーム", "司令塔", "確認の番号", "許可"] },
  { label: "控えと交代（写しを置く・こちらを表にする・戻す・取り残された会話）", face: "nodes", anchor: "[data-testid='standby']", keywords: ["控え", "ミラー", "交代", "写し", "バックアップ", "司令塔", "引き継ぐ", "取り残された会話", "複製"] },
  { label: "直近の振り分け", face: "nodes", expert: true, was: "計算の場所", keywords: ["振り分け", "履歴"] },
  { label: "仕事ごとに、どこで動かすか（自動・この機械・別の機械・何台で）", face: "placement", anchor: "[data-testid='placement-kinds']", keywords: ["配り方", "分散", "並列", "並べて", "1 台で", "自動", "推論 PC", "試験", "確認", "コマンド", "Nexarch", "チーム", "寝ている機械を起こす"] },
  { label: "会話をどの機械で動かすか", face: "placement", anchor: "[data-placement-kind='llm']", was: "チャットの主の機械", keywords: ["主の機械", "優先", "チャット", "AI"] },
  { label: "使える機械の様子（枠の空き・メモリ・任せられること）", face: "placement", anchor: "[data-testid='placement-machines']", keywords: ["空き", "負荷", "メモリ", "許可", "起きている"] },
  { label: "作業ごとに動かす機械", face: "placement", anchor: "[data-testid='usage-placement']", was: "入り切り・用途ごとの割り当て", keywords: ["用途", "割り当て", "ゲーム用 PC", "この機械だけ", "この PC だけ", "優先", "だけ", "TaleForge", "Nexarch", "OpenCode", "Add-on", "作業ごと", "振り分け"] },
  { label: "ほかの機械を使う（許可を頼む・Add-on を選ぶ）", face: "placement", anchor: "[data-testid='placement-machines']", was: "ほかの機械の Add-on を使う", keywords: ["借りる", "推論 PC", "別の機械", "許可", "番号", "頼み直す", "チーム", "コマンド", "MediaForge", "SonicForge"] },
  { label: "RunPod のお任せ・全部止める", face: "runpod", anchor: "[data-testid='runpod-summary']", was: "計算の場所", keywords: ["RunPod", "お任せ", "緊急停止"] },
  { label: "RunPod の 1 日の上限・自動停止", face: "runpod", anchor: "[data-testid='runpod-settings']", was: "計算の場所", keywords: ["上限", "ドル", "自動停止", "Pod", "冷えた起動"] },
  { label: "RunPod の Pod・endpoint を手動で作る・消す", face: "runpod", anchor: "[data-testid='runpod-manual']", expert: true, was: "計算の場所", keywords: ["Serverless", "vLLM", "手動"] },
  { label: "クラウドの AI を使う（プロバイダ・使うモデル・月の上限・送ってよい機能）", face: "cloud", was: "Models › Frontier", keywords: ["Frontier", "フロンティア", "OpenRouter", "OpenAI", "Anthropic", "Gemini", "クラウド", "残高"] },
  { label: "モデルを他の機械へ公開する", face: "modelshare", anchor: "[data-testid='model-share']", was: "計算の場所", keywords: ["モデルの共有", "公開", "ゲーム用 PC", "借りる", "curl", "LAN", "Tailscale", "8789", "読み取り専用", "非公開", "フォルダ"] },
  { label: "公開するフォルダの場所・除く物・つないでよい相手・ポート", face: "modelshare", expert: true, was: "公開する根・除外・接続元・口", keywords: ["根", "除外", "glob", "接続元", "CIDR", "allowed_peers"] },

  // 鍵・守り・費用
  { label: "外の AI へ送ってよい機能", face: "guard", anchor: "[data-testid='guard-egress']", was: "Models › Frontier › 外部への送信", keywords: ["外部への送信", "送信", "OpenCode", "Workflow", "ニュース"] },
  { label: "送った内容の扱い（保存しない・学習に使わせない）", face: "guard", anchor: "[data-testid='guard-egress']", was: "Models › Frontier › データの扱い", keywords: ["ZDR", "学習", "保存しない", "データの扱い"] },
  { label: "守る資料（規格・未公開の特許・自分のアイデア）", face: "guard", anchor: "[data-testid='guard-protected']", keywords: ["判定シート", "規格", "未公開", "機密", "手元の AI だけ"] },
  { label: "資料の区分（公開・守る資料・自分の案件・AI 利用不可をカテゴリごとに変える）", face: "guard", anchor: "[data-testid='guard-categories']", keywords: ["公開", "非公開", "カテゴリ", "区分", "自分の案件", "AI 利用不可", "関所", "判定"] },
  { label: "費用の上限（クラウドの AI・RunPod）", face: "guard", anchor: "[data-testid='guard-cost']", keywords: ["月の上限", "1 日の上限", "ドル", "予算", "残高", "使用額"] },
  { label: "クラウドの AI のキー", face: "keys", anchor: "#keys-ai", was: "AI › API キー", keywords: ["OpenRouter", "OpenAI", "Anthropic", "Gemini", "API キー"] },
  { label: "特許・論文の公開データのキー", face: "keys", anchor: "#keys-patent", was: "AI › API キー", keywords: ["EPO", "USPTO", "特許庁", "JPO"] },
  { label: "調査のキー（Reddit・フォーラム）", face: "keys", anchor: "#keys-research", was: "AI › API キー", keywords: ["Reddit", "Stack Exchange", "Discourse"] },
  { label: "RunPod のキー", face: "keys", anchor: "#keys-gpu", was: "AI › API キー", keywords: ["RunPod"] },
  { label: "開発のキー（OpenCode Zen）", face: "keys", anchor: "#keys-dev", was: "AI › API キー", keywords: ["OpenCode Zen", "無料のモデル"] },

  // ニュースと Noesis
  { label: "ニュースのチャンネル・ソース・表示", face: "news", keywords: ["RSS", "検索テーマ", "テロップ", "アーカイブ"] },
  { label: "日刊・週刊のまとめの重点", to: "/settings/news?tab=basic", screen: "ニュースと Noesis", was: "日刊・週刊のまとめの時刻と重点", keywords: ["日刊", "週刊", "今朝のまとめ", "重点"] },
  { label: "ニュースの表示・好み（デザイン・関心・ミュート）", to: "/settings/news?tab=display", screen: "ニュースと Noesis › 表示と好み", keywords: ["デザイン", "おすすめ", "関心", "ミュート", "文字の大きさ"] },
  { label: "Noesis とつなぐ", to: "/settings/news?tab=hub", screen: "ニュースと Noesis › Noesis とのつなぎ", keywords: ["Noesis", "ハブ", "QNAP", "同期", "指紋", "写し"] },

  // 静かさと電力
  { label: "GPU のクロック・電圧・電力・静音", face: "gpu", was: "GPU 設定", keywords: ["周波数", "アンダーボルト", "電力"] },
  { label: "ファンの制御・温度の上限", face: "hardware", was: "温度管理", keywords: ["ファン", "温度", "回転数", "カーブ"] },
  { label: "ファンの効き具合（Kp・Ti）", face: "hardware", expert: true, keywords: ["PID", "Kp", "Ti"] },
  { label: "Home に出す CPU ファンの番号", face: "hardware", anchor: "[data-testid='cpu-fan-settings']", keywords: ["CPU ファン", "回転数"] },
  { label: "サーバーモード（RAM を空ける）", face: "machine", anchor: "[data-server-mode]", was: "機能と拡張 › この PC の動き", keywords: ["サーバーモード", "RAM", "デスクトップを止める", "推論 PC"] },
  { label: "画面表示（RAM の解放）", face: "machine", was: "機能と拡張 › この PC の動き", keywords: ["画面表示", "ディスプレイ", "gdm", "gnome-shell", "RAM を解放"] },
  { label: "リモートデスクトップ", face: "machine", was: "機能と拡張 › この PC の動き", keywords: ["RDP", "xrdp", "リモート"] },

  // 予定と通知
  { label: "本体を使われていない時間に自動で更新する", allowed: manage, face: "schedule", anchor: "[data-testid='schedule-app-update']", was: "更新とバックアップ › 自動で適用", keywords: ["自動適用", "アップデート", "夜"] },
  { label: "オプション機能を毎日自動で更新する時刻", allowed: manage, face: "schedule", anchor: "[data-testid='schedule-feature-update']", was: "機能と拡張 › 毎日自動で更新", keywords: ["アドオン", "毎日", "時刻"] },
  { label: "音声モデルの自動更新", allowed: manage, face: "schedule", anchor: "[data-testid='schedule-speech-update']", was: "Models › TTS / ASR", keywords: ["TTS", "ASR", "声", "自動更新"] },
  { label: "ニュースを取得しない時間帯", face: "schedule", anchor: "[data-testid='schedule-news-quiet']", was: "ニュースと Noesis › 記事", keywords: ["夜", "止める", "取得"] },
  { label: "日刊・週刊のまとめを作る時刻と曜日", face: "schedule", anchor: "[data-testid='schedule-digest']", was: "ニュースと Noesis › 記事", keywords: ["日刊", "週刊", "今朝のまとめ", "時刻"] },
  { label: "通知のお休み（時間帯）", allowed: (can) => can("system.view"), face: "schedule", anchor: "[data-quiet-hours]", was: "お休みモード・通知", keywords: ["お休み", "夜", "通知を止める", "緊急", "起こす", "AI が判断"] },
  { label: "通知チャンネル・アラートルール", face: "notifications", keywords: ["Discord", "Slack", "メール", "Webhook"] },

  // 機能と拡張
  { label: "オプション機能の導入・更新・自動更新", face: "features", keywords: ["アドオン", "導入", "毎日", "今すぐすべて更新", "まとめて導入"] },
  { label: "アプリ（MediaForge・SonicForge・TaleForge）の導入・更新", to: "/settings/features?kind=addon", screen: "機能と拡張 › オプション機能 › アプリ", keywords: ["拡張アプリ", "アドオン", "Add-on", "MediaForge", "SonicForge", "TaleForge", "画像", "音楽", "朗読"] },
  { label: "LLM ランタイム（llama.cpp・Strata・Maya・Radiance）の導入・更新", to: "/settings/features?kind=runtime", screen: "機能と拡張 › オプション機能 › ランタイム", keywords: ["ランタイム", "エンジン", "llama.cpp", "Strata", "Maya", "Radiance", "Sly-Radiance", "GPU", "セットアップ"] },
  { label: "OpenCode と開発の道具の導入・更新", to: "/settings/features?kind=opencode", screen: "機能と拡張 › オプション機能 › 開発", keywords: ["OpenCode", "Superpowers", "Adversarial Review", "Auto Advisor", "Playwright MCP", "Context7", "ast-grep", "プラグイン"] },
  { label: "AI の CLI（Claude Code・Codex・Gemini）・Android SDK・Lean の導入・更新", to: "/settings/features?kind=cli", screen: "機能と拡張 › オプション機能 › AI の CLI", keywords: ["Claude Code", "Codex", "Gemini", "CLI", "Nexarch", "Android SDK", "Lean", "形式検証", "箱の Playwright"] },
  { label: "音声のエンジン（Supertonic）の導入", to: "/settings/features?kind=speech", screen: "機能と拡張 › オプション機能 › 音声", keywords: ["TTS", "ASR", "音声合成", "Supertonic"] },
  { label: "検索と収集の道具（本文抽出・SearXNG・RustXNG・ブラウザ）の導入・更新", to: "/settings/features?kind=search", screen: "機能と拡張 › オプション機能 › 検索", keywords: ["resiliparse", "robots.txt", "SearXNG", "RustXNG", "検索の窓口", "検索サイトの結果の画面も読む", "Chrome", "Playwright のブラウザ", "Web 収集", "OCR", "tesseract"] },
  { label: "その他の道具（ニュースの画像生成・下ごしらえ・アプリビルド・OS のパッケージ）の導入", to: "/settings/features?kind=tools", screen: "機能と拡張 › オプション機能 › 道具", keywords: ["ニュースの画像生成", "下ごしらえ", "CPU の LLM", "アプリビルド", "単一バイナリ", "PyInstaller", "gh", "zstd", "マザーボードのファン"] },
  { label: "スキル（追加・更新）", face: "skills", was: "機能と拡張 › オプション機能のタブ", keywords: ["スキル", "推奨", "SKILL.md"] },
  { label: "受け取った物の置き場（ほかの機械で作った成果物・外付けの SSD・自動で消す日数）", to: "/files?inbox=settings", screen: "Files › 受け取った物", allowed: manage, keywords: ["受け取り箱", "成果物", "推論 PC", "外付け", "SSD", "一時フォルダ", "Add-on", "掃除"] },
  { label: "拡張機能", face: "extensions", was: "機能と拡張 › オプション機能のタブ", keywords: ["拡張", "manifest", "権限", "Add-on"] },

  // 更新と管理
  { label: "本体の更新・バックアップ", face: "system", keywords: ["アップデート", "リリース", "復元"] },
  { label: "外付けディスクへの毎日のバックアップ", face: "system", anchor: "[data-testid='external-backup']", allowed: manage, keywords: ["外付け", "SSD", "暗号化", "合言葉", "写し", "停電", "復元"] },
  { label: "開ける名前", face: "system", anchor: "[data-testid='known-hosts']", allowed: manage, keywords: ["ドメイン", "Host", "public_url", "https", "中継", "この名前では開けません"] },
  { label: "監査ログ", face: "system", expert: true, keywords: ["ログ", "だれが"] },
  { label: "ユーザーの追加・ロール・権限", face: "users", was: "この PC の管理 › ユーザーと権限", keywords: ["管理者", "ロール"] },
];

export interface SearchHit { item: SettingsItem; category: SettingsCategory | null; face: SettingsFace | null; where: string; to: string; matched: string }

function norm(text: string): string {
  return text.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
}

/** 検索。語は空白で区切り、全部の語が（名前・前の名前・語・置き場所の名前の）どこかに当たる項目を返す。
 *  全角／半角・大文字／小文字・空白の有無は区別しない。名前に当たったものを先に並べる。 */
export function searchSettings(query: string, can: Can, mac = false): SearchHit[] {
  const words = query.normalize("NFKC").toLowerCase().split(/\s+/).filter(Boolean).map(norm);
  if (words.length === 0) return [];
  const hits: (SearchHit & { rank: number })[] = [];
  for (const item of SETTINGS_ITEMS) {
    if (item.allowed && !item.allowed(can)) continue;
    if (mac && item.face && NOT_ON_MAC.has(item.face)) continue;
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
