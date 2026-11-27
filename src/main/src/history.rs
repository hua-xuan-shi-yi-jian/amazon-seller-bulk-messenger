use crate::{
    store::{self, Config, Outcome, FOLLOWUP_LEDGER, ORDER_LEDGERS},
    supervisor::{is_terminal, Run},
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

type Ledgers = BTreeMap<String, BTreeSet<String>>;
type OrderOutcomes = BTreeMap<String, OrderResult>;

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum OrderOutcome {
    Success,
    Failed,
    Skipped,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(untagged)]
enum OrderResult {
    Failure(FailureDetail),
    Status(OrderOutcome),
}

impl OrderResult {
    fn status(&self) -> OrderOutcome {
        match self {
            Self::Failure(_) => OrderOutcome::Failed,
            Self::Status(outcome) => *outcome,
        }
    }
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct FailureDetail {
    step: String,
    reason: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BatchOutcome {
    run_id: String,
    order_ids: Option<Vec<String>>,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    failures: BTreeMap<String, FailureDetail>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Backup {
    schema_version: u8,
    stores: Vec<Store>,
    batches: Vec<Batch>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Store {
    id: String,
    name: Option<String>,
    ledgers: Ledgers,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Batch {
    run: Run,
    orders: Option<BTreeSet<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    outcomes: Option<OrderOutcomes>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Preview {
    stores: Vec<StorePreview>,
    new_batches: usize,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct StorePreview {
    id: String,
    name: Option<String>,
    local_name: Option<String>,
    name_conflict: bool,
    added: BTreeMap<String, usize>,
}

fn batch_paths(root: &Path, id: &str) -> (PathBuf, PathBuf) {
    let output = root.join("output").join(id);
    (
        output.join("order-history.txt"),
        output.join("order-history-imported.json"),
    )
}

pub fn has_batch_orders(root: &Path, id: &str) -> bool {
    let (journal, imported) = batch_paths(root, id);
    journal.is_file() || imported.is_file()
}

fn batch_orders(root: &Path, id: &str) -> Outcome<Option<BTreeSet<String>>> {
    let (journal, imported) = batch_paths(root, id);
    if !has_batch_orders(root, id) {
        return Ok(None);
    }
    let mut ids: BTreeSet<String> = if imported.is_file() {
        store::read(&imported)?
    } else {
        BTreeSet::new()
    };
    if journal.is_file() {
        let text = fs::read_to_string(journal).map_err(|e| e.to_string())?;
        // A killed worker may leave an unfinished line before the ledger write.
        ids.extend(
            text.split_inclusive('\n')
                .filter_map(|line| line.strip_suffix('\n'))
                .map(|line| line.trim_end_matches('\r').to_owned()),
        );
    }
    Ok(Some(ids))
}

fn imported_outcomes_path(root: &Path, id: &str) -> PathBuf {
    root.join("output")
        .join(id)
        .join("order-outcomes-imported.json")
}

fn batch_outcomes(root: &Path, id: &str) -> Outcome<Option<OrderOutcomes>> {
    let imported = imported_outcomes_path(root, id);
    let mut outcomes = if imported.try_exists().map_err(|e| e.to_string())? {
        Some(store::read::<OrderOutcomes>(&imported)?)
    } else {
        None
    };
    let journal = imported.with_file_name("order-outcomes.txt");
    if journal.try_exists().map_err(|e| e.to_string())? {
        let text = fs::read_to_string(journal).map_err(|e| e.to_string())?;
        let outcomes = outcomes.get_or_insert_with(BTreeMap::new);
        for line in text
            .split_inclusive('\n')
            .filter_map(|line| line.strip_suffix('\n'))
        {
            let mut fields = line.trim_end_matches('\r').split('\t');
            let (Some(status), Some(id)) = (fields.next(), fields.next()) else {
                return Err("批次订单结果格式无效".into());
            };
            let result = match (status, fields.next(), fields.next(), fields.next()) {
                ("success", None, None, None) => OrderResult::Status(OrderOutcome::Success),
                ("failed", None, None, None) => OrderResult::Status(OrderOutcome::Failed),
                ("skipped", None, None, None) => OrderResult::Status(OrderOutcome::Skipped),
                ("failed", Some(step), Some(reason), None) => OrderResult::Failure(FailureDetail {
                    step: step.into(),
                    reason: reason.into(),
                }),
                _ => return Err("批次订单结果格式无效".into()),
            };
            if !valid_order(id) {
                return Err("批次订单号格式无效".into());
            }
            // A later ASIN can skip an order already handled by this batch.
            if result.status() == OrderOutcome::Skipped {
                outcomes.entry(id.into()).or_insert(result);
            } else if matches!(result, OrderResult::Status(OrderOutcome::Failed))
                && matches!(outcomes.get(id), Some(OrderResult::Failure(_)))
            {
                continue;
            } else {
                outcomes.insert(id.into(), result);
            }
        }
    }
    Ok(outcomes)
}

pub fn order_outcomes(
    root: &Path,
    runs: &[Run],
    ids: &[String],
    outcome: OrderOutcome,
) -> Outcome<Vec<BatchOutcome>> {
    let ids: BTreeSet<_> = ids.iter().collect();
    runs.iter()
        .filter(|run| ids.contains(&run.id) && !run.fixture && is_terminal(&run.status))
        .map(|run| {
            let mut failures = BTreeMap::new();
            let order_ids = batch_outcomes(root, &run.id)?.map(|orders| {
                orders
                    .into_iter()
                    .filter(|(_, result)| result.status() == outcome)
                    .map(|(id, result)| {
                        if let OrderResult::Failure(detail) = result {
                            failures.insert(id.clone(), detail);
                        }
                        id
                    })
                    .collect()
            });
            Ok(BatchOutcome {
                run_id: run.id.clone(),
                order_ids,
                failures,
            })
        })
        .collect()
}

fn read_ledgers(root: &Path, config: &Config, id: &str) -> Outcome<Ledgers> {
    let dir = store::order_ledger_dir(root, id);
    if !dir.try_exists().map_err(|e| e.to_string())? {
        if let Some(task) = config
            .tasks
            .iter()
            .find(|task| store::store_id(&task.settings) == Some(id))
        {
            return store::legacy_ledgers_for_id(root, config, &task.settings, true);
        }
    }
    let mut ledgers = Ledgers::new();
    for &key in ORDER_LEDGERS {
        let path = dir.join(format!("{key}.json"));
        if path.try_exists().map_err(|e| e.to_string())? {
            ledgers.insert(key.into(), store::read_order_ids(&path)?);
        }
    }
    Ok(ledgers)
}

fn local_stores(config: &Config) -> BTreeMap<&str, &str> {
    config
        .tasks
        .iter()
        .filter_map(|task| {
            Some((
                store::store_id(&task.settings)?,
                task.settings.get("store_name")?.as_str()?,
            ))
        })
        .collect()
}

fn stored_ids(root: &Path) -> Outcome<BTreeSet<String>> {
    let path = root.join("output/stores");
    let mut ids = BTreeSet::new();
    if !path.try_exists().map_err(|e| e.to_string())? {
        return Ok(ids);
    }
    for dir in fs::read_dir(path).map_err(|e| e.to_string())? {
        let dir = dir.map_err(|e| e.to_string())?;
        if !dir.file_type().map_err(|e| e.to_string())?.is_dir() {
            continue;
        }
        let name = dir.file_name();
        let Some(hex) = name.to_str().filter(|name| {
            !name.is_empty() && name.len() % 2 == 0 && name.bytes().all(|b| b.is_ascii_hexdigit())
        }) else {
            continue;
        };
        let bytes = (0..hex.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
            .collect();
        ids.insert(String::from_utf8(bytes).map_err(|_| "店铺账本目录编码无效")?);
    }
    Ok(ids)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FollowupMessage {
    ledger_key: String,
    order_id: String,
    recorded_at: Option<u64>,
    completed_at: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    store_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    sales_channel: Option<String>,
}

#[derive(Serialize)]
pub struct FollowupMessages {
    pending: Vec<FollowupMessage>,
    completed: Vec<FollowupMessage>,
}

fn followup_paths(root: &Path, config: &Config) -> Outcome<BTreeMap<PathBuf, bool>> {
    let output = root.join("output");
    let stores = stored_ids(root)?;
    let mut paths: BTreeMap<_, _> = stores
        .iter()
        .map(|id| {
            (
                store::order_ledger_dir(root, id).join(format!("{FOLLOWUP_LEDGER}.json")),
                true,
            )
        })
        .collect();
    for task in &config.tasks {
        if store::store_id(&task.settings).is_some_and(|id| stores.contains(id)) {
            continue;
        }
        if let Some(name) = task
            .settings
            .get("store_name")
            .and_then(Value::as_str)
            .filter(|name| !name.is_empty())
        {
            paths.insert(
                output.join(store::named_ledger(FOLLOWUP_LEDGER, name)),
                true,
            );
        }
    }
    // Keep completed legacy records visible after a task binds to a store ID.
    if output.try_exists().map_err(|e| e.to_string())? {
        let prefix = format!("{FOLLOWUP_LEDGER}_");
        for entry in fs::read_dir(output).map_err(|e| e.to_string())? {
            let entry = entry.map_err(|e| e.to_string())?;
            if entry.file_type().map_err(|e| e.to_string())?.is_file()
                && entry
                    .file_name()
                    .to_str()
                    .is_some_and(|name| name.starts_with(&prefix) && name.ends_with(".json"))
            {
                paths.entry(entry.path()).or_insert(false);
            }
        }
    }
    Ok(paths)
}

fn followup_key(root: &Path, path: &Path) -> String {
    path.strip_prefix(root.join("output"))
        .expect("follow-up paths are generated under output")
        .to_string_lossy()
        .replace('\\', "/")
}

fn channels_from_retries(directory: &Path) -> BTreeMap<String, BTreeSet<String>> {
    let mut channels = BTreeMap::<String, BTreeSet<String>>::new();
    for entry in fs::read_dir(directory)
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
    {
        let name = entry.file_name();
        if !name
            .to_str()
            .is_some_and(|name| name.starts_with("followup-retry-") && name.ends_with(".json"))
        {
            continue;
        }
        // These files are only a fallback for records created by earlier executors.
        if let Ok(entries) = store::read::<BTreeMap<String, Value>>(&entry.path()) {
            for (id, retry) in entries {
                if let Some(channel) = retry["channel"]
                    .as_str()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                {
                    channels
                        .entry(id)
                        .or_default()
                        .insert(channel.to_ascii_lowercase());
                }
            }
        }
    }
    channels
}

pub fn followup_messages(root: &Path, config: &Config, runs: &[Run]) -> Outcome<FollowupMessages> {
    let ledger_name = format!("{FOLLOWUP_LEDGER}.json");
    let mut store_names: BTreeMap<PathBuf, &str> = local_stores(config)
        .into_iter()
        .filter(|(_, name)| !name.trim().is_empty())
        .map(|(id, name)| (store::order_ledger_dir(root, id).join(&ledger_name), name))
        .collect();
    for run in runs {
        if let (Some(id), Some(name)) = (
            run.store_id.as_deref(),
            run.store_name
                .as_deref()
                .filter(|name| !name.trim().is_empty()),
        ) {
            store_names
                .entry(store::order_ledger_dir(root, id).join(&ledger_name))
                .or_insert(name);
        }
    }
    for task in &config.tasks {
        if let Some(name) = task
            .settings
            .get("store_name")
            .and_then(Value::as_str)
            .filter(|name| !name.trim().is_empty())
        {
            store_names.insert(
                root.join("output")
                    .join(store::named_ledger(FOLLOWUP_LEDGER, name)),
                name,
            );
        }
    }
    let mut messages = FollowupMessages {
        pending: Vec::new(),
        completed: Vec::new(),
    };
    for (path, show_pending) in followup_paths(root, config)? {
        if !path.try_exists().map_err(|error| error.to_string())? {
            continue;
        }
        let ledger: Value = store::read(&path)?;
        let ledger_key = followup_key(root, &path);
        if let Some(completed) = ledger["completed"].as_object() {
            for (id, entry) in completed {
                messages.completed.push(FollowupMessage {
                    ledger_key: ledger_key.clone(),
                    order_id: id.clone(),
                    recorded_at: entry["recorded_at"].as_u64(),
                    completed_at: entry["completed_at"].as_u64(),
                    store_name: None,
                    sales_channel: None,
                });
            }
        }
        if !show_pending {
            continue;
        }
        let ids = ledger["order_ids"]
            .as_array()
            .ok_or("待人工回访账本格式无效")?;
        let mut seen = BTreeSet::new();
        let mut retry_channels = None;
        for value in ids {
            let id = value.as_str().ok_or("待人工回访订单号格式无效")?;
            if seen.insert(id) {
                let sales_channel = ledger["sales_channels"][id]
                    .as_str()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned)
                    .or_else(|| {
                        let directory = path.parent()?;
                        let channels: &BTreeSet<_> = retry_channels
                            .get_or_insert_with(|| channels_from_retries(directory))
                            .get(id)?;
                        channels.first().filter(|_| channels.len() == 1).cloned()
                    });
                messages.pending.push(FollowupMessage {
                    ledger_key: ledger_key.clone(),
                    order_id: id.to_owned(),
                    recorded_at: ledger["recorded_at"][id]
                        .as_u64()
                        .filter(|&time| time <= 253_402_300_799),
                    completed_at: None,
                    store_name: store_names.get(&path).map(|name| (*name).to_owned()),
                    sales_channel,
                });
            }
        }
    }
    messages
        .pending
        .sort_by_key(|order| (std::cmp::Reverse(order.recorded_at), order.order_id.clone()));
    messages
        .completed
        .sort_by_key(|order| std::cmp::Reverse(order.completed_at));
    Ok(messages)
}

pub fn complete_followup(
    root: &Path,
    config: &Config,
    ledger_key: &str,
    order_id: &str,
) -> Outcome<FollowupMessage> {
    if !valid_order(order_id) {
        return Err("订单号格式无效".into());
    }
    let path = followup_paths(root, config)?
        .into_iter()
        .find_map(|(path, show_pending)| {
            (show_pending && followup_key(root, &path) == ledger_key).then_some(path)
        })
        .ok_or("找不到此订单的待回访账本")?;
    let mut ledger: Value = store::read(&path)?;
    let mut ids: BTreeSet<String> = serde_json::from_value(ledger["order_ids"].clone())
        .map_err(|_| "待人工回访账本格式无效")?;
    if !ledger["completed"].is_null() && !ledger["completed"].is_object() {
        return Err("已处理回访记录格式无效".into());
    }
    let (recorded_at, completed_at) = if ids.remove(order_id) {
        let recorded_at = ledger["recorded_at"][order_id].as_u64();
        let completed_at = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|e| e.to_string())?
            .as_secs();
        // Preserve the PDF guard even for legacy imports that only carried the follow-up ledger.
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or("待回访账本文件名无效")?;
        let suffix = name
            .strip_prefix(FOLLOWUP_LEDGER)
            .ok_or("待回访账本文件名无效")?;
        let processed = path.with_file_name(format!("processed_orders{suffix}"));
        let mut processed_ids = if processed.try_exists().map_err(|e| e.to_string())? {
            store::read_order_ids(&processed)?
        } else {
            BTreeSet::new()
        };
        if processed_ids.insert(order_id.to_owned()) {
            store::write_order_ids(&processed, &processed_ids)?;
        }
        ledger["order_ids"] = serde_json::json!(ids);
        ledger["count"] = serde_json::json!(ids.len());
        if let Some(times) = ledger["recorded_at"].as_object_mut() {
            times.remove(order_id);
        }
        if let Some(channels) = ledger["sales_channels"].as_object_mut() {
            channels.remove(order_id);
        }
        ledger["completed"][order_id] =
            serde_json::json!({"recorded_at": recorded_at, "completed_at": completed_at});
        store::write(&path, &ledger)?;
        (recorded_at, completed_at)
    } else {
        let entry = &ledger["completed"][order_id];
        (
            entry["recorded_at"].as_u64(),
            entry["completed_at"]
                .as_u64()
                .ok_or("订单已移出待处理列表")?,
        )
    };
    Ok(FollowupMessage {
        ledger_key: ledger_key.into(),
        order_id: order_id.into(),
        recorded_at,
        completed_at: Some(completed_at),
        store_name: None,
        sales_channel: None,
    })
}

fn portable_run(mut run: Run) -> Run {
    run.result = run.result.map(|result| {
        Value::Object(
            ["successCount", "failCount", "skipCount"]
                .into_iter()
                .filter_map(|key| {
                    result[key]
                        .as_u64()
                        .map(|value| (key.to_owned(), value.into()))
                })
                .collect::<Map<_, _>>(),
        )
    });
    run
}

pub fn export(
    root: &Path,
    config: &Config,
    runs: &[Run],
    path: &Path,
    selected: Option<&[String]>,
) -> Outcome<usize> {
    let parent = path
        .parent()
        .ok_or("导出位置无效")?
        .canonicalize()
        .map_err(|e| e.to_string())?;
    if !path
        .extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
        || root
            .canonicalize()
            .is_ok_and(|root| parent.starts_with(root))
    {
        return Err("请将 JSON 备份保存到应用数据目录以外".into());
    }
    let names = local_stores(config);
    let mut batches = Vec::new();
    let mut selected_orders: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for run in runs.iter().filter(|run| {
        !run.fixture && is_terminal(&run.status) && selected.is_none_or(|ids| ids.contains(&run.id))
    }) {
        let orders = batch_orders(root, &run.id)?;
        if selected.is_some() && (orders.is_none() || run.store_id.is_none()) {
            return Err(
                "筛选结果包含没有订单明细的旧批次，请选择有明细的批次，或导出全部账本".into(),
            );
        }
        if let (Some(id), Some(orders)) = (&run.store_id, &orders) {
            selected_orders
                .entry(id.clone())
                .or_default()
                .extend(orders.iter().cloned());
        }
        batches.push(Batch {
            run: portable_run(run.clone()),
            orders,
            outcomes: batch_outcomes(root, &run.id)?,
        });
    }
    if selected.is_some_and(|ids| ids.is_empty() || ids.len() != batches.len()) {
        return Err("没有可导出的真实运行批次".into());
    }
    let ids = if selected.is_some() {
        selected_orders.keys().cloned().collect()
    } else {
        let mut ids = stored_ids(root)?;
        ids.extend(
            config
                .tasks
                .iter()
                .filter_map(|task| store::store_id(&task.settings))
                .map(str::to_owned),
        );
        ids
    };
    let mut stores = Vec::new();
    for id in ids {
        let mut ledgers = read_ledgers(root, config, &id)?;
        if selected.is_some() {
            let orders = &selected_orders[&id];
            for ids in ledgers.values_mut() {
                ids.retain(|order| orders.contains(order));
            }
        }
        ledgers.retain(|_, ids| !ids.is_empty());
        if !ledgers.is_empty() {
            let name = names
                .get(id.as_str())
                .map(|name| (*name).to_owned())
                .or_else(|| {
                    batches
                        .iter()
                        .find(|batch| batch.run.store_id.as_deref() == Some(&id))
                        .and_then(|batch| batch.run.store_name.clone())
                });
            stores.push(Store { id, name, ledgers });
        }
    }
    let backup = Backup {
        schema_version: if batches
            .iter()
            .filter_map(|batch| batch.outcomes.as_ref())
            .any(|orders| {
                orders
                    .values()
                    .any(|result| matches!(result, OrderResult::Failure(_)))
            }) {
            3
        } else if batches.iter().any(|batch| batch.outcomes.is_some()) {
            2
        } else {
            1
        },
        stores,
        batches,
    };
    validate(&backup)?;
    let count = backup.stores.len();
    store::write(path, &backup)?;
    Ok(count)
}

fn valid_order(id: &str) -> bool {
    let bytes = id.as_bytes();
    bytes.len() == 19
        && bytes.iter().enumerate().all(|(index, byte)| {
            if index == 3 || index == 11 {
                *byte == b'-'
            } else {
                byte.is_ascii_digit()
            }
        })
}

fn valid_store(id: &str) -> bool {
    !id.trim().is_empty() && id.len() <= 120 && !id.chars().any(char::is_control)
}

fn validate(backup: &Backup) -> Outcome<()> {
    if !matches!(backup.schema_version, 1..=3) {
        return Err("订单记录备份版本不受支持".into());
    }
    let mut stores = BTreeSet::new();
    for store in &backup.stores {
        if !valid_store(&store.id)
            || !stores.insert(&store.id)
            || store.ledgers.iter().any(|(key, ids)| {
                !ORDER_LEDGERS.contains(&key.as_str()) || ids.iter().any(|id| !valid_order(id))
            })
        {
            return Err("备份中的店铺 ID、订单状态或订单号无效".into());
        }
    }
    let mut batches = BTreeSet::new();
    for batch in &backup.batches {
        let run = &batch.run;
        if !uuid::Uuid::parse_str(&run.id).is_ok_and(|id| id.to_string() == run.id)
            || !batches.insert(&run.id)
            || run.fixture
            || !is_terminal(&run.status)
            || run.created_at > 253_402_300_799
            || run.store_id.as_deref().is_some_and(|id| !valid_store(id))
            || batch
                .orders
                .as_ref()
                .is_some_and(|ids| run.store_id.is_none() || ids.iter().any(|id| !valid_order(id)))
            || batch.outcomes.as_ref().is_some_and(|orders| {
                backup.schema_version < 2
                    || run.store_id.is_none()
                    || orders.iter().any(|(id, result)| !valid_order(id)
                        || matches!(result, OrderResult::Failure(detail)
                            if backup.schema_version < 3
                            || detail.step.is_empty() || detail.step.len() > 120
                            || detail.reason.len() > 400
                            || detail.step.chars().chain(detail.reason.chars()).any(char::is_control)))
            })
        {
            return Err("备份中的批次或批次订单号无效".into());
        }
    }
    Ok(())
}

pub fn load(path: &Path) -> Outcome<Backup> {
    let backup = store::read(path)?;
    validate(&backup)?;
    Ok(backup)
}

pub fn preview(root: &Path, config: &Config, runs: &[Run], backup: &Backup) -> Outcome<Preview> {
    let names = local_stores(config);
    let mut stores = Vec::new();
    for store in &backup.stores {
        let local = read_ledgers(root, config, &store.id)?;
        let added = store
            .ledgers
            .iter()
            .map(|(key, values)| {
                let count = local
                    .get(key)
                    .map_or(values.len(), |old| values.difference(old).count());
                (key.clone(), count)
            })
            .collect();
        let local_name = names.get(store.id.as_str()).map(|name| (*name).to_owned());
        let name_conflict = local_name.is_none()
            && store
                .name
                .as_ref()
                .is_some_and(|name| names.values().any(|other| *other == name));
        stores.push(StorePreview {
            id: store.id.clone(),
            name: store.name.clone(),
            local_name,
            name_conflict,
            added,
        });
    }
    let new_batches = backup
        .batches
        .iter()
        .filter(|batch| !runs.iter().any(|run| run.id == batch.run.id))
        .count();
    Ok(Preview {
        stores,
        new_batches,
    })
}

pub fn import(root: &Path, config: &Config, current: &[Run], backup: Backup) -> Outcome<Vec<Run>> {
    let mut runs = current.to_vec();
    let mut batch_writes = Vec::new();
    let mut outcome_writes = Vec::new();
    for batch in backup.batches {
        let mut run = portable_run(batch.run);
        if let Some(existing) = runs.iter_mut().find(|existing| existing.id == run.id) {
            if existing.store_id != run.store_id {
                return Err("同一批次的店铺 ID 不一致，请核对备份来源".into());
            }
            run = existing.clone();
        }
        if let Some(mut orders) = batch.orders {
            orders.extend(batch_orders(root, &run.id)?.unwrap_or_default());
            batch_writes.push((batch_paths(root, &run.id).1, orders));
            run.order_history = true;
        } else {
            run.order_history = has_batch_orders(root, &run.id);
        }
        if let Some(mut orders) = batch.outcomes {
            for (id, result) in batch_outcomes(root, &run.id)?.unwrap_or_default() {
                if matches!(result, OrderResult::Status(OrderOutcome::Failed))
                    && matches!(orders.get(&id), Some(OrderResult::Failure(_)))
                {
                    continue;
                }
                orders.insert(id, result);
            }
            outcome_writes.push((imported_outcomes_path(root, &run.id), orders));
        }
        if let Some(existing) = runs.iter_mut().find(|existing| existing.id == run.id) {
            existing.order_history = run.order_history;
        } else {
            runs.push(run);
        }
    }
    let mut ledger_writes = Vec::new();
    for store in backup.stores {
        if let Some(task) = config
            .tasks
            .iter()
            .find(|task| store::store_id(&task.settings) == Some(store.id.as_str()))
        {
            store::prepare_order_ledger(root, config, &task.settings, false)?;
        }
        let local = read_ledgers(root, config, &store.id)?;
        let dir = store::order_ledger_dir(root, &store.id);
        for (key, mut orders) in store.ledgers {
            let previous = local.get(&key);
            if orders.is_empty() || previous.is_some_and(|previous| orders.is_subset(previous)) {
                continue;
            }
            orders.extend(previous.into_iter().flatten().cloned());
            ledger_writes.push((dir.join(format!("{key}.json")), orders));
        }
    }
    for (path, orders) in ledger_writes {
        store::write_order_ids(&path, &orders)?;
    }
    for (path, orders) in batch_writes {
        store::write(&path, &orders)?;
    }
    for (path, orders) in outcome_writes {
        store::write(&path, &orders)?;
    }
    runs.sort_by_key(|run| std::cmp::Reverse(run.created_at));
    store::write(&root.join("runs.json"), &runs)?;
    Ok(runs)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const FIRST: &str = "111-1111111-1111111";
    const SECOND: &str = "222-2222222-2222222";

    #[test]
    fn pending_followups_lists_only_current_orders_and_keeps_times_on_merge() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let third = "333-3333333-3333333";
        let path = store::order_ledger_dir(root, "shop-1").join(format!("{FOLLOWUP_LEDGER}.json"));
        store::write(
            &path,
            &json!({
                "order_ids": [FIRST], "recorded_at": { (FIRST): 1_790_000_000 },
                "sales_channels": { (FIRST): "Amazon.ca" }
            }),
        )
        .unwrap();
        store::write_order_ids(&path, &BTreeSet::from([FIRST.into(), SECOND.into()])).unwrap();
        store::write(
            &path.with_file_name("followup-retry-task.json"),
            &json!({
                (FIRST): {"channel": "Amazon.com"}, (SECOND): {"channel": "Amazon.co.uk"}
            }),
        )
        .unwrap();
        let mut config = Config::default();
        config.tasks.push(
            serde_json::from_value(json!({
                "id": "legacy", "name": "Legacy", "settings": {"store_name": "Unbound"}
            }))
            .unwrap(),
        );
        store::write_order_ids(
            &root
                .join("output")
                .join(store::named_ledger(FOLLOWUP_LEDGER, "Unbound")),
            &BTreeSet::from([FIRST.into(), third.into()]),
        )
        .unwrap();
        let ids = followup_messages(root, &config, &[run()]).unwrap().pending;
        assert_eq!(
            ids.iter()
                .map(|entry| entry.order_id.as_str())
                .collect::<Vec<_>>(),
            [FIRST, FIRST, SECOND, third]
        );
        assert_eq!(ids[0].recorded_at, Some(1_790_000_000));
        assert_eq!(ids[0].store_name.as_deref(), Some("Shop"));
        assert_eq!(ids[0].sales_channel.as_deref(), Some("Amazon.ca"));
        assert_eq!(ids[1].store_name.as_deref(), Some("Unbound"));
        assert!(ids[1].sales_channel.is_none());
        assert_eq!(ids[2].sales_channel.as_deref(), Some("amazon.co.uk"));
        assert!(ids[1..].iter().all(|entry| entry.recorded_at.is_none()));
        store::write_order_ids(&path, &BTreeSet::new()).unwrap();
        assert!(followup_messages(root, &Config::default(), &[])
            .unwrap()
            .pending
            .is_empty());
    }

    #[test]
    fn completing_followup_archives_only_that_store_and_keeps_pdf_protection() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let config = Config::default();
        let directory = store::order_ledger_dir(root, "shop-1");
        let target = directory.join(format!("{FOLLOWUP_LEDGER}.json"));
        let other = store::order_ledger_dir(root, "shop-2").join(format!("{FOLLOWUP_LEDGER}.json"));
        store::write(
            &target,
            &json!({
                "order_ids": [FIRST, SECOND], "recorded_at": { (FIRST): 1_790_000_000 }
            }),
        )
        .unwrap();
        store::write_order_ids(&other, &BTreeSet::from([FIRST.into()])).unwrap();
        let key = followup_key(root, &target);

        let entry = complete_followup(root, &config, &key, FIRST).unwrap();
        assert_eq!(entry.recorded_at, Some(1_790_000_000));
        assert!(entry.completed_at.is_some());
        assert_eq!(
            store::read_order_ids(&target).unwrap(),
            BTreeSet::from([SECOND.into()])
        );
        assert_eq!(
            store::read_order_ids(&other).unwrap(),
            BTreeSet::from([FIRST.into()])
        );
        assert_eq!(
            store::read_order_ids(&directory.join("processed_orders.json")).unwrap(),
            BTreeSet::from([FIRST.into()])
        );
        assert_eq!(
            complete_followup(root, &config, &key, FIRST)
                .unwrap()
                .completed_at,
            entry.completed_at
        );
        assert!(complete_followup(root, &config, "../outside.json", FIRST).is_err());

        store::write_order_ids(&target, &BTreeSet::from([FIRST.into(), SECOND.into()])).unwrap();
        let view = followup_messages(root, &config, &[]).unwrap();
        assert_eq!(view.completed.len(), 1);
        assert_eq!(view.completed[0].order_id, FIRST);
        assert_eq!(view.pending.len(), 2);
        assert!(!view
            .pending
            .iter()
            .any(|message| message.ledger_key == key && message.order_id == FIRST));
    }
    const BATCH: &str = "00000000-0000-0000-0000-000000000001";

    fn run() -> Run {
        serde_json::from_value(json!({
            "id": BATCH, "taskId": "task-1", "taskName": "Task", "status": "completed",
            "createdAt": 1_790_000_000, "fixture": false, "storeId": "shop-1",
            "storeName": "Shop", "planId": "plan-1", "planName": "Plan",
            "result": {"successCount": 1, "report": "private-path"},
        }))
        .unwrap()
    }

    #[test]
    fn filtered_export_includes_only_selected_orders_and_keeps_current_states() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("source");
        let ledger = store::order_ledger_dir(&root, "shop-1");
        store::write_order_ids(
            &ledger.join("processed_orders.json"),
            &BTreeSet::from([FIRST.into(), SECOND.into()]),
        )
        .unwrap();
        store::write_order_ids(
            &ledger.join("processed_followup_not_sent_orders.json"),
            &BTreeSet::from([FIRST.into()]),
        )
        .unwrap();
        let journal = batch_paths(&root, BATCH).0;
        fs::create_dir_all(journal.parent().unwrap()).unwrap();
        fs::write(journal, format!("{FIRST}\n{SECOND}")).unwrap();
        let path = temp.path().join("filtered.json");
        let config = Config::default();
        assert_eq!(
            export(&root, &config, &[run()], &path, Some(&[BATCH.into()])).unwrap(),
            1
        );
        let backup = load(&path).unwrap();
        assert_eq!(
            backup.stores[0].ledgers["processed_orders"],
            BTreeSet::from([FIRST.into()])
        );
        assert_eq!(
            backup.stores[0].ledgers["processed_followup_not_sent_orders"],
            BTreeSet::from([FIRST.into()])
        );
        assert_eq!(backup.batches[0].run.plan_name.as_deref(), Some("Plan"));
        assert_eq!(
            backup.batches[0].run.result,
            Some(json!({"successCount": 1}))
        );

        export(&root, &config, &[run()], &path, None).unwrap();
        assert_eq!(
            load(&path).unwrap().stores[0].ledgers["processed_orders"].len(),
            2
        );
        assert!(export(
            &root,
            &config,
            &[run()],
            &ledger.join("processed_orders.json"),
            None
        )
        .is_err());
    }

    #[test]
    fn importing_twice_keeps_all_states_and_uses_the_exact_store_id() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let mut config = Config::default();
        config.tasks.push(serde_json::from_value(json!({
            "id": "other-task", "name": "Other task", "settings": {"store_oauth": "shop-2", "store_name": "Shop"}
        })).unwrap());
        let file = root.join("source.json");
        let ledgers: Ledgers = ORDER_LEDGERS
            .iter()
            .map(|&key| (key.into(), BTreeSet::from([FIRST.into()])))
            .collect();
        let backup = Backup {
            schema_version: 1,
            stores: vec![Store {
                id: "shop-1".into(),
                name: Some("Shop".into()),
                ledgers,
            }],
            batches: vec![Batch {
                run: run(),
                orders: Some(BTreeSet::from([FIRST.into()])),
                outcomes: None,
            }],
        };
        store::write(&file, &backup).unwrap();
        let before = preview(root, &config, &[], &backup).unwrap();
        assert_eq!(before.new_batches, 1);
        assert!(before.stores[0].name_conflict);
        assert!(before.stores[0].added.values().all(|&count| count == 1));
        assert!(!store::order_ledger_dir(root, "shop-1").exists());

        let runs = import(root, &config, &[], load(&file).unwrap()).unwrap();
        assert_eq!(runs.len(), 1);
        assert!(runs[0].order_history);
        assert_eq!(
            batch_orders(root, BATCH).unwrap(),
            Some(BTreeSet::from([FIRST.into()]))
        );
        assert_eq!(
            read_ledgers(root, &config, "shop-1").unwrap(),
            backup.stores[0].ledgers
        );
        assert!(read_ledgers(root, &config, "shop-2").unwrap().is_empty());
        let after = preview(root, &config, &runs, &backup).unwrap();
        assert_eq!(after.new_batches, 0);
        assert!(after.stores[0].added.values().all(|&count| count == 0));
        assert_eq!(
            import(root, &config, &runs, load(&file).unwrap())
                .unwrap()
                .len(),
            1
        );
    }

    #[test]
    fn invalid_backup_and_unattributed_batch_are_rejected() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("desktop");
        let file = temp.path().join("invalid.json");
        store::write(
            &file,
            &json!({
                "schemaVersion": 1, "batches": [],
                "stores": [{"id": "shop", "ledgers": {"processed_orders": ["invalid"]}}],
            }),
        )
        .unwrap();
        assert!(load(&file).is_err());
        assert!(export(
            &root,
            &Config::default(),
            &[run()],
            &file,
            Some(&[BATCH.into()])
        )
        .is_err());
    }

    #[test]
    fn batch_outcomes_survive_migration_and_do_not_add_to_the_ledger() {
        let temp = tempfile::tempdir().unwrap();
        let source = temp.path().join("source");
        let target = temp.path().join("target");
        let config = Config::default();
        let third = "333-3333333-3333333";
        let journal = imported_outcomes_path(&source, BATCH).with_file_name("order-outcomes.txt");
        fs::create_dir_all(journal.parent().unwrap()).unwrap();
        fs::write(&journal, format!(
            "success\t{FIRST}\nskipped\t{FIRST}\nfailed\t{SECOND}\nskipped\t{third}\nfailed\t{third}"
        )).unwrap();
        let path = temp.path().join("backup.json");
        assert_eq!(export(&source, &config, &[run()], &path, None).unwrap(), 0);
        let backup = load(&path).unwrap();
        assert_eq!(backup.schema_version, 2);
        let runs = import(&target, &config, &[], backup).unwrap();
        for (outcome, expected) in [
            (OrderOutcome::Success, FIRST),
            (OrderOutcome::Failed, SECOND),
            (OrderOutcome::Skipped, third),
        ] {
            let selected = order_outcomes(&target, &runs, &[BATCH.into()], outcome).unwrap();
            assert_eq!(selected[0].order_ids, Some(vec![expected.to_owned()]));
        }
        assert!(!store::order_ledger_dir(&target, "shop-1").exists());
        let old = order_outcomes(
            &temp.path().join("old"),
            &runs,
            &[BATCH.into()],
            OrderOutcome::Success,
        )
        .unwrap();
        assert!(old[0].order_ids.is_none());
    }

    #[test]
    fn failure_steps_are_visible_after_json_migration() {
        let temp = tempfile::tempdir().unwrap();
        let source = temp.path().join("source");
        let target = temp.path().join("target");
        let config = Config::default();
        let journal = imported_outcomes_path(&source, BATCH).with_file_name("order-outcomes.txt");
        fs::create_dir_all(journal.parent().unwrap()).unwrap();
        fs::write(
            &journal,
            format!("failed\t{FIRST}\t发送回访\t发送结果未确认\nfailed\t{SECOND}\n"),
        )
        .unwrap();
        let path = temp.path().join("backup.json");
        export(&source, &config, &[run()], &path, None).unwrap();
        let backup = load(&path).unwrap();
        assert_eq!(backup.schema_version, 3);
        let runs = import(&target, &config, &[], backup).unwrap();
        let results =
            order_outcomes(&target, &runs, &[BATCH.into()], OrderOutcome::Failed).unwrap();
        assert_eq!(
            results[0].order_ids,
            Some(vec![FIRST.into(), SECOND.into()])
        );
        assert_eq!(results[0].failures[FIRST].step, "发送回访");
        assert_eq!(results[0].failures[FIRST].reason, "发送结果未确认");
        assert!(!results[0].failures.contains_key(SECOND));
    }
}
