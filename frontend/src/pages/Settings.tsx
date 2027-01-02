import { Fragment, lazy, Suspense, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { clearDebugFlags, liveOff, marqueeCss, marqueeDebug } from "../lib/debugFlags";
import { setMotionChoice, useMotionSetting, type MotionChoice } from "../lib/motion";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import type { ReactNode, RefObject, SVGProps } from "react";
import { api } from "../api/client";
import { useIsMac } from "../api/hooks";
import { writeClipboard } from "../lib/clipboard";
import { HISTORY_MAX, HISTORY_MIN, HISTORY_RANGES, readHistoryMinutes, writeHistoryMinutes } from "../lib/homeHistory";
import { ACCENTS, useAuth, useTheme, useToasts, type Theme } from "../stores";
import { useUxPrefs } from "../stores/uxPrefs";
import { BottomSheet, ConfirmDialog, Skeleton } from "../components/ui";
import { RESIDENT_PENDING_LINE, RESIDENT_START_LABEL, RESIDENT_STOP_LABEL, RESIDENT_UNVERIFIED_LINE, STILL_ENABLED, residentAlert, residentAlertLine, residentStopConfirm, useResidentAddons, type ResidentService } from "../features/addons/resident";
import { AlertsSettings } from "../features/alerts/AlertsSettings";
import { TotpSettings } from "../features/auth/TotpSettings";
import { PasskeySettings } from "../features/auth/PasskeySettings";
import { PasswordSettings } from "../features/auth/PasswordSettings";
import { PageHeader } from "../components/PageHeader";
import { MobileNavigationSettings } from "../features/settings/MobileNavigationSettings";
import { NavigationVisibilitySettings } from "../features/settings/NavigationVisibilitySettings";
import { NewsSettings } from "../features/news/NewsSettings";
import { ImagegenTierList } from "../features/news/ImagegenTiers";
import type { ImagegenTier } from "../api/news";
import { FanControlSettings } from "../features/settings/FanControlSettings";
import { CpuFanSettings } from "../features/settings/CpuFanSettings";
import { GpuSettings } from "../features/settings/GpuSettings";
import { RecommendedSkills } from "../features/settings/RecommendedSkills";
import { FeatureAutoUpdate } from "../features/settings/FeatureAutoUpdate";
import { ExternalBackup } from "../features/settings/ExternalBackup";
import { AppAutoUpdateSummary, versionName, type ControlDeckUpdateStatus } from "../features/settings/AppAutoUpdate";
import { ExperienceSettings } from "../features/settings/ExperienceSettings";
import { UpdateHistoryList } from "../features/settings/UpdateHistory";
import { OPENCODE_SETUP_KEYS, setupPending, useOpenCodeWorkflow } from "../features/opencode/FeatureSetup";
import { addonLabel, CAPABILITY_NOTES, delegationKey, useInstalledAddons, type AddonActivity, type InstalledAddon } from "../api/addons";
import { AddonStatusChip, addonStateMessage } from "../features/addons/AddonStatus";
import { BorrowedMachine, StopBorrowing } from "../features/addons/BorrowedAddons";
import { IconBell, IconChat, IconChevronRight, IconChip, IconKey, IconNews, IconPalette, IconPlugin, IconPower, IconSearch, IconShieldCheck, IconSparkle, IconUser, IconUsers, IconX, IconFan, IconUpdate, IconWatch } from "../components/icons";
import { KeysSettings, ResearchLimitsCard } from "../features/settings/KeysSettings";
import { WebReadingSettings } from "../features/settings/WebReadingSettings";
import { MemorySettings } from "../features/settings/MemorySettings";
import { CompanionSettings } from "../features/settings/CompanionSettings";
import { DevWorkspaceSettings } from "../features/settings/DevWorkspaceSettings";
import { DisplaySettings } from "../features/settings/DisplaySettings";
import { ServerModeSettings } from "../features/settings/ServerModeSettings";
import { RemoteDesktopSettings } from "../features/settings/RemoteDesktopSettings";
import { RustxngSettings, type RustxngState } from "../features/settings/RustxngSettings";
import { AssistantPolicySettings } from "../features/settings/AssistantPolicySettings";
import { ExpertHint, ExpertSwitch, setExpert, useExpert } from "../components/ExpertSwitch";
import { MachinesCard } from "../features/settings/UsagePlacementSettings";
import { WorkPlacementSettings } from "../features/settings/WorkPlacementSettings";
import { UsageRows } from "../features/settings/UsageRows";
import { AiTasksSettings } from "../features/settings/AiTasksSettings";
import { AddonLendingSettings, LendRequests } from "../features/settings/AddonLendingSettings";
import { StandbyRequests, StandbySettings } from "../features/standby/StandbySettings";
import { InferenceNodesSettings } from "../features/settings/InferenceNodesSettings";
import { KnownHostsSettings } from "../features/settings/KnownHostsSettings";
import { LinkOffer } from "../features/settings/LinkOffer";
import { ModelShareSettings } from "../features/settings/ModelShareSettings";
import { RunpodSettingsCard } from "../features/settings/RunpodSettings";
import { RunpodManualCard, RunpodSummaryCard } from "../features/settings/RunpodLifecycle";
import { GuardSettings, useSettingsAttention } from "../features/settings/GuardSettings";
import { PrefsSettings } from "../features/placement/PrefsSettings";
import {
  DETAIL_LABEL, MOVED_FACES, SETTINGS_CATEGORIES, SETTINGS_GROUPS, categoryMatch, facesOf, placeLabel, resolvePlace, searchSettings,
  type FaceId, type IconName, type SearchHit, type SettingsCategory, type SettingsFace,
} from "../features/settings/registry";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { FaceToc } from "../features/settings/FaceToc";
import "../features/settings/settings.css";
import { AttentionMark, ChoiceButtons, ExpertBadge, RelatedLinks, SettingRow, SettingRows, SettingsCard, SwitchRow, settingsCardClass, settingsSelectClass } from "../features/settings/primitives";

const AccessManagement = lazy(() => import("../features/auth/AccessManagement"));
// 重い部品は、その面を開いたときだけ読む（Models・Knowledge・Nexarch の画面と同じ部品）。
const ThisPcModels = lazy(() => import("../features/settings/ThisPcModels"));
const LibrarySettings = lazy(() => import("../features/settings/LibrarySettings"));
const ScheduleSettings = lazy(() => import("../features/settings/ScheduleSettings").then((m) => ({ default: m.ScheduleSettings })));
const NexarchDefaultsPanel = lazy(() => import("../features/commander/NexarchDefaultsPanel"));
const CloudProviders = lazy(() => import("../features/models/FrontierModelsPanel").then((m) => ({ default: m.FrontierModelsGroup })));
const AiMapSettings = lazy(() => import("../features/settings/AiMapSettings"));
const SettingsOverview = lazy(() => import("../features/settings/SettingsOverview"));
const Lazy = ({ children }: { children: ReactNode }) => <Suspense fallback={<Skeleton className="h-40 rounded-2xl" />}>{children}</Suspense>;

interface SessionInfo {
  id: number;
  ip_address: string;
  user_agent: string;
  created_at: string;
  last_seen_at: string;
  current: boolean;
}

interface AuditEntry {
  id: number;
  timestamp: string;
  username: string;
  action: string;
  resource_type: string;
  resource_id: string;
  result: string;
  ip_address: string;
}

export default function SettingsPage() {
  const user = useAuth((s) => s.user);

  if (user?.totp_required && !user.totp_enabled) {
    return (
      <div className="mx-auto max-w-3xl space-y-6 p-4 md:p-6">
        <PageHeader title="Settings" />
        <section className="rounded-2xl border border-amber-200 bg-amber-50/70 p-4 dark:border-amber-900 dark:bg-amber-950/20 md:p-5">
          <h2 className="text-sm font-semibold text-amber-900 dark:text-amber-200">二要素認証の設定が必要です</h2>
          <p className="mt-1 text-xs leading-relaxed text-amber-800/80 dark:text-amber-300/80">
            管理者がTOTPを必須にしています。設定が完了するまで、ほかの機能とWebSocket接続は利用できません。
          </p>
          <div className="mt-4 border-t border-amber-200 pt-4 dark:border-amber-900">
            <TotpSettings />
          </div>
        </section>
      </div>
    );
  }

  return <SettingsLayout />;
}

const ICONS: Record<IconName, (p: SVGProps<SVGSVGElement>) => ReactNode> = {
  switches: IconPower, user: IconUser, palette: IconPalette, news: IconNews, sparkle: IconSparkle, chip: IconChip, key: IconKey, chat: IconChat,
  shield: IconShieldCheck, bell: IconBell, fan: IconFan, plugin: IconPlugin, users: IconUsers, update: IconUpdate, watch: IconWatch,
  dial: (p) => <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden {...p}><circle cx="12" cy="12" r="8.5" /><path d="m12 12 3.5-3.5M12 6v.5M6 12h.5M17.5 12h.5" /></svg>,
};

/** 検索の結果から開いたとき、その枠まで送って縁を少し光らせる（どこを見ればよいかが分かるように）。 */
function useFocusAnchor(anchor: string | undefined, key: string) {
  useEffect(() => {
    if (!anchor) return;
    let tries = 0;
    let done: number | undefined;
    const timer = window.setInterval(() => {
      const target = document.querySelector<HTMLElement>(anchor);
      tries += 1;
      if (!target && tries < 30) return;
      window.clearInterval(timer);
      if (!target) return;
      const box = target.closest<HTMLElement>("section") ?? target;
      box.scrollIntoView({ block: "start", behavior: "auto" });
      box.setAttribute("data-settings-focus", "");
      box.classList.add("ring-2", "ring-accent-500/60");
      done = window.setTimeout(() => { box.classList.remove("ring-2", "ring-accent-500/60"); box.removeAttribute("data-settings-focus"); }, 2200);
    }, 100);
    return () => { window.clearInterval(timer); if (done) window.clearTimeout(done); };
  }, [anchor, key]);
}

/** 設定の枠: 左にカテゴリの一覧（携帯は横に流れる札）、右に選んだカテゴリの面と中身。
 * カテゴリと面は URL（/settings/<面の id>）を持ち、他の画面から直接リンクできる。
 * 地図（まとまり・カテゴリ・面・前の URL・検索の目録）は features/settings/registry.ts。設計は docs/design-settings-ux.md。 */
function SettingsLayout() {
  const can = useAuth((s) => s.can);
  const { section } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const mac = useIsMac();
  const shownFaces = (def: SettingsCategory) => facesOf(def, can, mac);
  const visible = SETTINGS_CATEGORIES.filter((def) => def.allowed(can) && (!def.faces || shownFaces(def).length > 0));
  // 旧リンク（/settings?extension=...）は拡張機能のカテゴリへ。まとめた・移したカテゴリの旧 URL は、移した先へ。
  // 2026-12-20: 拡張機能・スキルは「機能と拡張」の中の面になった。前の ?tab=… もその面を開く。
  const oldTab = section === "features" ? searchParams.get("tab") : null;
  const raw = searchParams.get("extension") ? "extensions" : oldTab === "skills" || oldTab === "extensions" ? oldTab : section;
  const place = resolvePlace(raw, can) ?? (visible[0] ? { category: visible[0], face: facesOf(visible[0], can)[0] ?? null } : null);
  const shown = place?.category;
  const face = place?.face ?? null;
  const faces = shown ? shownFaces(shown) : [];
  const faceId: FaceId | undefined = face?.id ?? shown?.id;
  // 「くわしく」のあるカテゴリ（まかせ方）: ふだんは札を出さず、最初の面の下の一覧から開く。くわしくの面にいる間だけ、くわしくの面どうしの札を出す
  const tabFaces = faces.some((f) => f.detail) ? (face?.detail ? faces.filter((f) => f.detail) : []) : faces;
  const hits = searchSettings(query, can, mac);
  const results = visible.map((def) => ({ def, ...categoryMatch(def, query, hits) })).filter((r) => r.hit);
  const searching = query.trim() !== "";
  // PC（1100px〜）: 分類を選んでいないときは「今の様子」の盤が入口。分類を開くと 左＝分類・中＝設定・右＝この面の目次。
  // 携帯と 768〜1099px は前のまま（入口は最初の分類）。
  const pc = useMediaQuery("(min-width: 1100px)");
  const overview = pc && !raw && !searching;
  const bodyRef = useRef<HTMLDivElement>(null);
  const guardAttention = useSettingsAttention(can);
  const featureAttention = useFeatureAttention(can("settings.manage"));
  const attention = featureAttention.length > 0 ? { ...guardAttention, features: featureAttention } : guardAttention;
  const attentionFor = (def: SettingsCategory) => [def.id, ...(def.faces ?? []).map((f) => f.id)].flatMap((id) => attention[id] ?? []);
  const anchor = (location.state as { anchor?: string } | null)?.anchor;
  useFocusAnchor(searching ? undefined : anchor, location.key);
  const openHit = (hit: SearchHit) => {
    if (hit.item.expert) setExpert(true);
    setQuery("");
    navigate(hit.to, { state: hit.item.anchor ? { anchor: hit.item.anchor } : null });
  };
  // 「/」で検索欄へ（入力中は除く）。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)))) return;
      e.preventDefault();
      searchRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  // 携帯の札の並びは横に長い。開いているカテゴリの札が画面の外にあるときは、札の列だけを横へ送って見せる
  // （ページは動かさない）。直接リンクで後ろの方のカテゴリを開いても、どこにいるかが分かる。
  const listRef = useRef<HTMLUListElement>(null);
  useShowCurrent(listRef, shown?.id);
  // 名前・場所が変わった面へ来たときの 1 行（前の名前で探している人に、ここで合っていると伝える）。
  const moved = faceId ? MOVED_FACES[faceId] : undefined;
  const cameByOldUrl = !!raw && !!moved && raw !== faceId && moved.wasPath.includes(raw);

  return (
    <div className="st mx-auto max-w-5xl p-4 md:p-6" data-testid="settings-page" data-layout={pc ? "pc" : "column"} data-face={searching ? "search" : overview ? "overview" : faceId}>
      <div className="st-grid md:grid md:grid-cols-[15rem_minmax(0,1fr)] md:gap-6">
        {/* 携帯でもカテゴリの一覧だけの画面は挟まない（☰ → Settings → 一覧 → 中身、と
            入れ子が深くなる）。横に流れる札で切り替え、中身はすぐ下に出す。PC は左の一覧。 */}
        <nav aria-label="設定のカテゴリ" className="mb-4 min-w-0 md:mb-0">
          <PageHeader title="Settings" />
          <div className="relative mb-3">
            <label>
              <span className="sr-only">設定を検索</span>
              <IconSearch className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-zinc-400" />
              <input ref={searchRef} type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="設定を検索（例: 上限）"
                onKeyDown={(e) => {
                  if (e.key === "Escape") setQuery("");
                  if (e.key !== "Enter") return;
                  if (hits[0]) openHit(hits[0]);
                  else if (results[0]) { setQuery(""); navigate(`/settings/${shownFaces(results[0].def)[0]?.id ?? results[0].def.id}`); }
                }}
                className="min-h-11 w-full rounded-xl border border-zinc-200 bg-white pl-9 pr-10 text-sm dark:border-zinc-700 dark:bg-zinc-900 [&::-webkit-search-cancel-button]:hidden" />
            </label>
            {searching && (
              <button type="button" aria-label="検索を消す" onClick={() => { setQuery(""); searchRef.current?.focus(); }}
                className="absolute right-0 top-0 grid h-11 w-11 place-items-center text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-200"><IconX /></button>
            )}
          </div>
          <ul ref={listRef} data-settings-categories className="-mx-4 flex gap-1.5 overflow-x-auto overscroll-x-contain px-4 pb-1 [scrollbar-width:none] md:sticky md:top-4 md:mx-0 md:block md:space-y-0.5 md:overflow-visible md:px-0 md:pb-0">
            {pc && !searching && (
              <li className="shrink-0">
                <Link to="/settings" aria-current={overview ? "page" : undefined} data-testid="settings-overview-link"
                  className={`st-home flex min-h-11 items-center gap-3 rounded-xl px-3 py-1.5 text-sm ${overview ? "bg-accent-50 text-accent-700 dark:bg-accent-600/15 dark:text-accent-300" : "hover:bg-zinc-100 dark:hover:bg-zinc-800/70"}`}>
                  <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-lg text-base ${overview ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}><IconSparkle /></span>
                  <span className="min-w-0 flex-1 whitespace-nowrap font-medium">今の様子</span>
                  {Object.values(attention).some((a) => (a?.length ?? 0) > 0) && <span data-attention-dot className="h-2 w-2 shrink-0 rounded-full bg-amber-500"><span className="sr-only">要対応</span></span>}
                </Link>
              </li>
            )}
            {results.map(({ def, word }, index) => {
              const Icon = ICONS[def.icon];
              const active = def.id === shown?.id && !searching && !overview;
              const group = SETTINGS_GROUPS.find((g) => g.id === def.group)!;
              const firstOfGroup = index === 0 || results[index - 1].def.group !== def.group;
              const marks = attentionFor(def);
              return <Fragment key={def.id}>
                {/* まとまりの名前。PC は小さな見出し、携帯は札の間の細い区切り（名前は読み上げにだけ渡す）。 */}
                {firstOfGroup && (
                  <li role="presentation" data-settings-group={group.id}
                    className={`shrink-0 ${index === 0 ? (pc && !searching ? "hidden md:mt-4 md:block" : "hidden md:block") : "my-2 w-px self-stretch bg-zinc-200 dark:bg-zinc-700 md:my-0 md:mt-4 md:w-auto md:bg-transparent md:dark:bg-transparent"}`}>
                    <span className="sr-only md:not-sr-only md:block md:px-3 md:pb-1 md:text-xs md:font-medium md:text-zinc-500 md:dark:text-zinc-400">{group.label}</span>
                  </li>
                )}
                <li className="shrink-0">
                  <Link to={`/settings/${shownFaces(def)[0]?.id ?? def.id}`} onClick={() => setQuery("")} aria-current={active ? "page" : undefined} title={def.summary}
                    className={`flex min-h-11 items-center gap-2 rounded-full border px-3.5 text-sm transition-colors md:gap-3 md:rounded-xl md:border-0 md:px-3 md:py-1.5 ${active
                      ? "border-accent-500/50 bg-accent-50 text-accent-700 dark:border-accent-500/40 dark:bg-accent-600/15 dark:text-accent-300"
                      : "border-zinc-200 bg-white hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:bg-zinc-800/70 md:bg-transparent md:dark:bg-transparent"}`}>
                    <span className={`hidden h-7 w-7 shrink-0 place-items-center rounded-lg text-base md:grid ${active
                      ? "bg-accent-600 text-white" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}><Icon /></span>
                    <span className="min-w-0 flex-1">
                      <span className="block whitespace-nowrap font-medium">{def.label}</span>
                      {word && <span className="hidden truncate text-xs text-zinc-500 md:block">一致: {word}</span>}
                    </span>
                    {marks.length > 0 && <span data-attention-dot title={marks.join("／")} className="h-2 w-2 shrink-0 rounded-full bg-amber-500"><span className="sr-only">要対応</span></span>}
                  </Link>
                </li>
              </Fragment>;
            })}
            {results.length === 0 && <li className="px-3 py-3 text-sm text-zinc-500">{hits.length > 0 ? "ほかの画面にある設定が見つかりました" : "一致する設定はありません"}</li>}
          </ul>
        </nav>
        <main className="st-main min-w-0">
          {searching ? <SearchResults query={query} hits={hits} onOpen={openHit} /> : overview ? (
            <Lazy><SettingsOverview attention={attention} /></Lazy>
          ) : shown && <>
            <header className="mb-4 md:pt-1">
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  {shown.group === "ai" && <p className="text-xs text-zinc-500 dark:text-zinc-400" data-settings-breadcrumb>{SETTINGS_GROUPS.find((g) => g.id === shown.group)!.label}{face?.detail && <span className="md:hidden"> › {DETAIL_LABEL}</span>}</p>}
                  <h2 className="min-w-0 text-lg font-semibold tracking-tight md:text-xl">{shown.label}</h2>
                </div>
                {/* 細かい設定・履歴・数値はこの切り替えの中（利用者ごとに覚える。Models・Nexarch と同じ値）。 */}
                {faceId !== "prefs" && <ExpertSwitch />}
              </div>
              {faceId !== "prefs" && !face?.detail && <p className="text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">{shown.summary}</p>}
            </header>
            <div className="st-body space-y-6" ref={bodyRef}>
              {face?.detail && (
                <p className="-mb-3 hidden flex-wrap items-center gap-x-2 text-xs text-zinc-500 dark:text-zinc-400 md:flex" data-settings-detail>{/* 携帯は、上の分類の札「まかせ方」で戻る（縦を使わない） */}
                  <Link to={`/settings/${faces[0].id}`} className="-ml-1 inline-flex min-h-11 items-center gap-1 rounded-lg px-1 font-medium text-accent-700 hover:underline dark:text-accent-300">
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden><path d="m15 6-6 6 6 6" /></svg>{faces[0].label}
                  </Link>
                  <span>{DETAIL_LABEL}: 前からある細かい設定です。ふだんは開かなくて大丈夫です。</span>
                </p>
              )}
              {tabFaces.length > 1 && <FaceTabs category={shown} faces={tabFaces} active={faceId!} attention={attention} pc={pc} />}
              {tabFaces.length > 1 && face && (face.summary || (moved && !moved.quiet)) && (
                <p className={`text-xs leading-relaxed text-zinc-500 dark:text-zinc-400 ${face.detail && !(moved && !moved.quiet) ? "hidden md:block" : ""}`} data-face-summary>{/* くわしくの面の説明は、まかせ方の一覧にある。携帯では繰り返さない */}
                  {face.summary}{moved && !moved.quiet && <span data-face-was>（前の名前: {moved.was}）</span>}
                </p>
              )}
              {cameByOldUrl && moved && (
                <p role="status" data-settings-moved className="rounded-xl border border-dashed border-accent-500/50 bg-accent-50/60 px-3 py-2 text-xs leading-relaxed text-accent-800 dark:bg-accent-600/10 dark:text-accent-200">
                  「{moved.was}」は「{placeLabel(shown, face)}」へ移りました。{raw === "memory" || raw === "assistant" ? "Deep Research の上限は「調査」、開発の設定は「開発」にあります。" : ""}
                </p>
              )}
              <SettingsFaceBody id={faceId!} from={raw ?? ""} />
            </div>
          </>}
        </main>
        {pc && !searching && !overview && shown && faceId !== "ai-map" && faceId !== "prefs" && <FaceToc root={bodyRef} face={faceId!} />}
      </div>
    </div>
  );
}

/** カテゴリの中の面の切り替え。面は URL に持つ（前のカテゴリの URL がそのまま面の URL になっている）。 */
function FaceTabs({ category, faces, active, attention, pc }: {
  category: SettingsCategory; faces: SettingsFace[]; active: FaceId; attention: Partial<Record<FaceId, string[]>>; pc: boolean;
}) {
  const ref = useRef<HTMLElement>(null);
  useShowCurrent(ref, active);
  return (
    <nav ref={ref} aria-label={category.label} data-settings-faces
      className={`flex gap-1 overflow-x-auto overscroll-x-contain rounded-xl bg-zinc-100 p-1 [scrollbar-width:none] dark:bg-zinc-800 ${pc ? "st-faces lx-seg" : ""}`}>
      {faces.map((f) => (
        <Link key={f.id} to={`/settings/${f.id}`} aria-current={active === f.id ? "page" : undefined}
          className={`flex min-h-11 flex-1 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg px-3 text-sm font-medium ${active === f.id
            ? "bg-white shadow-sm dark:bg-zinc-900" : "text-zinc-500 hover:text-zinc-700 dark:text-zinc-400 dark:hover:text-zinc-200"}`}>
          {f.label}
          {(attention[f.id]?.length ?? 0) > 0 && <span data-attention-dot title={attention[f.id]!.join("／")} className="h-2 w-2 shrink-0 rounded-full bg-amber-500"><span className="sr-only">要対応</span></span>}
        </Link>
      ))}
    </nav>
  );
}

/** 検索の結果。項目の名前と置き場所を並べ、押すとその面（Settings の外ならその画面）を開く。 */
function SearchResults({ query, hits, onOpen }: { query: string; hits: SearchHit[]; onOpen: (hit: SearchHit) => void }) {
  return (
    <section aria-label="検索の結果" data-testid="settings-search-results">
      <header className="mb-3 md:pt-1">
        <h2 className="text-lg font-semibold tracking-tight md:text-xl">「{query.trim()}」の設定</h2>
        <p className="text-xs leading-relaxed text-zinc-500 dark:text-zinc-400" role="status">
          {hits.length > 0 ? `${hits.length} 件。前の名前でも探せます。Enter で最初の結果を開きます。` : "一致する項目はありません。別の言葉（例: 上限・鍵・モデル）で試してください。"}
        </p>
      </header>
      {hits.length > 0 && (
        <ul className={`${settingsCardClass} divide-y divide-zinc-100 !py-1 dark:divide-zinc-800`}>
          {hits.map((hit) => (
            <li key={`${hit.item.label}-${hit.to}`}>
              <button type="button" onClick={() => onOpen(hit)} data-search-hit
                className="-mx-2 flex min-h-12 w-[calc(100%+1rem)] flex-wrap items-center gap-x-3 gap-y-0.5 rounded-lg px-2 py-2 text-left hover:bg-zinc-100 dark:hover:bg-zinc-800/70">
                <span className="min-w-0 flex-1 basis-56">
                  <span className="flex flex-wrap items-center gap-x-2 text-sm font-medium">{hit.item.label}{hit.item.expert && <ExpertBadge />}</span>
                  {hit.matched && <span className="block text-xs text-zinc-500 dark:text-zinc-400">{hit.matched.startsWith("前の名前") ? hit.matched : `一致: ${hit.matched}`}</span>}
                </span>
                <span className="flex min-w-0 items-center gap-1 text-xs text-zinc-500 dark:text-zinc-400" data-search-where>
                  <span className="min-w-0 break-words">{hit.where}</span>
                  <IconChevronRight className="shrink-0 text-zinc-400" />
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** 横に長い札の列で、いまの札が外にあれば列だけを横へ送る。文字の形（フォント）が後から届くと幅が変わるので、届いたあとにもう一度確かめる。 */
function useShowCurrent(ref: RefObject<HTMLElement>, current: string | undefined) {
  useEffect(() => {
    let alive = true;
    const show = () => {
      const list = ref.current;
      const active = list?.querySelector<HTMLElement>("[aria-current='page']");
      if (!alive || !list || !active || list.scrollWidth <= list.clientWidth) return;
      const left = active.offsetLeft - list.offsetLeft;
      if (left < list.scrollLeft || left + active.offsetWidth > list.scrollLeft + list.clientWidth) list.scrollLeft = Math.max(0, left - 16);
    };
    show();
    void document.fonts?.ready.then(show);
    return () => { alive = false; };
  }, [ref, current]);
}

function SettingsFaceBody({ id, from }: { id: FaceId; from: string }) {
  const can = useAuth((s) => s.can);
  const expert = useExpert();
  const mac = useIsMac();
  switch (id) {
    case "account": return <><AccountSection /><SessionsSection /></>;
    case "companion": return <CompanionSettings />;
    case "appearance": return <AppearanceAndOperation focusOperation={from === "experience"} />;
    case "news": return <NewsSettings />;
    // 機能と拡張（2026-12-20 に面へ分けた: 導入する物／拡張機能／スキル）
    case "features": return <AddonsSection />;
    case "extensions": return <ExtensionsSection />;
    case "skills": return <RecommendedSkills />;

    // AI の使い方。各面の頭に、その作業の入・切と機械（「入り切り」と同じ行）
    case "prefs": return <PrefsSettings />;
    case "ai-map": return <Lazy><AiMapSettings /></Lazy>;
    case "aitasks": return <AiTasksSettings />;
    case "usage": return <>
      <UsageRows ids={["assistant"]} />
      <AssistantPolicySettings part="chat" />
      <div className="space-y-4" data-memory-section>
        <div>
          <h3 className="text-base font-semibold tracking-tight">AI の記憶</h3>
          <p className="mt-1 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">会話をまたいで覚えておくことの使い方と、覚えていることの一覧です。</p>
        </div>
        <MemorySettings />
      </div>
      <RelatedLinks items={[
        { label: "使うモデル・コンテキストの長さ・思考の深さ", where: "AI を動かす場所 › この機械", to: "/settings/models" },
        ...(can("settings.manage") ? [{ label: "クラウドの AI に送ってよいか", where: "守りと費用", to: "/settings/guard" }] : []),
      ]} />
    </>;
    case "research": return <>
      <UsageRows ids={["research"]} />
      <AssistantPolicySettings part="research" />
      {can("settings.manage") && <ResearchLimitsCard />}
      <WebReadingSettings />
      <RelatedLinks items={[
        ...(can("settings.manage") ? [{ label: "調査で使うサイトの鍵（Reddit・フォーラム）", where: "API キー", to: "/settings/keys" }] : []),
        { label: "Deep Research 用のコンテキストの長さ（モデルごと）", where: "Models", to: "/models" },
      ]} />
    </>;
    case "library": return <><UsageRows ids={["research"]} /><Lazy><LibrarySettings /></Lazy></>;
    case "dev": return <>
      <UsageRows ids={["opencode", "subagent"]} />
      <DevWorkspaceSettings />
      <RelatedLinks items={[
        ...(can("settings.manage") ? [{ label: "OpenCode と開発の道具の導入・更新", where: "オプション機能", to: "/settings/features?kind=opencode" }] : []),
        ...(can("settings.manage") ? [{ label: "開発で使う鍵（OpenCode Zen）", where: "API キー", to: "/settings/keys" }] : []),
      ]} />
    </>;
    case "team": return <>
      <UsageRows ids={["nexarch"]} />
      <Lazy><NexarchDefaultsPanel /></Lazy>
      <RelatedLinks items={[
        { label: "チームごとの設定・コンソール", where: "Nexarch", to: "/commander" },
        ...(can("settings.manage") ? [{ label: "外部の GPU（RunPod）の鍵と上限", where: "AI を動かす場所 › 外部の GPU", to: "/settings/runpod" }] : []),
      ]} />
    </>;

    // AI を動かす場所
    case "models": return <>
      <Lazy><ThisPcModels /></Lazy>
      <RelatedLinks items={[
        ...(can("settings.manage") ? [{ label: "GPU の性能・電力・静音", where: "静かさと電力", to: "/settings/gpu" }] : []),
        ...(can("settings.manage") ? [{ label: "モデルを動かすエンジンの導入・更新", where: "機能と拡張", to: "/settings/features?kind=runtime" }] : []),
      ]} />
    </>;
    // カードの中身（推論の機械）は InferenceNodesSettings が持つ。仕事ごとにどれを使うかは「仕事の配り方」。
    case "nodes": return <><StandbyRequests /><LendRequests /><InferenceNodesSettings /><LinkOffer /><StandbySettings /><AddonLendingSettings /><MachinesCard /></>;
    case "placement": return <WorkPlacementSettings />;
    case "runpod": return <><RunpodSummaryCard /><RunpodSettingsCard /><RunpodManualCard /></>;
    case "cloud": return <>
      <Lazy><CloudProviders /></Lazy>
      <RelatedLinks items={[
        { label: "送ってよい機能と費用の上限", where: "守りと費用", to: "/settings/guard" },
        { label: "鍵の一覧", where: "API キー", to: "/settings/keys" },
      ]} />
    </>;
    case "modelshare": return <ModelShareSettings />;

    case "guard": return <GuardSettings />;
    case "keys": return <KeysSettings />;

    case "news": return <NewsSettings />;

    // 静かさと電力
    case "gpu":
    case "hardware": if (mac) return <p className={`${card} text-sm text-zinc-500`}>Mac のファンと GPU は macOS が自動で調整します。ここで変えられる項目はありません。</p>;
      return id === "gpu" ? <>
        <GpuSettings />
        <RelatedLinks items={[{ label: "使っていないモデルを自動で止める・Add-on への GPU の譲り方", where: "AI を動かす場所 › この機械", to: "/settings/models" }]} />
      </> : <>
        <FanControlSettings />
        {/* Home に出す CPU ファンの選択。前は「表示」にあったが、ファンの話なのでここへ移した（表示からは案内だけ）。 */}
        <CpuFanSettings />
      </>;
    case "machine": return <>
      <ServerModeSettings /><DisplaySettings /><RemoteDesktopSettings />
      <RelatedLinks items={[{ label: "使っていないモデルを自動で止める・Add-on への GPU の譲り方", where: "AI を動かす場所 › この機械", to: "/settings/models" }]} />
    </>;

    // 予定と通知
    case "schedule": return <Lazy><ScheduleSettings /></Lazy>;
    case "notifications": return <AlertsSettings />;
    case "users": return <Suspense fallback={<Skeleton className="h-40 rounded-2xl" />}><AccessManagement /></Suspense>;
    case "system": return <>
      {can("settings.manage") && <ControlDeckUpdateSection />}
      {can("settings.manage") && <BackupSection />}
      {can("settings.manage") && <ExternalBackup />}
      {can("settings.manage") && <KnownHostsSettings />}
      {can("audit.view") && expert && <AuditSection />}
      {can("audit.view") && <ExpertHint items={["監査ログ（だれが・いつ・何をしたか）"]} />}
    </>;
  }
}

const card = settingsCardClass;

function AccountSection() {
  const user = useAuth((s) => s.user);
  return (
    <section className={card}>
      <dl className="flex flex-wrap gap-x-8 gap-y-1 text-sm">
        <div className="flex gap-3"><dt className="text-zinc-500 dark:text-zinc-400">ユーザー名</dt><dd className="font-medium">{user?.username}</dd></div>
        <div className="flex gap-3"><dt className="text-zinc-500 dark:text-zinc-400">ロール</dt><dd className="font-medium">{user?.role}</dd></div>
      </dl>
      <div className="mt-4 border-t border-zinc-100 pt-4 dark:border-zinc-800"><TotpSettings /></div>
      <div className="mt-4 border-t border-zinc-100 pt-4 dark:border-zinc-800"><PasswordSettings /></div>
      <div className="mt-4 border-t border-zinc-100 pt-4 dark:border-zinc-800"><PasskeySettings /></div>
    </section>
  );
}

/** 表示と操作。見た目 → 操作 → Home → メニュー、の順（よく触る順）。前の「操作性」のカテゴリはここへまとめた。 */
function AppearanceAndOperation({ focusOperation }: { focusOperation: boolean }) {
  const expert = useExpert();
  const can = useAuth((s) => s.can);
  const mac = useIsMac();      // ファンの設定が無い
  const operationRef = useRef<HTMLDivElement>(null);
  // 前の「操作性」のリンクで来たときは、操作の枠までスクロールして見せる。
  useEffect(() => { if (focusOperation) operationRef.current?.scrollIntoView({ block: "start" }); }, [focusOperation]);
  const flagsOn = marqueeCss() || marqueeDebug() || liveOff();
  return <>
    <AppearanceSection />
    <div ref={operationRef} className="scroll-mt-4"><ExperienceSettings /></div>
    <HomeHistorySettings />
    <HomeLookSettings />
    <MobileNavigationSettings />
    <NavigationVisibilitySettings />
    {/* 切り分け用の目印は開発の道具。付いているとき（挙動が普段と違う＝要対応）は、エキスパートでなくても出す。 */}
    {(expert || flagsOn) && <DebugFlagsSettings />}
    <ExpertHint items={flagsOn ? [] : ["不具合の切り分けの目印"]} />
    <RelatedLinks items={[
      { label: "ニュースの見た目（デザイン・文字の大きさ・テロップ）", where: "ニュースと Noesis", to: "/settings/news?tab=display" },
      ...(can("settings.manage") && !mac ? [{ label: "Home に出す CPU ファン", where: "静かさと電力 › ファンと温度", to: "/settings/hardware" }] : []),
    ]} />
  </>;
}

/** 実機でテロップのカクつきを切り分ける目印（URL の ?marquee=css / ?live=off）。付いていれば見せて、ここから解除できる。 */
function DebugFlagsSettings() {
  const [, bump] = useState(0);
  const on = [marqueeCss() && "テロップを CSS の @keyframes で動かす（?marquee=css）", marqueeDebug() && "テロップの下に動きの計測を出す（?marquee=debug）", liveOff() && "ホームの取り直しとメトリクスの描き直しを止める（?live=off）"].filter(Boolean) as string[];
  return (
    <SettingsCard testId="debug-flags" title="不具合の切り分けの目印" badge={on.length ? undefined : <ExpertBadge />}
      description={on.length ? "いま付いています: " + on.join(" / ") : "付いていません。URL の末尾に ?marquee=css（テロップを CSS で動かす）や ?live=off（ホームの定期の更新を止める）を付けて開くと、この端末に覚えます。"}>
      {on.length > 0 && (
        <button type="button" className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700"
          onClick={() => { clearDebugFlags(); bump((n) => n + 1); }}>解除する（再読み込みで元に戻る）</button>
      )}
    </SettingsCard>
  );
}

/** ホームの祝い・試験の失敗の表示の切り替え（docs/design-home-redesign.md）。この端末に保存する（テーマ・画面の動きと同じ）。 */
function HomeLookSettings() {
  const celebrate = useUxPrefs((s) => s.homeCelebrate);
  const testFailures = useUxPrefs((s) => s.homeTestFailures);
  const set = useUxPrefs((s) => s.set);
  return (
    <SettingsCard testId="home-look-settings" title="ホーム" description="1 画面で状態・要対応・GPU とモデル・ニュースを見渡せるホームの、祝いと試験の失敗の表示の切り替えです（この端末に保存します）。">
      <SettingRows>
        <SwitchRow label="ホームの祝い" hint="要対応が 0 になったとき、ジョブが終わったときに、小さな粒がはじけます（10 秒に 1 回まで。「控えめ」の動きでは出ません）。"
          checked={celebrate} onChange={(v) => set({ homeCelebrate: v })} ariaLabel="ホームの祝い" data-testid="home-celebrate-switch" />
        <SwitchRow label="試験の失敗をホームに出す" hint="この変更で新しく落ちた試験・期限切れの隔離・3 日動かない失敗を、ホームの「要対応」に出します（既定は入。切っても診断の「試験」欄では見られます）。"
          checked={testFailures} onChange={(v) => set({ homeTestFailures: v })} ariaLabel="試験の失敗をホームに出す" data-testid="home-test-failures-switch" />
      </SettingRows>
    </SettingsCard>
  );
}

/** Home のグラフの履歴の長さ。Home 側には選択の行を置かない（利用者の依頼 2026-11-23）。 */
function HomeHistorySettings() {
  const [minutes, setMinutes] = useState(readHistoryMinutes);
  const preset = HISTORY_RANGES.some(([m]) => m === minutes) ? String(minutes) : "custom";
  const [custom, setCustom] = useState(String(minutes));
  return (
    <SettingsCard title="Home のグラフの履歴" description="CPU・RAM・GPU・VRAM のグラフに出す期間です（この端末に保存します）。長くするほど読み込みに時間がかかります。">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor="home-history" className="sr-only">履歴の期間</label>
        <select id="home-history" value={preset}
          onChange={(e) => {
            if (e.target.value === "custom") { setCustom(String(minutes)); return; }
            setMinutes(writeHistoryMinutes(Number(e.target.value)));
          }}
          className={settingsSelectClass}>
          {HISTORY_RANGES.map(([m, label]) => <option key={m} value={m}>{label}</option>)}
          <option value="custom">任意（分）</option>
        </select>
        {preset === "custom" && (
          <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); const v = writeHistoryMinutes(Number(custom)); setMinutes(v); setCustom(String(v)); }}>
            <label htmlFor="home-history-custom" className="sr-only">任意の履歴期間（分）</label>
            <input id="home-history-custom" type="number" min={HISTORY_MIN} max={HISTORY_MAX} value={custom}
              onChange={(e) => setCustom(e.target.value)}
              className="min-h-11 w-28 rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900" />
            <span className="text-xs text-zinc-500">分</span>
            <button type="submit" className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700">適用</button>
          </form>
        )}
      </div>
    </SettingsCard>
  );
}

function AppearanceSection() {
  const theme = useTheme((s) => s.theme);
  const setTheme = useTheme((s) => s.setTheme);
  const accent = useTheme((s) => s.accent);
  const setAccent = useTheme((s) => s.setAccent);
  const oled = useTheme((s) => s.oled);
  const setOled = useTheme((s) => s.setOled);
  return (
    <SettingsCard title="見た目" description="この端末に保存します（携帯と PC で別々に選べます）。">
      <SettingRows>
        <SettingRow label="テーマ">
          <ChoiceButtons<Theme> ariaLabel="テーマ" value={theme} onChange={setTheme}
            options={[["system", "システム"], ["light", "ライト"], ["dark", "ダーク"]]} />
        </SettingRow>
        <SettingRow label="アクセントカラー">
          <div className="flex flex-wrap gap-1" role="group" aria-label="アクセントカラー">
            {ACCENTS.map((a) => (
              <button key={a.id} type="button" onClick={() => setAccent(a.id)} aria-label={a.label} aria-pressed={accent === a.id} title={a.label}
                className="grid h-11 w-11 place-items-center rounded-full">
                <span className={`grid h-8 w-8 place-items-center rounded-full transition-transform hover:scale-105 ${accent === a.id
                  ? "ring-2 ring-zinc-400 ring-offset-2 dark:ring-zinc-500 dark:ring-offset-zinc-900" : ""}`} style={{ backgroundColor: a.color }}>
                  {accent === a.id && (
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                      <path d="m5 12 5 5L20 7" />
                    </svg>
                  )}
                </span>
              </button>
            ))}
          </div>
        </SettingRow>
        <SwitchRow label="OLED 完全黒" hint="ダークのとき、背景を真っ黒にします（有機 EL の省電力向け）" checked={oled} onChange={setOled} />
        <MotionSetting />
      </SettingRows>
    </SettingsCard>
  );
}

/** 画面の動き（この端末に保存）。2026-11-29 利用者「iPhone だとニュースの文字の動きや Nexarch のアニメーションが一切表示されない」。
 *  iPhone の「視差効果を減らす」が入っていると控えめになる。その状態を見せ、ここで「いつも動かす」も選べる。 */
function MotionSetting() {
  const { choice, system, reduced } = useMotionSetting();
  return (
    <div data-testid="motion-setting" data-motion-effective={reduced ? "reduce" : "full"} className="py-3 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="min-w-0 flex-1 basis-24 text-sm">画面の動き</p>
        <ChoiceButtons<MotionChoice> ariaLabel="画面の動き" value={choice} onChange={setMotionChoice}
          options={[["system", "端末に合わせる"], ["full", "いつも動かす"], ["calm", "控えめ"]]} />
      </div>
      <p data-testid="motion-status" className="mt-2 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
        {system
          ? "この端末は「視差効果を減らす」（動きを減らす）がオンです。"
          : "この端末は動きを減らす設定になっていません。"}
        {reduced
          ? "いまは控えめです: 流れる文字・回る動きを止め、ふわっと切り替わる動きと点の明滅だけにしています。"
          : "いまは動きをすべて出しています（流れる文字・めくる動き・チームの動き）。"}
      </p>
    </div>
  );
}

function BackupSection() {
  const show = useToasts((s) => s.show);
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/v1/system/backup", { headers: { "X-Requested-With": "ControlDeck" }, credentials: "same-origin" });
      if (!res.ok) throw new Error("バックアップに失敗しました");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = res.headers.get("content-disposition")?.match(/filename="?([^"]+)"?/)?.[1] ?? "control-deck-backup.tar.gz";
      a.click();
      URL.revokeObjectURL(url);
      show("バックアップをダウンロードしました");
    } catch (e) {
      show(e instanceof Error ? e.message : "失敗しました", "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <SettingsCard title="バックアップ"
      description={<>データベース・設定・暗号鍵・アプリの定義を 1 つのファイルにまとめてダウンロードします（暗号化していません。鍵が入るので、人に渡さないでください）。
        <span className="mt-0.5 block">元に戻すときは、この PC のターミナルで <code className="font-mono">./deck.sh restore &lt;ファイル&gt;</code> を実行します。</span></>}
      action={<button onClick={download} disabled={busy} className="min-h-11 shrink-0 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
        {busy ? "作成中..." : "ダウンロード"}
      </button>} />
  );
}

/** ブラウザ名とOSだけの短い表記。全文は title で見られる。 */
function describeAgent(ua: string) {
  const browser = /Edg\/(\d+)/.exec(ua) ? `Edge ${/Edg\/(\d+)/.exec(ua)![1]}`
    : /HeadlessChrome\/(\d+)/.exec(ua) ? `自動テスト（Chrome ${/HeadlessChrome\/(\d+)/.exec(ua)![1]}）`
    : /Chrome\/(\d+)/.exec(ua) ? `Chrome ${/Chrome\/(\d+)/.exec(ua)![1]}`
    : /Firefox\/(\d+)/.exec(ua) ? `Firefox ${/Firefox\/(\d+)/.exec(ua)![1]}`
    : /Version\/(\d+).*Safari/.exec(ua) ? `Safari ${/Version\/(\d+).*Safari/.exec(ua)![1]}`
    : /^([\w.-]+)\/[\d.]+/.exec(ua)?.[1] ?? "不明なブラウザ";
  const os = /iPhone|iPad/.test(ua) ? "iOS" : /Android/.test(ua) ? "Android" : /Windows/.test(ua) ? "Windows"
    : /Mac OS X/.test(ua) ? "macOS" : /Linux|X11/.test(ua) ? "Linux" : "";
  return os ? `${browser} · ${os}` : browser;
}

function SessionsSection() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [expanded, setExpanded] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);
  const { data: sessions } = useQuery({
    queryKey: ["sessions"],
    queryFn: () => api<SessionInfo[]>("/auth/sessions"),
  });
  // 現在の端末を先頭に、残りは最後に使った順。多いときは先頭の数件だけ見せる。
  const ordered = [...(sessions ?? [])].sort((a, b) =>
    Number(b.current) - Number(a.current) || (b.last_seen_at || "").localeCompare(a.last_seen_at || ""));
  const others = ordered.filter((s) => !s.current);
  const visible = expanded ? ordered : ordered.slice(0, 5);

  const revoke = async (id: number) => {
    try {
      await api(`/auth/sessions/${id}`, { method: "DELETE" });
      qc.invalidateQueries({ queryKey: ["sessions"] });
      show("セッションを失効しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "失効に失敗しました", "error");
    }
  };
  const revokeOthers = async () => {
    setConfirmAll(false);
    const results = await Promise.allSettled(others.map((s) => api(`/auth/sessions/${s.id}`, { method: "DELETE" })));
    qc.invalidateQueries({ queryKey: ["sessions"] });
    const failed = results.filter((r) => r.status === "rejected").length;
    show(failed ? `${failed}件を失効できませんでした` : "この端末以外のセッションをすべて失効しました", failed ? "error" : "info");
  };

  return (
    <section className={card}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">ログイン中の端末{sessions && `（${sessions.length}）`}</h3>
        {others.length > 0 && (
          <button onClick={() => setConfirmAll(true)} className="min-h-11 text-xs font-medium text-red-600 hover:underline dark:text-red-400">
            この端末以外をすべて失効
          </button>
        )}
      </div>
      {!sessions ? (
        <Skeleton className="h-16" />
      ) : (
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {visible.map((s) => (
            <li key={s.id} className="flex items-center gap-3 py-2.5 text-sm">
              <div className="min-w-0 flex-1">
                <p className="truncate">
                  {s.ip_address}
                  {s.current && (
                    <span className="ml-2 rounded bg-accent-50 px-1.5 py-0.5 text-[10px] font-medium text-accent-700 dark:bg-accent-600/15 dark:text-accent-400">
                      この端末
                    </span>
                  )}
                </p>
                <p className="truncate text-xs text-zinc-400" title={s.user_agent}>
                  {describeAgent(s.user_agent)}{s.last_seen_at && ` · 最終 ${new Date(s.last_seen_at + "Z").toLocaleString("ja-JP")}`}
                </p>
              </div>
              {!s.current && (
                <button onClick={() => revoke(s.id)} className="min-h-11 shrink-0 px-2 text-xs font-medium text-red-600 hover:underline dark:text-red-400">
                  失効
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {ordered.length > 5 && (
        <button onClick={() => setExpanded(!expanded)} className="mt-1 min-h-11 text-xs font-medium text-accent-600 dark:text-accent-400">
          {expanded ? "折りたたむ" : `すべて表示（他 ${ordered.length - 5} 件）`}
        </button>
      )}
      {confirmAll && (
        <ConfirmDialog title="この端末以外のセッションを失効しますか？"
          message={`${others.length}件のセッションをログアウトさせます。この端末はログインしたままです。`}
          confirmLabel="すべて失効" onConfirm={() => void revokeOthers()} onClose={() => setConfirmAll(false)} />
      )}
    </section>
  );
}

function auditResult(result: string): string {
  return result === "success" ? "成功" : result === "failure" || result === "failed" || result === "error" ? "失敗" : result;
}

function AuditSection() {
  const [limit, setLimit] = useState(50);
  const [showAutomated, setShowAutomated] = useState(false);
  const { data: entries } = useQuery({
    queryKey: ["audit", limit],
    queryFn: () => api<AuditEntry[]>(`/audit?limit=${limit}`),
    refetchInterval: 30_000,
  });
  // アドオンが数秒ごとに行う自動処理（トークン確認など）は人の操作を埋もれさせるので既定で隠す。
  const automated = (e: AuditEntry) => e.username.startsWith("addon:");
  const rows = (entries ?? []).filter((e) => showAutomated || !automated(e));
  const hidden = (entries ?? []).length - rows.length;
  return (
    <section className={card}>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">監査ログ</h3>
        <label className="flex min-h-11 items-center gap-2 text-xs text-zinc-500">
          <input type="checkbox" checked={showAutomated} onChange={(e) => setShowAutomated(e.target.checked)} className="h-4 w-4" />
          アドオンの自動処理も表示{!showAutomated && hidden > 0 && `（${hidden}件）`}
        </label>
      </div>
      {!entries ? (
        <Skeleton className="h-24" />
      ) : rows.length === 0 ? (
        <p className="text-sm text-zinc-500">直近 {limit} 件に人の操作はありません</p>
      ) : (
        <>
        {/* Phones: one entry per two lines instead of a table that folds every column. */}
        <ul className="divide-y divide-zinc-100 text-xs dark:divide-zinc-800 sm:hidden">
          {rows.map((e) => (
            <li key={e.id} className="py-2">
              <p className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate font-mono">{e.action}</span>
                <span className={e.result === "success" ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}>{auditResult(e.result)}</span>
              </p>
              <p className="mt-0.5 truncate text-zinc-500">
                <span className="num">{new Date(e.timestamp + "Z").toLocaleString("ja-JP")}</span> · {e.username}
                {e.resource_type && ` · ${e.resource_type}/${e.resource_id}`}
              </p>
            </li>
          ))}
        </ul>
        <div className="hidden overflow-x-auto sm:block">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="text-zinc-400">
                <th className="py-1.5 pr-3 font-medium">時刻</th>
                <th className="py-1.5 pr-3 font-medium">ユーザー</th>
                <th className="py-1.5 pr-3 font-medium">操作</th>
                <th className="py-1.5 pr-3 font-medium">対象</th>
                <th className="py-1.5 font-medium">結果</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((e) => (
                <tr key={e.id}>
                  <td className="num whitespace-nowrap py-1.5 pr-3 text-zinc-400">{new Date(e.timestamp + "Z").toLocaleString("ja-JP")}</td>
                  <td className="py-1.5 pr-3">{e.username}</td>
                  <td className="py-1.5 pr-3 font-mono">{e.action}</td>
                  <td className="py-1.5 pr-3 text-zinc-400">{e.resource_type && `${e.resource_type}/${e.resource_id}`}</td>
                  <td className={`py-1.5 ${e.result === "success" ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}`}>{auditResult(e.result)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        </>
      )}
      {limit < 500 && (entries?.length ?? 0) >= limit && (
        <button onClick={() => setLimit(Math.min(500, limit * 4))} className="mt-2 min-h-11 text-xs font-medium text-accent-600 dark:text-accent-400">
          さらに古い記録を読み込む
        </button>
      )}
    </section>
  );
}



const PHASE_LABELS: Record<string, string> = { scheduled: "開始待ち", running: "更新中", succeeded: "完了", failed: "失敗" };
const STEP_LABELS: Record<string, string> = {
  fetch: "取得", waiting_for_chat: "会話・OpenCodeの完了待ち", build: "準備・ビルド", restart: "再起動・確認",
};

/** 正式 Release は、使われていない時間に自動で適用する（L1、docs/POLICY-autonomous-development.md）。
 * 手動の「本体を更新」も残す。自動で適用した結果は通知先へ届き、履歴（UpdateHistoryList）と次に開いた画面の知らせにも出る。 */
function ControlDeckUpdateSection() {
  const show = useToasts((state) => state.show);
  const qc = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [starting, setStarting] = useState(false);
  const { data, isFetching, refetch } = useQuery({
    queryKey: ["control-deck-update"],
    queryFn: () => api<ControlDeckUpdateStatus>("/system/control-deck-update"),
    refetchInterval: (q) => ["scheduled", "running"].includes(q.state.data?.job?.phase ?? "") ? 10000 : 300000,
    retry: false,
  });
  const apply = async () => {
    if (!data?.remote_sha || starting) return;
    setStarting(true);
    setConfirming(false);
    try {
      await api("/system/control-deck-update", { method: "POST", json: { expected_sha: data.remote_sha } });
      show("AONEXIS更新を開始しました。完了時にWebサービスを再起動します。");
      void qc.invalidateQueries({ queryKey: ["control-deck-update"] });
    } catch (error) {
      show(error instanceof Error ? error.message : "AONEXIS更新を開始できませんでした", "error");
    } finally {
      setStarting(false);
    }
  };

  return (
    <section className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5">
      <h2 className="text-sm font-semibold">AONEXIS 本体の更新</h2>
      <p className="mt-1 text-xs leading-relaxed text-zinc-400">
        公式GitHubの正式Releaseへ更新します。未コミット変更がある場合は中止します。
        会話・OpenCodeの作業が終わってから準備を始めます。ビルド後にWebサービスを再起動し、異常なら自動で前の版へ戻します。
      </p>
      <AppAutoUpdateSummary />
      <div className="mt-3 space-y-1 text-xs text-zinc-500">
        {/* 2026-11-20 利用者「数値の羅列で、何から何へ更新するのか分からない」: Release の名前で出す。
            コミットは名前が取れないときと、確かめたい人のために小さく添える */}
        <p data-update-current>いまの版: <span className="font-semibold text-zinc-800 dark:text-zinc-100">
          {data ? versionName(data.current_release_tag, data.current_sha) : "確認中"}</span>
          {data?.current_release_tag && <span className="ml-1.5 font-mono text-[10px] text-zinc-400">{data.current_sha.slice(0, 7)}</span>}
        </p>
        <p data-update-latest>最新の正式 Release: <span className="font-semibold text-zinc-800 dark:text-zinc-100">
          {data?.remote_sha ? versionName(data.release_tag, data.remote_sha) : "-"}</span>
          {data?.update_available && <span className="ml-1.5 rounded bg-accent-50 px-1.5 py-0.5 text-[10px] font-medium text-accent-700 dark:bg-accent-600/15 dark:text-accent-300">
            {versionName(data.current_release_tag, data.current_sha)} → {versionName(data.release_tag, data.remote_sha)}</span>}
        </p>
        {data?.job?.phase && <p>更新状態: {PHASE_LABELS[data.job.phase] ?? data.job.phase}{data.job.step ? `（${STEP_LABELS[data.job.step] ?? data.job.step}）` : ""}</p>}
        {data?.job?.error && <p className="text-red-600">{data.job.error}</p>}
        {data?.error && <p className="text-amber-600">{data.error}</p>}
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" onClick={() => void refetch()} disabled={isFetching}
          className="min-h-11 rounded-xl border border-zinc-300 px-4 text-xs font-medium disabled:opacity-40 dark:border-zinc-700">
          {isFetching ? "確認中…" : "更新を確認"}
        </button>
        {data?.update_available && (
          <button type="button" onClick={() => setConfirming(true)}
            disabled={!data.can_update || starting || ["scheduled", "running"].includes(data.job?.phase ?? "")}
            className="min-h-11 rounded-xl bg-accent-600 px-4 text-xs font-semibold text-white disabled:opacity-40">
            {starting ? "開始中…" : "本体を更新"}
          </button>
        )}
      </div>
      {/* State as text, never as a disabled button that reads like "already latest". */}
      {!data?.update_available && !isFetching && (
        <p className="mt-2 text-xs text-zinc-500">
          {data?.remote_sha && data.current_sha ? "最新です" : `確認できません${data?.error ? `: ${data.error}` : ""}`}
        </p>
      )}
      <UpdateHistoryList />
      {confirming && <ConfirmDialog
        title="AONEXIS本体を更新しますか？"
        message={`${data ? versionName(data.current_release_tag, data.current_sha) : "いまの版"} から ${data ? versionName(data.release_tag, data.remote_sha) : "最新の正式 Release"} へ更新し、Webサービスを再起動します。接続中の操作は中断される可能性があります。`}
        confirmLabel="更新して再起動"
        busy={starting}
        onConfirm={() => void apply()}
        onClose={() => setConfirming(false)}
      />}
    </section>
  );
}

/** オプション機能の分け方（backend の features.registry.CATEGORIES と同じ順）。 */
const FEATURE_CATEGORIES: [string, string, string][] = [
  ["opencode", "OpenCode（開発）", "OpenCode 本体と、そこで使う拡張・道具（レビュー、画面の機械検査、文書の参照など）"],
  ["cli", "AI の CLI（Nexarch）", "Nexarch のコンソールで使う Claude Code・Codex・Gemini。端末でも使う npm のグローバルへ入れ・更新し・消します。ログインは CLI の中で行います"],
  ["runtime", "LLM ランタイム（GPU）", "ローカル LLM を動かす推論エンジン。モデルの登録と切り替えは Models で行います"],
  ["addon", "アプリ（Add-on）", "画像・音・朗読などのアプリ（MediaForge・SonicForge・TaleForge）。導入すると左のメニューに並びます"],
  ["speech", "音声（TTS / ASR）", "音声合成と音声認識のエンジン。使うエンジンの選択と試し聞きは Models の TTS / ASR で行います"],
  ["search", "検索と収集", "Web ページの本文抽出など、Deep Research・Workflow・特許の調査で使う道具と、公開データ（特許・論文）の取得先の鍵"],
  ["tools", "その他の道具", "アプリの書き出しなど、特定の機能で使う道具"],
];

/** 絞り込みの札に出す短い名前（分類）。 */
const FEATURE_KIND_CHIPS: Record<string, string> = { opencode: "開発", cli: "AI の CLI", runtime: "ランタイム", addon: "アプリ", speech: "音声", search: "検索", tools: "道具" };

/** 導入済みなのに動いていない（修復・復旧が要る）。左の一覧と面の札の「要対応」の印にも使う。 */
function featureBroken(addon: AddonState): boolean {
  return addon.installed && (!!addon.error || !!addon.service?.alert || (addon.kind === "release-bundle" && addon.requested_enabled && !addon.enabled));
}

/** 左の一覧・面の札に出す「要対応」（オプション機能）。一覧と同じ問い合わせを使い回す。 */
function useFeatureAttention(enabled: boolean): string[] {
  const { data } = useQuery({ queryKey: ["features"], queryFn: () => api<AddonState[]>("/features"), enabled, staleTime: 60_000 });
  return (data ?? []).filter(featureBroken).map((a) => a.service?.alert ? `${a.name}: ${residentAlertLine(a.service)}` : `${a.name} の修復が必要です`);
}

/** その機能の個別の設定が置いてある画面（札から 1 回で開く）。設定が札の中（詳細と操作）だけの機能は null。 */
function featureSettingsLink(addon: AddonState): { label: string; to: string } | null {
  if (!addon.installed) return null;
  if (addon.outside) return { label: "拡張機能で管理", to: `/settings?extension=${encodeURIComponent(addon.outside)}` };
  if (addon.id === "news-imagegen") return { label: "ニュースの設定", to: "/settings/news?tab=store" };
  if (addon.id === "news-cpu-llm") return { label: "AI の使い方", to: "/settings/aitasks" };
  if (["claude-code", "codex-cli", "gemini-cli"].includes(addon.id)) return { label: "AI チームの設定", to: "/settings/team" };
  if (addon.category === "runtime") return { label: "Models の LLM 共通設定", to: "/models?settings=1" };
  if (addon.category === "speech") return { label: "Models の TTS / ASR", to: "/models?tab=speech" };
  if (addon.category === "opencode") return { label: "OpenCode の設定", to: "/settings/dev" };
  return null;
}

interface AddonState {
  id: string; name: string; summary: string;
  kind: "npm" | "npm-global" | "pip" | "python-lib" | "managed-script" | "system-browser" | "release-bundle" | "gpu-runtime" | "opencode-plugin" | "opencode-mcp" | "speech-engine" | "playwright-browsers" | "system-packages" | "cpu-llm" | "android-sdk" | "box-playwright" | "lean-toolchain"; route_gated: boolean;
  /** 用途の分類（opencode / runtime / addon / tools）。 */
  category?: string;
  /** 派生（例: Sly-Radiance → radiance）。独立したカードにせず、親のカードの中の切り替えで出す。 */
  parent?: string;
  available: boolean; installed: boolean; managed: boolean;
  enabled: boolean; requested_enabled: boolean; version: string; health: string;
  error: string; executable: string; preview?: boolean;
  /** 依存する別アドオンのid。未導入なら導入ボタンを止めて順序を案内する。 */
  requires?: string; requires_installed?: boolean;
  /** この画面の外で動かし、登録だけしてある Add-on の id。導入・切り替え・削除は「拡張機能」の面で行う。 */
  outside?: string;
  /** 配布元リポジトリ。GPUランタイムだけ持つ。 */
  repo?: string;
  /** GPUランタイムの構成（バックエンド / ROCmトラック / ホスト環境との整合）。 */
  runtime?: GpuRuntimeDetail;
  /** OS のパッケージ（sudo が要る）。足りないものだけのコマンドをコピーさせる。ボタンで sudo は実行しない。 */
  install_command?: string; missing_packages?: string[];
  /** この OS では導入・更新できない理由（Mac だけ）。あれば導入・更新のボタンと「更新あり」を出さない。 */
  host_note?: string;
  /** Android SDK（コマンドライン）。入っているもの・目録の選択肢・ライセンスの案内。 */
  android_sdk?: AndroidSdkDetail;
  /** Lean 4（形式検証）。入っている版・大きさ・箱（podman）の有無。 */
  lean_toolchain?: LeanToolchainDetail;
  /** 箱の Python の Playwright。入っている版・目録との版の差分・エキスパート用の版と sha256。 */
  box_playwright?: BoxPlaywrightDetail;
  /** Playwright のブラウザ。版ごとの置き場と、入っているもの・足りないもの。 */
  components?: PlaywrightComponent[];
  /** 固定している版（RustXNG）。空なら固定していない。 */
  pinned?: string;
  /** 止まっては困る常駐（非公開の目録の印）。毎日の自動更新から外れ、更新は押したときだけ。 */
  keep_running?: boolean;
  /** 止まっては困る常駐の様子（強く動かす物だけ）。alert があれば要対応。 */
  service?: ResidentService;
  addon_id?: string;
  /** RustXNG の設定（検索の窓口・検索サイトの結果の画面も読むか）。 */
  rustxng?: RustxngState;
  /** ニュースの画像生成: 精度の段（小・中・大）ごとのモデルの導入状況。 */
  model_tiers?: ImagegenTier[];
}

interface BoxPlaywrightPackage { name: string; version: string; sha256: string; size: number; url?: string }
interface BoxPlaywrightDetail {
  installed: boolean; enabled: boolean; root: string; version: string; python_ok: boolean; size_bytes: number;
  diff: { name: string; from: string; to: string }[]; packages: BoxPlaywrightPackage[]; catalog: BoxPlaywrightPackage[];
}

/** 箱の Python の Playwright。版の差分を見せてから更新を許可させる。細かい版・sha256 はエキスパートだけ。 */
function BoxPlaywrightPanel({ detail, busy, updating, onUpdate, onToggle }: {
  detail: BoxPlaywrightDetail; busy: boolean; updating: boolean; onUpdate: () => void; onToggle: (enable: boolean) => void;
}) {
  const expert = useExpert();
  const mb = (n: number) => `${Math.round(n / 1024 / 1024)}MB`;
  return (
    <div data-testid="box-playwright-panel" className="mt-2 space-y-2 rounded-lg bg-zinc-50 p-3 text-xs dark:bg-zinc-800/50">
      <p data-testid="box-playwright-state" className="text-zinc-600 dark:text-zinc-300">
        {detail.enabled ? "箱の中の python3 で playwright を使えます（ブラウザはヘッドレスの Chromium）。" : "無効です。箱へは渡していません（ファイルは残してあります）。"}
        {" "}Playwright {detail.version}
      </p>
      {detail.diff.length > 0 && (
        <div data-testid="box-playwright-diff" className="space-y-1 rounded-lg border border-amber-300 p-2 dark:border-amber-500/40">
          <p className="font-medium text-amber-800 dark:text-amber-300">新しい版があります。更新すると次の版へそろえます（取得は押したときだけ）。</p>
          <ul className="space-y-0.5 font-mono text-[11px]">
            {detail.diff.map((d) => <li key={d.name}>{d.name}: {d.from || "なし"} → {d.to}</li>)}
          </ul>
          <button type="button" disabled={busy} onClick={onUpdate}
            className="min-h-11 rounded-lg bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
            {updating ? "更新中…" : "この版へ更新する"}
          </button>
        </div>
      )}
      {detail.enabled && (
        <button type="button" disabled={busy} onClick={() => onToggle(false)}
          className="min-h-11 rounded-lg border border-zinc-200 px-3 text-xs font-medium text-zinc-700 hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800">無効化</button>
      )}
      {expert && (
        <div data-testid="box-playwright-expert" className="space-y-1">
          <p className="break-all font-mono text-[11px] text-zinc-400">{detail.root}</p>
          <ul className="space-y-1">
            {detail.packages.map((p) => (
              <li key={p.name} className="break-all font-mono text-[11px] text-zinc-500">
                {p.name} {p.version}（{mb(p.size)}）<span className="block text-zinc-400">sha256 {p.sha256}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <ExpertHint items={["版と sha256・置き場"]} />
    </div>
  );
}

/** Android SDK の導入欄。ライセンスの同意を画面で見せ、チェックしたときだけ導入を押せる（取得は押したときだけ）。 */
function AndroidSdkPanel({ detail, busy, installing, onInstall }: {
  detail: AndroidSdkDetail; busy: boolean; installing: boolean; onInstall: (body: Record<string, unknown>) => void;
}) {
  const [agree, setAgree] = useState(false);
  const [platform, setPlatform] = useState(detail.catalog.defaults.platform);
  const [buildTools, setBuildTools] = useState(detail.catalog.defaults.build_tools);
  const field = "min-h-11 rounded-lg border border-zinc-300 bg-transparent px-2 text-sm dark:border-zinc-700";
  return (
    <div data-testid="android-sdk-panel" className="mt-2 space-y-2 rounded-lg bg-zinc-50 p-3 text-xs dark:bg-zinc-800/50">
      {detail.installed ? (
        <p data-testid="android-sdk-installed" className="break-all text-zinc-600 dark:text-zinc-300">
          入っているもの: platform-tools・Android {detail.platforms.join("・") || "—"}・build-tools {detail.build_tools.join("・") || "—"}
          <span className="block font-mono text-[11px] text-zinc-400">{detail.root}</span>
        </p>
      ) : (
        <p className="text-zinc-600 dark:text-zinc-300">
          Google の公式から取得します（約 0.5GB）。「導入」を押したときだけ通信し、自動では取得しません。
          {!detail.java && <span className="block text-amber-700 dark:text-amber-300">Java（JDK 17 以上）が見つかりません。先に sudo apt install openjdk-21-jdk-headless</span>}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1">Android
          <select aria-label="Android のバージョン" className={field} value={platform} onChange={(e) => setPlatform(e.target.value)}>
            {detail.catalog.platforms.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1">build-tools
          <select aria-label="build-tools のバージョン" className={field} value={buildTools} onChange={(e) => setBuildTools(e.target.value)}>
            {detail.catalog.build_tools.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
        </label>
      </div>
      <label className="flex min-h-11 items-start gap-2">
        <input type="checkbox" className="mt-1" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
        <span>
          Android SDK のライセンス（Android Software Development Kit License Agreement）に同意します。
          内容は <a href={detail.catalog.license_url} target="_blank" rel="noreferrer" className="text-accent-600 underline dark:text-accent-400">{detail.catalog.license_url}</a> で確かめられます。
        </span>
      </label>
      <button type="button" disabled={!agree || busy || !detail.java}
        onClick={() => onInstall({ accept_licenses: true, android_platform: platform, android_build_tools: buildTools })}
        className="min-h-11 rounded-lg bg-accent-600 px-4 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40">
        {installing ? "導入中…" : detail.installed ? "入れ直す（修復）" : "導入"}
      </button>
    </div>
  );
}

interface LeanToolchainDetail {
  installed: boolean; root: string; version: string; catalog_version: string; size_bytes: number; zstd: boolean;
}

interface AndroidSdkDetail {
  installed: boolean; root: string; cmdline_tools: string; platforms: string[]; build_tools: string[]; licenses_accepted: boolean; java: boolean;
  catalog: { platforms: string[]; build_tools: string[]; defaults: { platform: string; build_tools: string }; license_url: string };
}

interface PlaywrightComponent {
  id: string; label: string; applicable: boolean; store: string; present: string[]; missing: string[];
}

interface GpuRuntimeDetail {
  runtime: "llama.cpp" | "strata" | "maya-s" | "radiance" | "sly-radiance" | "mlx" | "splash";
  warning?: string;
  /** llama.cpp */
  active_backend?: string;
  installed_backends?: string[];
  selectable_backends?: string[];
  backend_labels?: Record<string, string>;
  rocm_series_major?: number;
  host_rocm_version?: string;
  /** Strata Terminal (managed user-local installation). */
  cli_path?: string;
  models_dir?: string;
  built?: boolean;
  settings?: Record<string, unknown>;
  configured?: boolean;
  running?: boolean;
}

interface ReleaseStatus {
  feature_id: string;
  installed_tag: string;
  latest_tag: string;
  update_available: boolean;
  published_at: string;
  error: string;
  /** 失敗ではない案内（最新の版に、この OS 用がまだ無い）。 */
  note?: string;
}

/** pip・npm で入れる機能（PyPI / npm の最新版と比べて「更新あり」を出せる）。 */
const PACKAGE_KINDS: AddonState["kind"][] = ["npm", "npm-global", "pip", "python-lib", "opencode-plugin", "opencode-mcp"];
/** チェックを付けてまとめて導入できる種類（GPU ランタイム・アプリは個別に）。 */
const BULK_KINDS: AddonState["kind"][] = [...PACKAGE_KINDS, "managed-script", "playwright-browsers"];

/** GPUランタイム・pip・npm の機能の更新有無。GitHub・PyPI・npm を見るので一覧とは別クエリ・低頻度にする。 */
function useReleaseStatus(addons: AddonState[] | undefined) {
  // Mac の llama.cpp は、Mac 用がまだ無い版があるので、導入の前にも確かめる
  const runtimes = (addons ?? []).filter((item) => !item.host_note
    && (item.installed || (item.runtime?.selectable_backends ?? []).includes("metal"))
    && (item.kind === "gpu-runtime" || (item.managed && PACKAGE_KINDS.includes(item.kind))));
  return useQuery({
    queryKey: ["feature-release-status", runtimes.map((item) => item.id).join(",")],
    queryFn: async () => {
      const entries = await Promise.all(runtimes.map(async (item) => {
        try {
          return [item.id, await api<ReleaseStatus>(`/features/${item.id}/release-status`)] as const;
        } catch {
          return [item.id, null] as const;
        }
      }));
      return Object.fromEntries(entries) as Record<string, ReleaseStatus | null>;
    },
    enabled: runtimes.length > 0,
    // GitHub の未認証レート上限に配慮する。導入・更新の直後は手動で無効化する。
    refetchInterval: 15 * 60_000,
    staleTime: 5 * 60_000,
  });
}

interface PluginState {
  api_version: "1"; id: string; name: string; version: string; description: string; publisher: string;
  capabilities: string[]; navigation: { label: string; url: string; permission: string };
  installed: boolean; enabled: boolean;
}

const EXTENSION_EXAMPLE = JSON.stringify({
  api_version: "2", id: "example-extension", name: "Example Extension", version: "1.0.0",
  description: "Independent local service", publisher: "Your name",
  requires: { addon_contract: ">=2.0 <3.0" },
  runtime: { kind: "external-service", base_url: "http://127.0.0.1:9130", health_path: "/health" },
  host_capabilities: ["theme.read", "route.open"],
  contributions: {
    navigation: [{ id: "workspace", label: { en: "Example", ja: "サンプル" }, route: "/x/example-extension/workspace", icon: "grid" }],
  },
}, null, 2);

function ExtensionsSection() {
  const show = useToasts((state) => state.show);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [manifestText, setManifestText] = useState(EXTENSION_EXAMPLE);
  const [showInstall, setShowInstall] = useState(false);
  const [removing, setRemoving] = useState<{ id: string; api: "v1" | "v2" } | null>(null);
  const [reviewing, setReviewing] = useState<InstalledAddon | null>(null);
  const [reviewDelegations, setReviewDelegations] = useState<string[]>([]);
  const expert = useExpert();
  const [selected, setSelected] = useState<string | null>(searchParams.get("extension"));
  const { data: plugins } = useQuery({ queryKey: ["plugins"], queryFn: () => api<PluginState[]>("/plugins") });
  const { data: extensions } = useInstalledAddons();
  const selectedExtension = extensions?.find((item) => item.id === selected) ?? null;
  const { data: activity } = useQuery({
    queryKey: ["addon-activity", selected],
    queryFn: () => api<AddonActivity[]>(`/addons/${selected}/activity`),
    enabled: selected !== null,
  });

  useEffect(() => {
    const requested = searchParams.get("extension");
    if (requested) setSelected(requested);
  }, [searchParams]);

  const install = async () => {
    try {
      const parsed = JSON.parse(manifestText) as { api_version?: string };
      const endpoint = parsed.api_version === "1" ? "/plugins" : "/addons";
      await api(endpoint, { method: "POST", json: parsed });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["plugins"] }),
        qc.invalidateQueries({ queryKey: ["addons"] }),
      ]);
      setShowInstall(false);
      show("拡張機能のmanifestを登録しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "manifestを登録できませんでした", "error");
    }
  };
  const actV1 = async (id: string, action: "enable" | "disable" | "uninstall") => {
    try {
      await api(`/plugins/${id}/${action}`, { method: "POST" });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["plugins"] }),
        qc.invalidateQueries({ queryKey: ["meta"] }),
      ]);
      show(action === "uninstall" ? "拡張機能を削除しました" : action === "enable" ? "拡張機能を有効化しました" : "拡張機能を無効化しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "拡張機能の操作に失敗しました", "error");
    }
  };
  const openReview = (extension: InstalledAddon) => {
    // 既に許可済みの分と、まだ許可していない分を、最初から選んだ状態で見せる（外せば許可しない）。
    setReviewDelegations((extension.delegations ?? []).map(delegationKey));
    setReviewing(extension);
  };
  const setDelegations = async (extension: InstalledAddon, approved: string[]) => {
    try {
      await api(`/addons/${extension.id}/delegations`, { method: "PUT", json: { approved } });
      await qc.invalidateQueries({ queryKey: ["addons"] });
      show(approved.length < (extension.approved_delegations ?? []).length ? "委譲の許可を取り消しました" : "委譲を許可しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "委譲の許可を変更できませんでした", "error");
    }
  };
  // 止まっては困る常駐を持つ物は、無効化で常駐も止まる（この機械に入れた物だけ。借りている物は止まらない）
  const residents = useResidentAddons(true);
  const [stoppingV2, setStoppingV2] = useState<InstalledAddon | null>(null);
  const askDisableV2 = (extension: InstalledAddon) => {
    if (residents.has(extension.id) && !extension.machine) setStoppingV2(extension);
    else void actV2(extension, "disable");
  };
  const actV2 = async (extension: InstalledAddon, action: "enable" | "disable" | "recheck" | "uninstall") => {
    let stillEnabled = false;
    try {
      if (action === "enable") {
        await api(`/addons/${extension.id}/enable`, {
          method: "POST",
          json: {
            granted_capabilities: extension.host_capabilities ?? [],
            approved_delegations: (extension.delegations ?? []).map(delegationKey).filter((key) => reviewDelegations.includes(key)),
          },
        });
      } else if (action === "uninstall") {
        await api(`/addons/${extension.id}`, { method: "DELETE" });
      } else {
        const left = await api<{ enabled?: boolean }>(`/addons/${extension.id}/${action}`, { method: "POST" });
        stillEnabled = action === "disable" && !!left?.enabled;
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["addons"] }),
        qc.invalidateQueries({ queryKey: ["addons-effective"] }),
        qc.invalidateQueries({ queryKey: ["addon-activity", extension.id] }),
      ]);
      setReviewing(null);
      if (action === "uninstall") setSelected(null);
      if (stillEnabled) return show(STILL_ENABLED, "error");
      show(action === "enable" ? "拡張機能を有効化しました" : action === "disable" ? "拡張機能を無効化しました" : action === "recheck" ? "状態を再確認しました" : "拡張機能を削除しました");
    } catch (error) {
      show(error instanceof Error ? error.message : "拡張機能の操作に失敗しました", "error");
    }
  };

  return (
    <section className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5">
      <div className="mb-3 flex items-start justify-between gap-3">
        <div><h2 className="text-sm font-semibold">拡張機能</h2><p className="mt-1 text-xs text-zinc-400">別プロセスのサービスを、検証済みmanifestと明示した権限で接続します。従来形式も同じ一覧で管理します。</p></div>
        <button onClick={() => setShowInstall((value) => !value)} className="shrink-0 rounded-xl bg-accent-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-accent-700">manifest登録</button>
      </div>
      <Link to="/settings/placement" state={{ anchor: "[data-testid='placement-kinds']" }} className="mb-3 flex min-h-11 w-full items-center justify-between gap-2 rounded-xl bg-zinc-50 px-3 text-sm font-medium hover:bg-zinc-100 dark:bg-zinc-950 dark:hover:bg-zinc-800">
        <span className="min-w-0">ほかの機械の Add-on を使う・動かす機械を変える</span><IconChevronRight className="h-4 w-4 shrink-0 text-zinc-400" /></Link>
      {showInstall && <div className="mb-3 space-y-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-950">
        <label className="block text-xs font-medium">control-deck-addon.json（api_version 1/2）</label>
        <textarea aria-label="Extension manifest JSON" value={manifestText} onChange={(event) => setManifestText(event.target.value)} spellCheck={false}
          className="h-56 w-full resize-y rounded-xl border border-zinc-200 bg-white p-3 font-mono text-xs dark:border-zinc-700 dark:bg-zinc-900" />
        <div className="flex justify-end gap-2"><button onClick={() => setShowInstall(false)} className="rounded-xl px-3 py-2 text-xs">キャンセル</button><button onClick={() => void install()} className="rounded-xl bg-accent-600 px-3 py-2 text-xs font-medium text-white">検証して登録</button></div>
      </div>}
      <div className="space-y-2.5">
        {(extensions ?? []).map((extension) => <div key={`v2-${extension.id}`} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`h-2.5 w-2.5 rounded-full ${extension.enabled ? "bg-emerald-500" : "bg-zinc-300 dark:bg-zinc-600"}`} />
            <div className="min-w-0 flex-1"><div className="flex flex-wrap items-center gap-2"><p title={extension.name} className="min-w-0 truncate text-sm font-semibold">{extension.name}<span className="num ml-2 text-[10px] font-normal text-zinc-400">v{extension.version}</span></p><span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[9px] font-semibold text-zinc-500 dark:bg-zinc-800">SERVICE</span><AddonStatusChip state={extension.state} /></div><p className="mt-1 truncate text-[11px] text-zinc-400">{extension.health?.message || addonStateMessage(extension.state)}</p>{extension.machine && <BorrowedMachine machineId={extension.machine} />}</div>
            <div className="flex w-full flex-wrap justify-end gap-2 sm:w-auto">
              <button onClick={() => setSelected(extension.id)} className="rounded-xl px-3 py-2 text-xs font-medium text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">詳細</button>
              {extension.enabled ? <button onClick={() => askDisableV2(extension)} className="rounded-xl bg-zinc-100 px-3.5 py-2 text-xs font-medium dark:bg-zinc-800">無効化</button> : <button onClick={() => openReview(extension)} disabled={extension.state === "incompatible"} className="rounded-xl bg-accent-600 px-3.5 py-2 text-xs font-medium text-white disabled:opacity-40">有効化</button>}
              {extension.machine ? <StopBorrowing id={extension.id} name={extension.name} /> : <button onClick={() => setRemoving({ id: extension.id, api: "v2" })} className="rounded-xl px-3 py-2 text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40">削除</button>}
            </div>
          </div>
        </div>)}
        {(plugins ?? []).map((plugin) => <div key={plugin.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
          <span className={`h-2.5 w-2.5 rounded-full ${plugin.enabled ? "bg-emerald-500" : "bg-zinc-300 dark:bg-zinc-600"}`} />
          <div className="min-w-0 flex-1"><p title={plugin.name} className="truncate text-sm font-semibold">{plugin.name}<span className="num ml-2 text-[10px] font-normal text-zinc-400">v{plugin.version}</span><span className="ml-2 rounded-full bg-zinc-100 px-2 py-0.5 text-[9px] font-semibold text-zinc-500 dark:bg-zinc-800">基本</span></p><p className="truncate text-[11px] text-zinc-400">{plugin.publisher} · {plugin.navigation.url}</p></div>
          <div className="flex w-full justify-end gap-2 sm:w-auto">
            <button onClick={() => void actV1(plugin.id, plugin.enabled ? "disable" : "enable")} className={`rounded-xl px-3.5 py-2 text-xs font-medium ${plugin.enabled ? "bg-zinc-100 dark:bg-zinc-800" : "bg-accent-600 text-white"}`}>{plugin.enabled ? "無効化" : "有効化"}</button>
            <button onClick={() => setRemoving({ id: plugin.id, api: "v1" })} className="rounded-xl px-3 py-2 text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40">削除</button>
          </div>
        </div>)}
        {plugins?.length === 0 && extensions?.length === 0 && <p className="text-xs text-zinc-400">登録済みの拡張機能はありません</p>}
      </div>
      {reviewing && <BottomSheet title="要求する権限を確認" onClose={() => setReviewing(null)}><p className="text-sm text-zinc-500">{reviewing.name} は次のhost機能を要求しています。許可後もfile/projectは都度選択します。</p><ul className="my-4 space-y-2">{(reviewing.host_capabilities ?? []).map((capability) => <li key={capability} className="rounded-xl bg-zinc-50 px-3 py-2 text-sm dark:bg-zinc-950">{capability}{CAPABILITY_NOTES[capability] && <span className="block text-xs text-zinc-500">{CAPABILITY_NOTES[capability]}</span>}</li>)}{reviewing.host_capabilities?.length === 0 && <li className="text-sm text-zinc-400">追加のhost権限は要求していません</li>}</ul>{(reviewing.delegations ?? []).length > 0 && <div className="mb-4"><p className="text-sm font-medium">ほかの拡張機能の呼び出し</p><p className="mt-1 text-xs text-zinc-500">許可すると、{reviewing.name} が自分の実行中に次の機能を呼べます。呼ぶときの権限は、実行した利用者のものです。</p><ul className="mt-2 space-y-2">{(reviewing.delegations ?? []).map((item) => { const key = delegationKey(item); return <li key={key}><label className="flex min-h-11 items-start gap-2 rounded-xl bg-zinc-50 px-3 py-2 text-sm dark:bg-zinc-950"><input type="checkbox" className="mt-1" checked={reviewDelegations.includes(key)} onChange={(event) => setReviewDelegations((current) => event.target.checked ? [...current, key] : current.filter((value) => value !== key))} /><span className="min-w-0"><span className="block break-all font-medium">{item.addon} / {item.contribution}</span><span className="block text-xs text-zinc-500">{item.reason}</span></span></label></li>; })}</ul></div>}<button onClick={() => void actV2(reviewing, "enable")} className="min-h-11 w-full rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white">許可して有効化</button></BottomSheet>}
      {selectedExtension && <BottomSheet title={selectedExtension.name} onClose={() => setSelected(null)} sideOnDesktop stable>
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2"><AddonStatusChip state={selectedExtension.state} /><span className="text-xs text-zinc-400">v{selectedExtension.version} · {selectedExtension.publisher}</span></div>
          <p className="text-sm text-zinc-500">{selectedExtension.health?.message || selectedExtension.description || addonStateMessage(selectedExtension.state)}</p>
          {selectedExtension.health?.setup && selectedExtension.health.setup.length > 0 && <div><h3 className="text-xs font-semibold text-zinc-500">セットアップ</h3><div className="mt-2 space-y-2">{selectedExtension.health.setup.map((item) => <div key={item.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700"><p className="text-sm font-medium">{item.label} · {item.state}</p><p className="text-xs text-zinc-400">{item.detail || item.message}</p></div>)}</div></div>}
          <div><h3 className="text-xs font-semibold text-zinc-500">付与した権限</h3><div className="mt-2 flex flex-wrap gap-1.5">{selectedExtension.granted_capabilities.map((item) => <span key={item} title={CAPABILITY_NOTES[item]} className="rounded-full bg-zinc-100 px-2 py-1 text-[10px] dark:bg-zinc-800">{item}</span>)}{selectedExtension.granted_capabilities.length === 0 && <span className="text-xs text-zinc-400">未付与</span>}</div></div>
          {(selectedExtension.delegations ?? []).length > 0 && <div><h3 className="text-xs font-semibold text-zinc-500">ほかの拡張機能の呼び出し</h3>
            <p className="mt-2 text-xs text-zinc-500">許可 {(selectedExtension.approved_delegations ?? []).length} / {(selectedExtension.delegations ?? []).length}{(selectedExtension.pending_delegations ?? []).length > 0 && <span className="ml-2 font-medium text-amber-700 dark:text-amber-300">許可待ち {(selectedExtension.pending_delegations ?? []).length}</span>}</p>
            {expert && <div className="mt-2 space-y-1.5">{(selectedExtension.delegations ?? []).map((item) => { const key = delegationKey(item); const approved = (selectedExtension.approved_delegations ?? []).includes(key); const next = approved ? (selectedExtension.approved_delegations ?? []).filter((value) => value !== key) : [...(selectedExtension.approved_delegations ?? []), key]; return <div key={key} className="flex items-center justify-between gap-2 rounded-xl bg-zinc-50 px-3 py-2 text-xs dark:bg-zinc-950"><span className="min-w-0"><span className="block break-all font-medium">{item.addon} / {item.kind} / {item.contribution}</span><span className="block text-zinc-500">{item.reason}</span></span><button onClick={() => void setDelegations(selectedExtension, next)} className={`min-h-11 shrink-0 rounded-xl px-3 font-medium ${approved ? "bg-zinc-100 dark:bg-zinc-800" : "bg-accent-600 text-white"}`}>{approved ? "取り消す" : "許可する"}</button></div>; })}</div>}</div>}
          {selectedExtension.warnings.length > 0 && <div className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">このhostでは未対応の宣言が {selectedExtension.warnings.length} 件あります。</div>}
          {(selectedExtension.contributions?.settings ?? []).length > 0 && <div><h3 className="text-xs font-semibold text-zinc-500">設定項目</h3><div className="mt-2 space-y-1">{selectedExtension.contributions?.settings?.map((item) => <button key={item.id} onClick={() => item.route && navigate(item.route)} className="min-h-11 w-full rounded-xl border border-zinc-200 px-3 text-left text-sm dark:border-zinc-700">{addonLabel(item.label)}</button>)}</div></div>}
          <div><h3 className="text-xs font-semibold text-zinc-500">最近のアクティビティ</h3><div className="mt-2 space-y-1">{(activity ?? []).slice(0, 10).map((item) => <div key={`${item.at}-${item.method}`} className="flex justify-between gap-2 rounded-xl bg-zinc-50 px-3 py-2 text-xs dark:bg-zinc-950"><span className="truncate">{item.method}</span><span className="text-zinc-400">{item.result}</span></div>)}{activity?.length === 0 && <p className="text-xs text-zinc-400">記録はありません</p>}</div></div>
          {selectedExtension.enabled && (selectedExtension.host_capabilities ?? []).some((item) => !selectedExtension.granted_capabilities.includes(item)) && <div data-testid="extension-pending-capabilities" className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">
            <p>{selectedExtension.machine ? "貸している機械の側で、求める権限が増えました。" : "更新で、求める権限が増えました。"}承認するまで、増えた分は使えません: {(selectedExtension.host_capabilities ?? []).filter((item) => !selectedExtension.granted_capabilities.includes(item)).join("、")}</p>
            <button onClick={() => openReview(selectedExtension)} className="mt-2 min-h-11 rounded-xl bg-amber-600 px-4 text-sm font-semibold text-white">増えた権限を確認する</button>
          </div>}
          <div className="flex flex-wrap gap-2"><button onClick={() => void actV2(selectedExtension, "recheck")} disabled={!selectedExtension.enabled} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white disabled:opacity-40">再確認</button>{selectedExtension.enabled && <button onClick={() => askDisableV2(selectedExtension)} className="min-h-11 rounded-xl bg-zinc-100 px-4 text-sm dark:bg-zinc-800">無効化</button>}</div>
        </div>
      </BottomSheet>}
      {stoppingV2 && <ConfirmDialog {...residentStopConfirm(stoppingV2.name)}
        onConfirm={() => { const target = stoppingV2; setStoppingV2(null); void actV2(target, "disable"); }} onClose={() => setStoppingV2(null)} />}
      {removing && <ConfirmDialog title="拡張機能を削除しますか？" message={`AONEXISが管理するmanifestと有効化状態を削除します。外部service本体とdataは削除しません。${residents.has(removing.id) && !extensions?.find((item) => item.id === removing.id)?.machine ? "この拡張機能の常駐も止まります。" : ""}`} confirmLabel="削除する" onConfirm={() => { const target = removing; setRemoving(null); if (target.api === "v1") void actV1(target.id, "uninstall"); else { const extension = extensions?.find((item) => item.id === target.id); if (extension) void actV2(extension, "uninstall"); } }} onClose={() => setRemoving(null)} />}
    </section>
  );
}

/** GPUランタイムの構成表示。何が入っていて、ホスト環境と噛み合っているかを1か所で見せる。 */
function GpuRuntimeDetails({ addon, release }: {
  addon: AddonState;
  release: ReleaseStatus | null;
}) {
  const detail = addon.runtime;
  if (!detail) return null;
  const chip = "rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300";
  return (
    <div className="mt-1.5 space-y-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {detail.runtime === "llama.cpp" ? (
          <>
            {(detail.installed_backends ?? []).map((backend) => (
              <span key={backend} className={backend === detail.active_backend
                ? "rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                : chip}>
                {detail.backend_labels?.[backend] ?? backend}{backend === detail.active_backend ? " · 使用中" : ""}
              </span>
            ))}
            {(detail.installed_backends ?? []).length === 0
              && (detail.selectable_backends ?? []).map((backend) => (
                <span key={backend} className={chip}>{detail.backend_labels?.[backend] ?? backend}（未導入）</span>
              ))}
          </>
        ) : (
          <>
            <span className={chip}>Terminal</span>
            {detail.cli_path && <span className={chip}>{detail.cli_path}</span>}
          </>
        )}
        {release?.update_available && (
          <span className="num rounded bg-accent-100 px-1.5 py-0.5 text-[10px] font-medium text-accent-700 dark:bg-accent-600/20 dark:text-accent-300">
            更新あり: {release.latest_tag}
          </span>
        )}
      </div>
      {detail.warning && (
        <p className="rounded-lg border border-amber-200 bg-amber-50/60 p-2 text-[10px] leading-relaxed text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
          {detail.warning}
        </p>
      )}
      {release?.error && <p className="text-[10px] text-zinc-400">更新確認: {release.error}</p>}
      {release?.note && <p className="text-[10px] text-zinc-400">{release.latest_tag}: {release.note}</p>}
    </div>
  );
}


/** Maya-S アドオンが持つのはエンジン（コード導入・HIPビルド）だけ。
 * モデルのダウンロード・既存GGUFの読み込み・個別設定・ロードは Models 画面で行う。 */
function MayaSPanel({ addon }: { addon: AddonState }) {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const { data: job } = useQuery({
    queryKey: ["maya-s-job", jobId],
    queryFn: () => api<{status: string; error?: string; progress?: {status?: string}}>(`/jobs/${jobId}`),
    enabled: jobId !== null,
    refetchInterval: (q) => q.state.data && !["queued", "running"].includes(q.state.data.status) ? false : 1500,
  });
  useEffect(() => {
    if (!jobId || !job || ["queued", "running"].includes(job.status)) return;
    setJobId(null);
    setBusy(false);
    void qc.invalidateQueries({ queryKey: ["features"] });
    show(job.status === "succeeded" ? "Maya-SのHIPビルドが完了しました" : job.error || "Maya-SのHIPビルドに失敗しました",
      job.status === "succeeded" ? "info" : "error");
  }, [jobId, job?.status]);

  const build = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const started = await api<{job_id: string}>("/features/maya-s/model/build-jobs", { method: "POST", json: {} });
      setJobId(started.job_id);
    } catch (error) {
      show(error instanceof Error ? error.message : "HIPビルドを開始できませんでした", "error");
      setBusy(false);
    }
  };

  const runtime = addon.runtime;
  return <div className="mt-3 space-y-2 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
    <p className="text-xs font-semibold">Maya-S エンジン</p>
    <p className="text-[11px] text-zinc-500">
      {runtime?.running ? "モデル稼働中 · 127.0.0.1:8099"
        : runtime?.configured ? "HIPモデル準備済み・停止中"
        : runtime?.built ? "HIPビルド済み・モデル未準備" : "HIP未ビルド・モデル未準備"}
    </p>
    <p className="text-[11px] text-zinc-500">
      モデルのダウンロード・既存モデルの読み込み・個別設定・ロードは{" "}
      <Link to="/models" className="text-accent-600 underline dark:text-accent-400">Models</Link> で行います。
    </p>
    <button type="button" disabled={busy || runtime?.running} onClick={() => void build()}
      className="min-h-11 rounded-lg border px-3 text-xs disabled:opacity-40">
      {runtime?.built ? "HIPを再ビルド" : "HIPをビルド"}（モデル取得なし）
    </button>
    {jobId && <p className="text-xs text-zinc-500" role="status">
      ジョブ {job?.status ?? "queued"} · {job?.progress?.status || "処理中"}
    </p>}
  </div>;
}

/** アドオン管理: 導入（npmユーザー空間・sudo不要）/有効化/無効化/アンインストールをワンタップで。 */
/** "llama-gpu-b11028" → "b11028", "opencode v2.3.0" → "v2.3.0",
 * "strata 0.2.13.1 (build …)" → "v0.2.13.1". The full string stays in the tooltip. */
function shortVersion(raw: string): string {
  const semver = raw.match(/\bv?(\d+(?:\.\d+){1,3})\b/);
  if (semver) return `v${semver[1]}`;
  const build = raw.match(/\b(b\d{3,})\b/);
  if (build) return build[1];
  return raw.length > 16 ? `${raw.slice(0, 16)}…` : raw;
}

function AddonsSection() {
  const show = useToasts((s) => s.show);
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobKind, setJobKind] = useState<"install" | "update" | "bulk">("install");
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const toggleSelected = (id: string, on: boolean) => setSelected((prev) => {
    const next = new Set(prev);
    if (on) next.add(id); else next.delete(id);
    return next;
  });
  // Which card the running job belongs to: only that card shows progress.
  const [jobAddon, setJobAddon] = useState<string | null>(null);
  const [uninstalling, setUninstalling] = useState<string | null>(null);
  const [reloading, setReloading] = useState(false);
  const { data: addons } = useQuery({
    queryKey: ["features"],
    queryFn: () => api<AddonState[]>("/features"),
    refetchInterval: jobId ? false : 15_000,
  });
  const { data: releases } = useReleaseStatus(addons);
  // 絞り込みは URL（?kind=…）に持つ。ほかの画面から分類へ直接リンクでき、戻るでも保たれる。
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const filter = searchParams.get("kind") ?? "all";
  /** keepHash: #feature-<id> へ移動する途中で絞り込みを外すときだけ、行き先を残す。 */
  const setFilter = (id: string, keepHash = false) => {
    const next = new URLSearchParams(searchParams);
    if (id === "all") next.delete("kind"); else next.set("kind", id);
    const query = next.toString();
    navigate({ search: query ? `?${query}` : "", hash: keepHash ? window.location.hash : "" }, { replace: true });
  };
  // OpenCode の拡張・作業の道具は、導入しただけでは使われない。初期設定の状態を見るために読む。
  const needsWorkflow = (addons ?? []).some((a) => a.installed && OPENCODE_SETUP_KEYS[a.id]);
  const { data: workflow } = useOpenCodeWorkflow(needsWorkflow);
  const pendingSetup = (addon: AddonState) => addon.installed && !addon.error && setupPending(addon.id, workflow);
  // /settings/features#feature-<id>（OpenCode の設定などから来たとき）はそのカードへ移動する。
  const hash = typeof window === "undefined" ? "" : window.location.hash;
  useEffect(() => {
    if (!addons || !hash.startsWith("#feature-")) return;
    // 絞り込みで隠れている札へは、絞り込みを外してから移動する
    if (!document.getElementById(hash.slice(1)) && filter !== "all") { setFilter("all", true); return; }
    const target = document.getElementById(hash.slice(1));
    if (!target) return;
    target.scrollIntoView({ block: "center" });
    target.classList.add("ring-2", "ring-accent-500");
    const timer = window.setTimeout(() => target.classList.remove("ring-2", "ring-accent-500"), 2000);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [addons, hash, filter]);
  const { data: job } = useQuery({
    queryKey: ["feature-job", jobId],
    queryFn: () => api<{
      status: string; error: string; progress?: { status?: string };
      result?: { version?: string; previous_version?: string; installed?: string[]; failed?: { id: string; error: string }[] };
    }>(`/jobs/${jobId}`),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && !["queued", "running"].includes(q.state.data.status) ? false : 1200),
  });
  const jobStatus = job?.status;
  useEffect(() => {
    if (!jobId || !job || !jobStatus || ["queued", "running"].includes(jobStatus)) return;
    setJobId(null);
    if (jobStatus !== "succeeded") {
      show(job.error || (jobKind === "update" ? "更新に失敗しました" : "導入に失敗しました"), "error");
      return;
    }
    qc.invalidateQueries({ queryKey: ["features"] });
    qc.invalidateQueries({ queryKey: ["feature-release-status"] });
    if (jobKind === "bulk") {
      const failed = job.result?.failed ?? [];
      show(failed.length
        ? `${job.result?.installed?.length ?? 0} 件を導入しました。導入できなかったもの: ${failed.map((f) => f.id).join("、")}`
        : `${job.result?.installed?.length ?? 0} 件をまとめて導入しました`, failed.length ? "error" : "info");
      return;
    }
    if (jobKind === "install") {
      show("導入が完了しました。「有効化」で利用を開始できます");
      return;
    }
    const before = job.result?.previous_version?.replace(/^v/, "") ?? "";
    const after = job.result?.version?.replace(/^v/, "") ?? "";
    show(before && after && before !== after
      ? `v${before} から v${after} へ更新しました（起動中のセッションは再起動後に反映）`
      : `すでに最新版です${after ? `（v${after}）` : ""}`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobStatus]);

  /** 有効化/無効化/アンインストール後の反映（ルート再登録）に既存の再読み込み機構を使う。 */
  const reloadPlatform = async () => {
    setReloading(true);
    try {
      await api("/system/platform/reload", { method: "POST" });
      await new Promise((resolve) => window.setTimeout(resolve, 1800));
      const deadline = Date.now() + 60_000;
      while (Date.now() < deadline) {
        try {
          const response = await fetch("/api/v1/health", { cache: "no-store", credentials: "same-origin" });
          if (response.ok) {
            window.location.reload();
            return;
          }
        } catch { /* 再起動中 */ }
        await new Promise((resolve) => window.setTimeout(resolve, 700));
      }
      throw new Error("復帰確認がタイムアウトしました。手動で再読み込みしてください");
    } catch (error) {
      setReloading(false);
      show(error instanceof Error ? error.message : "再読み込みに失敗しました", "error");
    }
  };

  const install = async (addon: AddonState, body: Record<string, unknown> = {}) => {
    try {
      const r = await api<{ job_id: string }>(`/features/${addon.id}/install-jobs`, { method: "POST", json: body });
      setJobKind("install");
      setJobAddon(addon.id);
      setJobId(r.job_id);
    } catch (e) {
      show(e instanceof Error ? e.message : "導入開始に失敗しました", "error");
    }
  };
  const update = async (addon: AddonState) => {
    try {
      const r = await api<{ job_id: string }>(`/features/${addon.id}/update-jobs`, { method: "POST", json: {} });
      setJobKind("update");
      setJobAddon(addon.id);
      setJobId(r.job_id);
    } catch (e) {
      show(e instanceof Error ? e.message : "更新開始に失敗しました", "error");
    }
  };
  const installAll = async (category: string, featureIds: string[]) => {
    try {
      const r = await api<{ job_id: string }>("/features/install-all-jobs", { method: "POST", json: { category, feature_ids: featureIds } });
      setSelected((prev) => new Set([...prev].filter((id) => !featureIds.includes(id))));
      setJobKind("bulk");
      setJobAddon(`category:${category}`);
      setJobId(r.job_id);
    } catch (e) {
      show(e instanceof Error ? e.message : "まとめて導入を始められませんでした", "error");
    }
  };
  const installTier = async (addon: AddonState, tier: ImagegenTier["id"]) => {
    try {
      const r = await api<{ job_id: string }>(`/features/${addon.id}/models/${tier}/install-jobs`, { method: "POST", json: {} });
      setJobKind("install");
      setJobAddon(addon.id);
      setJobId(r.job_id);
    } catch (e) {
      show(e instanceof Error ? e.message : "モデルの取得を始められませんでした", "error");
    }
  };
  const removeTier = async (addon: AddonState, tier: ImagegenTier["id"]) => {
    try {
      await api(`/features/${addon.id}/models/${tier}`, { method: "DELETE" });
      show("モデルを削除しました", "info");
      qc.invalidateQueries({ queryKey: ["features"] });
      qc.invalidateQueries({ queryKey: ["news", "settings"] });
    } catch (e) {
      show(e instanceof Error ? e.message : "モデルを削除できませんでした", "error");
    }
  };
  // 派生（Sly-Radiance など）を切るときは確かめる（公式イメージを消す。登録とモデルのフォルダは残す）
  const [childOff, setChildOff] = useState<AddonState | null>(null);
  const act = async (addon: AddonState, action: "enable" | "disable" | "uninstall") => {
    try {
      const r = await api<{ requires_reload?: boolean }>(`/features/${addon.id}/${action}`, { method: "POST", json: {} });
      const label = action === "enable" ? "有効化しました" : action === "disable" ? "無効化しました" : "アンインストールしました";
      show(r.requires_reload ? `${label}。反映のため再読み込みします…` : label, "info");
      qc.invalidateQueries({ queryKey: ["features"] });
      if (r.requires_reload) await reloadPlatform();
    } catch (e) {
      show(e instanceof Error ? e.message : "操作に失敗しました", "error");
    }
  };

  // 止まっては困る常駐は、無効化で止まる。1 回押しただけで止めない（確かめる）
  const [stopping, setStopping] = useState<AddonState | null>(null);
  const askDisable = (addon: AddonState) => {
    if (addon.keep_running || addon.service) setStopping(addon);
    else void act(addon, "disable");
  };

  const btn = "min-h-10 rounded-xl px-3.5 text-xs font-medium";
  const busy = jobId !== null || reloading;
  const requiresName = (addon: AddonState) => (addons ?? []).find((a) => a.id === addon.requires)?.name ?? addon.requires;
  const mine = (addon: AddonState) => jobId !== null && jobAddon === addon.id;
  /** 導入・更新できない理由。札の本文の下に出す（未導入の llama.cpp は、最新の版に Mac 用があるかも見る）。 */
  const hostNote = (addon: AddonState) => addon.host_note || (!addon.installed ? releases?.[addon.id]?.note : undefined);
  const statusLine = (addon: AddonState) =>
    addon.host_note && !addon.available ? addon.summary
      : addon.outside && addon.error ? addon.error
      : addon.outside && !addon.enabled ? "登録済み（無効）— 「拡張機能」で有効にできます"
      : addon.installed && addon.service?.alert ? residentAlertLine(addon.service)
      : addon.installed && addon.error ? `修復が必要: ${addon.error}`
      : addon.installed && !addon.requested_enabled && addon.service?.unverified ? RESIDENT_UNVERIFIED_LINE
      : addon.enabled && addon.service?.pending_strong ? RESIDENT_PENDING_LINE
      : addon.enabled && pendingSetup(addon) ? "導入済み — 初期設定がまだです（「OpenCode の設定」で開発ワークフローを確認）"
      : addon.enabled ? addon.summary
      : addon.kind === "release-bundle" && addon.installed && addon.requested_enabled ? "導入済み — サービスの復旧が必要です"
      : addon.installed ? "導入済み（無効）— 有効化すると使えます"
      : addon.available ? addon.summary
      : addon.kind === "cpu-llm" ? "導入できません"
      : addon.kind === "pip" || addon.kind === "python-lib" ? "python3が見つかりません" : "npmが見つかりません。Node.jsの導入が必要です";
  /** その時に必要な操作だけを1つ前に出す。残りは「詳細」に入れる。 */
  const primary = (addon: AddonState) => {
    // 外で動かしている物は、ここでは操作しない（右下の「拡張機能で管理」から）
    if (addon.outside) return null;
    // 導入・更新できないものは理由だけを出す（入っている物の有効化は残す）
    if (hostNote(addon) && !(addon.available && addon.installed && addon.route_gated && !addon.enabled)) return null;
    if (addon.kind === "system-packages") {
      // sudo が要るのでボタンでは入れられない。足りないものだけのコマンドをコピーさせる
      return addon.installed || !addon.install_command ? null : (
        <button onClick={() => void writeClipboard(addon.install_command ?? "").then((ok) => show(ok ? "導入のコマンドをコピーしました。ターミナルで実行してください" : "コピーできませんでした", ok ? "info" : "error"))}
          className={`${btn} border border-zinc-200 text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800`}>
          コマンドをコピー
        </button>
      );
    }
    if (addon.kind === "system-browser") {
      return addon.installed ? null : <span className="text-xs text-zinc-500">Chrome が見つかりません</span>;
    }
    // Android SDK は、ライセンスへの同意が要るので、カードの下の専用の欄から導入する
    if (addon.kind === "android-sdk") return null;
    if (!addon.installed) {
      return <button onClick={() => void install(addon)} disabled={!addon.available || busy || addon.requires_installed === false}
        title={addon.requires_installed === false ? `先に ${requiresName(addon)} を導入してください` : undefined}
        className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>
        {mine(addon) && jobKind === "install" ? "導入中…" : addon.kind === "gpu-runtime" ? "セットアップ" : "導入"}
      </button>;
    }
    if (addon.error && !addon.route_gated) {
      // Installed but broken, with no enable switch: reinstalling is the way out.
      return <button onClick={() => void install(addon)} disabled={busy}
        className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>
        {mine(addon) && jobKind === "install" ? "再導入中…" : "再導入"}
      </button>;
    }
    const alert = residentAlert(addon.service);
    if (alert) {
      // 要対応の案内に書いたボタンを、そのまま前に出す（畳んだ中を探させない）
      return <span className="flex flex-col items-stretch gap-1.5">
        {alert.start && <button data-feature-start onClick={() => void act(addon, "enable")} disabled={busy}
          className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>{RESIDENT_START_LABEL}</button>}
        {alert.stop && <button data-feature-stop onClick={() => askDisable(addon)} disabled={busy}
          className={`${btn} ${alert.start ? "border border-zinc-200 text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800" : "bg-amber-600 text-white hover:bg-amber-700"} disabled:opacity-40`}>{RESIDENT_STOP_LABEL}</button>}
      </span>;
    }
    if (!addon.enabled && addon.route_gated) {
      return <button onClick={() => void act(addon, "enable")} disabled={busy}
        className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>
        {addon.kind === "release-bundle" && addon.requested_enabled ? "起動して復旧" : "有効化"}
      </button>;
    }
    if (addon.kind === "box-playwright") {
      // 無効のときだけ前へ出す（更新・無効化はカードの下の欄）
      return addon.enabled ? null : <button onClick={() => void act(addon, "enable")} disabled={busy}
        className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>有効化</button>;
    }
    if (addon.managed && releases?.[addon.id]?.update_available) {
      return <button onClick={() => void update(addon)} disabled={busy}
        className={`${btn} bg-accent-600 text-white hover:bg-accent-700 disabled:opacity-40`}>
        {mine(addon) && jobKind === "update" ? "更新中…" : "更新する"}
      </button>;
    }
    return null;
  };
  // 用途で分ける（導入の仕組みではなく、利用者から見た使い道）。各分類の中は
  // 利用中 → 導入済み（無効）→ 導入できる、の順。OpenCode 本体は拡張より先に置く。
  const rank = (a: AddonState) => (a.id === "opencode-v2" ? -1 : a.enabled ? 0 : a.installed ? 1 : a.host_note ? 3 : 2);
  const cards = (addons ?? []).filter((a) => !a.parent);
  const childrenOf = (addon: AddonState) => (addons ?? []).filter((child) => child.parent === addon.id && (!child.host_note || child.installed));
  /** 札の状態: 要対応（修復・復旧・初期設定）／利用中／切（導入済み）／未導入。派生（Sly-Radiance）の不調は親の札に出す。 */
  const attention = (a: AddonState) => featureBroken(a) || pendingSetup(a) || childrenOf(a).some(featureBroken);
  const hasUpdateFor = (a: AddonState) => !!releases?.[a.id]?.update_available || childrenOf(a).some((c) => !!releases?.[c.id]?.update_available);
  const counts = {
    all: cards.length,
    on: cards.filter((a) => a.enabled).length,
    updates: cards.filter(hasUpdateFor).length,
    attention: cards.filter(attention).length,
  };
  const kindKeys = FEATURE_CATEGORIES.map(([key]) => key);
  const shownCard = (a: AddonState) => filter === "on" ? a.enabled : filter === "updates" ? hasUpdateFor(a) : filter === "attention" ? attention(a)
    : kindKeys.includes(filter) ? (a.category ?? "tools") === filter : true;
  const inKind = (key: string) => cards.filter((a) => (a.category ?? "tools") === key);
  const groups: [string, string, AddonState[], string][] = FEATURE_CATEGORIES.map(([key, title, description]) => [
    title, description,
    inKind(key).filter(shownCard).sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name, "ja")),
    key,
  ]);
  const chip = (id: string, label: string, count: number, tone: "plain" | "amber" | "accent" = "plain") => (
    <button key={id} type="button" aria-pressed={filter === id} data-feature-filter={id} onClick={() => setFilter(filter === id && id !== "all" ? "all" : id)}
      className={`inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors ${filter === id
        ? "border-accent-500/50 bg-accent-50 text-accent-700 dark:border-accent-500/40 dark:bg-accent-600/15 dark:text-accent-300"
        : "border-zinc-200 text-zinc-600 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800"}`}>
      {tone === "amber" && <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-amber-500" />}
      {tone === "accent" && <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-accent-500" />}
      {label}<span className="num font-normal text-zinc-400">{count}</span>
    </button>
  );
  const bulkable = (items: AddonState[]) => items.filter((a) => !a.installed && a.available && BULK_KINDS.includes(a.kind)
    && a.requires_installed !== false);
  const canPick = (addon: AddonState) => !addon.installed && addon.available && BULK_KINDS.includes(addon.kind);
  return (
    <section className="rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5">
      <h2 className="sr-only">オプション機能</h2>
      {childOff && (
        <ConfirmDialog
          title={`${childOff.name} を使わないようにしますか？`}
          message="公式イメージ（約 6.6GB）を消します。登録したモデルとモデルのフォルダ・組み立て済みの部品は残ります。もう一度入れると取得し直します。"
          confirmLabel="使わない"
          onConfirm={() => { const target = childOff; setChildOff(null); void act(target, "uninstall"); }}
          onClose={() => setChildOff(null)}
        />
      )}
      {/* 状態と分類で絞る。要対応・更新ありは、あるときだけ出す（あれば常に見える）。 */}
      {!addons && <p className="mb-4 text-xs text-zinc-400" role="status">読み込み中…</p>}
      {addons && <div data-testid="feature-filter" className="mb-4 space-y-2">
        <div role="group" aria-label="状態で絞る" className="flex flex-wrap gap-1.5">
          {chip("all", "すべて", counts.all)}
          {counts.attention > 0 && chip("attention", "要対応", counts.attention, "amber")}
          {counts.updates > 0 && chip("updates", "更新あり", counts.updates, "accent")}
          {chip("on", "利用中", counts.on)}
        </div>
        <div role="group" aria-label="分類で絞る" className="flex flex-wrap gap-1.5">
          {FEATURE_CATEGORIES.filter(([key]) => inKind(key).length > 0).map(([key]) => chip(key, FEATURE_KIND_CHIPS[key] ?? key, inKind(key).length))}
        </div>
      </div>}
      <div className="space-y-5">
        {addons && cards.length > 0 && groups.every(([, , items]) => items.length === 0) && (
          <p data-testid="feature-filter-empty" className="rounded-xl bg-zinc-50 px-3 py-4 text-center text-xs text-zinc-500 dark:bg-zinc-800/50">
            当てはまる機能はありません。<button type="button" onClick={() => setFilter("all")} className="min-h-9 px-1 text-accent-600 underline dark:text-accent-400">すべて表示</button>
          </p>
        )}
        {groups.filter(([, , items]) => items.length > 0).map(([title, description, items, key]) => (
          <div key={title}>
            <div className="flex flex-wrap items-center gap-x-2">
              <h3 className="flex min-w-[12rem] flex-1 flex-wrap items-baseline gap-x-2 text-xs font-semibold text-zinc-600 dark:text-zinc-300">
                {title}
                <span className="num font-normal text-zinc-400">利用中 {inKind(key).filter((a) => a.enabled).length} / {inKind(key).length}</span>
              </h3>
              {bulkable(items).length > 0 && (() => {
                const picks = bulkable(items).filter((a) => selected.has(a.id)).map((a) => a.id);
                const all = bulkable(items).length === picks.length;
                return (
                  <span className="ml-auto flex items-center gap-1">
                    <button onClick={() => bulkable(items).forEach((a) => toggleSelected(a.id, !all))} disabled={busy}
                      className="min-h-9 rounded-lg px-2 text-xs text-zinc-500 hover:bg-zinc-100 disabled:opacity-40 dark:hover:bg-zinc-800">
                      {all ? "選択を外す" : "すべて選ぶ"}
                    </button>
                    <button onClick={() => void installAll(key, picks)} disabled={busy || picks.length === 0}
                      className="min-h-9 rounded-lg bg-accent-600 px-2.5 text-xs font-medium text-white hover:bg-accent-700 disabled:opacity-40">
                      {jobAddon === `category:${key}` && jobId ? "導入中…" : `選んだものを導入（${picks.length}）`}
                    </button>
                  </span>
                );
              })()}
            </div>
            <p className="mb-2 text-[11px] text-zinc-400">{description}</p>
            {jobAddon === `category:${key}` && jobId && (
              <p className="mb-2 animate-pulse text-[11px] text-zinc-400">{job?.progress?.status || "まとめて導入中…"} — サーバー側で実行中。この画面を閉じても継続します</p>
            )}
            {key === "search" && (
              <div className="mb-2 flex items-center gap-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-semibold">公開データの取得先（特許・論文）</p>
                  <p className="text-xs text-zinc-500">EPO OPS・USPTO ODP・特許庁（JPO）のキーは Settings の「API キー」でまとめて設定します</p>
                </div>
                <Link to="/settings/keys"
                  className={`${btn} inline-flex shrink-0 items-center border border-zinc-200 text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800`}>API キーへ</Link>
              </div>
            )}
            <div className="space-y-2">
              {items.map((addon) => {
                const hasUpdate = releases?.[addon.id]?.update_available;
                const settingsLink = featureSettingsLink(addon);
                return (
                  <div id={`feature-${addon.id}`} key={addon.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-700">
                    <div className="flex items-center gap-3">
                      {canPick(addon) && (
                        <input type="checkbox" className="h-5 w-5 shrink-0 accent-accent-600" checked={selected.has(addon.id)}
                          disabled={busy || addon.requires_installed === false} aria-label={`${addon.name} を選ぶ`}
                          onChange={(e) => toggleSelected(addon.id, e.target.checked)} />
                      )}
                      <div className="min-w-0 flex-1">
                        <p className="flex flex-wrap items-center gap-x-2 text-sm font-semibold">
                          {addon.name}
                          {addon.version && <span className="num text-[11px] font-normal text-zinc-500" title={addon.version}>{shortVersion(addon.version)}</span>}
                          {/* 状態は言葉で出す（色だけに頼らない）。要対応は常に出す。 */}
                          <span data-feature-state={attention(addon) ? "attention" : addon.enabled ? "on" : addon.installed ? "off" : "none"} className="contents">
                            {attention(addon) ? <AttentionMark />
                              : addon.enabled ? <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"><span aria-hidden className="h-1.5 w-1.5 rounded-full bg-emerald-500" />利用中</span>
                              : addon.installed ? <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">切</span>
                              : null /* 未導入は右の「導入」のボタンが示す（札を増やさない） */}
                          </span>
                          {hasUpdate && <span className="rounded bg-accent-50 px-1.5 py-0.5 text-[10px] font-medium text-accent-700 dark:bg-accent-600/15 dark:text-accent-300">更新あり</span>}
                          {addon.preview && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:bg-amber-500/10 dark:text-amber-300">PREVIEW</span>}
                        </p>
                        {/* 要対応の案内と「まだ確かめていない」は、途中で切らない（押すボタンの名前が文の終わりにある） */}
                        <p className={`${addon.service?.alert || addon.service?.unverified || addon.service?.pending_strong ? "" : "line-clamp-2 "}text-xs text-zinc-500`}>
                          <span className={addon.installed && addon.error ? "text-red-600 dark:text-red-400" : undefined}>{statusLine(addon)}</span>
                          {addon.error && !addon.installed && <span className="text-red-600 dark:text-red-400"> · {addon.error}</span>}
                          {addon.requires_installed === false && ` · 先に ${requiresName(addon)} の導入が必要です`}
                        </p>
                        {hostNote(addon) && <p data-testid="feature-host-note" className="mt-0.5 text-xs text-zinc-500">{hostNote(addon)}</p>}
                      </div>
                      <div className="shrink-0">{primary(addon)}</div>
                    </div>
                    {childrenOf(addon).map((child) => (
                      <div key={child.id} id={`feature-${child.id}`} data-feature-child={child.id}
                        className="mt-2 rounded-lg bg-zinc-50 px-3 py-2 dark:bg-zinc-800/50">
                        <div className="flex items-center gap-3">
                          <div className="min-w-0 flex-1">
                            <p className="flex flex-wrap items-center gap-x-2 text-xs font-semibold">
                              {child.name}
                              {child.version && <span className="num text-[11px] font-normal text-zinc-500">{shortVersion(child.version)}</span>}
                            </p>
                            <p className="line-clamp-2 text-[11px] text-zinc-500">
                              {mine(child) ? "準備中…（公式イメージを取得しています）" : child.installed ? "使う（Models の＋で Radiance を選ぶと切り替えられます）" : child.summary}
                            </p>
                          </div>
                          <button
                            type="button"
                            role="switch"
                            aria-checked={child.installed}
                            aria-label={`${child.name} を使う`}
                            disabled={busy || (!child.installed && !child.available)}
                            onClick={() => (child.installed ? setChildOff(child) : void install(child))}
                            className="flex min-h-11 shrink-0 items-center disabled:opacity-40"
                          >
                            <span className={`relative h-6 w-11 rounded-full transition ${child.installed ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700"}`}>
                              <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${child.installed ? "left-[22px]" : "left-0.5"}`} />
                            </span>
                          </button>
                        </div>
                        {child.installed && child.kind === "gpu-runtime" && (
                          <details className="group mt-1">
                            <summary className="flex min-h-9 cursor-pointer list-none items-center gap-1 text-[11px] text-zinc-500">
                              <IconChevronRight className="transition-transform group-open:rotate-90" /> {child.name} の詳細と操作
                            </summary>
                            <div className="mt-1"><GpuRuntimeDetails addon={child} release={releases?.[child.id] ?? null} /></div>
                          </details>
                        )}
                      </div>
                    ))}
                    {addon.kind === "lean-toolchain" && addon.lean_toolchain && !addon.host_note && (
                      <p data-testid="lean-toolchain-info" className="mt-2 break-all rounded-lg bg-zinc-50 p-3 text-xs text-zinc-600 dark:bg-zinc-800/50 dark:text-zinc-300">
                        {addon.lean_toolchain.installed
                          ? `入っている版: Lean ${addon.lean_toolchain.version}（${(addon.lean_toolchain.size_bytes / 1024 ** 3).toFixed(1)}GB）`
                          : `Lean ${addon.lean_toolchain.catalog_version} を公式の GitHub Release から取得します（約 0.6GB・展開後は約 3.2GB）。「導入」を押したときだけ通信します。`}
                        <span className="block font-mono text-[11px] text-zinc-400">{addon.lean_toolchain.root}</span>
                      </p>
                    )}
                    {addon.kind === "android-sdk" && addon.android_sdk && !addon.host_note && (
                      <AndroidSdkPanel detail={addon.android_sdk} busy={busy || mine(addon)} installing={mine(addon) && jobKind === "install"}
                        onInstall={(body) => void install(addon, body)} />
                    )}
                    {addon.kind === "box-playwright" && addon.installed && addon.box_playwright && !addon.host_note && (
                      <BoxPlaywrightPanel detail={addon.box_playwright} busy={busy || mine(addon)} updating={mine(addon) && jobKind === "update"}
                        onUpdate={() => void update(addon)} onToggle={(on) => void act(addon, on ? "enable" : "disable")} />
                    )}
                    {addon.kind === "system-packages" && !addon.installed && addon.install_command && !addon.host_note && (
                      <p className="mt-2 break-all rounded-lg bg-zinc-100 px-2 py-1.5 font-mono text-[11px] text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">{addon.install_command}</p>
                    )}
                    {addon.installed && addon.rustxng && <RustxngSettings value={addon.rustxng} />}
                    {addon.outside && settingsLink && (
                      <div className="mt-2 flex min-h-10 flex-wrap items-center justify-between gap-x-3 text-xs text-zinc-500" data-feature-outside={addon.outside}>
                        この画面の外で動かしています
                        <Link to={settingsLink.to} className="flex min-h-10 items-center gap-1 font-medium text-accent-600 hover:underline dark:text-accent-400">
                          {settingsLink.label}<IconChevronRight className="shrink-0" />
                        </Link>
                      </div>
                    )}
                    {addon.installed && !addon.outside && (
                      <div className="relative">
                      {/* その機能の設定が別の画面にあるときの入口（PC は「詳細と操作」の行の右、携帯はその上の 1 行）。 */}
                      {settingsLink && (
                        <Link to={settingsLink.to} state={addon.category === "opencode" && addon.id !== "opencode-v2" ? { anchor: "#dev-workflow" } : null} data-feature-settings={addon.id}
                          className="mt-2 flex min-h-10 items-center gap-1 text-xs font-medium text-accent-600 hover:underline dark:text-accent-400 sm:absolute sm:right-0 sm:top-0 sm:mt-0 sm:min-h-9">
                          {settingsLink.label}<IconChevronRight className="shrink-0" />
                        </Link>
                      )}
                      <details className="group mt-2">
                        <summary className="flex min-h-9 cursor-pointer list-none items-center gap-1 text-xs text-zinc-500 hover:text-zinc-700 dark:hover:text-zinc-300">
                          <IconChevronRight className="transition-transform group-open:rotate-90" /> 詳細と操作
                        </summary>
                        <div className="mt-2 space-y-3 border-t border-zinc-100 pt-3 dark:border-zinc-800">
                          {addon.preview && <p className="text-[11px] text-amber-700 dark:text-amber-300">PREVIEW — release署名またはcatalog digest固定前</p>}
                          {addon.kind === "gpu-runtime" && <GpuRuntimeDetails addon={addon} release={releases?.[addon.id] ?? null} />}
                          {addon.id === "maya-s" && !addon.host_note && <MayaSPanel addon={addon} />}
                          {addon.id === "news-imagegen" && addon.model_tiers && (
                            <ImagegenTierList tiers={addon.model_tiers} busy={busy} onInstall={(t) => void installTier(addon, t)} onRemove={(t) => void removeTier(addon, t)} />
                          )}
                          {addon.kind === "cpu-llm" && (
                            <p className="text-[11px] text-zinc-500" data-testid="cpu-llm-detail">
                              モデル: Gemma 4 E2B（Q4_0・版固定）· <span className="break-all font-mono">{addon.executable}</span><br />
                              下ごしらえの間だけ llama.cpp で起動し（GPU は使いません）、終わったら止めます。設定 → ニュースで「使うモデル」に選べます。
                              {addon.error && <span className="block text-amber-700 dark:text-amber-400">{addon.error}</span>}
                            </p>
                          )}
                          {addon.kind === "playwright-browsers" && (
                            <ul className="space-y-1 text-[11px] text-zinc-500">
                              {(addon.components ?? []).map((c) => (
                                <li key={c.id} className="break-all">
                                  <span className="font-medium text-zinc-600 dark:text-zinc-300">{c.label}</span>
                                  {c.applicable ? ` — ${c.present.length > 0 ? c.present.join("・") : "未導入"}${c.missing.length > 0 ? `（足りない: ${c.missing.join("・")}）` : ""}` : " — 対象の Playwright が未導入のため飛ばします"}
                                  <span className="block font-mono text-zinc-400">{c.store}</span>
                                </li>
                              ))}
                            </ul>
                          )}
                          {addon.pinned && <p className="text-[11px] text-zinc-500">版は {addon.pinned} に固定し、SHA-256 が合う物だけを入れます。自動の更新では取りに行きません。</p>}
                          {addon.keep_running && <p className="text-[11px] text-zinc-500" data-feature-keep-running>止まっては困る常駐なので、毎日の自動更新では更新しません（更新の間は止まります）。更新は「更新」を押したときだけ行います。</p>}
                          <div className="flex flex-wrap gap-1.5">
                            {/* 音声エンジン（Supertonic 3）は上流が開発終了。更新は無く、保管庫の版を使う */}
                            {addon.kind === "speech-engine" && !addon.host_note && (
                              <p className="text-[11px] text-zinc-500">
                                開発が終了しているため更新はありません。使うエンジンの選択と試し聞きは{" "}
                                <Link to="/models?tab=speech" className="text-accent-600 underline dark:text-accent-400">Models の TTS / ASR</Link>。
                                アンインストールしても保管庫（ソース・重み）は残ります。
                              </p>
                            )}
                            {addon.managed && !hasUpdate && !addon.host_note && !releases?.[addon.id]?.note && addon.kind !== "speech-engine" && addon.kind !== "box-playwright" && !(addon.pinned && addon.pinned === addon.version) && (
                              <button onClick={() => void update(addon)} disabled={busy}
                                title={addon.kind === "gpu-runtime" ? `${addon.repo ?? "配布元"} の最新リリースへ更新します` : ["pip", "python-lib"].includes(addon.kind) ? "PyPI の最新版へ更新します"
                                  : addon.pinned ? `固定している ${addon.pinned} へそろえます`
                                  : addon.kind === "managed-script" ? "配布元の最新のソースへ更新します"
                                  : addon.kind === "android-sdk" ? "入れてある SDK の部品を sdkmanager --update で更新します"
                                  : "npmの最新版へ更新します"}
                                className={`${btn} border border-zinc-200 text-zinc-700 hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-700 dark:text-zinc-300 dark:hover:bg-zinc-800`}>
                                {mine(addon) && jobKind === "update" ? "更新中…" : "更新"}
                              </button>
                            )}
                            {/* 起動に失敗し続ける物・切なのに動いている物も、ここから止められる */}
                            {(addon.enabled || (addon.installed && addon.requested_enabled) || addon.service?.running || addon.service?.autostart || addon.service?.alert === "state_unreadable") && addon.route_gated && (
                              <button onClick={() => askDisable(addon)} disabled={busy}
                                className={`${btn} bg-zinc-100 text-zinc-700 hover:bg-zinc-200 disabled:opacity-40 dark:bg-zinc-800 dark:text-zinc-300`}>無効化</button>
                            )}
                            {/* llama.cpp は登録済みモデル全部の土台なので、アドオン画面からは消させない。 */}
                            {addon.id !== "llama-cpp" && !(addon.host_note && addon.kind === "npm-global") && !["managed-script", "system-browser", "playwright-browsers", "system-packages"].includes(addon.kind) && (
                              <button onClick={() => setUninstalling(addon.id)} disabled={busy}
                                className={`${btn} text-red-600 hover:bg-red-50 disabled:opacity-40 dark:hover:bg-red-950/40`}>アンインストール</button>
                            )}
                          </div>
                        </div>
                      </details>
                      </div>
                    )}
                    {mine(addon) && (
                      <p className="mt-2 animate-pulse text-[11px] text-zinc-400">
                        {job?.progress?.status || (jobKind === "update" ? "更新中…" : "導入中…")} — サーバー側で実行中。この画面を閉じても継続します
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        ))}
        {addons?.length === 0 && <p className="text-xs text-zinc-400">利用可能なオプション機能はありません</p>}
      </div>
      {/* 毎日の自動更新は、たまにしか触らないので一覧の下へ（一覧をすぐ見せる）。 */}
      <div className="mt-5 border-t border-zinc-100 pt-4 dark:border-zinc-800">
        <FeatureAutoUpdate busy={busy} />
        <p className="mt-2 text-[11px] text-zinc-400">導入はユーザー領域へのインストールで、パスワードは不要です。</p>
      </div>
      {reloading && (
        <p className="mt-3 animate-pulse rounded-xl bg-accent-50 px-3 py-2 text-xs text-accent-700 dark:bg-accent-600/10 dark:text-accent-300">
          AONEXISを再読み込みして反映しています…
        </p>
      )}
      {stopping && (
        <ConfirmDialog {...residentStopConfirm(stopping.name)}
          onConfirm={() => { const target = stopping; setStopping(null); void act(target, "disable"); }}
          onClose={() => setStopping(null)} />
      )}
      {uninstalling && (
        <ConfirmDialog
          title={`${(addons ?? []).find((a) => a.id === uninstalling)?.name ?? "オプション機能"} をアンインストールしますか？`}
          message="AONEXISが導入したランタイム一式（管理領域）だけを削除します。PATH上の外部インストールと個人設定には触れません。"
          confirmLabel="アンインストールする"
          onConfirm={() => {
            const target = (addons ?? []).find((a) => a.id === uninstalling);
            setUninstalling(null);
            if (target) void act(target, "uninstall");
          }}
          onClose={() => setUninstalling(null)}
        />
      )}
    </section>
  );
}
