// 目的: 設定 › AI の使い方 › 早見表（どの作業が、どのモデル・どこで動くかを 1 枚で見渡す）が守られていること。
//   - 普通: まとまりごとの行。PC（768px〜）は真ん中が配線の盤（場所ごとに 1 列。塗り＝いま・数字の輪＝次の候補・破線＝指定だが今は使えない）。
//     携帯は盤を出さず 1 行 2 段。外へ出ない行の「外・上限」は空欄。エキスパートが切の間は expert の行を隠す（確かめる行は隠さない）。
//   - 絞る: 場所の札を押すと、その場所に頼る作業だけが残り、そこしか無い行に「ここだけ」。「全部を見る」は題と同じ行に残る。
//   - 確かめる: 困りごとのある行だけを上に詰めて出し、開いておく。
//   - 場所が 1 つだけ（機械 1 台・家の外も無い）なら、札も盤も出さない。
//   - 行を押すとその場で開き、「〜で変える」で変える面へ（目当ての枠まで送る）。値を変える部品は無い。
//   - 置き場: 「AI の使い方」の最初の面。/settings/aitasks は今までどおり入り切り。今の様子・検索から 1 回で開く。
//   - いま動く場所が頼むまで決まらない行は、盤に「いま」の印を置かず、理由を短く出す。
//   - 取得は開いた時と 30 秒ごと。
//   - 本物の応答（使い捨ての AONEXIS の GET /models/ai-map）でも崩れない。
//   横のはみ出し 0・文字 11px 以上・押す所 44px を、1440・1280・390・320 の幅、暗い・明るい、エキスパートの切と入で見る。
// 根拠: 2027-01-02 利用者「各設定の割り当てが多くなってきたので、サマリーとして表形式で設定事項をまとめる…みやすくクールな感じで」（docs/design-ai-map.md）。
//   応答は作り物（page.route）。本物の設定・機械・外のサービスには触れない。
// 対象: file:frontend/src/features/settings/AiMapSettings.tsx, file:frontend/src/features/settings/aimap.css, file:frontend/src/api/aiMap.ts, file:frontend/src/features/machines/MachineIcon.tsx, file:frontend/src/styles/machines.css, file:frontend/src/features/settings/registry.ts, file:frontend/src/pages/Settings.tsx, file:frontend/src/features/settings/SettingsOverview.tsx
// 撮影は test-results/ai-map/*.png。
import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession, serverIsMac } from "./support/session";

type Target = { model: string | null; place: string | null };
const m = (model: string | null, place: string | null): Target => ({ model, place });
const now = (model: string | null, place: string | null, reason = "") => ({ model, place, reason });
const fb = (model: string | null, place: string, usable = true) => ({ model, place, usable });
const ed = (where: string, to: string, anchor: string | null = null) => ({ to, anchor, where });
const d = (...a: string[]) => a.reduce<{ label: string; value: string }[]>((out, _, i) => (i % 2 ? out : [...out, { label: a[i], value: a[i + 1] }]), []);
const row = (id: string, label: string, o: Record<string, unknown> = {}) => ({ id, label, expert: false, enabled: null, mode: "fixed", inherit_from: null, chosen: null, now: null, fallback: [], details: [],
  outside: "never", limit: null, edit: ed("入り切り", "/settings/aitasks"), warn: null, ...o });
const CHAT = ed("チャットと記憶", "/settings/usage"), DEV = ed("開発", "/settings/dev", "#dev-roles"), TEAM = ed("AI チーム", "/settings/team"), RES = ed("調査", "/settings/research"),
  LIB = ed("資料", "/settings/library"), NEWS = ed("ニュースと Noesis", "/settings/news"), PLACE = ed("仕事の配り方", "/settings/placement"), HERE = ed("この機械", "/settings/models"),
  EXT = ed("拡張機能", "/settings/extensions"), GPU = ed("外部の GPU", "/settings/runpod"), CLOUD = ed("クラウドの AI", "/settings/cloud");
const G = "Gemma 4 26B", CODER = "Qwen3 Coder 30B + LoRA";

