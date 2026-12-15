// Purpose: completed locked replies with Japanese node labels render on mobile, unsafe lookalikes stay code.
// Basis: a 15-node diagram containing fullwidth slashes fell back to code on the user's iPhone.
import {expect, test} from "@playwright/test";
import {flowRenderSource} from "../src/features/workflows/technicalDiagrams/syntax";

const flow = [
  'flowchart TB',
  'CLK["入力クロック"] --> ATU["タイマ"]',
  'ATU --> A["Timer A"]', 'ATU --> B["Timer B"]',
  'ATU --> C["Timer C<br>コンペアマッチ／周期生成"]',
  'ATU --> D["Timer D"]', 'ATU --> E["Timer E"]',
  'ATU --> F["Timer F<br>エッジ間隔／回転数"]',
  'A --> CNT["カウンタ"]', 'B --> CNT',
  'C --> COMP["比較"]', 'D --> CAP["入力キャプチャ"]',
  'E --> OUT["外部 PWM 出力／モータ・インバータ・バルブ制御"]',
  'F --> CAP', 'CNT --> IRQ["割り込み"]', 'COMP --> DMA["転送"]',
  'CAP --> CPU["CPU"]', 'OUT --> CPU',
].join("\n");
const negative = [
  flow.replace("入力クロック", "ｈｔｔｐｓ：／／example.com"),
  flow.replace("入力クロック", "外部<script>"),
  flow.replace("入力クロック", "外部<br onclick=alert()>"),
  flow.replace("入力クロック", "外部&#60;"),
];

test("Japanese graph input retains glyphs and blocks unsafe labels", () => {
  expect(flowRenderSource(flow)).toContain("コンペアマッチ／周期生成");
  for (const bad of negative) expect(flowRenderSource(bad)).toBeNull();
});

