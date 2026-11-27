use crate::{
    history,
    store::{self, Config, Outcome, Settings, Task},
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, VecDeque},
    fs,
    io::{BufRead, BufReader, Read, Write},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{mpsc, Mutex},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{ipc::Channel, AppHandle, Emitter, Manager, State};

const MAX_FRAME: usize = 1024 * 1024;
const BACKGROUND_IMAGE_LIMIT: usize = 4 * 1024 * 1024;
const WEBP_PREFIX: &str = "data:image/webp;base64,";
const STOP_GRACE: Duration = Duration::from_secs(15);

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Run {
    pub(crate) id: String,
    pub(crate) task_id: String,
    pub(crate) task_name: String,
    pub(crate) status: String,
    pub(crate) created_at: u64,
    pub(crate) fixture: bool,
    #[serde(default)]
    pub(crate) result: Option<Value>,
    #[serde(default)]
    pub(crate) store_id: Option<String>,
    #[serde(default)]
    pub(crate) store_name: Option<String>,
    #[serde(default)]
    pub(crate) plan_id: Option<String>,
    #[serde(default)]
    pub(crate) plan_name: Option<String>,
    #[serde(default)]
    pub(crate) order_history: bool,
}

struct Active {
    id: String,
    tx: mpsc::Sender<Control>,
}

struct Control {
    kind: String,
    payload: Value,
}

pub struct Desktop {
    root: PathBuf,
    inner: Mutex<Inner>,
    fixture: bool,
}

struct Inner {
    config: Config,
    runs: Vec<Run>,
    active: Option<Active>,
    snapshots: HashMap<String, Snapshot>,
    exiting: bool,
    refreshing_stores: bool,
    pending_history: Option<history::Backup>,
}

#[derive(Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct Snapshot {
    progress: Option<Value>,
    prompt: Option<Value>,
    logs: VecDeque<String>,
    #[serde(skip)]
    listener: Option<Channel<Value>>,
}

impl Desktop {
    pub fn open(root: PathBuf) -> Outcome<Self> {
        let config = store::load_config(&root)?;
        let path = root.join("runs.json");
        let mut runs: Vec<Run> = if path.exists() {
            store::read(&path)?
        } else {
            Vec::new()
        };
        let mut recovered = false;
        for run in &mut runs {
            if !is_terminal(&run.status) {
                run.status = "interrupted".into();
                recovered = true;
            }
            run.order_history = history::has_batch_orders(&root, &run.id);
        }
        if recovered {
            store::write(&path, &runs)?;
        }
        Ok(Self {
            root,
            inner: Mutex::new(Inner {
                config,
                runs,
                active: None,
                snapshots: HashMap::new(),
                exiting: false,
                refreshing_stores: false,
                pending_history: None,
            }),
            fixture: cfg!(debug_assertions)
                && std::env::var("AMAZON_RPA_MODE").as_deref() == Ok("fixture"),
        })
    }

    pub fn is_active(&self) -> bool {
        self.inner.lock().unwrap().active.is_some()
    }

    pub fn apply_window_theme(&self, app: &AppHandle) {
        let inner = self.inner.lock().unwrap();
        crate::window_theme::apply(app, &inner.config.preferences);
    }

    pub fn exit_when_stopped(&self) -> bool {
        let mut inner = self.inner.lock().unwrap();
        inner.exiting = true;
        if let Some(active) = &inner.active {
            let _ = active.tx.send(Control {
                kind: "stop".into(),
                payload: Value::Null,
            });
            false
        } else {
            true
        }
    }
}

pub(crate) fn is_terminal(status: &str) -> bool {
    matches!(status, "completed" | "stopped" | "failed" | "interrupted")
}

#[tauri::command]
pub fn list_tasks(state: State<Desktop>) -> Value {
    let inner = state.inner.lock().unwrap();
    json!({"tasks": inner.config.tasks, "preferences": inner.config.preferences, "fixture": state.fixture})
}

