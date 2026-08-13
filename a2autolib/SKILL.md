# a2autolib SKILL 文档

## 元信息

| 属性 | 值 |
|------|-----|
| **名称** | `a2autolib` |
| **版本** | `1.0.0` |
| **适用项目** | 紫鸟浏览器环境下的亚马逊站点切换、站点识别、登录验证等相关操作+飞书自动化项目 |
| **依赖** | Python>=3.10, playwright>=1.40, requests>=2.28, pyyaml>=6.0 |
| **安装** | `pip install -e /path/to/a2autolib` |

---

## 模块索引

### M1: `a2autolib.browser` — 紫鸟浏览器控制

| 文件 | 用途 | 关键 API |
|------|------|----------|
| `api.py` | 紫鸟 HTTP API 客户端 | `ZigniaoAPI(port, company, username, password)`<br>`.update_core()` `.apply_auth()` `.get_browser_list()`<br>`.find_store(name)` `.start_browser(oauth)` `.stop_browser(oauth)` |
| `launcher.py` | 进程生命周期 | `find_superbrowser_path(saved, paths, on_found)`<br>`kill_existing_superbrowser()`<br>`launch_superbrowser(path, port, wait)` |
| `cdp.py` | CDP 连接 | `connect_to_store_cdp(port) -> (pw, browser, ctx, page)`<br>`ZiniaoBrowser` 一站式封装 |
| `constants.py` | 常量 | `DEFAULT_SOCKET_PORT=18888`, `ZIGNIAO_API_TIMEOUT=130` |

**使用示例**:
```python
from a2autolib.browser.api import ZigniaoAPI
from a2autolib.browser.cdp import connect_to_store_cdp
api = ZigniaoAPI(18888, "公司", "用户", "密码")
api.update_core(); api.apply_auth()
store = api.find_store("BS002-UK")
r = api.start_browser(store["browserOauth"])
pw, br, ctx, page = connect_to_store_cdp(int(r["debuggingPort"]))
```

**禁忌规则**:
- ❌ 禁止多线程共享同一个 `ZigniaoAPI` 实例
- ❌ 禁止在 CDP 连接未关闭时调用 `stop_browser()`
- ❌ 禁止硬编码紫鸟安装路径（使用 `find_superbrowser_path`）

---

### M2: `a2autolib.feishu` — 飞书 API 客户端

| 文件 | 用途 | 关键 API |
|------|------|----------|
| `client.py` | API 客户端 | `LarkAPIClient(config)`<br>`.get_table_data(token, sheet)` `.write_table_data(token, range, data)`<br>`.add_table_data(token, sheet, data)` `.create_sheet(token, name)`<br>`.send_msg(type, title, users, msg)` |
| `uploader.py` | 增量上传 | `FeishuUploader(api, config)`<br>`.upload(results)` — 增量覆盖 > 追加 > 全量替换 |
| `notify.py` | 通知分发 | `Notifier(api, config)`<br>`.notify(results, failed)` — 成功→负责人 / 失败→IT群组 |
| `cards.py` | 卡片工厂 | `build_failure_card(failed, url)` `build_summary_card(results, failed, url)` |
| `constants.py` | 常量 | `NOTIFY_TABLE_TOKEN`, `TEMPLATE_ID`, `TOKEN_ERROR_CODES` |

**使用示例**:
```python
from a2autolib.feishu.client import LarkAPIClient
from a2autolib.feishu.uploader import FeishuUploader
from a2autolib.feishu.notify import Notifier

api = LarkAPIClient(config)
uploader = FeishuUploader(api, config)
uploader.upload([result])

notifier = Notifier(api, config)
notifier.notify(results, failed_stores)
```

**禁忌规则**:
- ❌ 禁止在循环中裸调 `create_sheet`（应先 `_ensure_sheet`）
- ❌ 禁止直接构造 HTTP 请求（必须通过 `client.py`）
- ❌ 禁止在 `send_msg` 前不查用户 ID 映射表
- ❌ 禁止硬编码表格 token（必须从 config 读取）

---

### M3: `a2autolib.amazon` — 亚马逊站点自动化

