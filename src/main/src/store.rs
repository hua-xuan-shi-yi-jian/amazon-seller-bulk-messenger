use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::Write,
    path::{Path, PathBuf},
};

pub type Settings = Map<String, Value>;
pub type Outcome<T> = Result<T, String>;

const SECRETS: &[&str] = &[
    "password",
    "feishu_app_secret",
    "feishu_app_token",
    "feishu_wiki_token",
];
pub const ORDER_LEDGERS: &[&str] = &[
    "processed_orders",
    "processed_disabled_orders",
    "processed_unconfirmed_orders",
    FOLLOWUP_LEDGER,
    "processed_manual_review_orders",
];
pub const FOLLOWUP_LEDGER: &str = "processed_followup_not_sent_orders";
const TEXT: &[&str] = &[
    "company",
    "username",
    "store_name",
    "store_oauth",
    "asins",
    "pdf_path",
    "start_date",
    "end_date",
    "marketplace",
    "followup_text",
    "followup_plan",
    "superbrowser_path",
    "feishu_app_id",
    "feishu_report_table_id",
    "feishu_product_table_id",
    "feishu_eu_table_id",
    "feishu_product_table_url",
    "feishu_product_sheet_url",
];

#[derive(Clone, Deserialize, Serialize)]
pub struct Task {
    pub id: String,
    pub name: String,
    pub settings: Settings,
    #[serde(default)]
    pub credentials: BTreeSet<String>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Config {
    #[serde(rename = "schemaVersion")]
    version: u8,
    pub tasks: Vec<Task>,
    #[serde(default)]
    pub preferences: Settings,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            version: 1,
            tasks: Vec::new(),
            preferences: Settings::new(),
        }
    }
}

pub fn project_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../..")
}

pub fn read<T: serde::de::DeserializeOwned>(path: &Path) -> Outcome<T> {
    let raw = fs::read(path).map_err(|e| e.to_string())?;
    serde_json::from_slice(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&raw))
        .map_err(|e| e.to_string())
}

pub fn write<T: Serialize>(path: &Path, content: &T) -> Outcome<()> {
    let folder = path.parent().ok_or("无效的数据目录")?;
    fs::create_dir_all(folder).map_err(|e| e.to_string())?;
    let mut temp = tempfile::NamedTempFile::new_in(folder).map_err(|e| e.to_string())?;
    serde_json::to_writer_pretty(&mut temp, content).map_err(|e| e.to_string())?;
    temp.write_all(b"\n")
        .and_then(|_| temp.as_file().sync_all())
        .map_err(|e| e.to_string())?;
    temp.persist(path).map_err(|e| e.error.to_string())?;
    Ok(())
}

pub fn load_config(root: &Path) -> Outcome<Config> {
    let path = root.join("config.json");
    if !path.exists() {
        return Ok(Config::default());
    }
    let config: Config = read(&path)?;
    if config.version != 1 {
        return Err("配置版本不受支持".into());
    }
    Ok(config)
}

