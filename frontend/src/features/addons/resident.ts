import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";

/** 止まっては困る常駐（強く動かし続ける物）の様子。「機能」の一覧（/features）が返す。 */
export type ResidentService = {
  running: boolean;
  autostart: boolean;
  /** 人が見て動く必要がある食い違い。無ければ空。 */
  alert: "" | "running_while_disabled" | "restarting" | "stopped" | "version_mismatch" | "not_registered" | "state_unreadable";
  running_version: string;
  selected_version: string;
  /** 無効のまま導入・更新した版で、まだ動かして確かめていない（有効にすると確かめる）。 */
  unverified?: boolean;
  /** 目録に印があるのに、まだ今までの（弱い）形で動いている。要対応ではない。有効にし直すと強い形になる。 */
  pending_strong?: boolean;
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

/** 無効化の返事が「有効のまま」のときの文。同時の有効化で取り消されることがあり、そのときは常駐も動き続ける。 */
export const STILL_ENABLED = "無効にできませんでした（まだ有効のままです）。もう一度お試しください";

/** 要対応の案内と、そのとき前に出すボタン。文に書いたボタンは、必ずここで出す（文とボタンを 1 か所で決める）。 */
export type ResidentAlert = { line: string; start: boolean; stop: boolean };

export const RESIDENT_START_LABEL = "起動して復旧";
export const RESIDENT_STOP_LABEL = "無効化";

export function residentAlert(service: ResidentService | undefined): ResidentAlert | null {
  switch (service?.alert) {
    case "running_while_disabled":
      return { start: false, stop: true, line: service.running
        ? `切なのに、常駐が動いています — 「${RESIDENT_STOP_LABEL}」で止められます`
        : `切なのに、ログイン時の起動に残っています — 「${RESIDENT_STOP_LABEL}」で外せます` };
    case "restarting":
      return { start: false, stop: true, line: `常駐が起動を繰り返しています（応答がありません）— 「${RESIDENT_STOP_LABEL}」で止められます` };
    case "stopped":
      return { start: true, stop: true, line: `有効なのに、常駐が止まっています — 「${RESIDENT_START_LABEL}」で起こせます（使わないなら「${RESIDENT_STOP_LABEL}」）` };
    case "version_mismatch":
      return { start: false, stop: true, line: `動いている版（${service.running_version}）が、選ばれている版（${service.selected_version}）と違います — 「${RESIDENT_STOP_LABEL}」してから有効にすると、選ばれている版で動きます` };
    case "not_registered":
      return { start: true, stop: false, line: `ログイン時の起動に入っていません — 「${RESIDENT_START_LABEL}」で入れ直せます` };
    case "state_unreadable":
      return { start: false, stop: true, line: `有効か無効かを読めません（拡張機能の登録の状態を読めません）。常駐には触れていません — 止めるなら「${RESIDENT_STOP_LABEL}」` };
    default:
      return null;
  }
}

/** 要対応の 1 行（無ければ空）。畳まない所に出す。 */
export function residentAlertLine(service: ResidentService | undefined): string {
  return residentAlert(service)?.line ?? "";
}

/** 無効のまま導入・更新した版の 1 行（まだ動かして確かめていない）。 */
export const RESIDENT_UNVERIFIED_LINE = "導入済み（無効）— この版は、まだ動かして確かめていません。有効にすると確かめます";

/** 印があるのに弱い形で動いている物の 1 行（要対応ではない。「起動して復旧」では変わらない）。 */
export const RESIDENT_PENDING_LINE = "今までの形で動いています（止まっても、必ずは起き直りません）。強い形は、次に有効にし直したときに効きます";

/** 無効化で常駐も止まる Add-on の id。設定を変えられる人にだけ問い合わせる（一覧と同じ問い合わせを使い回す）。 */
export function useResidentAddons(enabled: boolean): Set<string> {
  const { data } = useQuery({ queryKey: ["features"], queryFn: () => api<Listed[]>("/features"), enabled, staleTime: 60_000 });
  return new Set((data ?? []).filter((item) => item.installed && item.addon_id && (item.keep_running || item.service)).map((item) => item.addon_id as string));
}
