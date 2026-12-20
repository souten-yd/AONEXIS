/** RunPod の「使えるもの目録」（Models の RunPod タブ）と、Nexarch のチームの設定（資料の区分・RunPod の API サーバー）の画面の E2E。
 * API はモック（架空の価格・在庫）。実際の RunPod へは呼ばない。
 *
 * 目的: ① 目録の行に重み・必要 VRAM・Pod／Serverless の構成と単価・おすすめが出る ② 重みが無い行（GLM-5.4）は「用意できません」と理由を出す
 * ③ 「用意する」は見積り（今日の残り・上限）を見せて確認してから prepare を送る（confirm=true・区分は public） ④ エキスパートでだけ選び方の細則・出典・ライセンス
 * ⑤ 区分が決まっていないチームでは RunPod の担い手を選べない（理由が出る）／public にすると保存でき、メンバーに runpod が入る ⑥ 320／1280px で横にはみ出さない
 * 根拠: 2026-12-04 利用者「どういう判断で Pod やサーバーレスを選ぶか・何が使えるか・カタログにして Models に／Nexarch に柔軟に組み込めるように」。
 * 対象: feature:ai-gateway, file:frontend/src/features/models/RunpodCatalogPanel.tsx, file:frontend/src/features/commander/TeamRunpod.tsx
 *
 * 撮影: RUNPOD_SHOTS=<フォルダ> で <フォルダ>/<幅>-<場面>.png に残す。 */
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert, presetNexarchRoom } from "./support/expert";
import { IDS, makeWorld, mockRoom } from "./support/nexarchRoomMock";

const SHOTS = process.env.RUNPOD_SHOTS ?? "";
async function shot(page: Page, width: number, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.waitForTimeout(400);
  await page.screenshot({ path: join(SHOTS, `${width}-${name}.png`), fullPage: true });
}
const noOverflow = async (page: Page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);

