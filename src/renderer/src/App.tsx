import { useEffect, useRef, useState, type CSSProperties } from "react";
import { ask, open } from "@tauri-apps/plugin-dialog";
import { api, type Preferences, type Progress, type Prompt, type Run, type Settings, type Store, type Task } from "./tauri";
import { DateRange, PdfDrop } from "./TaskControls";
import { History } from "./History";
import { Messages } from "./Messages";
import { sites, Templates } from "./Templates";
import themeColors from "../../shared/theme-colors.json";

const stateLabels: Record<string, string> = {
  starting: "正在启动", running: "运行中", paused: "已暂停", waiting_input: "等待人工操作",
  stopping: "正在停止", completed: "已完成", stopped: "已停止", failed: "执行失败", interrupted: "中断待核对",
};
const actions: Record<string, string> = {
  continue: "继续", cancel: "取消", done: "已发送回访", skip: "跳过回访",
  retry: "核对并补发", defer: "本次不处理",
};
const terminal = (status: string) => ["completed", "stopped", "failed", "interrupted"].includes(status);
const defaults: Settings = { dry_run: true, socket_port: 18888, sales_channels: [] };
const themes = { blue: "淡蓝", lavender: "浅紫", mint: "薄荷绿", rose: "玫瑰粉", apricot: "杏橙" };
const accentStyle = (key: keyof typeof themes) => ({ "--accent": themeColors[key] }) as CSSProperties;
const defaultBackground = "#262731";
const colorValue = /^#[0-9a-f]{6}$/i;
const logPrefix = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} [+-]\d{2}:\d{2} \| ([A-Z]+) +\| [A-Za-z0-9_-]+ \| [^|]+ \| /;

function logKind(message: string, level?: string) {
  const text = message.trimStart();
  if (level === "ERROR" || level === "CRITICAL" || /^\[(?:ERROR|FAIL|CRITICAL)\]/.test(text)) return "error";
  if (level === "WARNING" || /^\[(?:WARN|WARNING|重试)\]/.test(text)) return "warning";
  if (/^(?:\[SKIP\]|(?:>>\s*)?跳过)/.test(text)) return "skip";

  const action = text.replace(/^\[(?:STEP|OK)\]\s*/, "");
  if (/^(?:\[(?:导航|跳转|翻页|等待导航)\]|导航|跳转|回跳|翻页|已(?:导航|进入|回到|切换)|切换站点)/.test(action)) return "navigation";
  if (/^(?:\[(?:校验|验证|检查)\]|校验|验证|检查|确认)/.test(action)) return "verification";
  if (/^(?:\[(?:点击(?:定位|派发)?|操作|上传|发送)\]|(?:已)?(?:点击|上传|发送|搜索|选择|提取|填写))/.test(action)) return "operation";
  if (level === "SUCCESS" || text.startsWith("[OK]")) return "verification";
}

