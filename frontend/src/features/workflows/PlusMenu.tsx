/** 入力欄の左下の「＋」。添付・機能の選択・OpenCode の権限を 1 つのメニューにまとめる。
 *
 * 2026-11-18 利用者の依頼「クリップ・機能選択・権限のボタンを並べると煩雑。Claude のように左下に＋を置いて、
 * そこから各機能へ」。あわせて「OpenCode の権限が消えた」を直す: 以前は入力欄の下の行に「いまのモードが
 * OpenCode のときだけ」出していたので、自動判定が文字を打つたびにチャットへ判定し直すと消えた。
 * ここでは OpenCode が使えるなら、判定に関係なくいつでも権限を変えられる。
 *
 * メニューは画面に固定して＋の上に出す（入力カードの枠に切られない）。押せる所は 44px 以上、背の低い画面では
 * 中をスクロールする。外側・Escape・＋が動くスクロール・回転で閉じる。矢印キーで項目を移る。
 *
 * 2026-11-18 利用者「項目が多すぎてはみ出る。スライドも微妙にできない。コンパクトにして高さを減らして」。
 * 全項目を説明つきの行で並べると約 1200px あった。機能はタイル、モードと権限は横並びの切り替えにし、
 * 切り替えには短い説明を添える（指の端末は title を読めない。2026-11-22 の依頼でボタンはアイコンのみになり、
 * 説明は title と sr-only へ移った）。上端はステータスバーに重ねない。
 * 2026-11-22 利用者「モードと権限は文字ではなくフラットデザインのアイコンで（どれを選んでいるか分かる
 * ように）。全体をコンパクトに・横幅も小さく・スタイリッシュに」「添付と機能タイルの 2 行目を無くして
 * 1 行に」。モード・権限はアイコンだけの 44px ボタン（名前と説明は aria-label・title へ。小さな名前の
 * 行は残す）、添付・操作の行と機能タイルは 1 行、幅は 336px → 288px。＋の隣の札も同じアイコンに揃えた。
 *
 * 2026-11-27 利用者「＋のメニューが飛ぶ（iPhone。画面の上の方に出て、入力欄の＋から離れる）」。
 * 原因: 位置を window.innerHeight から計算していた。iOS ではキーボードや縮んだ描画領域で innerHeight と
 * position:fixed の基準がずわり、bottom の値が画面の上端寄りになる。直し: fixed の探り要素で基準を実測して
 * ＋の上端に合わせ、見えている範囲（cd-keyboard-fit の --cd-app-top/--cd-app-height）からはみ出す分だけ
 * 上下へずらし、それでも足りない分はメニューの中だけスクロールする（画面全体は動かさない）。 */
/*
 * 2026-11-29 利用者「プラスメニューをもっとスタイリッシュでコンパクトに。OpenCode 利用時の USB 接続許可も
 * プラスメニューにて操作したい」。添付・会話モード・引き継ぎなどの操作は 1 行の小さなボタン（アイコンと短い名前。
 * 正式な名前は aria-label・title）に並べ、行を積まない。機能と開発対象は枠線のタイルをやめ、1 つの面の中の
 * セグメント（選んだものだけ白く浮く）にする。モード・権限・Nexarch は 1 行 3 つのまま（押すたびに切り替わる・
 * アイコンと小さな名前で状態が分かる）で、枠線をやめて色の面で状態を出す。USB 機器は、つながっているときだけ
 * 最後に 1 行（機器の名前・いまの状態・渡す/渡さないのスイッチ。行を押すと詳しいシート）。以前の作業フォルダの
 * 横の「USB」の札は無くした（二重になるため）。渡している間は＋に小さな印を付ける。 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { IconChat, IconClipboardList, IconFastForward, IconHammer, IconPaperclip, IconPause, IconPlay, IconPlus, IconSearch, IconSettings, IconSparkle, IconTerminal, IconUsb } from "../../components/icons";
import { AUTO_MODE_OPTION, type ModeOption } from "./ModeChip";
import { PERMISSION_MODES, type PermissionMode } from "./OpenCodeActivity";
import type { UsbControl } from "./ProjectUsb";
import { CAPABILITIES, TARGETS, targetInfo, type DevTargetState } from "./workspaceTargets";

/** 機能のアイコン。＋のタイルと入力欄の札は線のアイコンでそろえる（2026-11-20 利用者「スタイリッシュに」）。
 *  回答の見出しなど他の場所の絵文字はそのまま */
