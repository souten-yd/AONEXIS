/** 最小限のインライン SVG アイコン（依存追加を避ける）。 */
import type { SVGProps } from "react";

function Icon({
  children,
  ...props
}: SVGProps<SVGSVGElement> & { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      width="1em"
      height="1em"
      aria-hidden="true"
      {...props}
    >
      {children}
    </svg>
  );
}

export const IconHome = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M3 10.5 12 3l9 7.5" />
    <path d="M5 9.5V21h14V9.5" />
  </Icon>
);
export const IconGrid = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="3" y="3" width="7" height="7" rx="1.5" />
    <rect x="14" y="3" width="7" height="7" rx="1.5" />
    <rect x="3" y="14" width="7" height="7" rx="1.5" />
    <rect x="14" y="14" width="7" height="7" rx="1.5" />
  </Icon>
);
/** 外部から差し込まれた機能（plugin navigation）。Apps の一覧アイコンと
    同じ形を使うと、Media のような plugin が Apps と見分けられなくなる。 */
export const IconPlugin = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M9.5 3.5a2 2 0 1 1 4 0V6h3.2a1.3 1.3 0 0 1 1.3 1.3v3.2h2.5a2 2 0 1 1 0 4H18v3.2a1.3 1.3 0 0 1-1.3 1.3H13.5v-2.5a2 2 0 1 0-4 0V19H6.3A1.3 1.3 0 0 1 5 17.7V7.3A1.3 1.3 0 0 1 6.3 6h3.2Z" />
  </Icon>
);
/** 生成された画像・素材。写真の重なりで「1 枚ではない」ことを示す。 */
export const IconImages = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="7.5" y="3.5" width="13" height="13" rx="2" />
    <circle cx="11.5" cy="7.5" r="1.3" />
    <path d="m20.5 13-3.6-3.6a1.6 1.6 0 0 0-2.3 0L7.5 16.5" />
    <path d="M16.5 20.5h-11a2 2 0 0 1-2-2v-11" />
  </Icon>
);

/** 実験・試作（Project Lab）。コードそのものではなく「試す場所」を表す。 */
export const IconFlask = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M9 2.75h6" />
    <path d="M10 3v6.2L4.9 18a2 2 0 0 0 1.7 3h10.8a2 2 0 0 0 1.7-3L14 9.2V3" />
    <path d="M7.6 14.5h8.8" />
  </Icon>
);

/** 書き出した成果物（App Studio）。Apps の一覧アイコンと役割を分ける。 */
export const IconPackage = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M21 8v8a2 2 0 0 1-1 1.73l-7 4a2 2 0 0 1-2 0l-7-4A2 2 0 0 1 3 16V8a2 2 0 0 1 1-1.73l7-4a2 2 0 0 1 2 0l7 4A2 2 0 0 1 21 8z" />
    <path d="m3.3 7 8.7 5 8.7-5" />
    <path d="M12 22V12" />
  </Icon>
);