test("completed confidential Japanese flow and unsupported fences on mobile", async ({page,baseURL}) => {
  const id = "9abc1234abcd1234";
  const fence = (source: string, info = "mermaid") => ["```" + info, source, "```"].join("\n");
  await page.addInitScript(({id, content}) => {
    localStorage.setItem("cd-chat-conversation", id);
    localStorage.setItem("cd-theme", "dark");
    window.fetch = async (input) => {
      const p = new URL(input instanceof Request ? input.url : String(input), location.href).pathname;
      const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), {status,headers:{"Content-Type":"application/json"}});
      if (p.endsWith("/auth/me")) return response({id:2,username:"synthetic",role:"viewer",permissions:["workflows.run"],totp_enabled:true});
      if (p.endsWith("/meta")) return response({app_name:"Fixture",features:{}});
      if (p.endsWith("/addons/effective")) return response({addons:[],contributions:{navigation:[],quick_actions:[]}});
      if (p.endsWith(`/chat/conversations/${id}/messages`)) return response({
        conversation:{id,title:"合成データ",confidential:true},
        messages:content.map((body,i)=>({id:(i+1).toString(16).padStart(16,"0"),role:"assistant",
          content:body,thinking:"",status:"completed",job_id:null,created_at:"2026-12-15T00:00:00Z",meta:{mode:"chat"}})),
      });
      return response({detail:"Fixture only"},404);
    };
  }, {id,content:[fence(flow),fence(flow.replace("flowchart TB","flowchart LR")),...negative.map(value=>fence(value)),fence(flow,""),fence('{"signal":[{"name":"PWM","wave":"01..0..."}]}',"wavedrom")]});
  await page.route("**/*", route => new URL(route.request().url()).origin === new URL(baseURL!).origin || route.request().url().startsWith("blob:") ? route.continue() : route.abort());
  await page.goto("/assistant");
  await expect(page.locator("[data-secret-lock]")).toHaveAttribute("data-secret-lock","locked");
  const diagrams=page.locator('[data-technical-diagram="mermaid"]');
  await expect(diagrams).toHaveCount(2);
  const cards=diagrams.first();
  await cards.scrollIntoViewIfNeeded();
  const image=cards.getByRole("img",{name:"構成図"});
  await expect(image).toBeVisible();
  const shape=await image.evaluate(async el => {
    const blob=await new Promise<Blob>((resolve,reject)=>{
      const xhr=new XMLHttpRequest(); xhr.open("GET",(el as HTMLImageElement).src); xhr.responseType="blob";
      xhr.onload=()=>resolve(xhr.response); xhr.onerror=reject; xhr.send();
    });
    const xml=new DOMParser().parseFromString(await blob.text(),"image/svg+xml");
    return {text:xml.documentElement.textContent,edges:xml.querySelectorAll(".flowchart-link[marker-end]").length};
  });
  expect(shape.text).toContain("コンペアマッチ／周期生成");
  expect(shape.text).toContain("エッジ間隔／回転数");
  expect(shape.edges).toBe(17);
  await expect(cards.getByRole("dialog")).toHaveCount(0);
  const preview=cards.locator("[data-diagram-preview]");
  expect(await preview.evaluate(el => {
    const rect=el.querySelector("img")!.getBoundingClientRect();
    return el.scrollHeight <= el.clientHeight+1 && el.scrollWidth <= el.clientWidth+1 &&
      rect.height <= Math.min(innerHeight*0.52,480)+1;
  })).toBe(true);
  await cards.getByRole("button",{name:"拡大"}).click();
  const zoom=cards.getByRole("dialog").locator("[data-diagram-zoom]");
  await expect(zoom).toBeVisible();
  const zoomSize = async () => zoom.evaluate(async el => {
    const img=el.querySelector("img")!;
    await img.decode();
    el.scrollTop=el.scrollHeight;
    return {image:img.getBoundingClientRect().height, natural:img.naturalHeight,
      client:el.clientHeight, height:el.scrollHeight, top:el.scrollTop};
  });
  const vertical=await zoomSize();
  expect(vertical.image).toBeCloseTo(vertical.natural,0);
  if (vertical.height > vertical.client+2) {
    expect(vertical.top).toBeGreaterThan(0);
    expect(vertical.top+vertical.client).toBeGreaterThanOrEqual(vertical.height-2);
  } else {
    expect(vertical.top).toBeLessThanOrEqual(2);
  }
  // The base mobile profile can fit this SVG at natural size. A shorter
  // viewport must still allow actual vertical panning to the bottom.
  const originalViewport=page.viewportSize()!;
  await page.setViewportSize({width:originalViewport.width,height:500});
  await expect.poll(async () => {
    const short=await zoomSize();
    return Math.abs(short.image-short.natural)<1 && short.top>0 &&
      short.top+short.client>=short.height-2;
  }).toBe(true);
  await page.setViewportSize(originalViewport);
  await cards.getByRole("button",{name:"閉じる"}).click();
  const horizontal=diagrams.nth(1);
  await horizontal.scrollIntoViewIfNeeded();
  const hPreview=horizontal.locator("[data-diagram-preview]");
  await expect(hPreview.getByRole("img")).toBeVisible();
  expect(await hPreview.evaluate(el=>el.scrollWidth <= el.clientWidth+1)).toBe(true);
  await horizontal.getByRole("button",{name:"拡大"}).click();
  expect(await horizontal.locator("[data-diagram-zoom]").evaluate(el=>{
    const img=el.querySelector("img")!;
    el.scrollLeft=el.scrollWidth;
    return Math.abs(img.width-img.naturalWidth)<1 && el.scrollLeft>0 &&
      el.scrollLeft+el.clientWidth >= el.scrollWidth-2;
  })).toBe(true);
  await horizontal.getByRole("button",{name:"閉じる"}).click();
  const wave=page.locator('[data-technical-diagram="wavedrom"]');
  await wave.scrollIntoViewIfNeeded();
  await expect(wave.getByRole("img",{name:"タイミング図"})).toBeVisible();
  const previewUrl=await wave.getByRole("img").getAttribute("src");
  expect(await wave.getByRole("link",{name:"SVG保存"}).getAttribute("href")).toBe(previewUrl);
  const pixels=await wave.getByRole("img").evaluate(async el=>{
    // Some WebKit versions rasterize an in-DOM scaled SVG using its CSS size
    // when passed to canvas. Decode the same saved SVG at intrinsic size.
    const image=new Image();
    image.src=(el as HTMLImageElement).src;
    await image.decode();
    const canvas=document.createElement("canvas");
    canvas.width=image.naturalWidth; canvas.height=image.naturalHeight;
    const ctx=canvas.getContext("2d")!; ctx.drawImage(image,0,0,canvas.width,canvas.height);
    const { data }=ctx.getImageData(0,0,canvas.width,canvas.height);
    let white=0,dark=0;
    for(let i=0;i<data.length;i+=4) {
      if(data[i]>245 && data[i+1]>245 && data[i+2]>245 && data[i+3]>245) white++;
      if(data[i]<60 && data[i+1]<70 && data[i+2]<90 && data[i+3]>200) dark++;
    }
    const svg=await new Promise<string>((resolve,reject)=>{
      const xhr=new XMLHttpRequest(); xhr.open("GET",image.src);
      xhr.onload=()=>resolve(xhr.responseText); xhr.onerror=reject; xhr.send();
    });
    const parsed=new DOMParser().parseFromString(svg,"image/svg+xml");
    return {white,dark, top: [2,10,50,100,200,300,390].map(x=>Array.from(ctx.getImageData(x,2,1,1).data)), bottom: [2,10,50,100,200,300,390].map(x=>Array.from(ctx.getImageData(x,27,1,1).data)), total:canvas.width*canvas.height,
      css:parsed.querySelector("style")?.textContent ?? "",
      inline:parsed.querySelectorAll("[style]").length,
      paths:parsed.querySelectorAll('use').length,
      lane:parsed.querySelector('text')?.textContent ?? ""};
  });
  expect(pixels.white).toBeGreaterThan(pixels.total*0.65);
  for (const rgba of [...pixels.top, ...pixels.bottom]) expect(rgba).toEqual([255,255,255,255]);
  expect(pixels.dark).toBeGreaterThan(120);
  expect(pixels.lane).toContain("PWM");
  expect(pixels.paths).toBeGreaterThan(8);
  expect(pixels.css).toContain("rect{fill:#ffffff;stroke:none}");
  expect(pixels.css).toContain("fill:none;stroke:#0f172a");
  expect(pixels.inline).toBe(0);
  await wave.getByRole("button",{name:"拡大"}).click();
  await expect(wave.getByRole("dialog").getByRole("img")).toHaveAttribute("src",previewUrl!);
});