pub fn save_task(
    root: &Path,
    config: &mut Config,
    id: Option<String>,
    name: String,
    mut settings: Settings,
) -> Outcome<Task> {
    let name = name.trim().to_owned();
    if name.is_empty() || name.chars().count() > 120 {
        return Err("请输入有效的任务名称".into());
    }
    let existing = match id {
        Some(id) => Some(
            config
                .tasks
                .iter()
                .find(|task| task.id == id)
                .ok_or("任务已不存在")?,
        ),
        None => None,
    };
    let task_id = existing
        .map(|task| task.id.clone())
        .unwrap_or_else(|| uuid::Uuid::new_v4().to_string());
    let mut credentials = existing
        .map(|task| task.credentials.clone())
        .unwrap_or_default();
    let mut changes = Vec::new();
    for key in SECRETS {
        if let Some(value) = settings.remove(*key) {
            let value = value.as_str().ok_or("凭据格式无效")?;
            if !value.is_empty() {
                if value.len() > 2400 {
                    return Err("凭据过长".into());
                }
                changes.push((*key, value.to_owned()));
                credentials.insert((*key).to_owned());
            }
        }
    }
    settings.retain(|key, _| {
        TEXT.contains(&key.as_str())
            || matches!(key.as_str(), "socket_port" | "sales_channels" | "dry_run")
    });
    if TEXT
        .iter()
        .any(|key| settings.get(*key).is_some_and(|value| !value.is_string()))
        || settings
            .get("dry_run")
            .is_some_and(|value| !value.is_boolean())
        || settings
            .get("socket_port")
            .is_some_and(|value| !matches!(value.as_u64(), Some(1..=65535)))
        || settings.get("sales_channels").is_some_and(|value| {
            !value
                .as_array()
                .is_some_and(|items| items.iter().all(Value::is_string))
        })
        || serde_json::to_vec(&settings)
            .map_err(|e| e.to_string())?
            .len()
            > 128 * 1024
    {
        return Err("任务配置字段格式无效或文本过长".into());
    }
    if store_id(&settings).is_some() {
        let binding_legacy = existing.is_some_and(|task| {
            store_id(&task.settings).is_none()
                && task.settings.get("store_name") == settings.get("store_name")
                && task.settings.get("company") == settings.get("company")
        });
        prepare_order_ledger(root, config, &settings, binding_legacy)?;
    } else if let Some(name) = settings.get("store_name").and_then(Value::as_str) {
        ensure_store_name(config, name)?;
    }

    let task = Task {
        id: task_id,
        name,
        settings,
        credentials,
    };
    let mut next = config.clone();
    next.tasks.retain(|item| item.id != task.id);
    next.tasks.push(task.clone());
    for (key, value) in changes {
        credential_write(root, &task.id, key, &value)?;
    }
    write(&root.join("config.json"), &next)?;
    *config = next;
    Ok(task)
}

pub fn delete_task(root: &Path, config: &mut Config, id: &str) -> Outcome<()> {
    let task = config
        .tasks
        .iter()
        .find(|task| task.id == id)
        .ok_or("任务已不存在")?;
    let mut next = config.clone();
    next.tasks.retain(|item| item.id != id);
    write(&root.join("config.json"), &next)?;
    let keys = task.credentials.clone();
    *config = next;
    for key in keys {
        credential_delete(root, id, &key);
    }
    Ok(())
}

pub fn settings_for_run(root: &Path, task: &Task, fixture: bool) -> Outcome<Settings> {
    let mut settings = task.settings.clone();
    if fixture {
        return Ok(settings);
    }
    for key in &task.credentials {
        settings.insert(
            key.clone(),
            Value::String(credential_read(root, &task.id, key)?),
        );
    }
    for key in ["company", "username", "password", "store_name", "asins"] {
        if settings
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .is_empty()
        {
            return Err("请填写紫鸟账号、密码、店铺和 ASIN".into());
        }
    }
    if settings.get("store_oauth").and_then(Value::as_str).is_none_or(str::is_empty) {
        return Err("请刷新紫鸟店铺并保存所选店铺后再启动任务".into());
    }
    let pdf = Path::new(
        settings
            .get("pdf_path")
            .and_then(Value::as_str)
            .unwrap_or(""),
    );
    if !pdf.is_absolute()
        || !pdf.is_file()
        || !pdf
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
    {
        return Err("请选择本机可读取的 PDF 文件".into());
    }
    let parse_date = |key| {
        chrono::NaiveDate::parse_from_str(
            settings.get(key).and_then(Value::as_str).unwrap_or(""),
            "%Y-%m-%d",
        )
        .map_err(|_| "请填写正确的起止日期".to_owned())
    };
    if parse_date("start_date")? > parse_date("end_date")? {
        return Err("开始日期晚于结束日期".into());
    }
    Ok(settings)
}

pub fn settings_for_store_list(root: &Path, task: Option<&Task>, draft: &Settings) -> Outcome<Settings> {
    let mut settings = Settings::new();
    for key in ["company", "username", "password", "superbrowser_path", "socket_port"] {
        if let Some(value) = draft.get(key).or_else(|| task.and_then(|task| task.settings.get(key))) {
            settings.insert(key.into(), value.clone());
        }
    }
    if settings.get("password").and_then(Value::as_str).is_none_or(str::is_empty) {
        if let Some(task) = task.filter(|task| task.credentials.contains("password")) {
            settings.insert("password".into(), Value::String(credential_read(root, &task.id, "password")?));
        }
    }
    Ok(settings)
}

