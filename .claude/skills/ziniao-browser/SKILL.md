---
name: ziniao-browser
description: Use when automating 紫鸟浏览器 (Zigniao/SuperBrowser) — launching stores, connecting via CDP, or controlling browser instances through the HTTP API. Triggers: mentioning 紫鸟, Zigniao, SuperBrowser, 超级浏览器, 店铺自动化, or browser automation for Amazon seller/跨境电商 platforms.
---

# 紫鸟浏览器自动化 (Ziniao Browser Automation)

## Overview

紫鸟浏览器提供 WebDriver HTTP API，允许通过本地 HTTP 服务控制浏览器内核 —
启动店铺、获取 CDP 调试端口、然后用 Playwright/Selenium 连接操作。

本项目提供了两层封装：
- **`ZiniaoBrowser`** — 高层一站式类（启动→开店→CDP连接）
- **`ZigniaoAPI`** — 低层 HTTP API 客户端（逐个调用接口）

## When to Use

- 需要通过代码启动紫鸟并打开指定店铺
- 需要通过 CDP 连接紫鸟店铺浏览器进行自动化
- 需要扫描诊断 CDP 端口
- 需要获取店铺列表、启停店铺

**NOT for:** 纯亚马逊页面操作（那是 Playwright 的职责，本模块只管到 CDP 连接建立）

## Prerequisites

紫鸟使用前必须满足：

1. **WebDriver 权限已开通** — 在紫鸟企业管理后台申请
2. **专用自动化账号** — 建议创建如 `自动化_Robot` 的成员账号
3. **账号有店铺权限** — 确保该账号能看到目标店铺
4. **主进程关闭** — 启动 WebDriver 前，紫鸟主进程不能运行
5. **HTTP 超时 ≥120s** — 店铺启动可能很慢，必须用长超时

## Architecture

```
┌──────────────┐   HTTP POST    ┌─────────────────┐
│  Your Script │ ───────────────>│  紫鸟主进程       │
│              │<───────────────│  (WebDriver 模式) │
│  ziniao_     │   JSON resp    │  port: 18888     │
│  browser.py  │                └────────┬────────┘
│              │                        │ 启动
│  Playwright  │<── CDP connect ──>│  店铺浏览器内核   │
└──────────────┘   ws://127...    │  port: 9xxx     │
                                  └─────────────────┘
```

**核心流程：**
1. `subprocess.Popen` 启动紫鸟 → 本地 HTTP 服务监听 18888
2. HTTP POST 调用 `updateCore` → `applyAuth` → `getBrowserList` → `startBrowser`
3. `startBrowser` 返回 `debuggingPort`（如 9222）
4. Playwright 通过 `connect_over_cdp(f"http://127.0.0.1:{port}")` 连接

## Quick Reference

### Level 1: ZiniaoBrowser (推荐，一行搞定)

```python
from ziniao_browser import ZiniaoBrowser

zb = ZiniaoBrowser(
    company="公司名",
    username="用户名",
    password="密码",
    socket_port=18888,                        # 可选，默认 18888
    starter_path=r"D:\紫鸟\SuperBrowser\starter.exe",  # 可选，None=自动搜索
)

# 一键完成：启动紫鸟 → 内核更新 → 授权 → 找店铺 → 启动 → CDP 连接
pw, browser, ctx, page = zb.open_and_connect("BS002-UK")

# ... Playwright 自动化操作 ...

zb.close()  # 关闭 CDP 连接，店铺保持打开（保留 cookie）
```

### Level 2: ZigniaoAPI (精细控制)

```python
from ziniao_browser import ZigniaoAPI, launch_superbrowser, connect_to_store_cdp

# 1. 启动紫鸟
launch_superbrowser(path=r"D:\紫鸟\SuperBrowser\starter.exe", socket_port=18888)

# 2. API 操作
api = ZigniaoAPI(18888, "公司", "用户", "密码")
api.update_core()       # 必须先调用！等待内核就绪
api.apply_auth()        # 设备授权
store = api.find_store("BS002-UK")  # 搜索店铺
result = api.start_browser(store["browserOauth"])
port = result["debuggingPort"]

# 3. CDP 连接
pw, browser, ctx, page = connect_to_store_cdp(port)
```

### Level 3: 上下文管理器

```python
with ZiniaoBrowser("公司", "用户", "密码") as zb:
    pw, br, ctx, page = zb.open_and_connect("BS002-UK")
    # ...
# 自动调用 zb.close()
```

## API Reference

### ZiniaoBrowser

| 方法 | 说明 |
|------|------|
| `__init__(company, username, password, ...)` | 创建实例 |
| `launch(on_manual_launch=None)` | 启动紫鸟进程 |
| `open_store(store_name, ...)` | 启动→内核→授权→找店→开店，返回 CDP 端口 |
| `connect_cdp(debugging_port)` | CDP 连接，返回 (pw, browser, ctx, page) |
| `open_and_connect(store_name, ...)` | `open_store` + `connect_cdp` 一键完成 |
| `stop_browser()` | 通过 API 关闭店铺 |
| `close()` | 关闭 CDP + Playwright（不关店铺） |

**回调参数（用于长脚本的暂停/终止控制）：**
- `check_stop: Callable` — 每次轮询时检查是否应终止（raise 异常）
- `wait_if_paused: Callable` — 暂停时阻塞等待
- `on_manual_launch: Callable` — 自动启动失败时弹窗引导用户手动打开

