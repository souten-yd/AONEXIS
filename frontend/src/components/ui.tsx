/** UI プリミティブ: BottomSheet / Drawer / ConfirmDialog / Menu / Toasts / StatusBadge / Sparkline */
import {
  useEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { useToasts } from "../stores";
import type { AppStatus } from "../types";
import { IconX } from "./icons";

// ---- アイコンボタン（ページ見出し・行・シートの操作を1つの形にそろえる）----
const ICON_BUTTON_VARIANT = {
  /** その画面の主操作（追加・作成）。1画面に1つ。 */
  primary: "bg-accent-600 text-white shadow-sm shadow-accent-600/30 hover:bg-accent-700 active:bg-accent-800",
  /** 主操作の隣に置く補助操作（設定など）。 */
  soft: "bg-zinc-100 text-zinc-700 hover:bg-zinc-200 active:bg-zinc-300 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700",
  /** 行の中やシートの見出しの控えめな操作。 */
  ghost: "text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100",
  /** 破壊的操作の入口（確認ダイアログを開く）。 */
  danger: "text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40",
} as const;

/** 見た目は40pxの丸。タップ領域は ::after で44pxまで広げる。
 *  文字を出さないので、label は必ず渡す（aria-label と title になる）。 */
export function IconButton({
  label,
  variant = "soft",
  className = "",
  children,
  ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label"> & {
  label: string;
  variant?: keyof typeof ICON_BUTTON_VARIANT;
}) {
  return (
    <button
      type="button"
      title={label}
      {...props}
      aria-label={label}
      className={`cd-icon-button relative grid h-10 w-10 shrink-0 place-items-center rounded-full text-lg transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${ICON_BUTTON_VARIANT[variant]} ${className}`}
    >
      {children}
    </button>
  );
}

/** 一覧が空のときの箱。破線の枠 + 1行の案内 + （あれば）最初の1件を足す操作。 */
export function EmptyState({ children, actions }: { children: ReactNode; actions?: ReactNode }) {
  return (
    <div className="rounded-2xl border border-dashed border-zinc-300 px-6 py-10 text-center dark:border-zinc-700">
      <p className="mx-auto max-w-md text-sm leading-relaxed text-zinc-500">{children}</p>
      {actions && <div className="mt-4 flex flex-wrap items-center justify-center gap-2">{actions}</div>}
    </div>
  );
}

/** 文字つきのボタン（空の状態・シートの中の主操作と補助操作）。高さは44px。 */
export const primaryButtonClass =
  "inline-flex min-h-11 items-center justify-center gap-1.5 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40";
export const secondaryButtonClass =
  "inline-flex min-h-11 items-center justify-center gap-1.5 rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700 dark:hover:border-zinc-600";

/** 画面内の切替（タブ）。幅は文字数に比例させ、長いラベルだけが切れるのを防ぐ。
 *  3つ目の要素は380px未満でだけ出す短い表記（読み上げ名は常に元のラベル）。
 *  scroll: タブが多くて 1 行に収まらないとき（案件の 8 区画など）。ラベルを切らず・縮めず、横へ送る。
 *  選んだタブは見える位置へ寄せる。高さは 44px（指で送りながら押すので）。 */
export function SegmentedTabs<T extends string>({
  tabs,
  value,
  onChange,
  className = "",
  scroll = false,
  ariaLabel,
}: {
  tabs: ReadonlyArray<readonly [T, string, string?]>;
  value: T;
  onChange: (value: T) => void;
  className?: string;
  scroll?: boolean;
  ariaLabel?: string;
}) {
  const active = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    // 帯の中だけを横へ送る（scrollIntoView はページの縦の位置まで動かすことがある）
    const el = active.current, box = el?.parentElement;
    if (scroll && el && box) box.scrollLeft = el.offsetLeft - (box.clientWidth - el.offsetWidth) / 2;
  }, [scroll, value]);
  return (
    <div role={ariaLabel ? "group" : undefined} aria-label={ariaLabel}
      className={`flex gap-1 rounded-xl bg-zinc-100 p-1 dark:bg-zinc-800/80 ${scroll ? "overflow-x-auto overscroll-x-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" : ""} ${className}`}>
      {tabs.map(([id, label, short]) => (
        <button
          key={id}
          ref={value === id ? active : undefined}
          type="button"
          aria-label={short && !scroll ? label : undefined}
          aria-pressed={value === id}
          onClick={() => onChange(id)}
          className={`rounded-lg text-xs font-medium transition ${scroll ? "min-h-11 shrink-0 whitespace-nowrap px-3" : "min-h-9 min-w-0 flex-auto truncate px-1 min-[380px]:px-2"} ${
            value === id
              ? "bg-white text-zinc-900 shadow-sm dark:bg-zinc-950 dark:text-zinc-50"
              : "text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
          }`}
        >
          {short && !scroll ? <><span className="min-[380px]:hidden">{short}</span><span className="hidden min-[380px]:inline">{label}</span></> : label}
        </button>
      ))}
    </div>
  );
}