#[tauri::command]
pub fn save_preferences(app: AppHandle, state: State<Desktop>, preferences: Settings) -> Outcome<()> {
    if serde_json::to_vec(&preferences).map_err(|error| error.to_string())?.len() > MAX_FRAME / 2 {
        return Err("回访方案内容过长".into());
    }
    let mut inner = state.inner.lock().unwrap();
    let window_colors_changed = ["theme", "backgroundColor"]
        .iter()
        .any(|key| inner.config.preferences.get(*key) != preferences.get(*key));
    let mut next = inner.config.clone();
    next.preferences = preferences;
    store::write(&state.root.join("config.json"), &next)?;
    inner.config = next;
    drop(inner);
    if window_colors_changed {
        state.apply_window_theme(&app);
    }
    Ok(())
}

#[tauri::command]
pub fn load_background_image(state: State<Desktop>) -> Outcome<Option<String>> {
    let path = state.root.join("background-image.json");
    if !path.exists() {
        return Ok(None);
    }
    store::read(&path).map(Some)
}

#[tauri::command]
pub fn save_background_image(state: State<Desktop>, image: Option<String>) -> Outcome<()> {
    write_background_image(&state.root, image.as_deref())
}

fn write_background_image(root: &Path, image: Option<&str>) -> Outcome<()> {
    let path = root.join("background-image.json");
    if let Some(image) = image {
        if image.len() > BACKGROUND_IMAGE_LIMIT
            || !image.strip_prefix(WEBP_PREFIX).is_some_and(|data| {
                data.starts_with("UklGR") && data.bytes().all(|byte| {
                    byte.is_ascii_alphanumeric() || matches!(byte, b'+' | b'/' | b'=')
                })
            })
        {
            return Err("无法保存背景图片，请选择较小的 JPG、PNG 或 WebP 文件。".into());
        }
        return store::write(&path, &image);
    }
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.to_string()),
    }
}

#[cfg(test)]
mod background_image_tests {
    use super::*;

    #[test]
    fn background_image_survives_invalid_replacement_and_can_be_removed() {
        let directory = tempfile::tempdir().unwrap();
        let root = directory.path();
        let path = root.join("background-image.json");
        let image = "data:image/webp;base64,UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA";

        write_background_image(root, Some(image)).unwrap();
        assert!(write_background_image(root, Some("data:image/svg+xml;base64,AAAA")).is_err());
        assert!(write_background_image(root, Some(&"a".repeat(BACKGROUND_IMAGE_LIMIT + 1))).is_err());
        assert_eq!(store::read::<String>(&path).unwrap(), image);

        write_background_image(root, None).unwrap();
        write_background_image(root, None).unwrap();
        assert!(!path.exists());
    }
}

#[tauri::command]
pub async fn list_stores(app: AppHandle, task_id: Option<String>, draft: Settings) -> Outcome<Value> {
    let state = app.state::<Desktop>();
    let fixture = state.fixture;
    let (mut command, settings) = {
        let mut inner = state.inner.lock().unwrap();
        if inner.active.is_some() || inner.exiting || inner.refreshing_stores {
            return Err("请等待当前操作结束后刷新店铺".into());
        }
        let task = inner.config.tasks.iter().find(|task| Some(&task.id) == task_id.as_ref());
        let settings = if fixture { Settings::new() } else {
            store::settings_for_store_list(&state.root, task, &draft)?
        };
        let command = runner_command(&app, fixture)?;
        inner.refreshing_stores = true;
        (command, settings)
    };
    let result = tauri::async_runtime::spawn_blocking(move || {
        command.arg("--list-stores").env_remove("AMAZON_RPA_IN_JOB");
        let mut input = serde_json::to_vec(&json!({"v":1,"type":"list_stores","payload":{"config":settings}}))
            .map_err(|error| error.to_string())?;
        input.push(b'\n');
        if input.len() > MAX_FRAME {
            return Err("紫鸟配置过长".into());
        }
        let mut child = command.spawn().map_err(|error| error.to_string())?;
        let write = child.stdin.take().ok_or_else(|| "无法连接紫鸟执行器".to_owned())
            .and_then(|mut stdin| stdin.write_all(&input).map_err(|error| error.to_string()));
        let output = child.wait_with_output().map_err(|error| error.to_string())?;
        write?;
        let frame: Value = serde_json::from_slice(&output.stdout)
            .map_err(|_| "紫鸟执行器返回了无效数据".to_owned())?;
        if frame["v"].as_u64() != Some(1) {
            return Err("紫鸟执行器协议版本不一致".into());
        }
        match frame["type"].as_str() {
            Some("stores") if output.status.success() && frame["payload"]["stores"].is_array() =>
                Ok(frame["payload"]["stores"].clone()),
            Some("error") => Err(frame["payload"]["message"].as_str().unwrap_or("获取紫鸟店铺失败").to_owned()),
            _ => Err("获取紫鸟店铺失败".into()),
        }
    }).await;
    state.inner.lock().unwrap().refreshing_stores = false;
    result.map_err(|error| error.to_string())?
}

