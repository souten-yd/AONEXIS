// ControlDeck の権限モード（OpenCode v2 プラグイン、依存なし）。
//
// ControlDeck は判断させたい操作（shell・edit・write・webfetch・execute）を設定で ask にし、
// ここの evaluate で許可・確認を決める。禁止リスト（systemctl・shutdown・deck.sh の管理など）は
// 設定の deny がこのフックより先に決まるので、ここでは触らない（緩めることもできない）。
//
// モードは CONTROLDECK_PERMISSION_FILE（JSON {"mode": "ask" | "auto"}）から呼ばれるたびに読む。
// 画面で切り替えた結果が、サーバーを起こし直さずに次の操作から効く。
//   ask  … 判断させる操作はすべて確認（Claude Code の既定に近い）
//   auto … 箱の中は全部自動（設定の禁止リストを除く）。箱の外（host）は編集だけ自動
import { readFileSync, statSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { isAbsolute, join, relative, resolve, sep } from "node:path";

const FILE = process.env.CONTROLDECK_PERMISSION_FILE || "";
// 箱の外（host）で動くときは境界が無いので、Auto でもコマンドは自動にしない
const HOST = process.env.CONTROLDECK_ISOLATION === "host";
let cache = { stamp: "", mode: "auto", plan: new Set(), children: null };

function readState() {
  if (!FILE) return { mode: "auto", plan: new Set(), children: null };
  try {
    // 同じ時刻の刻みの中で 2 回書かれても読み直せるように、inode と大きさも見る（置き換えで inode が変わる）
    const info = statSync(FILE);
    const stamp = `${info.mtimeMs}:${info.ino}:${info.size}`;
    if (stamp !== cache.stamp) {
      const data = JSON.parse(readFileSync(FILE, "utf8"));
      cache = { stamp, mode: data.mode === "ask" ? "ask" : "auto",
        plan: new Set(Array.isArray(data.plan_sessions) ? data.plan_sessions.map(String) : []),
        children: data.children && typeof data.children === "object" ? data.children : null };
    }
  } catch {
    // 読めなければ安全側（確認）に倒す
    return { mode: "ask", plan: cache.plan, children: cache.children };
  }
  return cache;
}

// ---- 掲示板の担当範囲（board/scope_hook.py と同じ約束: active.json｜<uid24>.json・config.json）----
// 掲示板の仕事を取った担い手が、その仕事の担当範囲（paths）の外を編集しようとしたとき。block は deny、warn は警告を添える。
const SCOPE_DIR = process.env.CONTROLDECK_BOARD_SCOPE_DIR || "";

function readJson(path) {
  try { return JSON.parse(readFileSync(path, "utf8")); } catch { return null; }
}

export function inScope(paths, rel) {
  if (!paths.length) return true;
  for (const raw of paths) {
    const p = String(raw).trim().replace(/^(\.\/)+/, "").replace(/\/+$/, "");
    if (!p) continue;
    if (/[*?[]/.test(p)) {
      const re = new RegExp("^" + p.replace(/[.+^${}()|\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".") + "$");
      if (re.test(rel)) return true;
    } else if (rel === p || rel.startsWith(p + "/")) return true;
  }
  return false;
}

export function scopeCheck(action, resources, cwd, dir = SCOPE_DIR) {
  if (!dir || (action !== "edit" && action !== "write")) return null;
  const mode = (readJson(join(dir, "config.json")) || {}).mode || "warn";
  if (mode === "off") return null;
  let scope = readJson(join(dir, "active.json"));
  if (!scope) {
    let branch = "";
    try { branch = execFileSync("git", ["-C", cwd, "symbolic-ref", "--short", "-q", "HEAD"], { encoding: "utf8", timeout: 3000 }).trim(); } catch { /* git が無い・作業場でない */ }
    const m = /^task\/([A-Za-z0-9._:-]{1,24})-\d+$/.exec(branch);
    scope = m ? readJson(join(dir, m[1] + ".json")) : null;
  }
  if (!scope) return null;
  const paths = (scope.paths || []).map(String);
  const root = resolve(cwd);
  const outside = [];
  for (const raw of resources || []) {
    const full = isAbsolute(String(raw)) ? resolve(String(raw)) : resolve(root, String(raw));
    if (full !== root && !full.startsWith(root + sep)) continue; // 作業場の外は箱の隔離の仕事
    const rel = relative(root, full).split(sep).join("/");
    if (!inScope(paths, rel)) outside.push(rel);
  }
  if (!outside.length) return null;
  return { effect: mode === "block" ? "deny" : "warn",
    message: `この仕事の担当範囲（${paths.slice(0, 6).join(", ")}）の外です: ${outside.slice(0, 4).join(", ")}。範囲を広げるなら board_post で理由を書き、配り手に頼んでください` };
}

// ---- 子エージェントの同時数（同じモデルを取り合わない）----
// 子は常に裏で動く。同時 1 のモデルへ親と子 2 つが要求を出すと、会話が替わるたびに先頭の再利用が 0 になり、
// 毎回 3〜4 万トークンを読み直した（2026-12-20 本番）。同じモデルで動く子は、そのモデルのスロット数までにする。
// ControlDeck が children（{agents: 名前→モデル, limits: モデル→上限, running: 名前→動いている数}）を書く。
// 起こした直後は running にまだ載らないので、ここでも直近 PENDING_MS の起動を数える（同じ回答で 2 つ頼まれた場合）。
const PENDING_MS = 20_000;
const pendingStarts = [];   // [{model, at}]

export function childLimit(agent, children, now = Date.now(), pending = pendingStarts) {
  if (!children || !children.agents || !agent) return null;
  const model = children.agents[agent];
  if (!model) return null;
  const limit = Number((children.limits || {})[model]);
  if (!Number.isFinite(limit) || limit < 1) return null;
  const sameModel = Object.entries(children.agents).filter(([, m]) => m === model).map(([name]) => name);
  const running = sameModel.reduce((sum, name) => sum + Number((children.running || {})[name] || 0), 0);
  for (let i = pending.length - 1; i >= 0; i--) if (now - pending[i].at >= PENDING_MS) pending.splice(i, 1);
  const stamp = Number(children.updated_at || 0) * 1000;
  // ControlDeck の数に、その後に起こした分を足す（数えた後の起動だけ）
  const fresh = pending.filter((p) => p.model === model && p.at > stamp && now - p.at < PENDING_MS).length;
  const used = running + fresh;
  if (used >= limit) {
    return { effect: "deny", model, limit,
      message: `${model.startsWith("機械 ") ? model : `モデル ${model}`} は同時 ${limit} 本までです（いま ${used} 本が動いています）。先の子の結果が届いてから、この子を起こしてください。待つ間はモデルへ要求を出さず、「結果を待つ」と短く伝えて終わってください` };
  }
  pending.push({ model, at: now });
  return null;
}

export function currentMode() {
  return readState().mode;
}

// 危ない形（どれか 1 つでも含めば確認）。消す・上書きする・外へ出す・権限や状態を変える。
const DANGEROUS = [
  /(^|[\s;&|(])(rm|rmdir|shred|truncate|dd|mkfs\w*|wipefs)(\s|$)/,
  /(^|[\s;&|(])(mv|chmod|chown|chgrp|ln)\s/,
  /(^|[\s;&|(])(sudo|su|doas|pkexec)(\s|$)/,
  /(^|[\s;&|(])(curl|wget|scp|rsync|ssh|sftp|ftp|nc|ncat|telnet)(\s|$)/,
  /(^|[\s;&|(])(kill|pkill|killall)(\s|$)/,
  /(^|[\s;&|(])(docker|podman|kubectl)(\s|$)/,
  /(^|[\s;&|(])git\s+(push|reset|clean|rebase|checkout\s+--|restore|stash\s+(drop|clear)|branch\s+-[dD]|tag\s+-d|filter-branch|gc)/,
  /(^|[\s;&|(])(npm|pnpm|yarn|bun)\s+(i|install|add|remove|uninstall|publish|update|upgrade|ci)(\s|$)/,
  /(^|[\s;&|(])(pip|pip3|uv|poetry|pipx)\s+(install|uninstall|add|remove|sync)(\s|$)/,
  /(^|[\s;&|(])python3?\s+-m\s+pip\s/,
  /(^|[\s;&|(])(apt|apt-get|dnf|yum|snap|brew)(\s|$)/,
  /(^|[\s;&|(])find\s.*\s-(delete|exec|execdir|ok)(\s|$)/,
  /(^|[\s;&|(])(sed|perl)\s+(-[a-zA-Z]*i)/,
  /(^|[^<])>\s*[^&\s]/, // 上書きのリダイレクト（>&2 などは除く）
  /\|\s*(sh|bash|zsh|python3?|node)(\s|$)/,
  /(^|[\s;&|(])(eval|exec|source)\s/,
  // 1 つのコマンドの中で別のコマンドを走らせる形（判定を素通りする）
  /`|\$\(|<\(|>\(|\n|\r/,
  /(^|[\s;&|(])(sh|bash|zsh|dash|fish|python3?|node|deno|bun|perl|ruby|php)\s+(-[a-zA-Z]*[ce]\b|<<)/,
  /(^|[\s;&|(])(xargs|nohup|setsid|timeout|nice|ionice|stdbuf|watch)(\s|$)/,
  /(^|[\s;&|(])find\s+(.*\s)?-(fprint|fprintf|fls|fprint0)(\s|$)/,
  /(^|[\s;&|(])sort\s+(.*\s)?(-[a-zA-Z]*o|--output)(\s|=|$)/,
  /--output(=|\s)/,
  /(^|[\s;&|(])git\s+(switch|checkout)\s.*(-f\b|--force|--discard-changes)/,
  /(^|[\s;&|(])git\s+branch\s.*(-f\b|--force|-M\b|-C\b)/,
  /(^|[\s;&|(])git\s+-c\s/,
];

// 読むだけの形（何も書かない・ほかのプログラムを動かさない）。プランで通してよいのはこれだけ。
// fd -x・rg --pre・uniq IN OUT・tree -o・file -C のように書いたり実行したりできるものは入れない（レビュー指摘 2026-11-18）
const READ_ONLY_HEAD = new Set([
  "ls", "cat", "head", "tail", "wc", "pwd", "echo", "grep", "rg", "find", "stat", "du", "df", "which", "date",
  "diff", "cmp", "cut", "tr", "jq", "basename", "dirname", "realpath", "readlink", "sha256sum", "md5sum",
  "true", "test", "[", "cd",
]);
// git は読むだけに見えても、リポジトリの設定（core.fsmonitor・diff.external）のプログラムを動かしうる。
// 確認モードと箱の外では確認し、Auto の箱の中は通す（2026-11-18 利用者「箱の中は許可不要」。止めると作業が途切れた）
const GIT_READ = /^git\s+(-C\s+\S+\s+)?((status|diff|log|show|rev-parse|ls-files|blame|describe)(\s|$)|remote\s+-v$)/;
// 版を見るだけ（プログラムは動くが何も変えない）
const VERSION_ONLY = /^(node|python3?|npm|pnpm|yarn|bun|git|rg|uname)\s+(--version|-v|-V)$/;
// rg --pre は別のプログラムを動かす（grep -C・find -o のような読むための引数は止めない）
const READ_ONLY_FORBIDDEN_ARGS = /(^|\s)(--pre(-glob)?|--ext-diff|--textconv)(\s|=|$)/;

// 捨てるだけの出力先（2>/dev/null・2>&1）は何も書かない。これで読むだけのコマンドが「変更」扱いになっていた
// （2026-11-18 本番: `ls -la x 2>/dev/null | head` がプランで止まり、書き込もうとしているように見えた）
// 決まった形だけを外し、残った > や <>・単独の &（裏で別のコマンドを動かす）は読むだけと認めない
const DISCARD_OUTPUT = /(^|\s)([12]?>{1,2}\s*\/dev\/null|2>&1|1>&2)(?=\s|;|\||&&|$)/g;

export function isReadOnly(command) {
  const text = String(command || "").replace(DISCARD_OUTPUT, "$1").trim();
  if (!text || DANGEROUS.some((pattern) => pattern.test(text)) || READ_ONLY_FORBIDDEN_ARGS.test(text)) return false;
  if (/>/.test(text) || /&/.test(text.replace(/&&/g, ""))) return false;
  return splitCommands(text).every((part) => READ_ONLY_HEAD.has(part.split(/\s+/)[0])
    || GIT_READ.test(part) || VERSION_ONLY.test(part));
}

// 自動でよい形（全体がこれだけで出来ていること）。読むだけに、テスト・ビルド・整形・作業用のフォルダ作りを足したもの
const SAFE_HEAD = new Set([
  ...READ_ONLY_HEAD, "printf", "ag", "fd", "tree", "file", "sort", "uniq", "mkdir", "touch",
]);
const SAFE_COMMANDS = [
  /^git\s+(status|diff|log|show|branch|rev-parse|ls-files|blame|describe|remote\s+-v|add|commit|switch|fetch)(\s|$)/,
  /^(npm|pnpm|yarn|bun)\s+(run\s+)?(test|build|lint|typecheck|check|format)(\s|$)/,
  /^npx\s+(tsc|vitest|jest|eslint|prettier|playwright\s+test)(\s|$)/,
  /^(python3?|\.?\.?\/?\.?venv\/bin\/python3?)\s+-m\s+(pytest|unittest|compileall|py_compile|mypy|ruff|black)(\s|$)/,
  /^(pytest|ruff|mypy|black|tsc|eslint|prettier|cargo\s+(build|test|check|fmt|clippy)|go\s+(build|test|vet|fmt)|make(\s+(test|build|check))?)(\s|$)/,
  /^node\s+--check\s/,
];

function splitCommands(command) {
  return command.split(/&&|\|\||;|\|/).map((part) => part.trim()).filter(Boolean);
}

export function judgeShell(command) {
  const text = String(command || "").trim();
  if (!text) return { effect: "ask", message: "空のコマンド" };
  for (const pattern of DANGEROUS) {
    if (pattern.test(text)) return { effect: "ask", message: "危ない可能性のある操作のため確認します" };
  }
  const parts = splitCommands(text);
  const safe = parts.every((part) => {
    const head = part.split(/\s+/)[0];
    return SAFE_HEAD.has(head) || SAFE_COMMANDS.some((pattern) => pattern.test(part));
  });
  if (safe) return { effect: "allow", message: "Auto: 読むだけ・テスト・ビルドのコマンド" };
  return { effect: "ask", message: "Auto: 自動で判断できないため確認します" };
}

// プランでは何も変えない（2026-11-18 利用者「プランの際はビルドモードではないことが明確にわかること」）。
// 規則で allow に決まったもの（ビルドのときに「いつも許可」と答えたものなど）も止める。止めるのは:
//   編集・書き込み、変更を伴うコマンド、子のエージェント（子はビルドの扱いになり編集できてしまう）。
// 読むだけのコマンドと Web の取得は、Auto かつ箱の中なら通す。確認モード・箱の外では確認する（プランで確認が緩まないように）。
// ControlDeck の道具（MCP）は確認する。
export function decidePlan(action, resources, mode = "auto") {
  switch (action) {
    case "edit":
    case "write":
      return { effect: "deny", message: "プラン: 編集しません。直すにはビルドに切り替えてください" };
    case "subagent":
    case "task":
      return { effect: "deny", message: "プラン: 子のエージェントは使いません（ビルドに切り替えると使えます）" };
    case "shell": {
      const commands = (resources || []).map((r) => String(r || "").trim());
      if (commands.length === 0 || !commands.every(isReadOnly)) {
        return { effect: "deny", message: "プラン: 読むだけと確認できないコマンドは実行しません（何も変更していません）。read・grep・glob で調べてください" };
      }
      return mode === "auto" && !HOST ? { effect: "allow", message: "プラン: 読むだけのコマンド" }
        : { effect: "ask", message: "プラン: 読むだけのコマンドです（確認モードのため確認します）" };
    }
    case "execute":
      return { effect: "ask", message: "プラン: ControlDeck の道具は確認します" };
    case "webfetch":
      // 調べた結果で計画するので、Auto の箱の中では読みに行ける
      return mode === "auto" && !HOST ? { effect: "allow", message: "プラン: Web を読むだけ" }
        : { effect: "ask", message: "プラン: 外への取得は確認します" };
    default:
      return null;
  }
}

/** このイベントがプランか: エージェント名、または ControlDeck が書いたプランのセッション一覧 */
export function isPlanEvent(event, state = readState()) {
  return event?.agent === "plan" || (event?.sessionID != null && state.plan.has(String(event.sessionID)));
}

export function decide(mode, action, resources) {
  if (mode !== "auto") return null; // 確認モード: 設定どおり（ask）
  // Auto: 箱の中は何をしても確認しない（2026-11-18 利用者「Auto モードは箱の中であればなにしても許可不要で進めて良い」）。
  // 設定の禁止リスト（deny）はこのフックより先に決まるので緩まない
  if (!HOST) return { effect: "allow", message: "Auto: 箱の中" };
  switch (action) {
    case "edit":
    case "write":
      return { effect: "allow", message: "Auto: プロジェクト内の編集" };
    case "execute":
      return { effect: "allow", message: "Auto: ControlDeck の道具（MCP）" };
    case "shell":
      return { effect: "ask", message: "Auto: 箱の外（host）で動いているため確認します" };
    default:
      return null; // webfetch など外へ出るものは確認のまま
  }
}

export default {
  id: "controldeck.permission",
  async setup(ctx) {
    await ctx.permission.hook("evaluate", (event) => {
      if (event.effect === "deny") return; // 禁止は緩めない
      const scope = scopeCheck(event.action, event.resources, event.cwd || process.cwd());
      if (scope && scope.effect === "deny") { // 担当範囲の外（止める設定）。記録は実行後の監査
        event.effect = "deny";
        event.message = scope.message;
        return;
      }
      const state = readState();
      if (event.action === "subagent" || event.action === "task") {
        const verdict = childLimit(String((event.resources || [])[0] || ""), state.children);
        if (verdict) {
          event.effect = verdict.effect;
          event.message = verdict.message;
          return;
        }
      }
      if (isPlanEvent(event, state)) {
        // プランは allow で決まったものも見直す（止めるだけ。ask を allow にするのは読むだけのコマンドだけ）
        const verdict = decidePlan(event.action, event.resources, state.mode);
        if (!verdict) return;
        if (event.effect === "allow" && verdict.effect === "allow") return;
        event.effect = verdict.effect;
        event.message = verdict.message;
        return;
      }
      if (event.effect !== "ask") { // ビルド: allow で決まったものは触らない（警告だけ添える）
        if (scope) event.message = `警告: ${scope.message}`;
        return;
      }
      const verdict = decide(state.mode, event.action, event.resources);
      if (!verdict) return;
      event.effect = verdict.effect;
      event.message = scope ? `警告: ${scope.message}（${verdict.message}）` : verdict.message;
    });
  },
};
