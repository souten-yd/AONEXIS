/** RustXNG の行の設定: 検索の窓口（SearXNG・RustXNG）と、検索サイトの結果の画面も読むか（既定は切）。
 *  利用者 2026-12-25「画面を読む機能を設定できるように」。変えられるのは管理者だけ（この面も API も settings.manage）。 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useToasts } from "../../stores";
import { ChoiceButtons, SettingRow, SettingRows, settingsHintClass, SwitchRow } from "./primitives";

export interface RustxngState { window: "searxng" | "rustxng"; read_pages: boolean }

const WINDOWS = [["searxng", "SearXNG（既定）"], ["rustxng", "RustXNG"]] as const;
const TERMS = [
  ["Yahoo! JAPAN", "https://support.yahoo-net.jp/PccSearch/s/article/H000015794"],
  ["Bing", "https://www.microsoft.com/ja-jp/servicesagreement"],
  ["Mojeek", "https://www.mojeek.com/about/terms.html"],
] as const;

export function RustxngSettings({ value }: { value: RustxngState }) {
  const qc = useQueryClient();
  const show = useToasts((state) => state.show);
  const save = useMutation({
    mutationFn: (patch: Partial<RustxngState>) => api<RustxngState>("/features/rustxng/settings", { method: "PUT", json: patch }),
    onError: (error) => show(error instanceof Error ? error.message : "保存できませんでした", "error"),
    onSettled: () => qc.invalidateQueries({ queryKey: ["features"] }),
  });
  return (
    <div data-testid="rustxng-settings" className="mt-2 rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800/50">
      <SettingRows>
        <SettingRow label="検索の窓口" hint="アシスタント・調査・Workflow の Web 検索が使います。SearXNG を選んでいて、入れていない Mac では DuckDuckGo で探します。">
          <ChoiceButtons options={WINDOWS} value={value.window} ariaLabel="検索の窓口"
            onChange={(window) => { if (!save.isPending && window !== value.window) save.mutate({ window }); }} />
        </SettingRow>
        <div className="py-3 last:pb-0">
          <SwitchRow label="検索サイトの結果の画面も読む" ariaLabel="検索サイトの結果の画面も読む" checked={value.read_pages} disabled={save.isPending}
            hint="切（既定）は公開 API だけで探し、日本語の一般の Web 検索はほとんど見つかりません（2026-12-25 に mwmbl と wiby の公開 API を日本語の問い 4 つで試し、どれも 0 件）。"
            onChange={(read_pages) => save.mutate({ read_pages })} />
          <p className={`mt-1 ${settingsHintClass}`}>
            入にすると Yahoo! JAPAN・Bing・Mojeek の結果の画面も読みます。結果の画面の自動取得を規約で禁じている、または許可の要るサイトが含まれます。入にする前に規約を確かめてください:{" "}
            {TERMS.map(([name, url], index) => (
              <span key={name}>{index > 0 && "・"}<a href={url} target="_blank" rel="noreferrer" className="text-accent-600 underline dark:text-accent-400">{name}</a></span>
            ))}
          </p>
        </div>
      </SettingRows>
    </div>
  );
}