function backgroundTone(color: string) {
  const channels = [1, 3, 5].map((offset) => {
    const value = parseInt(color.slice(offset, offset + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  const luminance = channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
  return luminance > 0.35 ? "light" : "dark";
}
const environment = ["company", "username", "password", "superbrowser_path", "socket_port"];
const pages = { task: "店铺任务", templates: "回访模板", history: "历史记录", messages: "消息", settings: "设置" };
const mergeRun = (items: Run[], run: Run) => items.some((item) => item.id === run.id)
  ? items.map((item) => item.id === run.id ? run : item)
  : [run, ...items];

export function App() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [editing, setEditing] = useState<Task>();
  const [name, setName] = useState("");
  const [settings, setSettings] = useState<Settings>({ ...defaults });
  const [fixture, setFixture] = useState(false);
  const [selectedRun, selectRun] = useState<string>();
  const [logs, setLogs] = useState<string[]>([]);
  const [progress, setProgress] = useState<Progress>();
  const [prompt, setPrompt] = useState<Prompt>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [page, setPage] = useState<keyof typeof pages>("task");
  const [preferences, setPreferences] = useState<Preferences>({});
  const [backgroundDraft, setBackgroundDraft] = useState<string>();
  const [backgroundImage, setBackgroundImage] = useState<string | null>(null);
  const [stores, setStores] = useState<Store[]>([]);
  const [storeStatus, setStoreStatus] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const storeRequest = useRef(0);
  const autoRefresh = useRef<string | undefined>(undefined);
  const pageContent = useRef<HTMLDivElement>(null);
  const logPanel = useRef<HTMLDivElement>(null);
  const retryDialog = useRef<HTMLDialogElement>(null);
  const backgroundFile = useRef<HTMLInputElement>(null);
  const run = runs.find((item) => item.id === selectedRun);
  const result = run?.result;
  const active = runs.find((item) => !terminal(item.status));
  const retryPrompt = run?.status === "waiting_input" && prompt?.kind === "retry_followup" ? prompt : undefined;

  useEffect(() => {
    const dialog = retryDialog.current;
    if (retryPrompt && dialog && !dialog.open) dialog.showModal();
    if (!retryPrompt && dialog?.open) dialog.close();
  }, [retryPrompt]);

  function edit(task?: Task) {
    storeRequest.current++;
    autoRefresh.current = undefined;
    setStores([]);
    setStoreStatus("");
    setEditing(task);
    setName(task?.name ?? "");
    setSettings({ ...defaults, ...task?.settings });
    setDirty(false);
  }

  useEffect(() => {
    const image = api.loadBackgroundImage().catch((reason: unknown) => {
      setError(String(reason));
      return null;
    });
    Promise.all([api.tasks(), api.runs(), image]).then(([config, history, savedImage]) => {
      setTasks(config.tasks);
      setFixture(config.fixture);
      setPreferences(config.preferences ?? {});
      setBackgroundImage(savedImage);
      setRuns(history);
      edit(config.tasks[0]);
      setLoaded(true);
      selectRun(history[0]?.id);
    }).catch((reason: unknown) => setError(String(reason)));
  }, []);

  useEffect(() => {
    const subscription = api.onRunChanged((updated) => {
      setRuns((items) => mergeRun(items, updated));
      if (updated.status === "waiting_input") selectRun(updated.id);
    });
    void subscription.catch((reason: unknown) => setError(String(reason)));
    return () => { void subscription.then((unsubscribe) => unsubscribe(), () => undefined); };
  }, []);

  useEffect(() => {
    setLogs([]);
    setProgress(undefined);
    setPrompt(undefined);
    if (!selectedRun) return;
    let listening = true;
    void api.subscribe(selectedRun, (update) => {
      if (!listening) return;
      if (update.type === "run" || update.type === "snapshot") {
        setRuns((items) => mergeRun(items, update.run));
        if (terminal(update.run.status)) setPrompt(undefined);
      }
      if (update.type === "snapshot") {
        setLogs(update.snapshot.logs);
        setProgress(update.snapshot.progress ?? undefined);
        setPrompt(update.snapshot.prompt ?? undefined);
      }
      if (update.type === "run" && update.message) setError(update.message);
      if (update.type === "log") setLogs((lines) => [...lines.slice(-399), update.payload.message]);
      if (update.type === "progress") setProgress(update.payload);
      if (update.type === "prompt") setPrompt(update.payload);
      if (update.type === "state") setPrompt(undefined);
    }).catch((reason: unknown) => {
      if (listening) setError(String(reason));
    });
    return () => { listening = false; };
  }, [selectedRun]);

  useEffect(() => {
    pageContent.current?.scrollTo(0, 0);
  }, [page]);

  useEffect(() => {
    const panel = logPanel.current;
    if (page === "task" && panel) panel.scrollTop = panel.scrollHeight;
  }, [logs, page, result?.message]);

  function update(key: string, value: Settings[string]) {
    if (environment.includes(key)) {
      storeRequest.current++;
      setStores([]);
      setStoreStatus("");
      setSettings((previous) => ({ ...previous, [key]: value, store_name: "", store_oauth: "" }));
    } else {
      setSettings((previous) => ({ ...previous, [key]: value }));
    }
    setDirty(true);
  }

  async function refreshStores() {
    const current = ++storeRequest.current;
    setRefreshing(true);
    setStoreStatus("正在获取店铺…");
    try {
      const draft = Object.fromEntries(environment.flatMap((key) => key in settings ? [[key, settings[key]]] : []));
      const list = await api.listStores(editing?.id, draft);
      if (current !== storeRequest.current) return;
      setStores(list);
      const matches = list.filter((item) => settings.store_oauth
        ? item.id === settings.store_oauth : item.name === settings.store_name);
      const selected = matches.length === 1 ? matches[0] : undefined;
      const storeName = selected?.name ?? "";
      const storeId = selected?.id ?? "";
      if (storeName !== (settings.store_name ?? "") || storeId !== (settings.store_oauth ?? "")) {
        setSettings((previous) => ({ ...previous, store_name: storeName, store_oauth: storeId }));
        setDirty(true);
      }
      setStoreStatus(list.length ? `已获取 ${list.length} 家店铺` : "当前账号没有可选店铺");
    } catch (reason) {
      if (current === storeRequest.current) setStoreStatus(String(reason));
    } finally {
      setRefreshing(false);
    }
  }

  useEffect(() => {
    if (!loaded || page !== "task" || active || refreshing || busy) return;
    if (!fixture && (!settings.company || !settings.username ||
      (!settings.password && !editing?.credentials.includes("password")))) return;
    const key = JSON.stringify([editing?.id, ...environment.map((key) => key === "password" ? !!settings.password : settings[key])]);
    if (autoRefresh.current === key) return;
    autoRefresh.current = key;
    void refreshStores();
  }, [loaded, page, editing?.id, active?.id, busy, refreshing, settings.company,
      settings.username, settings.password, settings.superbrowser_path, settings.socket_port]);

  async function savePreferences(next: Preferences) {
    setBusy(true);
    setError("");
    try {
      await api.savePreferences(next);
      setPreferences(next);
      return true;
    } catch (reason) {
      setError(String(reason));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function action(callback: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try { await callback(); }
    catch (reason) { setError(String(reason)); }
    finally { setBusy(false); }
  }

  async function changeBackgroundImage(file: File | null) {
    let image = null;
    if (file) {
      if (file.size > 20 * 1024 * 1024) throw new Error("请选择小于 20 MB 的背景图片。");
      const bitmap = await createImageBitmap(file).catch(() => {
        throw new Error("无法读取图片，请选择有效的 JPG、PNG 或 WebP 文件。");
      });
      try {
        const scale = Math.min(1, 2560 / Math.max(bitmap.width, bitmap.height));
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const context = canvas.getContext("2d");
        if (!context) throw new Error("无法处理背景图片。");
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        image = canvas.toDataURL("image/webp", 0.86);
      } finally {
        bitmap.close();
      }
    }
    await api.saveBackgroundImage(image);
    setBackgroundImage(image);
  }

  function remember(task: Task) {
    setTasks((current) => [...current.filter((item) => item.id !== task.id), task]);
    setEditing(task);
    setName(task.name);
    setSettings({ ...defaults, ...task.settings });
    setDirty(false);
  }

  async function browse(key: string, extensions: string[]) {
    const path = await open({ filters: [{ name: extensions[0].toUpperCase(), extensions }] });
    if (typeof path === "string") update(key, path);
  }

  function field(label: string, key: string, type = "text") {
    const credential = editing?.credentials.includes(key);
    return <label>
      {label}
      <input type={type} autoComplete={type === "password" ? "new-password" : "off"}
        value={String(settings[key] ?? "")} placeholder={credential ? "已保存，留空继续使用" : undefined}
        onChange={(event) => update(key, type === "number" ? Number(event.target.value) : event.target.value)} />
    </label>;
  }

  async function importTask() {
    const path = await open({ title: "选择旧版 config.json", filters: [{ name: "JSON", extensions: ["json"] }] });
    if (typeof path !== "string") return;
    const output = await open({ title: "选择旧版 output 文件夹以导入订单记录", directory: true });
    if (typeof output !== "string" && !await ask("只导入任务配置？旧版已发送的订单记录将不会导入。", { kind: "warning" })) return;
    const task = await api.import(path, typeof output === "string" ? output : null);
    remember(task);
    edit(task);
    setPage("task");
  }

  const plans = preferences.plans ?? [];
  const theme = preferences.theme && Object.hasOwn(themes, preferences.theme)
    ? preferences.theme as keyof typeof themes : "blue";
  const savedBackground = preferences.backgroundColor && colorValue.test(preferences.backgroundColor)
    ? preferences.backgroundColor : defaultBackground;
  const background = backgroundDraft ?? savedBackground;
  const hasWallpaper = backgroundImage?.startsWith("data:image/webp;base64,");
  const appearanceStyle = {
    ...accentStyle(theme),
    "--background-choice": background,
    ...(hasWallpaper ? { "--workspace-image": `url("${backgroundImage}")` } : {}),
  } as CSSProperties;
  const storeId = String(settings.store_oauth ?? "");
  const storeName = String(settings.store_name ?? "");
  const planId = String(settings.followup_plan ?? "");
  const missingPlan = !!planId && !plans.some((plan) => plan.id === planId);
  const legacyFollowup = !("followup_plan" in settings) && !!settings.followup_text;
  const save = () => action(async () => remember(await api.save(editing?.id, name, settings)));
  const selectedChannels = Array.isArray(settings.sales_channels)
    ? [...new Set(settings.sales_channels.map((channel) => channel.trim()).filter(Boolean))]
    : [];
  const channelOptions = new Map(Object.entries(sites));
  for (const channel of selectedChannels) {
    if (!channelOptions.has(channel)) channelOptions.set(channel, channel);
  }
  const channelSummary = selectedChannels.length === 0 ? "全部站点"
    : selectedChannels.length > 3 ? `已选 ${selectedChannels.length} 个站点`
    : selectedChannels.map((channel) => channelOptions.get(channel)).join("、");

  return <div className={page === "task" ? "shell task-shell" : "shell"} data-theme={theme}
    data-tone={backgroundTone(background)} data-wallpaper={hasWallpaper || undefined} style={appearanceStyle}>
    <aside>
      <div className="brand"><span className="brand-icon" aria-hidden="true" /><span>亚马逊售后跟进</span></div>
      <nav className="main-nav" aria-label="页面">
        {(Object.entries(pages) as [keyof typeof pages, string][]).map(([key, label]) =>
          <button type="button" key={key} aria-current={page === key ? "page" : undefined}
            className={page === key ? "selected" : ""} onClick={() => setPage(key)}>{label}</button>)}
      </nav>
      <div className="task-list">
        <div className="section-heading"><h2>已保存任务</h2>
          <button type="button" title="新建任务" aria-label="新建任务" disabled={busy}
            onClick={() => { edit(); setPage("task"); }}>＋</button></div>
        <nav aria-label="任务列表">
          {tasks.map((task) => <button key={task.id} disabled={busy} className={editing?.id === task.id ? "selected" : ""}
            onClick={() => { edit(task); setPage("task"); }}>{task.name}</button>)}
          {!tasks.length && <p className="muted">暂无任务</p>}
        </nav>
      </div>
      <button className="import" disabled={busy || !!active} onClick={() => void action(importTask)}>导入旧版配置</button>
    </aside>
    <main>
      <header>
        <h1>{pages[page]}</h1>
        {fixture && <span className="badge">离线模拟</span>}
      </header>
      <div className="page-content" ref={pageContent}>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="panels" hidden={page !== "task"}>
          <form id="task-form" className="section-band form" onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}>
            <h2>{editing ? "任务配置" : "新建任务"}</h2>
            <label>任务名称<input required value={name} onChange={(event) => { setName(event.target.value); setDirty(true); }} /></label>
            <div className="inline-actions">
              <label>紫鸟店铺
                <select className="task-select" value={stores.some((store) => store.id === storeId) ? storeId : storeName ? "__saved" : ""}
                  disabled={refreshing} onChange={(event) => {
                    const selected = stores.find((store) => store.id === event.target.value);
                    setSettings((previous) => ({ ...previous, store_name: selected?.name ?? "", store_oauth: selected?.id ?? "" }));
                    setDirty(true);
                  }}>
                  <option value="">选择紫鸟店铺</option>
                  {storeName && !stores.some((store) => store.id === storeId) && <option value="__saved">{storeName}</option>}
                  {stores.map((store) => <option key={store.id} value={store.id}>
                    {store.name}{stores.filter((item) => item.name === store.name).length > 1 ? ` · ${store.id.slice(-8)}` : ""}
                  </option>)}
                </select>
              </label>
              <button type="button" disabled={refreshing || !!active} onClick={() => void refreshStores()}>刷新店铺</button>
            </div>
            {storeStatus && <p role="status" className="muted">{storeStatus}</p>}
            <div className="pair">
              <label>
                <span id="target-marketplace-label">目标站点</span>
                <select className="task-select" aria-labelledby="target-marketplace-label" value={String(settings.marketplace ?? "")}
                  onChange={(event) => update("marketplace", event.target.value)}>
                  <option value="">默认（英国）</option>
                  {Object.values(sites).map((site) => <option key={site}>{site}</option>)}
                </select>
              </label>
              <div className="sales-channels">
                <span id="sales-channels-label">实发站点</span>
                <button type="button" className="sales-channel-trigger" popoverTarget="sales-channel-picker"
                  aria-labelledby="sales-channels-label sales-channels-value">
                  <span id="sales-channels-value">{channelSummary}</span>
                </button>
                <div id="sales-channel-picker" className="sales-channel-picker" popover="auto"
                  role="group" aria-labelledby="sales-channels-label">
                  <div className="section-heading">
                    <p className="muted">未勾选时处理全部站点。</p>
                    <button type="button" disabled={!selectedChannels.length} onClick={() => update("sales_channels", [])}>清空</button>
                  </div>
                  <div className="sales-channel-options">
                    {[...channelOptions].map(([channel, label]) =>
                      <label className="toggle" key={channel}>
                        <input type="checkbox" checked={selectedChannels.includes(channel)}
                          onChange={(event) => update("sales_channels", event.target.checked
                            ? [...selectedChannels, channel]
                            : selectedChannels.filter((selected) => selected !== channel))} />
                        {label}
                      </label>)}
                  </div>
                </div>
              </div>
              {field("ASIN（逗号分隔）", "asins")}
              <DateRange start={String(settings.start_date ?? "")} end={String(settings.end_date ?? "")}
                onChange={(start_date, end_date) => { setSettings((previous) => ({ ...previous, start_date, end_date })); setDirty(true); }} />
            </div>
            <PdfDrop active={page === "task"} path={String(settings.pdf_path ?? "")}
              onChange={(path) => update("pdf_path", path)} onError={setError} />
            <div className="inline-actions">
              <label>回访方案<select className="task-select" value={legacyFollowup ? "__legacy" : planId} onChange={(event) => {
                if (event.target.value === "__legacy") {
                  setSettings(({ followup_plan: _previous, ...rest }) => rest);
                  setDirty(true);
                } else update("followup_plan", event.target.value);
              }}>
                <option value="">不发送回访</option>
                {!!settings.followup_text && <option value="__legacy">导入的旧版回访消息</option>}
                {missingPlan && <option value={planId}>方案已删除</option>}
                {plans.map((plan) => <option key={plan.id} value={plan.id}>{plan.name}</option>)}
              </select></label>
              <button type="button" onClick={() => setPage("templates")}>管理方案</button>
            </div>
            <label className="toggle"><input type="checkbox" checked={Boolean(settings.dry_run)}
              onChange={(event) => update("dry_run", event.target.checked)} />发送一笔 PDF，回访前停下</label>
          </form>

          <section className="section-band monitor">
            <div className="section-heading"><h2>运行记录</h2>
              {run && <span className={"badge " + run.status}>{stateLabels[run.status] ?? run.status}</span>}
            </div>
            {runs.length ? <label>选择运行
              <select className="task-select" value={selectedRun ?? ""} onChange={(event) => selectRun(event.target.value)}>
                {runs.map((item) => <option key={item.id} value={item.id}>
                  {item.taskName} · {new Date(item.createdAt * 1000).toLocaleString("zh-CN")}
                </option>)}
              </select>
            </label> : <p className="muted">启动已保存的任务后，这里会显示运行进度和日志。</p>}
            {active && active.id !== selectedRun &&
              <button onClick={() => selectRun(active.id)}>查看当前运行任务</button>}
            {progress && <div className="progress">
              <span>{progress.stage}</span><span>{progress.orderIndex ?? 0} / {progress.orderTotal ?? 0}</span>
              <OrderProgressBar progress={progress} />
            </div>}
            {run && !terminal(run.status) && <div className="buttons">
              {run.status === "running" && <button disabled={busy} onClick={() => void action(() => api.control(run.id, "pause"))}>暂停</button>}
              {run.status === "paused" && <button disabled={busy} onClick={() => void action(() => api.control(run.id, "resume"))}>继续</button>}
              {run.status !== "stopping" ? <button disabled={busy} onClick={() => void action(() => api.control(run.id, "stop"))}>停止</button> :
                <button className="danger" disabled={busy} onClick={() => void action(async () => {
                  if (await ask("强制结束后需要在卖家后台核对发送结果。确定结束？", { kind: "warning" })) await api.control(run.id, "force");
                })}>强制结束</button>}
            </div>}
            {prompt && !retryPrompt && run && run.status === "waiting_input" && <div className="prompt" role="alert">
              <p>{prompt.message}</p><div className="buttons">
                {prompt.choices.map((choice) => <button key={choice} disabled={busy}
                  onClick={() => void action(() => api.respond(run.id, prompt.promptId, choice))}>{actions[choice] ?? choice}</button>)}
              </div>
            </div>}
            {result && (typeof result.successCount === "number" || result.feishuSync === "pending_review") && <div className="result">
              {typeof result.successCount === "number" &&
                <p>成功 {result.successCount} · 失败 {result.failCount ?? 0}
                  {typeof result.skipCount === "number" && ` · 跳过 ${result.skipCount}`}</p>}
              {result.feishuSync === "pending_review" && <p>飞书回传待核对</p>}
            </div>}
            <h3>实时日志</h3>
            <div ref={logPanel} className="terminal" role="log" tabIndex={0}>
              {logs.map((line, index) => {
                const prefix = logPrefix.exec(line);
                const message = prefix ? line.slice(prefix[0].length) : line;
                return <div key={index} data-log-kind={logKind(message, prefix?.[1])}>{message}</div>;
              })}
              {result?.message && <div data-log-kind="error">{result.message}</div>}
              {!logs.length && !result?.message && <span className="muted">暂无日志</span>}
            </div>
          </section>
        </div>
        <div hidden={page !== "templates"}>
          <Templates plans={plans} busy={busy} save={(plans) => savePreferences({ ...preferences, plans })} />
        </div>
        <div hidden={page !== "history"}>
          <History runs={runs} labels={stateLabels} busy={busy} active={!!active} visible={page === "history"} action={action}
            onImported={setRuns} onView={(id) => { selectRun(id); setPage("task"); }} />
        </div>
        {page === "messages" && <Messages running={!!active} />}
        {page === "settings" && <div className="settings-page">
          <form className="section-band form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
            <div className="section-heading"><h2>基础环境</h2><span className="muted">{name || "新建任务"}</span></div>
            {!editing && <label>任务名称<input required value={name} onChange={(event) => { setName(event.target.value); setDirty(true); }} /></label>}
            <div className="pair">{field("紫鸟公司", "company")}{field("紫鸟 API 端口", "socket_port", "number")}</div>
            <div className="pair">{field("紫鸟用户名", "username")}{field("紫鸟密码", "password", "password")}</div>
            <div className="inline-actions">{field("紫鸟启动程序", "superbrowser_path")}
              <button type="button" onClick={() => void action(() => browse("superbrowser_path", ["exe"]))}>选择文件</button></div>
            <details><summary>飞书回传</summary>
              <div className="pair">{field("App ID", "feishu_app_id")}{field("App Secret", "feishu_app_secret", "password")}</div>
              <div className="pair">{field("美规回传表 ID", "feishu_report_table_id")}{field("产品映射表 ID", "feishu_product_table_id")}</div>
              {field("欧规回传表 ID", "feishu_eu_table_id")}
              <div className="pair">{field("App Token", "feishu_app_token", "password")}{field("Wiki Token", "feishu_wiki_token", "password")}</div>
              {field("产品映射表链接", "feishu_product_table_url")}
            </details>
            <div className="buttons"><button className="primary" type="submit" disabled={busy || refreshing}>保存环境设置</button></div>
          </form>
          <section className="section-band">
            <h2>外观</h2>
            <div className="theme-row"><span>主题颜色</span><div className="palette" aria-label="主题颜色">
              {(Object.keys(themes) as (keyof typeof themes)[]).map((key) => <button type="button" key={key}
                style={accentStyle(key)}
                disabled={busy} title={themes[key]} aria-label={themes[key]} aria-pressed={theme === key}
                onClick={() => void savePreferences({ ...preferences, theme: key })} />)}
            </div><span className="muted">{themes[theme]}</span></div>
            <div className="appearance-row">
              <label className="background-color">背景颜色
                <input type="color" value={background} disabled={busy || !loaded}
                  onChange={(event) => setBackgroundDraft(event.target.value)} />
              </label>
              <button type="button" disabled={busy || !loaded || background === savedBackground}
                onClick={() => void savePreferences({ ...preferences, backgroundColor: background }).then((saved) => {
                  if (saved) setBackgroundDraft(undefined);
                })}>应用颜色</button>
              <button type="button" disabled={busy || !loaded || (background === defaultBackground && savedBackground === defaultBackground)}
                onClick={() => void savePreferences({ ...preferences, backgroundColor: defaultBackground }).then((saved) => {
                  if (saved) setBackgroundDraft(undefined);
                })}>恢复默认</button>
            </div>
            <div className="appearance-row">
              <span>背景图片</span>
              <input ref={backgroundFile} type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" hidden
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = "";
                  if (file) void action(() => changeBackgroundImage(file));
                }} />
              <button type="button" disabled={busy || !loaded} onClick={() => backgroundFile.current?.click()}>
                {backgroundImage ? "更换图片" : "导入图片"}
              </button>
              {backgroundImage && <button type="button" disabled={busy}
                onClick={() => void action(() => changeBackgroundImage(null))}>移除图片</button>}
            </div>
          </section>
        </div>}
      </div>
    </main>
    <dialog ref={retryDialog} className="date-dialog" aria-labelledby="retry-followup-title"
      onCancel={(event) => {
        event.preventDefault();
        if (run && retryPrompt && !busy) void action(() => api.respond(run.id, retryPrompt.promptId, "defer"));
      }}>
      {retryPrompt && run && <div className="retry-followup">
        <h2 id="retry-followup-title">核对上次回访</h2>
        <p>{retryPrompt.message}</p>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="buttons">
          {[...retryPrompt.choices].reverse().map((choice) => <button key={choice} type="button" disabled={busy}
            className={choice === "retry" ? "primary" : undefined}
            onClick={() => void action(() => api.respond(run.id, retryPrompt.promptId, choice))}>
            {actions[choice] ?? choice}
          </button>)}
        </div>
      </div>}
    </dialog>
    {page === "task" && <footer className="buttons task-actions" aria-label="店铺任务操作">
        <button type="submit" form="task-form" disabled={busy || refreshing}>保存配置</button>
        <button type="button" className="primary" disabled={busy || refreshing || dirty || !editing || !!active || missingPlan || (!fixture && !storeId)}
          onClick={() => void action(async () => {
            if (!editing || (!fixture && !await ask(
              "此任务会向所选订单发送说明书 PDF。请确认店铺、日期、ASIN 和附件。", { kind: "warning", title: "确认启动" }
            ))) return;
            const started = await api.start(editing.id);
            setRuns((items) => items.some((item) => item.id === started.id) ? items : [started, ...items]);
            selectRun(started.id);
          })}>启动任务</button>
        {editing && <button type="button" className="quiet danger" disabled={busy || !!active}
          onClick={() => void action(async () => {
            if (!await ask("删除此任务配置？历史运行记录仍会保留。")) return;
            await api.remove(editing.id);
            setTasks((items) => items.filter((task) => task.id !== editing.id));
            edit();
          })}>删除</button>}
    </footer>}
  </div>;
}

function OrderProgressBar({ progress }: { progress: Progress }) {
  const counts = progress.orderOutcomes;
  if (!counts?.total) {
    return progress.orderTotal ? <progress value={progress.orderIndex ?? 0} max={progress.orderTotal} /> : null;
  }

  const { failed, success, skipped, total } = counts;
  const label = `当前页 · 失败 ${failed} · 发送成功 ${success} · 跳过 ${skipped}`;
  return <div className="order-progress-bar" role="progressbar" aria-label="订单执行进度"
    aria-valuemin={0} aria-valuemax={total} aria-valuenow={failed + success + skipped}
    aria-valuetext={label} title={label}>
    {(["failed", "success", "skipped"] as const).map((outcome) =>
      <span key={outcome} className={outcome} style={{ width: `${counts[outcome] / total * 100}%` }} />)}
  </div>;
}
