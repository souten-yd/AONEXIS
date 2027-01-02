/** ホームで使う小さな線のアイコン（見本 docs/ui-mock-home の symbol と同じ形）。 */
const PATHS: Record<string, string> = {
  check: "M5 12.5l4.5 4.5L19 7.5",
  alert: "M12 4l9 16H3zM12 10v4.5M12 17.5v.01",
  fan: "M12 9.8c0-3.2 1.6-5 3.4-5 1.5 0 2.4 1.2 2.4 2.4 0 1.9-2.6 2.6-5.8 2.6zM12 14.2c0 3.2-1.6 5-3.4 5-1.5 0-2.4-1.2-2.4-2.4 0-1.9 2.6-2.6 5.8-2.6zM9.8 12c-3.2 0-5-1.6-5-3.4 0-1.5 1.2-2.4 2.4-2.4 1.9 0 2.6 2.6 2.6 5.8zM14.2 12c3.2 0 5 1.6 5 3.4 0 1.5-1.2 2.4-2.4 2.4-1.9 0-2.6-2.6-2.6-5.8z",
  bolt: "M13 3L5 13.5h6L10 21l8-10.5h-6z",
  image: "M3 5h18v14H3zM4 17l5-4.5 4 3.5 3-2.5 4 3.5M8.5 8.4v.01",
  music: "M9 18V6l10-2v12M6.5 15.5v5M16.5 13.5v5",
  cloud: "M7 18a4 4 0 0 1-.5-8 5.5 5.5 0 0 1 10.6-1A4.5 4.5 0 0 1 17 18z",
  chev: "M9 6l6 6-6 6",
  close: "M6 6l12 12M18 6 6 18",
  chat: "M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-7l-5 4v-4H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z",
  code: "M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14",
  term: "M3 4h18v16H3zM7 10l3 2.5-3 2.5M12.5 15H17",
  chip: "M6 6h12v12H6zM9.5 2.5v3.5M14.5 2.5v3.5M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5",
  book: "M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5zM4 20.5A2.5 2.5 0 0 0 6.5 23H20",
  patent: "M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h5",
  news: "M3 5h15v15H3zM18 9h3v9a2 2 0 0 1-2 2M7 9h7M7 13h7M7 17h4",
  branch: "M6 4v7a5 5 0 0 0 5 5h8M15.5 12l4 4-4 4",
  play: "M8 5.5v13l10.5-6.5z",
  team: "M2.5 19c.6-3 2.8-4.5 5.5-4.5s4.9 1.5 5.5 4.5M15 15c2.6-.3 5 .9 6 4M8 6a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM17 8a2.3 2.3 0 1 0 0 4.6 2.3 2.3 0 0 0 0-4.6z",
};

export type HomeIconName = keyof typeof PATHS;

export function HomeIcon({ name, className, strokeWidth }: { name: HomeIconName; className?: string; strokeWidth?: number }) {
  return <svg viewBox="0 0 24 24" aria-hidden className={className} strokeWidth={strokeWidth}><path d={PATHS[name]} /></svg>;
}
