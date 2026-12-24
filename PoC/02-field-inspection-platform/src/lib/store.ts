import { useSyncExternalStore } from "react";
import { supabase } from "@/integrations/supabase/client";

export type AssetCategory = "시설물" | "산" | "하천" | "강";
export const ASSET_CATEGORIES: AssetCategory[] = ["시설물", "산", "하천", "강"];

export const SIDO_LIST = [
  "서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시",
  "대전광역시", "울산광역시", "세종특별자치시", "경기도", "강원특별자치도",
  "충청북도", "충청남도", "전북특별자치도", "전라남도", "경상북도",
  "경상남도", "제주특별자치도",
] as const;

export type InspectionStatus = "등록" | "점검중" | "점검완료";
export const STATUS_LIST: InspectionStatus[] = ["등록", "점검중", "점검완료"];

export type CustomFieldType = "text" | "number" | "photo";
export const CUSTOM_FIELD_TYPES: { value: CustomFieldType; label: string }[] = [
  { value: "text", label: "텍스트" },
  { value: "number", label: "숫자" },
  { value: "photo", label: "사진업로드" },
];

export interface CustomField {
  id: string;
  name: string;
  type: CustomFieldType;
  length: number;
}

export type CustomValue = string | number | string[];

export interface Asset {
  assetId: string;
  name: string;
  category: AssetCategory;
  address: string;
  addressDetail: string;
  sido: string;
}

export interface Task {
  taskId: string;
  taskName: string;
  purpose: string;
  content: string;
  department: string;
  manager: string;
  customFields: CustomField[];
}

export interface Result {
  resultId: string;
  taskId: string;
  createdAt: string;
  year: number;
  assetId: string;
  inspector: string;
  inspectedAt: string;
  status: InspectionStatus;
  confirmer: string;
  customValues: Record<string, CustomValue>;
}

interface State {
  tasks: Task[];
  assets: Asset[];
  results: Result[];
  loaded: boolean;
}

export function uid() {
  return Math.random().toString(36).slice(2, 10) + Math.random().toString(36).slice(2, 6);
}

// ---------- mapping helpers ----------
import type { Json } from "@/integrations/supabase/types";
type TaskRow = { task_id: string; task_name: string; purpose: string; content: string; department: string; manager: string; custom_fields: Json };
type AssetRow = { asset_id: string; name: string; category: string; address: string; address_detail: string; sido: string };
type ResultRow = { result_id: string; task_id: string; created_at: string; year: number; asset_id: string; inspector: string; inspected_at: string; status: string; confirmer: string; custom_values: Json };

const rowToTask = (r: TaskRow): Task => ({
  taskId: r.task_id, taskName: r.task_name, purpose: r.purpose, content: r.content,
  department: r.department, manager: r.manager,
  customFields: Array.isArray(r.custom_fields) ? (r.custom_fields as unknown as CustomField[]) : [],
});
const taskToRow = (t: Task): TaskRow => ({
  task_id: t.taskId, task_name: t.taskName, purpose: t.purpose, content: t.content,
  department: t.department, manager: t.manager, custom_fields: t.customFields as unknown as Json,
});
const rowToAsset = (r: AssetRow): Asset => ({
  assetId: r.asset_id, name: r.name, category: r.category as AssetCategory,
  address: r.address, addressDetail: r.address_detail, sido: r.sido,
});
const assetToRow = (a: Asset): AssetRow => ({
  asset_id: a.assetId, name: a.name, category: a.category,
  address: a.address, address_detail: a.addressDetail, sido: a.sido,
});
const rowToResult = (r: ResultRow): Result => ({
  resultId: r.result_id, taskId: r.task_id, createdAt: r.created_at, year: r.year,
  assetId: r.asset_id, inspector: r.inspector, inspectedAt: r.inspected_at,
  status: r.status as InspectionStatus, confirmer: r.confirmer,
  customValues: (r.custom_values as Record<string, CustomValue>) ?? {},
});
const resultToRow = (r: Result): ResultRow => ({
  result_id: r.resultId, task_id: r.taskId, created_at: r.createdAt, year: r.year,
  asset_id: r.assetId, inspector: r.inspector, inspected_at: r.inspectedAt,
  status: r.status, confirmer: r.confirmer, custom_values: r.customValues as unknown as Json,
});

// ---------- state ----------
let state: State = { tasks: [], assets: [], results: [], loaded: false };
const listeners = new Set<() => void>();
function emit() { listeners.forEach((l) => l()); }
function set(next: Partial<State>) { state = { ...state, ...next }; emit(); }

async function writeAdmin(table: "tasks"|"assets", action: "insert"|"update"|"delete", id: string, values?: object) {
  try {
    const response = await fetch("/api/admin/field-inspection/" + table, {
      method: "POST", headers: {"Content-Type":"application/json"}, cache: "no-store",
      body: JSON.stringify({action,id,values}),
    });
    if (response.status === 401) throw Error("홈페이지 관리자 로그인이 필요합니다.");
    if (!response.ok || !(await response.json()).ok) throw Error("변경 사항을 저장하지 못했습니다. 새로고침 후 다시 시도하세요.");
    return true;
  } catch (error) {
    window.alert(error instanceof Error ? error.message : "저장하지 못했습니다.");
    return false;
  }
}

