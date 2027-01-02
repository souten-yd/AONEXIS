/** 機械の様子の言葉（1 つの表。docs/design-one-computer.md の 8.1）。サーバーの同じ表は backend/app/models_mgmt/node_words.py。
 *  ここは表と純粋な関数だけ（画面・取得・時計に触らない）。形と部品は MachineParts.tsx。画面は、機械の様子をここの言葉だけで言う。 */

/** 応答しない機械の見分け（サーバーの rest）。"" は応答している。 */
export type Rest = "" | "resting" | "silent" | "unreachable";
export type Mood = "ready" | "resting" | "silent" | "unreachable" | "waking" | "gaming" | "update";

/** word = 短い言い方（札・選択肢）、full = 1 文、act = 出来る 1 手（無ければ空）。 */
export const MOOD: Record<Mood, { word: string; full: string; act: string }> = {
  ready: { word: "", full: "", act: "" },                                       // 使える時は、様子を言わない（時間で言う）
  resting: { word: "休んでいます", full: "休んでいます", act: "起こす" },
  silent: { word: "応答がありません", full: "応答がありません（休んでいるか、電源が切れています）", act: "起こしてみる" },
  unreachable: { word: "届きません", full: "届きません（起こしましたが、応答しませんでした）", act: "確かめる" },
  waking: { word: "起こしています", full: "起こしています", act: "待たずに、いまある力で" },
  gaming: { word: "ゲーム中です", full: "ゲーム中です・終わるまで使いません", act: "" },
  update: { word: "更新を待っています", full: "版が違うので、更新を待っています", act: "いま上げる" },
};

/** 応答しない様子の名前（サーバーと画面の各所で呼び方が違う）。 */
const DOWN = new Set(["asleep", "down", "off", "unreachable", "cooldown"]);

/** サーバーの様子と、休ませた記録（rest）から。「休んでいます」と言うのは、こちらが休ませた記録（rest = resting）がある時だけ。
 *  記録が届かない所（rest が無い）では、休んでいるとは言い切らない。 */
export function moodOf(state: string | null | undefined, rest?: Rest | null): Mood {
  if (state === "waking") return "waking";
  if (state === "gaming") return "gaming";
  if (state === "old_version") return "update";
  if (rest) return rest;
  return state && DOWN.has(state) ? "silent" : "ready";
}

/** 「3 分前」「2 時間前」。 */
export function agoWords(seconds: number): string {
  const m = Math.max(0, Math.floor(seconds / 60));
  if (m < 1) return "たった今";
  if (m < 60) return `${m} 分前`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h} 時間前` : `${Math.floor(h / 24)} 日前`;
}

export interface MoodFacts {
  /** サーバーの言葉（あれば、そのまま使う）。 */
  rest_text?: string | null;
  /** 起こすのにかかる秒（実績）。 */
  wake_s?: number | null;
  /** 最後に応答した時刻と、いま（秒）。 */
  seen_at?: number | null; now?: number;
  /** 起きるまでの残り（秒）。 */
  left_s?: number | null;
  /** 札など、短く言う所。 */
  short?: boolean;
}

/** 様子の 1 文。型は「何が起きたか・いまどうしているか」。 */
export function moodText(mood: Mood, facts: MoodFacts = {}): string {
  const said = facts.short ? MOOD[mood].word : facts.rest_text || MOOD[mood].full;
  const seen = facts.seen_at && facts.now ? `最後に見たのは ${agoWords(facts.now - facts.seen_at)}` : "";
  if (mood === "resting") return facts.wake_s ? `${said}・起こすと約 ${Math.round(facts.wake_s)} 秒` : said;
  if (mood === "waking") return facts.left_s ? `${said}（あと約 ${Math.round(facts.left_s)} 秒）` : said;
  if (mood === "silent" || mood === "unreachable") return [said, !facts.short && seen, !facts.short && facts.wake_s && `起こすと約 ${Math.round(facts.wake_s)} 秒`].filter(Boolean).join("・");
  return said;
}

/** 名前を頭に付けた 1 文（「くら は休んでいます」）。 */
export const moodSentence = (name: string, mood: Mood, facts: MoodFacts = {}) => {
  const text = moodText(mood, facts);
  if (!text) return "";
  return mood === "silent" || mood === "unreachable" ? `${name} ${mood === "silent" ? "から" : "へ"}${text}` : `${name} は${text}`;
};

/** 起こしてよいかに効く、機械ごとの事（サーバーの placement/wake.py の Facts）。games = ゲームをする機械か（null は、まだ分からない）。 */
export interface WakeFacts { wakeable: boolean; waking: boolean; failing: boolean; games: boolean | null; auto: boolean; kept: boolean; count: number }
