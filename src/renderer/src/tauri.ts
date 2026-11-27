import { Channel, invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

export type Settings = Record<string, string | number | boolean | string[]>;
export type Task = { id: string; name: string; settings: Settings; credentials: string[] };
export type Store = { id: string; name: string };
export type Message = { html: string; text: string };
export type Plan = { id: string; name: string; notes: string; messages: Record<string, Message> };
export type Preferences = { theme?: string; plans?: Plan[]; backgroundColor?: string };
export type Run = {
  id: string; taskId: string; taskName: string; status: string; createdAt: number; fixture: boolean;
  storeId?: string | null; storeName?: string | null;
  planId?: string | null; planName?: string | null; orderHistory?: boolean;
  result?: { message?: string; successCount?: number; failCount?: number; skipCount?: number; report?: string; failures?: string; feishuSync?: string };
};
export type HistoryPreview = {
  newBatches: number;
  stores: { id: string; name: string | null; localName: string | null; nameConflict: boolean; added: Record<string, number> }[];
};
export type FollowupMessage = {
  ledgerKey: string; orderId: string; recordedAt: number | null; completedAt: number | null;
  storeName?: string; salesChannel?: string;
};
export type FollowupMessages = { pending: FollowupMessage[]; completed: FollowupMessage[] };
export type OrderOutcome = "success" | "failed" | "skipped";
export type BatchOutcome = {
  runId: string; orderIds: string[] | null;
  failures?: Record<string, { step: string; reason: string }>;
};
export type Prompt = { promptId: string; kind?: string; message: string; choices: string[] };
export type Progress = {
  stage: string; orderIndex?: number; orderTotal?: number; successCount?: number; failCount?: number;
  orderOutcomes?: { total: number; failed: number; success: number; skipped: number } | null;
};
type Snapshot = { logs: string[]; progress?: Progress; prompt?: Prompt };
type Update =
  | { type: "snapshot"; run: Run; snapshot: Snapshot }
  | { type: "run"; run: Run; message?: string }
  | { type: "log"; payload: { message: string } }
  | { type: "progress"; payload: Progress }
  | { type: "prompt"; payload: Prompt }
  | { type: "state"; payload: { status: string } };

export const api = {
  tasks: () => invoke<{ tasks: Task[]; fixture: boolean; preferences: Preferences }>("list_tasks"),
  savePreferences: (preferences: Preferences) => invoke("save_preferences", { preferences }),
  loadBackgroundImage: () => invoke<string | null>("load_background_image"),
  saveBackgroundImage: (image: string | null) => invoke("save_background_image", { image }),
  listStores: (taskId: string | undefined, draft: Settings) => invoke<Store[]>("list_stores", { taskId, draft }),
  runs: () => invoke<Run[]>("list_runs"),
  followupMessages: () => invoke<FollowupMessages>("list_followup_messages"),
  completeFollowup: (ledgerKey: string, orderId: string) =>
    invoke<FollowupMessage>("complete_followup", { ledgerKey, orderId }),
  orderOutcomes: (runIds: string[], outcome: OrderOutcome) =>
    invoke<BatchOutcome[]>("list_order_outcomes", { runIds, outcome }),
  exportOrderHistory: (path: string, runIds: string[] | null) =>
    invoke<number>("export_order_history", { path, runIds }),
  previewOrderHistory: (path: string) => invoke<HistoryPreview>("preview_order_history", { path }),
  finishOrderHistoryImport: (confirm: boolean) => invoke<Run[]>("finish_order_history_import", { confirm }),
  onRunChanged: (handler: (run: Run) => void) => listen<Run>("run-changed", (event) => handler(event.payload)),
  save: (id: string | undefined, name: string, settings: Settings) =>
    invoke<Task>("save_task", { id, name, settings }),
  remove: (id: string) => invoke("delete_task", { id }),
  import: (path: string, output: string | null) => invoke<Task>("import_legacy", { path, output }),
  start: (taskId: string) => invoke<Run>("start_run", { taskId }),
  control: (id: string, action: string) => invoke("control_run", { id, action }),
  respond: (id: string, promptId: string, choice: string) =>
    invoke("respond_to_prompt", { id, promptId, choice }),
  subscribe: (id: string, handler: (update: Update) => void) => {
    const channel = new Channel<Update>(handler);
    return invoke("subscribe_run", { id, channel });
  },
};