export const IconTerminal = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m5 7 5 5-5 5" />
    <path d="M13 17h6" />
  </Icon>
);
export const IconFile = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M6 2h8l4 4v16H6z" />
    <path d="M14 2v4h4" />
  </Icon>
);
export const IconBranch = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="6" cy="5" r="2.2" />
    <circle cx="6" cy="19" r="2.2" />
    <circle cx="18" cy="9" r="2.2" />
    <path d="M6 7.2v9.6M18 11.2c0 3-3 4-6 4.3" />
  </Icon>
);
export const IconChip = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="7" y="7" width="10" height="10" rx="1.5" />
    <path d="M9 3v2M13 3v2M9 19v2M13 19v2M3 9h2M3 13h2M19 9h2M19 13h2" />
  </Icon>
);
/** 腕時計（設定の「時計」） */
export const IconWatch = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="12" cy="12" r="5.5" />
    <path d="M9.2 7.2 9.8 3h4.4l.6 4.2M9.2 16.8l.6 4.2h4.4l.6-4.2M12 9.6V12l1.6 1.2" />
  </Icon>
);
/** ファン（設定の「静かさと電力」） */
export const IconFan = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="12" cy="12" r="1.8" />
    <path d="M12 9.8c0-3.2 1.6-5 3.4-5 1.5 0 2.4 1.2 2.4 2.4 0 1.9-2.6 2.6-5.8 2.6zM12 14.2c0 3.2-1.6 5-3.4 5-1.5 0-2.4-1.2-2.4-2.4 0-1.9 2.6-2.6 5.8-2.6zM9.8 12c-3.2 0-5-1.6-5-3.4 0-1.5 1.2-2.4 2.4-2.4 1.9 0 2.6 2.6 2.6 5.8zM14.2 12c3.2 0 5 1.6 5 3.4 0 1.5-1.2 2.4-2.4 2.4-1.9 0-2.6-2.6-2.6-5.8z" />
  </Icon>
);
/** 新しい版へ（設定の「更新と管理」） */
export const IconUpdate = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3L19.5 9M19.5 4.5V9H15" />
    <path d="M12 15.5v-6m0 0-2.3 2.3M12 9.5l2.3 2.3" />
  </Icon>
);
/** USB 機器（プロジェクトの箱へ渡す機器。＋のメニューと入力欄の札） */
export const IconUsb = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3v15" />
    <path d="m9.5 5.5 2.5-2.5 2.5 2.5" />
    <circle cx="12" cy="19.5" r="1.8" />
    <path d="M12 14.5 7 12V9.5" />
    <rect x="5.6" y="7.2" width="2.8" height="2.6" rx=".4" />
    <path d="M12 12.5 17 10V8.3" />
    <circle cx="17" cy="7" r="1.3" />
  </Icon>
);
export const IconLock = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="5" y="11" width="14" height="9" rx="2" />
    <path d="M8 11V8a4 4 0 0 1 8 0v3M12 15v2" />
  </Icon>
);
export const IconLockOpen = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="5" y="11" width="14" height="9" rx="2" />
    <path d="M8 11V8a4 4 0 0 1 7.5-2M12 15v2" />
  </Icon>
);
export const IconBook = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2z" />
    <path d="M4 5v14" />
  </Icon>
);
export const IconNews = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M5 4h12a2 2 0 0 1 2 2v13a1 1 0 0 1-1 1H6a2 2 0 0 1-2-2V5a1 1 0 0 1 1-1z" />
    <path d="M19 9h2v9a2 2 0 0 1-2 2" />
    <path d="M8 8h7M8 12h7M8 16h4" />
  </Icon>
);
export const IconFolder = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />
  </Icon>
);
export const IconChart = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 20V10" />
    <path d="M10 20V4" />
    <path d="M16 20v-8" />
    <path d="M22 20H2" />
  </Icon>
);
export const IconLogs = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 6h16" />
    <path d="M4 12h10" />
    <path d="M4 18h14" />
  </Icon>
);
export const IconSettings = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.09a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.09a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z" />
  </Icon>
);
export const IconPlay = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M7 4.5v15l12-7.5z" fill="currentColor" stroke="none" />
  </Icon>
);
export const IconTest = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M9 3h6" />
    <path d="M10 3v5l-5 9a2.5 2.5 0 0 0 2.2 3.7h9.6A2.5 2.5 0 0 0 19 17l-5-9V3" />
    <path d="M7.5 15h9" />
  </Icon>
);
export const IconStop = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor" stroke="none" />
  </Icon>
);
export const IconRestart = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M21 12a9 9 0 1 1-2.64-6.36" />
    <path d="M21 3v6h-6" />
  </Icon>
);
export const IconDots = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="5" cy="12" r="1.6" fill="currentColor" stroke="none" />
    <circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none" />
    <circle cx="19" cy="12" r="1.6" fill="currentColor" stroke="none" />
  </Icon>
);
/** 一覧（行）表示。点と線の 3 行。 */
export const IconListRows = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="4.5" cy="6.5" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="4.5" cy="12" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="4.5" cy="17.5" r="1.2" fill="currentColor" stroke="none" />
    <path d="M9 6.5h11M9 12h11M9 17.5h11" />
  </Icon>
);
/** 中身つきのタイル表示（頭の帯と中身の線が見える 2 枚）。 */
export const IconTilesPreview = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="3" y="4" width="8" height="16" rx="1.5" />
    <rect x="13" y="4" width="8" height="16" rx="1.5" />
    <path d="M3 8h8M13 8h8M5.5 11.5h3M5.5 14.5h4M15.5 11.5h3M15.5 14.5h4" />
  </Icon>
);
export const IconMenu = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 7h16M4 12h16M4 17h16" />
  </Icon>
);
/** 新しい会話（紙と鉛筆）。 */
export const IconCompose = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6" />
    <path d="M18.4 3.6a2 2 0 0 1 2.8 2.8L12 15.6 8.5 16.5l.9-3.5 9-9.4z" />
  </Icon>
);
export const IconPlus = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 5v14M5 12h14" />
  </Icon>
);
export const IconPower = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3v9" />
    <path d="M18.4 6.6a9 9 0 1 1-12.8 0" />
  </Icon>
);
export const IconX = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m6 6 12 12M18 6 6 18" />
  </Icon>
);
export const IconChevronLeft = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m15 6-6 6 6 6" />
  </Icon>
);
export const IconSearch = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="11" cy="11" r="7" />
    <path d="m20 20-3.5-3.5" />
  </Icon>
);
export const IconUpload = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 16V4m0 0 4 4m-4-4L8 8" />
    <path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" />
  </Icon>
);
export const IconPause = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="6" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none" />
    <rect x="14" y="5" width="4" height="14" rx="1" fill="currentColor" stroke="none" />
  </Icon>
);
// ＋メニューの OpenCode のモード（ビルド＝金槌・プラン＝クリップボード）と権限（Auto＝早送り。確認は IconPause）。
// 権限の形は旧札で使っていた文字（⏵⏵＝早送り・⏸＝一時停止）と同じ意味（2026-11-22 利用者「文字ではなく
// フラットデザインのアイコンで」。実描画は PlusMenu の PERMISSION_ICONS・PERMISSION_MODES は文字を持たない）。
export const IconHammer = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m15 12-8.373 8.373a1 1 0 1 1-3-3L12 9" />
    <path d="m18 15 4-4" />
    <path d="m21.5 11.5-1.914-1.914A2 2 0 0 1 19 8.172V7l-2.26-2.26a6 6 0 0 0-4.202-1.756L9 2.96l.92.82A6.18 6.18 0 0 1 12 8.4V10l2 2h1.172a2 2 0 0 1 1.414.586L18.5 14.5" />
  </Icon>
);
export const IconClipboardList = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="8" y="2" width="8" height="4" rx="1" ry="1" />
    <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
    <path d="M12 11h4" />
    <path d="M12 16h4" />
    <path d="M8 11h.01" />
    <path d="M8 16h.01" />
  </Icon>
);
export const IconFastForward = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M3.5 5.5v13l8.5-6.5z" fill="currentColor" stroke="none" />
    <path d="M13 5.5v13l8.5-6.5z" fill="currentColor" stroke="none" />
  </Icon>
);
export const IconDownload = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 4v12m0 0 4-4m-4 4-4-4" />
    <path d="M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2" />
  </Icon>
);
export const IconTrash = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 7h16" />
    <path d="M9 7V4h6v3" />
    <path d="M6 7l1 13h10l1-13" />
  </Icon>
);
export const IconLogout = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
    <path d="m16 17 5-5-5-5" />
    <path d="M21 12H9" />
  </Icon>
);
export const IconPaperclip = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m21 11.6-8.5 8.5a5.5 5.5 0 0 1-7.8-7.8l8.8-8.8a3.7 3.7 0 0 1 5.2 5.2l-8.8 8.8a1.85 1.85 0 0 1-2.6-2.6l8.1-8.1" />
  </Icon>
);
export const IconMic = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="9" y="3" width="6" height="11" rx="3" />
    <path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7" />
  </Icon>
);
/** 読み上げ（スピーカー）。マイクと同じ線の太さ・角の丸めで揃える（2026-11-20 利用者「マイクに合わせて」） */
export const IconSpeaker = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" />
    <path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" />
  </Icon>
);
export const IconSpeakerOff = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" />
    <path d="m16 9.5 5 5M21 9.5l-5 5" />
  </Icon>
);
/** 自動（きらめき）。AI アシスタントの「自動判定」 */
export const IconSparkle = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3.5 13.8 9a2 2 0 0 0 1.2 1.2l5.5 1.8-5.5 1.8a2 2 0 0 0-1.2 1.2L12 20.5 10.2 15A2 2 0 0 0 9 13.8L3.5 12 9 10.2A2 2 0 0 0 10.2 9z" />
  </Icon>
);
/** チャット（吹き出し 1 つ） */
export const IconChat = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M20 12.5a7.5 7.5 0 0 1-11 6.6L4 20.5l1.4-4.3A7.5 7.5 0 1 1 20 12.5z" />
  </Icon>
);
/** 会話（吹き出し 2 つ）。会話モード */
export const IconConversation = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M14 9.5V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v4.5a2 2 0 0 0 2 2h1V14l2.8-2.5H12a2 2 0 0 0 2-2z" />
    <path d="M17 8.5h2a2 2 0 0 1 2 2V15a2 2 0 0 1-2 2h-1v2.5L15.2 17H12a2 2 0 0 1-2-2v-.5" />
  </Icon>
);
export const IconSend = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m3 11 18-8-8 18-2.5-7.5z" />
    <path d="M10.5 13.5 21 3" />
  </Icon>
);