const MAP = {
  places: [
    { id: "local", name: "Mac mini", type: "machine", state: "ready", note: "", can_wake: false, role: "command" },
    { id: "pc", name: "推論 PC", type: "machine", state: "asleep", note: "", can_wake: false, role: "standby" },
    { id: "game", name: "ゲーム PC", type: "machine", state: "ready", note: "", can_wake: false, role: "gaming" },
    { id: "openrouter", name: "OpenRouter", type: "cloud", state: "ready", note: "", can_wake: false },
    { id: "claude", name: "Claude", type: "cli", state: "ready", note: "", can_wake: false },
    { id: "codex", name: "Codex", type: "cli", state: "ready", note: "", can_wake: false },
    { id: "runpod", name: "RunPod", type: "gpu_cloud", state: "no_key", note: "", can_wake: false },
  ],
  warnings: 3,
  groups: [
    { id: "talk", label: "会話と開発", rows: [
      row("chat", "AI アシスタントの会話", { enabled: true, mode: "auto", now: now(G, "local", "載っていて、空いている"), fallback: [fb(G, "pc", false), fb("Gemini 3 Flash", "openrouter")], details: d("考える", "中", "文脈", "32K"), outside: "allowed", limit: "月 $20", edit: CHAT }),
      row("chat_title", "題名・要約・圧縮", { mode: "inherit", inherit_from: "chat", now: now(G, "local"), details: d("考える", "切"), edit: CHAT }),
      row("asr", "音声の聞き取り", { chosen: m("Whisper large-v3 turbo", "local"), now: now("Whisper large-v3 turbo", "local"), edit: HERE }),
      row("tts", "読み上げ", { chosen: m("Kokoro", "local"), now: now("Kokoro", "local"), edit: HERE }),
      row("vision", "画像を読む", { mode: "auto", now: now("Qwen3-VL 8B", "local"), fallback: [fb("Qwen3-VL 32B", "pc", false)], details: d("文脈", "16K"), edit: CHAT }),
      row("opencode", "OpenCode", { enabled: true, mode: null, edit: DEV, rows: [
        row("oc_build", "作る", { chosen: m(CODER, "pc"), now: now(G, "local", "推論 PC が寝ている"), fallback: [fb(G, "local")], details: d("文脈", "64K", "並列", "2"), edit: DEV }),
        row("oc_plan", "考える", { chosen: m("Claude Opus 5.6", "claude"), now: now("Claude Opus 5.6", "claude"), fallback: [fb("DeepSeek V4", "openrouter")], details: d("考える", "高", "アカウント", "主"), outside: "always", limit: "週の枠", edit: DEV }),
        row("oc_sub", "子エージェント", { mode: "inherit", inherit_from: "oc_build", chosen: m(CODER, "pc"), now: now(G, "local", "推論 PC が寝ている"), fallback: [fb(G, "local")], details: d("並列", "4"), edit: DEV }),
      ] }),
      row("claude_code", "Claude Code", { chosen: m("Claude Fable 5.2", "claude"), now: now("Claude Fable 5.2", "claude"), details: d("アカウント", "主"), outside: "always", limit: "週の枠", edit: DEV }),
      row("codex", "Codex", { chosen: m("GPT-5 Codex", "codex"), now: now("GPT-5 Codex", "codex"), details: d("考える", "高", "アカウント", "仕事用"), outside: "always", limit: "週の枠", edit: DEV }),
    ] },
    { id: "team", label: "AI チーム（Nexarch）", rows: [
      row("t_lead", "リーダー", { enabled: true, chosen: m("Claude Opus 5.6", "claude"), now: now("Claude Opus 5.6", "claude"), fallback: [fb("GPT-5 Codex", "codex")], details: d("アカウント", "主"), outside: "always", limit: "1 日 200 万字", edit: TEAM }),
      row("t_plan", "計画", { mode: "inherit", inherit_from: "t_lead", now: now("Claude Opus 5.6", "claude"), outside: "always", edit: TEAM }),
      row("t_impl", "実装", { chosen: m("Claude Sonnet 5.6", "claude"), now: now("Claude Sonnet 5.6", "claude"), fallback: [fb("GPT-5 Codex", "codex")], details: d("並列", "3", "アカウント", "副"), outside: "always", edit: TEAM }),
      row("t_local", "実装（家の中）", { chosen: m(CODER, "pc"), now: now(G, "local", "推論 PC が寝ている"), fallback: [fb(G, "local")], details: d("並列", "2"), edit: TEAM }),
      row("t_eval", "評価", { chosen: m("GPT-5 Codex", "codex"), now: now("GPT-5 Codex", "codex"), fallback: [fb("Claude Sonnet 5.6", "claude")], details: d("アカウント", "仕事用"), outside: "always", edit: TEAM }),
      row("t_research", "調査", { mode: "auto", now: now(G, "local"), fallback: [fb("Gemini 3 Flash", "openrouter")], outside: "allowed", limit: "月 $20", edit: TEAM }),
      row("t_ui", "画面の確認", { chosen: m("Qwen3-VL 8B", "local"), now: now("Qwen3-VL 8B", "local"), edit: TEAM }),
      row("t_cmd", "確認のコマンドを動かす機械", { mode: "auto", chosen: m(null, "pc"), now: now(null, null, "頼むたびに、空いている機械を選びます"), fallback: [{ model: null, place: "game", usable: null }, fb(null, "local")], details: d("並列", "2"), edit: PLACE }),
      row("t_cli", "Claude Code（チームの担い手）", { now: now(null, "claude", "モデルは、始めるときに選びます"), outside: "always", edit: TEAM }),
    ] },
    { id: "research", label: "調査と資料", rows: [
      row("sort_pc", "並べ替え（控え）", { mode: "auto", now: now("ruri-reranker-gpu", "pc", "推論 PC が使えない間は、検索の順のまま出します"), edit: HERE }),
      row("gist", "一言要約", { enabled: false, chosen: m("vendor/long-model-name:free", "openrouter"), now: now("vendor/long-model-name:free", "openrouter"), outside: "always", edit: NEWS }),
      row("hard", "難所", { chosen: m("GLM", "openrouter"), now: now("GLM", "openrouter"), fallback: [fb("HY4 Flash", "openrouter"), fb("Claude Sonnet 5.6", "claude"), fb(G, "local")], outside: "always", edit: TEAM }),
      row("deep", "Deep Research", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false), fb("DeepSeek V4", "openrouter")], details: d("考える", "高", "文脈", "64K"), outside: "allowed", limit: "1 回 $2", edit: RES }),
      row("web", "Web の読み取り", { mode: "inherit", inherit_from: "deep", now: now(G, "local"), edit: RES }),
      row("ocr", "資料の読み取り（文字）", { chosen: m("PaddleOCR-VL", "local"), now: now("PaddleOCR-VL", "local"), edit: LIB }),
      row("table", "資料の読み取り（表・図）", { mode: "auto", now: now("Qwen3-VL 8B", "local"), fallback: [fb("Qwen3-VL 32B", "pc", false)], details: d("並列", "2"), edit: LIB }),
      row("embed", "埋め込み", { expert: true, chosen: m("BGE-M3", "local"), now: now("BGE-M3", "local"), edit: HERE }),
      row("rerank", "並べ替え", { expert: true, chosen: m("BGE Reranker v2", "local"), now: now("BGE Reranker v2", "local"), edit: HERE }),
      row("translate", "翻訳・抽出", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false)], details: d("考える", "切"), edit: LIB }),
      row("patent", "特許", { chosen: m("google/gemini-3-pro:free", "openrouter"), now: now("google/gemini-3-pro:free", "openrouter"), details: d("文脈", "200K"), outside: "always", limit: "月 $20", edit: RES }),
    ] },
    { id: "news", label: "ニュース", rows: [
      row("news_sum", "まとめ", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false)], edit: NEWS }),
      row("news_one", "一言", { mode: "inherit", inherit_from: "news_sum", now: now(G, "local"), edit: NEWS }),
      row("news_prep", "下ごしらえ", { expert: true, chosen: m("Gemma 4 4B", "local"), now: now("Gemma 4 4B", "local"), details: d("並列", "1"), edit: NEWS }),
      row("noesis", "Noesis", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false)], details: d("文脈", "32K"), edit: NEWS }),
    ] },
    { id: "make", label: "作る", rows: [
      row("image", "画像", { enabled: true, chosen: m("Z-Image Turbo", "game"), now: now("Z-Image Turbo", "game"), fallback: [fb("Z-Image Turbo", "pc", false)], edit: PLACE }),
      row("video", "動画", { enabled: true, chosen: m("Wan 2.2", "pc"), now: now(null, null, "推論 PC が寝ている"), edit: PLACE, warn: { kind: "asleep", text: "寝ている機械だけを指定しています" } }),
      row("music", "音楽・効果音", { enabled: false, expert: true, chosen: m("ACE-Step", "game"), warn: { kind: "off", text: "切にしています" } }),
      row("story", "物語", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb("Gemini 3 Flash", "openrouter")], details: d("文脈", "64K"), outside: "allowed", limit: "月 $20", edit: CHAT }),
      row("addon", "Add-on ごとの AI", { enabled: true, mode: null, edit: EXT, rows: [
        row("addon_a", "写真の整理", { mode: "auto", now: now("Qwen3-VL 8B", "local"), fallback: [fb("Qwen3-VL 32B", "pc", false)], edit: EXT }),
        row("addon_b", "表の集計", { mode: "auto", now: now(G, "local"), edit: EXT }),
      ] }),
    ] },
    { id: "other", label: "そのほか", rows: [
      row("workflow", "ワークフロー", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false)], edit: PLACE }),
      row("gateway", "外のアプリからのゲートウェイ", { enabled: true, mode: "auto", now: now(G, "local"), fallback: [fb(G, "pc", false), fb("Gemini 3 Flash", "openrouter")], details: d("並列", "4"), outside: "allowed", limit: "月 $20", edit: CLOUD }),
      row("runpod", "借りる GPU", { enabled: true, chosen: m(CODER, "runpod"), now: now(null, null, "RunPod の鍵が無い"), details: d("自動で止める", "30 分"), outside: "always", limit: "1 日 $5", edit: GPU, warn: { kind: "no_key", text: "鍵が無い" } }),
    ] },
  ],
};
/** 機械が 1 台だけで、家の外も無い。 */
const ALONE = {
  places: [MAP.places[0]], warnings: 0,
  groups: [{ id: "talk", label: "会話と開発", rows: [
    row("chat", "AI アシスタントの会話", { enabled: true, mode: "auto", now: now(G, "local"), details: d("文脈", "32K"), edit: CHAT }),
    row("chat_title", "題名・要約・圧縮", { mode: "inherit", inherit_from: "chat", now: now(G, "local"), edit: CHAT }),
    row("asr", "音声の聞き取り", { chosen: m("Whisper large-v3 turbo", "local"), now: now("Whisper large-v3 turbo", "local"), edit: HERE }),
  ] }],
};

