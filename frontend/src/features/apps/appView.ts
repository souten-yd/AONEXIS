/** Apps の一覧（携帯・1360px 未満）と PC の机（AppsDesk）が共に使う、表示の決まり。 */
import { formatBytes, formatUptime } from "../../lib/format";
import type { ManagedApp } from "../../types";

export function formatStartedAt(value: string | null): string {
  if (!value) return "開始日時 —";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "開始日時 —";
  const now = new Date();
  const includeYear = date.getFullYear() !== now.getFullYear();
  return `開始 ${new Intl.DateTimeFormat("ja-JP", {
    ...(includeYear ? { year: "numeric" as const } : {}),
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date)}`;
}

export function canRunSystemdAction(app: ManagedApp, action: "start" | "stop" | "restart" | "kill"): boolean {
  return app.systemd_scope !== "system" || (app.systemd_actions ?? []).includes(action);
}

/** 詳細に並べる「名前: 値」。 */
export function appFacts(app: ManagedApp): [string, string][] {
  const isUrl = app.application_type === "url_shortcut";
  return [
    ["種類", app.application_type],
    ...(isUrl ? ([["URL", app.url ?? "—"]] as [string, string][]) : []),
    ["状態", app.runtime.status],
    ["PID", app.runtime.pid?.toString() ?? "—"],
    ["稼働時間", formatUptime(app.runtime.uptime_seconds)],
    ["CPU", app.runtime.cpu_percent != null ? `${app.runtime.cpu_percent.toFixed(1)}%` : "—"],
    ["RAM", app.runtime.memory_bytes != null ? formatBytes(app.runtime.memory_bytes) : "—"],
    ["GPU", app.runtime.gpu_percent != null ? `${app.runtime.gpu_percent.toFixed(1)}%` : "N/A"],
    ["VRAM", app.runtime.vram_bytes != null ? formatBytes(app.runtime.vram_bytes) : "N/A"],
    ["再起動回数", String(app.runtime.restart_count)],
    ["ユニット", app.systemd_unit_name || "—"],
    ...(app.application_type === "systemd_service" ? ([["scope", app.systemd_scope]] as [string, string][]) : []),
    ["Python", app.python_path ?? "—"],
    ["スクリプト", app.script_path ?? app.executable_path ?? "—"],
    ["作業ディレクトリ", app.working_directory ?? "—"],
    ["引数", app.arguments.join(" ") || "—"],
    ["自動起動", app.auto_start ? "有効" : "無効"],
    ["再起動ポリシー", app.restart_policy],
    ["ヘルスチェック", app.health_check.type === "none" ? "未設定" : app.health_check.type],
    ...(app.runtime.health ? ([["確認結果", `${app.runtime.health.ok ? "正常" : "異常"} · ${app.runtime.health.message}`]] as [string, string][]) : []),
    ...(!isUrl
      ? ([
          ["Web ポート", app.web_port != null ? String(app.web_port) : "—"],
          ["待受ポート", (app.runtime.listening_ports ?? []).join(", ") || "—"],
        ] as [string, string][])
      : []),
  ];
}
