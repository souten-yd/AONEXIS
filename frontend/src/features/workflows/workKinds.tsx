/** 作業の種類ごとの色と印（1 か所の表）。
 *
 * 目的: 管理者が「いまどの子が何をしているか」を一目で見分ける（2026-12-20 利用者「この作業や Nexarch の種類別に
 *       アクセント色を変えたり、マークを付けたりして、管理者が分かりやすくして」「子の作業ね」）。
 * 使う所: AI アシスタントの子エージェントの行（OpenCodeActivity）・会話の中の AI チームの札（ConversationTeams）・
 *         Nexarch のチームの役（TeamView・TeamRoles・TeamMission）。各所はこの表だけを見る（同じ種類に違う色を付けない）。
 *
 * 決まり:
 * - 色だけに頼らない。印（アイコン）と短い札（言葉）を必ず添える。
 * - 状態の色（実行中=アクセントの青・完了=緑・失敗=赤・止まっているかも=琥珀）と同じ色相を、種類には使わない。
 *   種類はシアン・紫・赤紫・墨・枠だけの 5 つ。
 * - 役の名前は増える（利用者が Nexarch で役を足す・OpenCode に子が増える）。知らない名前は語から種類を当て、
 *   当たらなければ「汎用」の見た目で名前をそのまま札にする。
 */
import type { ReactNode, SVGProps } from "react";

export type WorkKindId = "explore" | "build" | "check" | "lead" | "general";

type IconProps = SVGProps<SVGSVGElement>;
const svg = (children: ReactNode, strokeWidth = 2) => function Icon(props: IconProps) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round"
      width="1em" height="1em" aria-hidden {...props}>{children}</svg>
  );
};

