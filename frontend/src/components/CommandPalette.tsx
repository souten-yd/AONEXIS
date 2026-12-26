import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";
import { useApps, useAppAction, useMeta } from "../api/hooks";
import { useAuth, useToasts } from "../stores";
import { IconSearch } from "./icons";
import { addonLabel, invokeAddonCommand, type EffectiveAddons } from "../api/addons";
import { addonStateMessage } from "../features/addons/AddonStatus";
import { ApiError } from "../api/client";
import { canAccessNavigationItem, NAVIGATION } from "../navigation";
import { SETTINGS_CATEGORIES, facesOf, placeLabel } from "../features/settings/registry";

interface Command {
  id: string;
  label: string;
  hint?: string;
  /** 右に小さく出す分類。画面へ行く物は「開く」、設定の面は「設定」、それ以外は「操作」。 */
  kind: "開く" | "操作" | "設定";
  /** 見せないが検索に当てる語（前の名前「Open …」など）。 */
  alias?: string;
  run: () => void;
}

export function CommandPalette({
  onClose,
  onPower,
  effectiveAddons,
}: {
  onClose: () => void;
  onPower: (a: "reboot" | "shutdown") => void;
  effectiveAddons?: EffectiveAddons;
}) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const navigate = useNavigate();
  const show = useToasts((state) => state.show);
  const can = useAuth((s) => s.can);
  const { data: apps } = useApps();
  const { data: meta } = useMeta();
  const action = useAppAction();

  useEffect(() => inputRef.current?.focus(), []);

  const commands = useMemo<Command[]>(() => {
    /* 行き先はドロワーと同じ定義（NAVIGATION）から作る。別に手で並べると、
       ここにだけ無い画面・ここにだけある画面ができる。 */
    const enabledFeatures = new Set(meta?.enabled_features ?? []);
    const list: Command[] = NAVIGATION
      .filter((item) => (!item.feature || enabledFeatures.has(item.feature)) && canAccessNavigationItem(item, can))
      .map((item) => ({ id: `nav-${item.to}`, label: item.label, kind: "開く", alias: `Open ${item.label}`, run: () => navigate(item.to) }));
    for (const plugin of meta?.plugin_navigation ?? []) {
      if (can(plugin.permission))
        list.push({ id: `plugin-${plugin.id}`, label: plugin.label, kind: "開く", alias: `Open ${plugin.label}`, run: () => window.open(plugin.url, "_blank", "noopener,noreferrer") });
    }
    for (const contribution of effectiveAddons?.contributions.navigation ?? []) {
      const addon = effectiveAddons?.addons.find((item) => item.id === contribution.addon_id);
      list.push({
        id: `addon-navigation-${contribution.addon_id}-${contribution.id}`,
        label: addonLabel(contribution.label),
        kind: "開く",
        alias: `Open ${addonLabel(contribution.label)}`,
        hint: addon && addon.state !== "healthy" ? addonStateMessage(addon.state) : "拡張機能",
        run: () => navigate(contribution.route || `/x/${contribution.addon_id}/${contribution.id}`),
      });
    }
    for (const contribution of effectiveAddons?.contributions.commands ?? []) {
      list.push({
        id: `addon-command-${contribution.addon_id}-${contribution.id}`,
        label: addonLabel(contribution.label),
        hint: "拡張機能のコマンド",
        kind: "操作",
        // 宣言された endpoint を実行する。以前は存在しない view へ遷移していた。
        run: () => {
          void invokeAddonCommand(contribution.addon_id, contribution.id, "commands")
            .then(({ route }) => { if (route) navigate(route); else show("操作を実行しました"); })
            .catch((error) => show(
              error instanceof ApiError ? error.message : "拡張機能の操作を実行できませんでした",
              "error",
            ));
        },
      });
    }
    if (can("apps.edit"))
      list.push({ id: "app-add", label: "Add App", kind: "操作", run: () => navigate("/apps?add=1") });
    for (const app of apps ?? []) {
      const running = app.runtime.status === "RUNNING";
      list.push({
        id: `app-${app.id}`,
        label: `${app.name} Logs`,
        kind: "開く",
        run: () => navigate(`/logs?app=${app.id}`),
      });
      if (running && can("apps.stop"))
        list.push({
          id: `stop-${app.id}`,
          label: `Stop ${app.name}`,
          kind: "操作",
          run: () => action.mutate({ id: app.id, action: "stop" }),
        });
      if (!running && can("apps.start"))
        list.push({
          id: `start-${app.id}`,
          label: `Start ${app.name}`,
          kind: "操作",
          run: () => action.mutate({ id: app.id, action: "start" }),
        });
    }
    if (can("power.manage")) {
      list.push({ id: "power-reboot", label: "Restart PC", kind: "操作", hint: "Confirmation required", run: () => onPower("reboot") });
      list.push({ id: "power-shutdown", label: "Shut Down PC", kind: "操作", hint: "Confirmation required", run: () => onPower("shutdown") });
    }
    /* 設定の面へ直に行く。場所と名前は設定の地図（registry.ts）から。権限の無い面は並べない。 */
    for (const category of SETTINGS_CATEGORIES) {
      if (!category.allowed(can)) continue;
      const faces = facesOf(category, can, meta?.os === "macos");
      if (faces.length === 0) list.push({ id: `settings-${category.id}`, label: category.label, kind: "設定", alias: `設定 Settings ${category.summary}`, run: () => navigate(`/settings/${category.id}`) });
      for (const face of faces)
        list.push({ id: `settings-${face.id}`, label: placeLabel(category, face), kind: "設定", alias: `設定 Settings ${face.summary}`, run: () => navigate(`/settings/${face.id}`) });
    }
    return list;
  }, [apps, can, navigate, action, onPower, meta?.os, meta?.enabled_features, meta?.plugin_navigation, effectiveAddons]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands.slice(0, 10);
    return commands.filter((c) => `${c.label}\n${c.alias ?? ""}\n${c.kind}`.toLowerCase().includes(q)).slice(0, 10);
  }, [commands, query]);

  const run = (cmd: Command) => {
    onClose();
    cmd.run();
  };

  return createPortal(
    <div
      className="lx-pal-back fixed inset-0 z-50 flex items-start justify-center bg-black/40 pt-[15vh] backdrop-blur-[2px]"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className="lx-pal w-[min(560px,92vw)] overflow-hidden rounded-2xl bg-white shadow-2xl dark:bg-zinc-900">
        <div className="flex items-center gap-2 border-b border-zinc-200 px-4 dark:border-zinc-800">
          <IconSearch className="text-zinc-400" />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setSelected(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "Escape") onClose();
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setSelected((s) => Math.min(s + 1, filtered.length - 1));
              }
              if (e.key === "ArrowUp") {
                e.preventDefault();
                setSelected((s) => Math.max(s - 1, 0));
              }
              if (e.key === "Enter" && filtered[selected]) run(filtered[selected]);
            }}
            placeholder="アプリ・操作を検索..."
            aria-label="コマンド検索"
            className="w-full bg-transparent py-3.5 text-sm outline-none placeholder:text-zinc-400"
          />
        </div>
        <ul role="listbox" className="lx-pal-list relative max-h-72 overflow-y-auto py-1">
          {/* PC だけ: 選んだ行の印が、行から行へ滑る（styles/lux-aonexis.css）。携帯では出さない */}
          {filtered.length > 0 && <li aria-hidden className="lx-pal-glide" style={{ "--i": selected } as React.CSSProperties} />}
          {filtered.map((c, i) => (
            <li key={c.id} role="option" aria-selected={i === selected}>
              <button
                onClick={() => run(c)}
                onMouseEnter={() => setSelected(i)}
                className={`lx-pal-row flex w-full items-center px-4 py-2.5 text-left text-sm ${
                  i === selected ? "bg-accent-50 dark:bg-accent-600/15" : ""
                }`}
              >
                <span className="min-w-0 flex-1 truncate">{c.label}</span>
                {c.hint && <span className="shrink-0 pl-3 text-xs text-zinc-400">{c.hint}</span>}
                <span className="lx-pal-kind shrink-0 pl-3 text-xs text-zinc-400" data-kind={c.kind}>{c.kind}</span>
              </button>
            </li>
          ))}
          {filtered.length === 0 && (
            <li className="px-4 py-6 text-center text-sm text-zinc-400">該当なし</li>
          )}
        </ul>
        <p aria-hidden className="lx-pal-foot"><span><kbd className="lx-kbd">↑</kbd><kbd className="lx-kbd">↓</kbd>選ぶ</span><span><kbd className="lx-kbd">Enter</kbd>開く</span><span><kbd className="lx-kbd">Esc</kbd>閉じる</span></p>
      </div>
    </div>,
    document.body,
  );
}