const MODE_ICONS: Record<string, (p: { className?: string }) => ReactNode> = {
  auto: IconSparkle, chat: IconChat, investigate: IconSearch, gen: IconSettings, run: IconPlay, code: IconTerminal,
};
export function modeIcon(id: string, fallback: ReactNode): ReactNode {
  const Icon = MODE_ICONS[id];
  return Icon ? <Icon /> : fallback;
}

/** 操作。short があれば先頭の 1 行のボタン（短い名前）に並べ、無ければ 1 行ずつの行で出す */
export interface PlusAction { id: string; icon: ReactNode; label: string; hint: string; short?: string; disabled?: boolean; onSelect: () => void }
/** ＋の中の切り替え（アイコンのトグル）。2026-11-29 利用者「＋の中に Nexarch のボタンをトグルのアイコンボタンとして、AI チームの入口に」 */
export interface PlusToggle { id: string; icon: ReactNode; label: string; hint: string; on: boolean; disabled?: boolean; onToggle: () => void }

const FOCUS = "focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 disabled:opacity-40";
// 行はどれも 1 行「アイコン・名前」（2026-11-22 利用者「説明の 2 行目を無くして 1 行に」。説明は title へ）
const ROW = `flex h-11 w-full items-center gap-2.5 rounded-xl px-2 text-left transition-colors hover:bg-zinc-100 dark:hover:bg-white/[0.06] ${FOCUS}`;
const ICON = "grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-zinc-100 text-[16px] text-zinc-600 dark:bg-white/[0.06] dark:text-zinc-300";
const HEADING = "flex min-w-0 items-baseline gap-2 px-1.5 pb-1 pt-1.5 text-[11px] font-medium text-zinc-500 dark:text-zinc-400";
const SEPARATOR = "mx-1.5 my-1 border-t border-zinc-200/70 dark:border-white/[0.07]";
/** 先頭の 1 行の操作ボタン（添付・会話モードなど）。アイコンの下に短い名前（モード・権限・Nexarch の行と同じ形。3 つ並べても名前を省略しない） */
const CHIP = `flex h-11 min-w-0 flex-1 flex-col items-center justify-center gap-[3px] rounded-xl bg-zinc-100/80 px-1 text-zinc-700 transition-colors hover:bg-zinc-200/70 dark:bg-white/[0.05] dark:text-zinc-200 dark:hover:bg-white/[0.1] ${FOCUS}`;
const CHIP_LABEL = "max-w-full truncate text-[10px] font-semibold leading-none";
/** 機能・開発対象のセグメント（1 つの面の中で、選んだものだけ白く浮く） */
const SEGMENTS = "grid grid-cols-3 gap-0.5 rounded-[14px] bg-zinc-100/80 p-0.5 dark:bg-white/[0.04]";
const SEGMENT = `flex h-11 min-w-0 items-center justify-center gap-1.5 rounded-xl px-1 transition-colors ${FOCUS}`;
const SEGMENT_ON = "bg-white text-accent-700 shadow-sm ring-1 ring-black/[0.06] dark:bg-zinc-700/80 dark:text-accent-300 dark:ring-white/10";
const SEGMENT_OFF = "text-zinc-600 hover:bg-white/70 hover:text-zinc-900 dark:text-zinc-300 dark:hover:bg-white/[0.07] dark:hover:text-zinc-50";
/** モード・権限・Nexarch の色の面（枠線なし。入力欄の札の TONE と同じ色の系統） */
const FACE = {
  plan: "bg-sky-100 text-sky-800 hover:bg-sky-200/70 dark:bg-sky-500/20 dark:text-sky-200 dark:hover:bg-sky-500/25",
  accent: "bg-accent-50 text-accent-700 hover:bg-accent-100 dark:bg-accent-500/15 dark:text-accent-300 dark:hover:bg-accent-500/20",
  amber: "bg-amber-50 text-amber-700 hover:bg-amber-100 dark:bg-amber-500/15 dark:text-amber-300 dark:hover:bg-amber-500/20",
  solid: "bg-accent-600 text-white hover:bg-accent-700",
  off: "bg-zinc-100/80 text-zinc-600 hover:bg-zinc-200/70 dark:bg-white/[0.05] dark:text-zinc-300 dark:hover:bg-white/[0.1]",
};
/** 選択中の色。メニューと入力欄の札で揃える */
const TONE = {
  plan: "border-sky-400 bg-sky-100 text-sky-800 dark:border-sky-600 dark:bg-sky-900/60 dark:text-sky-100",
  accent: "border-accent-500/40 bg-accent-50 text-accent-700 dark:border-accent-500/40 dark:bg-accent-600/15 dark:text-accent-300",
  amber: "border-amber-500/40 bg-amber-50 text-amber-700 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-300",
};
/** モード・権限・Nexarch の 3 つ並びのボタン（アイコンと、その下にいまの状態の名前） */
const TOGGLE_BUTTON = "flex h-11 w-full flex-col items-center justify-center gap-[3px] rounded-xl px-1 transition-colors";
const PERMISSION_NOTE: Record<PermissionMode, string> = { auto: "箱の中は確認なし", ask: "実行・編集は毎回確認" };

