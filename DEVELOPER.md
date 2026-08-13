# 亚马逊批量发送产品说明书邮件 — 开发者文档

## 1. 项目概况

| 项目 | 说明 |
|------|------|
| 名称 | 亚马逊批量发送产品说明书邮件 |
| 类型 | RPA 浏览器自动化工具 |
| 语言 | Python 3.14 |
| 规模 | 3339 行 / 58 函数 / 9 类 |
| 架构 | 单文件模块化（GUI → 后台线程 → Playwright 驱动浏览器） |
| 交付 | PyInstaller 单文件 exe（49MB，零依赖安装） |

## 2. 技术栈

```
┌─ GUI 层 ───────────────────────────────────┐
│  tkinter（InputDialog / StatusWindow）      │
│  线程安全：_run_on_tk_thread + queue.Queue  │
└────────────────────────────────────────────┘
                     │
┌─ 业务逻辑层 ───────────────────────────────┐
│  main() → run_task()                       │
│    ├─ send_email_with_pdf()  邮件发送       │
│    ├─ verify_and_follow_up() 回访验证       │
│    └─ export / summary        结果汇总       │
└────────────────────────────────────────────┘
                     │
┌─ 浏览器控制层 ─────────────────────────────┐
│  Playwright (connect_over_cdp)              │
│  ZigniaoAPI (HTTP REST → 紫鸟浏览器)         │
└────────────────────────────────────────────┘
```

| 组件 | 技术 | 用途 |
|------|------|------|
| GUI | tkinter | 参数输入弹窗 / 运行状态浮窗 / 确认弹窗 |
| 浏览器驱动 | Playwright | CDP 连接紫鸟店铺浏览器，页面操作自动化 |
| 紫鸟 API | HTTP POST (urllib) | 店铺列表查询 / 启动关闭店铺 / 内核更新 |
| 打包分发 | PyInstaller | 单文件 exe，含 Python 运行时 + Playwright 驱动 |
| 跨线程通信 | threading.Event + queue.Queue | GUI 线程与后台任务线程安全交互 |

## 3. 系统架构

### 3.1 线程模型

```
主线程                          后台线程
  │                               │
  ├─ InputDialog                  │
  │   (收集参数)                   │
  │                               │
  ├─ StatusWindow ───轮询──→ TaskStatus (共享)
  │   (暂停/终止/返回)             │
  │                               ├─ run_task()
  │                               │   ├─ open_store_via_api()
  │                               │   ├─ connect_to_store_cdp()
  │                               │   ├─ handle_login()
  │                               │   ├─ for asin in asins:
  │                               │   │   for order in orders:
  │                               │   │     send_email_with_pdf()
  │                               │   │     verify_and_follow_up()
  │                               │   └─ export / summary
  │                               │
  ├─ wait_window()                │
  └─ 清理                         └─ 线程结束
```

### 3.2 数据模型

```python
TaskConfig       # 任务参数（店铺/ASIN/PDF/日期/回访/干跑）
OrderInfo        # 订单信息（ID/买家/ASIN/销售渠道）
FailedRecord     # 失败记录（ASIN/订单/原因）
TaskStatus        # 运行状态（状态/进度/成功失败计数）
```

### 3.3 状态机

```
IDLE → LAUNCHING → CONNECTING → LOGGING_IN → SEARCHING → SENDING ⇄ VERIFYING → FINISHED
                                                    ↓              ↓
                                                PAUSED ←→ 恢复    STOPPED / ERROR
```

## 4. 核心模块详解

### 4.1 `send_email_with_pdf()` — 邮件发送

5 步流程，内置重试 + 页面刷新恢复：

```
步骤1: _click_buyer_name()      点击买家名称 → 新标签页打开联系页面
步骤2: _safe_select_radio()     选择"必要的法律披露信息"
步骤3: _upload_pdf()            上传说明书 PDF 附件
步骤4: _click_send_button()     点击发送按钮（4 级策略穿透 shadow DOM）
步骤5: _verify_send_success()   等待 3s → 轮询检测成功信号（最长 25s）
```

**重试机制**：页面全导航离开时全局重试（最多 2 次），AJAX 刷新由各步骤内部等待消化。

### 4.2 `_click_send_button()` — 发送按钮点击

Amazon `kat-button` web component 需要真实鼠标事件序列。4 级策略按优先级尝试：

| 级别 | 策略 | 原理 |
|------|------|------|
| 1 | Playwright `locator.click()` | 自动穿透 shadow DOM，真实鼠标事件 |
| 2 | `locator.dispatchEvent('click')` | 直接向元素派发 click |
| 3 | JS `MouseEvent` 序列 | mousedown → mouseup → click (bubbles) |
| 4 | JS `el.click()` 兜底 | 点击宿主元素 / 普通 button |

内置 4 轮等待重试（间隔 3/5/7/10s），应对 AJAX 刷新导致按钮暂时消失。