/** 音声・音楽（波形）。SonicForge などが "audio" / "music" で名乗る。 */
export const IconAudio = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M3 12h1.5M7 8v8M10.5 5v14M14 9v6M17.5 6.5v11M21 12h-1" />
  </Icon>
);
/** ローソク足（上がっていく 3 本。隣のアイコンと揃うよう線だけで描く）。相場・売買の Add-on が "candlestick" で名乗る。 */
export const IconCandlestick = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M5 10.5V13M5 19v2M12 6.5V9M12 16v2.5M19 3v2M19 12.5V15" />
    <rect x="3" y="13" width="4" height="6" rx="1" />
    <rect x="10" y="9" width="4" height="7" rx="1" />
    <rect x="17" y="5" width="4" height="7.5" rx="1" />
  </Icon>
);
/** 門と、中へ下りる階段。探検・ダンジョンの Add-on が "gate" で名乗る。 */
export const IconGate = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M5 21V10a7 7 0 0 1 14 0v11M3 21h18" />
    <path d="M8.5 21v-3h3v-3h3v-3H19" />
  </Icon>
);
/** 開いた本。 */
export const IconBookOpen = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 6.5C10.3 5 7.8 4.5 3 4.5v13c4.8 0 7.3.5 9 2 1.7-1.5 4.2-2 9-2v-13c-4.8 0-7.3.5-9 2z" />
    <path d="M12 6.5v13" />
  </Icon>
);
/** 特許・権利書類（認証印つきの書面）。 */
export const IconPatent = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h5" />
    <path d="M14 3v4h4M14 3l4 4v3" />
    <path d="M7.5 9h5M7.5 12.5h3" />
    <circle cx="16.5" cy="15" r="3" />
    <path d="m15 17.6-.8 3.9 2.3-1.3 2.3 1.3-.8-3.9" />
  </Icon>
);

