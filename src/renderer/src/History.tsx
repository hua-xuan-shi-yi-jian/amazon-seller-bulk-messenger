import { useEffect, useState } from "react";
import { open, save } from "@tauri-apps/plugin-dialog";
import { DateRange } from "./TaskControls";
import { api, type BatchOutcome, type HistoryPreview, type OrderOutcome, type Run } from "./tauri";

const jsonFiles = [{ name: "JSON", extensions: ["json"] }];
const orderStates = {
  processed_orders: "已发送",
  processed_unconfirmed_orders: "发送结果待核对",
  processed_disabled_orders: "联系主题禁用",
  processed_followup_not_sent_orders: "待人工回访",
  processed_manual_review_orders: "待人工处理",
};
const planKey = (run: Run) => run.planId ? `id:${run.planId}` : `name:${run.planName ?? ""}`;
const planName = (run: Run) => run.planName ?? "未记录方案";
const outcomeLabels = { success: "成功", failed: "失败", skipped: "跳过" };
const terminalStatuses = ["completed", "stopped", "failed", "interrupted"];

export function History({ runs, labels, busy, active, visible, action, onImported, onView }: {
  runs: Run[];
  labels: Record<string, string>;
  busy: boolean;
  active: boolean;
  visible: boolean;
  action: (callback: () => Promise<unknown>) => Promise<void>;
  onImported: (runs: Run[]) => void;
  onView: (id: string) => void;
}) {
  const [batch, setBatch] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [task, setTask] = useState("");
  const [plan, setPlan] = useState("");
  const [preview, setPreview] = useState<HistoryPreview>();
  const [notice, setNotice] = useState("");
  const [outcome, setOutcome] = useState<OrderOutcome | "">("");
  const [revision, setRevision] = useState(0);
  const [orderLookup, setOrderLookup] = useState<{ key: string; batches?: BatchOutcome[]; error?: string }>();

  const tasks = new Map<string, string>();
  const plans = new Map<string, string>();
  for (const run of runs) {
    if (!tasks.has(run.taskId)) tasks.set(run.taskId, run.taskName);
    if (!plans.has(planKey(run))) plans.set(planKey(run), planName(run));
  }
  const batchQuery = batch.trim().toLowerCase();
  const first = start ? new Date(start + "T00:00:00").getTime() : -Infinity;
  const last = end ? new Date(end + "T23:59:59").getTime() : Infinity;
  const filtered = runs.filter((run) =>
    run.id.toLowerCase().includes(batchQuery) && run.createdAt * 1000 >= first && run.createdAt * 1000 <= last &&
    (!task || run.taskId === task) && (!plan || planKey(run) === plan));
  const realBatches = filtered.filter((run) => !run.fixture);
  const hasFilters = !!(batchQuery || start || end || task || plan);
  const missingDetails = realBatches.some((run) => !run.orderHistory || !run.storeId);
  const transferDisabled = busy || active || !!preview;
  const orderRunIds = realBatches.filter((run) => terminalStatuses.includes(run.status)).map((run) => run.id).join(",");
  const lookupKey = `${revision}:${outcome}:${orderRunIds}`;
  const lookup = orderLookup?.key === lookupKey ? orderLookup : undefined;

  useEffect(() => {
    if (!visible || !outcome || !orderRunIds) return;
    let current = true;
    void api.orderOutcomes(orderRunIds.split(","), outcome).then(
      (batches) => { if (current) setOrderLookup({ key: lookupKey, batches }); },
      (error: unknown) => { if (current) setOrderLookup({ key: lookupKey, error: String(error) }); },
    );
    return () => { current = false; };
  }, [visible, outcome, orderRunIds, lookupKey]);

  async function exportHistory(runIds: string[] | null) {
    setNotice("");
    const path = await save({
      title: "导出订单记录",
      defaultPath: runIds ? "订单记录-筛选.json" : "订单记录-全部.json",
      filters: jsonFiles,
    });
    if (path === null) return;
    const count = await api.exportOrderHistory(path, runIds);
    setNotice(`已导出 ${count} 家店铺的订单账本。`);
  }

  async function openBackup() {
    setNotice("");
    const path = await open({ title: "选择订单记录备份", filters: jsonFiles });
    if (typeof path === "string") setPreview(await api.previewOrderHistory(path));
  }

  async function finishImport(confirm: boolean) {
    try {
      const updated = await api.finishOrderHistoryImport(confirm);
      if (confirm) {
        onImported(updated);
        setRevision((current) => current + 1);
        setNotice("已合并订单记录。");
      }
    } finally {
      setPreview(undefined);
    }
  }

  return <div className="history-page">
    <section className="section-band" aria-label="订单记录迁移">
      <div className="buttons">
        <button type="button" disabled={transferDisabled} onClick={() => void action(openBackup)}>导入 JSON</button>
        <button type="button" disabled={transferDisabled} onClick={() => void action(() => exportHistory(null))}>导出全部账本</button>
        <button type="button" disabled={transferDisabled || !hasFilters || !realBatches.length || missingDetails}
          onClick={() => void action(() => exportHistory(realBatches.map((run) => run.id)))}>导出筛选批次</button>
      </div>
      {active && <p className="muted">任务结束后可导入或导出订单记录。</p>}
      {hasFilters && missingDetails && <p className="muted">筛选结果包含没有订单明细的批次。可缩小筛选范围，或导出全部账本。</p>}
      {notice && <p role="status">{notice}</p>}
      {preview && <div className="history-preview">
        <h2>导入预览</h2>
        <p>将新增 {preview.newBatches} 个历史批次，并按店铺 ID 合并下列订单记录。</p>
        <div className="history-table">
          <table>
            <thead><tr><th scope="col">店铺</th>
              {Object.values(orderStates).map((label) => <th key={label} scope="col">{label}</th>)}
            </tr></thead>
            <tbody>{preview.stores.map((store) => <tr key={store.id}>
              <th scope="row">{store.localName ?? store.name ?? store.id}
                <small>{store.id}</small>
                {store.nameConflict ? <small>本机同名店铺的 ID 不同，记录将按备份 ID 保存。</small> :
                  !store.localName && <small>绑定此店铺 ID 后，任务将使用这些记录。</small>}
              </th>
              {Object.keys(orderStates).map((key) => <td key={key}>{store.added[key] ?? 0}</td>)}
            </tr>)}</tbody>
          </table>
        </div>
        <div className="buttons">
          <button type="button" disabled={busy} onClick={() => void action(() => finishImport(false))}>取消</button>
          <button type="button" className="primary" disabled={busy || active}
            onClick={() => void action(() => finishImport(true))}>确认合并</button>
        </div>
      </div>}
    </section>

    <section className="section-band" aria-label="运行批次">
      <div className="history-filters">
        <label>批次号<input value={batch} onChange={(event) => setBatch(event.target.value)} placeholder="输入批次号" /></label>
        <label>任务<select value={task} onChange={(event) => setTask(event.target.value)}>
          <option value="">全部任务</option>
          {[...tasks].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select></label>
        <DateRange label="执行日期范围" start={start} end={end}
          onChange={(first, last) => { setStart(first); setEnd(last); }} />
        <label>回访方案<select value={plan} onChange={(event) => setPlan(event.target.value)}>
          <option value="">全部方案</option>
          {[...plans].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select></label>
        <label>订单结果<select value={outcome} onChange={(event) => setOutcome(event.target.value as OrderOutcome | "")}>
          <option value="">选择结果</option>
          {Object.entries(outcomeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <button type="button" disabled={!hasFilters && !outcome}
          onClick={() => { setBatch(""); setStart(""); setEnd(""); setTask(""); setPlan(""); setOutcome(""); }}>清除筛选</button>
      </div>
      {!filtered.length ? <p className="muted">暂无符合条件的批次。</p> : <div className="history-table">
          <table>
            <thead><tr>
              <th scope="col">批次</th><th scope="col">执行时间</th><th scope="col">任务</th>
              <th scope="col">回访方案</th><th scope="col">运行结果</th>
            </tr></thead>
            <tbody>{filtered.map((run) => <tr key={run.id}>
              <th scope="row"><button type="button" className="quiet" title={run.id} aria-label={`查看批次 ${run.id}`}
                onClick={() => onView(run.id)}>{run.id.slice(0, 8)}</button></th>
              <td>{new Date(run.createdAt * 1000).toLocaleString("zh-CN")}</td>
              <td>{run.taskName}{run.storeName && <small>{run.storeName}</small>}</td>
              <td>{planName(run)}</td>
              <td>{labels[run.status] ?? run.status}
                {run.fixture && <small>离线模拟</small>}
                {typeof run.result?.successCount === "number" &&
                  <small>成功 {run.result.successCount} · 失败 {run.result.failCount ?? 0}
                    {typeof run.result.skipCount === "number" && ` · 跳过 ${run.result.skipCount}`}</small>}
              </td>
            </tr>)}</tbody>
          </table>
        </div>}
    </section>
    {outcome && <section className="section-band" aria-labelledby="order-outcomes-title">
      <h2 id="order-outcomes-title">订单号明细</h2>
      {!orderRunIds ? <p className="muted">暂无符合条件的已结束批次。</p> :
        !lookup ? <p role="status">正在查询订单号…</p> :
        lookup.error ? <p className="error" role="alert">{lookup.error}</p> : <>
          <p role="status">{outcomeLabels[outcome]}订单号 {lookup.batches?.reduce((sum, batch) => sum + (batch.orderIds?.length ?? 0), 0)} 条</p>
          {lookup.batches?.some((batch) => batch.orderIds === null) &&
            <p className="muted">部分旧批次未记录逐单结果。</p>}
          {lookup.batches?.map((batch) => batch.orderIds?.length ? <div key={batch.runId}>
            <button type="button" className="quiet" title={batch.runId} onClick={() => onView(batch.runId)}>
              批次 {batch.runId.slice(0, 8)}
            </button>
            <ul className={outcome === "failed" ? "history-order-ids history-failures" : "history-order-ids"}
              aria-label={`批次 ${batch.runId} 的订单号`}>
              {batch.orderIds.map((orderId) => {
                const failure = batch.failures?.[orderId];
                return <li key={orderId}><code>{orderId}</code>
                  {outcome === "failed" && <span className="muted">
                    {failure ? `${failure.step} · ${failure.reason}` : "未记录失败步骤"}
                  </span>}
                </li>;
              })}
            </ul>
          </div> : null)}
        </>}
    </section>}
  </div>;
}