const plan = (gpu: string, count: number, rate: number, hours: number, pod: boolean) => ({
  ok: true, gpu_id: gpu, gpu, count, vram_gb: 80, rate_per_hr: rate, cloud: "SECURE", hours, est_usd: +(rate * (hours + (pod ? 0.25 : 0))).toFixed(2), need_gb: 39.1,
});
const row = (id: string, title: string, model: string, use: string[], extra: Record<string, unknown>) => ({
  id, title, model, use, kind: "chat", eval_ok: false, family: "", params_b: null, active_b: null, quant: "FP8", weights_gb: null, vram_need_gb: null, license: "apache-2.0",
  source: "https://huggingface.co/" + model, serve: true, serve_note: "", notes: "", recommended_shape: "pod", plans: {}, measured: null, ...extra,
});
const opts = (rows: [string, string, number, number, string][]) => rows.map(([gpu_id, name, vram_gb, rate_per_hr, availability]) => ({ gpu_id, name, count: 1, vram_gb, rate_per_hr, availability, cloud: "SECURE" }));
const SMALL_OPTS = opts([["NVIDIA RTX A4000", "RTX A4000", 16, 0.17, "HIGH"], ["NVIDIA L4", "L4", 24, 0.39, "MEDIUM"], ["NVIDIA GeForce RTX 4090", "RTX 4090", 24, 0.69, "LOW"]]);
let evalState: { running: unknown; history: unknown[] } = { running: null, history: [] };
const CATALOG = {
  version: "2026-12-05", uses: { chat: "チャット", code: "コード生成", embedding: "埋め込み", image: "画像生成" }, live: true, live_note: "", key_set: true,
  daily_limit_usd: 5, spend_today: 0.4, remaining_usd: 4.6, max_pods: 1, idle_stop_min: 15,
  guide: {
    one_line: "続けて使う・長い作業は Pod、たまに短く使うだけなら Serverless。使い終わったら AONEXIS が止めます。",
    rules: [{ when: "連続して使う・30 分以上の作業・重みが大きい（40 GB 超）", choose: "pod", why: "Pod は 1 秒単位の課金。使い終わったら止める。" },
      { when: "間欠・短い（数回の質問・数分）で、重みが小さい", choose: "serverless", why: "worker は最小 0 なので使っていない間の課金はない。冷えた起動は数分。" },
      { when: "守る資料・区分が分からない", choose: "none", why: "RunPod へは送らない。手元の GPU で処理する。" }],
    details: ["課金: Pod は計算もディスクも 1 秒単位。", "止め方: 使われないまま一定の分で止める。"], sources: { runpod_pricing: "https://docs.runpod.io/pods/pricing" },
  },
  rows: [
    row("qwen3-4b-instruct", "Qwen3 4B Instruct 2507（FP8）", "Qwen/Qwen3-4B-Instruct-2507-FP8", ["chat", "code"], {
      eval_ok: true, weights_gb: 5.2, vram_need_gb: 8.2, params_b: 4.4, recommended_shape: "serverless",
      plans: { pod: { ...plan("NVIDIA RTX A4000", 1, 0.17, 2, true), options: SMALL_OPTS }, serverless: plan("NVIDIA RTX A4000", 1, 0.3, 0.5, false) } }),
    row("qwen3-embedding-0.6b", "Qwen3 Embedding 0.6B（BF16）", "Qwen/Qwen3-Embedding-0.6B", ["embedding"], {
      kind: "embedding", eval_ok: true, weights_gb: 1.2, vram_need_gb: 3.4, quant: "BF16", params_b: 0.6,
      plans: { pod: { ...plan("NVIDIA RTX A4000", 1, 0.17, 2, true), options: SMALL_OPTS } } }),
    row("glm-5.3-flash", "GLM-5.3 Flash（FP8）", "zai-org/GLM-5.3-Flash", ["chat", "code"], {
      weights_gb: 328.3, vram_need_gb: 396, license: "MIT", params_b: 321.3, active_b: 18,
      plans: { pod: plan("NVIDIA H200 SXM", 4, 14.36, 2, true), serverless: { ok: false, reason: "必要な VRAM を満たす GPU の在庫がありません" } } }),
    row("qwen3.8-27b", "Qwen3.8 27B（FP8）", "Qwen/Qwen3.8-27B-FP8", ["chat", "code"], {
      weights_gb: 30.9, vram_need_gb: 39.1, recommended_shape: "serverless", plans: { pod: plan("NVIDIA L40S", 1, 0.86, 2, true), serverless: plan("NVIDIA L40S", 1, 1.9, 0.5, false) } }),
    row("strata-test", "Strata 試験の行（UD-Q4）", "unsloth/test-GGUF", ["chat"], {
      engine: "strata", ram_gb: 64, disk_gb: 80, volume_gb: 60, volume_usd_month: 4.2, eval_ok: true, weights_gb: 20, vram_need_gb: 26, recommended_shape: "pod",
      shapes: { pod: { ok: true, reason: "" }, serverless: { ok: false, reason: "Strata は Serverless 未対応（試作）" } },
      plans: { pod: plan("NVIDIA RTX 5090", 1, 15, 2, true), serverless: { ok: false, reason: "未対応" } } }),
    row("glm-5.4", "GLM-5.4", "", ["chat", "code"], { serve: false, recommended_shape: "", license: "", quant: "", source: "https://letsdatascience.com/news/zai-launches-glm-54-its-first-loop-transformer-flagship-7b50e4c7",
      serve_note: "重みが公開されていません。Z.ai の API／Coding Plan で提供。RunPod では動かせません", notes: "公開された時点で行を足します" }),
    row("qwen3-embedding-8b", "Qwen3 Embedding 8B（BF16）", "Qwen/Qwen3-Embedding-8B", ["embedding"], { serve: false, weights_gb: 15.1, vram_need_gb: 20.1, quant: "BF16",
      serve_note: "埋め込み用の vLLM の起動引数を実機で確かめていないので、自動の準備の対象外（目録のみ）" }),
  ],
};