/** Add-on が manifest で名乗るアイコン名を、実際の形に対応づける。

    Add-on ごとに分岐しない。名前の空間を 1 つ用意して、そこに載っている
    ものだけを描く。載っていない名前は「差し込まれた機能」の形にする。
    Apps の一覧アイコンには決して落とさない。落ちると、Add-on が Apps と
    同じ形で並び、どちらを押せばよいのか分からなくなる（実測）。 */
const ADDON_ICONS: Record<string, (p: SVGProps<SVGSVGElement>) => JSX.Element> = {
  images: IconImages,
  terminal: IconTerminal,
  chart: IconChart,
  candlestick: IconCandlestick,
  gate: IconGate,
  book: IconBook,
  folder: IconFolder,
  file: IconFile,
  chip: IconChip,
  package: IconPackage,
  flask: IconFlask,
  settings: IconSettings,
  branch: IconBranch,
  mic: IconMic,
  audio: IconAudio,
  music: IconAudio,
  "book-open": IconBookOpen,
  patent: IconPatent,
  home: IconHome,
};

/** AONEXIS の信頼カタログに載る自前 Add-on だけ、AONEXIS 側で形を決める。
    第三者 Add-on の宣言は上書きしない。（PatentBuddy は 2026-11-21 に本体の Patent 画面へ統合して外した） */
