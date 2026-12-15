const SVG = "http://www.w3.org/2000/svg";
const XLINK = "http://www.w3.org/1999/xlink";
const TAGS = new Set("svg g defs title desc text tspan rect circle ellipse line polyline polygon path marker use clipPath".split(" "));
const ID = /^[A-Za-z0-9_][\w.-]{0,159}$/;
const IDREF = /^#[A-Za-z0-9_][\w.-]{0,159}$/;
const PAINT = /^(?:#[0-9a-f]{3,8}|none|transparent|currentColor|black|white|url\(#[\w.-]{1,160}\))$/i;
const INTS = /^[-+\d.eE ,%pxt]{1,200}$/;
const boundedMermaidRowEm = (from: Element, k: string, v: string): boolean =>
  from.localName === "tspan" && from.classList.contains("text-outer-tspan") &&
  (k === "y" || k === "dy") && /^-?\d{1,2}(?:\.\d{1,16})?em$/.test(v) &&
  Math.abs(Number(v.slice(0, -2))) <= 12;
const ATTRS = new Set("id class role aria-label aria-labelledby aria-roledescription aria-describedby width height viewBox x y x1 x2 y1 y2 cx cy r rx ry dx dy points d transform fill stroke opacity fill-opacity stroke-opacity stroke-width stroke-linejoin stroke-linecap stroke-dasharray stroke-dashoffset stroke-miterlimit fill-rule text-anchor font-size font-weight marker-end marker-start marker-mid markerHeight markerWidth markerUnits refX refY orient dominant-baseline clip-path lengthAdjust textLength preserveAspectRatio".split(" "));
const TEXT_ATTRS = /^[\p{L}\p{N}_ .,+\-:]{1,200}$/u;

const CSS = [
  "text,tspan{font-family:system-ui,sans-serif}",
  "svg:not(.cd-positioned-figure) text,svg:not(.cd-positioned-figure) tspan{fill:#0f172a;font-size:14px}",
  ".node rect,.node polygon,.node ellipse,.node circle{fill:#dbeafe;stroke:#334155;stroke-width:1.4px}",
  // Mermaid positions label rows at x=0 relative to the node center.
  ".flowchart .node .label text{text-anchor:middle}",
  ".flowchart-link,.edgePath path,path.path{fill:none;stroke:#334155;stroke-width:1.5px}",
  ".flowchart-link.edge-pattern-dotted{stroke-dasharray:3 3}",
  "marker path{fill:#334155;stroke:#334155}",
  // WaveDrom's pinned renderer emits the backdrop paint as an inline style.
  // Do not retain that style: recreate only our fixed paint on that one shape.
  '.WaveDrom > g[id^="waves_"] > rect{fill:#ffffff;stroke:none}',
  ".s1,.s2,.s3,.s4,.s16{fill:none;stroke:#0f172a;stroke-width:1.1px}",
  ".s3{stroke-dasharray:1 3}",
  ".s5,.s7{fill:white}.s6{fill:#0f172a}.s8,.s9,.s10,.s11,.s12,.s13,.s14{fill:#dbeafe}",
].join("");

/** Copy only the geometry/labels we use into a new XML document. No input CSS,
 * animation, script, foreignObject, image, link, external reference or event survives. */
export function safeSvg(raw: string, background?: "white-waveform"): string {
  if (raw.length > 350000 || /<!|<\?/.test(raw)) throw new Error("svg size/type");
  const parsed = new DOMParser().parseFromString(raw, "image/svg+xml");
  const root = parsed.documentElement;
  if (root.localName !== "svg" || root.namespaceURI !== SVG) throw new Error("not svg");
  const doc = document.implementation.createDocument(SVG, "svg");
  const out = doc.documentElement;
  let elements = 0;
  function transfer(from: Element, into: Element, depth: number) {
    if (++elements > 5000 || depth > 30) throw new Error("svg complexity");
    for (const a of Array.from(from.attributes)) {
      const k = a.localName, v = a.value;
      if (k === "href" && (a.namespaceURI === null || a.namespaceURI === XLINK)) {
        if (from.localName !== "use" || !IDREF.test(v)) throw new Error("nonlocal svg");
        into.setAttribute("href", v);
        into.setAttributeNS(XLINK, "xlink:href", v);
      } else if (!a.namespaceURI && ATTRS.has(k)) {
        const valid = k === "id" ? ID.test(v) : k === "class" ? /^[\w .-]{1,200}$/.test(v)
          : k === "d" || k === "points" ? /^[MmZzLlHhVvCcSsQqTtAa\d.eE+ ,\-]{1,12000}$/.test(v)
          : ["fill", "stroke", "clip-path", "marker-start", "marker-mid", "marker-end"].includes(k) ? PAINT.test(v)
          : k === "transform" ? /^(?:(?:translate|scale|matrix|rotate|skew[XY])\([-+\d.eE, ]+\)\s*){1,8}$/.test(v)
          : k.startsWith("aria-") || ["role","stroke-linejoin","stroke-linecap","fill-rule","text-anchor",
             "font-weight","markerUnits","orient","dominant-baseline","lengthAdjust","preserveAspectRatio"].includes(k) ? TEXT_ATTRS.test(v)
          : INTS.test(v) || boundedMermaidRowEm(from, k, v);
        if (valid) into.setAttribute(k,v);
      }
    }
    for (const child of Array.from(from.childNodes)) {
      if (child.nodeType === 3) {
        if (["text","tspan","title","desc"].includes(from.localName)) into.appendChild(doc.createTextNode(child.textContent ?? ""));
        continue;
      }
      if (!(child instanceof Element)) continue;
      // Mermaid emits unused decorations even with strict plain labels. Discard
      // those entire subtrees rather than allowing filter/CSS capabilities.
      if (child.namespaceURI === SVG && ["style", "filter", "linearGradient"].includes(child.localName)) continue;
      if (child.namespaceURI !== SVG || !TAGS.has(child.localName) || child.localName === "svg") throw new Error("unsafe svg element");
      const clean = doc.createElementNS(SVG, child.localName);
      transfer(child, clean, depth + 1);
      into.appendChild(clean);
    }
  }
  transfer(root,out,0);
  const bounds = out.getAttribute("viewBox")?.trim().split(/[ ,]+/).map(Number);
  if ((!bounds || bounds.length !== 4 || bounds.some(n => !Number.isFinite(n)))) {
    const w = Number(out.getAttribute("width")), h = Number(out.getAttribute("height"));
    if (!w || !h) throw new Error("svg dimensions");
    out.setAttribute("viewBox", `0 0 ${w} ${h}`);
  }
  const view = out.getAttribute("viewBox")!.split(/[ ,]+/).map(Number);
  if (!(view[2] > 0 && view[3] > 0 && view[2] <= 4500 && view[3] <= 3500)) throw new Error("svg dimensions");
  out.setAttribute("width", String(Math.ceil(view[2])));
  out.setAttribute("height", String(Math.ceil(view[3])));
  if (background === "white-waveform") {
    const paper = doc.createElementNS(SVG, "rect");
    const [x, y, width, height] = view;
    for (const [key, value] of Object.entries({ x, y, width, height, fill: "#ffffff" })) {
      paper.setAttribute(key, String(value));
    }
    out.prepend(paper);
  }
  const style = doc.createElementNS(SVG, "style");
  style.textContent = CSS;
  out.prepend(style);
  return new XMLSerializer().serializeToString(doc);
}
