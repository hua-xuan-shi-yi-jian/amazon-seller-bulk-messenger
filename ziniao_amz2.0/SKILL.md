# a2autolib2 SKILL 文档

## 元信息

| 属性 | 值 |
|------|-----|
| **名称** | `a2autolib2` (ziniao_amz2.0) |
| **版本** | `2.0.0` |
| **适用项目** | 紫鸟浏览器环境下的亚马逊自动化项目 — 登录、站点切换、付款处理 |
| **依赖** | Python>=3.11, playwright>=1.40, pyyaml>=6.0 |
| **安装** | `pip install -e /path/to/ziniao_amz2.0` |

---

## V2 vs V1 核心区别

| 维度 | V1 (a2autolib) | V2 (a2autolib2) |
|------|----------------|-----------------|
| 登录 | LoginHandler 标准流程 | 新增 `quick_login()` — URL白名单+表单检测预检 |
| 站点切换 | `switch_marketplace` 域名直跳 | `switch_to_marketplace` account-switcher全页 + OTP重试 |
| 付款判断 | `:has-text()` 多语言文本 → DOM hidden文本假阳性 | `#request-transfer-button` + `is_visible()` ID+可见性判断 |
| 金额兜底 | 无 | `handle()` 入口抓仪表盘余额 → `_get_settlement_balance()` 回退 |
| 常量 | 基础域名/国家/登录选择器 | 新增：站点匹配关键词、货币符号、12语言付款选择器、繁→简映射 |
| 飞书模块 | `a2autolib.feishu.*` | 移至消费项目（非本项目职责） |

---

## 模块索引

### M1: `a2autolib2.browser` — 紫鸟浏览器控制

> **继承自 V1，未改动。**

| 文件 | 用途 | 关键 API |
|------|------|----------|
| `api.py` | 紫鸟 HTTP API 客户端 | `ZigniaoAPI(port, company, username, password)` `.update_core()` `.apply_auth()` `.get_browser_list()` `.find_store(name)` `.start_browser(oauth)` `.stop_browser(oauth)` |
| `cdp.py` | CDP 连接 + 一站式封装 | `ZiniaoBrowser(company, username, password, ...)` `.open_and_connect(store_name) -> (pw, br, ctx, page)` `.close()` |
| `launcher.py` | 进程生命周期 | `kill_existing_superbrowser()` `launch_superbrowser(path, port, wait)` `find_superbrowser_path(saved, paths)` |
| `constants.py` | 常量 | `DEFAULT_SOCKET_PORT=18888` `ZIGNIAO_API_TIMEOUT=130` `SUPERBROWSER_DEFAULT_SEARCH_PATHS` |

**最简使用**:
```python
from a2autolib2.browser.cdp import ZiniaoBrowser

zb = ZiniaoBrowser("公司", "用户", "密码", starter_path="D:\\紫鸟\\...")
pw, browser, ctx, page = zb.open_and_connect("BS002-UK")
# ... Playwright 操作 ...
zb.close()
```

**禁忌规则**:
- ❌ 禁止在 CDP 连接未关闭时调用 `stop_browser()`
- ❌ 禁止硬编码紫鸟安装路径（使用 `find_superbrowser_path`）
- ❌ `ZiniaoBrowser.close()` 不通过 API 关闭店铺（保留 cookie），如需关闭店铺调用 `.stop_browser()`

---

### M2: `a2autolib2.amazon.login` — 登录处理 (V2 增强)

| 函数/类 | 用途 | 签名 |
|----------|------|------|
| `quick_login(page) -> bool` | **★ V2 新增**：带预检的一键登录 | 自动判断是否需登录 → 跳过/执行 |
| `LoginHandler(page)` | 标准登录处理器 | `.handle(timeout=120) -> bool` |

**预检逻辑 (V2 核心增强)**：
1. 已在 `sellercentral.*` → 跳过
2. 已在 `account-switcher` / `choose-account` → 跳过
3. 不在登录页且无登录表单 → 跳过
4. 确实需要登录 → 执行标准 LoginHandler 流程

**使用示例**:
```python
from a2autolib2.amazon.login import quick_login, LoginHandler

# 推荐：一键调用
quick_login(page)

# 或手动控制
handler = LoginHandler(page)
if handler.handle():
    print("登录成功")
```

