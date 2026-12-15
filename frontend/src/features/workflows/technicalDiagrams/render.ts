import { flowRenderSource, parseWave, type DiagramKind } from "./syntax";
import { safeSvg } from "./svg";

let index = 0;
let queue: Promise<unknown> = Promise.resolve();
const SLIM_CONFIG = {
  startOnLoad: false, securityLevel: "strict", htmlLabels: false, suppressErrorRendering: true,
  theme: "base", maxTextSize: 4096, maxEdges: 24, flowchart: { htmlLabels: false },
} as const;

export function renderDiagram(kind: DiagramKind, source: string): Promise<string> {
  if (kind === "figure") {
    return import("./figure").then(({ renderFigure }) => safeSvg(renderFigure(source)));
  }
  if (kind === "chart") {
    return import("./chart").then(({ renderChart }) => safeSvg(renderChart(source)));
  }
  if (kind === "wavedrom") {
    const wave = parseWave(source);
    if (!wave) return Promise.reject(new Error("invalid waveform"));
    return Promise.all([import("cd-wavedrom-render"), import("cd-wavedrom-stringify"), import("wavedrom/skins/default.js")])
      .then(([{ default: render }, { default: stringify }, { default: skin }]) =>
        safeSvg(stringify(render(0, wave, skin)), "white-waveform"));
  }
  const flow = flowRenderSource(source);
  if (!flow) return Promise.reject(new Error("invalid flowchart"));
  const job = queue.then(async () => {
    const { default: mermaid } = await import("mermaid");
    mermaid.initialize(SLIM_CONFIG);
    const { svg } = await mermaid.render(`cd-technical-${++index}`, flow);
    return safeSvg(svg);
  });
  queue = job.catch(() => undefined);
  return job;
}