pub fn resolve_followup(config: &Config, settings: &mut Settings) -> Outcome<()> {
    let Some(id) = settings.get("followup_plan").and_then(Value::as_str) else {
        return Ok(());
    };
    let messages = if id.is_empty() {
        Settings::new()
    } else {
        config.preferences.get("plans").and_then(Value::as_array)
            .and_then(|plans| plans.iter().find(|plan| plan["id"].as_str() == Some(id)))
            .and_then(|plan| plan["messages"].as_object())
            .ok_or("此任务的回访方案已删除，请重新选择后保存。")?
            .iter().filter_map(|(site, document)| document["text"].as_str()
                .filter(|text| !text.trim().is_empty()).map(|text| (site.clone(), Value::String(text.into()))))
            .collect()
    };
    settings.remove("followup_text");
    settings.insert("followup_messages".into(), Value::Object(messages));
    Ok(())
}

pub fn import_legacy(
    root: &Path,
    config: &mut Config,
    path: &Path,
    output: Option<&Path>,
) -> Outcome<Task> {
    let mut settings: Settings = read(path)?;
    let store = settings
        .get("store_name")
        .and_then(Value::as_str)
        .filter(|name| !name.trim().is_empty())
        .ok_or("旧配置缺少店铺名称")?
        .to_owned();
    ensure_store_name(config, &store)?;
    if let Some(Value::Array(asins)) = settings.get("asins") {
        let asins: Vec<_> = asins.iter().filter_map(Value::as_str).collect();
        settings.insert("asins".into(), Value::String(asins.join(",")));
    }
    if let Some(pdf) = settings.get("pdf_path").and_then(Value::as_str) {
        if !pdf.trim().is_empty() && Path::new(pdf).is_relative() {
            let base = path.parent().ok_or("旧配置缺少所在目录")?;
            let pdf = std::path::absolute(base.join(pdf)).map_err(|e| e.to_string())?;
            settings.insert("pdf_path".into(), json!(pdf));
        }
    }
    let name = format!("导入 · {store}");
    let existing = config
        .tasks
        .iter()
        .find(|task| task.name == name)
        .map(|task| task.id.clone());

    // A repeated import belongs to the already bound shop when the account and name match.
    let matching_ids: BTreeSet<_> = config
        .tasks
        .iter()
        .filter(|task| {
            ["company", "username", "store_name"]
                .iter()
                .all(|key| task.settings.get(*key) == settings.get(*key))
        })
        .filter_map(|task| store_id(&task.settings))
        .collect();
    if matching_ids.len() > 1 {
        return Err("此店铺名称匹配到多个紫鸟店铺 ID，请先核对现有任务".into());
    }
    if let Some(id) = matching_ids.first() {
        settings.insert("store_oauth".into(), json!(id));
    }

    if let Some(output) = output {
        let ledgers = legacy_order_ledgers(output, &store)?;
        let stable = store_id(&settings).is_some();
        let destination = if stable {
            prepare_order_ledger(root, config, &settings, false)?
        } else {
            root.join("output")
        };
        for (prefix, mut ids) in ledgers {
            let filename = if stable {
                format!("{prefix}.json")
            } else {
                named_ledger(prefix, &store)
            };
            let target = destination.join(&filename);
            if target.try_exists().map_err(|e| e.to_string())? {
                let old = read_order_ids(&target)?;
                let mut backup = root.join("legacy-import-backup");
                if stable {
                    backup = backup.join(destination.file_name().unwrap());
                }
                let backup = backup.join(filename);
                if !backup.try_exists().map_err(|e| e.to_string())? {
                    write_order_ids(&backup, &old)?;
                }
                ids.extend(old);
            }
            write_order_ids(&target, &ids)?;
        }
    }
    save_task(root, config, existing, name, settings)
}

fn legacy_order_ledgers(output: &Path, store: &str) -> Outcome<BTreeMap<&'static str, BTreeSet<String>>> {
    let mut scoped = BTreeMap::new();
    let mut unscoped = BTreeMap::new();
    let mut has_other_store = false;
    for entry in fs::read_dir(output).map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        if !entry.file_type().map_err(|e| e.to_string())?.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_lowercase();
        for &prefix in ORDER_LEDGERS {
            if name == named_ledger(prefix, store).to_lowercase() {
                scoped.entry(prefix).or_insert_with(BTreeSet::new).extend(read_order_ids(&entry.path())?);
            } else if name == format!("{prefix}.json") {
                unscoped.insert(prefix, entry.path());
            } else if name.starts_with(&format!("{prefix}_")) && name.ends_with(".json") {
                has_other_store = true;
            }
        }
    }
    if scoped.is_empty() && (unscoped.is_empty() || has_other_store) {
        return Err("所选文件夹没有此店铺的订单账本。请选择对应的旧版 output 文件夹，或明确选择仅导入配置".into());
    }
    for (prefix, path) in unscoped {
        scoped.entry(prefix).or_default().extend(read_order_ids(&path)?);
    }
    Ok(scoped)
}