async function mockRunpod(page: Page, calls: string[]) {
  await page.route(/\/api\/v1\/runpod\/(catalog|gpus|settings|$)/, async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace("/api/v1/runpod", "");
    if (path === "/catalog") return route.fulfill({ json: CATALOG });
    if (path === "/catalog/evals") return route.fulfill({ json: evalState });
    if (path === "/catalog/eval") {
      calls.push(`POST eval ${req.postData()}`);
      evalState = { running: null, history: [{ at: Date.now() / 1000, entry_id: "qwen3-4b-instruct", model: "Qwen/Qwen3-4B-Instruct-2507-FP8", title: "Qwen3 4B Instruct 2507（FP8）", kind: "chat",
        ok: true, error: "", gpu: "RTX A4000", count: 1, rate_per_hr: 0.17, startup_s: 142.3, infer_s: 1.9, tokens: 61, tok_s: 32.1, cost_usd: 0.012, total_s: 150, deleted: true, pod_id: "pod9", max_usd: 0.5 }] };
      return route.fulfill({ json: { started: true } });
    }
    if (path === "/catalog/estimate") {
      return route.fulfill({ json: { ok: true, reason: "", entry_id: "qwen3.8-27b", model: "Qwen/Qwen3.8-27B-FP8", shape: "pod", hours: 2, gpu: "NVIDIA L40S", gpu_id: "L40S",
        count: 1, rate_per_hr: 0.86, est_usd: 1.94, remaining_usd: 4.6, limit_usd: 5, spent_usd: 0.4, need_gb: 39.1 } });
    }
    if (path === "/catalog/prepare") { calls.push(`POST prepare ${req.postData()}`); return route.fulfill({ json: { shape: "pod", id: "pod1", est_usd: 1.94 } }); }
    return route.fulfill({ json: { key_set: true, daily_limit_usd: 5, idle_stop_min: 15, cold_start_wait_s: 300 } });
  });
}

for (const [label, width, height] of [["320", 320, 900], ["1280", 1280, 1000]] as const) {
  test(`RunPod の目録 ${label}px: 構成と単価が並び、用意するは見積りを確かめてから`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await presetExpert(page, false);
    await establishSession(page, context);
    const calls: string[] = [];
    await mockRunpod(page, calls);
    await page.goto("/models?tab=runpod");
    const panel = page.locator("[data-runpod-catalog]");
    await expect(panel).toBeVisible();
    await expect(panel.locator("[data-catalog-oneline]")).toContainText("Pod");
    await expect(panel.locator('[data-catalog-row="qwen3.8-27b"] [data-cell="gpu"]')).toContainText("NVIDIA L40S ×1");
    await expect(panel.locator('[data-catalog-row="glm-5.4"] [data-catalog-unavailable]')).toContainText("重みが公開されていません");
    await expect(panel.locator('[data-catalog-row="glm-5.4"]')).toHaveAttribute("data-catalog-ok", "0");
    await expect(panel.locator("[data-catalog-detail]")).toHaveCount(0);       // 細則はエキスパートだけ
    await noOverflow(page);
    await shot(page, width, "01-catalog");
    await panel.locator('[data-catalog-row="qwen3.8-27b"] [data-catalog-go="pod"]').click();
    await expect(page.locator("[data-catalog-prepare]")).toBeDisabled();       // 見積りの前は押せない
    await page.getByRole("button", { name: "見積りを確かめる" }).click();
    await expect(page.locator("[data-catalog-estimate]")).toContainText("今日の残り 4.60 ドル");
    expect(calls.length).toBe(0);
    await shot(page, width, "02-estimate");
    await page.locator("[data-catalog-prepare]").click();
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0]).toContain('"confirm":true');
    expect(calls[0]).toContain('"data_class":"public"');
  });

  test(`RunPod の目録 ${label}px（エキスパート）: 選び方の細則・出典・ライセンスが開く`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await presetExpert(page, true);
    await establishSession(page, context);
    await mockRunpod(page, []);
    await page.goto("/models?tab=runpod");
    await expect(page.locator("[data-catalog-guide]")).toContainText("選び方の決まり");
    await expect(page.locator("[data-catalog-detail]").first()).toContainText("ライセンス");   // エキスパートでは行が開いている
    await noOverflow(page);
    await shot(page, width, "03-catalog-expert");
  });

  test(`Nexarch ${label}px: 区分が決まっていないチームでは RunPod を選べない（理由が出る）`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await presetExpert(page, true);
    await presetNexarchRoom(page, true);
    await establishSession(page, context);
    const world = makeWorld();
    await mockRoom(page, world);
    await mockRunpod(page, []);
    await page.goto(`/commander?view=team&team=${IDS.csv}`);
    await page.getByRole("group", { name: "チームの表示" }).getByRole("button", { name: "設定" }).click();
    await expect(page.locator('[data-setting="data_class"]')).toContainText("資料の区分");
    await page.locator("[data-runpod-team-open]").click();
    await expect(page.locator("[data-runpod-blocked]")).toContainText("区分が決まっていません");
    await expect(page.locator("[data-runpod-team-save]")).toBeDisabled();
    await noOverflow(page);
    await shot(page, width, "04-team-blocked");
  });
}