#[tauri::command]
pub fn save_task(
    state: State<Desktop>,
    id: Option<String>,
    name: String,
    settings: Settings,
) -> Outcome<Task> {
    let mut inner = state.inner.lock().unwrap();
    if inner.active.is_some() && id.as_ref().and_then(|id| {
        inner.config.tasks.iter().find(|task| &task.id == id)
    }).and_then(|task| task.settings.get("store_oauth")) != settings.get("store_oauth") {
        return Err("请先结束当前运行再更改任务的店铺".into());
    }
    store::save_task(&state.root, &mut inner.config, id, name, settings)
}

#[tauri::command]
pub fn delete_task(state: State<Desktop>, id: String) -> Outcome<()> {
    let mut inner = state.inner.lock().unwrap();
    if inner.active.is_some() {
        return Err("请先结束当前运行".into());
    }
    store::delete_task(&state.root, &mut inner.config, &id)
}

#[tauri::command]
pub fn import_legacy(
    state: State<Desktop>,
    path: PathBuf,
    output: Option<PathBuf>,
) -> Outcome<Task> {
    let mut inner = state.inner.lock().unwrap();
    if inner.active.is_some() {
        return Err("请先结束当前运行".into());
    }
    store::import_legacy(&state.root, &mut inner.config, &path, output.as_deref())
}

#[tauri::command]
pub fn list_runs(state: State<Desktop>) -> Vec<Run> {
    state.inner.lock().unwrap().runs.clone()
}

#[tauri::command]
pub fn list_followup_messages(state: State<Desktop>) -> Outcome<history::FollowupMessages> {
    let inner = state.inner.lock().unwrap();
    history::followup_messages(&state.root, &inner.config, &inner.runs)
}

#[tauri::command]
pub fn complete_followup(
    state: State<Desktop>,
    ledger_key: String,
    order_id: String,
) -> Outcome<history::FollowupMessage> {
    let inner = state.inner.lock().unwrap();
    if inner.active.is_some() {
        return Err("任务结束后可标记订单已处理".into());
    }
    history::complete_followup(&state.root, &inner.config, &ledger_key, &order_id)
}

#[tauri::command]
pub fn list_order_outcomes(
    state: State<Desktop>,
    run_ids: Vec<String>,
    outcome: history::OrderOutcome,
) -> Outcome<Vec<history::BatchOutcome>> {
    let inner = state.inner.lock().unwrap();
    history::order_outcomes(&state.root, &inner.runs, &run_ids, outcome)
}

#[tauri::command]
pub fn export_order_history(
    state: State<Desktop>,
    path: PathBuf,
    run_ids: Option<Vec<String>>,
) -> Outcome<usize> {
    let inner = state.inner.lock().unwrap();
    if inner.active.is_some() {
        return Err("请先结束当前运行".into());
    }
    history::export(&state.root, &inner.config, &inner.runs, &path, run_ids.as_deref())
}

