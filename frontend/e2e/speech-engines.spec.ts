/** Models の「TTS / ASR」タブと、設定の機能追加の「音声（TTS / ASR）」。
 *
 * 目的: ASR と TTS が 1 つのタブに並び、使うエンジンを選べ、320px でも横にはみ出さないこと。
 * Supertonic 3 が導入済みなら、試し聞きで本物の WAV が返ること。
 * 根拠: 2026-11-19 利用者「TTS と ASR は同じ項目として追加。各 TTS / ASR の利用するエンジンを選択できるように」。 */
import { expect, test } from "@playwright/test";
import { establishSession } from "./support/session";

const shots = process.env.CONTROL_DECK_E2E_SHOTS ?? "/tmp";

for (const [width, theme] of [[320, "light"], [320, "dark"], [1280, "light"], [1280, "dark"]] as const) {
  test(`TTS / ASR tab lists engines and switches them at ${width}px (${theme})`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 900 });
    await establishSession(page, context);
    await page.addInitScript((value) => localStorage.setItem("cd-theme", value), theme);
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("/models?tab=speech");
    await expect(page.getByRole("heading", { name: "ASR（音声認識）" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "TTS（音声合成）" })).toBeVisible();
    await expect(page.locator("span", { hasText: /^Supertonic 3$/ })).toBeVisible();
    await expect(page.locator("span", { hasText: /^Haas-ja v1\.0$/ })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `${shots}/speech-tab-${width}-${theme}.png`, fullPage: true });

    const asr = page.getByLabel("ASR（音声認識）で使うエンジン");
    const before = await asr.inputValue();
    const other = before === "haas" ? "whisper" : "haas";
    const saved = page.waitForResponse((r) => r.url().endsWith("/speech/engines") && r.request().method() === "PUT");
    await asr.selectOption(other);
    expect((await saved).ok()).toBe(true);
    await page.reload();
    await expect(page.getByLabel("ASR（音声認識）で使うエンジン")).toHaveValue(other);
    const restored = page.waitForResponse((r) => r.url().endsWith("/speech/engines") && r.request().method() === "PUT");
    await page.getByLabel("ASR（音声認識）で使うエンジン").selectOption(before);
    await restored;

    // 英語の ASR が並び、選んだ ASR に対応する設定と入力フィルター（初めは推奨）が出る（2026-11-19 利用者の依頼）
    await expect(page.locator("span", { hasText: /^Parakeet TDT 0\.6B v2$/ })).toBeVisible();
    // 日英を区切りごとに聞き分ける ASR（2026-11-19 利用者「日本語と英語が交互に来るときは」）
    await expect(page.locator("span", { hasText: /^日英自動（Haas-ja \/ Parakeet）$/ })).toBeVisible();
    const filter = page.locator("[data-input-filter]");
    await expect(filter.getByRole("radio", { name: "推奨" })).toHaveAttribute("aria-checked", "true");   // 初めは推奨
    const savedPreset = page.waitForResponse((r) => r.url().endsWith("/speech/engines") && r.request().method() === "PUT");
    await filter.getByRole("radio", { name: "騒がしい場所" }).click();
    expect((await (await savedPreset).json()).selected.input_filter.vad_threshold).toBe(0.6);
    await filter.getByText("詳細な設定").click();
    const minSpeech = filter.getByLabel("声とみなす最短の長さ");
    await expect(minSpeech).toHaveValue("400");
    const savedCustom = page.waitForResponse((r) => r.url().endsWith("/speech/engines") && r.request().method() === "PUT");
    await minSpeech.fill("600");
    await minSpeech.press("Enter");
    expect((await (await savedCustom).json()).selected.input_filter.preset).toBe("custom");
    await expect(filter.getByText("カスタム", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `${shots}/speech-filter-${width}-${theme}.png`, fullPage: true });
    await filter.getByRole("radio", { name: "推奨" }).click();
    await expect(filter.getByRole("radio", { name: "推奨" })).toHaveAttribute("aria-checked", "true");

    const tts = page.getByLabel("TTS（音声合成）で使うエンジン");
    await tts.selectOption("irodori-mf");
    await expect(page.getByText("Irodori-TTS v5 Small-MF の設定", { exact: true })).toBeVisible();
    await expect(page.getByLabel("読む言語")).toHaveCount(0);
    await expect(page.getByLabel("話し方", { exact: true })).toBeVisible();
    const gender = page.getByRole("group", { name: "声の性別" });
    const chooseGender = async (label: string) => {
      const button = gender.getByRole("button", { name: label, exact: true });
      await button.click();
      await expect(button).toHaveAttribute("aria-pressed", "true");
    };
    // 別々に保存し、選んだエンジンの設定がリロードしても戻る。
    await expect(gender.getByRole("button", { name: "指定なし" })).toHaveAttribute("aria-pressed", "true");
    await chooseGender("女性");
    await tts.selectOption("irodori-cpu");
    await expect(gender.getByRole("button", { name: "指定なし" })).toHaveAttribute("aria-pressed", "true");
    await chooseGender("男性");
    await page.reload();
    await expect(gender.getByRole("button", { name: "男性" })).toHaveAttribute("aria-pressed", "true");
    await chooseGender("指定なし");
    await tts.selectOption("irodori-mf");
    await expect(gender.getByRole("button", { name: "女性" })).toHaveAttribute("aria-pressed", "true");
    await chooseGender("指定なし");
    await page.getByText("キャストの声・見本音声", { exact: true }).click();
    await expect(page.locator('input[type="file"][accept*="wav"]')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `${shots}/speech-mf-${width}-${theme}.png`, fullPage: true });
    await tts.selectOption("supertonic-3");
    await expect(page.getByLabel("読む言語")).toBeVisible();
    const engines = await (await page.request.get("/api/v1/speech/engines")).json();
    if (engines.engines.some((e: { id: string; ready: boolean }) => e.id === "supertonic-3" && e.ready)) {
      const spoken = page.waitForResponse((r) => r.url().endsWith("/speech/tts"));
      await page.getByRole("button", { name: "再生", exact: true }).click();
      const response = await spoken;
      expect(response.status()).toBe(200);
      expect(response.headers()["content-type"]).toBe("audio/wav");
      await expect(page.locator("audio")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.screenshot({ path: `${shots}/speech-tab-played-${width}-${theme}.png`, fullPage: true });
    }
    expect(errors).toEqual([]);
  });
}