// ---------- load ----------
let loadPromise: Promise<void> | null = null;
async function loadAll() {
  const [tasksRes, assetsRes, resultsRes] = await Promise.all([
    supabase.from("tasks").select("*").order("created_at"),
    supabase.from("assets").select("*").order("created_at"),
    supabase.from("results").select("*").order("created_at", { ascending: false }),
  ]);
  let tasks = (tasksRes.data ?? []).map((r) => rowToTask(r as TaskRow));
  let assets = (assetsRes.data ?? []).map((r) => rowToAsset(r as AssetRow));
  let results = (resultsRes.data ?? []).map((r) => rowToResult(r as ResultRow));

  set({ tasks, assets, results, loaded: true });
}
function ensureLoaded() {
  if (typeof window === "undefined") return;
  if (!loadPromise) loadPromise = loadAll().catch((e) => { console.error("[store] load failed", e); });
}

// ---------- store ----------
function reportError(label: string, err: unknown) {
  console.error(`[store] ${label}`, err);
}

export const store = {
  get: () => state,
  subscribe(l: () => void) {
    listeners.add(l);
    ensureLoaded();
    return () => { listeners.delete(l); };
  },
  reload: () => { loadPromise = null; ensureLoaded(); },

  async addTask(input: Omit<Task, "taskId">) {
    const item: Task = { ...input, taskId: uid() };
    const { task_id, ...values } = taskToRow(item);
    if (!await writeAdmin("tasks", "insert", task_id, values)) return;
    set({ tasks: [...state.tasks, item] });
    return item;
  },
  async updateTask(id: string, patch: Partial<Task>) {
    const current = state.tasks.find(x => x.taskId === id);
    if (!current) return;
    const item = { ...current, ...patch };
    const { task_id, ...values } = taskToRow(item);
    if (!await writeAdmin("tasks", "update", id, values)) return;
    set({ tasks: state.tasks.map(x => x.taskId === id ? item : x) });
    return item;
  },
  async deleteTask(id: string) {
    if (!await writeAdmin("tasks", "delete", id)) return;
    set({
      tasks: state.tasks.filter(x => x.taskId !== id),
      results: state.results.filter((r) => r.taskId !== id),
    });
  },

  async addAsset(input: Omit<Asset, "assetId">) {
    const item: Asset = { ...input, assetId: uid() };
    const { asset_id, ...values } = assetToRow(item);
    if (!await writeAdmin("assets", "insert", asset_id, values)) return;
    set({ assets: [...state.assets, item] });
    return item;
  },
  async updateAsset(id: string, patch: Partial<Asset>) {
    const current = state.assets.find(x => x.assetId === id);
    if (!current) return;
    const item = { ...current, ...patch };
    const { asset_id, ...values } = assetToRow(item);
    if (!await writeAdmin("assets", "update", id, values)) return;
    set({ assets: state.assets.map(x => x.assetId === id ? item : x) });
    return item;
  },
  async deleteAsset(id: string) {
    if (!await writeAdmin("assets", "delete", id)) return;
    set({
      assets: state.assets.filter(x => x.assetId !== id),
    });
  },

  addResult(input: Omit<Result, "resultId" | "createdAt">) {
    const r: Result = { ...input, resultId: uid(), createdAt: new Date().toISOString() };
    set({ results: [r, ...state.results] });
    supabase.from("results").insert(resultToRow(r)).then(({ error }) => error && reportError("addResult", error));
    return r;
  },
  updateResult(id: string, patch: Partial<Result>) {
    const next = state.results.map((r) => (r.resultId === id ? { ...r, ...patch } : r));
    set({ results: next });
    const r = next.find((x) => x.resultId === id);
    if (r) {
      const { result_id, created_at, ...rest } = resultToRow(r);
      void created_at;
      supabase.from("results").update(rest).eq("result_id", result_id).then(({ error }) => error && reportError("updateResult", error));
    }
  },
  deleteResult(id: string) {
    set({ results: state.results.filter((r) => r.resultId !== id) });
    supabase.from("results").delete().eq("result_id", id).then(({ error }) => error && reportError("deleteResult", error));
  },
};

export function useStoreState(): State {
  return useSyncExternalStore(store.subscribe, store.get, store.get);
}
export function useStore<T>(selector: (s: State) => T): T {
  return selector(useStoreState());
}

export function taskStatusCounts(taskId: string, s: State = store.get()) {
  const list = s.results.filter((r) => r.taskId === taskId);
  return {
    total: list.length,
    등록: list.filter((r) => r.status === "등록").length,
    점검중: list.filter((r) => r.status === "점검중").length,
    점검완료: list.filter((r) => r.status === "점검완료").length,
  };
}

export function summarizeResult(r: Result, task?: Task): string {
  if (!task) return "";
  const f = task.customFields.find((cf) => cf.type !== "photo");
  if (!f) return "";
  const v = r.customValues?.[f.id];
  return v == null ? "" : String(v);
}

export const YEAR_OPTIONS = Array.from({ length: 51 }, (_, i) => 2000 + i);