// ---- オーバーレイ共通（Esc / 背景クリックで閉じる + フォーカス移動）----
function Overlay({
  onClose,
  children,
  align,
}: {
  onClose: () => void;
  children: ReactNode;
  align: "bottom" | "right" | "center" | "preview";
}) {
  const ref = useRef<HTMLDivElement>(null);
  // onClose はインライン関数で渡されることが多く、依存に入れると親の再レンダー
  // （ポーリング等）のたびに effect が再実行され ref.current.focus() が入力欄の
  // フォーカスを奪う（iOS でキーボードが周期的に閉じるバグ）。マウント時のみ実行する。
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && closeRef.current();
    document.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    ref.current?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, []);
  const alignCls = {
    bottom: "items-end sm:items-center justify-center",
    right: "items-stretch justify-end",
    center: "items-center justify-center",
    preview: "items-end justify-center sm:items-stretch sm:justify-end",
  }[align];
  // 包み側に幅を与えないと、シートの幅が中身の量で決まって1枚ごとにばらつく。
  // モバイルは常に画面幅いっぱい、デスクトップだけ各シートの指定幅に任せる。
  const wrapCls = {
    bottom: "w-full sm:w-auto",
    right: "h-full",
    center: "w-full sm:w-auto",
    preview: "w-full sm:h-full sm:w-auto",
  }[align];
  return createPortal(
    <div
      className={`cd-overlay fixed inset-0 z-50 flex ${alignCls} bg-black/40 backdrop-blur-[2px]`}
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
      role="presentation"
    >
      <div ref={ref} tabIndex={-1} className={`outline-none max-h-full flex ${wrapCls}`}>
        {children}
      </div>
    </div>,
    document.body,
  );
}

