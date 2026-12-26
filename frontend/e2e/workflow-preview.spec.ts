/**
 * 目的: 実行の入口（実行シート）で、公開できない理由を具体的に示し、トリガーの入力・安全なプレビュー・結果・過去
 *       の入力を 320px でも使える。
 * 評価: 公開できない理由（最終出力ノードが無いなど）を 409 の一般文でなく表示し、実行は押せない。入力の統合
 *       、固定データ・部分実行・結果の確認が使え、はみ出さない。
 * 対象: feature:workflows, route:ui-api-workflows
 */
import { expect, test } from "@playwright/test";

const username = process.env.CONTROL_DECK_E2E_USER;
const password = process.env.CONTROL_DECK_E2E_PASSWORD;

async function login(page: import("@playwright/test").Page) {
  await page.goto("/workflows");
  await page.getByLabel("ユーザー名").fill(username!);
  await page.getByLabel("パスワード").fill(password!);
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await expect(page.getByLabel("ユーザー名")).toBeHidden();
}

test("shows the exact publish blocker instead of a generic 409", async ({ page }) => {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await page.setViewportSize({ width: 320, height: 700 });
  await login(page);
  const workflowId = await page.evaluate(async () => {
    const response = await fetch("/api/v1/workflows", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "ControlDeck" },
      body: JSON.stringify({
        name: "E2E Publish Blocker",
        definition: {
          nodes: [
            { id: "trigger", type: "trigger", config: { mode: "manual" }, position: { x: 80, y: 160 } },
            { id: "wait", type: "util.wait", config: { seconds: 0 }, position: { x: 340, y: 160 } },
          ],
          edges: [{ source: "trigger", target: "wait" }],
        },
      }),
    });
    return (await response.json()).id as number;
  });
  try {
    await page.goto(`/workflows/${workflowId}`);
    // 「公開して実行」を選ぶと、公開できない理由が先に出て、実行は押せない（publish-check。定義を送らず保存済みの下書きを見る）。
    await page.getByRole("button", { name: "実行", exact: true }).click();
    const sheet = page.getByRole("dialog", { name: "実行" });
    await sheet.getByRole("button", { name: "公開して実行" }).click();
    await expect(sheet.getByText("公開できない問題があります")).toBeVisible();
    await expect(sheet.getByText(/output\.render（推奨）/)).toBeVisible();
    await expect(sheet.getByRole("button", { name: "実行する" })).toBeDisabled();
    await sheet.getByRole("button", { name: "閉じる" }).click();
    // 「公開する」は 409 の一般文でなく、止まる理由をそのまま通知する。
    await page.getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "公開する" }).click();
    await expect(page.getByText(/公開できません: 正式な最終出力ノードがありません/)).toBeVisible();
  } finally {
    await page.evaluate(async (id) => {
      await fetch(`/api/v1/workflows/${id}`, {
        method: "DELETE", credentials: "same-origin", headers: { "X-Requested-With": "ControlDeck" },
      });
    }, workflowId);
  }
});

