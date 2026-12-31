import { api } from "./client";

export interface KnownHosts { public: string; names: string[]; refused: string[] }

export const hostsKey = ["settings-hosts"];
export const fetchHosts = () => api<KnownHosts>("/settings/hosts");
export const addHost = (name: string) => api<KnownHosts>("/settings/hosts", { method: "POST", json: { name } });
export const forgetHost = (name: string) => api<KnownHosts>(`/settings/hosts/${encodeURIComponent(name)}`, { method: "DELETE" });