test("Supertonic 3 is offered under 音声 in the feature list", async ({ page, context }) => {
  await page.setViewportSize({ width: 320, height: 900 });
  await establishSession(page, context);
  await page.goto("/settings/features");
  const row = page.locator("#feature-supertonic-3");
  await row.scrollIntoViewIfNeeded();
  await expect(row).toBeVisible();
  await expect(page.getByRole("heading", { name: /音声（TTS \/ ASR）/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await row.screenshot({ path: `${shots}/speech-feature-320.png` });
});

test("CPU rerankers are installed and chosen in Models > Embed / Reranker", async ({ page, context }) => {
  // 2026-11-20 利用者「Models タブで導入できるように。どのモデルを使うか選べるように」。
  // 会話と Knowledge・Workflow で別に選ぶ。未導入のものは選べない。設定の機能追加には出さない
  await establishSession(page, context);
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/models?tab=embed");
    const panel = page.locator("[data-retrieval-models]");
    await expect(panel).toBeVisible();
    // ruri は GPU（fp16）だけ、控えは CPU の xsmall。CPU にするとかなり遅くなるものは CPU / GPU を切り替えない
    // （2026-11-20 利用者。CPU の ruri は 8〜12 秒、bge-m3 の資料の保存は約 20 倍、Qwen3 4B も遅い）
    for (const id of ["ruri-reranker-gpu", "xsmall-reranker", "bge-m3", "qwen3-reranker-4b"]) {
      const card = page.locator(`#retrieval-${id}`);
      await expect(card).toBeVisible();
      await expect(card.getByRole("button", { name: "導入" })).toBeVisible();
    }
    await expect(page.locator("#retrieval-ruri-reranker")).toHaveCount(0);
    await expect(page.locator("[data-device-toggle]")).toHaveCount(0);
    const chat = panel.locator("select").first();
    await expect(chat).toHaveValue("auto");
    await expect(chat.locator('option[value="xsmall-reranker"]')).toHaveAttribute("disabled", "");   // 未導入
    await expect(panel.locator('[data-in-use="chat"]')).toContainText("未導入");   // 検証用には reranker が無い
    await chat.selectOption("none");
    await expect(panel.locator('[data-in-use="chat"]')).toContainText("並べ替えない");
    await chat.selectOption("auto");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await panel.screenshot({ path: `${shots}/retrieval-models-${width}.png` });
  }
  await page.goto("/settings/features");
  await expect(page.locator("#feature-ruri-reranker")).toHaveCount(0);
});

test("irodori-cpu offers cast, WAV, and private mic choices at iPhone width", async ({ page, context }) => {
  // Production LAN HTTP is not a secure mic context; a mobile user must still see the WAV fallback.
  await page.addInitScript(() => { Object.defineProperty(window, "isSecureContext", { value: false }); });
  await page.setViewportSize({ width: 390, height: 844 });
  await establishSession(page, context);
  await page.goto("/models?tab=speech");
  const engine = page.getByLabel("TTS（音声合成）で使うエンジン");
  const before = await engine.inputValue();
  try {
    await engine.selectOption("irodori-cpu");
    await page.getByText("キャストの声・見本音声", { exact: true }).click();
    const source = page.getByLabel("見本の取得元");
    await expect(source.getByRole("option", { name: "採用済みのキャストの声" })).toHaveCount(1);
    await source.selectOption("mic");
    await expect(page.getByText(/マイク録音には HTTPS/)).toBeVisible();
    await expect(page.getByRole("button", { name: "マイクで録音" })).toHaveCount(0);
    await source.selectOption("wav");
    await expect(page.locator('input[type="file"][accept*="wav"]')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  } finally {
    await engine.selectOption(before);
  }
});

test("Mac では CPU の ruri と BGE の導入を追跡し、AMD 用や Qwen3 は出さない", async ({ page, context }) => {
  await establishSession(page, context);
  await page.route("**/api/v1/models/llama/status", (route) => route.fulfill({ json: { installed: true } }));
  await page.route("**/api/v1/models/retrieval", (route) => route.fulfill({ json: {
    cpu_rerankers: [{ id: "ruri-reranker", device: "cpu", name: "ruri", accuracy: "FP32", speed: "", memory: "" }],
    selection: { chat: "auto", knowledge: "auto" }, choices: ["auto", "ruri", "none"], in_use: { chat: "none", knowledge: "none" },
  } }));
  await page.route("**/api/v1/models/llama/role-presets", (route) => route.fulfill({ json: {
    presets: [{ id: "bge-m3", label: "BGE-M3", role: "embedding" }],
  } }));
  await page.route("**/api/v1/models/llama/role-presets/bge-m3/install-jobs", (route) => route.fulfill({ json: { job_id: "bge" } }));
  await page.route("**/api/v1/models/retrieval/cpu/ruri-reranker/install-jobs", (route) => route.fulfill({ json: { job_id: "ruri" } }));
  await page.route("**/api/v1/jobs/*", (route) => route.fulfill({ json: {
    status: "running", progress: { status: "モデルを取得中", completed: 1, total: 2 },
  } }));
  for (const width of [320, 1280]) {
    await page.setViewportSize({ width, height: 850 });
    await page.goto("/models?tab=embed");
    const panel = page.locator("[data-retrieval-models]");
    await expect(panel).toBeVisible();
    await expect(panel).not.toContainText(/Qwen3|ruri の GPU|xsmall/);
    for (const id of ["ruri-reranker", "bge-m3"]) {
      const card = page.locator(`#retrieval-${id}`);
      await card.getByRole("button", { name: "導入" }).click();
      await expect(card).toContainText("モデルを取得中（50%）");
    }
    await panel.screenshot({ path: `${shots}/retrieval-mac-${width}.png` });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
});