test("integrates trigger input, safe preview, test result, and past input at 320px", async ({ page }) => {
  test.setTimeout(60_000);
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  const runtimeErrors: string[] = [];
  page.on("console", (message) => message.type() === "error" && runtimeErrors.push(message.text()));
  page.on("pageerror", (error) => runtimeErrors.push(error.message));
  await page.setViewportSize({ width: 320, height: 700 });
  await login(page);
  runtimeErrors.length = 0;

  const workflowId = await page.evaluate(async () => {
    const response = await fetch("/api/v1/workflows", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "ControlDeck" },
      body: JSON.stringify({
        name: "E2E Preview Workspace",
        definition: {
          nodes: [
            {
              id: "trigger",
              type: "trigger",
              name: "入力",
              config: {
                mode: "manual",
                inputs: [{ key: "question", label: "質問", type: "paragraph", required: true, placeholder: "質問を入力" }],
              },
              position: { x: 80, y: 160 },
            },
            {
              id: "answer",
              type: "signal.display",
              name: "回答",
              config: { signal: "answer", value: "回答: {{trigger.question}}" },
              position: { x: 340, y: 160 },
            },
          ],
          edges: [{ id: "e1", source: "trigger", target: "answer" }],
        },
      }),
    });
    if (!response.ok) throw new Error(await response.text());
    return (await response.json()).id as number;
  });

  try {
    await page.goto(`/workflows/${workflowId}`);
    // 実行は 1 つの入口（「実行」→ 実行シート）。トリガーの入力を入れ、「公開して実行」で公開してから走らせる。
    const runButton = page.getByRole("button", { name: "実行", exact: true });
    await expect(runButton).toBeVisible();
    const toolbarLayout = await page.evaluate(() => ({
      viewport: window.innerWidth,
      document: document.documentElement.scrollWidth,
      body: document.body.scrollWidth,
    }));
    expect(toolbarLayout.document).toBeLessThanOrEqual(toolbarLayout.viewport);
    expect(toolbarLayout.body).toBeLessThanOrEqual(toolbarLayout.viewport);

    await runButton.click();
    const runSheet = page.getByRole("dialog", { name: "実行" });
    await expect(runSheet.getByRole("button", { name: /質問 を入力してください/ })).toBeDisabled(); // 必須の入力が空の間は開始できない
    await runSheet.getByLabel("質問 *").fill("AONEXIS editor run");
    await runSheet.getByRole("button", { name: "公開して実行" }).click();
    await runSheet.getByRole("button", { name: "実行する" }).click();
    const result = page.getByRole("dialog", { name: "実行結果" });
    await expect(result).toBeVisible();
    await expect(result.getByText("回答: AONEXIS editor run").first()).toBeVisible({ timeout: 15_000 });
    const resultLayout = await page.evaluate(() => ({ viewport: window.innerWidth, document: document.documentElement.scrollWidth }));
    expect(resultLayout.document).toBeLessThanOrEqual(resultLayout.viewport);
    await result.getByRole("button", { name: "閉じる" }).click();
    await expect.poll(async () => page.evaluate(async (id) => {
      const response = await fetch(`/api/v1/workflow-executions?workflow_id=${id}`, { credentials: "same-origin" });
      const executions = await response.json() as Array<{ status: string }>;
      return executions[0]?.status;
    }, workflowId)).toBe("SUCCEEDED");
    await expect.poll(async () => page.evaluate(async (id) => {
      const response = await fetch(`/api/v1/workflows/${id}`, { credentials: "same-origin" });
      const workflow = await response.json() as { state: string; published_version: number | null };
      return workflow.state === "published" && workflow.published_version !== null;
    }, workflowId)).toBe(true);
    await page.goto(`/workflows/${workflowId}`);
    await page.getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "実行履歴" }).click();
    const history = page.getByRole("dialog", { name: "実行履歴" });
    await expect(history).toBeVisible();
    await history.getByRole("button").filter({ hasText: "SUCCEEDED" }).first().click();
    const execution = page.getByRole("dialog", { name: /実行 #/ });
    await expect(execution.getByRole("button", { name: "現在のフローで再実行" })).toBeVisible();
    await expect(execution.getByRole("button", { name: "当時のフローで再実行" })).toBeVisible();
    const nodeObservation = execution.getByLabel("ノード実行の観測");
    await expect(nodeObservation.getByText("実行タイムライン")).toBeVisible();
    await nodeObservation.getByRole("button", { name: "answer SUCCEEDED" }).click();
    const answerDetail = nodeObservation.getByLabel("ノード answer の詳細");
    await answerDetail.getByText("実入力", { exact: true }).click();
    await expect(answerDetail.getByText(/upstream/)).toBeVisible();
    await answerDetail.getByText("実出力", { exact: true }).click();
    await expect(answerDetail.getByText(/"signal": "answer"/).last()).toBeVisible();
    const replayLayout = await execution.evaluate((element) => ({
      right: element.getBoundingClientRect().right,
      documentWidth: document.documentElement.scrollWidth,
      viewport: window.innerWidth,
    }));
    expect(replayLayout.right).toBeLessThanOrEqual(replayLayout.viewport);
    expect(replayLayout.documentWidth).toBeLessThanOrEqual(replayLayout.viewport);
    await execution.getByRole("button", { name: "閉じる" }).click();
    await page.getByRole("dialog", { name: "実行履歴" }).getByRole("button", { name: "閉じる" }).click();

    await page.setViewportSize({ width: 390, height: 844 });

    // 直近実行のcacheを使った単体実行、固定データ、部分実行を同じインスペクタで扱える。
    await page.locator(".react-flow__node").filter({ hasText: "回答" }).click();
    let inspector = page.getByRole("dialog", { name: "信号表示" });
    await inspector.getByRole("tab", { name: "実行", exact: true }).click();
    await inspector.getByRole("button", { name: "このノードだけ実行", exact: true }).click();
    await expect(inspector.getByText("✓ 実行可能な設定")).toBeVisible();
    await inspector.getByRole("button", { name: "出力を固定" }).click();
    await expect(inspector.getByRole("button", { name: "📌 固定を解除" })).toBeVisible();
    await expect(page.locator(".react-flow__node").filter({ hasText: "回答" }).getByText("📌 固定")).toBeVisible();
    await inspector.getByRole("button", { name: "このノードまで実行" }).click();
    await expect(page.getByText(/このノードまで実行を開始しました/)).toBeVisible();
    await expect(inspector.getByRole("button", { name: "このノードから再実行" })).toBeEnabled();
    await inspector.getByRole("button", { name: "📌 固定を解除" }).click();
    await inspector.getByRole("button", { name: "閉じる" }).click();

    // 接続線は太い透明hit areaから選択でき、端点の付け替え案内と削除を同じtoolbarへ集約する。
    const flowNodes = page.locator(".react-flow__node");
    const sourceBox = await flowNodes.nth(0).boundingBox();
    const targetBox = await flowNodes.nth(1).boundingBox();
    expect(sourceBox).not.toBeNull();
    expect(targetBox).not.toBeNull();
    await page.mouse.click(
      (sourceBox!.x + sourceBox!.width + targetBox!.x) / 2,
      sourceBox!.y + sourceBox!.height / 2,
    );
    const edgeToolbar = page.getByRole("toolbar", { name: "接続線の操作" });
    await expect(edgeToolbar).toBeVisible();
    await expect(edgeToolbar.getByText("端の丸をドラッグして付け替え")).toBeVisible();
    await expect(page.locator(".react-flow__edgeupdater")).toHaveCount(2);
    await edgeToolbar.getByRole("button", { name: "選択した接続線を削除" }).click();
    await expect(page.locator(".react-flow__edge")).toHaveCount(0);

    await page.locator(".react-flow__node").filter({ hasText: "回答" }).click();
    inspector = page.getByRole("dialog", { name: "信号表示" });
    await expect(inspector).toBeVisible();
    const settingsRect = await inspector.boundingBox();
    expect(settingsRect).not.toBeNull();
    for (const tab of ["設定", "入力", "出力", "実行", "エラー", "詳細"]) {
      await expect(inspector.getByRole("tab", { name: tab, exact: true })).toBeVisible();
    }
    await inspector.getByRole("tab", { name: "エラー", exact: true }).click();
    await inspector.getByRole("button", { name: /実行制御/ }).click();
    await inspector.getByText("ノードのtimeout（秒）").locator("..").locator('input[type="number"]').fill("2.5");
    await inspector.getByText("失敗したとき", { exact: true }).locator("..").locator("select").selectOption("branch");
    await expect(page.locator('.react-flow__handle[data-handleid="error"]')).toHaveCount(1);
    await expect(page.locator('.react-flow__handle[data-handleid="timeout"]')).toHaveCount(1);
    await expect(page.locator(".react-flow__node").filter({ hasText: "回答" }).getByText("時間切れ")).toBeVisible();
    await inspector.getByRole("tab", { name: "出力", exact: true }).click();
    await expect(inspector.getByText("出力 schema")).toBeVisible();
    const outputRect = await inspector.boundingBox();
    expect(outputRect).not.toBeNull();
    expect(Math.abs(outputRect!.y - settingsRect!.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(outputRect!.height - settingsRect!.height)).toBeLessThanOrEqual(1);
    await inspector.getByRole("tab", { name: "詳細", exact: true }).click();
    await expect(inspector.getByText("node ID")).toBeVisible();
    const handleHitArea = await page.locator(".workflow-node-handle").first().evaluate((node) => ({
      inset: getComputedStyle(node, "::after").inset,
    }));
    expect(handleHitArea.inset).toBe("-16px");
    await inspector.getByRole("button", { name: "このノードを削除" }).click();
    await expect(inspector).toBeHidden();
    await expect(page.locator(".react-flow__node")).toHaveCount(1);
    expect(runtimeErrors).toEqual([]);
  } finally {
    await page.evaluate(async (id) => {
      await fetch(`/api/v1/workflows/${id}`, {
        method: "DELETE",
        credentials: "same-origin",
        headers: { "X-Requested-With": "ControlDeck" },
      });
    }, workflowId);
  }
});

