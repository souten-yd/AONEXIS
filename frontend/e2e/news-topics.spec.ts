import { mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNews } from "./support/news-mock";
import { mockNoesis } from "./support/news-noesis-mock";

/** 目的: News の「話題」（話題のランキング。Noesis の出来事を 並べ方・分野・期間 で並べ直した上位 20 件。おすすめは「あなたに」と「世の中の大きな話題」の 2 つの見出し）を確かめる。API は page.route の模擬。外へ通信しない・本番の Noesis に触れない。
 *  守ること: ①既定はおすすめ（あなたに＋世の中の大きな話題の 2 つの見出し。あなたには件数が可変・0 件の日は 1 行の案内）・7 日・全分野 ②並べ方・分野・期間を選ぶと並び直る（伸びでは「24時間で +N」が出る）③次の 20 件で続きが読める ④行を押すと出来事の記事の一覧→記事の板へ進める
 *  ⑤選んだ並べ方・分野・期間は再読み込みしても覚える ⑥つないでいないときは「話題」のタブを出さない ⑦PC 幅・320px で横にあふれない・ライトとダーク。撮影は ~/ControlDeck-評価/2026-12-13-話題のランキング/。
 *  評価: 見える文言・testid・行の順（題）・ボタンの押下状態。
 *  対象: feature:news, file:frontend/src/features/news/noesis/TopicsPanel.tsx, file:frontend/src/features/news/noesis/Sheets.tsx, file:frontend/src/pages/News.tsx
 *  根拠: 2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示することは可能か？」・AGENTS.md「UI ルール」。 */
const SHOTS = `${homedir()}/ControlDeck-評価/2026-12-13-話題のランキング`;
mkdirSync(SHOTS, { recursive: true });
// ページ全体だけでなく、話題の行の右端も画面の内側にあること（2026-12-13: 並べ方を 1 行にした直しで格子の列が広がり、行が右で切れていたのにページの幅は変わらず見逃した）
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth
  && [...document.querySelectorAll('[data-testid="topic-row"], [data-testid="topic-why"]')].every((el) => el.getBoundingClientRect().right <= window.innerWidth + 1));