**禁忌规则**:
- ❌ 禁止在循环中反复调用 `quick_login`（预检已覆盖重入场景）
- ❌ 禁止依赖 `LoginHandler.handle()` 返回值判断是否已在后台（应组合 `quick_login` + URL 检查）

---

### M3: `a2autolib2.amazon.marketplace` — 站点切换 (V2 增强)

| 函数 | 用途 | 签名 |
|------|------|------|
| `switch_to_marketplace(page, site_name, login_fn) -> bool` | **★ V2 重写**：直接导航 account-switcher 全页 | 繁简归一化 → 导航全页 → 扫描条目 → 匹配+点击+确认 → OTP重试循环 |

**与 V1 `switch_marketplace` 的区别**：
- V1: 域名直跳 → 易触发额外登录验证 → 失败率高
- V2: 直接进入 account-switcher 全页 → 链路更短、更可控

**流程**:
```
1. 繁简归一化（TRAD_TO_SIMP）
2. goto("https://sellercentral.amazon.com/account-switcher/default/merchantMarketplace")
3. 扫描账户条目（span.full-page-account-switcher-account-label）
4. matches_site_label() 匹配目标站点
5. 点击确认 → OTP/MFA 重试循环（最多2轮）
```

**使用示例**:
```python
from a2autolib2.amazon.marketplace import switch_to_marketplace
from a2autolib2.amazon.login import quick_login

ok = switch_to_marketplace(page, "西班牙", login_fn=lambda p: quick_login(p))
```

**禁忌规则**:
- ❌ 禁止不传 `login_fn`（OTP 重试需要登录回调）
- ❌ 禁止不归一化站点名（繁体"英國"会匹配失败）— `switch_to_marketplace` 内部自动处理

---

### M4: `a2autolib2.amazon.payment` — 付款处理器 (V2 核心新增)

| 类/数据类 | 用途 | 关键 API |
|-----------|------|----------|
| `PaymentResult` | 付款结果 | `.store` `.site` `.timestamp` `.description` `.success` |
| `PaymentHandler(page, login_fn)` | 付款页面处理器 | `.handle(store, site) -> PaymentResult` |

**6 场景检测（付款控制面板 payments/dashboard）**：
| 优先级 | 场景 | 处理 |
|--------|------|------|
| 1 | 无付款数据 | 跳过，记录原因 |
| 2 | "请求付款"按钮可点击 | 点击 → 跳转 disburse → 执行转账 |
| 3 | "请求付款" disabled | 记录余额 |
| 4 | "偿还余额"可见 | 记录余额 |
| 5 | 兜底 | 无可提款金额 / 页面异常 |

**disburse 页子场景检测（★ V2 核心改进 — ID+可见性判断）**：
```
1. #request-transfer-button 可点击 → 点击执行转账
   → is_visible("#disburse-now-submit-success-alert") → 提款成功 ✓
   → is_visible("#disburse-now-submit-error-alert") → 收款失败
2. #request-transfer-button disabled → 检查约束 (24h/余额不足)
3. success alert 已可见 → 重入（已成功）
4. error alert 已可见 → 失败
```

**金额兜底 (V2 新增)**：
- `handle()` 入口自动抓取 `.available-currency-amount > span` 仪表盘余额
- `_get_settlement_balance()` 若 disburse 页无金额 → 回退到仪表盘余额

**使用示例**:
```python
from a2autolib2.amazon.payment import PaymentHandler, PaymentResult
from a2autolib2.amazon.login import quick_login

handler = PaymentHandler(page, lambda p: quick_login(p))
result = handler.handle("BS002-UK", "西班牙")

if result.success:
    print(f"提款成功: {result.description}")  # "提款成功，提款金额：€64.74"
else:
    print(f"无法提款: {result.description}")
```

**禁忌规则**:
- ❌ 禁止在 disburse 页上用 `:has-text("已成功启动金额转账")` 判断成功 — DOM 中 hidden 的 alert 会命中
- ❌ 必须用 `is_visible("#disburse-now-submit-success-alert")` 判断（hidden 属性 → False）
- ❌ 禁止绕过 `_fallback_balance`（disburse 页可能不渲染金额）

---

### M5: `a2autolib2.amazon.constants` — 常量 (V2 增强)

