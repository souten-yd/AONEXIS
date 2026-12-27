import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

/** Settings →「別の機械」→「ほかの機械へ貸す」: 頼みの番号が出て、貸す物（Add-on と、別の入切の Nexarch のチーム・コマンドの実行）を選んで許可・変更・取り消しができる。
 *  根拠: 2026-12-27 利用者の 3 台の構成（推論 PC の Add-on を司令塔から使う）。docs/addon-lending.md・docs/remote-teams.md・docs/distributed-work.md の「許可」。
 *  借りる側の役はこの試験が務める（本物の口へ頼み、許可の前後で使えるかを確かめる）。秘密の値は画面に出ない。 */
const ID = "lending-e2e";
const manifest = {
  api_version: "2", id: ID, name: "Media Forge（見本）", version: "1.0.0", publisher: "Control Deck", requires: { addon_contract: ">=2.0 <3.0" },
  runtime: { kind: "external-service", base_url: "http://127.0.0.1:9", health_path: "/health" }, host_capabilities: ["jobs.write"],
  contributions: { agent_tools: [{ id: "media.generate", label: "Generate", endpoint: "/agent", schema_path: "/schema" }] },
};
const LEND = "/api/v1/llm/v1/lend";
const HOST = { "X-Requested-With": "ControlDeck" };

for (const width of [1280, 320]) {
  test(`Settings: Add-on をほかの機械へ貸す（${width}px）`, async ({ page, context, request }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height: width === 320 ? 640 : 900 });
    await establishSession(page, context);
    await page.addInitScript(() => localStorage.setItem("control-deck:commander-expert", "0"));
    await page.request.post("/api/v1/addons", { data: manifest, headers: HOST });
    const card = page.getByTestId("addon-lending");
    const requests = page.getByTestId("lend-requests");
    const ask = async (name: string) => {
      const response = await request.post(`${LEND}/borrowers`, { data: { name, instance_id: crypto.randomUUID() }, headers: HOST });
      expect(response.status()).toBe(201);
      return await response.json() as { secret: string; code: string };
    };
    const state = async (secret: string) => (await request.get(`${LEND}/borrowers/me`, { headers: { ...HOST, "X-Control-Deck-Lend": secret } })).json();
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

    await page.goto("/settings/nodes");
    await expect(card.getByText("まだ貸している機械はありません")).toBeVisible();
    const stranger = await ask("知らない機械");
    const mac = await ask("司令塔");
    const waiting = requests.getByTestId("lend-request").filter({ hasText: "司令塔" });
    await expect(waiting.getByText(mac.code)).toBeVisible({ timeout: 10_000 });                              // 画面を開いたままでも、頼みが届くと番号が出る
    await expect(waiting.getByText("あと 10 分")).toBeVisible();
    await expect(waiting.getByRole("button", { name: "許可する" })).toBeDisabled();        // 貸す物を選ぶまで許可できない
    await expect(requests).toBeInViewport();                                              // 通知から開いた画面の、最初に見える所にある
    await page.screenshot({ path: `test-results/addon-lending-request-${width}.png`, fullPage: true });
    await fits();

    await requests.getByTestId("lend-request").filter({ hasText: "知らない機械" }).getByRole("button", { name: "断る" }).click();
    await expect(page.getByText("知らない機械")).toHaveCount(0);
    expect((await state(stranger.secret)).detail.code).toBe("lend_not_approved");

    await waiting.getByRole("checkbox", { name: "Media Forge（見本） を貸す" }).click();
    await waiting.getByRole("button", { name: "許可する" }).click();
    await expect(requests).toHaveCount(0);
    const row = card.getByTestId("addon-borrower").filter({ hasText: "司令塔" });
    await expect(row.getByText("貸している物: Media Forge（見本）")).toBeVisible();
    expect(await state(mac.secret)).toMatchObject({ state: "approved", addons: [ID], teams: false, work: false });   // チームとコマンドは、選ばなければ切のまま
    await expect(row.getByText("許可した人")).toHaveCount(0);                              // 細かい物はエキスパート
    await page.getByRole("switch", { name: "エキスパート" }).first().click();
    await expect(row.getByText("許可した人")).toBeVisible();
    await expect(page.getByText(mac.secret)).toHaveCount(0);

    await row.getByRole("button", { name: "貸す物を変える" }).click();
    const addon = row.getByRole("checkbox", { name: "Media Forge（見本） を貸す" });
    const teams = row.getByRole("checkbox", { name: "Nexarch のチームも任せられるようにする" });
    await expect(teams).not.toBeChecked();
    await expect(row.getByText("この機械の Claude・Codex のログインと計算の力を使い、頼まれた仕事のためにコマンドを動かします")).toBeVisible();
    await addon.click();
    await expect(row.getByRole("button", { name: "保存" })).toBeDisabled();                // 1 つも貸さないなら、取り消す
    await teams.click();
    await row.getByRole("button", { name: "保存" }).click();                               // チームだけも貸せる
    await expect(row.getByText("貸している物: Nexarch のチーム")).toBeVisible();
    expect(await state(mac.secret)).toMatchObject({ state: "approved", addons: [], teams: true });
    await row.getByRole("button", { name: "貸す物を変える" }).click();
    await expect(teams).toBeChecked();
    const work = row.getByRole("checkbox", { name: "コマンドの実行も任せられるようにする" });
    await expect(work).not.toBeChecked();
    await expect(row.getByText("この機械の計算の力で、頼まれたコマンドを箱の中で動かします")).toBeVisible();
    await teams.click();
    await work.click();
    await row.getByRole("button", { name: "保存" }).click();                               // コマンドだけも貸せる
    await expect(row.getByText("貸している物: コマンドの実行")).toBeVisible();
    expect(await state(mac.secret)).toMatchObject({ addons: [], teams: false, work: true });
    await row.getByRole("button", { name: "貸す物を変える" }).click();
    await expect(work).toBeChecked();
    await teams.click();
    await expect(teams).toBeChecked();
    await page.screenshot({ path: `test-results/addon-lending-approved-${width}.png`, fullPage: true });
    await fits();
    await row.getByRole("button", { name: "取り消す" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "取り消す" }).click();
    await expect(row).toHaveCount(0);
    expect((await state(mac.secret)).detail.code).toBe("lend_not_approved");
    await page.request.delete(`/api/v1/addons/${ID}`, { headers: HOST });
  });
}
