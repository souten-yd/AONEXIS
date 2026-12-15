// Purpose: validate chart grammar, safe XML output, and numeric layout without a browser or network.
// Basis: common charts are accepted as bounded JSON; their renderer must never interpret labels as markup.
import assert from "node:assert/strict";
import { test } from "node:test";
import { parseChart, renderChart } from "./chart.ts";
const draw = spec => renderChart(JSON.stringify(spec));
const base = { type: "line", title: "推移", x: {label:"時間",unit:"秒"}, y:{label:"電圧",unit:"V"}, series:[{name:"観測",points:[[0,-1],[2,4]]}] };
const withPoints = (points, type="line") => ({ ...base,type,series:[{name:"観測",points}] });
test("line preserves units, labels and geometry", () => {
  const out = draw(base);
  assert.match(out, /<polyline points="92.00,254.00 306.00,100.00"/);
  assert.match(out, /\[秒\]/);
  assert.match(out, /\[V\]/);
  assert.match(out, /推移/);
  assert.match(out, /観測/);
});
test("scatter and positive/negative grouped bar remain distinct", () => {
  assert.doesNotMatch(draw({...base,type:"scatter"}), /polyline/);
  const bar=draw({...withPoints([["月曜",-2],["火曜",5]],"bar"),
    series:[{name:"A",points:[["月曜",-2],["火曜",5]]},{name:"B",points:[["月曜",3],["火曜",0]]}]});
  assert.match(bar,/1\. 月曜/);
  assert.match(bar,/2\. 火曜/);
  assert.equal((bar.match(/<rect/g)??[]).length,7);
});
test("zero and very small/large finite domains produce finite geometry",()=>{
  for(const v of [0,1e-100,-1e100]) assert.doesNotMatch(draw(withPoints([[v,v]])),/NaN|Infinity/);
});
test("labels are XML text, never markup, styles or URL attributes",()=>{
  const out=draw({...base,title:'<a href="https://x">&'});
  assert.match(out,/&lt;a href=&quot;https:\/\/x&quot;&gt;&amp;/);
  assert.doesNotMatch(out,/<a\s|<script\s|\sonclick=/);
});
test("reject unknown keys, untrusted formats, missing values, nonfinite and over-budget points",()=>{
  for(const spec of [
    {...base,options:{}},{...base,type:"pie"}, {...base,x:{label:"x",format:"f"}},
    withPoints([[0,null]]),withPoints([[0,"5"]]),withPoints([[0,1e101]]),
    withPoints([["1",2]]),withPoints([[0,1,2]]),withPoints(Array(201).fill([0,1])),
    withPoints([["A",1],["A",2]],"bar"), {...base, title:"\uffff"},
    {...base,type:"bar",series:[{name:"A",points:[["A",0]]},{name:"B",points:[["B",0]]}]},
  ]) assert.throws(()=>draw(spec));
  assert.throws(()=>parseChart(JSON.stringify(base).replace("[0,-1]","[0,1e309]")));
  assert.throws(()=>parseChart(JSON.stringify(base)+" ".repeat(12000)));
});

test("narrow positive and negative domains retain extrema and distinct offset ticks", () => {
  const out=draw(withPoints([[1700000000000,-1000000000000],[1700000000001,-999999999999]]));
  assert.match(out,/X = 1700000000000 \+ 目盛/);
  assert.match(out,/Y = -1000000000000 \+ 目盛/);
  assert.match(out,/<polyline points="92.00,254.00 306.00,100.00"/);
  assert.match(out,/>0\.25<\/text>/);
  assert.match(out,/>0\.3333<\/text>/);
  assert.match(out,/>1<\/text>/);
  const bar=draw(withPoints([["a",-10],["b",5]],"bar"));
  assert.doesNotMatch(bar,/Y = /);
  assert.match(bar,/<line x1="92.00" y1="151.33"/);
});

test("long exponents use extrema and midpoint without duplicate numeric labels", () => {
  const out=draw(withPoints([[1e-100,-9e99],[9e-100,-1e99]]));
  const positions=[...out.matchAll(/<text x="([^"]+)" y="275.00"[^>]*>([^<]*)/g)];
  assert.deepEqual(positions.map(x=>x[1]),["92.00","199.00","306.00"]);
  assert.deepEqual(positions.map(x=>Number(x[2])),[1e-100,5e-100,9e-100]);
  const narrow=draw(withPoints([[-1e100,0],[-9.999999999e99,1]]));
  const labels=[...narrow.matchAll(/y="275.00"[^>]*>([^<]*)/g)].map(x=>Number(x[1]));
  assert.equal(labels[0],0);
  assert.ok(labels.at(-1)>0);
  assert.equal(new Set(labels).size,labels.length);
});

test("seven-character axis values keep readable spacing", () => {
  const out = draw(withPoints([[-900000,0],[-100000,1]]));
  const positions = [...out.matchAll(/<text x="([^"]+)" y="275.00"[^>]*>([^<]*)/g)];
  assert.deepEqual(positions.map(x=>x[1]), ["92.00", "199.00", "306.00"]);
  assert.deepEqual(positions.map(x=>x[2]), ["-900000", "-500000", "-100000"]);
});

test("enforces the exact 12,000 character chart source limit", () => {
  const source = JSON.stringify(base);
  const boundary = " ".repeat(12000 - source.length) + source;
  assert.equal(renderChart(boundary), renderChart(source));
  assert.throws(() => renderChart(" " + boundary));
});