/** モバイル: 下からのシート / デスクトップ: 中央モーダル */
export function BottomSheet({
  title,
  onClose,
  children,
  wide,
  stable,
  sideOnDesktop,
  headerActions,
  reader,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
  /** inspector等、内容によって位置・高さを変えたくない編集surface向け。 */
  stable?: boolean;
  /** preview等をmobile bottom sheet／desktop right panelにする。 */
  sideOnDesktop?: boolean;
  headerActions?: ReactNode;
  /** 読み物（資料の詳細）: 高さを画面いっぱい近くまで使い、PC では幅を 920px まで広げる。 */
  reader?: boolean;
}) {
  return (
    <Overlay onClose={onClose} align={sideOnDesktop ? "preview" : "bottom"}>
      <div
        role="dialog"
        aria-label={title}
        className={`flex w-full max-w-[100dvw] flex-col rounded-t-2xl bg-white shadow-xl dark:bg-zinc-900 sm:rounded-2xl ${
          reader ? "sm:w-[min(920px,94vw)]" : wide ? "sm:w-[640px]" : "sm:w-[480px]"
        } ${reader ? "h-[94dvh] sm:h-[92dvh]" : stable ? "h-[85dvh] sm:h-[min(760px,85dvh)]" : "max-h-[85dvh]"} ${
          sideOnDesktop ? "sm:h-dvh sm:max-h-dvh sm:w-[min(720px,60vw)] sm:rounded-none" : ""
        } safe-bottom`}
      >
        <div className="relative flex min-h-14 shrink-0 items-center gap-2 px-5 pt-3 pb-1 sm:pt-2">
          <div aria-hidden className="absolute left-1/2 top-1.5 h-1 w-9 -translate-x-1/2 rounded-full bg-zinc-300 dark:bg-zinc-700 sm:hidden" />
          <h2 className="min-w-0 flex-1 truncate text-base font-semibold leading-6">{title}</h2>
          {headerActions && <div className="flex shrink-0 items-center gap-1">{headerActions}</div>}
          <button
            onClick={onClose}
            aria-label="閉じる"
            className="-mr-2 grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg text-zinc-500 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-800"
          >
            <IconX />
          </button>
        </div>
        <div className="min-h-0 flex-1 touch-pan-y overflow-y-auto overscroll-contain px-5 pb-6 [-webkit-overflow-scrolling:touch] has-[.sheet-actions]:pb-0">{children}</div>
      </div>
    </Overlay>
  );
}

/** 呼び出したボタンの直下に開くポップオーバー。position: relative の親の中で使う。
 *  背景クリックとEscで閉じ、開く向き（左上/右上基点）だけを選べる。 */
export function Popover({
  open,
  label,
  onClose,
  children,
  align = "left",
}: {
  open: boolean;
  label: string;
  onClose: () => void;
  children: ReactNode;
  align?: "left" | "right";
}) {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && closeRef.current();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);
  if (!open) return null;
  return (
    <>
      <button type="button" aria-label="閉じる" onClick={onClose} className="fixed inset-0 z-40 cursor-default" />
      <div
        role="dialog"
        aria-label={label}
        className={`cd-pop absolute top-full z-50 mt-1 max-h-[70dvh] w-[min(22rem,calc(100vw-1rem))] overflow-y-auto overscroll-contain rounded-2xl border border-zinc-200 bg-white p-1.5 shadow-2xl dark:border-zinc-700 dark:bg-zinc-900 ${
          align === "right" ? "right-0 cd-pop-right" : "left-0"
        }`}
      >
        {children}
      </div>
    </>
  );
}

/** デスクトップ: 右ドロワー / モバイル: 全画面シート */
export function Drawer({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Overlay onClose={onClose} align="right">
      <div
        role="dialog"
        aria-label={title}
        className="flex h-full w-full max-w-[100dvw] flex-col bg-white shadow-xl dark:bg-zinc-900 sm:w-[520px]"
      >
        <div className="flex min-h-14 items-center justify-between gap-2 border-b border-zinc-200 px-5 py-1.5 dark:border-zinc-800 safe-top">
          <h2 className="min-w-0 flex-1 truncate text-base font-semibold leading-6">{title}</h2>
          <button
            onClick={onClose}
            aria-label="閉じる"
            className="-mr-2 grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg text-zinc-500 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-800"
          >
            <IconX />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4 safe-bottom">{children}</div>
      </div>
    </Overlay>
  );
}