mkdirSync("test-results/ai-map", { recursive: true });
const shot = (page: Page, name: string) => page.screenshot({ path: `test-results/ai-map/${name}.png` });
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
/** 見えている文字のうち 11px より小さい物（字を出さない印は除く）。 */
const smallText = (page: Page) => page.getByTestId("ai-map").evaluate((root) => [...root.querySelectorAll<HTMLElement>("*")]
  .filter((e) => e.checkVisibility() && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent!.trim()) && parseFloat(getComputedStyle(e).fontSize) > 0 && parseFloat(getComputedStyle(e).fontSize) < 11)
  .map((e) => `${e.className}:${e.textContent!.trim().slice(0, 12)}`));
/** 押す所の高さ（44px 以上）。行は、携帯は行ぜんぶ・PC は作業名の枠。 */
const shortTargets = (page: Page) => page.getByTestId("ai-map").evaluate((root) => [...root.querySelectorAll<HTMLElement>(".am-place, .am-chk-h, .am-clear, .am-go, .am-edit, .am-main")]
  .filter((e) => e.checkVisibility() && e.getBoundingClientRect().height < 43.5).map((e) => `${e.className}:${Math.round(e.getBoundingClientRect().height)}`));
/** 最初の 1 画面に、ぜんぶ入っている行の数。 */
const rowsInView = (page: Page) => page.getByTestId("ai-map").evaluate((root) => [...root.querySelectorAll<HTMLElement>(".am-main")].filter((e) => e.getBoundingClientRect().bottom <= window.innerHeight).length);