pub fn store_id(settings: &Settings) -> Option<&str> {
    settings.get("store_oauth").and_then(Value::as_str).filter(|id| !id.trim().is_empty())
}

pub fn order_ledger_dir(root: &Path, id: &str) -> PathBuf {
    let encoded: String = id.bytes().map(|byte| format!("{byte:02x}")).collect();
    root.join("output/stores").join(encoded)
}

pub fn prepare_order_ledger(
    root: &Path,
    config: &Config,
    settings: &Settings,
    binding_legacy: bool,
) -> Outcome<PathBuf> {
    let id = store_id(settings).ok_or("请先保存紫鸟店铺 ID")?;
    let destination = order_ledger_dir(root, id);
    let exists = destination.is_dir();
    if exists && !binding_legacy {
        return Ok(destination);
    }
    let ledgers = legacy_ledgers_for_id(root, config, settings, !exists)?;
    if exists {
        for (filename, mut ids) in ledgers {
            let target = destination.join(format!("{filename}.json"));
            if target.try_exists().map_err(|e| e.to_string())? {
                ids.extend(read_order_ids(&target)?);
            }
            write_order_ids(&target, &ids)?;
        }
        return Ok(destination);
    }
    let stores = root.join("output/stores");
    fs::create_dir_all(&stores).map_err(|e| e.to_string())?;
    // Publish the directory only after all legacy ledgers have been read and merged.
    let staging = tempfile::tempdir_in(&stores).map_err(|e| e.to_string())?;
    for (filename, ids) in ledgers {
        write_order_ids(&staging.path().join(format!("{filename}.json")), &ids)?;
    }
    fs::rename(staging.path(), &destination).map_err(|e| e.to_string())?;
    Ok(destination)
}

pub fn legacy_ledgers_for_id(
    root: &Path,
    config: &Config,
    settings: &Settings,
    include_old_names: bool,
) -> Outcome<BTreeMap<String, BTreeSet<String>>> {
    let id = store_id(settings).ok_or("请先保存紫鸟店铺 ID")?;
    let mut names = BTreeSet::new();
    if include_old_names {
        names.extend(config.tasks.iter()
            .filter(|task| store_id(&task.settings) == Some(id))
            .filter_map(|task| task.settings.get("store_name").and_then(Value::as_str))
            .filter(|name| !name.trim().is_empty()));
    }
    if let Some(name) = settings.get("store_name").and_then(Value::as_str).filter(|name| !name.trim().is_empty()) {
        names.insert(name);
    }
    let output = root.join("output");
    let mut ledgers = BTreeMap::new();
    for &prefix in ORDER_LEDGERS {
        let mut ids = BTreeSet::new();
        for name in &names {
            let legacy = output.join(named_ledger(prefix, name));
            if legacy.try_exists().map_err(|e| e.to_string())? {
                let key = store_file_name(name).to_lowercase();
                if config.tasks.iter().any(|task| {
                    store_id(&task.settings).is_some_and(|other| other != id)
                        && task.settings.get("store_name").and_then(Value::as_str)
                            .is_some_and(|other| store_file_name(other).to_lowercase() == key)
                }) {
                    return Err("旧版订单账本对应多个紫鸟店铺 ID，请先核对账本归属".into());
                }
                ids.extend(read_order_ids(&legacy)?);
            }
        }
        if !ids.is_empty() {
            ledgers.insert(prefix.into(), ids);
        }
    }
    Ok(ledgers)
}

