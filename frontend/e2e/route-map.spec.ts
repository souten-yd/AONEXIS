// 目的: ルートマップの画面（GET /api/v1/route-map の実データ）が、
//  - 最初の画面で全体（本数・守りのないルートの印・分野のカード）を出し、全 127 本の図は出さないこと（エキスパートの中だけ）
//  - 分野・所を選ぶとその範囲だけの図になり、同じ元・先・道のルートが 1 本の線にまとまること
//  - 箱・線・行を押すと詳細（流れるもの・守り・ファイル）が出て、PC 幅では図に重ならず、320px では下からのシートになること
//  - 「鍵の関所」: 鍵は 1 つ・関所 5 つ・断る先の要約が出て、図は線ごとの鍵の印を省き、断る棒とローカルへの道を残すこと（2026-11-29 利用者「鍵っていっぱいあるけど管理しきれるのか」）
//  - 「機能」への切り替え: 機能の一覧・検索・詳細（ファイルは押して開く）が出て、どの API・画面も機能に属していること（機能マップ。2026-11-29 利用者）
//  - Mac への切り替え: 要約（分類・証拠の段階）が出て、分類の一覧と線の詳細に「Mac での形」が出ること（2026-12-23 利用者「MAC 用のルートマップも作って」）
//  - 検索・守りのないルートの一覧・エキスパートの出し分け・動きを減らす設定で流れの点が止まること・横にはみ出さないこと
// を確かめる。根拠: 2026-11-29 利用者「ルートマップって可視化できないか？」「UI/UX はデザイン性と利便性を備えて欲しい」。
import { expect, test, type Page } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;
const shots = process.env.CONTROL_DECK_E2E_SHOTS;

async function noOverflow(page: Page, width: number) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
}