| 常量 | 用途 | V2 变化 |
|------|------|---------|
| `DOMAIN_TO_COUNTRY` | 域名 → 国家映射 | 同 V1 |
| `COUNTRY_TO_DOMAIN` | 国家 → 卖家后台域名 | **V2 新增** |
| `SITE_MATCH_KEYWORDS` | 站点 → 账户选择页英文/本地语别名 | **V2 新增** |
| `SITE_CURRENCY_SYMBOL` | 站点 → 默认货币符号 | **V2 新增** |
| `TRAD_TO_SIMP` | 繁体中文 → 简体中文 (17条) | **V2 新增** |
| `BTN_REQUEST_PAYMENT*` | 12种语言请求付款按钮选择器 | **V2 新增** |
| `NO_PAYMENT_DATA_SELECTORS` | 9种语言无付款数据提示 | **V2 新增** |
| `TEXT_24H_LIMIT` | 12种语言24小时限制 | **V2 新增** |
| `TEXT_BALANCE_MINIMUM` | 12种语言余额不足提示 | **V2 新增** |
| `SIGNIN_SELECTORS` / `OTP_CONFIRM_SELECTORS` | 登录/OTP 按钮选择器 | 同 V1 |

**添加新站点**：修改 `DOMAIN_TO_COUNTRY` + `SITE_MATCH_KEYWORDS` + `SITE_CURRENCY_SYMBOL` + `TRAD_TO_SIMP`

---

### M6: `a2autolib2.amazon.utils` — 工具函数 (V2 新增)

| 函数 | 用途 |
|------|------|
| `extract_domain_from_url(url) -> str` | 从 URL 提取 sellercentral 域名后缀 |
| `normalize_site_name(site_name) -> str` | 繁体→简体归一化（查 `TRAD_TO_SIMP`） |
| `matches_site_label(label, site_name) -> bool` | 账户选择页标签是否匹配目标站点 |

---

### M7: `a2autolib2.common` — 通用工具

> **继承自 V1，未改动。**

| 文件 | 用途 |
|------|------|
| `config.py` | `load_config(path) -> dict` — YAML 配置加载 |
| `logging.py` | `setup_file_logging(log_dir) -> log_path` — 双写日志（控制台+文件） |

---

## 模块依赖层级

```
Layer 0: common/                    (零依赖)
Layer 1: browser/                   → common.logging
Layer 2: amazon/constants           (独立)
         amazon/utils               → amazon.constants
Layer 3: amazon/login               → constants + playwright
         amazon/marketplace         → login + utils + constants
Layer 4: amazon/payment             → constants + utils
```

---

## 典型使用流程

```python
from a2autolib2.browser.cdp import ZiniaoBrowser
from a2autolib2.amazon.login import quick_login
from a2autolib2.amazon.marketplace import switch_to_marketplace
from a2autolib2.amazon.payment import PaymentHandler

# 1. 打开店铺
zb = ZiniaoBrowser("公司", "用户", "密码")
pw, br, ctx, page = zb.open_and_connect("BS002-UK")

# 2. 登录
quick_login(page)

# 3. 逐站点切换 + 付款
for site in ["英国", "德国", "法国", "西班牙"]:
    if not switch_to_marketplace(page, site, login_fn=lambda p: quick_login(p)):
        print(f"[SKIP] {site} 切换失败")
        continue

    handler = PaymentHandler(page, lambda p: quick_login(p))
    result = handler.handle("BS002-UK", site)
    print(f"[{site}] {result.description}")

# 4. 清理
zb.close()
```

---

## 已知问题与最佳实践

1. **`#disburse-now-submit-success-alert` ID 稳定性** — 依赖亚马逊 DOM 结构，若亚马逊升级页面需调整选择器
2. **`hidden` 属性判断** — `is_visible()` 正确处理 `hidden` 属性，但 `count()` + `is_visible()` 需要区分：存在于 DOM 但 hidden → `count()>0` 但 `is_visible()=False`
3. **仪表盘余额兜底** — `_get_available_balance()` 仅在 `handle()` 入口调用一次，后续 disburse 页无法回读
4. **繁体站点名** — 飞书表格中可能出现繁体，`TRAD_TO_SIMP` 覆盖 17 个常见站点，新增站点需同步更新
5. **OTP 重试** — `switch_to_marketplace` 最多重试 2 轮，超出返回 False（消费项目应做降级处理）
