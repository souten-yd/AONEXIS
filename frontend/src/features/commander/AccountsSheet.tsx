/** アカウントの管理: CLI ごとの一覧・作る・消す・名前を付ける・「ログイン済み」の印。
 *
 * 名前（画面の名前）は既定のアカウントにも付けられる。フォルダの名前とは別。
 *
 * ログインは利用者がそのアカウントでコンソールを開き、CLI の中で行う。
 * AONEXIS はログインの情報（鍵・トークン）を読まない・見せない。 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  accountTitle, createAccount, nextAccountName, deleteAccount, fetchAccountsFull, restoreDefaultAccount, setAccountLabel, setUsageStatusline,
  type CommanderAccount, type CommanderCli,
} from "../../api/commander";
import { UsageLine } from "./UsageLine";
import { BottomSheet, ConfirmDialog } from "../../components/ui";
import { useToasts } from "../../stores";
import { Link } from "react-router-dom";
import { useExpert } from "./TeamRoles";

function LoginBadge({ logged_in }: { logged_in: boolean | null }) {
  if (logged_in === null) return null;
  return logged_in ? (
    <span className="shrink-0 rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300">ログイン済み</span>
  ) : (
    <span className="shrink-0 rounded-full bg-zinc-100 px-2 py-0.5 text-[10px] font-medium text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">未ログイン</span>
  );
}

/** Claude: 5 時間・週の使用率を、このアカウントの Claude の設定の statusline で取る（Nexarch の外で使った分も）。 */
function UsageStatuslineSwitch({ cli, account }: { cli: CommanderCli; account: CommanderAccount }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const state = account.usage_statusline ?? "none";
  if (state === "other") {
    return <span className="mt-0.5 block text-[11px] text-zinc-400">使用率: このアカウントには別の statusline があるため、Nexarch で開いたコンソールの分だけ取ります</span>;
  }
  const on = state === "ours";
  const toggle = async () => {
    try {
      await setUsageStatusline(account.name, !on);
      qc.invalidateQueries({ queryKey: ["commander-accounts", cli.id] });
      show(on ? "使用率の statusline を外しました" : "使用率を取るようにしました（次の Claude の応答から出ます）");
    } catch (e) {
      show(e instanceof Error ? e.message : "切り替えられませんでした", "error");
    }
  };
  return (
    <button type="button" role="switch" aria-checked={on} aria-label="使用率を取る（Claude の設定の statusline）"
      onClick={() => void toggle()}
      className="mt-1 flex min-h-9 items-center gap-2 text-left text-[11px] text-zinc-500 dark:text-zinc-400">
      <span className={`relative h-5 w-9 shrink-0 rounded-full transition ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700"}`}>
        <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${on ? "left-[18px]" : "left-0.5"}`} />
      </span>
      <span>使用率を取る（Nexarch の外で使った分も。Claude の設定の statusline に足します）</span>
    </button>
  );
}

/** 同じアカウントに 2 回ログインしている印と、直し方。 */
function DuplicateNotice({ cli, account }: { cli: CommanderCli; account: CommanderAccount }) {
  if (!account.duplicate_login) return null;
  const codex = cli.id === "codex";
  return (
    <span role="alert" data-duplicate-login className="order-last mb-2 block w-full basis-full rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
      {codex ? "別のアカウントと同じアカウントにログインしている疑いがあります（使用率の窓の終わりが同じです）。" : "別のアカウントと同じアカウントにログインしています。"}
      <span className="block text-amber-700 dark:text-amber-300">
        {codex
          ? "直し方: このアカウントのコンソールで /logout（または codex logout）→ 新しいコンソールで codex login。ブラウザの URL はプライベートウィンドウで開くか、先に chatgpt.com で使いたいアカウントへ切り替えてから承認してください（ブラウザが前のアカウントのまま承認すると同じアカウントになります）。"
          : "直し方: 不要なほうを削除するか、別のアカウントでログインし直してください。ログインの URL はプライベートウィンドウで開く、または先に claude.ai などで使いたいアカウントへ切り替えてから承認すると、別のアカウントになります。"}
      </span>
    </span>
  );
}

/** 1 行: 名前（押すとその場で編集）・ログインの印・削除。 */
function AccountRow({ cli, account, onDelete }: { cli: CommanderCli; account: CommanderAccount; onDelete: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(account.label);
  const save = useMutation({
    mutationFn: () => setAccountLabel(cli.id, account.name, draft.trim()),
    onSuccess: () => {
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["commander-accounts", cli.id] });
      qc.invalidateQueries({ queryKey: ["commander-consoles"] });
      show(draft.trim() ? `名前を「${draft.trim()}」にしました` : "名前を外しました");
    },
    onError: (e) => show(e instanceof Error ? e.message : "名前を保存できませんでした", "error"),
  });
  const folder = account.default ? "既定" : account.name;
  if (editing) {
    return (
      <li className="rounded-xl bg-zinc-50 px-3 py-2 dark:bg-zinc-900">
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <input
            autoFocus
            value={draft}
            maxLength={32}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={account.default ? "例: 仕事用・個人" : account.name}
            aria-label={`${folder} のアカウントの名前`}
            className="h-11 min-w-0 flex-1 rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-950"
          />
          <button type="submit" disabled={save.isPending} className="min-h-11 shrink-0 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-40">保存</button>
          <button type="button" onClick={() => { setDraft(account.label); setEditing(false); }} className="min-h-11 shrink-0 rounded-xl px-3 text-sm text-zinc-500">やめる</button>
        </form>
        <p className="mt-1 text-[11px] text-zinc-400">空にすると名前を外します（{account.default ? "「既定」と出ます" : `フォルダの名前「${account.name}」が出ます`}）。</p>
      </li>
    );
  }
  return (
    <li className="flex min-h-11 flex-wrap items-center gap-2 rounded-xl bg-zinc-50 px-3 dark:bg-zinc-900">
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm">
          {accountTitle(account.name, account.label, true, account.title, account.login_name)}
          {(account.label || account.login_name) && <span className="ml-1.5 text-[11px] text-zinc-400">（{account.label && account.login_name ? account.login_name : account.title || folder}）</span>}
        </span>
        {account.same_login_as
          ? <span className="mt-0.5 block text-[11px] text-zinc-400">使用率: 「{account.same_login_as}」と同じアカウントなので、そちらに出ています</span>
          : <UsageLine usage={account.usage} />}
        {cli.id === "claude" && <UsageStatuslineSwitch cli={cli} account={account} />}
      </span>
      <LoginBadge logged_in={account.logged_in} />
      <button
        type="button"
        onClick={() => { setDraft(account.label); setEditing(true); }}
        aria-label={`${folder} のアカウントに名前を付ける`}
        title="名前を付ける"
        className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-base hover:bg-zinc-100 dark:hover:bg-zinc-800"
      >
        ✏️
      </button>
      {(
        <button
          type="button"
          onClick={onDelete}
          aria-label={account.default ? "既定のアカウントを一覧から外す" : `アカウント ${account.name} を削除`}
          title={account.default ? "一覧から外す（ログインの情報は消しません）" : "削除"}
          className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-base text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
        >
          🗑️
        </button>
      )}
      <DuplicateNotice cli={cli} account={account} />
    </li>
  );
}

/** 削除の小窓に足す、使っている先の知らせ。 */
function inUseNote(account?: CommanderAccount): string {
  const use = account?.in_use;
  if (!use || (!use.consoles && !use.team_slots)) return "";
  const parts = [use.consoles ? `開いているコンソール ${use.consoles} 件` : "", use.team_slots ? `チームの担い手 ${use.team_slots} 件` : ""].filter(Boolean);
  return ` 注意: このアカウントを使っています（${parts.join("・")}）。消すとそれらは動かなくなるので、先に付け替えてください。`;
}

function CliAccountsSection({ cli }: { cli: CommanderCli }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [deleting, setDeleting] = useState<string | null>(null);
  const expert = useExpert();
  // OpenCode の接続（＝モデルの一覧）は普段は出さない。モデルは Models で選ぶ（エキスパートで接続の行を開く）
  const opencode = cli.connector === "controldeck-opencode";
  const { data: full } = useQuery({
    queryKey: ["commander-accounts", cli.id, "full"],
    queryFn: () => fetchAccountsFull(cli.id),
  });
  const accounts = full?.accounts;
  const restore = useMutation({
    mutationFn: () => restoreDefaultAccount(cli.id),
    onSuccess: () => { show("既定のアカウントを一覧へ戻しました"); invalidate(); },
    onError: (e) => show(e instanceof Error ? e.message : "戻せませんでした", "error"),
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["commander-accounts", cli.id] });
  // 内部の名前は自動（表示はログインしたメールアドレス。2026-11-28）
  const create = useMutation({
    mutationFn: () => createAccount(cli.id, nextAccountName((accounts ?? []).map((a) => a.name))),
    onSuccess: () => {
      show("アカウントを足しました。コンソールを開いて、その中でログインしてください");
      invalidate();
    },
    onError: (e) => show(e instanceof Error ? e.message : "作れませんでした", "error"),
  });
  const remove = useMutation({
    mutationFn: (account: string) => deleteAccount(cli.id, account),
    onSuccess: (_data, account) => {
      show(account === "default" ? "既定のアカウントを一覧から外しました（ログインの情報は消していません）" : `アカウント「${account}」を削除しました`);
      invalidate();
    },
    onError: (e) => show(e instanceof Error ? e.message : "削除できませんでした", "error"),
  });

  return (
    <section aria-label={`${cli.name}のアカウント`} className="rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800">
      <h3 className="flex min-w-0 items-center gap-2 text-sm font-semibold">
        <span className="min-w-0 truncate">{cli.name}</span>
        {!cli.installed && <span className="shrink-0 rounded-full bg-zinc-100 px-2 py-0.5 text-[10px] font-medium text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">未導入</span>}
      </h3>
      {opencode && (
        <p className="mt-2 text-xs leading-relaxed text-zinc-600 dark:text-zinc-300" data-opencode-accounts-note>
          OpenCode は AONEXIS の接続で動きます。モデルは Models のフロンティアモデル（または会話・チームのモデルの選び手）で選びます。
          <Link to="/models?tab=frontier" className="ml-1 inline-flex min-h-11 items-center font-medium text-accent-700 underline dark:text-accent-400">Models で選ぶ</Link>
        </p>
      )}
      <ul className="mt-2 grid gap-1" hidden={opencode && !expert} data-opencode-connections={opencode ? "" : undefined}>
        {(!opencode || expert) && (accounts ?? []).map((a) => (
          <AccountRow key={a.name} cli={cli} account={a} onDelete={() => setDeleting(a.name)} />
        ))}
      </ul>
      {opencode ? (
        expert && <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
          OpenCode 画面に登録した接続がアカウントとして並びます。接続を増やす・外すのは OpenCode 画面の設定です。
        </p>
      ) : !cli.multi_account ? (
        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
          既定のアカウントだけ使えます（アカウントを分ける確かな方法がありません）。
        </p>
      ) : (
        <div className="mt-2">
          <button
            type="button"
            onClick={() => create.mutate()}
            disabled={create.isPending}
            className="min-h-11 w-full rounded-xl border border-dashed border-zinc-300 px-4 text-sm font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-40 dark:border-zinc-600 dark:text-zinc-200 dark:hover:bg-zinc-800"
          >
            ＋ アカウントを足す
          </button>
          <p className="mt-1 text-[11px] text-zinc-500 dark:text-zinc-400">名前は入れません。ログインしたメールアドレスは伏せて（k•••@g•••.com のように）出ます。</p>
        </div>
      )}
      {full?.default_hidden && !opencode && (
        <button type="button" onClick={() => restore.mutate()} disabled={restore.isPending}
          className="mt-2 min-h-11 w-full rounded-xl px-4 text-xs text-zinc-500 underline dark:text-zinc-400">
          外した既定のアカウントを一覧へ戻す
        </button>
      )}
      {deleting && (
        <ConfirmDialog
          title={deleting === "default" ? "既定のアカウントを一覧から外しますか？" : `アカウント「${deleting}」を削除しますか？`}
          message={`${deleting === "default"
            ? "Nexarch の一覧から外すだけです。CLI 自身の設定とログインの情報は消しません（あとで一覧へ戻せます）。"
            : "アカウントのフォルダごと消えます。中のログインの情報も消えるので、使い回す場合は CLI でログインし直してください。"}${inUseNote(accounts?.find((a) => a.name === deleting))}`}
          confirmLabel={deleting === "default" ? "一覧から外す" : "削除する"}
          busy={remove.isPending}
          onConfirm={() => {
            const target = deleting;
            setDeleting(null);
            remove.mutate(target);
          }}
          onClose={() => setDeleting(null)}
        />
      )}
    </section>
  );
}

export function AccountsSheet({ clis, onClose }: { clis: CommanderCli[]; onClose: () => void }) {
  // まず対象のコンソール（CLI）を選び、その CLI に登録済みのアカウントだけを出す。
  const [cliId, setCliId] = useState(() => (clis.find((c) => c.installed) ?? clis[0])?.id ?? "");
  const cli = clis.find((c) => c.id === cliId);
  return (
    <BottomSheet title="アカウントの管理" onClose={onClose} wide>
      <div role="radiogroup" aria-label="対象のコンソール" className="flex flex-wrap gap-1.5">
        {clis.map((c) => (
          <button
            key={c.id}
            type="button"
            role="radio"
            aria-checked={cliId === c.id}
            onClick={() => setCliId(c.id)}
            className={`min-h-11 rounded-full border px-4 text-sm font-medium transition ${
              cliId === c.id
                ? "border-accent-500 bg-accent-50 text-accent-700 dark:border-accent-500 dark:bg-accent-600/15 dark:text-accent-300"
                : "border-zinc-200 text-zinc-600 hover:border-zinc-300 dark:border-zinc-700 dark:text-zinc-300"
            }`}
          >
            {c.name}
          </button>
        ))}
      </div>
      <div className="mt-3">
        {cli && <CliAccountsSection key={cli.id} cli={cli} />}
      </div>
      <p className="mt-3 rounded-xl bg-zinc-50 px-3 py-2.5 text-xs leading-relaxed text-zinc-600 dark:bg-zinc-900 dark:text-zinc-300">
        ログインは、そのアカウントでコンソールを開き、CLI の中で行ってください。
        AONEXIS はログインの情報（鍵・トークン）を読みません・画面にも出しません。
      </p>
      {cli?.id === "codex" && (
        <p data-codex-login-note className="mt-2 rounded-xl bg-amber-50 px-3 py-2.5 text-xs leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          Codex を別のアカウントでログインするとき: ブラウザが前のアカウントでサインインしたままだと、そのまま承認されて同じアカウントになります（device-auth も同じ）。
          ログインの URL はプライベートウィンドウで開くか、先に chatgpt.com を使いたいアカウントへ切り替えてください。
          入り直すときはそのコンソールで /logout（または codex logout）してから codex login。アカウントのログインは、そのフォルダの auth.json だけに保存します（config.toml で固定）。
        </p>
      )}
    </BottomSheet>
  );
}
