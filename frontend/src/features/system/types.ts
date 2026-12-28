/** System の画面の型（携帯の並びと PC の盤で同じ物を使う） */
export interface DiskInfo {
  device: string;
  mountpoint: string;
  fstype: string;
  total: number;
  used: number;
  percent: number;
  io_wait_percent: number | null;
  physical_device: string | null;
  read_bps: number | null;
  write_bps: number | null;
  temperature_c: number | null;
  temperature_sensor: string | null;
  smart_status: "passed" | "failed" | "unknown" | "unavailable";
  smart_available: boolean;
}

export interface NetInfo {
  interface: string;
  ips: string[];
  is_up: boolean;
  speed_mbps: number | null;
  bytes_recv: number;
  bytes_sent: number;
}

export interface ProcInfo {
  pid: number;
  name: string;
  username: string;
  cpu_percent: number;
  memory_bytes: number;
}

export interface SelfStatus {
  watchdog_enabled: boolean;
  checks: Record<string, { ok: boolean; detail: string }>;
  maintenance: { last_run_at: string | null; last_results: Record<string, { ok: boolean }> };
}

export const CHECK_LABELS: Record<string, string> = {
  database: "データベース",
  metrics_collector: "メトリクス収集",
  workflow_scheduler: "スケジューラー",
};

