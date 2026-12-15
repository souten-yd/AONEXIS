/**
 * 目的: 位置指定の技術図が決定的なSVGを作成し、仕様外の入力を拒否する。
 * 根拠: 表示・拡大・SVG保存で同じ図を使い、入力をHTML/SVG/CSSとして解釈しない。
 * 評価: 全図形、出力寸法、ラベルのテキスト化、仕様外/過大/範囲外の拒否。
 * 対象: file:frontend/src/features/workflows/technicalDiagrams/figure.ts
 */
import { expect, test } from "@playwright/test";
import { renderFigure } from "../src/features/workflows/technicalDiagrams/figure";

const fixture = {
  title: "局所制御 A & B",
  width: 480,
  height: 240,
  elements: [
    { type: "rect", x: 20, y: 18, width: 130, height: 64, fill: "blue" },
    { type: "ellipse", cx: 407, cy: 54, rx: 53, ry: 22, fill: "white" },
    { type: "circle", cx: 218, cy: 148, r: 23, stroke: "red", fill: "none" },
    { type: "line", x1: 146, y1: 81, x2: 214, y2: 128 },
    { type: "arrow", x1: 242, y1: 150, x2: 353, y2: 76, stroke: "green" },
    { type: "text", x: 203, y: 202, text: "速度 < 50 & 正常", size: "large", align: "middle" },
  ],
};

test("all ordinary primitives and escaped caption produce the same standalone graphic", () => {
  const source = JSON.stringify(fixture);
  const svg = renderFigure(source);
  expect(renderFigure(source)).toBe(svg);
  expect(svg).toContain('viewBox="0 0 480 240"');
  expect(svg).toContain('role="img"');
  expect(svg).toContain("<title>局所制御 A &amp; B</title>");
  expect(svg).toContain("速度 &lt; 50 &amp; 正常");
  for (const tag of ["rect", "ellipse", "circle", "line", "polygon", "text"]) expect(svg).toContain(`<${tag} `);
  expect(svg).toContain('font-size="28" text-anchor="middle"');
  expect(svg).not.toMatch(/style=|href=|url\(|marker-end=/);
});

test("positioned figures do not accept caller markup, unbounded geometry, or extra keys", () => {
  const inputs = [
    { ...fixture, width: 1601 },
    { ...fixture, elements: [] },
    { ...fixture, elements: Array(73).fill(fixture.elements[0]) },
    { ...fixture, elements: [{ ...fixture.elements[0], width: 470 }] },
    { ...fixture, elements: [{ ...fixture.elements[0], fill: "currentColor" }] },
    { ...fixture, elements: [{ ...fixture.elements[0], style: "fill:red" }] },
    { ...fixture, elements: [{ type: "image", href: "https://example.invalid/image" }] },
    { ...fixture, elements: [{ type: "arrow", x1: 8, y1: 8, x2: 8, y2: 8 }] },
    { ...fixture, elements: [{ type: "text", x: 12, y: 24, text: "\u0000test" }] },
    { ...fixture, elements: [{ type: "text", x: 12, y: 24, text: "\ud800" }] },
  ];
  for (const input of inputs) expect(() => renderFigure(JSON.stringify(input))).toThrow("invalid positioned figure");
  expect(() => renderFigure('{"elements":[]}')).toThrow();
  expect(() => renderFigure('{"elements":[]} ' + " ".repeat(8192))).toThrow();
  expect(() => renderFigure('{"elements":[{"type":"text","x":1e309,"y":20,"text":"caption"}]}')).toThrow();
  const svg = renderFigure(JSON.stringify({ elements: [{ type: "text", x: 5, y: 24, text: "<tag> & \"文字\"" }] }));
  expect(svg).toContain("&lt;tag&gt; &amp; &quot;文字&quot;");
  expect(svg).not.toContain("<tag>");
});

test("positioned SVG enforces the exact figure source limit", () => {
  const valid = JSON.stringify(fixture);
  const boundary = " ".repeat(8192 - valid.length) + valid;
  expect(renderFigure(boundary)).toBe(renderFigure(valid));
  expect(() => renderFigure(" " + boundary)).toThrow("invalid positioned figure");
});