/** 矢印の向きで、見た目どおり隣の項目を選ぶ（上下は端で反対側へ回る） */
function nextItem(items: HTMLButtonElement[], current: HTMLButtonElement | null, key: string): HTMLButtonElement | null {
  const index = current ? items.indexOf(current) : -1;
  if (!current || index < 0) return items[0] ?? null;
  const center = (el: Element) => { const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; };
  const from = center(current);
  let best: HTMLButtonElement | null = null;
  let bestScore = Infinity;
  for (const item of items) {
    if (item === current) continue;
    const to = center(item);
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const sameRow = Math.abs(dy) < 4;
    const ahead = key === "ArrowRight" ? sameRow && dx > 0 : key === "ArrowLeft" ? sameRow && dx < 0
      : key === "ArrowDown" ? dy >= 4 : dy <= -4;
    if (!ahead) continue;
    const score = sameRow ? Math.abs(dx) : Math.abs(dy) * 1000 + Math.abs(dx);
    if (score < bestScore) { bestScore = score; best = item; }
  }
  if (best) return best;
  if (key === "ArrowDown") return items[0];
  return key === "ArrowUp" ? items[items.length - 1] : null;
}

const AGENT_MODES = [
  ["build", IconHammer, "ビルド", "作る・直す（ファイルを編集し、コマンドを実行する）", "編集・実行する"],
  ["plan", IconClipboardList, "プラン", "計画だけ。ファイルの編集や変更を伴うコマンドはしない", "計画だけ・変更なし"],
] as const;
/** 権限のアイコン。auto=早送り・ask=一時停止（＋の隣の札と同じ形） */
const PERMISSION_ICONS: Record<PermissionMode, (p: { className?: string }) => ReactNode> = { auto: IconFastForward, ask: IconPause };
/** 札（＋の隣）でも同じ形で出す（2026-11-22 利用者「札もアイコンに揃える」） */
export function agentIcon(mode: "build" | "plan", className?: string): ReactNode {
  const Icon = AGENT_MODES.find((m) => m[0] === mode)?.[1];
  return Icon ? <Icon className={className} /> : null;
}
export function permissionIcon(mode: PermissionMode, className?: string): ReactNode {
  const Icon = PERMISSION_ICONS[mode];
  return <Icon className={className} />;
}

/** 開発対象（作業場の機能の組み合わせ）。作るときは選べ、選んだ作業場は表示だけ。
 *  違いは 1 行の説明で読める。「詳しく」で機能の一覧（作るときだけ個別に入切）。 */