const scheme = async (page: Page, s: "light" | "dark") => { await page.emulateMedia({ colorScheme: s }); await page.evaluate((v) => document.documentElement.classList.toggle("dark", v === "dark"), s); };
const shot = async (page: Page, name: string) => { await page.waitForTimeout(500); await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
async function open(page: Page, context: Parameters<typeof establishSession>[1], width: number, height: number, mode: Parameters<typeof mockNoesis>[1] = "ok", opts: Parameters<typeof mockNoesis>[2] = {}) {
  let noesis: Awaited<ReturnType<typeof mockNoesis>> | undefined;
  await page.setViewportSize({ width, height });
  await mockNews(page, { hubIds: true });
  noesis = await mockNoesis(page, mode, opts);
  await establishSession(page, context);
  await page.goto("/news?tab=topics");
  await expect(page.getByTestId("news-shell")).toHaveAttribute("data-noesis", mode);
  return noesis;
}

for (const [width, height] of [[1280, 900], [320, 700]] as const) {
  test(`News の話題: 並べ方・分野・期間・続き・出来事の板・覚える（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.addInitScript(() => { if (!sessionStorage.getItem("seen")) { sessionStorage.setItem("seen", "1"); localStorage.removeItem("control-deck:news-topics"); } });
    const noesis = await open(page, context, width, height);
    const rows = page.getByTestId("topic-row");
    const fieldBtn = (name: string) => page.getByRole("group", { name: "分野" }).getByRole("button", { name, exact: true });
    await expect(rows).toHaveCount(17);      // あなたに 12 件（関心に近いものだけ・可変）＋ 世の中の大きな話題 5 件
    await expect(page.getByRole("button", { name: "おすすめ", exact: true })).toHaveAttribute("aria-pressed", "true");      // 既定はおすすめ（続きは出さない）
    const you = page.getByTestId("topics-you"), big = page.getByTestId("topics-big");
    await expect(you.getByRole("heading", { name: /^あなたに/ })).toBeVisible();
    await expect(big.getByRole("heading", { name: /^世の中の大きな話題/ })).toBeVisible();
    await expect(you.getByTestId("topic-row")).toHaveCount(12);
    await expect(big.getByTestId("topic-row")).toHaveCount(5);
    await expect(you.getByTestId("topic-why").first()).toContainText("関心: ローカル LLM の使い方");      // 関心の見出しは最も近い関心の行
    await expect(big.getByTestId("topic-why").first()).not.toContainText("関心");
    await expect(you.locator(".nn-tp-rank").first()).toHaveText("1");
    await expect(big.locator(".nn-tp-rank").first()).toHaveText("1");      // 順位は見出しごとに 1 から
    await expect(page.getByTestId("topics-you-empty")).toHaveCount(0);
    await expect(page.getByTestId("topics-more")).toHaveCount(0);
    expect(await noOverflow(page)).toBe(true);
    for (const s of ["light", "dark"] as const) { await scheme(page, s); await shot(page, `${width}-${s}-おすすめ`); }
    await scheme(page, "light");
    await expect.poll(() => noesis!.seen.length).toBeGreaterThanOrEqual(17);      // 表示した出来事を 1 回でまとめて送る
    expect(noesis!.seen.every((x) => (x as { action: string }).action === "view")).toBe(true);
    await page.getByRole("button", { name: "記事が多い", exact: true }).click();
    await expect(rows.first()).toContainText("OpenAI と Anthropic が共同声明");
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `${width}-light-記事が多い`);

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
    await expect.poll(() => noesis!.seen.some((x) => (x as { action: string; text?: string }).action === "open" && Boolean((x as { text?: string }).text))).toBe(true);
    await expect(page.getByTestId("noesis-event")).toBeVisible();
    await expect(page.getByTestId("noesis-event-articles").locator("button")).toHaveCount(3);
    await shot(page, `${width}-light-出来事の板`);
    await page.getByTestId("noesis-event-articles").locator("button").first().click();
    await expect(page.getByTestId("noesis-article")).toBeVisible();
    expect(noesis!.seen.some((x) => (x as { article_id?: number; action: string }).article_id === 101 && (x as { action: string }).action === "open")).toBe(true);
    expect(await noOverflow(page)).toBe(true);
  });
}

for (const [width, height, noInterest] of [[1280, 900, false], [320, 700, true]] as const) {
  test(`News の話題: 関心に合う話題が無い日は「あなたに」を 0 件にして 1 行の案内を出す（${width}px・大きな話題は出る）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.addInitScript(() => localStorage.removeItem("control-deck:news-topics"));
    await open(page, context, width, height, "ok", { you: 0, noInterest });
    await expect(page.getByTestId("topics-you").getByRole("heading", { name: /^あなたに/ })).toBeVisible();
    await expect(page.getByTestId("topics-you").getByTestId("topic-row")).toHaveCount(0);
    await expect(page.getByTestId("topics-you-empty")).toContainText(noInterest ? "関心の文を書くと" : "関心に合う話題がありませんでした");
    await expect(page.getByTestId("topics-you-empty").getByRole("link", { name: "設定へ" })).toBeVisible();
    await expect(page.getByTestId("topics-big").getByTestId("topic-row")).toHaveCount(5);
    expect(await noOverflow(page)).toBe(true);
    for (const s of ["light", "dark"] as const) { await scheme(page, s); await shot(page, `${width}-${s}-あなたに0件`); }
  });
}

test("News の話題: つないでいないときはタブを出さない", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await open(page, context, 390, 844, "off");
  await expect(page.getByRole("tablist", { name: "表示" }).getByRole("tab")).toHaveText(["今日", "新着", "アーカイブ"]);
  await expect(page.getByTestId("topics-panel")).toHaveCount(0);
});