for (const [label, width, height] of [["320", 320, 900], ["1280", 1280, 1000]] as const) {
  test(`RunPod の小さなモデル ${label}px: GPU を選べて、試しに動かすの結果（秒・速さ・費用・削除）が出る`, async ({ page, context }) => {
    test.skip(!hasSession(), "ログイン情報がありません");
    await page.setViewportSize({ width, height });
    await presetExpert(page, false);
    await establishSession(page, context);
    evalState = { running: null, history: [] };
    const calls: string[] = [];
    await mockRunpod(page, calls);
    await page.goto("/models?tab=runpod");
    const card = page.locator('[data-catalog-row="qwen3-4b-instruct"]');
    await expect(card).toContainText("約 5.2 GB");
    await expect(page.locator('[data-catalog-row="glm-5.3-flash"] [data-catalog-eval]')).toHaveCount(0);   // 大きい行は試せない
    await shot(page, width, "05-small-models");
    await card.locator("[data-catalog-go=pod]").click();
    await expect(page.locator("[data-catalog-gpu] option")).toHaveCount(3);                 // 候補を価格・在庫つきで選べる
    await expect(page.locator("[data-catalog-gpu]")).toContainText("RTX 4090");
    await shot(page, width, "06-gpu-choice");
    await page.keyboard.press("Escape");
    await card.locator("[data-catalog-eval]").click();
    await expect(page.locator("[data-eval-cost]")).toContainText("上限 0.5 ドル");
    await shot(page, width, "07-eval-sheet");
    await page.locator("[data-eval-start]").click();
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0]).toContain('"confirm":true');
    await expect(page.locator("[data-eval-result=ok]").first()).toContainText("32.1 トークン/秒");
    await expect(page.locator("[data-eval-result=ok]").first()).toContainText("削除しました");
    await noOverflow(page);
    await shot(page, width, "08-eval-result");
  });
}