#[tauri::command]
pub fn preview_order_history(state: State<Desktop>, path: PathBuf) -> Outcome<history::Preview> {
    let mut inner = state.inner.lock().unwrap();
    inner.pending_history = None;
    if inner.active.is_some() {
        return Err("请先结束当前运行".into());
    }
    let backup = history::load(&path)?;
    let preview = history::preview(&state.root, &inner.config, &inner.runs, &backup)?;
    inner.pending_history = Some(backup);
    Ok(preview)
}

#[tauri::command]
pub fn finish_order_history_import(state: State<Desktop>, confirm: bool) -> Outcome<Vec<Run>> {
    let mut inner = state.inner.lock().unwrap();
    let pending = inner.pending_history.take();
    if confirm {
        if inner.active.is_some() {
            return Err("请先结束当前运行".into());
        }
        let backup = pending.ok_or("请先预览要导入的订单记录")?;
        inner.runs = history::import(&state.root, &inner.config, &inner.runs, backup)?;
    }
    Ok(inner.runs.clone())
}

#[tauri::command]
pub fn subscribe_run(state: State<Desktop>, id: String, channel: Channel<Value>) -> Outcome<()> {
    let mut inner = state.inner.lock().unwrap();
    let run = inner
        .runs
        .iter()
        .find(|run| run.id == id)
        .ok_or("记录不存在")?
        .clone();
    let snapshot = inner
        .snapshots
        .entry(id.clone())
        .or_insert_with(|| Snapshot {
            logs: read_run_logs(&state.root, &id),
            ..Snapshot::default()
        });
    channel
        .send(json!({"type":"snapshot","run":run,"snapshot":snapshot}))
        .map_err(|_| "无法连接日志视图".to_owned())?;
    snapshot.listener = Some(channel);
    Ok(())
}

#[tauri::command]
pub fn start_run(app: AppHandle, state: State<Desktop>, task_id: String) -> Outcome<Run> {
    let mut inner = state.inner.lock().unwrap();
    if inner.active.is_some() || inner.exiting || inner.refreshing_stores {
        return Err("请等待当前任务或店铺刷新结束".into());
    }
    let task = inner
        .config
        .tasks
        .iter()
        .find(|task| task.id == task_id)
        .ok_or("任务不存在")?;
    let mut settings = store::settings_for_run(&state.root, task, state.fixture)?;
    let plan_id = settings.get("followup_plan").and_then(Value::as_str);
    let plan_name = match plan_id {
        Some("") => Some("不发送回访".into()),
        Some(id) => inner.config.preferences.get("plans").and_then(Value::as_array)
            .and_then(|plans| plans.iter().find(|plan| plan["id"].as_str() == Some(id)))
            .and_then(|plan| plan["name"].as_str()).map(str::to_owned),
        None if settings.get("followup_text").and_then(Value::as_str).is_some_and(|text| !text.trim().is_empty()) => {
            Some("导入的旧版回访消息".into())
        }
        None => Some("不发送回访".into()),
    };
    let plan_id = plan_id.map(str::to_owned);
    store::resolve_followup(&inner.config, &mut settings)?;
    let mut payload = json!({"dataDir":state.root,"config":settings,"taskId":task.id});
    if !state.fixture {
        payload["ledgerDir"] = json!(store::prepare_order_ledger(&state.root, &inner.config, &task.settings, false)?);
    }
    let mut command = runner_command(&app, state.fixture)?;
    let run = Run {
        id: uuid::Uuid::new_v4().to_string(),
        task_id,
        task_name: task.name.clone(),
        status: "starting".into(),
        fixture: state.fixture,
        store_id: store::store_id(&task.settings).map(str::to_owned),
        store_name: task.settings.get("store_name").and_then(Value::as_str).map(str::to_owned),
        plan_id,
        plan_name,
        order_history: false,
        result: None,
        created_at: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs(),
    };
    inner.runs.insert(0, run.clone());
    if let Err(error) = store::write(&state.root.join("runs.json"), &inner.runs) {
        inner.runs.remove(0);
        return Err(error);
    }
    let (tx, rx) = mpsc::channel();
    inner.active = Some(Active {
        id: run.id.clone(),
        tx,
    });
    inner.snapshots.insert(run.id.clone(), Snapshot::default());
    let id = run.id.clone();
    thread::spawn(move || {
        let execution = supervise(&app, &mut command, &id, payload, rx);
        finish(&app, &id, execution);
    });
    Ok(run)
}

