import { mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { mockNews } from "./support/news-mock";
import { mockNoesis } from "./support/news-noesis-mock";

/** 目的: News を「Noesis の窓」として作り直した画面（/news）を確かめる。API は page.route の模擬（本物の Noesis の応答の形・点 10,000 の地図）。外へ通信しない・本番の Noesis に触れない。
 *  守ること: ①今日＝Noesis の札・変化と食い違いの 1 行・分野ごとの今週の流れ・放送局が続く ②記事の板（訳・原文・関係する物）→ 物の板（関係・最近の記事）→ 地図へ・同じものを Noesis で開く道
 *  ③変化＝件数・食い違いの組（どちらが正しいかは言わない）・タブの印・古い Noesis では断り書き ④地図＝点と線の数が Noesis の応答と同じ（間引かない）・見え方 4 つ・点を押すと記事と関係へ・探すと寄る
 *  ⑤検索＝行ごとに出どころの札（Noesis・どのつなぎ先か／ControlDeck）⑥つないでいない＝変化・地図のタブを出さず今までどおり／届かない・写しが遅れている＝帯で知らせ、手元の記事は出る
 *  ⑦PC 幅・390px・320px で横にあふれない・ライトとダーク。写真は ~/ControlDeck-評価/2026-12-02-Newsの改修-写真/。
 *  評価: 見える文言・testid・地図の入れ物の data-nodes／data-edges（描いた数）・リンクの href。
 *  対象: feature:news, file:frontend/src/pages/News.tsx, file:frontend/src/features/news/noesis/NoesisPanels.tsx, file:frontend/src/features/news/noesis/MapCanvas.tsx, file:frontend/src/features/news/noesis/Sheets.tsx
 *  根拠: 2026-12-02 利用者「ControlDeck の NEWS 画面も Noesis と協調できるように大改修して。ただし、地図とかも見たい」・AGENTS.md「UI ルール」（320px・ダーク／ライト・不要な表示は隠す）。 */
const SHOTS = `${homedir()}/ControlDeck-評価/2026-12-02-Newsの改修-写真`;
mkdirSync(SHOTS, { recursive: true });
const SIZES = [[1280, 900], [390, 844], [320, 700]] as const;
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const scheme = async (page: Page, s: "light" | "dark") => { await page.emulateMedia({ colorScheme: s }); await page.evaluate((v) => document.documentElement.classList.toggle("dark", v === "dark"), s); };
const shot = async (page: Page, name: string) => { await page.waitForTimeout(500); await page.screenshot({ path: `${SHOTS}/${name}.png` }); };      // 入ってくる動きが済んでから撮る
async function open(page: Page, context: Parameters<typeof establishSession>[1], width: number, height: number, mode: Parameters<typeof mockNoesis>[1] = "ok", path = "/news", opts: Parameters<typeof mockNoesis>[2] & { again?: boolean } = {}) {
  await page.setViewportSize({ width, height });
  await mockNews(page, { hubIds: true });
  const noesis = await mockNoesis(page, mode, opts);
  if (!opts.again) await establishSession(page, context);
  await page.goto(path);
  await expect(page.getByTestId("news-shell")).toHaveAttribute("data-noesis", mode);
  return noesis;
}

for (const [width, height] of SIZES) {
  test(`News（Noesis の窓）: 今日・記事の板・物の板・地図への行き来（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await open(page, context, width, height);
    await expect(page.getByTestId("noesis-chip")).toContainText("Noesis・写し");
    const tabs = page.getByRole("tablist", { name: "表示" }).getByRole("tab");
    await expect(tabs).toHaveText(["今日", "話題", "新着", /変化/, "地図", "アーカイブ"]);
    await expect(page.getByRole("tab", { name: /変化/ }).getByLabel("食い違い 2 組")).toBeVisible();      // 要対応の印は常に出す
    await expect(page.getByTestId("noesis-pulse")).toContainText("変化 3 件・食い違い 2 組");
    await expect(page.getByTestId("noesis-field")).toHaveCount(4);
    if (width >= 1000) {      // 広い画面は最初 3 分野（放送局を下へ押し出さない）。残りは開く
      await expect(page.getByTestId("noesis-field").nth(3)).toBeHidden();
      await page.getByRole("button", { name: "ほかの分野 1 件" }).click();
      await expect(page.getByTestId("noesis-field").nth(3)).toBeVisible();
      await page.getByRole("button", { name: "分野をたたむ" }).click();
    }
    await expect(page.getByTestId("noesis-band")).toHaveCount(0);      // 順調なときは帯を出さない
    await expect(page.getByTestId("news-root")).toBeVisible();        // 放送局は今日の下に続く
    expect(await noOverflow(page)).toBe(true);
    for (const s of ["light", "dark"] as const) { await scheme(page, s); await shot(page, `今日-${width}-${s}`); }
    // 記事の板: 訳が先・原文へ切り替え・関係する物
    await page.getByTestId("noesis-field").first().getByRole("button", { name: /llama\.cpp が新しい量子化/ }).click();
    const sheet = page.getByRole("dialog", { name: "記事" });
    await expect(sheet.getByTestId("noesis-article-title")).toHaveText("llama.cpp が新しい量子化 UD-IQ4 に対応、32GB で 30B 級が動く");
    await expect(sheet.getByText("32GB の GPU 1 枚で 30B 級が動くようになった")).toBeVisible();
    await shot(page, `記事の板-${width}-dark`);
    await sheet.getByRole("button", { name: "原文" }).click();
    await expect(sheet.getByTestId("noesis-article-title")).toHaveText(/llama\.cpp adds UD-IQ4/);
    await expect(sheet.getByTestId("open-in-noesis").last()).toHaveAttribute("href", /^http:\/\/pc\.test:8790\/find\?q=llama\.cpp/);
    await expect(sheet.getByRole("link", { name: "元の記事" })).toHaveAttribute("href", "https://example.com/llama-ud-iq4");
    // 物の板へ → 最近の記事 → 戻る → 地図で見る
    await sheet.getByTestId("noesis-article-things").getByRole("button", { name: "llama.cpp" }).click();
    const thing = page.getByRole("dialog", { name: "物" });
    await expect(thing.getByTestId("noesis-thing")).toContainText("GGUF 形式のモデルを CPU と GPU で動かす");
    await expect(thing.getByTestId("noesis-thing-articles").getByRole("button")).toHaveCount(3);
    await expect(thing.getByTestId("open-in-noesis")).toHaveAttribute("href", "http://pc.test:8790/entities/72");
    await scheme(page, "light");
    await shot(page, `物の板-${width}-light`);
    await thing.getByRole("button", { name: "戻る" }).click();
    await expect(page.getByRole("dialog", { name: "記事" })).toBeVisible();
    await page.getByRole("dialog", { name: "記事" }).getByTestId("noesis-article-things").getByRole("button", { name: "llama.cpp" }).click();
    await page.getByTestId("thing-to-map").click();
    await expect(page).toHaveURL(/tab=map&thing=72/);
    await expect(page.getByTestId("noesis-map")).toHaveAttribute("data-ready", "true", { timeout: 15_000 });
    await expect(page.getByTestId("map-pick")).toContainText("物 72");      // 物の板の「地図で見る」は、その物（id 72）を地図で選んで寄る
    await shot(page, `地図-物から-${width}-light`);
    expect(await noOverflow(page)).toBe(true);
  });

  test(`News（Noesis の窓）: 変化と食い違い（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await open(page, context, width, height);
    await page.getByTestId("noesis-pulse").click();
    await expect(page).toHaveURL(/tab=changes/);
    const panel = page.getByTestId("noesis-changes");
    await expect(panel.locator(".nn-stat b")).toHaveText(["5", "3", "2"]);
    await expect(panel.getByTestId("noesis-watch-thing")).toHaveCount(3);      // 変化なしの 2 件は畳む
    await expect(panel.getByTestId("noesis-conflict").first()).toContainText("74 tok/s");
    await expect(panel.getByTestId("noesis-conflict").first()).toContainText("61 tok/s");
    await expect(panel.getByText("どちらが正しいかは判定しません")).toBeVisible();
    await expect(panel.getByText("変化なし 2 件")).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
    for (const s of ["light", "dark"] as const) { await scheme(page, s); await shot(page, `変化-${width}-${s}`); }
    await panel.getByTestId("noesis-watch-thing").first().getByRole("button", { name: "くわしく" }).click();
    await expect(page.getByRole("dialog", { name: "物" })).toBeVisible();
  });

  test(`News（Noesis の窓）: 地図は点・線を間引かず、見え方を切り替えられる（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    test.setTimeout(90_000);
    await open(page, context, width, height, "ok", "/news?tab=map");
    const map = page.getByTestId("noesis-map");
    await expect(map).toHaveAttribute("data-ready", "true", { timeout: 20_000 });
    await expect(map).toHaveAttribute("data-nodes", "10000");      // 点の数は Noesis の応答と同じ（間引かない）
    await expect(map).toHaveAttribute("data-edges", "9717");
    await expect(page.getByTestId("map-note")).toContainText("点 10,000・線 9,717");
    const stat = () => map.evaluate((el) => (el as unknown as { __map: { redraw: () => { ms: number; drawn: number; labels: number; nodes: number; ratio: number } } }).__map.redraw());
    const first = await stat();
    expect(first.drawn).toBeGreaterThan(9000);       // 全体が画面に入っている（遠くの 3% は外でもよい）
    expect(first.labels).toBeGreaterThanOrEqual(8);  // 重要な 8 点の名前はいつも出る
    console.log(`MAP ${width}px 銀河: 描画 ${first.ms} ms・画面内 ${first.drawn} 点・名前 ${first.labels}`);
    // 点の色がまとまりごとに分かれて出ている（背景ではない色の画素がある）
    const painted = await map.locator("canvas").evaluate((cv) => { const c = cv as HTMLCanvasElement, d = c.getContext("2d")!.getImageData(0, 0, c.width, c.height).data, set = new Set<number>(); for (let i = 0; i < d.length; i += 4 * 97) set.add((d[i] << 16) | (d[i + 1] << 8) | d[i + 2]); return set.size; });
    expect(painted).toBeGreaterThan(20);
    for (const s of ["dark", "light"] as const) { await scheme(page, s); await page.waitForTimeout(250); await shot(page, `地図-銀河-${width}-${s}`); }
    await scheme(page, "dark");
    for (const preset of ["星座", "恒星系", "天の川"] as const) {
      await page.getByRole("group", { name: "見え方" }).getByRole("button", { name: preset }).click();
      await expect(page.getByTestId("noesis-map-panel")).toHaveAttribute("data-preset", preset);
      await expect(map).toHaveAttribute("data-nodes", "10000");
      await page.waitForTimeout(350);
      const s = await stat();
      console.log(`MAP ${width}px ${preset}: 描画 ${s.ms} ms・画面内 ${s.drawn} 点・名前 ${s.labels}`);
      await shot(page, `地図-${preset}-${width}-dark`);
    }
    await page.getByRole("group", { name: "見え方" }).getByRole("button", { name: "銀河" }).click();
    // 探すと一致へ寄る → 点を押す → 記事と関係へ
    await page.getByRole("searchbox", { name: "地図で探す" }).fill("Strata");
    await expect.poll(async () => (await stat()).ratio).toBeLessThan(1);
    await shot(page, `地図-探す-${width}-dark`);
    await page.getByRole("searchbox", { name: "地図で探す" }).fill("");
    await map.evaluate((el) => (el as unknown as { __map: { tap: (id: number) => void } }).__map.tap(1));
    const pick = page.getByTestId("map-pick");
    await expect(pick).toContainText("llama.cpp");
    await expect(pick.getByTestId("open-in-noesis")).toHaveAttribute("href", "http://pc.test:8790/map?focus=1");
    await page.waitForTimeout(250);
    await shot(page, `地図-点を選ぶ-${width}-dark`);
    await pick.getByTestId("map-pick-open").click();
    await expect(page.getByRole("dialog", { name: "物" }).getByTestId("noesis-thing-articles")).toBeVisible();
    await page.getByRole("dialog", { name: "物" }).getByTestId("noesis-thing-articles").getByRole("button").first().click();
    await expect(page.getByRole("dialog", { name: "記事" }).getByTestId("noesis-article")).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
  });

  test(`News（Noesis の窓）: つないでいない・届かない・写しが遅れている（${width}px）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    // つないでいない: 変化・地図のタブを出さず、今までどおり手元の記事で動く
    await open(page, context, width, height, "off");
    await expect(page.getByRole("tablist", { name: "表示" }).getByRole("tab")).toHaveText(["今日", "新着", "アーカイブ"]);
    await expect(page.getByTestId("noesis-chip")).toHaveAttribute("href", "/settings/news");
    await expect(page.getByTestId("noesis-band")).toContainText("Noesis 未接続");
    await expect(page.getByTestId("noesis-today")).toHaveCount(0);
    await expect(page.getByTestId("onair-title")).toBeVisible();
    expect(await noOverflow(page)).toBe(true);
    await scheme(page, "dark");
    await shot(page, `未接続-${width}-dark`);
    // 届かない: 帯で知らせ、手元の記事は出る。変化・地図は理由を出す
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await open(page, context, width, height, "down", "/news", { again: true });
    await expect(page.getByTestId("noesis-band")).toContainText("Noesis に届きません");
    await expect(page.getByTestId("onair-title")).toBeVisible();
    await shot(page, `届かない-今日-${width}-dark`);
    await page.getByRole("tab", { name: "変化" }).click();
    await expect(page.getByTestId("noesis-unavailable")).toContainText("Noesis に届きません");
    await page.getByRole("tab", { name: "地図" }).click();
    await expect(page.getByTestId("noesis-unavailable")).toContainText("Noesis に届きません");
    await scheme(page, "light");
    await shot(page, `届かない-地図-${width}-light`);
    await page.getByTestId("noesis-chip").click();
    await expect(page.getByTestId("noesis-links")).toContainText("届かない");
    await shot(page, `届かない-つながり-${width}-light`);
    await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click();
    // 写しが遅れている: 正本から読んでいることを 1 行で。中身は出る
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await open(page, context, width, height, "lagging", "/news", { again: true });
    await expect(page.getByTestId("noesis-band")).toContainText("21,480 件遅れている");
    await expect(page.getByTestId("noesis-field")).toHaveCount(4);
    await expect(page.getByTestId("noesis-chip")).toContainText("写しが遅れています");
    expect(await noOverflow(page)).toBe(true);
    await shot(page, `写しの遅れ-${width}-light`);
  });
}