for (const width of [1280, 320]) {
  for (const scheme of ["light", "dark"] as const) {
    test(`route map (${width}px, ${scheme})`, async ({ page }) => {
      test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
      test.setTimeout(180_000);
      // 図だけの写し（縦に長い図も切れないよう、撮る間だけ画面を縦に伸ばす）
      const part = async (name: string) => {
        if (!shots) return;
        await page.mouse.move(0, 0);
        await page.waitForTimeout(350);
        await page.setViewportSize({ width, height: 3200 });
        await page.locator("section[aria-label=図]").screenshot({ path: `${shots}/route-map-${width}-${scheme}-${name}.png` });
        await page.setViewportSize({ width, height: 900 });
      };
      const shot = async (name: string) => { if (shots) await page.screenshot({ path: `${shots}/route-map-${width}-${scheme}-${name}.png`, fullPage: true }); };
      const pc = width >= 1000;
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/");
      await page.getByLabel("ユーザー名").fill(username!);
      await page.getByLabel("パスワード").fill(password!);
      await page.getByRole("button", { name: "ログイン", exact: true }).click();
      await expect(page.getByLabel("ユーザー名")).toBeHidden();
      await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "0"));

      // ---- 最初の画面: 俯瞰。全体の図は出さない
      await page.goto("/route-map");
      await expect(page.getByTestId("route-summary")).toBeVisible({ timeout: 60_000 });
      const total = Number((await page.getByTestId("route-total").innerText()).trim());
      expect(total).toBeGreaterThan(100);
      const cards = page.locator("[data-testid^=area-card-]");
      expect(await cards.count()).toBeGreaterThanOrEqual(8);
      await expect(page.getByTestId("route-open")).toBeVisible();          // 要対応の印（または「すべて守りあり」）は常に出す
      await expect(page.getByTestId("route-diagram")).toHaveCount(0);
      await expect(page.getByTestId("route-all")).toHaveCount(0);          // エキスパートが切
      await expect(page.locator("[data-expert-hint]").first()).toBeAttached();
      await noOverflow(page, width);
      await page.waitForTimeout(900);   // 出だしの動きが済んでから撮る
      await shot("overview");

      // ---- Mac の見方: 要約 → 分類の一覧 → 詳細
      await page.goto("/route-map?os=macos");
      await expect(page.getByTestId("mac-summary")).toBeVisible({ timeout: 60_000 });
      await noOverflow(page, width);
      await page.waitForTimeout(900);
      await shot("mac-overview");
      await page.getByTestId("mac-summary").getByRole("button", { name: /Mac には無い/ }).click();
      await expect(page.locator("[data-mac-row=absent]").first()).toBeVisible();
      await page.locator("[data-route-row=llm-local-strata]").click();
      await expect(page.getByTestId("route-mac")).toContainText("Mac には無い");
      await noOverflow(page, width);
      await shot("mac-absent");
      await page.goto("/route-map?os=linux");
      await expect(page.getByTestId("route-summary")).toBeVisible({ timeout: 60_000 });
      await expect(page.getByTestId("mac-summary")).toHaveCount(0);

      // ---- 分野を開く: その範囲だけの図。束は元・先・道ごとに 1 本
      await page.getByTestId("area-card-nexarch").click();
      await expect(page).toHaveURL(/v=area(:|%3A)nexarch/);
      const diagram = page.getByTestId("route-diagram");
      await expect(diagram).toBeVisible();
      const shown = Number((await page.getByTestId("route-count").innerText()).match(/(\d+) 本/)![1]);
      expect(shown).toBeLessThan(total);
      const keys = await diagram.locator("[data-bundle]").evaluateAll((els) => els.map((e) => e.getAttribute("data-bundle")));
      expect(new Set(keys).size).toBe(keys.length);
      expect(keys.length).toBeLessThan(shown);                              // まとまっている
      const sum = await diagram.locator("[data-bundle]").evaluateAll((els) => els.reduce((s, e) => s + Number(e.getAttribute("data-count")), 0));
      expect(sum).toBe(shown);                                              // まとめても本数は落とさない
      // 箱どうしが重ならない
      const boxes = await diagram.locator("[data-node] > rect").evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }));
      expect(boxes.length).toBeGreaterThan(5);
      for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
        const [a, b] = [boxes[i], boxes[j]];
        expect(a[0] < b[2] - 1 && b[0] < a[2] - 1 && a[1] < b[3] - 1 && b[1] < a[3] - 1, `boxes ${i} and ${j} overlap`).toBe(false);
      }
      expect(await diagram.locator("[data-lock-mark]").count()).toBeGreaterThan(0);          // 通常の図にも鍵の印
      await noOverflow(page, width);
      await page.waitForTimeout(400);
      await shot("area");
      await part("area-diagram");

      // ---- 箱を押す: ノードの詳細。PC 幅は図の横（重ならない）、320px は下からのシート
      await diagram.locator("[data-node=console]").click();
      const detail = page.getByTestId("route-detail");
      await expect(detail).toBeVisible();
      await expect(detail.locator("[data-centre]")).toBeVisible();
      if (pc) {
        const d = (await diagram.boundingBox())!, p = (await detail.boundingBox())!;
        expect(p.x).toBeGreaterThanOrEqual(d.x + Math.min(d.width, 600) - 1);
        await expect(page.getByRole("dialog")).toHaveCount(0);
      } else {
        await expect(page.getByRole("dialog")).toBeVisible();
      }
      await page.waitForTimeout(400);
      await shot("node");

      // ---- ルートの詳細: 流れるもの・守り・ファイル。エキスパートの項目は隠す
      await detail.locator("[data-route-row]").first().click();
      await expect(detail.getByText("流れるもの")).toBeVisible();
      await expect(detail.getByText("守り", { exact: true })).toBeVisible();
      await expect(detail.locator("dt", { hasText: "ファイル" })).toBeVisible();
      await expect(detail.locator("dt", { hasText: "備考" })).toHaveCount(0);
      await expect(detail.locator("[data-expert-hint]")).toBeVisible();
      await noOverflow(page, width);
      await page.waitForTimeout(300);
      await shot("detail");
      if (!pc) { await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click(); await expect(page.getByRole("dialog")).toHaveCount(0); }

      // ---- 全体へ戻り、守りのないルート（要対応）を開く
      await page.getByTestId("route-back").click();
      await expect(page.getByTestId("route-summary")).toBeVisible();
      const open = page.getByTestId("route-open");
      if (await open.evaluate((e) => e.tagName === "BUTTON")) {
        const n = Number((await open.innerText()).match(/(\d+) 本/)![1]);
        await open.click();
        await expect(page.getByTestId("route-list").locator("[data-unguarded]")).toHaveCount(n);
        await expect(page.getByTestId("route-diagram")).toBeVisible();
        await noOverflow(page, width);
        await page.waitForTimeout(400);
        await shot("unguarded");
        await part("unguarded-diagram");
        await page.getByTestId("route-back").click();
      }

      // ---- 鍵の関所: 要約（鍵は 1 つ → 関所 5 つ → 断る先）と、断る棒・ローカルへの道だけの図。線ごとの鍵の印は無い
      const lockOpen = page.getByTestId("route-lock-open");
      await expect(lockOpen).toBeVisible();
      await expect(lockOpen).toContainText("鍵の関所 5 つ");
      await lockOpen.click();
      await expect(page).toHaveURL(/v=lock/);
      await expect(page.getByTestId("lock-summary")).toBeVisible();
      await expect(page.getByTestId("lock-gate-count")).toContainText("5 つ");
      await expect(page.locator("[data-lock-gate]")).toHaveCount(5);
      const lockDiagram = page.getByTestId("route-diagram");
      await expect(lockDiagram).toBeVisible();
      await expect(page.getByTestId("route-list").locator("[data-locked]")).toHaveCount(0);     // 行ごとの鍵の印は省く
      await expect(lockDiagram.locator("[data-lock-mark]")).toHaveCount(0);                     // 線の鍵の印も省く
      await expect(lockDiagram.locator("[data-lock-node]")).toHaveCount(0);                     // 箱の鍵の印も省く
      expect(await lockDiagram.locator("[data-lock-stop]").count()).toBeGreaterThan(0);        // クラウドへ出る道で断る所は残す
      await expect(lockDiagram.locator("[data-node=openrouter]")).toBeVisible();
      await expect(lockDiagram.locator("[data-node=llama]")).toBeVisible();                    // ローカル LLM へ続く道は残す
      await expect(page.locator("[data-legend-lock]")).toHaveCount(0);
      await noOverflow(page, width);
      await page.waitForTimeout(400);
      await shot("lock");
      await part("lock-diagram");
      await page.locator("[data-route-row=llm-cloud]").click();
      const lockNote = page.getByTestId("route-detail").getByTestId("route-lock");
      await expect(lockNote).toContainText("鍵:");
      await expect(lockNote).toContainText("断");
      await page.waitForTimeout(300);
      await shot("lock-detail");
      if (!pc) { await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click(); await expect(page.getByRole("dialog")).toHaveCount(0); }
      else await page.getByRole("button", { name: "詳細を閉じる" }).click();
      await page.locator("[data-route-row=llm-local-llama]").click();                        // 添えた道: 鍵の説明は出すが、鍵の守りの印は無い
      await expect(page.getByTestId("route-detail").getByTestId("route-lock")).toContainText("ローカル");
      if (!pc) await page.getByRole("dialog").getByRole("button", { name: "閉じる" }).click();
      await page.getByTestId("route-back").click();
      await expect(page.getByTestId("route-summary")).toBeVisible();

      // ---- 機能マップ: 機能の一覧・検索・詳細（ルートマップの切り替え）
      await page.getByRole("tab", { name: "機能（置き場）" }).or(page.getByRole("button", { name: "機能（置き場）" })).first().click();
      await expect(page).toHaveURL(/v=features/);
      await expect(page.getByTestId("feature-overview")).toBeVisible({ timeout: 30_000 });
      expect(Number(await page.getByTestId("feature-total").innerText())).toBeGreaterThan(20);
      // どの API・画面・ファイルも機能に属している。落ちたときに「何が」外れているかを先に出す（画面の印だけでは直せない）
      const drift = (await (await page.request.get("/api/v1/feature-map")).json()) as { problems: { target: string; check: string; detail: string; known: boolean }[] };
      expect(drift.problems.filter((p) => !p.known)).toEqual([]);
      await expect(page.getByTestId("feature-ok")).toBeVisible();
      await noOverflow(page, width);
      await page.waitForTimeout(400);
      await shot("features");
      const featureBox = page.getByLabel("機能を検索");
      await featureBox.fill("news");
      await expect(page.getByTestId("feature-card-news")).toBeVisible();
      await expect(page.getByTestId("feature-card-terminal")).toHaveCount(0);
      await featureBox.fill("zzzz該当なしzzzz");
      await expect(page.getByText("条件に合う機能はありません")).toBeVisible();
      await featureBox.fill("");
      await page.getByTestId("feature-card-knowledge").click();
      await expect(page).toHaveURL(/v=feature%3Aknowledge|v=feature:knowledge/);
      await expect(page.getByTestId("feature-detail")).toBeVisible();
      await expect(page.getByTestId("feature-api")).toBeVisible();
      await page.getByTestId("feature-files").locator("summary").click();                    // ファイルの一覧は押して開く
      await expect(page.getByTestId("feature-files").locator("code").first()).toBeVisible();
      await noOverflow(page, width);
      await page.waitForTimeout(300);
      await shot("feature-detail");
      await page.getByTestId("feature-back").click();
      await page.getByRole("tab", { name: "ルート（情報の流れ）" }).or(page.getByRole("button", { name: "ルート（情報の流れ）" })).first().click();
      await expect(page.getByTestId("route-summary")).toBeVisible();

      // ---- 検索
      const box = page.getByLabel("ルートを検索");
      await box.fill("tmux");
      const hits = Number((await page.getByTestId("route-count").innerText()).match(/(\d+) 本/)![1]);
      expect(hits).toBeGreaterThan(0);
      expect(hits).toBeLessThan(total);
      await page.waitForTimeout(400);
      await shot("search");
      await box.fill("zzzz該当なしzzzz");
      await expect(page.getByText("条件に合うルートはありません")).toBeVisible();
      await box.fill("");
      await expect(page.getByTestId("route-summary")).toBeVisible();

      // ---- 所を中心に見る（いちばん線の多い所でも読めること: 目で確かめる写し）
      await page.locator("[data-hub]").first().click();
      await expect(page.getByTestId("route-diagram")).toBeVisible();
      await noOverflow(page, width);
      await page.waitForTimeout(400);
      await shot("hub");
      await part("hub-diagram");

      // ---- 動きを減らす設定: 選んだ線の上を流れる点を出さない
      await page.getByTestId("route-diagram").locator("[data-node]").first().click();
      const flowShown = () => page.locator(".rm-flow").first().evaluate((el) => getComputedStyle(el).display !== "none" && getComputedStyle(el).animationName === "rm-flow");
      await expect(page.locator(".rm-flow").first()).toBeAttached();
      expect(await flowShown()).toBe(true);
      await page.evaluate(() => { localStorage.setItem("cd-motion", "calm"); });
      await page.reload();
      await expect(page.getByTestId("route-diagram")).toBeVisible({ timeout: 30_000 });
      await expect(page.locator("html")).toHaveAttribute("data-motion", "reduce");
      await page.getByTestId("route-diagram").locator("[data-node]").first().click();
      await expect(page.locator(".rm-flow").first()).toBeAttached();
      expect(await page.locator(".rm-flow").first().evaluate((el) => getComputedStyle(el).display)).toBe("none");
      await page.keyboard.press("Escape");
      await page.evaluate(() => { localStorage.removeItem("cd-motion"); localStorage.setItem("control-deck:commander-expert", "1"); });

      // ---- エキスパート: 全体の図・同じ組・id
      await page.goto("/route-map");
      await expect(page.getByTestId("route-summary")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId("route-shared")).toBeVisible();
      await page.waitForTimeout(900);
      await shot("expert");
      await page.getByTestId("route-all").click();
      await expect(page.getByTestId("route-diagram")).toBeVisible();
      expect(await page.getByTestId("route-count").innerText()).toContain(`${total} 本`);
      await noOverflow(page, width);
      await page.waitForTimeout(400);
      await shot("all");
      await part("all-diagram");
      await page.getByTestId("route-list").locator("[data-route-row]").first().click();
      await expect(page.getByTestId("route-detail").locator("dt", { hasText: "id" })).toBeVisible();
      await page.evaluate(() => localStorage.setItem("control-deck:commander-expert", "0"));
    });
  }
}