async function openMap(page: Page, opts: { w: number; h: number; theme: "light" | "dark"; expert?: boolean; data?: object; path?: string }) {
  const calls = { n: 0 };
  await page.route(/\/api\/v1\/models\/ai-map$/, (r) => { calls.n += 1; return r.fulfill({ json: opts.data ?? MAP }); });
  await page.setViewportSize({ width: opts.w, height: opts.h });
  await page.emulateMedia({ colorScheme: opts.theme });
  await page.addInitScript(([t, e]) => { try { localStorage.setItem("cd-theme", t); localStorage.setItem("control-deck:commander-expert", e); } catch { /* 無視 */ } }, [opts.theme, opts.expert ? "1" : "0"]);
  await page.goto(opts.path ?? "/settings/ai-map");
  await expect(page.getByTestId("ai-map-table")).toBeVisible();
  return calls;
}
const quality = async (page: Page) => {
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  expect(await smallText(page)).toEqual([]);
  expect(await shortTargets(page)).toEqual([]);
};

const SIZES = [
  { w: 1440, h: 900, theme: "dark", expert: true }, { w: 1280, h: 720, theme: "light", expert: false },
  { w: 390, h: 844, theme: "dark", expert: false }, { w: 320, h: 568, theme: "light", expert: true },
] as const;