pub fn write_order_ids(path: &Path, ids: &BTreeSet<String>) -> Outcome<()> {
    let mut data = json!({"order_ids": ids, "count": ids.len()});
    if path.file_stem().and_then(|name| name.to_str())
        .is_some_and(|stem| stem == FOLLOWUP_LEDGER || stem.strip_prefix(FOLLOWUP_LEDGER).is_some_and(|suffix| suffix.starts_with('_')))
        && path.try_exists().map_err(|e| e.to_string())?
    {
        let previous: Value = read(path)?;
        let pending: BTreeSet<_> = ids.iter().filter(|id| previous["completed"][id.as_str()].is_null()).collect();
        if let Some(completed) = previous["completed"].as_object() {
            data["completed"] = Value::Object(completed.clone());
            data["order_ids"] = json!(pending);
            data["count"] = json!(pending.len());
        }
        for key in ["recorded_at", "sales_channels"] {
            if let Some(entries) = previous[key].as_object() {
                let retained: Map<_, _> = entries.iter()
                    .filter(|(id, _)| pending.contains(id))
                    .map(|(id, value)| (id.clone(), value.clone()))
                    .collect();
                data[key] = Value::Object(retained);
            }
        }
    }
    write(path, &data)
}

pub(crate) fn named_ledger(prefix: &str, store: &str) -> String {
    format!("{prefix}_{}.json", store_file_name(store))
}

fn store_file_name(name: &str) -> String {
    name.replace(['\\', '/', ':', '*', '?', '"', '<', '>', '|'], "_")
}

fn ensure_store_name(config: &Config, name: &str) -> Outcome<()> {
    let key = store_file_name(name).to_lowercase();
    if config
        .tasks
        .iter()
        .filter_map(|task| task.settings.get("store_name").and_then(Value::as_str))
        .any(|other| other != name && store_file_name(other).to_lowercase() == key)
    {
        return Err("店铺名称与现有任务的订单账本文件名冲突".into());
    }
    Ok(())
}

pub fn read_order_ids(path: &Path) -> Outcome<BTreeSet<String>> {
    let value: Value = read(path)?;
    serde_json::from_value(
        value
            .get("order_ids")
            .ok_or("订单账本缺少 order_ids")?
            .clone(),
    )
    .map_err(|_| "订单账本格式无效".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrong_legacy_folder_does_not_save_task() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let config_path = root.join("old.json");
        write(&config_path, &json!({"store_name": "Store A"})).unwrap();
        let output = root.join("old-output");
        write_order_ids(
            &output.join("processed_orders_Store B.json"),
            &BTreeSet::from(["other-order".into()]),
        )
        .unwrap();
        let mut config = Config::default();
        assert!(import_legacy(root, &mut config, &config_path, Some(&output)).is_err());
        assert!(config.tasks.is_empty());
        assert!(!root.join("config.json").exists());
        assert!(import_legacy(root, &mut config, &config_path, None).is_ok());
    }

    #[test]
    fn relative_pdf_is_resolved_and_scoped_ledger_is_imported() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("desktop");
        let old = temp.path().join("old");
        let config_path = old.join("config.json");
        let output = old.join("output");
        write(
            &config_path,
            &json!({"store_name": "Store A", "pdf_path": "manuals/manual.pdf"}),
        )
        .unwrap();
        let pdf = old.join("manuals").join("manual.pdf");
        fs::create_dir_all(pdf.parent().unwrap()).unwrap();
        fs::write(&pdf, b"%PDF-1.7").unwrap();
        let ids = BTreeSet::from(["sent".into()]);
        write_order_ids(&output.join("processed_orders_store a.json"), &ids).unwrap();
        let task = import_legacy(&root, &mut Config::default(), &config_path, Some(&output)).unwrap();
        let imported_pdf = Path::new(task.settings["pdf_path"].as_str().unwrap());
        assert_eq!(imported_pdf, pdf);
        assert!(imported_pdf.is_file());
        assert_eq!(
            read_order_ids(&root.join("output/processed_orders_Store A.json")).unwrap(),
            ids
        );
    }

    #[test]
    fn same_store_id_keeps_all_ledgers_after_rename() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let mut config = Config::default();
        let old: Settings =
            serde_json::from_value(json!({"store_oauth": "shop-1", "store_name": "Old"})).unwrap();
        config.tasks.push(Task {
            id: "old-task".into(),
            name: "Task".into(),
            settings: old,
            credentials: BTreeSet::new(),
        });
        let renamed = serde_json::from_value(
            json!({"store_oauth": "shop-1", "store_name": "Renamed"}),
        ).unwrap();
        for &prefix in ORDER_LEDGERS {
            let path = root.join("output").join(named_ledger(prefix, "Old"));
            write_order_ids(&path, &BTreeSet::from([prefix.to_owned()])).unwrap();
        }
        let saved = save_task(root, &mut config, Some("old-task".into()), "Task".into(), renamed)
            .unwrap();
        let ledger = prepare_order_ledger(root, &config, &saved.settings, false).unwrap();
        for &prefix in ORDER_LEDGERS {
            assert_eq!(
                read_order_ids(&ledger.join(format!("{prefix}.json"))).unwrap(),
                BTreeSet::from([prefix.to_owned()])
            );
            assert!(root.join("output").join(named_ledger(prefix, "Old")).is_file());
        }
    }

    #[test]
    fn binding_imported_task_merges_into_existing_id() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let mut config = Config::default();
        let bound: Settings = serde_json::from_value(
            json!({"store_oauth": "shop-1", "store_name": "Current"}),
        ).unwrap();
        let ledger = prepare_order_ledger(root, &config, &bound, false).unwrap();
        let stable_path = ledger.join("processed_orders.json");
        write_order_ids(&stable_path, &BTreeSet::from(["recent".into()])).unwrap();
        let legacy = serde_json::from_value(json!({"store_name": "Current"})).unwrap();
        let task = save_task(root, &mut config, None, "Imported".into(), legacy).unwrap();
        write_order_ids(
            &root.join("output/processed_orders_Current.json"),
            &BTreeSet::from(["legacy".into()]),
        )
        .unwrap();
        save_task(root, &mut config, Some(task.id), "Imported".into(), bound).unwrap();
        assert_eq!(
            read_order_ids(&stable_path).unwrap(),
            BTreeSet::from(["recent".into(), "legacy".into()]),
        );
    }
}