/** 破壊的操作専用の確認ダイアログ */
export function ConfirmDialog({
  title,
  message,
  confirmLabel,
  cancelLabel = "キャンセル",
  danger = true,
  busy,
  disabled,
  onConfirm,
  onClose,
  children,
}: {
  title: string;
  message: string;
  confirmLabel: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  disabled?: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children?: ReactNode;
}) {
  return (
    <Overlay onClose={onClose} align="center">
      <div
        role="alertdialog"
        aria-label={title}
        className="mx-4 max-h-[calc(100dvh-2rem)] w-[min(420px,90vw)] overflow-y-auto rounded-2xl bg-white p-5 pb-[max(1.25rem,var(--cd-safe-area-bottom))] shadow-xl dark:bg-zinc-900"
      >
        <h2 className="text-base font-semibold leading-6">{title}</h2>
        <p className="mt-2 text-sm leading-relaxed text-zinc-600 dark:text-zinc-400">{message}</p>
        {children}
        <div className="mt-5 flex gap-2 sm:justify-end">
          <button
            onClick={onClose}
            className="min-h-11 flex-1 rounded-xl bg-zinc-100 px-4 text-sm font-medium text-zinc-700 hover:bg-zinc-200 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700 sm:flex-none"
          >
            {cancelLabel}
          </button>
          <button
            onClick={onConfirm}
            disabled={busy || disabled}
            className={`min-h-11 flex-1 rounded-xl px-4 text-sm font-medium text-white disabled:opacity-50 sm:flex-none ${
              danger ? "bg-red-600 hover:bg-red-700" : "bg-accent-600 hover:bg-accent-700"
            }`}
          >
            {busy ? "実行中..." : confirmLabel}
          </button>
        </div>
      </div>
    </Overlay>
  );
}

// ---- ドロップダウンメニュー ----
export interface MenuItem {
  label: string;
  danger?: boolean;
  onSelect: () => void;
  /** 直前に区切り線を引く（項目の意味の切れ目を示す）。 */
  separated?: boolean;
}