/** 実行の詳細は、仮の一覧（実行の記録）を先に出し、ノードの観測が届いたら替える。替わる前に選んだノードが、別のノードにならない。
 *  根拠: 2026-12-26、読み込みが遅れた間に「answer」を押すと「trigger」の詳細が出た（仮の番号と本物の番号が重なっていた）。 */
test("keeps the selected node when the observation arrives late", async ({ page }) => {
  test.skip(!username || !password, "CONTROL_DECK_E2E_USER/PASSWORD are required");
  await login(page);
  const workflowId = await page.evaluate(async () => {
    const send = async (path: string, body: unknown) => {
      const response = await fetch(`/api/v1/workflows${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "ControlDeck" }, body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    };
    const { id } = await send("", { name: "E2E Late Observation", definition: {
      nodes: [
        { id: "trigger", type: "trigger", name: "入力", config: { mode: "manual" }, position: { x: 80, y: 160 } },
        { id: "answer", type: "signal.display", name: "回答", config: { signal: "answer", value: "ok" }, position: { x: 340, y: 160 } },
      ],
      edges: [{ id: "e1", source: "trigger", target: "answer" }],
    } });
    await send(`/${id}/publish`, {});
    await send(`/${id}/run`, {});
    return id as number;
  });
  try {
    await expect.poll(async () => page.evaluate(async (id) => {
      const response = await fetch(`/api/v1/workflow-executions?workflow_id=${id}`, { credentials: "same-origin" });
      return ((await response.json()) as Array<{ status: string }>)[0]?.status;
    }, workflowId)).toBe("SUCCEEDED");
    let release = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route(`**/api/v1/workflows/${workflowId}/executions/*/nodes`, async (route) => { await held; await route.continue(); });
    await page.goto(`/workflows/${workflowId}`);
    await page.getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "実行履歴" }).click();
    await page.getByRole("dialog", { name: "実行履歴" }).getByRole("button").filter({ hasText: "SUCCEEDED" }).first().click();
    const observation = page.getByRole("dialog", { name: /実行 #/ }).getByLabel("ノード実行の観測");
    await observation.getByRole("button", { name: "answer SUCCEEDED" }).click();
    await expect(observation.getByLabel("ノード answer の詳細")).toBeVisible();
    release();
    await expect(observation.getByText(/signal\.display/)).toBeVisible();     // 本物の一覧に替わった
    await expect(observation.getByLabel("ノード answer の詳細")).toBeVisible();
    await expect(observation.getByRole("button", { name: "answer SUCCEEDED" })).toHaveAttribute("aria-pressed", "true");
    for (const width of [320, 1280]) for (const colorScheme of ["light", "dark"] as const) {
      await page.setViewportSize({ width, height: 800 });
      await page.emulateMedia({ colorScheme });
      await expect.poll(() => page.evaluate(() => document.documentElement.classList.contains("dark"))).toBe(colorScheme === "dark");
      await page.screenshot({ path: `test-results/workflow-late-observation-${width}-${colorScheme}.png` });
    }
  } finally {
    await page.evaluate(async (id) => {
      await fetch(`/api/v1/workflows/${id}`, { method: "DELETE", credentials: "same-origin", headers: { "X-Requested-With": "ControlDeck" } });
    }, workflowId);
  }
});
