/** 目的: 横長構成図をスマートフォンで読みやすくし、既知のノード改行とラベル付き点線を許可する。
 * 評価: 実際のSVG別行と点線、通常は図全体、明示拡大時のみ図の中のスクロール、原文維持、HTML拒否、保存と再読込。
 * 対象: file:frontend/src/features/workflows/technicalDiagrams/syntax.ts
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const convId = "012abc34def598ab";
const fence = (v: string) => ["```mermaid", v, "```"].join("\n");
const wide = [
  "flowchart LR",
  'A["入力信号<br/>サンプル"] --> B("時刻同期<br />同期段")',
  'B --> C{"条件検査<br>検査段"}',
  'C --> D["制御ブロック の 状態を 判定する 処理"]',
  'D --> E["ゲート出力"]',
  'E --> F["モニター"]',
].join("\n");
const small = 'flowchart LR\nA["小さい図"]';
const dotted = [
  "flowchart LR",
  'SRC["電源<br/>入力"] --> SH["並列経路<br/>補助回路"]',
  'SRC --> SE["直列経路<br/>(電圧源)"]',
  'SH --> LOAD["負荷"]',
  'SE --> LOAD',
  'LOAD --> PF["受動回路<br/>フィルタ"]',
  'PF -.->|"補助経路"| SE',
].join("\n");
const rejected = [
  'flowchart LR\nA["不正な属性<br class=bad>文字"] --> B["行"]',
  'flowchart LR\nA["不正なタグ<b>文字</b>"] --> B["行"]',
  'flowchart LR\nA["不正なエスケープ\\n文字"] --> B["行"]',
  'flowchart LR\nA["不正な実体&amp;文字"] --> B["行"]',
  'flowchart LR\nA["不正な辺ラベル"] --> |ここ<br/>ではない|B["行"]',
  'flowchart LR\nA -.->|"無効な辺<br/>改行"| B["図にならない"]',
  'flowchart LR\nA -.->|"https://forbidden.invalid"| B["図にならない"]',
  'flowchart LR\nA -.->|"閉じていない辺| B["図にならない"]',
];

for (const [width, theme] of [[320, "light"], [390, "dark"]] as const) {
  test(`wide phone Mermaid remains readable (${width} ${theme})`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({width,height:850});
    await establishSession(page,context);
    await presetExpert(page,false);
    await page.addInitScript(({ theme, convId }) => {
      localStorage.setItem("cd-theme",theme);
      localStorage.setItem("cd-chat-conversation",convId);
    }, { theme, convId });
    const origin = new URL(page.url()).origin;
    const outside: string[] = [];
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin === origin || url.protocol === "blob:") return route.fallback();
      outside.push(url.href); return route.abort();
    });
    await page.route(`**/api/v1/chat/conversations/${convId}/messages`, route =>
      route.fulfill({json:{conversation:{id:convId,title:"構成図の合成試験",confidential:theme === "dark"},messages:[wide,dotted,small,...rejected].map((data,i)=>({
        id:`aabbccddeeff00${String(i).padStart(2,"0")}`, role:"assistant", status:"completed", job_id:null, thinking:"",
        content:fence(data), meta:{mode:"chat"},created_at:"2026-12-15T00:00:00Z",
      }))}}));
    await page.goto("/assistant");
    await expect(page.locator("[data-secret-lock]")).toHaveAttribute("data-secret-lock",theme === "dark" ? "locked" : "open");
    const diagrams = page.locator('[data-technical-diagram="mermaid"]');
    await expect(diagrams).toHaveCount(3);
    const first = diagrams.first();
    const pane = first.locator("[data-diagram-preview]");
    await first.scrollIntoViewIfNeeded();
    await expect(pane.getByRole("img")).toBeVisible();
    const geom = await pane.evaluate(el => {
      const img = el.querySelector("img")!;
      return { full: img.naturalWidth, width: img.getBoundingClientRect().width, available:el.clientWidth, scroll:el.scrollWidth };
    });
    expect(geom.width).toBeLessThan(geom.full);
    expect(geom.scroll).toBeLessThanOrEqual(geom.available);
    expect(await pane.evaluate(el => {el.scrollLeft=120;return el.scrollLeft;})).toBe(0);
    await expect(first.locator("pre").filter({hasText:"入力信号<br/>サンプル"})).toBeHidden();
    await first.getByText("原文を表示").click();
    await expect(first.locator("pre").filter({hasText:"入力信号<br/>サンプル"})).toBeVisible();
    const dl = first.getByRole("link",{name:"SVG保存"});
    const raw = await dl.evaluate(async el=>(await fetch((el as HTMLAnchorElement).href)).text());
    const lines = await page.evaluate(svg => {
      const xml = new DOMParser().parseFromString(svg,"image/svg+xml");
      const fixture=document.createElement("div");
      fixture.style.cssText="position:fixed;left:-10000px;top:0;visibility:hidden;pointer-events:none";
      fixture.append(document.importNode(xml.documentElement,true));
      document.body.append(fixture);
      try {
        const rect=(el:Element) => {
          const b=el.getBoundingClientRect();
          return {left:b.left,right:b.right,top:b.top,bottom:b.bottom,width:b.width,height:b.height};
        };
        const ctx=document.createElement("canvas").getContext("2d")!;
        const rowBounds=(row:Element) => {
          const glyphs=row as SVGTextContentElement;
          const style=getComputedStyle(row);
          ctx.font=`${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
          const ink=ctx.measureText(row.textContent ?? "");
          const matrix=glyphs.getScreenCTM()!;
          const baseline=glyphs.getStartPositionOfChar(0).matrixTransform(matrix).y;
          const xs=Array.from({length:glyphs.getNumberOfChars()},(_,i)=>{
            const box=glyphs.getExtentOfChar(i);
            return [new DOMPoint(box.x,box.y).matrixTransform(matrix).x,new DOMPoint(box.x+box.width,box.y).matrixTransform(matrix).x];
          }).flat();
          const left=Math.min(...xs),right=Math.max(...xs);
          return {left,right,width:right-left,top:baseline-ink.actualBoundingBoxAscent*matrix.d,
            bottom:baseline+ink.actualBoundingBoxDescent*matrix.d,baseline};
        };
        return { foreign:fixture.querySelectorAll("foreignObject,script,br,a,image").length,
          nodes:Array.from(fixture.querySelectorAll(".node"), node=>({
            shape:rect(node.querySelector(".label-container")!),
            lines:Array.from(node.querySelectorAll(".text-outer-tspan"), row=>({
              label:row.textContent, position:rowBounds(row),
            })),
          })) };
      } finally { fixture.remove(); }
    },raw);
    expect(lines.foreign).toBe(0);
    for (const [top, second] of [["入力信号","サンプル"],["時刻同期","同期段"],["条件検査","検査段"]]) {
      const node=lines.nodes.find(item=>item.lines[0]?.label===top);
      expect(node?.lines.map(x=>x.label)).toEqual([top,second]);
      expect(node!.lines[1].position.baseline - node!.lines[0].position.baseline).toBeGreaterThan(10);
      expect(node!.lines[1].position.top).toBeGreaterThanOrEqual(node!.lines[0].position.bottom - 1);
    }
    expect(lines.nodes).toHaveLength(6);
    const autoWrapped = lines.nodes.find(node=>node.lines[0]?.label?.includes("制御ブロック"));
    expect(autoWrapped?.lines.length).toBeGreaterThan(1);
    for (const {shape,lines:rows} of lines.nodes) for (const {position} of rows) {
      expect(position.width).toBeGreaterThan(0);
      expect(position.left).toBeGreaterThanOrEqual(shape.left - 1);
      expect(position.right).toBeLessThanOrEqual(shape.right + 1);
      expect(position.top).toBeGreaterThanOrEqual(shape.top - 1);
      expect(position.bottom).toBeLessThanOrEqual(shape.bottom + 1);
    }
    await first.getByRole("button",{name:"拡大"}).click();
    const modal = page.getByRole("dialog",{name:"構成図の拡大"});
    await expect(modal).toBeVisible();
    const zoom = modal.locator("[data-diagram-zoom]");
    const box = await zoom.evaluate(el=>{
      const img=el.querySelector("img")!;
      el.scrollLeft=el.scrollWidth;
      return {pane:el.clientHeight,height:img.naturalHeight, naturalWidth:img.naturalWidth,
        renderedWidth:img.getBoundingClientRect().width, end:el.scrollLeft+el.clientWidth,
        scrollWidth:el.scrollWidth, scrollLeft:el.scrollLeft};
    });
    expect(box.renderedWidth).toBeCloseTo(box.naturalWidth, 0);
    expect(box.scrollLeft).toBeGreaterThan(0);
    expect(box.end).toBeGreaterThanOrEqual(box.scrollWidth-2);
    expect(box.pane).toBeLessThanOrEqual(box.height + 24);
    await modal.getByRole("button",{name:"閉じる"}).click();
    await expect(modal).toBeHidden();
    const dottedCard = diagrams.nth(1);
    await dottedCard.scrollIntoViewIfNeeded();
    await expect(dottedCard.getByRole("img",{name:"構成図"})).toBeVisible();
    const dto = await dottedCard.getByRole("link",{name:"SVG保存"}).evaluate(async el=>{
      const raw=await (await fetch((el as HTMLAnchorElement).href)).text();
      const svg=new DOMParser().parseFromString(raw,"image/svg+xml");
      const container=document.createElement("div");
      container.style.cssText="position:fixed;left:-10000px;visibility:hidden";
      container.append(document.importNode(svg.documentElement,true));
      document.body.append(container);
      try {
        const edge=container.querySelector(".flowchart-link.edge-pattern-dotted[marker-end]");
        return {count:container.querySelectorAll(".flowchart-link[marker-end]").length,
          label:container.querySelector(".edgeLabel text")?.textContent,
          dash:edge ? getComputedStyle(edge).strokeDasharray : "none",
          unsafe:container.querySelectorAll("foreignObject,script,br,a,image").length};
      } finally { container.remove(); }
    });
    expect(dto).toEqual({count:6,label:"補助経路",dash:"3px, 3px",unsafe:0});
    for (const phrase of ["無効な辺","forbidden.invalid","閉じていない辺"]) {
      await expect(page.locator("pre").filter({hasText:phrase})).toBeVisible();
    }
    await diagrams.last().scrollIntoViewIfNeeded();
    await expect(diagrams.last().getByRole("img",{name:"構成図"})).toBeVisible();
    await expect(diagrams.last().getByText("横にスクロールして図の続きを表示")).toHaveCount(0);
    await expect(page.locator("pre").filter({hasText:"不正な属性"})).toBeVisible();
    await expect(page.locator("pre").filter({hasText:"不正な実体"})).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(outside).toEqual([]);
    await page.reload();
    await diagrams.first().scrollIntoViewIfNeeded();
    await expect(diagrams.first().locator("[data-diagram-preview] img")).toBeVisible();
  });
}