const FIRST_PARTY_ICONS: Record<string, string> = {};

export function addonIcon(name?: string | null, addonId?: string | null) {
  const chosen = (addonId && FIRST_PARTY_ICONS[addonId]) || name;
  return (chosen && ADDON_ICONS[chosen]) || IconPlugin;
}

export const IconUser = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="12" cy="8" r="4" />
    <path d="M4 21a8 8 0 0 1 16 0" />
  </Icon>
);

export const IconUsers = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="9" cy="8" r="3.5" />
    <path d="M2.5 20a6.5 6.5 0 0 1 13 0" />
    <path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6.5 6.5 0 0 1 3.5 6" />
  </Icon>
);

export const IconPalette = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.8-.9 1.5-1.9l-.4-1.2a1.7 1.7 0 0 1 1.6-2.2H17a4 4 0 0 0 4-4c0-4.9-4-8.7-9-8.7Z" />
    <circle cx="7.5" cy="11" r="1" />
    <circle cx="10" cy="7" r="1" />
    <circle cx="15" cy="7.5" r="1" />
  </Icon>
);

export const IconBell = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M6 9a6 6 0 1 1 12 0c0 5 2 6.5 2 6.5H4S6 14 6 9Z" />
    <path d="M10 19a2 2 0 0 0 4 0" />
  </Icon>
);

export const IconShield = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3 5 6v5c0 4.5 3 8.2 7 10 4-1.8 7-5.5 7-10V6Z" />
  </Icon>
);

export const IconChevronRight = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m9 6 6 6-6 6" />
  </Icon>
);

export const IconShieldCheck = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3 5 6v5c0 4.5 3 8.2 7 10 4-1.8 7-5.5 7-10V6Z" />
    <path d="m9 12 2.2 2.2L15 10" />
  </Icon>
);

export const IconDatabase = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <ellipse cx="12" cy="6" rx="7" ry="3" />
    <path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6" />
    <path d="M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6" />
  </Icon>
);

export const IconWarning = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="M12 3.5 2.5 20h19Z" />
    <path d="M12 10v4.5" />
    <path d="M12 17.3v.2" />
  </Icon>
);

export const IconBan = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="m5.6 5.6 12.8 12.8" />
  </Icon>
);

export const IconKey = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <circle cx="8" cy="15" r="4" />
    <path d="m10.85 12.15 8.65-8.65M17 6l2 2M15 8l2 2" />
  </Icon>
);

export const IconCopy = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M5 15V6a2 2 0 0 1 2-2h8" />
  </Icon>
);

export const IconCheck = (p: SVGProps<SVGSVGElement>) => (
  <Icon {...p}>
    <path d="m5 12.5 4.5 4.5L19 7.5" />
  </Icon>
);

export const IconChevronDown = (p: SVGProps<SVGSVGElement>) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" width="1em" height="1em" aria-hidden {...p}><path d="M6 9l6 6 6-6" /></svg>
);