test("News（Noesis の窓）: 今週の流れの札の見出しを押すと、同じ話題の記事が開く（札・件数もその見出しのもの）", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await open(page, context, 390, 844);
  const field = page.getByTestId("noesis-field").nth(1);      // GPU・ハード: 2 枚。2 枚目を押して 1 枚目の記事が開く、のずれを見つける
  await expect(field).toContainText("R9700 を 2 枚で並べたときの PCIe の帯域の影響");
  const second = field.locator(".nn-head").nth(1);
  await expect(second.locator("small")).toHaveText("level1techs");      // 出どころが 1 社のときは出どころ名
  await expect(field.locator(".nn-head").first().locator("small")).toHaveText("5 社");
  await expect(field.locator(".nn-chips").nth(0)).toContainText("ROCm");
  await expect(field.locator(".nn-chips").nth(1)).toContainText("R9700");
  await expect(field.locator(".nn-chips").nth(1)).not.toContainText("ROCm");
  await second.click();
  const sheet = page.getByRole("dialog", { name: "記事" });
  await expect(sheet.getByTestId("noesis-article-title")).toHaveText("R9700 を 2 枚で並べたときの PCIe の帯域の影響");
  await sheet.getByRole("button", { name: "閉じる" }).click();
  await field.locator(".nn-head").first().click();
  await expect(page.getByRole("dialog", { name: "記事" }).getByTestId("noesis-article-title")).toHaveText("ROCm 7.2 公開、RDNA4 の Flash Attention が高速化");
});