### ZigniaoAPI

| 方法 | 说明 |
|------|------|
| `update_core(max_retries=150, interval=2.0, ...)` | 轮询等待内核就绪（最长 300s） |
| `apply_auth()` | 设备授权 |
| `get_browser_list()` | 获取店铺列表 |
| `find_store(name)` | 搜索店铺（精确→模糊→ID 匹配） |
| `start_browser(oauth, ...)` | 启动店铺，返回含 debuggingPort 的 dict |
| `stop_browser(oauth)` | 关闭店铺 |

### 独立函数

| 函数 | 说明 |
|------|------|
| `find_superbrowser_path(saved, search_paths, on_found)` | 搜索紫鸟 exe 路径 |
| `launch_superbrowser(path, port, wait)` | 启动紫鸟 WebDriver 模式 |
| `connect_to_store_cdp(port)` | CDP 连接 |
| `validate_store_name(page, expected)` | 从页面提取店铺名称并对比 |
| `scan_cdp_ports(range)` | 扫描本地 CDP 端点（诊断用） |

## Common Patterns

### 带暂停/终止的长脚本

```python
import threading

stop_event = threading.Event()
pause_event = threading.Event()

def check_stop():
    if stop_event.is_set():
        raise RuntimeError("用户终止")

def wait_pause():
    while pause_event.is_set():
        if stop_event.is_set():
            raise RuntimeError("用户终止")
        time.sleep(0.2)

zb = ZiniaoBrowser("公司", "用户", "密码")
port = zb.open_store("BS002-UK",
    check_stop=check_stop,
    wait_if_paused=wait_pause,
)
```

### CDP 端口诊断

```python
from ziniao_browser import scan_cdp_ports

ports = scan_cdp_ports(range(9200, 9600))
for port, info in ports:
    print(f"端口 {port}: {info.get('Browser')}")
    # 使用: playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
```

### 自动发现紫鸟路径

```python
from ziniao_browser import find_superbrowser_path

def on_found(path):
    print(f"找到紫鸟: {path}")
    # 可在此保存到配置文件

path = find_superbrowser_path(
    saved_path="",                    # 之前的保存路径
    search_paths=[r"E:\tools\zb.exe"], # 自定义搜索路径
    on_found=on_found,
)
```

## Common Mistakes

| 错误 | 原因 | 解决 |
|------|------|------|
| `startBrowser` 返回 -10003 | 账号没有 webdriver 权限或登录验证未关闭 | 企业管理后台开通权限 |
| `startBrowser` 返回 -10013 | 需要设备认证 | 检查账号是否已通过设备验证 |
| `updateCore` 一直超时 | 紫鸟主进程未完全关闭 | 关闭所有紫鸟进程后重试 |
| CDP 连接失败 "Target closed" | 店铺浏览器已关闭或端口不对 | 用 `scan_cdp_ports()` 诊断 |
| `getBrowserList` 返回空 | 账号没有店铺权限 | 企业管理后台分配权限 |
| Playwright 检测为自动化 | 紫鸟 V5 用 `--multip` 参数可缓解 | 启动参数加 `--multip` |
| `urllib.error.URLError` | 紫鸟 HTTP 服务未就绪 | 等 `updateCore` 成功后再调其他接口 |
| `ModuleNotFoundError: playwright` | 未安装 | `pip install playwright && playwright install` |

## Implementation Notes

- **必须先 `updateCore`** — 紫鸟启动后第一个必须调用的接口，否则 `startBrowser` 会因内核缺失而失败
- **`updateCore` 是轮询接口** — statusCode=0 才表示内核就绪，否则需要循环调用（最长 300s）
- **CDP 连接后店铺保持登录态** — 紫鸟已处理 cookie/代理，直接用 CDP 连接即可操作
- **`close()` ≠ `stop_browser()`** — `close()` 只断 CDP 不关店铺（保留 cookie），`stop_browser()` 通过 API 彻底关闭
- **V6 版本的 `privacyMode` 默认为 true** — 需要传 `privacyMode=False` 才能加载 cookies
- **API 返回的字段名不统一** — `coreVersion` 和 `core_version` 都可能出现，模块已兼容

## Platform Notes

### Windows (默认)
```python
cmd = [path, "--run_type=web_driver", "--ipc_type=http", f"--port={port}"]
```

### macOS
```python
cmd = ["open", "-a", client_path, "--args",
       "--run_type=web_driver", "--ipc_type=http", f"--port={port}"]
```

### Linux
```python
cmd = [path, "--no-sandbox",
       "--run_type=web_driver", "--ipc_type=http", f"--port={port}"]
```

> **注意：** `ziniao_browser.py` 当前仅实现了 Windows 启动命令。
> Mac/Linux 用户需自行修改 `launch_superbrowser()` 中的 `subprocess.Popen` 命令，
> 或直接使用 `ZigniaoAPI`（手动启动紫鸟后仅用 API 通信）。

## Related Files

| 文件 | 用途 |
|------|------|
| `ziniao_browser.py` | 本模块（~420 行） |
| `find_cdp_port.py` | 独立 CDP 端口诊断工具（CLI 直接运行） |
| `紫鸟自动化控制CDP技术文档.txt` | 紫鸟官方 API 文档（接口规范、错误码） |
| `amazon_bulk_send.py` | 完整使用案例（亚马逊卖家后台自动化） |
