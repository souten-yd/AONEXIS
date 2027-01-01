import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";

/** 止まっては困る常駐（強く動かし続ける物）の様子。「機能」の一覧（/features）が返す。 */
export type ResidentService = {
  running: boolean;
  autostart: boolean;
  /** 人が見て動く必要がある食い違い。無ければ空。 */
  alert: "" | "running_while_disabled" | "restarting" | "version_mismatch" | "not_registered";
  running_version: string;
  selected_version: string;
};

type Listed = { name: string; installed: boolean; keep_running?: boolean; service?: ResidentService; addon_id?: string };

/** 無効にすると常駐も止まる、と確かめる窓の言葉。「機能」の面・「拡張機能」の面・Add-on の画面で同じ物を使う。 */
export function residentStopConfirm(name: string) {
  return {
    title: `${name} を無効にしますか？`,
    message: "無効にすると、この常駐も止まります。もう一度有効にするまで動かず、ログインのときにも起きません。",
    confirmLabel: "無効にして止める",
  };
}

/** 要対応の 1 行（無ければ空）。畳まない所に出す。 */
export function residentAlertLine(service: ResidentService | undefined): string {
  switch (service?.alert) {
    case "running_while_disabled":
      return service.running ? "切なのに、常駐が動いています — 「無効化」で止められます" : "切なのに、ログイン時の起動に残っています — 「無効化」で外せます";
    case "restarting":
      return "常駐が起動を繰り返しています（応答がありません）— 「無効化」で止められます";
    case "version_mismatch":
      return `動いている版（${service.running_version}）が、選ばれている版（${service.selected_version}）と違います — 無効にしてから有効にすると、選ばれている版で動きます`;
    case "not_registered":
      return "ログイン時の起動に入っていません — 「起動して復旧」で入れ直せます";
    default:
      return "";
  }
}

/** 無効化で常駐も止まる Add-on の id。設定を変えられる人にだけ問い合わせる（一覧と同じ問い合わせを使い回す）。 */
export function useResidentAddons(enabled: boolean): Set<string> {
  const { data } = useQuery({ queryKey: ["features"], queryFn: () => api<Listed[]>("/features"), enabled, staleTime: 60_000 });
  return new Set((data ?? []).filter((item) => item.installed && item.addon_id && (item.keep_running || item.service)).map((item) => item.addon_id as string));
}