export function DropdownMenu({
  items,
  trigger,
  ariaLabel,
}: {
  items: MenuItem[];
  trigger: ReactNode;
  ariaLabel: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return (
    <div className="relative" ref={ref}>
      <button
        aria-label={ariaLabel}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((v) => !v);
        }}
        className="cd-icon-button relative grid h-10 w-10 shrink-0 place-items-center rounded-full text-lg text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
      >
        {trigger}
      </button>
      {open && (
        <div
          role="menu"
          className="cd-pop cd-pop-right absolute right-0 z-40 mt-1 w-48 overflow-hidden rounded-2xl border border-zinc-200 bg-white p-1 shadow-xl dark:border-zinc-700 dark:bg-zinc-800"
        >
          {items.map((item) => (
            <button
              key={item.label}
              role="menuitem"
              data-separated={item.separated ? "true" : undefined}
              onClick={(e) => {
                e.stopPropagation();
                setOpen(false);
                item.onSelect();
              }}
              className={`block min-h-11 w-full rounded-xl px-3 py-2.5 text-left text-sm hover:bg-zinc-100 data-[separated]:mt-1 data-[separated]:rounded-t-none data-[separated]:border-t data-[separated]:border-zinc-200 dark:hover:bg-zinc-700 dark:data-[separated]:border-zinc-700 ${
                item.danger ? "text-red-600 dark:text-red-400" : ""
              }`}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// ---- トースト ----
export function Toasts() {
  const toasts = useToasts((s) => s.toasts);
  const dismiss = useToasts((s) => s.dismiss);
  if (toasts.length === 0) return null;
  const colors = {
    success: "border-emerald-300 dark:border-emerald-800",
    error: "border-red-300 dark:border-red-800",
    info: "border-zinc-300 dark:border-zinc-700",
  };
  return createPortal(
    <div className="pointer-events-none fixed inset-x-0 bottom-20 z-[60] flex flex-col items-center gap-2 px-4 sm:bottom-6">
      {toasts.map((t) => t.action ? (
        <div key={t.id} role="status"
          className={`pointer-events-auto flex max-w-full items-center gap-1 rounded-xl border bg-white py-1 pl-4 pr-1 text-sm shadow-lg dark:bg-zinc-800 ${colors[t.kind]}`}>
          <span className="min-w-0 flex-1">{t.message}</span>
          <button type="button" onClick={() => { t.action!.onClick(); dismiss(t.id); }}
            className="min-h-10 shrink-0 rounded-lg px-3 font-semibold text-accent-700 hover:bg-accent-50 dark:text-accent-400 dark:hover:bg-accent-600/15">
            {t.action.label}
          </button>
        </div>
      ) : (
        <button
          key={t.id}
          onClick={() => dismiss(t.id)}
          className={`pointer-events-auto max-w-full rounded-xl border bg-white px-4 py-2.5 text-sm shadow-lg dark:bg-zinc-800 ${colors[t.kind]}`}
        >
          {t.message}
        </button>
      ))}
    </div>,
    document.body,
  );
}

// ---- 状態バッジ（色 + 文字を併用）----
const STATUS_STYLE: Record<AppStatus, { label: string; cls: string; dot: string }> = {
  RUNNING: { label: "実行中", cls: "text-emerald-700 dark:text-emerald-400", dot: "bg-emerald-500" },
  STOPPED: { label: "停止", cls: "text-zinc-500 dark:text-zinc-400", dot: "bg-zinc-400" },
  STARTING: { label: "起動中", cls: "text-accent-700 dark:text-accent-400", dot: "bg-accent-500 animate-pulse" },
  STOPPING: { label: "停止中", cls: "text-zinc-600 dark:text-zinc-400", dot: "bg-zinc-500 animate-pulse" },
  RESTARTING: { label: "再起動中", cls: "text-accent-700 dark:text-accent-400", dot: "bg-accent-500 animate-pulse" },
  FAILED: { label: "失敗", cls: "text-red-700 dark:text-red-400", dot: "bg-red-500" },
  DEGRADED: { label: "劣化", cls: "text-amber-700 dark:text-amber-400", dot: "bg-amber-500" },
  UNKNOWN: { label: "不明", cls: "text-zinc-400", dot: "bg-zinc-300 dark:bg-zinc-600" },
  URL: { label: "リンク", cls: "text-sky-700 dark:text-sky-400", dot: "bg-sky-500" },
};

export function StatusBadge({ status }: { status: AppStatus }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.UNKNOWN;
  return (
    <span className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs font-medium ${s.cls}`}>
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${s.dot}`} aria-hidden />
      {s.label}
    </span>
  );
}

// ---- スパークライン（軽量インライン SVG）----
export function Sparkline({
  values,
  max = 100,
  className = "",
  fill = false,
  /** 高さのクラス。画面が狭いときに詰められるよう外から差し替える。 */
  heightClass = "h-7",
}: {
  values: (number | null)[];
  max?: number;
  className?: string;
  /** 折れ線の下を currentColor の淡い面で塗る（統合メトリクスカード用） */
  fill?: boolean;
  /** 高さのクラス。画面が狭いときに詰められるよう外から差し替える。 */
  heightClass?: string;
}) {
  const w = 100;
  const h = 28;
  const pts = values
    .map((v, i) => {
      if (v == null) return null;
      const x = (i / Math.max(1, values.length - 1)) * w;
      const y = h - (Math.min(v, max) / max) * h;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .filter(Boolean)
    .join(" ");
  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      preserveAspectRatio="none"
      className={`block w-full ${heightClass} ${className}`}
      aria-hidden
    >
      {pts && fill && (
        <polygon points={`0,${h} ${pts} ${w},${h}`} fill="currentColor" opacity="0.1" />
      )}
      {pts && (
        <polyline
          points={pts}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          vectorEffect="non-scaling-stroke"
        />
      )}
    </svg>
  );
}

// ---- スケルトン ----
export function Skeleton({ className = "" }: { className?: string }) {
  return (
    <div className={`animate-pulse rounded-lg bg-zinc-200 dark:bg-zinc-800 ${className}`} />
  );
}