for (const s of SIZES) {
  test(`早見表 ${s.w}x${s.h} ${s.theme}${s.expert ? "（エキスパート）" : ""}: いま動く物が行の主役・PC は配線の盤・携帯は 1 行 2 段・はみ出さない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, s);
    const map = page.getByTestId("ai-map");
    const pc = s.w >= 768;
    // 最初の面が早見表
    await expect(page.locator("[data-settings-faces] a").first()).toHaveText("早見表");
    await expect(page.locator("[data-settings-faces] a[aria-current='page']")).toHaveText("早見表");
    // いま動く物: 自動の行も、選ばれた結果（モデルと場所）が出る
    const chat = page.getByTestId("ai-map-row-chat");
    await expect(chat.locator(".am-md")).toHaveText("Gemma 4 26B");
    await expect(chat.locator(".am-now .am-pn")).toHaveText("Mac mini");
    await expect(chat.locator(pc ? ".am-mo" : ".am-mode")).toHaveText("自動で選ぶ");
    await expect(page.getByTestId("ai-map-row-chat_title").locator(pc ? ".am-mo" : ".am-mode")).toHaveText("会話に従う");
    // 頼むまで場所が決まらない行: 「いま」の印を置かず、理由を出す。モデルを後で選ぶ行は、場所と理由
    const cmd = page.getByTestId("ai-map-row-t_cmd");
    await expect(cmd.locator(".am-g[data-k='now']")).toHaveCount(0);
    await expect(cmd.locator(".am-now")).toContainText("頼むたびに、空いている機械を選びます");
    await expect(page.getByTestId("ai-map-row-t_cli").locator(".am-now")).toContainText("モデルは、始めるときに選びます");
    // 機械は絵、家の外は字の印
    await expect(page.getByTestId("ai-map-place-local").locator(`svg[data-shape='${(await serverIsMac(page)) ? "mini" : "tower"}']`)).toHaveCount(1);
    await expect(page.getByTestId("ai-map-place-pc").locator("svg[data-shape='tower']")).toHaveCount(1);
    await expect(page.getByTestId("ai-map-place-game").locator("svg[data-shape='game']")).toHaveCount(1);
    // 色は役で決まる（この機械＝1、控え＝2、ゲーム＝3）
    expect(await page.getByTestId("ai-map-places").locator(".am-place").evaluateAll((els) => els.slice(0, 3).map((e) => (e as HTMLElement).style.getPropertyValue("--c")))).toEqual(["var(--m-1)", "var(--m-2)", "var(--m-3)"]);
    // 指定があっても、頼むまで決まらないだけの行に破線は出さない（困りごとの時だけ）
    await expect(cmd.locator(".am-g[data-k='held']")).toHaveCount(0);
    // 長いモデル名は末尾の名前が主（全体は開いた行）
    await expect(page.getByTestId("ai-map-row-patent").locator(".am-md")).toHaveText("gemini-3-pro:free");
    await expect(page.getByTestId("ai-map-place-openrouter").locator(".am-g")).toHaveText("Or");
    await expect(page.getByTestId("ai-map-place-pc")).toContainText("応答がありません");
    await expect(page.getByTestId("ai-map-place-local")).not.toContainText("使える");
    await expect(page.getByTestId("ai-map-place-runpod")).toContainText("鍵が無い");
    if (pc) {
      // 盤: いま＝塗り、次の候補＝数字、指定だが今は使えない＝破線
      await expect(chat.locator(".am-mx .am-g[data-k='now']")).toHaveCount(1);
      await expect(chat.locator(".am-mx .am-g[data-k='next']")).toHaveText(["1", "2"]);
      await expect(page.getByTestId("ai-map-row-oc_build").locator(".am-mx .am-g[data-k='held']")).toHaveCount(1);
      await expect(page.getByTestId("ai-map-row-oc_build").locator(".am-why")).toHaveText("指定は推論 PC");
      // 外へ出ない行は空欄、出る行だけ言葉
      await expect(page.getByTestId("ai-map-row-asr").locator(".am-out")).toBeEmpty();
      await expect(chat.locator(".am-out")).toContainText("外も使う");
      await expect(chat.locator(".am-out")).toContainText("月 $20 まで");
      await expect(page.getByTestId("ai-map-row-codex").locator(".am-out")).toContainText("外へ出る");
      // 盤の見出しは押す所ではない
      await expect(map.locator(".am-head button")).toHaveCount(0);
      // 細かい値の列は、表が 900px より広い時だけ
      const wide = (await map.evaluate((e) => e.getBoundingClientRect().width)) >= 900;
      await expect(chat.locator(".am-det"))[wide ? "toBeVisible" : "toBeHidden"]();
    } else {
      await expect(map.locator(".am-mx").first()).toBeHidden();
      await expect(chat.locator(".am-next .am-g")).toHaveText(["1", "2"]);
      const box = await chat.locator(".am-main").boundingBox();
      expect(box!.height).toBeLessThanOrEqual(64);                      // 1 行 2 段
      expect(await rowsInView(page)).toBeGreaterThanOrEqual(s.w === 390 ? 6 : 3);       // 320x568 は設定の殻（題・検索・分類・面の切り替え）が 300px ほど使う
    }
    // エキスパートが切なら expert の行を隠す。困りごとのある行は隠さない
    await expect(page.getByTestId("ai-map-row-embed")).toHaveCount(s.expert ? 1 : 0);
    await expect(page.getByTestId("ai-map-row-music")).toHaveCount(1);
    await expect(map.locator("[data-expert-hint]")).toHaveCount(s.expert ? 0 : 1);
    // 値を変える部品は無い
    await expect(map.locator("input, select, [role='switch']")).toHaveCount(0);
    await quality(page);
    await page.waitForTimeout(300);
    await shot(page, `map-${s.w}-${s.theme}${s.expert ? "-expert" : ""}`);
  });
}

for (const s of [{ w: 1440, h: 900, theme: "light" }, { w: 390, h: 844, theme: "light" }, { w: 320, h: 568, theme: "dark" }] as const) {
  test(`早見表を場所で絞る ${s.w} ${s.theme}: その場所に頼る作業だけが残り、そこしか無い行に「ここだけ」`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, { ...s, expert: true });
    const chip = page.getByTestId("ai-map-place-pc");
    await chip.scrollIntoViewIfNeeded();
    await chip.click();
    await expect(page).toHaveURL(/place=pc/);
    await expect(chip).toHaveAttribute("aria-pressed", "true");
    const bar = page.getByTestId("ai-map-filter");
    await expect(bar).toContainText("推論 PC に頼る作業");
    await expect(bar.locator("li[data-k='ここだけ']")).toContainText("2");
    await expect(page.getByTestId("ai-map-row-video").locator(".am-solo")).toHaveText("ここだけ");
    await expect(page.getByTestId("ai-map-row-chat")).toHaveCount(1);
    await expect(page.getByTestId("ai-map-row-asr")).toHaveCount(0);
    await expect(page.getByTestId("ai-map-group-team").locator(".am-row")).toHaveCount(1);      // 実装（家の中）だけ
    // 「全部を見る」は題と同じ行（折れない）
    const title = await bar.locator("p").boundingBox(); const clear = await bar.locator(".am-clear").boundingBox();
    expect(Math.abs((title!.y + title!.height / 2) - (clear!.y + clear!.height / 2))).toBeLessThan(12);
    await quality(page);
    await page.waitForTimeout(300);
    await shot(page, `place-${s.w}-${s.theme}`);
    // 読み直しても絞ったまま。外すと全部に戻る
    await page.reload();
    await expect(page.getByTestId("ai-map-filter")).toBeVisible();
    await page.getByTestId("ai-map-filter").locator(".am-clear").click();
    await expect(page.getByTestId("ai-map-row-asr")).toHaveCount(1);
    await expect(page).not.toHaveURL(/place=/);
  });
}

for (const s of [{ w: 1280, h: 720, theme: "dark" }, { w: 320, h: 568, theme: "light" }] as const) {
  test(`早見表の確かめる ${s.w} ${s.theme}: 困りごとのある行だけを上に詰めて、開いて出す`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, s);
    const check = page.getByTestId("ai-map-check");
    await expect(check).toContainText("3 件");
    await check.locator(".am-chk-h").click();
    await expect(page).toHaveURL(/view=check/);
    await expect(page.getByTestId("ai-map-table").locator(".am-row")).toHaveCount(3);
    await expect(page.getByTestId("ai-map-panel-video")).toContainText("寝ている機械だけを指定しています");
    await expect(page.getByTestId("ai-map-panel-music")).toContainText("切にしています");      // expert の行でも、困りごとは隠さない
    await expect(page.getByTestId("ai-map-panel-runpod")).toContainText("鍵が無い");
    await expect(page.getByTestId("ai-map-panel-runpod").getByRole("link")).toHaveText("外部の GPUで変える");
    await quality(page);
    await page.waitForTimeout(300);
    await shot(page, `check-${s.w}-${s.theme}`);
    await check.locator(".am-clear").click();
    await expect(page.getByTestId("ai-map-row-chat")).toHaveCount(1);
  });
}

for (const s of [{ w: 1280, h: 720, theme: "light" }, { w: 390, h: 844, theme: "dark" }] as const) {
  test(`早見表 機械が 1 台だけ ${s.w} ${s.theme}: 場所の札も盤も出さない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, { ...s, data: ALONE });
    await expect(page.getByTestId("ai-map-places")).toHaveCount(0);
    await expect(page.getByTestId("ai-map-check")).toHaveCount(0);
    await expect(page.getByTestId("ai-map").locator(".am-mx, .am-hmx, .am-legend")).toHaveCount(0);
    await expect(page.getByTestId("ai-map-row-chat").locator(".am-md")).toHaveText("Gemma 4 26B");
    await quality(page);
    await shot(page, `alone-${s.w}-${s.theme}`);
  });
}