/** 一覧（2026-12-05 利用者「箇条書きのリストで、費用・性能・容量・名前で並べ替え、サーバーレスとポッドを選べ、ボタンが押せる」）。 */
for (const [label, width, height] of [["320", 320, 900], ["390", 390, 900], ["1280", 1280, 1000]] as const) {
  for (const dark of [false, true]) {
    test(`RunPod の一覧 ${label}px${dark ? "（ダーク）" : ""}: 並べ替え・Pod／サーバーレスの切り替え・ボタン`, async ({ page, context }) => {
      test.skip(!hasSession(), "ログイン情報がありません");
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme: dark ? "dark" : "light" });
      await presetExpert(page, false);
      await establishSession(page, context);
      const rowsRef = CATALOG.rows as Array<Record<string, unknown>>;
      rowsRef[0].measured = { tok_s: 32.1, startup_s: 140, infer_s: 1.9, gpu: "RTX A4000", at: 1 };
      evalState = { running: null, history: [] };
      const calls: string[] = [];
      try {
        await mockRunpod(page, calls);
        await page.goto("/models?tab=runpod");
        const panel = page.locator("[data-runpod-catalog]");
        const ids = () => panel.locator("[data-catalog-row]").evaluateAll((els) => els.map((e) => e.getAttribute("data-catalog-row")));
        await expect(panel.locator("[data-catalog-row]").first()).toBeVisible();
        // 既定は Pod・費用の安い順（用意できない行は最後）
        expect((await ids()).slice(0, 4)).toEqual(["qwen3-4b-instruct", "qwen3-embedding-0.6b", "qwen3.8-27b", "glm-5.3-flash"]);
        await expect(panel.locator('[data-catalog-row="qwen3-4b-instruct"] [data-cell=perf]')).toContainText("32.1");
        await expect(panel.locator('[data-catalog-row="qwen3-4b-instruct"] [data-cell=rate]')).toContainText("0.17");
        await expect(panel.locator('[data-catalog-row="glm-5.4"]')).toHaveAttribute("data-catalog-ok", "0");
        await noOverflow(page);
        await shot(page, width, `10-list${dark ? "-dark" : ""}`);
        // 降順
        await panel.locator("[data-catalog-dir]").click();
        expect((await ids())[0]).toBe("strata-test");
        await panel.locator("[data-catalog-dir]").click();
        // 容量の昇順 → 埋め込み 1.2 GB が先頭
        await panel.locator("[data-catalog-sort]").selectOption("size");
        expect((await ids())[0]).toBe("qwen3-embedding-0.6b");
        // 性能（実測がある行が先頭）
        await panel.locator("[data-catalog-sort]").selectOption("perf");
        expect((await ids())[0]).toBe("qwen3-4b-instruct");
        // 名前
        await panel.locator("[data-catalog-sort]").selectOption("name");
        const names = await panel.locator("[data-catalog-row] h4, [data-catalog-row] b.text-sm").allTextContents();
        expect(names.length).toBeGreaterThan(3);
        await panel.locator("[data-catalog-sort]").selectOption("cost");
        // サーバーレスへ: 費用が変わり、埋め込み（Serverless 無し）は薄く理由が出る
        await panel.locator('[data-catalog-shape="serverless"]').click();
        await expect(panel.locator('[data-catalog-row="qwen3-4b-instruct"] [data-cell=rate]')).toContainText("0.30");
        await expect(panel.locator('[data-catalog-row="qwen3-embedding-0.6b"]')).toHaveAttribute("data-catalog-ok", "0");
        await expect(panel.locator('[data-catalog-row="glm-5.3-flash"] [data-catalog-unavailable]')).toContainText("サーバーレス");
        await expect(panel.locator('[data-catalog-row="strata-test"]')).toHaveAttribute("data-catalog-ok", "0");              // #981 の shapes を使う
        await expect(panel.locator('[data-catalog-row="strata-test"] [data-catalog-unavailable]')).toContainText("Serverless 未対応");
        await expect(panel.locator('[data-catalog-row="strata-test"] [data-catalog-engine]')).toContainText("Strata");
        await expect(panel.locator('[data-catalog-row="qwen3-4b-instruct"] [data-catalog-go]')).toHaveAttribute("data-catalog-go", "serverless");
        await noOverflow(page);
        await shot(page, width, `11-serverless${dark ? "-dark" : ""}`);
        // 行ごとのボタンは 44px 以上・用意するは見積りが先
        const box = await panel.locator('[data-catalog-row="qwen3-4b-instruct"] [data-catalog-go]').boundingBox();
        expect(box!.height).toBeGreaterThanOrEqual(44);
        await panel.locator('[data-catalog-shape="pod"]').click();
        await expect(panel.locator('[data-catalog-row="strata-test"] [data-catalog-eval]')).toBeEnabled();   // Strata の行も試せる（取得 25GB 以下）
        await panel.locator('[data-catalog-row="qwen3.8-27b"] [data-catalog-go]').click();
        await expect(page.locator("[data-catalog-prepare]")).toBeDisabled();
        await page.getByRole("button", { name: "見積りを確かめる" }).click();
        await expect(page.locator("[data-catalog-estimate]")).toContainText("今日の残り");
        await page.keyboard.press("Escape");
        // 細かい内容は行を開くと出る（GPU 候補・出典）
        const small = panel.locator('[data-catalog-row="qwen3-4b-instruct"]');
        await expect(small.locator("[data-catalog-detail]")).toHaveCount(0);
        await small.locator("[data-catalog-open]").click();
        await expect(small.locator("[data-catalog-detail]")).toContainText("RTX 4090");
        await shot(page, width, `12-detail${dark ? "-dark" : ""}`);
        // 試しに動かす（対象の行だけ）
        await small.locator("[data-catalog-eval]").click();
        await page.locator("[data-eval-start]").click();
        await expect.poll(() => calls.filter((c) => c.startsWith("POST eval")).length).toBe(1);
        expect(calls[0]).toContain("qwen3-4b-instruct");
        await noOverflow(page);
      } finally { rowsRef[0].measured = null; }
    });
  }
}