function DevTargetSection({ state, detail, onDetail }: { state: DevTargetState; detail: boolean; onDetail: (v: boolean) => void }) {
  const editable = state.mode === "create";
  const info = targetInfo(state.target);
  const caps = new Set(state.capabilities);
  const targetReason = (id: string): string => {
    if (id === "controldeck" && !state.isBody) return "元が AONEXIS 本体のときだけ選べます";
    if (id === "controldeck" && !state.canManage) return "AONEXIS 本体の作業場には設定の権限（settings.manage）が要ります";
    return "";
  };
  const capReason = (id: string): string => {
    if (id === "gpu") return "準備中";
    if (id === "mirror" && !state.isBody) return "元が AONEXIS 本体のときだけ";
    return "";
  };
  return (
    <>
      <div role="group" aria-label="開発対象" data-dev-target className="pt-1">
        <p aria-hidden className={HEADING}>
          <span className="shrink-0">開発対象</span>
          <span className="min-w-0 flex-1 truncate text-right text-[10px] font-normal text-zinc-500 dark:text-zinc-500">
            {editable ? "作るときに選ぶ" : "この作業場（変えられません）"}
          </span>
        </p>
        <div className={SEGMENTS}>
          {TARGETS.map((t) => {
            const selected = t.id === state.target;
            const reason = editable ? targetReason(t.id) : "";
            return (
              <button key={t.id} type="button" role="menuitemradio" aria-checked={selected} data-plus-item data-target-option={t.id}
                disabled={!editable || Boolean(reason)} title={reason || t.label}
                onClick={() => state.onTarget(t.id)}
                className={`${SEGMENT} ${selected ? SEGMENT_ON : SEGMENT_OFF} ${!editable && selected ? "disabled:opacity-100" : ""}`}>
                <span className="block max-w-full truncate text-[12px] font-medium leading-tight">{t.short}</span>
              </button>
            );
          })}
        </div>
        <p data-target-note className="line-clamp-1 px-1.5 pt-0.5 text-[11px] leading-4 text-zinc-500 dark:text-zinc-400" title={info?.note}>
          {info?.note ?? "この作業場の開発対象は不明です（古い作業場）"}
        </p>
        <button type="button" data-plus-item data-target-detail aria-expanded={detail} onClick={() => onDetail(!detail)}
          className={`flex h-11 w-full items-center gap-1 rounded-lg px-1.5 text-[11px] text-zinc-500 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-white/[0.06] ${FOCUS}`}>
          <span aria-hidden>{detail ? "▾" : "▸"}</span>詳しく（機能の一覧）
        </button>
        {detail && (
          <ul data-target-capabilities className="space-y-0.5 pb-1">
            {CAPABILITIES.map((c) => {
              const on = caps.has(c.id);
              const reason = capReason(c.id);
              const locked = !editable || Boolean(reason);
              return (
                <li key={c.id}>
                  <button type="button" role="switch" aria-checked={on} data-plus-item data-capability={c.id} disabled={locked}
                    title={reason || c.note} onClick={() => state.onCapability(c.id, !on)}
                    className={`flex h-11 w-full items-center gap-2 rounded-lg px-1.5 text-left hover:bg-zinc-100 disabled:hover:bg-transparent dark:hover:bg-white/[0.06] ${FOCUS} ${locked && !reason ? "disabled:opacity-100" : ""}`}>
                    <span aria-hidden className={`grid h-5 w-9 shrink-0 items-center rounded-full px-0.5 transition-colors ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-600"}`}>
                      <span className={`h-4 w-4 rounded-full bg-white shadow transition-transform ${on ? "translate-x-4" : ""}`} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-medium leading-4 text-zinc-900 dark:text-zinc-50">{c.label}</span>
                      <span className="block truncate text-[10px] leading-3 text-zinc-500 dark:text-zinc-400">{reason || c.note}</span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </>
  );
}

/** USB 機器の 1 行。左（名前と状態）を押すと詳しいシート、右のスイッチで渡す（自動・全部）/渡さない。
 *  スイッチはメニューを閉じない（入切がその場で見える）。 */
function UsbRow({ usb, onOpen }: { usb: UsbControl; onOpen: () => void }) {
  const on = usb.mode !== "off";
  const state = usb.mode === "auto" ? "全部を渡す" : usb.mode === "selected" ? `選んだ ${usb.selectedCount} 台を渡す` : "渡さない";
  return (
    <div role="group" aria-label="USB 機器" data-plus-usb className="mt-1 flex items-center gap-1">
      <button type="button" role="menuitem" data-plus-item data-usb-open onClick={onOpen}
        aria-label={`USB 機器: ${usb.summary}（${state}）。詳しく・選ぶ`} title="つながっている機器・渡す機器を選ぶ・会話サーバーを起こし直す"
        className={`${ROW} min-w-0 flex-1`}>
        <span aria-hidden className={`${ICON} ${on ? "!bg-accent-50 !text-accent-700 dark:!bg-accent-500/15 dark:!text-accent-300" : ""}`}><IconUsb /></span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline gap-1.5">
            <span className="shrink-0 text-[13px] font-medium leading-4 text-zinc-900 dark:text-zinc-50">USB</span>
            <span data-usb-state className={`truncate text-[11px] font-medium leading-4 ${on ? "text-accent-700 dark:text-accent-300" : "text-zinc-500 dark:text-zinc-400"}`}>
              {state}{usb.restartNeeded ? "・要起こし直し" : ""}
            </span>
          </span>
          <span className="block truncate text-[11px] leading-4 text-zinc-500 dark:text-zinc-400">{usb.summary}</span>
        </span>
      </button>
      <button type="button" role="menuitemcheckbox" aria-checked={on} data-plus-item data-usb-toggle disabled={usb.saving}
        aria-label={on ? "USB 機器を渡さない" : "USB 機器を全部渡す（箱の中の AI が書き込めます）"}
        title={on ? "渡さないようにする" : "つながっている機器を全部渡す（箱の中の AI が書き込み・消去できます）"}
        onClick={usb.onToggle}
        className={`grid h-11 w-12 shrink-0 place-items-center rounded-xl hover:bg-zinc-100 dark:hover:bg-white/[0.06] ${FOCUS}`}>
        <span aria-hidden className={`flex h-6 w-10 items-center rounded-full p-0.5 transition-colors ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-600"}`}>
          <span className={`h-5 w-5 rounded-full bg-white shadow transition-transform ${on ? "translate-x-4" : ""}`} />
        </span>
      </button>
    </div>
  );
}

export function PlusMenu({
  disabled, onAttach, attachDisabled, mode, modeOptions, detectedLabel, routing, onModeChange, permission, agent, actions = [], toggles = [], devTarget = null, usb = null,
}: {
  disabled?: boolean;
  onAttach: () => void;
  attachDisabled?: boolean;
  /** "auto" か、機能の id */
  mode: string;
  modeOptions: ModeOption[];
  detectedLabel: string;
  routing: boolean;
  onModeChange: (id: string) => void;
  /** OpenCode が使えるときだけ */
  permission?: { mode: PermissionMode; editable: boolean; onChange: (mode: PermissionMode) => void } | null;
  /** OpenCode のエージェント（ビルド／プラン） */
  agent?: { mode: "build" | "plan"; onChange: (mode: "build" | "plan") => void } | null;
  /** 会話の引き継ぎなど、そのときだけ出す操作 */
  actions?: PlusAction[];
  /** 切り替え（Nexarch など）。メニューの先頭にアイコンのトグルとして並べる */
  toggles?: PlusToggle[];
  /** OpenCode の「開発の作業場」を使うときだけ（作るときは選べる・選んだ作業場は表示だけ） */
  devTarget?: DevTargetState | null;
  /** OpenCode のプロジェクトへ USB 機器を渡す（管理者で、機器がつながっているときだけ） */
  usb?: UsbControl | null;
}) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState(false);
  const [pos, setPos] = useState<{ left: number; bottom: number; maxHeight: string } | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const place = () => {
    const rect = button.current?.getBoundingClientRect();
    if (!rect) return;
    // メニューの幅は className の 18rem と同じ量を px で測る（根の文字サイズが既定でなくても、位置の計算と実描画がずれない）
    const width = Math.min(18 * (parseFloat(getComputedStyle(document.documentElement).fontSize) || 16), window.innerWidth - 24);
    // position:fixed の基準は window.innerHeight と一致するとは限らない（iOS はキーボード・縮んだ描画領域で
    // ずかる。2026-11-27 の「メニューが飛ぶ」）。fixed の探り要素の下端で実測を合わせる。普通のブラウザでは
    // この値 = innerHeight なので、従来の innerHeight からの計算と同じになる。
    const probe = document.createElement("div");
    probe.style.cssText = "position:fixed;inset:0;visibility:hidden;pointer-events:none";
    document.body.appendChild(probe);
    const probeRect = probe.getBoundingClientRect();
    probe.remove();
    // 見えている範囲は、＋の rect と「同じ座標系」で作る。--cd-app-top/--cd-app-height は layout 基準
    // （visual viewport の上端のずれ）なので、探り要素の上端（= rect と layout のずれ分）を足して合わせる。
    // これを足さないと、iOS で viewport が上へずれている間（キーボード）に上へ飛ぶ。
    const root = document.documentElement;
    const fit = root.classList.contains("cd-keyboard-fit");
    const appTop = fit ? parseFloat(root.style.getPropertyValue("--cd-app-top")) || 0 : 0;
    // --cd-app-height が読めなければ殻は縮んでいないと見なして探り要素の高さを使う
    const appHeight = fit ? parseFloat(root.style.getPropertyValue("--cd-app-height")) || (probeRect.height - appTop) : 0;
    const visibleTop = probeRect.top + appTop;
    const visibleBottom = fit ? visibleTop + appHeight : probeRect.bottom;
    // 基準は＋の上端の 8px 上。中身がそこに収まらないときは下へずらし、下端も見えている範囲へ。
    // それでも残る分はメニューの中だけスクロール（maxHeight）。上端はステータスバーに重ねない。
    const height = menu.current?.offsetHeight ?? 0;
    let edge = rect.top - 8;
    if (height && edge - height < visibleTop + 4) edge = visibleTop + 4 + height;
    if (edge > visibleBottom - 4) edge = visibleBottom - 4;
    const maxHeight = `max(120px, calc(${Math.round(edge)}px - ${Math.round(visibleTop)}px - 4px - var(--cd-safe-area-top, env(safe-area-inset-top))))`;
    const next = {
      left: Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)),
      bottom: Math.max(8, probeRect.bottom - edge),
      maxHeight,
    };
    setPos((current) =>
      current && current.left === next.left && current.bottom === next.bottom && current.maxHeight === next.maxHeight ? current : next);
  };
  const close = (focus = true) => {
    setOpen(false);
    if (focus) button.current?.focus({ preventScroll: true });
  };
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!button.current?.contains(target) && !menu.current?.contains(target)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        close();
        return;
      }
      if (!["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
      const items = [...(menu.current?.querySelectorAll<HTMLButtonElement>("[data-plus-item]:not(:disabled)") ?? [])];
      if (items.length === 0) return;
      event.preventDefault();
      nextItem(items, document.activeElement as HTMLButtonElement, event.key)?.focus();
    };
    // 生成中は会話の欄が自動でスクロールする。これで閉じると、触っている最中にメニューが消える
    // （2026-11-18 利用者「スライドも微妙にできない」）。＋ごと動くスクロールのときだけ閉じる
    const onScroll = (event: Event) => {
      if (button.current && (event.target as Node).contains?.(button.current)) setOpen(false);
    };
    // キーボードの開閉は高さだけが変わる。置き直して開いたままにする。回転は閉じる。
    // iOS では window の resize が来ないことがある（main.tsx の実測）ので visualViewport も聞く
    const openedWidth = window.innerWidth;
    const onResize = () => {
      if (window.innerWidth !== openedWidth) setOpen(false);
      else place();
    };
    window.addEventListener("pointerdown", outside);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    window.visualViewport?.addEventListener("resize", onResize);
    window.visualViewport?.addEventListener("scroll", onResize);
    menu.current?.querySelector<HTMLButtonElement>("[data-plus-item]:not(:disabled)")?.focus({ preventScroll: true });
    return () => {
      window.removeEventListener("pointerdown", outside);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
      window.visualViewport?.removeEventListener("resize", onResize);
      window.visualViewport?.removeEventListener("scroll", onResize);
    };
  }, [open]);
  // 描いた後にもう一度測る（中身の高さで上にはみ出す分だけ下へずらす。機能の一覧の開閉でも同じ）
  useEffect(() => {
    if (!open) return;
    const frame = requestAnimationFrame(place);
    return () => cancelAnimationFrame(frame);
  }, [open, detail]);
  const toggle = () => {
    place();
    setOpen((current) => !current);
  };
  const modes = [AUTO_MODE_OPTION, ...modeOptions];
  const selectedMode = modes.find((option) => option.id === mode);
  const autoHint = routing ? "計画中…" : `いまは ${detectedLabel}`;
  const modeHint = mode === "auto" ? autoHint : selectedMode?.hint;
  // 短い名前のある操作は先頭の 1 行へ（添付を入れて 3 つまで。あふれた分と短い名前の無い操作は行で出す）
  const quick = actions.filter((a) => a.short).slice(0, 2);
  const rows = actions.filter((a) => !quick.includes(a));
  const usbOn = !!usb && usb.mode !== "off";
  return (
    <>
      <button ref={button} type="button" onClick={toggle} disabled={disabled} data-assistant-plus
        aria-label="添付・機能・権限" aria-haspopup="menu" aria-expanded={open}
        aria-describedby={usbOn ? "plus-usb-on" : undefined} title={usbOn ? "添付・機能・権限（USB 機器を渡しています）" : "添付・機能・権限"}
        className={`relative grid h-11 w-11 shrink-0 place-items-center rounded-full text-xl transition focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 disabled:opacity-50 ${
          open ? "bg-zinc-100 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-50" : "text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800"}`}>
        <IconPlus className={`transition-transform ${open ? "rotate-45" : ""}`} />
        {/* USB 機器を渡している間は＋に小さな印（箱の中の AI が機器へ書き込める状態を、開かなくても分かるように。
            入力欄の札にすると 320px で他の札と並び切らないので、＋の印にした） */}
        {usbOn && (
          <>
            <span aria-hidden data-plus-badge="usb" className="absolute right-2 top-2 h-2 w-2 rounded-full bg-accent-500 ring-2 ring-white dark:ring-zinc-900" />
            <span id="plus-usb-on" className="sr-only">USB 機器を渡しています</span>
          </>
        )}
      </button>
      {open && pos && createPortal(
        <div ref={menu} role="menu" aria-label="添付・機能・権限" style={{ left: pos.left, bottom: pos.bottom, maxHeight: pos.maxHeight }}
          className="fixed z-[100] w-[min(18rem,calc(100vw-1.5rem))] touch-pan-y overflow-y-auto overscroll-contain rounded-[20px] border border-zinc-200/80 bg-white/95 p-1.5 shadow-2xl shadow-black/10 ring-1 ring-black/[0.02] backdrop-blur-xl dark:border-white/10 dark:bg-zinc-900/95 dark:shadow-black/60">
          {/* 先頭の 1 行: 添付・会話モード・引き継ぎなどの操作（アイコンと短い名前。行を積まない） */}
          <div data-plus-quick className="flex items-center gap-1">
            <button type="button" role="menuitem" data-plus-item data-plus-action="attach" disabled={attachDisabled}
              aria-label="ファイルを添付" title="ファイルを添付: 画像は VLM へ、コード・文書・PDF は会話の資料へ"
              onClick={() => { close(false); onAttach(); }} className={CHIP}>
              <IconPaperclip aria-hidden className="shrink-0 text-[17px]" />
              <span className={CHIP_LABEL}>添付</span>
            </button>
            {quick.map((action) => (
              <button key={action.id} type="button" role="menuitem" data-plus-item data-plus-action={action.id} disabled={action.disabled}
                aria-label={action.label} title={`${action.label}: ${action.hint}`}
                onClick={() => { close(false); action.onSelect(); }} className={CHIP}>
                <span aria-hidden className="shrink-0 text-[17px] leading-none">{action.icon}</span>
                <span className={CHIP_LABEL}>{action.short}</span>
              </button>
            ))}
          </div>
          {rows.length > 0 && (
            <div className="pt-1">
              {rows.map((action) => (
                <button key={action.id} type="button" role="menuitem" data-plus-item data-plus-action={action.id} data-plus-action-row
                  disabled={action.disabled} title={action.hint}
                  onClick={() => { close(false); action.onSelect(); }} className={ROW}>
                  <span aria-hidden className={ICON}>{action.icon}</span>
                  <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-zinc-900 dark:text-zinc-50">{action.label}</span>
                </button>
              ))}
            </div>
          )}

          <div role="group" aria-label="機能" className="pt-1">
            <p aria-hidden className={HEADING}>
              <span className="shrink-0">機能</span>
              <span className="min-w-0 flex-1 truncate text-right text-[10px] font-normal text-zinc-500 dark:text-zinc-500">{modeHint}</span>
            </p>
            <div className={SEGMENTS}>
              {modes.map((option) => {
                const selected = option.id === mode;
                return (
                  <button key={option.id} type="button" role="menuitemradio" aria-checked={selected} data-plus-item data-mode-option={option.id}
                    title={option.id === "auto" ? autoHint : option.hint} onClick={() => { onModeChange(option.id); close(); }}
                    className={`${SEGMENT} ${selected ? SEGMENT_ON : SEGMENT_OFF}`}>
                    <span aria-hidden className="text-[15px] leading-none">{modeIcon(option.id, option.icon)}</span>
                    <span className="max-w-full truncate text-[11px] font-medium leading-none">{option.tile ?? option.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {devTarget && <DevTargetSection state={devTarget} detail={detail} onDetail={setDetail} />}
          {(agent || permission || toggles.length > 0 || usb) && <div role="separator" className={SEPARATOR} />}
          {(agent || permission || toggles.length > 0) && (
            // モード・権限・Nexarch を 1 行に 3 つ。どれも押すたびに切り替わる 1 つのボタン（2026-11-29 利用者「モードと権限を
            // アイコン 1 つ分にして、Nexarch のボタンと 3 つ並べ、押すとトグルで機能が変わるように」）。いまの状態はアイコンと下の名前で分かる
            <div data-mode-row className="grid grid-cols-3 gap-1">
              {agent && (() => {
                const current = AGENT_MODES.find((m) => m[0] === agent.mode) ?? AGENT_MODES[0];
                const next = agent.mode === "plan" ? "build" : "plan";
                const nextLabel = AGENT_MODES.find((m) => m[0] === next)?.[2] ?? "";
                const Icon = current[1];
                return (
                  <div role="group" aria-label="OpenCode のモード" className="min-w-0">
                    <button type="button" role="menuitem" data-plus-item data-agent-toggle data-current={agent.mode}
                      aria-label={`モード: ${current[2]}（押すと${nextLabel}）`} title={`${current[3]}。押すと${nextLabel}へ`}
                      onClick={() => { agent.onChange(next); close(); }}
                      className={`${TOGGLE_BUTTON} ${FOCUS} ${agent.mode === "plan" ? FACE.plan : FACE.accent}`}>
                      <Icon className="text-[17px]" />
                      <span className="text-[10px] font-semibold leading-none">{current[2]}</span>
                    </button>
                  </div>
                );
              })()}
              {permission && (() => {
                const next: PermissionMode = permission.mode === "auto" ? "ask" : "auto";
                const current = PERMISSION_MODES.find((o) => o.id === permission.mode);
                const nextLabel = PERMISSION_MODES.find((o) => o.id === next)?.label ?? "";
                const Icon = PERMISSION_ICONS[permission.mode];
                const note = permission.editable ? PERMISSION_NOTE[permission.mode] : `${PERMISSION_NOTE[permission.mode]}・変更は管理者`;
                return (
                  <div role="group" aria-label="OpenCode の権限" className="min-w-0">
                    <button type="button" role="menuitem" data-plus-item data-permission-toggle data-current={permission.mode}
                      disabled={!permission.editable}
                      aria-label={`権限: ${current?.label ?? ""}（${note}${permission.editable ? `・押すと${nextLabel}` : ""}）`}
                      title={`${current?.hint ?? ""}${permission.editable ? `。押すと${nextLabel}へ` : "（変更は管理者）"}`}
                      onClick={() => { if (permission.editable) permission.onChange(next); close(); }}
                      className={`${TOGGLE_BUTTON} ${FOCUS} ${permission.mode === "auto" ? FACE.accent : FACE.amber}`}>
                      <Icon className="text-[17px]" />
                      <span className="text-[10px] font-semibold leading-none">{current?.label ?? ""}</span>
                    </button>
                  </div>
                );
              })()}
              {toggles.map((t) => (
                <div key={t.id} role="group" aria-label={t.label} className="min-w-0">
                  <button type="button" role="menuitemcheckbox" aria-checked={t.on} disabled={t.disabled}
                    data-plus-item data-plus-toggle={t.id} title={t.hint} aria-label={`${t.label}（${t.on ? "入" : "切"}）: ${t.hint}`}
                    onClick={() => { close(false); t.onToggle(); }}
                    className={`${TOGGLE_BUTTON} ${FOCUS} ${t.on ? FACE.solid : FACE.off}`}>
                    <span aria-hidden className="text-[17px] leading-none">{t.icon}</span>
                    <span className="text-[10px] font-semibold leading-none">{t.label}</span>
                  </button>
                </div>
              ))}
            </div>
          )}
          {usb && <UsbRow usb={usb} onOpen={() => { close(false); usb.onOpen(); }} />}
        </div>,
        document.body,
      )}
    </>
  );
}

/** ＋の隣に出す小さな札（既定から変えた機能・OpenCode の権限）。押すと＋のメニューと同じ選択を外す/切り替える。 */
/** 入力欄の札。アイコンだけを出し（2026-11-19 利用者「文字はなし、×も不要、タップしたら消える」）、
 *  名前は読み上げとツールチップに残す。タップの動作は呼ぶ側が決める（外す・切り替える）。 */
export function ComposerPill({ icon, label, title, tone = "accent", onClick, kind }: {
  icon: ReactNode; label: string; title: string; tone?: "accent" | "amber" | "plan";
  onClick?: () => void;
  /** E2E と画面の計測用（data-composer-pill） */
  kind: string;
}) {
  const color = TONE[tone];
  return (
    <span data-composer-pill={kind} className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full border text-sm ${color}`}>
      <button type="button" onClick={onClick} title={title} aria-label={title}
        className="grid h-11 w-11 place-items-center rounded-full focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40">
        <span aria-hidden className="leading-none">{icon}</span>
        <span data-pill-label className="sr-only">{label}</span>
      </button>
    </span>
  );
}
