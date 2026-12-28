/** Settings・Models の設定で共通に使う部品（2026-11-29 利用者「見やすい UI/UX と使いやすさを追求して、大きく改修して」）。
 *
 * どの設定も同じ形にそろえる: 1 つの話題 = 1 枚のカード（題名＋ 1 行の説明）、その中は「左に名前と説明・右に操作」の行。
 * オン／オフはスイッチ（中身はチェックボックスのまま。読み上げ・キーボード・E2E の扱いは変わらない）、
 * 3 つほどの選択肢は横に並ぶ札、数の多い選択肢はセレクト。タップできる高さは 44px 以上。 */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

export const settingsCardClass = "rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5 st-card";
export const settingsHintClass = "text-xs leading-relaxed text-zinc-500 dark:text-zinc-400";
export const settingsSelectClass = "min-h-11 max-w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900 st-select";
export const settingsInputClass = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-base sm:text-sm dark:border-zinc-700 dark:bg-zinc-900 st-input";

/** 1 つの話題のカード。題名は h3（カテゴリの題名が h2）。 */
export function SettingsCard({ title, description, action, children, testId, id, badge }: {
  title: ReactNode; description?: ReactNode; action?: ReactNode; children?: ReactNode; testId?: string; id?: string;
  /** 題名の横の小さな札（「エキスパート」など）。 */
  badge?: ReactNode;
}) {
  return (
    <section className={settingsCardClass} data-testid={testId} aria-labelledby={id}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 id={id} className="flex flex-wrap items-center gap-x-2 text-sm font-semibold">{title}{badge}</h3>
          {description && <p className={`mt-1 ${settingsHintClass}`}>{description}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      {children && <div className="mt-3">{children}</div>}
    </section>
  );
}

/** エキスパートのときだけ出る枠に付ける札。 */
export function ExpertBadge() {
  return <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-normal text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">エキスパート</span>;
}

/** 行の集まり（行の間に細い線）。 */
export function SettingRows({ children }: { children: ReactNode }) {
  return <div className="divide-y divide-zinc-100 dark:divide-zinc-800">{children}</div>;
}

/** 左に名前と説明、右に操作。操作が広いときは下へ折り返す（320px でもはみ出さない）。 */
export function SettingRow({ label, hint, children, htmlFor }: { label: ReactNode; hint?: ReactNode; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="st-row flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1 basis-40">
        {htmlFor ? <label htmlFor={htmlFor} className="block text-sm">{label}</label> : <p className="text-sm">{label}</p>}
        {hint && <p className={`mt-0.5 ${settingsHintClass}`}>{hint}</p>}
      </div>
      <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

export const switchClass = "st-switch relative h-6 w-11 shrink-0 cursor-pointer appearance-none rounded-full bg-zinc-300 transition-colors "
  + "before:absolute before:left-0.5 before:top-0.5 before:h-5 before:w-5 before:rounded-full before:bg-white before:shadow before:transition-transform before:content-[''] "
  + "checked:bg-accent-600 checked:before:translate-x-5 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-zinc-700 dark:checked:bg-accent-600 "
  + "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500";

/** スイッチの見た目のチェックボックス（role は checkbox のまま）。 */
export function SwitchInput({ checked, onChange, disabled, ariaLabel, id, ...rest }: {
  checked: boolean; onChange: (value: boolean) => void; disabled?: boolean; ariaLabel?: string; id?: string;
  [dataAttr: `data-${string}`]: string | boolean | undefined;
}) {
  return <input id={id} type="checkbox" checked={checked} disabled={disabled} aria-label={ariaLabel}
    onChange={(e) => onChange(e.target.checked)} className={switchClass} {...rest} />;
}

/** オン／オフの行。行のどこを押しても切り替わる。 */
export function SwitchRow({ label, hint, checked, onChange, disabled, ariaLabel, ...rest }: {
  label: ReactNode; hint?: ReactNode; checked: boolean; onChange: (value: boolean) => void; disabled?: boolean; ariaLabel?: string;
  [dataAttr: `data-${string}`]: string | boolean | undefined;
}) {
  return (
    <label className={`flex min-h-11 items-center justify-between gap-4 py-3 first:pt-0 last:pb-0 ${disabled ? "" : "cursor-pointer"}`}>
      <span className="min-w-0">
        <span className="block text-sm">{label}</span>
        {hint && <span className={`mt-0.5 block ${settingsHintClass}`}>{hint}</span>}
      </span>
      <SwitchInput checked={checked} onChange={onChange} disabled={disabled} ariaLabel={ariaLabel} {...rest} />
    </label>
  );
}

/** 少ない選択肢を横に並べる（選んでいるものは aria-pressed）。選択肢の 3 つ目は選べない理由（理由は、呼び出し側が近くにも文で出す）。 */
export function ChoiceButtons<T extends string>({ options, value, onChange, ariaLabel, disabled }: {
  options: ReadonlyArray<readonly [T, string, string?]>; value: T; onChange: (value: T) => void; ariaLabel: string; disabled?: boolean;
}) {
  return (
    <div role="group" aria-label={ariaLabel} className="st-choice flex max-w-full flex-wrap gap-1 rounded-xl bg-zinc-100 p-1 dark:bg-zinc-800">
      {options.map(([id, label, refused]) => (
        <button key={id} type="button" onClick={() => onChange(id)} aria-pressed={value === id} disabled={disabled || refused !== undefined} title={refused}
          className={`min-h-11 max-w-full flex-auto break-words rounded-lg px-3 text-sm font-medium transition-colors ${refused !== undefined ? "cursor-not-allowed opacity-45" : ""} ${value === id
            ? "bg-white text-zinc-900 shadow-sm dark:bg-zinc-950 dark:text-zinc-50"
            : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-300 dark:hover:text-zinc-50"}`}>
          {label}
        </button>
      ))}
    </div>
  );
}

/** 折りたたみの見出し。閉じていても、今の値（value）が読める。 */
export function FoldButton({ open, onToggle, label, value }: { open: boolean; onToggle: () => void; label: string; value: string }) {
  return (
    <button type="button" aria-expanded={open} onClick={onToggle} className="flex min-h-11 max-w-full items-center gap-1.5 text-left text-xs font-medium text-accent-700 dark:text-accent-300">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden className={`shrink-0 transition-transform ${open ? "rotate-90" : ""}`}><path d="m9 6 6 6-6 6" /></svg>
      <span className="min-w-0">{label}<span className="font-normal text-zinc-500 dark:text-zinc-400">: {value}</span></span>
    </button>
  );
}
export const foldBodyClass = "mt-1 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-950/60";

/** ほかの画面・カテゴリにある設定への案内（同じことを 2 か所で設定させないため、片方はここで案内だけにする）。 */
export function RelatedLinks({ title = "関連する設定", items }: { title?: string; items: { label: string; where: string; to: string }[] }) {
  if (items.length === 0) return null;
  return (
    <nav aria-label={title} className="st-related rounded-2xl border border-dashed border-zinc-300 p-3 dark:border-zinc-700" data-related-settings>
      <p className="px-1 text-xs font-medium text-zinc-500 dark:text-zinc-400">{title}</p>
      <ul className="mt-1">
        {items.map((item) => (
          <li key={item.label}>
            <Link to={item.to} data-related-link
              className="flex min-h-11 items-center gap-2 rounded-lg px-1 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800/70">
              <span className="min-w-0 flex-1">{item.label}</span>
              <span className="shrink-0 text-xs text-zinc-500 dark:text-zinc-400">{item.where}</span>
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 text-zinc-400" aria-hidden><path d="m9 6 6 6-6 6" /></svg>
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** 要対応の印（常に出す。エキスパートの切でも隠さない）。 */
export function AttentionMark({ label = "要対応" }: { label?: string }) {
  return <span data-attention className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
    <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-amber-500" />{label}</span>;
}

/** 「いまの値」と「変える場所」を 1 行で見せる案内の行。値を変える画面が別にある設定に使う
 *  （同じ値を 2 か所で編集させない。ここは見るだけで、押すと変える場所が開く）。 */
export function GuideRow({ label, hint, value, where, to, attention, testId }: {
  label: ReactNode; hint?: ReactNode; value?: ReactNode; where: string; to: string; attention?: string; testId?: string;
}) {
  return (
    <Link to={to} data-guide-row data-testid={testId}
      className="-mx-2 flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 rounded-lg px-2 py-2.5 hover:bg-zinc-100 dark:hover:bg-zinc-800/70">
      <span className="min-w-0 flex-1 basis-48">
        <span className="flex flex-wrap items-center gap-x-2 text-sm">{label}{attention && <AttentionMark label={attention} />}</span>
        {hint && <span className={`mt-0.5 block ${settingsHintClass}`}>{hint}</span>}
      </span>
      <span className="flex min-w-0 max-w-full items-center gap-2 text-xs text-zinc-500 dark:text-zinc-400">
        {value != null && <span className="min-w-0 break-words font-medium text-zinc-700 dark:text-zinc-200" data-guide-value>{value}</span>}
        <span className="shrink-0 whitespace-nowrap">{where}</span>
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 text-zinc-400" aria-hidden><path d="m9 6 6 6-6 6" /></svg>
      </span>
    </Link>
  );
}