### 4.3 `_verify_send_success()` — 发送校验

多策略轮询检测（最长 25s）：

| 策略 | 检测内容 |
|------|---------|
| 成功文案 | 中/英/德/法/西/意/日 多语言关键词 |
| 成功横幅 | kat-banner / [class*="success"] / [role="alert"] |
| URL 跳转 | compose → conversation / thread / sent |

### 4.4 `ZigniaoAPI` — 紫鸟浏览器 API

HTTP REST 封装，`timeout=130s`（文档要求 ≥120s）：

```
updateCore()      → 检测/更新浏览器内核（150 次轮询，每次 2s）
applyAuth()       → 申请设备授权
getBrowserList()  → 获取店铺列表
findStore()       → 按名称/ID 匹配店铺（精确 → 模糊）
startBrowser()    → 启动店铺，返回 CDP debuggingPort
stopBrowser()     → 关闭店铺
```

### 4.5 `verify_and_follow_up()` — 回访验证

```
导航消息页 → 搜索订单编号 → 验证对话存在 → 发送回访消息
                                    ├─ 站点映射匹配 → 自动发送
                                    └─ 未映射站点 → 弹窗手动处理
```

## 5. 关键技术决策

### 5.1 Playwright CDP 连接 vs WebDriver

- **选择**：`chromium.connect_over_cdp(debuggingPort)`
- **原因**：紫鸟浏览器已启动 Chrome 实例并暴露 CDP 端口，直接连接避免额外启动浏览器实例

### 5.2 线程安全 tkinter

- **问题**：tkinter 只能在主线程操作，后台任务线程需弹窗交互
- **方案**：`_run_on_tk_thread(dialog_factory)` + `queue.Queue` + `root.after(0, ...)`
- **超时保护**：30s 超时回退，防止主线程退出后死锁

### 5.3 PyInstaller `sys.frozen` 路径修正

- **问题**：`__file__` 在单文件 exe 中指向临时解压目录，`output/` 和 `config.json` 每次丢失
- **方案**：
  ```python
  if getattr(sys, 'frozen', False):
      _APP_DIR = Path(sys.executable).parent  # exe 所在目录
  else:
      _APP_DIR = Path(__file__).parent
  ```

### 5.4 页面刷新恢复

- **AJAX 刷新**（URL 不变，DOM 短暂消失）：各步骤内部等待 + 重试
- **全页导航**（URL 脱离 messaging/contact）：全局重试，重新点击买家名称

### 5.5 干跑模式 (Dry Run)

- 邮件正常发送（含校验）
- 回访消息填入输入框后程序停止，需人工确认后手动发送

## 6. 文件结构

```
项目目录/
├── amazon_bulk_send.py          # 主程序（3339 行）
├── config.json                  # 持久化用户配置
├── output/                      # 运行时输出
│   ├── 执行日志_*.txt           # 详细运行日志
│   ├── 失败记录_*.csv           # 发送失败订单
│   └── processed_orders.json   # 已处理订单（防重复）
├── DEVELOPER.md                 # 本文档
└── 分发版/
    ├── 亚马逊批量发送邮件.exe    # PyInstaller 单文件
    └── 使用说明.txt
```

## 7. 构建与分发

```bash
# 构建 exe
python -m PyInstaller --onefile --console \
  --name "亚马逊批量发送邮件" \
  --add-binary "...playwright/driver/node.exe;playwright/driver/" \
  --add-data "...playwright/driver/package;playwright/driver/package/" \
  --hidden-import playwright --hidden-import playwright.sync_api \
  --hidden-import tkinter \
  amazon_bulk_send.py

# 输出：dist/亚马逊批量发送邮件.exe (~49MB)
```

## 8. 关键函数索引

| 函数 | 行号 | 职责 |
|------|------|------|
| `main()` | 3275 | 程序入口，循环启动 |
| `run_task()` | 2962 | 5 阶段主流程编排 |
| `send_email_with_pdf()` | 2146 | 邮件发送 + 重试 |
| `_click_send_button()` | 2361 | 4 策略点击发送按钮 |
| `_verify_send_success()` | 2540 | 发送后轮询校验 |
| `verify_and_follow_up()` | 2736 | 回访验证 + 发送 |
| `_click_buyer_name()` | 1920 | 点击买家名称 |
| `_upload_pdf()` | 2255 | PDF 附件上传 |
| `extract_paid_orders()` | 1647 | 订单提取（含分页） |
| `handle_login()` | 1358 | 亚马逊登录处理 |
| `open_store_via_api()` | 1203 | 紫鸟 API 启动店铺 |
| `InputDialog.show()` | 1003 | GUI 参数输入弹窗 |
| `_prompt_unmapped_site_manual()` | 2736 | 未映射站点手动处理 |
| `_is_page_navigated_away()` | 2078 | 页面全导航检测 |
| `parse_follow_up_messages()` | 630 | 多站点回访消息解析 |