for (const s of [{ w: 1440, h: 900, theme: "dark" }, { w: 390, h: 844, theme: "light" }] as const) {
  test(`早見表の行を開いて、変える面へ ${s.w} ${s.theme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, s);
    const r = page.getByTestId("ai-map-row-oc_build");
    await r.locator(".am-task").click();
    const panel = page.getByTestId("ai-map-panel-oc_build");
    await expect(r.locator(".am-task")).toHaveAttribute("aria-expanded", "true");
    await expect(panel.locator(".am-hops li")).toHaveCount(2);                                // 指定 → いま
    await expect(panel.locator(".am-hops li").first()).toContainText("Qwen3 Coder 30B + LoRA");
    await expect(panel.locator(".am-hops li").first()).toContainText("応答がありません");
    await expect(panel.locator(".am-hops li").nth(1)).toContainText("推論 PC が寝ている");
    await expect(panel).toContainText("64K");
    // 候補: まだ確かめていない（null）は「使えない」と別。モデルが無い候補は場所だけ。長いモデル名の全体は開いた行に
    await page.getByTestId("ai-map-row-t_cmd").locator(".am-task").click();
    const hops = page.getByTestId("ai-map-panel-t_cmd").locator(".am-hops li");
    await expect(hops.filter({ hasText: "次 1" })).toContainText("ゲーム PC");
    await expect(hops.filter({ hasText: "次 1" })).toContainText("まだ確かめていない");
    await expect(hops.filter({ hasText: "次 1" }).locator(".am-g")).not.toHaveAttribute("data-usable", "false");
    await page.getByTestId("ai-map-row-patent").locator(".am-task").click();
    await expect(page.getByTestId("ai-map-panel-patent")).toContainText("google/gemini-3-pro:free");
    await quality(page);
    await page.waitForTimeout(300);
    await shot(page, `open-${s.w}-${s.theme}`);
    await panel.getByRole("link", { name: "開発で変える" }).click();
    await expect(page).toHaveURL(/\/settings\/dev$/);
    await expect(page.locator("[data-settings-faces] a[aria-current='page']")).toHaveText("開発");
  });
}

test("早見表の置き場: まかせ方のくわしく・/settings/aitasks は入り切りのまま・今の様子と検索から 1 回で開く・30 秒ごとに読み直す", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  let calls = 0;
  await page.route(/\/api\/v1\/models\/ai-map$/, (r) => { calls += 1; return r.fulfill({ json: MAP }); });
  await page.setViewportSize({ width: 1440, height: 900 });
  // 前からの URL は入り切りを開く（早見表は読まない）
  await page.goto("/settings/aitasks");
  await expect(page.locator("[data-settings-faces] a[aria-current='page']")).toHaveText("入り切り");
  await expect(page.getByTestId("ai-tasks")).toBeVisible();
  await expect(page.getByTestId("ai-map")).toHaveCount(0);
  expect(calls).toBe(0);
  // 早見表は「まかせ方 › くわしく」から（2027-01-02 に移した。URL は同じ）
  await page.getByRole("navigation", { name: "設定のカテゴリ" }).getByRole("link", { name: "まかせ方" }).click();
  await page.getByTestId("prefs-details").locator('a[href="/settings/ai-map"]').click();
  await expect(page).toHaveURL(/\/settings\/ai-map$/);
  await expect(page.getByTestId("ai-map-table")).toBeVisible();
  await expect(page.getByTestId("settings-toc")).toHaveCount(0);
  // 今の様子の AI の所から 1 行で
  await page.goto("/settings");
  await page.getByTestId("so-ai-map").click();
  await expect(page).toHaveURL(/\/settings\/ai-map$/);
  // 検索から（目当ての枠まで送る）
  await page.goto("/settings/account");
  await page.getByRole("searchbox").fill("早見表");
  await expect(page.getByTestId("settings-search-results")).toContainText("AI の早見表");
  await page.getByRole("searchbox").press("Enter");
  await expect(page).toHaveURL(/\/settings\/ai-map$/);
  await expect(page.getByTestId("ai-map-table")).toBeVisible();
  // 30 秒ごとに読み直す（時計を進めて確かめる）
  await page.clock.install();
  await page.goto("/settings/ai-map");
  await expect(page.getByTestId("ai-map-table")).toBeVisible();
  const before = calls;
  await page.clock.fastForward(20_000);
  expect(calls).toBe(before);
  await page.clock.fastForward(11_000);
  await expect.poll(() => calls).toBe(before + 1);
});

for (const s of [{ w: 1280, h: 720, theme: "dark" }, { w: 390, h: 844, theme: "light" }] as const) {
  test(`早見表 本物の応答 ${s.w} ${s.theme}: 使い捨ての AONEXIS の今の設定で、表が出て崩れない`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await page.setViewportSize({ width: s.w, height: s.h });
    await page.emulateMedia({ colorScheme: s.theme });
    await page.addInitScript((t) => { try { localStorage.setItem("cd-theme", t); localStorage.setItem("control-deck:commander-expert", "1"); } catch { /* 無視 */ } }, s.theme);
    const got = page.waitForResponse((r) => r.url().endsWith("/api/v1/models/ai-map") && r.ok());
    await page.goto("/settings/ai-map");
    const body = await (await got).json() as { groups: { rows: { id: string }[]; error?: string }[]; places: { id: string }[]; warnings: number };
    expect(body.groups.length).toBeGreaterThan(0);
    await expect(page.getByTestId("ai-map-table")).toBeVisible();
    await expect(page.getByTestId("ai-map-error")).toHaveCount(0);
    await expect(page.getByTestId("ai-map-table").locator(".am-grp")).toHaveCount(body.groups.filter((g) => g.rows.length > 0 || g.error).length);
    if (body.warnings > 0) await expect(page.getByTestId("ai-map-check").locator(".am-chk-h")).toContainText(`${body.warnings} 件`);
    else await expect(page.getByTestId("ai-map-check")).toHaveCount(0);
    await expect(page.getByTestId("ai-map-places")).toHaveCount(body.places.length > 1 ? 1 : 0);
    // 行を 1 つ開いて、変える所が出る
    const first = page.getByTestId("ai-map-table").locator(".am-row:not([data-parent])").first();
    await first.locator(".am-task").click();
    await expect(first.locator(".am-panel .am-edit")).toBeVisible();
    await quality(page);
    await page.waitForTimeout(300);
    await shot(page, `real-${s.w}-${s.theme}`);
  });
}

test("早見表 1440 でメニューをたたむと「細かい値」の列が出る・下へ送っても表の見出しは上に残る", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await page.addInitScript((k) => { try { localStorage.setItem(k, "min"); } catch { /* 無視 */ } }, "cd-sidebar");
  await openMap(page, { w: 1440, h: 900, theme: "dark", expert: true });
  const chat = page.getByTestId("ai-map-row-chat");
  await expect(chat.locator(".am-det")).toBeVisible();
  await expect(chat.locator(".am-det")).toContainText("32K");
  await expect(page.getByTestId("ai-map").locator(".am-hdet")).toBeVisible();
  await quality(page);
  await page.getByTestId("ai-map-row-gateway").scrollIntoViewIfNeeded();
  await page.waitForTimeout(200);
  const head = page.getByTestId("ai-map").locator(".am-head");
  await expect(head).toBeInViewport({ ratio: 1 });
  // 見出しは行の上に重なって残る（行より上にあり、隠れていない）
  const top = await head.evaluate((e) => { const r = e.getBoundingClientRect(); return document.elementFromPoint(r.left + 8, r.top + r.height / 2)?.closest(".am-head") === e; });
  expect(top).toBe(true);
  await shot(page, "folded-1440-dark-scrolled");
});

test("早見表: 切の行は札だけ・盤の番号は出す分だけで 1 から・つながらない機械は塗らない", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await establishSession(page, context);
  await openMap(page, { w: 1440, h: 900, theme: "dark", expert: true });
  // 切: 札は作業名の横に 1 つだけ。いま使う物の欄は「入れると …」
  const gist = page.getByTestId("ai-map-row-gist");
  await expect(gist.locator(".am-offtag")).toHaveText("切");
  await expect(gist.locator(".am-now")).toHaveText("入れると long-model-name:free（OpenRouter）");
  await expect(gist.locator(".am-mx .am-g[data-k='now']")).toHaveCount(0);
  // 番号: いま動く所と同じ場所の候補は盤に出さず、残りを 1 から。開いた行は本当の順で全部
  const hard = page.getByTestId("ai-map-row-hard");
  await expect(hard.locator(".am-mx .am-g:not([data-k='now'])")).toHaveText(["2", "1"]);      // 列の順（Mac mini・Claude）
  await hard.locator(".am-task").click();
  const hops = page.getByTestId("ai-map-panel-hard").locator(".am-hops li");
  await expect(hops.filter({ hasText: "次 1" })).toContainText("HY4 Flash");
  await expect(hops.filter({ hasText: "次 3" })).toContainText(G);
  // つながらない機械を指す行き先: 塗らずに破線と理由。開いた行でも「いま」と言わない
  const rr = page.getByTestId("ai-map-row-sort_pc");
  await expect(rr.locator(".am-mx .am-g[data-k='now']")).toHaveCount(0);
  await expect(rr.locator(".am-mx .am-g[data-k='held']")).toHaveCount(1);
  await expect(rr.locator(".am-now .am-g[data-k='held']")).toHaveCount(1);
  await expect(rr.locator(".am-now")).toContainText("検索の順のまま出します");
  await rr.locator(".am-task").click();
  await expect(page.getByTestId("ai-map-panel-sort_pc").locator(".am-hops li").filter({ hasText: "いま" })).toHaveCount(0);
  await shot(page, "off-next-away-1440-dark");
});

// 長い名前・候補 5 つ・動かない従う先・読めなかった行とまとまり
const LONG = "とても長い名前の推論用ワークステーション";      // 20 字
const HARD = {
  places: [
    { ...MAP.places[0], name: LONG },
    { ...MAP.places[1], name: "控えの機械", state: "ready", note: "ゲーム中" },
    ...MAP.places.slice(2, 6),
    { id: "zen", name: "OpenCode Zen", type: "cloud", state: "ready", note: "", can_wake: false, role: null },
  ],
  warnings: 2, errors: ["クラウドの AI"],
  groups: [
    { id: "talk", label: "会話と開発", rows: [
      row("unsure", "まだ確かめていない行", { mode: "auto", now: { model: G, place: "game", reason: "", ok: null } }),
      row("five", "候補が 5 つ", { mode: "auto", now: now("gemma-4-26b-a4b-long-name", "local"), fallback: [fb(G, "pc"), fb(G, "game"), fb("a/b:free", "openrouter"), fb("Sonnet", "claude"), fb("GLM", "zen")], outside: "allowed" }),
      row("lead", "会話", { chosen: m("GPT-5 Codex", "codex"), now: now(null, "codex", "Codex が入っていません"), warn: { kind: "other", text: "Codex が入っていません" } }),
      row("follow", "題名", { mode: "inherit", inherit_from: "lead", now: { model: "GPT-5 Codex", place: "codex", reason: "会話が動かせません", ok: false } }),
      row("broken", "読めない行", { error: "読めませんでした", warn: { kind: "other", text: "読めませんでした" } }),
    ] },
    { id: "news", label: "ニュース", rows: [], error: "読めませんでした" },
  ],
};
for (const s of [{ w: 320, h: 568 }, { w: 390, h: 844 }, { w: 1440, h: 900 }]) {
  test(`早見表 ${s.w}: 20 字の機械の名前と候補 5 つでもモデル名が残る・動かない従う先は塗らない・読めない所は「読めませんでした」`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await establishSession(page, context);
    await openMap(page, { ...s, theme: "dark", expert: true, data: HARD });
    const five = page.getByTestId("ai-map-row-five");
    // モデル名に幅が残り、場所の名前は欄の中で省略される（下へ潜らない）
    const box = async (sel: string) => (await five.locator(sel).first().boundingBox())!;
    const md = await box(".am-md"), pn = await box(".am-now .am-pn"), cell = await box(".am-now");
    expect(md.width).toBeGreaterThanOrEqual(56);
    expect(pn.x + pn.width).toBeLessThanOrEqual(cell.x + cell.width + 0.5);
    expect(await five.locator(".am-now .am-pn").evaluate((e) => e.scrollWidth > e.clientWidth && getComputedStyle(e).textOverflow === "ellipsis")).toBe(true);
    await expect(five.locator(s.w < 768 ? ".am-next .am-g" : ".am-mx .am-g:not([data-k='now'])")).toHaveCount(5);
    // 従う先が動かせない行: 塗らず破線
    const follow = page.getByTestId("ai-map-row-follow");
    await expect(follow.locator(".am-g[data-k='now']")).toHaveCount(0);
    await expect(follow.locator(".am-now .am-g[data-k='held']")).toHaveCount(1);
    // 札の補足は文字で読める
    await expect(page.getByTestId("ai-map-place-pc")).toContainText("ゲーム中");
    await page.getByTestId("ai-map-place-pc").click();
    await expect(page.getByTestId("ai-map-filter-note")).toHaveText("ゲーム中");      // 長い補足は、選ぶと全部読める
    await page.getByTestId("ai-map-place-pc").click();
    // 読めなかった行・まとまり
    await expect(page.getByTestId("ai-map-row-broken")).toContainText("読めませんでした");
    await expect(page.getByTestId("ai-map-group-error-news")).toContainText("読めませんでした");
    await expect(page.getByTestId("ai-map-errors")).toContainText("クラウドの AI");
    await expect(page.getByTestId("ai-map-check").locator(".am-chk-h")).toContainText(`${HARD.warnings} 件`);      // 画面で数えた数と warnings が同じ
    // まだ確かめていない（ok: null）: 塗りは普通、開いた行に書く
    const unsure = page.getByTestId("ai-map-row-unsure");
    await expect(unsure.locator(".am-now .am-g[data-k='now']")).toHaveCount(1);
    await unsure.locator(".am-task").click();
    await expect(page.getByTestId("ai-map-panel-unsure")).toContainText("まだ確かめていない");
    await unsure.locator(".am-task").click();
    await quality(page);
    await shot(page, `hard-${s.w}-dark`);
  });
}
