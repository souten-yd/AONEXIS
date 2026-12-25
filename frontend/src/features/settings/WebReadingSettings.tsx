/** Web ページの読み取り: サイトが機械での読み取りを断っているページも読むか（既定は切）。
 *  利用者 2026-12-26「禁止されているところでは規定OFFとして設定を変えられるようにして」。見るのは誰でも、変えられるのは settings.manage だけ。 */
import { Link } from "react-router-dom";
import { ApiError } from "../../api/client";
import { useWebReading } from "../../api/webCollector";
import { useAuth, useToasts } from "../../stores";
import { SettingsCard, settingsHintClass, SwitchRow } from "./primitives";

const LABEL = "機械での読み取りを断っているサイトも読む";

export function WebReadingSettings() {
  const show = useToasts((state) => state.show);
  const canChange = useAuth((state) => state.can)("settings.manage");
  const { settings, save } = useWebReading();
  const hidden = settings.error instanceof ApiError && settings.error.status === 403;      // 見る権限が無い人。失敗ではない
  return (
    <SettingsCard title="Web ページの読み取り" testId="web-reading"
      description="アシスタント・調査・Workflow・ニュースがページの本文を読むときと、ファイルの保存（「URL から保存」など）に効きます。画像の表示・ページの中のスクリプトが読む通信・公式の API・RSS・Workflow の HTTP リクエストは対象外です。">
      <SwitchRow label={LABEL} ariaLabel={LABEL} checked={settings.data?.read_disallowed ?? false} disabled={!canChange || !settings.data || save.isPending}
        hint="切（既定）では、サイトが robots.txt（機械で読んでよい範囲を書いた、サイトのファイル）で断っているページを、読まず、保存もしません。robots.txt を確かめられないサイトも同じです。"
        onChange={(on) => save.mutate(on, { onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error") })} />
      <p className={`mt-2 ${settingsHintClass}`}>
        入にしても、ログインが要るページ・403 などで断られたページ・ロボット確認の画面は読みません。サイトの利用規約を守るのは、使う人の責任です。
      </p>
      <p className={`mt-2 ${settingsHintClass}`}>
        サイトの巡回は、この設定では変わりません。巡回と、サイトごとの「断られていても取る」「いつも取らない」は{" "}
        <Link className="font-medium text-accent-700 underline underline-offset-2 dark:text-accent-300" to="/knowledge?tab=add">Knowledge の「Web から集める」</Link>
        {" "}で決めます（サイトごとの設定が優先します）。
      </p>
      {!canChange && <p className={`mt-2 ${settingsHintClass}`}>変えられるのは、管理者（設定を管理できる人）だけです。{hidden && "いまの入・切は、この権限では見られません。"}</p>}
      {settings.isError && !hidden && <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">いまの設定を読めませんでした。</p>}
    </SettingsCard>
  );
}