#[tauri::command]
pub fn control_run(
    app: AppHandle,
    state: State<Desktop>,
    id: String,
    action: String,
) -> Outcome<()> {
    let mut inner = state.inner.lock().unwrap();
    let run = inner
        .runs
        .iter()
        .find(|run| run.id == id)
        .ok_or("运行已结束")?;
    let allowed = match action.as_str() {
        "stop" => matches!(
            run.status.as_str(),
            "starting" | "running" | "paused" | "waiting_input"
        ),
        "force" => run.status == "stopping",
        "pause" | "resume" => matches!(run.status.as_str(), "running" | "paused"),
        _ => false,
    };
    if !allowed {
        return Err("当前运行无法接受此操作".into());
    }
    send_control(&inner, &id, action.clone(), Value::Null)?;
    if action == "stop" {
        change_status(&app, &mut inner, &id, "stopping");
    }
    Ok(())
}

#[tauri::command]
pub fn respond_to_prompt(
    state: State<Desktop>,
    id: String,
    prompt_id: String,
    choice: String,
) -> Outcome<()> {
    let inner = state.inner.lock().unwrap();
    let prompt = inner
        .snapshots
        .get(&id)
        .and_then(|snapshot| snapshot.prompt.as_ref())
        .ok_or("确认已失效")?;
    if prompt["promptId"] != prompt_id
        || !prompt["choices"]
            .as_array()
            .is_some_and(|choices| choices.iter().any(|allowed| allowed == &choice))
    {
        return Err("确认已失效或选项无效".into());
    }
    send_control(
        &inner,
        &id,
        "prompt_response".into(),
        json!({"promptId":prompt_id,"choice":choice}),
    )
}

fn send_control(inner: &Inner, id: &str, kind: String, payload: Value) -> Outcome<()> {
    inner
        .active
        .as_ref()
        .filter(|active| active.id == id)
        .ok_or("运行已结束")?
        .tx
        .send(Control { kind, payload })
        .map_err(|_| "执行器已退出".into())
}