| 文件 | 用途 | 关键 API |
|------|------|----------|
| `constants.py` | 静态数据 | `DOMAIN_TO_COUNTRY`（域名→国家）, `COUNTRY_NAME_ALIASES`（中英别名）<br>`SIGNIN_SELECTORS`, `OTP_CONFIRM_SELECTORS`, `POPUP_DISMISS_SELECTORS` |
| `delays.py` | 反爬延时 | `human_delay(min, max)` `page_loaded_delay()` `between_actions_delay()` |
| `states.py` | 状态检测 | `PageState` 枚举 `detect_page_state(page) -> PageState` |
| `models.py` | 数据模型 | `SiteData`（站点级） `StoreResult`（店铺级） `.save_json(dir)` |
| `login.py` | 登录处理 | `LoginHandler(page)` `.handle() -> bool`（含 OTP/MFA 自动处理） |
| `navigate.py` | 导航状态机 | `navigate_to_target(page, url, lang, login_fn) -> bool`<br>`_country_label_matches(text, candidates) -> bool`（词边界匹配） |
| `marketplace.py` | 市场切换 | `detect_current_marketplace(page) -> str`<br>`switch_marketplace(page, country, domain, login_fn) -> bool`<br>`market_matches(detected, expected) -> bool` |
| `parser.py` | 数据解析 | `collect_health_status(page) -> str`<br>`collect_notifications(page, domain) -> list[dict]`<br>`collect_policy_issues(page, domain) -> str` |
| `collector.py` | 采集编排 | `AmazonCollector(lark_api, config)`<br>`.collect(page, store, countries, domain_map) -> StoreResult` |

**使用示例**:
```python
from a2autolib.amazon.collector import AmazonCollector
from a2autolib.amazon.constants import DOMAIN_TO_COUNTRY

collector = AmazonCollector(lark_api, config)
result = collector.collect(
    page=page,
    store_name="BS002-UK",
    countries=["英国", "德国", "法国"],
    domain_map={"英国": "sellercentral.amazon.co.uk", ...},
)
result.save_json("output")
```

**禁忌规则**:
- ❌ 禁止在 navigate 层盲点 `first()` 条目（必须按国家名精确匹配）
- ❌ 禁止跨域跳转 `.com/home` 作为首选策略（应先尝试当前页选择市场）
- ❌ 禁止连续3轮按 Enter 后不检查 OTP/MFA 页面
- ❌ 域名匹配必须按长度降序（防止 `amazon.com` 短路 `amazon.com.mx`）
- ❌ 国家名匹配必须使用词边界正则（防止 `"US"` 误匹配 `"Australia"`）

---

### M4: `a2autolib.common` — 通用工具

| 文件 | 用途 | 关键 API |
|------|------|----------|
| `config.py` | YAML 配置 | `load_config(path="config.yaml") -> dict` |
| `logging.py` | 日志双写 | `setup_file_logging(log_dir="logs") -> log_path`<br>`ConsoleAndFile(console, file)` — 替换 sys.stdout |
| `http.py` | HTTP 装饰器 | `@feishu_request` — 自动代理fallback + token过期重试 |
| `patterns.py` | 自动化模式 | `click_first_match(page, selectors) -> bool`<br>`dismiss_popups(page, selectors) -> int`<br>`wait_any(page, selectors, timeout) -> str` |

**使用示例**:
```python
from a2autolib.common.config import load_config
from a2autolib.common.logging import setup_file_logging

setup_file_logging("logs")
config = load_config("config.yaml")
```

**禁忌规则**:
- ❌ 禁止在模块级 `time.sleep`（会阻塞 import）
- ❌ 禁止在 `logging.py` 中写业务日志格式

---

## 模块依赖层级

```
Layer 0: common/          (零依赖)
Layer 1: browser/         → common.logging
Layer 2: feishu/client.py → common.config
         amazon/constants, delays, states, models → common
Layer 3: feishu/uploader, notify, cards → client
         amazon/login, navigate → states + constants
Layer 4: amazon/marketplace → navigate + states
         amazon/parser → constants
Layer 5: amazon/collector → navigate + marketplace + parser + login + models
```

---

## 添加新国家的检查清单

当亚马逊开通新站点时需要修改的文件：

1. `amazon/constants.py` — 添加 `DOMAIN_TO_COUNTRY` 和 `COUNTRY_NAME_ALIASES` 条目
2. `amazon/constants.py` — 添加 `MARKETPLACE_LANG` 条目
3. 业务项目 `config.yaml` — 添加 `marketplace_domain` 和 `marketplace_lang` 条目
4. `feishu/notify.py` — 如需新建通知 key，在飞书通知表添加行

---

## 已知问题与最佳实践

1. **OTP 确认按钮选择器** — 亚马逊可能随时改 MFA 页面 DOM，需关注 `OTP_CONFIRM_SELECTORS` 的时效性
2. **账户选择页 DOM 变迁** — `ACCOUNT_SWITCHER_LABEL` 和 `ACCOUNT_SWITCHER_BUTTON` 是旧版选择器，需关注 `.cvf-account-switcher-*` 新选择器
3. **紫鸟 token 生成** — `_post` 中 `requestId` 依赖 `time.time()`，集群时间偏差可能影响幂等性
4. **飞书限流** — 每个 API 调用前 `sleep(1)` 已经覆盖了飞书的 1 QPS 限制
5. **跨项目共享** — `ziniao_browser.py` 和 `飞书API.py` 在两个项目中 MD5 完全一致，迁移到 `a2autolib` 后应删除原项目的重复文件