test("News（Noesis の窓）: 検索は出どころの札を出す・記事のカードから関係へ・古い Noesis の断り書き", async ({ page, context }) => {
  test.skip(!hasSession(), "ログイン情報がありません");
  await open(page, context, 390, 844);
  await page.getByRole("button", { name: "検索を開く" }).click();
  const box = page.getByRole("searchbox", { name: "アーカイブ全体を検索" });
  await page.getByRole("button", { name: "Noesis を探す" }).click();
  await box.fill("llama.cpp");
  await expect(page.getByRole("heading", { name: "「llama.cpp」の Noesis での検索結果" })).toBeVisible();
  const rows = page.getByTestId("noesis-results").getByRole("button");
  await expect(rows).toHaveCount(4);
  await expect(page.getByTestId("origin-badge")).toHaveText(["Noesis・推論 PC", "Noesis・推論 PC", "Noesis・推論 PC", "Noesis・研究用 Noesis"]);      // どの Noesis から来たか
  await expect(rows.nth(1)).toHaveAttribute("data-kind", "thing");
  await scheme(page, "dark");
  await shot(page, "検索-Noesis-390-dark");
  await rows.nth(1).click();
  await expect(page.getByRole("dialog", { name: "物" })).toBeVisible();
  await page.getByRole("dialog", { name: "物" }).getByRole("button", { name: "閉じる" }).click();
  // 全文（手元）: 出どころは ControlDeck
  await page.getByRole("button", { name: "全文", exact: true }).click();
  await box.fill("Qwen");
  await expect(page.getByTestId("origin-badge")).toHaveText("ControlDeck・手元の記事");
  await shot(page, "検索-手元-390-dark");
  // 新着の記事のカード: Noesis から同期した記事（hub_id つき）は「関係」から板へ
  await box.fill("");
  await page.getByRole("button", { name: "検索を閉じる" }).click();
  await page.getByRole("tab", { name: "新着" }).click();
  await expect(page.getByTestId("card-noesis")).toHaveCount(4);
  await page.getByTestId("card-noesis").first().click();
  await expect(page.getByRole("dialog", { name: "記事" }).getByTestId("noesis-article-things")).toBeVisible();
  // 古い Noesis（食い違いの API が無い）: 変化は出し、断り書きを添える
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await open(page, context, 390, 844, "ok", "/news?tab=changes", { conflictsSupported: false, again: true });
  await expect(page.getByTestId("conflicts-unsupported")).toBeVisible();
  await expect(page.getByTestId("noesis-watch-thing")).toHaveCount(3);
});