fn runner_command(app: &AppHandle, fixture: bool) -> Outcome<Command> {
    let mut command = if cfg!(debug_assertions) {
        let root = store::project_dir();
        let python = root.join(".venv/Scripts/python.exe");
        if !python.is_file() {
            return Err(
                "未找到项目 .venv，请在项目根目录运行 uv sync --locked --managed-python".into(),
            );
        }
        let mut cmd = Command::new(python);
        cmd.current_dir(root)
            .env_remove("PYTHONHOME")
            .env_remove("PYTHONPATH")
            .args(["-u", "-m", "amazon_rpa.runner"]);
        cmd
    } else {
        let path = app
            .path()
            .resource_dir()
            .map_err(|e| e.to_string())?
            .join("rpa-runner/rpa-runner.exe");
        if !path.is_file() {
            return Err("安装包中的 Python 执行器缺失".into());
        }
        let mut cmd = Command::new(path);
        cmd.env_remove("PYTHONPATH").env_remove("PYTHONHOME");
        cmd
    };
    command
        .arg("--stdio")
        .env("AMAZON_RPA_IN_JOB", if cfg!(windows) { "1" } else { "0" })
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if fixture {
        command.arg("--fixture");
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    Ok(command)
}

enum Pipe {
    Frame(Value),
    Fault(&'static str),
    Eof,
}

fn read_protocol(stdout: impl Read, tx: mpsc::SyncSender<Pipe>) {
    let mut reader = BufReader::new(stdout);
    loop {
        let mut line = Vec::new();
        match reader
            .by_ref()
            .take((MAX_FRAME + 1) as u64)
            .read_until(b'\n', &mut line)
        {
            Ok(0) => {
                let _ = tx.send(Pipe::Eof);
                break;
            }
            Ok(_) if line.len() <= MAX_FRAME && line.last() == Some(&b'\n') => {
                if let Ok(message) = serde_json::from_slice(&line) {
                    if tx.send(Pipe::Frame(message)).is_err() {
                        break;
                    }
                    continue;
                }
                let _ = tx.send(Pipe::Fault("执行器输出了无效 JSON"));
                break;
            }
            _ => {
                let _ = tx.send(Pipe::Fault("执行器输出超长或未完整结束的消息"));
                break;
            }
        }
    }
}

fn send_frame(stdin: &mut impl Write, id: &str, kind: &str, payload: Value) -> Outcome<()> {
    let mut message =
        json!({"v":1,"type":kind,"runId":id,"requestId":uuid::Uuid::new_v4().to_string()});
    if !payload.is_null() {
        message["payload"] = payload;
    }
    let mut bytes = serde_json::to_vec(&message).map_err(|e| e.to_string())?;
    if bytes.len() >= MAX_FRAME {
        return Err("执行器请求过大".into());
    }
    bytes.push(b'\n');
    stdin
        .write_all(&bytes)
        .and_then(|_| stdin.flush())
        .map_err(|_| "执行器管道已关闭".into())
}

fn supervise(
    app: &AppHandle,
    command: &mut Command,
    id: &str,
    payload: Value,
    controls: mpsc::Receiver<Control>,
) -> Outcome<Value> {
    let mut child = command
        .spawn()
        .map_err(|e| format!("无法启动执行器（{e}）"))?;
    // Python waits for start, so it cannot create a Playwright driver before assignment.
    let job = match job::Job::attach(&child) {
        Ok(job) => job,
        Err(error) => {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error);
        }
    };
    let (tx, frames) = mpsc::sync_channel(256);
    let stdout = child.stdout.take().expect("piped stdout");
    let stderr = child.stderr.take().expect("piped stderr");
    let mut stdin = child.stdin.take().expect("piped stdin");
    thread::spawn(move || read_protocol(stdout, tx));
    thread::spawn(move || {
        let _ = std::io::copy(&mut BufReader::new(stderr), &mut std::io::sink());
    });

    let result = (|| -> Outcome<Value> {
        let Ok(Pipe::Frame(hello)) = frames.recv_timeout(Duration::from_secs(12)) else {
            return Err("执行器未完成协议握手".into());
        };
        if hello["v"] != 1 || hello["type"] != "hello" {
            return Err("执行器未完成协议握手".into());
        }
        if payload.get("ledgerDir").is_some() && hello["payload"]["orderLedger"] != "store-id" {
            return Err("执行器版本过旧，无法读取店铺 ID 订单账本，请更新桌面应用".into());
        }
        match controls.try_recv() {
            Ok(control) if matches!(control.kind.as_str(), "stop" | "force") => {
                return Ok(json!({"outcome":"stopped"}));
            }
            _ => {}
        }
        send_frame(&mut stdin, id, "start", payload)?;
        let mut last_seq = 0;
        let mut terminal = None;
        let mut terminal_since = None;
        let mut stopping_since: Option<Instant> = None;
        let mut exit = None;
        let mut eof = false;

        loop {
            for control in controls.try_iter().take(16) {
                if control.kind == "force" {
                    return Err("已强制终止执行器，需核对发送结果".into());
                }
                if terminal.is_none() && exit.is_none() {
                    if control.kind == "stop" {
                        if stopping_since.is_some() {
                            continue;
                        }
                        stopping_since = Some(Instant::now());
                    }
                    send_frame(&mut stdin, id, &control.kind, control.payload)?;
                }
            }
            if stopping_since.is_some_and(|since| since.elapsed() >= STOP_GRACE) {
                return Err("停止等待超时，已终止执行器，请核对发送结果".into());
            }
            if terminal_since
                .is_some_and(|since: Instant| since.elapsed() >= Duration::from_secs(5))
            {
                return Err("执行器未按协议退出".into());
            }
            match frames.recv_timeout(Duration::from_millis(75)) {
                Ok(Pipe::Frame(frame)) => {
                    if frame["v"] != 1 || frame["runId"] != id {
                        return Err("执行器消息版本或运行编号无效".into());
                    }
                    let kind = frame["type"].as_str().ok_or("执行器消息缺少类型")?;
                    if matches!(kind, "ack" | "error") && frame["requestId"].is_string() {
                        if kind == "error" {
                            handle_event(
                                app,
                                id,
                                "log",
                                json!({"message":"当前操作已失效或被执行器拒绝。"}),
                            );
                        }
                        continue;
                    }
                    let seq = frame["seq"].as_u64().ok_or("执行器消息缺少序号")?;
                    if seq != last_seq + 1 || terminal.is_some() {
                        return Err("执行器消息顺序无效".into());
                    }
                    last_seq = seq;
                    let payload = frame["payload"].clone();
                    if kind == "result" {
                        if !matches!(
                            payload["outcome"].as_str(),
                            Some("completed" | "stopped" | "failed")
                        ) {
                            return Err("执行器返回了无效终态".into());
                        }
                        terminal = Some(payload);
                        terminal_since = Some(Instant::now());
                    } else {
                        handle_event(app, id, kind, payload);
                    }
                }
                Ok(Pipe::Fault(error)) => return Err(error.into()),
                Ok(Pipe::Eof) | Err(mpsc::RecvTimeoutError::Disconnected) => eof = true,
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
            if exit.is_none() {
                exit = child.try_wait().map_err(|e| e.to_string())?;
            }
            if eof {
                if let Some(exit) = exit {
                    if exit.success() {
                        return terminal.ok_or("执行器在返回运行结果前退出".into());
                    }
                    return Err("执行器异常退出，请核对发送结果".into());
                }
                terminal_since.get_or_insert_with(Instant::now);
                thread::sleep(Duration::from_millis(20));
            }
        }
    })();

    drop(stdin);
    drop(job);
    if child.try_wait().ok().flatten().is_none() {
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}

const LOG_LIMIT: usize = 400;

fn read_run_logs(root: &Path, id: &str) -> VecDeque<String> {
    let dir = root.join("logs");
    let prefix = format!("{id}.");
    let active = dir.join(format!("{id}.log"));
    let mut archives: Vec<_> = fs::read_dir(&dir)
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
        .filter_map(|entry| {
            let name = entry.file_name();
            let archive = name
                .to_str()?
                .strip_prefix(prefix.as_str())?
                .strip_suffix(".log")?;
            let (timestamp, index) = match archive.split_once('.') {
                Some((timestamp, counter)) => (timestamp, counter.parse::<u64>().ok()?),
                None => (archive, 1),
            };
            let time =
                chrono::NaiveDateTime::parse_from_str(timestamp, "%Y-%m-%d_%H-%M-%S_%6f").ok()?;
            entry
                .file_type()
                .ok()?
                .is_file()
                .then(|| (time, index, entry.path()))
        })
        .collect();
    archives.sort_unstable();
    let mut files: Vec<_> = archives.into_iter().map(|(_, _, path)| path).collect();
    if active.is_file() {
        files.push(active);
    }
    if files.is_empty() {
        files.push(root.join("output").join(id).join("execution.log"));
    }
    let mut logs = VecDeque::new();
    for path in files.into_iter().rev() {
        if let Ok(file) = fs::File::open(path) {
            let remaining = LOG_LIMIT - logs.len();
            let mut tail = VecDeque::new();
            for line in BufReader::new(file).lines().map_while(Result::ok) {
                push_log(&mut tail, line, remaining);
            }
            while let Some(line) = tail.pop_back() {
                logs.push_front(line);
            }
            if logs.len() == LOG_LIMIT {
                break;
            }
        }
    }
    logs
}

fn push_log(logs: &mut VecDeque<String>, entry: String, limit: usize) {
    if logs.len() == limit {
        logs.pop_front();
    }
    logs.push_back(entry);
}

fn send_update(inner: &mut Inner, id: &str, message: Value) {
    if let Some(snapshot) = inner.snapshots.get_mut(id) {
        if snapshot
            .listener
            .as_ref()
            .is_some_and(|ch| ch.send(message).is_err())
        {
            snapshot.listener = None;
        }
    }
}

fn change_status(app: &AppHandle, inner: &mut Inner, id: &str, status: &str) {
    if let Some(run) = inner.runs.iter_mut().find(|run| run.id == id) {
        run.status = status.into();
        let _ = app.emit("run-changed", &*run);
        let update = json!({"type":"run","run":run});
        send_update(inner, id, update);
    }
}

fn handle_event(app: &AppHandle, id: &str, kind: &str, payload: Value) {
    let state = app.state::<Desktop>();
    let mut inner = state.inner.lock().unwrap();
    let stopping = inner
        .runs
        .iter()
        .any(|run| run.id == id && run.status == "stopping");
    let snapshot = inner.snapshots.entry(id.into()).or_default();
    match kind {
        "log" => {
            if let Some(message) = payload["message"].as_str() {
                push_log(&mut snapshot.logs, message.to_owned(), LOG_LIMIT);
            }
        }
        "progress" => snapshot.progress = Some(payload.clone()),
        "prompt" if !stopping => {
            snapshot.prompt = Some(payload.clone());
            change_status(app, &mut inner, id, "waiting_input");
        }
        "state" => {
            if let Some(status @ ("running" | "paused" | "stopping")) = payload["status"].as_str() {
                if stopping && status != "stopping" {
                    return;
                }
                snapshot.prompt = None;
                change_status(app, &mut inner, id, status);
            }
        }
        _ => return,
    }
    send_update(&mut inner, id, json!({"type":kind,"payload":payload}));
    drop(inner);
    if kind == "prompt" {
        crate::tray::show(app);
    }
}

fn finish(app: &AppHandle, id: &str, execution: Outcome<Value>) {
    let state = app.state::<Desktop>();
    let mut inner = state.inner.lock().unwrap();
    let outcome = match execution {
        Ok(result) => result,
        Err(error) => json!({"outcome":"interrupted", "message":error}),
    };
    if let Some(run) = inner.runs.iter_mut().find(|run| run.id == id) {
        run.status = outcome["outcome"].as_str().unwrap_or("interrupted").into();
        run.result = Some(outcome);
        run.order_history = history::has_batch_orders(&state.root, id);
        let _ = app.emit("run-changed", &*run);
        let mut update = json!({"type":"run", "run":run});
        if let Err(error) = store::write(&state.root.join("runs.json"), &inner.runs) {
            update["message"] = json!(format!("本机运行索引保存失败（{error}）"));
        }
        if let Some(snapshot) = inner.snapshots.get_mut(id) {
            snapshot.prompt = None;
        }
        send_update(&mut inner, id, update);
    }
    inner.active = None;
    let exiting = inner.exiting;
    drop(inner);
    if exiting {
        app.exit(0);
    }
}

#[cfg(windows)]
mod job {
    use super::*;
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::{
        Foundation::{CloseHandle, HANDLE},
        System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
    };

    pub struct Job(HANDLE);

    impl Job {
        pub fn attach(child: &Child) -> Outcome<Self> {
            let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if handle.is_null() {
                return Err("无法创建执行器进程组".into());
            }
            let job = Self(handle);
            let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
            limits.BasicLimitInformation.LimitFlags =
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
            let configured = unsafe {
                SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                    std::mem::size_of_val(&limits) as u32,
                )
            };
            if configured == 0
                || unsafe { AssignProcessToJobObject(handle, child.as_raw_handle()) } == 0
            {
                return Err(format!(
                    "无法监管执行器进程组（{}）",
                    std::io::Error::last_os_error()
                ));
            }
            Ok(job)
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }
}

#[cfg(not(windows))]
mod job {
    use super::*;
    pub struct Job;
    impl Job {
        pub fn attach(_: &Child) -> Outcome<Self> {
            Ok(Self)
        }
    }
}
