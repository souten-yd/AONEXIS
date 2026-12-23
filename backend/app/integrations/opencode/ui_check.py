"""UI 検査の道具 control_deck.ui_check（LLM を使わない、台本の一括実行）。

旧 ui-verifier（LLM の子が Playwright MCP を 1 手ずつ操作。2026-12-20 に廃止）は、1 手ごとに会話全体を読み直すので、同時 1 のモデルでは
十数手で 90 分以上かかった（2026-12-20 の本番）。撮影と、機械で判定できる検査（横はみ出し・小さい押せる要素・切れた文字・
重なり・console・失敗した要求・alt・ダークのコントラスト）は台本で一度に済ませ、親の LLM には要約（数行）だけを返す。

- 開けるのは手元（localhost / 127.0.0.1 / [::1]）だけ。ControlDeck 本体のポートは開かない。ページが出す外への要求も遮る。
- ブラウザはこの PC の Chrome（executable_path）。Playwright のブラウザを取りに行かない。
- 画面写真は provider.ui_verify_dir(session) に置き、報告（kind ui_verify）が取り込む。
- 呼ばれた会話が箱（podman の pod）で動いているときは、同じ検査を **その pod の中**（run_in_pod）で動かす。箱の開発サーバーは箱の
  127.0.0.1 にあり、ホストからは見えないため。新しい経路は作らない: 箱を作るときと同じ container_argv で、同じ pod に 1 回限りの
  コンテナを足すだけ（ネットワークは pod のまま＝箱からホストへは中継のポートだけ届く・外へ出る口は広げない）。このファイルは標準ライブラリ
  と playwright だけで動く（箱の中で単体のスクリプトとして走る。main）。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_WIDTHS = (320, 390, 768, 1280)
DEFAULT_DARK_WIDTHS = (1280, 390)
VIEWPORT_HEIGHT = 800
MAX_URLS = 6
MAX_WIDTHS = 6
TOUCH_MAX_WIDTH = 768            # 押せる大きさの検査は、指で触る幅（この幅以下）だけ
TAP_MIN = 44
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
NAV_TIMEOUT_MS = 20_000
WAIT_TIMEOUT_MS = 10_000
TOTAL_TIMEOUT_S = 180
TOP = 5
SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}

UI_CHECK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "url": {"type": "string", "description": "検査する画面の URL。手元（localhost / 127.0.0.1）だけ"},
        "urls": {"type": "array", "items": {"type": "string"}, "description": f"複数の画面（最大 {MAX_URLS}）。url と併用可"},
        "widths": {"type": "array", "items": {"type": "integer"}, "description": "ライトで撮る幅。既定 320・390・768・1280（高さ 800）"},
        "dark_widths": {"type": "array", "items": {"type": "integer"},
                        "description": "ダークで撮る幅。既定 1280・390。空配列ならダークは見ない"},
        "wait_for": {"type": "string", "description": "撮る前に表示されるのを待つ CSS セレクタ（任意）"},
        "title": {"type": "string", "description": "報告の題（任意）"},
        "steps": {"type": "array", "maxItems": 12, "description": (
            "撮る前にやる簡単な手順（ダイアログを開く・フォームに入れるなど）。各幅で最初から実行する。"
            "action は click / fill / press / wait。click・fill・wait は selector、fill は value、press は key（例 Enter）"),
            "items": {"type": "object", "additionalProperties": False, "properties": {
                "action": {"type": "string", "enum": ["click", "fill", "press", "wait"]},
                "selector": {"type": "string"}, "value": {"type": "string"}, "key": {"type": "string"}},
                "required": ["action"]}},
    },
}


class UiCheckRefused(ValueError):
    """入力の守りに反する（手元以外・本体のポート・幅の範囲外）。"""


def check_url(raw: Any, blocked_ports: set[int]) -> str:
    """手元の URL だけ通す。通ったら正規化した URL、だめなら UiCheckRefused。"""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise UiCheckRefused("URL を文字列で渡してください")
    text = raw.strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise UiCheckRefused(f"URL が読めません: {exc}") from exc
    if parts.scheme not in ("http", "https"):
        raise UiCheckRefused("http / https の URL だけ検査できます")
    if parts.username or parts.password:
        raise UiCheckRefused("認証情報つきの URL は開けません")
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise UiCheckRefused("手元（localhost / 127.0.0.1）の画面だけ検査できます")
    effective = port or (443 if parts.scheme == "https" else 80)
    if effective in blocked_ports:
        raise UiCheckRefused("AONEXIS 本体の画面は開けません（開発中の画面の URL を渡してください）")
    return text


def _widths(raw: Any, default: tuple[int, ...], name: str) -> list[int]:
    if raw is None:
        return list(default)
    if not isinstance(raw, list) or len(raw) > MAX_WIDTHS:
        raise UiCheckRefused(f"{name} は最大 {MAX_WIDTHS} 個の整数の配列です")
    out: list[int] = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int) or not 200 <= value <= 3000:
            raise UiCheckRefused(f"{name} の幅は 200〜3000 の整数です")
        if value not in out:
            out.append(value)
    return out


def plan(arguments: dict[str, Any], blocked_ports: set[int]) -> dict[str, Any]:
    """入力を検証して、撮る組み合わせ（幅×テーマ）と URL の一覧にする。"""
    extra = set(arguments) - set(UI_CHECK_SCHEMA["properties"])
    if extra:
        raise UiCheckRefused(f"未知の引数です: {', '.join(sorted(extra))}")
    urls = [arguments["url"]] if arguments.get("url") else []
    extra_urls = arguments.get("urls") or []
    if not isinstance(extra_urls, list):
        raise UiCheckRefused("urls は配列です")
    urls += extra_urls
    if not urls:
        raise UiCheckRefused("url を渡してください")
    if len(urls) > MAX_URLS:
        raise UiCheckRefused(f"一度に検査できる画面は {MAX_URLS} までです")
    checked: list[str] = []
    for url in urls:
        safe = check_url(url, blocked_ports)
        if safe not in checked:
            checked.append(safe)
    light = _widths(arguments.get("widths"), DEFAULT_WIDTHS, "widths")
    dark = _widths(arguments.get("dark_widths"), DEFAULT_DARK_WIDTHS, "dark_widths")
    if not light and not dark:
        raise UiCheckRefused("撮る幅がありません")
    wait_for = arguments.get("wait_for")
    if wait_for is not None and (not isinstance(wait_for, str) or len(wait_for) > 300):
        raise UiCheckRefused("wait_for は 300 文字までの CSS セレクタです")
    steps = arguments.get("steps") or []
    if not isinstance(steps, list) or len(steps) > 12:
        raise UiCheckRefused("steps は最大 12 件の配列です")
    clean_steps: list[dict[str, str]] = []
    for step in steps:
        if not isinstance(step, dict) or step.get("action") not in ("click", "fill", "press", "wait") or set(step) - {"action", "selector", "value", "key"}:
            raise UiCheckRefused("steps の各項目は action（click / fill / press / wait）と selector・value・key です")
        item = {k: str(v)[:300] for k, v in step.items()}
        if item["action"] in ("click", "fill", "wait") and not item.get("selector"):
            raise UiCheckRefused(f"{item['action']} には selector が要ります")
        if item["action"] == "press" and not item.get("key"):
            raise UiCheckRefused("press には key が要ります")
        clean_steps.append(item)
    title = arguments.get("title")
    if title is not None and not isinstance(title, str):
        raise UiCheckRefused("title は文字列です")
    combos = [(w, "light") for w in light] + [(w, "dark") for w in dark]
    return {"urls": checked, "combos": combos, "wait_for": (wait_for or "").strip(), "steps": clean_steps, "title": (title or "").strip()[:200]}


# ---- ページの中で動く検査（1 回の evaluate で全部まとめて集める） ----
INSPECT_JS = r"""
(opts) => {
  const W = innerWidth, H = innerHeight, de = document.documentElement;
  const cap = (arr, n) => arr.length > n ? arr.slice(0, n) : arr;
  const cs = (el) => getComputedStyle(el);
  const rectOf = (el) => el.getBoundingClientRect();
  const visible = (el) => {
    const s = cs(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.visibility === 'collapse') return false;
    const r = rectOf(el);
    return r.width > 1 && r.height > 1;
  };
  const hiddenByAria = (el) => !!el.closest('[aria-hidden="true"],[inert],[hidden]');
  const hint = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id; else if (el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
    const t = (el.getAttribute('aria-label') || el.getAttribute('alt') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 24);
    return (t ? s + ' "' + t + '"' : s).slice(0, 120);
  };
  const clipsX = (el) => ['hidden', 'scroll', 'auto', 'clip'].includes(cs(el).overflowX);
  // 画面の幅いっぱいの枠が hidden/clip で切っているだけ（アプリ全体の殻の overflow-x: clip など）は、はみ出しの受け皿ではない
  // （はみ出した中身は見えないまま失われる）。スクロールできる枠（auto・scroll）や画面より狭い枠だけが、正当な受け皿
  const spansViewport = (el) => { const r = rectOf(el); return r.left <= 1 && r.right >= W - 1; };
  const containsOverflow = (el) => { const x = cs(el).overflowX; return clipsX(el) && !(['hidden', 'clip'].includes(x) && spansViewport(el)); };
  const clippedByAncestor = (el) => {
    for (let p = el.parentElement; p && p !== document.body && p !== de; p = p.parentElement) if (containsOverflow(p)) return true;
    return false;
  };
  const all = cap([...document.body.querySelectorAll('*')], 5000);
  const out = {hscroll: null, offscreen: [], tap: [], clipped: [], overlap: [], noalt: [], contrast: [], elements: all.length};

  // 1 横スクロール
  const sw = Math.max(de.scrollWidth, document.body ? document.body.scrollWidth : 0);
  const masked = ['hidden', 'clip'].includes(cs(de).overflowX) || ['hidden', 'clip'].includes(cs(document.body).overflowX);
  if (sw > W + 1 && !masked) out.hscroll = {scrollWidth: sw, innerWidth: W};

  // 2 画面の外へはみ出した要素（外に退避した off-canvas は見ない。はみ出しの親だけを出す）
  const flagged = new Set();
  for (const el of all) {
    if (!visible(el) || hiddenByAria(el)) continue;
    const r = rectOf(el);
    if (r.width < 4) continue;
    const partlyRight = r.left < W && r.right > W + 1, partlyLeft = r.right > 0 && r.left < -1;
    if (!(partlyRight || partlyLeft) || clippedByAncestor(el)) continue;
    if (el.parentElement && flagged.has(el.parentElement)) { flagged.add(el); continue; }
    flagged.add(el);
    out.offscreen.push({hint: hint(el), left: Math.round(r.left), right: Math.round(r.right)});
  }
  out.offscreen = cap(out.offscreen, 10);

  // 3 押せる要素の大きさ
  if (opts.touch) {
    const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=switch]';
    for (const el of document.body.querySelectorAll(sel)) {
      if (el.disabled || !visible(el) || hiddenByAria(el)) continue;
      let r = rectOf(el);
      if (r.right < 0 || r.left > W) continue;
      if (el.tagName === 'A' && cs(el).display === 'inline') {
        const own = [...el.parentElement.childNodes].filter(n => n !== el && n.nodeType === 3 && n.textContent.trim()).length;
        if (own) continue;   // 文章の中のリンク
      }
      if (el.type === 'checkbox' || el.type === 'radio') {
        const l = el.labels && el.labels[0];
        if (l) { const lr = rectOf(l); if (lr.width > r.width) r = lr; }
      }
      if (r.width < opts.tapMin - 0.5 || r.height < opts.tapMin - 0.5) out.tap.push({hint: hint(el), w: Math.round(r.width), h: Math.round(r.height)});
    }
    out.tap = cap(out.tap, 40);
  }

  // 4 文字が切れている要素（overflow hidden で、はみ出していて、ellipsis でも line-clamp でもない）
  const clippedSet = new Set();
  for (const el of all) {
    if (['INPUT', 'TEXTAREA', 'SELECT', 'IMG', 'SVG', 'CANVAS', 'VIDEO'].includes(el.tagName.toUpperCase())) continue;
    const s = cs(el);
    const ox = ['hidden', 'clip'].includes(s.overflowX), oy = ['hidden', 'clip'].includes(s.overflowY);
    if (!ox && !oy) continue;
    if (!(el.textContent || '').trim() || !visible(el) || hiddenByAria(el)) continue;
    const lineClamp = s.webkitLineClamp && s.webkitLineClamp !== 'none';
    const hx = ox && el.scrollWidth > el.clientWidth + 2 && s.textOverflow !== 'ellipsis' && el.clientWidth > 0;
    const hy = oy && el.scrollHeight > el.clientHeight + 2 && !lineClamp && s.textOverflow !== 'ellipsis' && el.clientHeight > 0;
    if (!hx && !hy) continue;
    // 画面の幅いっぱいの殻が横に切っているだけなら、本当の原因は中のはみ出した要素（はみ出しの検査が出す）。殻そのものは出さない
    if (hx && !hy && spansViewport(el)) continue;
    let inside = false;
    for (let p = el.parentElement; p; p = p.parentElement) if (clippedSet.has(p)) { inside = true; break; }
    if (inside) continue;
    clippedSet.add(el);
    out.clipped.push({hint: hint(el), axis: hx ? 'x' : 'y', content: hx ? el.scrollWidth : el.scrollHeight, box: hx ? el.clientWidth : el.clientHeight});
  }
  out.clipped = cap(out.clipped, 15);

  // 5 文字・6 コントラスト（文字ごとの矩形を 1 度だけ集める）
  const colorCache = new Map();
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const g = cv.getContext('2d', {willReadFrequently: true});
  const rgba = (v) => {
    if (colorCache.has(v)) return colorCache.get(v);
    g.clearRect(0, 0, 1, 1); g.fillStyle = '#000'; g.fillStyle = v; g.fillRect(0, 0, 1, 1);
    const d = g.getImageData(0, 0, 1, 1).data; const c = [d[0], d[1], d[2], d[3] / 255];
    colorCache.set(v, c); return c;
  };
  const lum = (c) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const texts = []; let n = 0, node;
  while ((node = walker.nextNode()) && n < 3000) {
    n++;
    if (!node.textContent.trim()) continue;
    const el = node.parentElement;
    if (!el || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'OPTION'].includes(el.tagName) || !visible(el) || hiddenByAria(el)) continue;
    const range = document.createRange(); range.selectNodeContents(node);
    // 省略記号・overflow で切れている枠の外にはみ出した文字は見えていない。枠で切った矩形にする（省略された文字の誤検知を避ける）
    const clipBoxes = [];
    for (let p = el; p && p !== document.body && p !== de; p = p.parentElement) {
      const ps = cs(p);
      if (['hidden', 'clip', 'auto', 'scroll'].includes(ps.overflowX) || ['hidden', 'clip', 'auto', 'scroll'].includes(ps.overflowY)) clipBoxes.push(rectOf(p));
    }
    const clip = (r) => {
      let l = r.left, t = r.top, rr = r.right, bb = r.bottom;
      for (const c of clipBoxes) { l = Math.max(l, c.left); t = Math.max(t, c.top); rr = Math.min(rr, c.right); bb = Math.min(bb, c.bottom); }
      return {left: l, top: t, right: rr, bottom: bb, width: rr - l, height: bb - t};
    };
    const rects = [...range.getClientRects()].map(clip).filter(r => r.width >= 6 && r.height >= 6);
    if (rects.length) texts.push({el, rects});
  }
  const groups = new Map();
  if (opts.contrast) {
    for (const t of texts) {
      const el = t.el, s = cs(el);
      if (el.closest('button[disabled],[aria-disabled="true"],:disabled')) continue;
      if (parseFloat(s.opacity) < 1) continue;
      let fg = rgba(s.color);
      let stack = [], unknown = false;
      for (let p = el; p; p = p.parentElement) {
        const ps = cs(p);
        if (ps.backgroundImage !== 'none') { unknown = true; break; }
        const bg = rgba(ps.backgroundColor);
        if (bg[3] > 0) { stack.push(bg); if (bg[3] >= 1) break; }
      }
      if (unknown) continue;
      let base = stack.length && stack[stack.length - 1][3] >= 1 ? stack.pop() : null;
      if (!base) continue;   // 背景が決まらない（透明のまま根まで）
      while (stack.length) { const b = stack.pop(); base = [0, 1, 2].map(i => b[i] * b[3] + base[i] * (1 - b[3])).concat([1]); }
      if (fg[3] < 1) fg = [0, 1, 2].map(i => fg[i] * fg[3] + base[i] * (1 - fg[3])).concat([1]);
      const l1 = lum(fg), l2 = lum(base), ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
      const px = parseFloat(s.fontSize), bold = parseInt(s.fontWeight, 10) >= 700;
      const need = (px >= 24 || (px >= 18.66 && bold)) ? 3 : 4.5;
      if (ratio >= need) continue;
      const key = fg.slice(0, 3).join() + '|' + base.slice(0, 3).join() + '|' + need;
      const e = groups.get(key) || {count: 0, ratio, need, hint: hint(el), fg: fg.slice(0, 3).map(Math.round), bg: base.slice(0, 3).map(Math.round)};
      e.count++; groups.set(key, e);
    }
    out.contrast = cap([...groups.values()].sort((a, b) => b.count - a.count), 8);
  }
  // 重なり: 別の要素の文字の矩形どうし
  const items = [];
  for (const t of cap(texts, 700)) for (const r of cap(t.rects, 6)) items.push({el: t.el, r});
  const seen = new Set();
  for (let i = 0; i < items.length && out.overlap.length < 8; i++) {
    for (let j = i + 1; j < items.length; j++) {
      const a = items[i], b = items[j];
      if (a.el === b.el) continue;
      const ix = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
      const iy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
      if (ix < 4 || iy < 3) continue;
      const small = Math.min(a.r.width * a.r.height, b.r.width * b.r.height);
      if (ix * iy < 0.4 * small || iy < 0.4 * Math.min(a.r.height, b.r.height)) continue;
      const cx = Math.max(a.r.left, b.r.left) + ix / 2, cy = Math.max(a.r.top, b.r.top) + iy / 2;
      if (cx >= 0 && cx < W && cy >= 0 && cy < H) {
        const top = document.elementFromPoint(cx, cy);
        if (!top || !(a.el.contains(top) || b.el.contains(top) || top.contains(a.el) || top.contains(b.el))) continue;
      }
      const key = hint(a.el) + '||' + hint(b.el);
      if (seen.has(key)) continue;
      seen.add(key);
      out.overlap.push({a: hint(a.el), b: hint(b.el), at: [Math.round(cx), Math.round(cy)]});
      if (out.overlap.length >= 8) break;
    }
  }

  // 7 alt の無い画像
  for (const img of document.body.querySelectorAll('img,input[type=image]')) {
    if (img.hasAttribute('alt') || img.getAttribute('role') === 'presentation' || img.getAttribute('role') === 'none' || hiddenByAria(img)) continue;
    const r = rectOf(img);
    if (r.width < 2 || r.height < 2) continue;
    out.noalt.push({hint: (img.getAttribute('src') || '').slice(-60) || hint(img)});
  }
  out.noalt = cap(out.noalt, 10);
  return out;
}
"""


# ---- 結果の集約（ブラウザに依存しない。試験はここを直接呼ぶ） ----
def _label(width: int, theme: str) -> str:
    return f"{width}{'D' if theme == 'dark' else ''}"


def aggregate(combo_results: list[dict[str, Any]]) -> dict[str, Any]:
    """組み合わせごとの検査結果を、問題ごとに 1 件へまとめる。同じ問題が複数の幅に出れば 1 件にして幅を並べる。"""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    console_errors: list[str] = []
    failed: list[str] = []
    unverified: list[str] = []
    checks: list[dict[str, Any]] = []

    def add(kind: str, where: str, severity: str, title: str, detail: str, combo: dict[str, Any]) -> None:
        key = (kind, where)
        item = groups.setdefault(key, {"kind": kind, "location": where, "severity": severity, "title": title,
                                      "detail": detail, "combos": [], "screenshot": combo.get("screenshot")})
        label = _label(combo["width"], combo["theme"])
        if label not in item["combos"]:
            item["combos"].append(label)
        if SEVERITY_ORDER[severity] < SEVERITY_ORDER[item["severity"]]:
            item["severity"] = severity

    for combo in combo_results:
        page_tag = combo.get("page", "")
        prefix = f"{page_tag} " if page_tag else ""
        if combo.get("error"):
            unverified.append(f"{prefix}{_label(combo['width'], combo['theme'])}: {combo['error']}")
            checks.append({"viewport": f"{combo['width']}x{VIEWPORT_HEIGHT}", "theme": combo["theme"],
                           "screenshot": combo.get("screenshot"), "status": "skip", "note": combo["error"][:500]})
            continue
        found = combo.get("found") or {}
        for note in combo.get("notes") or []:
            unverified.append(f"{prefix}{_label(combo['width'], combo['theme'])}: {note}")
        h = found.get("hscroll")
        if h:
            add("hscroll", f"{prefix}ページ全体", "major", "横スクロールが出る",
                f"内容の幅 {h['scrollWidth']}px が画面の幅 {h['innerWidth']}px を超える", combo)
        for item in found.get("offscreen") or []:
            add("offscreen", prefix + item["hint"], "major", "画面の外へはみ出している要素",
                f"左 {item['left']}px・右 {item['right']}px（画面の幅 {combo['width']}px）", combo)
        for item in found.get("tap") or []:
            add("tap", prefix + item["hint"], "minor", f"押せる要素が小さい（{TAP_MIN}px 未満）",
                f"{item['w']}x{item['h']}px", combo)
        for item in found.get("clipped") or []:
            axis = "横" if item["axis"] == "x" else "縦"
            add("clipped", prefix + item["hint"], "minor", "文字が切れている",
                f"{axis}方向: 内容 {item['content']}px が枠 {item['box']}px を超え、省略記号もない", combo)
        for item in found.get("overlap") or []:
            add("overlap", f"{prefix}{item['a']} × {item['b']}", "major", "文字どうしが重なっている",
                f"画面上の位置 {item['at'][0]},{item['at'][1]}", combo)
        for item in found.get("noalt") or []:
            add("noalt", prefix + item["hint"], "minor", "画像に alt が無い", "装飾なら alt=\"\" を付ける", combo)
        for item in found.get("contrast") or []:
            sev = "major" if item["ratio"] < 3 else "minor"
            add("contrast", f"{prefix}{item['hint']}（ほか計 {item['count']} か所）", sev, "文字と背景の差が足りない",
                f"比 {item['ratio']:.2f}（必要 {item['need']}）・文字 rgb{tuple(item['fg'])}・背景 rgb{tuple(item['bg'])}", combo)
        for text in combo.get("console") or []:
            if text not in console_errors:
                console_errors.append(text)
        for text in combo.get("failed") or []:
            if text not in failed:
                failed.append(text)
        for text in combo.get("page_errors") or []:
            add("pageerror", f"{prefix}{text[:120]}", "major", "ページで例外が起きた", text[:600], combo)
        count_now = sum(1 for g in groups.values() if _label(combo["width"], combo["theme"]) in g["combos"])
        checks.append({"viewport": f"{combo['width']}x{VIEWPORT_HEIGHT}", "theme": combo["theme"],
                       "screenshot": combo.get("screenshot"), "status": "fail" if count_now else "pass",
                       "note": f"{prefix}問題 {count_now} 件"})
    findings = []
    for g in groups.values():
        findings.append({"severity": g["severity"], "title": g["title"], "detail": g["detail"],
                         "location": g["location"][:500], "viewport": ",".join(g["combos"])[:32], "kind": g["kind"],
                         "screenshot": g["screenshot"], "combos": g["combos"]})
    for text in console_errors:
        findings.append({"severity": "minor", "title": "console の error", "detail": text[:600], "location": "console",
                         "viewport": "", "kind": "console", "screenshot": None, "combos": []})
    for text in failed:
        status = re.match(r"(\d{3}) ", text)
        code = int(status.group(1)) if status else 0
        sev = "major" if code >= 500 or not code else ("info" if "favicon" in text else "minor")
        findings.append({"severity": sev, "title": "失敗した要求", "detail": text[:600], "location": text[:300],
                         "viewport": "", "kind": "request", "screenshot": None, "combos": []})
    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], -len(f["combos"])))
    if any(f["severity"] in ("critical", "major") for f in findings):
        verdict = "fail"
    elif unverified:
        verdict = "partial"
    else:
        verdict = "pass"
    counts = {level: sum(1 for f in findings if f["severity"] == level) for level in SEVERITY_ORDER}
    return {"verdict": verdict, "findings": findings, "counts": counts, "console_errors": console_errors,
            "failed_requests": failed, "unverified": unverified, "checks": checks}


def short_result(agg: dict[str, Any], *, report_id: str | None, screenshots: int, elapsed: float) -> dict[str, Any]:
    """親の LLM へ返す短い本文。件数と上位 TOP 件だけ（詳しくは報告）。"""
    top = [{"severity": f["severity"], "what": f["title"], "where": f["location"][:80],
            "viewport": f["viewport"], "detail": f["detail"][:100]} for f in agg["findings"][:TOP]]
    counts = agg["counts"]
    summary = (f"判定 {agg['verdict']}。問題 {sum(counts.values())} 件（重大 {counts['critical']}・主要 {counts['major']}・"
               f"軽微 {counts['minor']}・参考 {counts['info']}）。画面写真 {screenshots} 枚。{elapsed:.0f} 秒。")
    out: dict[str, Any] = {"verdict": agg["verdict"], "summary": summary, "counts": counts, "top_findings": top}
    if len(agg["findings"]) > TOP:
        out["more"] = f"ほか {len(agg['findings']) - TOP} 件は報告に載せた"
    if agg["unverified"]:
        out["unverified"] = [u[:120] for u in agg["unverified"][:3]]
    if report_id:
        out["report_id"] = report_id
    return out


def report_body(agg: dict[str, Any], *, urls: list[str], title: str, elapsed: float) -> dict[str, Any]:
    """control_deck.report（kind ui_verify）の入力の形。"""
    findings = [{k: f[k] for k in ("severity", "title", "detail", "location", "viewport", "screenshot")}
                for f in agg["findings"][:200]]
    for item in findings:
        if not item["screenshot"]:
            item.pop("screenshot")
    counts = agg["counts"]
    return {
        "kind": "ui_verify",
        "title": title or f"UI 検査: {urls[0]}"[:300],
        "summary": (f"ui_check（台本・LLM なし）で {len(agg['checks'])} 通りを {elapsed:.0f} 秒で検査。"
                    f"重大 {counts['critical']}・主要 {counts['major']}・軽微 {counts['minor']}・参考 {counts['info']}。"
                    "見た目の良し悪しの判断（画像を読むモデルが要る）と操作の流れは見ていない。"),
        "verdict": agg["verdict"],
        "target": ", ".join(urls)[:2048],
        "checks": [{**c, "screenshot": c["screenshot"]} if c.get("screenshot") else {k: v for k, v in c.items() if k != "screenshot"}
                   for c in agg["checks"][:60]],
        "findings": findings,
        "console_errors": agg["console_errors"][:100],
        "failed_requests": agg["failed_requests"][:100],
        "unverified": agg["unverified"][:60],
    }


# ---- ブラウザでの実行 ----
BOX_SITE = "/ui-check-site"          # 箱の中での playwright 一式の場所（読み取り専用）
BOX_SCRIPT = "/ui-check/ui_check.py"
BOX_WORK = "/uic-work"                # 作業用（箱ごとの /tmp は触らない。ブラウザの一時ファイルもここ）
BOX_TIMEOUT_S = TOTAL_TIMEOUT_S + 30


def _chrome() -> str:
    from app.integrations.opencode import provider

    return provider._browser_executable()  # noqa: SLF001 - この PC の Chrome を使う（Playwright のブラウザを取りに行かない）


def _shot_name(page_index: int, n_pages: int, width: int, theme: str) -> str:
    base = f"w{width}-{theme}.png"
    return f"p{page_index + 1}-{base}" if n_pages > 1 else base


async def run(arguments: dict[str, Any], out_dir: Path, *, blocked_ports: set[int]) -> dict[str, Any]:
    """検査を実行し、aggregate の結果と撮った写真の数・時間を返す。"""
    planned = plan(arguments, blocked_ports)
    chrome = _chrome()
    if not chrome:
        raise UiCheckRefused("この PC に Chrome が見つかりません")
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    results = await asyncio.wait_for(_run_browser(planned, out_dir, chrome, blocked_ports), timeout=TOTAL_TIMEOUT_S)
    elapsed = time.monotonic() - started
    agg = aggregate(results)
    return {"agg": agg, "planned": planned, "elapsed": elapsed,
            "screenshots": sum(1 for r in results if r.get("screenshot") and not r.get("error"))}


async def _run_browser(planned: dict[str, Any], out_dir: Path, chrome: str, blocked_ports: set[int]) -> list[dict[str, Any]]:
    from playwright.async_api import async_playwright

    results: list[dict[str, Any]] = []
    n_pages = len(planned["urls"])
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=chrome, headless=True)
        try:
            contexts: dict[str, Any] = {}
            blocked: set[str] = set()
            for theme in sorted({theme for _, theme in planned["combos"]}):
                ctx = await browser.new_context(color_scheme=theme, viewport={"width": 1280, "height": VIEWPORT_HEIGHT},
                                                ignore_https_errors=True, service_workers="block")
                await ctx.route("**/*", _router(blocked_ports, blocked))
                contexts[theme] = ctx
            for index, url in enumerate(planned["urls"]):
                for width, theme in planned["combos"]:
                    tag = f"[{index + 1}]" if n_pages > 1 else ""
                    results.append(await _one(contexts[theme], url, width, theme, out_dir,
                                              _shot_name(index, n_pages, width, theme), planned["wait_for"], tag, blocked,
                                              planned["steps"]))
            for ctx in contexts.values():
                await ctx.close()
        finally:
            await browser.close()
    return results


def _router(blocked_ports: set[int], blocked: set[str]):
    async def handler(route) -> None:
        parts = urlsplit(route.request.url)
        if parts.scheme in ("data", "blob", "about"):
            await route.continue_()
            return
        port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
        if (parts.hostname or "").lower() in LOOPBACK_HOSTS and port not in blocked_ports:
            await route.continue_()
            return
        blocked.add(route.request.url)
        await route.abort("blockedbyclient")
    return handler


async def _one(ctx, url: str, width: int, theme: str, out_dir: Path, shot: str, wait_for: str, tag: str,
               blocked: set[str], steps: list[dict[str, str]]) -> dict[str, Any]:
    result: dict[str, Any] = {"width": width, "theme": theme, "page": tag, "screenshot": shot, "console": [],
                              "failed": [], "page_errors": []}
    page = await ctx.new_page()
    try:
        await page.set_viewport_size({"width": width, "height": VIEWPORT_HEIGHT})
        page.on("console", lambda m: result["console"].append(m.text[:300])
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.on("pageerror", lambda e: result["page_errors"].append(str(e)[:600]))
        page.on("response", lambda r: result["failed"].append(f"{r.status} {r.request.method} {r.url[:200]}")
                if r.status >= 400 else None)
        page.on("requestfailed", lambda r: result["failed"].append(f"0 {r.method} {r.url[:200]}（{(r.failure or '')[:60]}）")
                if r.url not in blocked else None)
        try:
            response = await page.goto(url, wait_until="load", timeout=NAV_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 - 開けないのは検査できなかったこと
            result["error"] = f"{url} を開けません（{str(exc).splitlines()[0][:150]}）"
            result["screenshot"] = None
            return result
        if wait_for:
            try:
                await page.wait_for_selector(wait_for, state="visible", timeout=WAIT_TIMEOUT_MS)
            except Exception:  # noqa: BLE001
                result.setdefault("notes", []).append(f"待つ条件 {wait_for} が {WAIT_TIMEOUT_MS // 1000} 秒で満たされなかった")
        for number, step in enumerate(steps, 1):
            try:
                if step["action"] == "click":
                    await page.click(step["selector"], timeout=5000)
                elif step["action"] == "fill":
                    await page.fill(step["selector"], step.get("value", ""), timeout=5000)
                elif step["action"] == "press":
                    await page.keyboard.press(step["key"])
                else:
                    await page.wait_for_selector(step["selector"], state="visible", timeout=5000)
            except Exception as exc:  # noqa: BLE001 - 手順が通らなかったことは確かめきれなかったこと
                result.setdefault("notes", []).append(f"手順 {number}（{step['action']}）が通らなかった: {str(exc).splitlines()[0][:100]}")
                break
        try:   # 通信が落ち着くのを少し待つ（SSE などで終わらないページは打ち切る）
            await page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:  # noqa: BLE001
            pass
        if response is not None and response.status >= 400 and not result["failed"]:
            result["failed"].append(f"{response.status} GET {url[:200]}")
        await page.screenshot(path=str(out_dir / shot), full_page=True, animations="disabled")
        result["found"] = await page.evaluate(INSPECT_JS, {"touch": width <= TOUCH_MAX_WIDTH, "tapMin": TAP_MIN,
                                                         "contrast": theme == "dark"})
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"検査に失敗（{str(exc).splitlines()[0][:150]}）"
    finally:
        await page.close()
    return result


# ---- 箱（pod）の中で動かす ----
def box_blocked_ports(extra: set[int] = frozenset()) -> set[int]:
    """箱の中から見える、開いてはいけないポート。ControlDeck 本体（8765 など）・箱とホストをつなぐ中継（pod が `-T` で
    ホストの 127.0.0.1 へ届かせる口。AI アシスタントの中継は 19100〜19899 から選ぶ）・外向きの関所。"""
    from app.maintenance import cli_box

    return set(extra) | set(range(cli_box.ASSISTANT_PORT_BASE, cli_box.ASSISTANT_PORT_BASE + cli_box.ASSISTANT_PORT_SPAN))


def _site_mounts() -> list[tuple[Path, Path]]:
    """ホストの venv の playwright と、その依存（greenlet・pyee・typing_extensions）だけを箱へ読み取り専用で見せる。"""
    import playwright

    site = Path(playwright.__file__).resolve().parent.parent
    names = ("playwright", "greenlet", "pyee", "typing_extensions.py")
    return [(site / name, Path(BOX_SITE) / name) for name in names if (site / name).exists()]


def box_argv(pod: str, out_dir: Path, work: Path, name: str = "") -> list[str]:
    """pod の中で検査の実行器を 1 回だけ動かす podman の引数。書けるのは画面写真の置き場と作業用の場所だけ。"""
    from app.maintenance import sandbox
    from app.platforms import host       # 先頭には書かない（箱の中では app が無い）

    return sandbox.container_argv(
        [host.box_python, BOX_SCRIPT, f"{BOX_WORK}/spec.json"],
        workdir=Path(BOX_WORK), writable=[out_dir], name=name,
        ro_binds=[(Path(__file__).resolve(), Path(BOX_SCRIPT)), *_site_mounts()],
        binds=[(work, Path(BOX_WORK))], pod=pod,
        env={"PYTHONPATH": BOX_SITE, "HOME": BOX_WORK, "TMPDIR": BOX_WORK, "XDG_CACHE_HOME": f"{BOX_WORK}/.cache",
             "PYTHONDONTWRITEBYTECODE": "1"})


async def run_in_pod(arguments: dict[str, Any], out_dir: Path, *, pod: str, blocked_ports: set[int]) -> dict[str, Any]:
    """箱（pod）の中で検査を実行し、run と同じ形の結果を返す。URL・幅の検査はホストでも行い、実行器の中でもやり直す。"""
    import tempfile

    from app.platforms import host

    planned = plan(arguments, blocked_ports)
    if not host.box_browser:
        raise UiCheckRefused("この Mac の箱の中では、Chrome を安全に動かせないので、画面の自動確認は使えません")
    chrome = _chrome()
    if not chrome:
        raise UiCheckRefused("この PC に Chrome が見つかりません")
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="ui-check-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        (work / "spec.json").write_text(json.dumps({
            "arguments": arguments, "out_dir": str(out_dir), "chrome": chrome, "blocked_ports": sorted(blocked_ports)}),
            encoding="utf-8")
        container = f"cd-ui-check-{work.name[-8:]}"
        argv = box_argv(pod, out_dir, work, container)
        import subprocess

        try:     # asyncio のサブプロセスは使わない（子の監視の仕組みに依存しない。別のスレッドで subprocess.run）
            done = await asyncio.wait_for(asyncio.to_thread(
                subprocess.run, argv, capture_output=True, timeout=BOX_TIMEOUT_S, check=False), timeout=BOX_TIMEOUT_S + 5)
        except (asyncio.TimeoutError, subprocess.TimeoutExpired):
            subprocess.run([host.tool("podman") or "podman", "rm", "-f", "-t", "1", container], capture_output=True, timeout=30, check=False)
            raise asyncio.TimeoutError from None
        err = done.stderr
        result_path = work / "result.json"
        if done.returncode != 0 or not result_path.exists():
            raise UiCheckRefused(f"箱の中で検査を実行できませんでした: {(err or b'').decode('utf-8', 'replace').strip()[-300:]}")
        results = json.loads(result_path.read_text(encoding="utf-8"))
    elapsed = time.monotonic() - started
    agg = aggregate(results)
    return {"agg": agg, "planned": planned, "elapsed": elapsed,
            "screenshots": sum(1 for r in results if r.get("screenshot") and not r.get("error")), "where": "box"}


def main(argv: list[str]) -> int:
    """箱の中の実行器: spec.json（arguments・out_dir・chrome・blocked_ports）を読み、結果を同じ場所の result.json へ書く。"""
    spec_path = Path(argv[1])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    blocked = {int(p) for p in spec["blocked_ports"]}
    planned = plan(spec["arguments"], blocked)
    out_dir = Path(spec["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    results = asyncio.run(asyncio.wait_for(_run_browser(planned, out_dir, str(spec["chrome"]), blocked), timeout=TOTAL_TIMEOUT_S))
    (spec_path.parent / "result.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
