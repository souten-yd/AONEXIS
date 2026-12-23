import { api } from "./client";

export interface ModelShareFolder { name: string; size: number; file_count: number; public: boolean }
export interface ModelShareRoot { name: string; path: string; setting: string; valid: boolean; reason: string; models: ModelShareFolder[] }
export interface ModelShareState {
  settings: { enabled: boolean; host: string; port: number; roots: string[]; exclude: string[]; hidden: string[]; allowed_peers: string[] };
  status: { active: boolean; unit_installed: boolean; urls: string[] };
  roots: ModelShareRoot[];
}
export interface ModelShareUpdate { enabled?: boolean; port?: number; roots?: string[]; exclude?: string[]; allowed_peers?: string[] }

export const modelShareKey = ["model-share"];
export const fetchModelShare = () => api<ModelShareState>("/model-share");
export const updateModelShare = (json: ModelShareUpdate) => api<ModelShareState>("/model-share", { method: "PATCH", json });
export const setModelShareFolder = (json: { root: string; name: string; public: boolean }) =>
  api<ModelShareState>("/model-share/folders", { method: "POST", json });