#[cfg(windows)]
mod vault {
    use super::*;
    use windows_sys::Win32::Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE,
        CRED_TYPE_GENERIC,
    };

    fn target(root: &Path, id: &str, key: &str) -> Vec<u16> {
        let profile = if root.ends_with(".local/dev") {
            "dev"
        } else {
            "release"
        };
        format!("com.amazon-messenger.desktop/{profile}/{id}/{key}")
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect()
    }

    pub fn credential_write(root: &Path, id: &str, key: &str, value: &str) -> Outcome<()> {
        let mut target = target(root, id, key);
        let mut blob = value.as_bytes().to_vec();
        let mut credential: CREDENTIALW = unsafe { std::mem::zeroed() };
        credential.Type = CRED_TYPE_GENERIC;
        credential.TargetName = target.as_mut_ptr();
        credential.CredentialBlob = blob.as_mut_ptr();
        credential.CredentialBlobSize = blob.len() as u32;
        credential.Persist = CRED_PERSIST_LOCAL_MACHINE;
        let success = unsafe { CredWriteW(&credential, 0) };
        if success == 0 {
            return Err("无法写入 Windows 凭据管理器".into());
        }
        Ok(())
    }

    pub fn credential_read(root: &Path, id: &str, key: &str) -> Outcome<String> {
        let target = target(root, id, key);
        let mut raw = std::ptr::null_mut();
        if unsafe { CredReadW(target.as_ptr(), CRED_TYPE_GENERIC, 0, &mut raw) } == 0 {
            return Err("已保存的凭据无法读取，请在表单中重新输入".into());
        }
        let value = unsafe {
            let credential = &*raw;
            let value = if credential.CredentialBlobSize == 0 {
                Ok(String::new())
            } else {
                String::from_utf8(
                    std::slice::from_raw_parts(
                        credential.CredentialBlob,
                        credential.CredentialBlobSize as usize,
                    )
                    .to_vec(),
                )
                .map_err(|_| "凭据编码无效".to_owned())
            };
            CredFree(raw.cast());
            value
        };
        value
    }

    pub fn credential_delete(root: &Path, id: &str, key: &str) {
        let target = target(root, id, key);
        unsafe { CredDeleteW(target.as_ptr(), CRED_TYPE_GENERIC, 0) };
    }
}

#[cfg(not(windows))]
mod vault {
    use super::*;
    pub fn credential_write(_: &Path, _: &str, _: &str, _: &str) -> Outcome<()> {
        Err("当前平台没有 Windows 凭据管理器".into())
    }
    pub fn credential_read(_: &Path, _: &str, _: &str) -> Outcome<String> {
        Err("当前平台没有 Windows 凭据管理器".into())
    }
    pub fn credential_delete(_: &Path, _: &str, _: &str) {}
}

use vault::{credential_delete, credential_read, credential_write};