/** 印（どれも 24px の線画。文字の大きさに合わせて縮む）。 */
export const WorkIcon = {
  search: svg(<><circle cx="11" cy="11" r="6.5" /><path d="M16 16l4.5 4.5" /></>),
  code: svg(<><path d="M8.5 7L3.5 12l5 5" /><path d="M15.5 7l5 5-5 5" /></>),
  eye: svg(<><path d="M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12z" /><circle cx="12" cy="12" r="2.6" /></>),
  check: svg(<><rect x="4" y="4" width="16" height="16" rx="3.5" /><path d="M8.5 12.2l2.5 2.5 4.7-5.2" /></>),
  flag: svg(<><path d="M6 21V4" /><path d="M6 5h11l-2.2 3.5L17 12H6" /></>),
  dot: svg(<><circle cx="12" cy="12" r="7.5" /><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none" /></>),
  cube: svg(<><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z" /><path d="M4 7.5l8 4.5 8-4.5" /><path d="M12 12v9" /></>),
  note: svg(<><path d="M9 18V5.5l10-2V16" /><circle cx="6.5" cy="18" r="2.5" /><circle cx="16.5" cy="16" r="2.5" /></>),
  file: svg(<><path d="M7 3h7l4 4v14H7z" /><path d="M14 3v4h4" /><path d="M10 13h5M10 17h5" /></>),
  terminal: svg(<><rect x="3" y="4.5" width="18" height="15" rx="2.5" /><path d="M7.5 10l3 2.5-3 2.5" /><path d="M13 15h3.5" /></>),
  pencil: svg(<><path d="M4 20l1-4.5L16.5 4l3.5 3.5L8.5 19 4 20z" /><path d="M14 6.5l3.5 3.5" /></>),
  globe: svg(<><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17" /><path d="M12 3.5c2.6 2.4 2.6 14.6 0 17-2.6-2.4-2.6-14.6 0-17z" /></>),
  branch: svg(<><circle cx="6.5" cy="5.5" r="2" /><circle cx="6.5" cy="18.5" r="2" /><circle cx="17.5" cy="9" r="2" /><path d="M6.5 7.5v9" /><path d="M17.5 11c0 3.5-5 2.5-9.5 5.5" /></>),
  plug: svg(<><path d="M9 3.5v5M15 3.5v5" /><path d="M6.5 8.5h11v3a5.5 5.5 0 01-11 0v-3z" /><path d="M12 17v3.5" /></>),
  ask: svg(<><circle cx="12" cy="12" r="8.5" /><path d="M9.7 9.6a2.4 2.4 0 114 1.8c-.9.7-1.7 1.2-1.7 2.3" /><path d="M12 16.7v.1" /></>),
  star: svg(<path d="M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8-5.2-2.8-5.2 2.8 1-5.8-4.3-4.1 5.9-.8L12 3.5z" />),
  bolt: svg(<path d="M13.5 2.5L5 13.5h6l-1 8 8.5-11.5h-6l1-7.5z" />),
  tick: svg(<path d="M5 12.5l4.5 4.5L19 7" />, 2.6),
  cross: svg(<path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />, 2.6),
  warn: svg(<><path d="M12 4l9 15.5H3L12 4z" /><path d="M12 10v4.5" /><path d="M12 17.2v.1" /></>, 2.2),
} satisfies Record<string, (props: IconProps) => ReactNode>;

export interface WorkKind {
  id: WorkKindId;
  /** 種類の名前（表・説明に出す） */
  label: string;
  Icon: (props: IconProps) => ReactNode;
  /** 札（小さな丸い札）の色 */
  chip: string;
  /** 入れ子の左の線・カードの縁の色 */
  rail: string;
  /** 文字・印だけに色を付けるとき */
  text: string;
  /** 丸いアバターなど、塗りの上に白い文字を載せるとき */
  solid: string;
  /** 印の小さな角丸の札（塗り + 印の色） */
  tile: string;
}

export const WORK_KINDS: Record<WorkKindId, WorkKind> = {
  explore: {
    id: "explore", label: "調べる", Icon: WorkIcon.search,
    chip: "bg-cyan-50 text-cyan-800 ring-cyan-200 dark:bg-cyan-950/60 dark:text-cyan-200 dark:ring-cyan-800",
    rail: "border-cyan-400 dark:border-cyan-600", text: "text-cyan-700 dark:text-cyan-300", solid: "bg-cyan-600",
    tile: "bg-cyan-600 text-white dark:bg-cyan-500 dark:text-cyan-950",
  },
  build: {
    id: "build", label: "作る", Icon: WorkIcon.code,
    chip: "bg-violet-50 text-violet-800 ring-violet-200 dark:bg-violet-950/60 dark:text-violet-200 dark:ring-violet-800",
    rail: "border-violet-400 dark:border-violet-600", text: "text-violet-700 dark:text-violet-300", solid: "bg-violet-600",
    tile: "bg-violet-600 text-white dark:bg-violet-500 dark:text-white",
  },
  check: {
    id: "check", label: "確かめる", Icon: WorkIcon.eye,
    chip: "bg-fuchsia-50 text-fuchsia-800 ring-fuchsia-200 dark:bg-fuchsia-950/60 dark:text-fuchsia-200 dark:ring-fuchsia-800",
    rail: "border-fuchsia-400 dark:border-fuchsia-600", text: "text-fuchsia-700 dark:text-fuchsia-300", solid: "bg-fuchsia-600",
    tile: "bg-fuchsia-600 text-white dark:bg-fuchsia-500 dark:text-white",
  },
  lead: {
    id: "lead", label: "指揮・難所", Icon: WorkIcon.flag,
    chip: "bg-zinc-800 text-white ring-zinc-800 dark:bg-zinc-100 dark:text-zinc-900 dark:ring-zinc-100",
    rail: "border-zinc-700 dark:border-zinc-200", text: "text-zinc-900 dark:text-zinc-50", solid: "bg-zinc-800 dark:bg-zinc-600",
    tile: "bg-zinc-800 text-white dark:bg-zinc-100 dark:text-zinc-900",
  },
  general: {
    id: "general", label: "汎用", Icon: WorkIcon.dot,
    chip: "bg-white text-zinc-700 ring-zinc-300 dark:bg-zinc-900 dark:text-zinc-200 dark:ring-zinc-600",
    rail: "border-zinc-300 dark:border-zinc-600", text: "text-zinc-600 dark:text-zinc-300", solid: "bg-zinc-500",
    tile: "bg-zinc-200 text-zinc-700 dark:bg-zinc-700 dark:text-zinc-100",
  },
};

interface RoleDef { kind: WorkKindId; label: string; Icon?: (props: IconProps) => ReactNode }

/** 名前の決まっている役（OpenCode の子・Nexarch の段と担い手の役）。札は短い日本語。 */
const ROLES: Record<string, RoleDef> = {
  // OpenCode の子エージェント（subagent_type）
  explore: { kind: "explore", label: "探索" },
  researcher: { kind: "explore", label: "調査" },
  developer: { kind: "build", label: "開発" },
  build: { kind: "build", label: "開発" },
  sculptor: { kind: "build", label: "3D", Icon: WorkIcon.cube },
  sound: { kind: "build", label: "音", Icon: WorkIcon.note },
  reviewer: { kind: "check", label: "レビュー" },
  evaluator: { kind: "check", label: "評価", Icon: WorkIcon.check },
  "quick-checker": { kind: "check", label: "確認", Icon: WorkIcon.check },
  "ui-verifier": { kind: "check", label: "画面確認", Icon: WorkIcon.check },
  plan: { kind: "lead", label: "計画" },
  general: { kind: "general", label: "汎用" },
  // Nexarch の段（tier）と、担い手の役
  implement: { kind: "build", label: "実装" },
  review: { kind: "check", label: "レビュー" },
  prove: { kind: "check", label: "証明", Icon: WorkIcon.check },
  hard: { kind: "lead", label: "難所", Icon: WorkIcon.bolt },
  leader: { kind: "lead", label: "リーダー", Icon: WorkIcon.star },
  member: { kind: "general", label: "メンバー" },
};

/** 知らない名前（利用者が足した役・新しい子）を語から当てる。上から順に見る。 */
const GUESS: [RegExp, WorkKindId][] = [
  [/review|レビュー|査読/i, "check"],
  [/verif|check|eval|prov|test|audit|確認|検証|評価|証明|試験|監査/i, "check"],
  [/explor|research|search|scout|read|調査|調べ|探/i, "explore"],
  [/lead|plan|hard|architect|design|指揮|リーダー|計画|設計|難/i, "lead"],
  [/implement|develop|build|code|write|fix|実装|開発|作|書|直/i, "build"],
];

export interface WorkRole { kind: WorkKind; label: string; Icon: (props: IconProps) => ReactNode; known: boolean }

/** 役の名前 → 種類・札・印。知らない名前は語から種類を当て、名前をそのまま札にする。 */
export function workRole(name: string | null | undefined): WorkRole {
  const raw = (name ?? "").trim();
  const def = ROLES[raw.toLowerCase()];
  if (def) {
    const kind = WORK_KINDS[def.kind];
    return { kind, label: def.label, Icon: def.Icon ?? kind.Icon, known: true };
  }
  const guessed = GUESS.find(([pattern]) => pattern.test(raw))?.[1] ?? "general";
  const kind = WORK_KINDS[guessed];
  return { kind, label: raw || kind.label, Icon: kind.Icon, known: false };
}

/** Nexarch（AI チーム）へ任せた作業そのものの種類。印は Nexarch のマークを呼び出し側で添える。 */
export const TEAM_WORK_KIND = WORK_KINDS.lead;

/** Nexarch（AI チーム）へ任せた作業の札: Nexarch のマーク（呼び出し側が渡す）+「AI チーム」。 */
export function TeamWorkChip({ icon }: { icon: ReactNode }) {
  return (
    <span data-work-kind="team" title="Nexarch の AI チームに任せた作業"
      className={`${CHIP} text-[10px] ${TEAM_WORK_KIND.chip}`}>
      <span aria-hidden className="flex shrink-0 text-[11px]">{icon}</span>
      <span className="py-px">AI チーム</span>
    </span>
  );
}

const CHIP = "inline-flex max-w-full min-w-0 shrink-0 items-center gap-1 rounded-full px-1.5 py-0.5 font-semibold leading-none ring-1 ring-inset";

/** 役の札: 印 + 短い言葉。`label` を渡すと言葉だけ差し替える（Nexarch の役の名前・「リーダー」など）。 */
export function WorkRoleChip({ role, label, size = "sm", className = "", ...rest }: {
  role: string | null | undefined; label?: string; size?: "sm" | "md"; className?: string;
} & Record<`data-${string}`, string | undefined>) {
  const info = workRole(role);
  const { Icon } = info;
  return (
    <span data-work-kind={info.kind.id} title={`${info.kind.label}${role && info.label !== role ? `（${role}）` : ""}`}
      className={`${CHIP} ${size === "md" ? "text-xs" : "text-[10px]"} ${info.kind.chip} ${className}`} {...rest}>
      <Icon className={`shrink-0 ${size === "md" ? "text-[13px]" : "text-[11px]"}`} />
      <span className="min-w-0 truncate py-px">{label ?? info.label}</span>
    </span>
  );
}

/** 役の名札（子エージェントの行の頭）: 印の角丸の札 + 役の色の言葉。札（WorkRoleChip）より強く、行の主役として読ませる。
 *  `active`（いま動いている・要対応）は塗り、終わったものは淡い地にして、動いている子だけが目に入るようにする。 */
export function WorkRoleBadge({ role, active = true, ...rest }: {
  role: string | null | undefined; active?: boolean;
} & Record<`data-${string}`, string | undefined>) {
  const info = workRole(role);
  const { Icon } = info;
  return (
    <span data-work-kind={info.kind.id} title={`${info.kind.label}${role && info.label !== role ? `（${role}）` : ""}`}
      data-work-active={active ? "1" : "0"} className="inline-flex min-w-0 max-w-full items-center gap-1.5" {...rest}>
      <span aria-hidden className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-[12px] transition-colors ${active ? info.kind.tile : `ring-1 ring-inset ${info.kind.chip}`}`}><Icon /></span>
      <span className={`min-w-0 truncate text-xs font-bold ${info.kind.text}`}>{info.label}</span>
    </span>
  );
}

// ---- 操作（道具）の種類: 子の中の 1 行ずつに付ける小さな印 ----

export type WorkOpId = "read" | "search" | "command" | "write" | "web" | "agent" | "tool" | "ask" | "other";

export const WORK_OPS: Record<WorkOpId, { label: string; Icon: (props: IconProps) => ReactNode }> = {
  read: { label: "読む", Icon: WorkIcon.file },
  search: { label: "探す", Icon: WorkIcon.search },
  command: { label: "コマンド", Icon: WorkIcon.terminal },
  write: { label: "書く", Icon: WorkIcon.pencil },
  web: { label: "Web", Icon: WorkIcon.globe },
  agent: { label: "子エージェント", Icon: WorkIcon.branch },
  tool: { label: "道具", Icon: WorkIcon.plug },
  ask: { label: "質問", Icon: WorkIcon.ask },
  other: { label: "操作", Icon: WorkIcon.dot },
};

const OP_OF_TOOL: Record<string, WorkOpId> = {
  read: "read", grep: "search", glob: "search", list: "search", ls: "search", shell: "command", bash: "command",
  edit: "write", write: "write", patch: "write", multiedit: "write", webfetch: "web", websearch: "web",
  subagent: "agent", task: "agent", execute: "tool", skill: "tool", question: "ask",
};

export function workOp(toolName: string): WorkOpId {
  return OP_OF_TOOL[(toolName || "").toLowerCase()] ?? "other";
}

/** 操作の印（色は付けない。状態の点と役の色の邪魔をしない）。 */
export function WorkOpIcon({ tool, className = "" }: { tool: string; className?: string }) {
  const id = workOp(tool);
  const { Icon, label } = WORK_OPS[id];
  return (
    <span data-work-op={id} title={label} className={`flex h-5 w-3.5 shrink-0 items-center justify-center text-zinc-500 dark:text-zinc-400 ${className}`}>
      <Icon className="text-[12px]" />
    </span>
  );
}
