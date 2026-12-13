import { mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNews } from "./support/news-mock";
import { mockNoesis } from "./support/news-noesis-mock";

/** 目的: News の「話題」（話題のランキング。Noesis の出来事を 並べ方・分野・期間 で並べ直した上位 20 件）を確かめる。API は page.route の模擬。外へ通信しない・本番の Noesis に触れない。
 *  守ること: ①既定は「記事が多い」・7 日・全分野で 20 件 ②並べ方・分野・期間を選ぶと並び直る（伸びでは「24時間で +N」が出る）③次の 20 件で続きが読める ④行を押すと出来事の記事の一覧→記事の板へ進める
 *  ⑤選んだ並べ方・分野・期間は再読み込みしても覚える ⑥つないでいないときは「話題」のタブを出さない ⑦PC 幅・320px で横にあふれない・ライトとダーク。撮影は ~/ControlDeck-評価/2026-12-13-話題のランキング/。
 *  評価: 見える文言・testid・行の順（題）・ボタンの押下状態。
 *  対象: feature:news, file:frontend/src/features/news/noesis/TopicsPanel.tsx, file:frontend/src/features/news/noesis/Sheets.tsx, file:frontend/src/pages/News.tsx
 *  根拠: 2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示することは可能か？」・AGENTS.md「UI ルール」。 */
const SHOTS = `${homedir()}/ControlDeck-評価/2026-12-13-話題のランキング`;
mkdirSync(SHOTS, { recursive: true });
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const scheme = async (page: Page, s: "light" | "dark") => { await page.emulateMedia({ colorScheme: s }); await page.evaluate((v) => document.documentElement.classList.toggle("dark", v === "dark"), s); };
const shot = async (page: Page, name: string) => { await page.waitForTimeout(500); await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
async function open(page: Page, context: Parameters<typeof establishSession>[1], width: number, height: number, mode: Parameters<typeof mockNoesis>[1] = "ok") {
  await page.setViewportSize({ width, height });
  await mockNews(page, { hubIds: true });
  await mockNoesis(page, mode);
  await establishSession(page, context);
  await page.goto("/news?tab=topics");
  await expect(page.getByTestId("news-shell")).toHaveAttribute("data-noesis", mode);
}

for (const [width, height] of [[1280, 900], [320, 700]] as const) {
  test(`News の話題: 並べ方・分野・期間・続き・出来事の板・覚える（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.addInitScript(() => { if (!sessionStorage.getItem("seen")) { sessionStorage.setItem("seen", "1"); localStorage.removeItem("control-deck:news-topics"); } });
    await open(page, context, width, height);
    const rows = page.getByTestId("topic-row");
    const fieldBtn = (name: string) => page.getByRole("group", { name: "分野" }).getByRole("button", { name, exact: true });
    await expect(rows).toHaveCount(20);
    await expect(page.getByRole("button", { name: "記事が多い", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(rows.first()).toContainText("OpenAI と Anthropic が共同声明");
    expect(await noOverflow(page)).toBe(true);
    for (const s of ["light", "dark"] as const) { await scheme(page, s); await shot(page, `${width}-${s}-記事が多い`); }
    await scheme(page, "light");

    await page.getByRole("button", { name: "出どころが多い", exact: true }).click();
    await expect(page.getByRole("button", { name: "出どころが多い", exact: true })).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "伸び", exact: true }).click();
    await expect(rows.first()).toContainText("24時間で +");
    await shot(page, `${width}-light-伸び`);

    await fieldBtn("ゲーム").click();
    await expect(fieldBtn("ゲーム")).toHaveAttribute("aria-pressed", "true");
    await expect(rows).toHaveCount(11);      // 45 件を 4 分野に割った（ゲームは 11 件）
    for (let i = 0; i < 11; i++) await expect(rows.nth(i)).toContainText("ゲーム");
    await shot(page, `${width}-light-分野ゲーム`);
    await page.getByRole("button", { name: "24時間", exact: true }).click();
    await expect(page.getByRole("button", { name: "24時間", exact: true })).toHaveAttribute("aria-pressed", "true");

    await page.reload();      // 選びは覚える
    await expect(page.getByRole("button", { name: "伸び", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(fieldBtn("ゲーム")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("button", { name: "24時間", exact: true })).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "7日", exact: true }).click();
    await fieldBtn("すべて").click();
    await page.getByRole("button", { name: "記事が多い", exact: true }).click();
    await expect(rows).toHaveCount(20);
    await page.getByTestId("topics-more").click();
    await expect(rows).toHaveCount(40);
    await expect(rows.nth(39)).toContainText("話題 40");
    expect(await noOverflow(page)).toBe(true);

    await rows.nth(1).click();      // 出来事の記事の一覧 → 記事の板
    await expect(page.getByTestId("noesis-event")).toBeVisible();
    await expect(page.getByTestId("noesis-event-articles").locator("button")).toHaveCount(3);
    await shot(page, `${width}-light-出来事の板`);
    await page.getByTestId("noesis-event-articles").locator("button").first().click();
    await expect(page.getByTestId("noesis-article")).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
  });
}

test("News の話題: つないでいないときはタブを出さない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await open(page, context, 390, 844, "off");
  await expect(page.getByRole("tablist", { name: "表示" }).getByRole("tab")).toHaveText(["今日", "新着", "アーカイブ"]);
  await expect(page.getByTestId("topics-panel")).toHaveCount(0);
});
