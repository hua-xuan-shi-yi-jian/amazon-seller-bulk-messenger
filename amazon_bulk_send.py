#!/usr/bin/env python3
"""
亚马逊批量发送产品说明书邮件
================================
功能：通过紫鸟浏览器自动登录亚马逊卖家后台，批量向已购用户发送产品说明书PDF和回访消息。

使用方式：
  1. 确保紫鸟浏览器已安装并登录账号
  2. 在紫鸟中配置目标店铺的 CDP 调试端口（默认 9222）
  3. 运行本脚本：python amazon_bulk_send.py
  4. 在弹窗中填入参数，开始执行

技术栈：Python 3 + Playwright (connect_over_cdp) + tkinter
"""

import csv
import json
import os
import re
import sys
import time
import random
import threading
import subprocess
import webbrowser
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path
from enum import Enum

# ---- tkinter GUI ----
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# ---- Playwright ----
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page, ElementHandle


# ============================================================================
# 常量定义
# ============================================================================

# ---- 导入紫鸟浏览器控制模块 ----
from ziniao_browser import (
    ZiniaoBrowser, ZigniaoAPI, launch_superbrowser, connect_to_store_cdp,
    validate_store_name, find_superbrowser_path,
    DEFAULT_SOCKET_PORT, ZIGNIAO_API_TIMEOUT,
)

# ---- 导入 a2autolib2 (ziniao_amz2.0) 亚马逊登录 + 站点切换模块 (V2 增强版) ----
# V2 相比 V1 的核心改进：
#   - 登录：URL白名单+表单检测预检，避免无效登录触发；自动处理 Switch accounts 中间页
#   - 站点切换：account-switcher 全页导航 + 条目匹配 + OTP 重试循环，比域名直跳更稳定
_amz2_path = str(Path(__file__).parent / "ziniao_amz2.0")
if _amz2_path not in sys.path:
    sys.path.insert(0, _amz2_path)

from a2autolib2.amazon.login import LoginHandler, quick_login
from a2autolib2.amazon.marketplace import switch_to_marketplace
from a2autolib2.amazon.constants import DOMAIN_TO_COUNTRY

# ---- 站点 URL 生成（按所选 marketplace 动态拼域名）----
COUNTRY_TO_DOMAIN = {v: k for k, v in DOMAIN_TO_COUNTRY.items()}  # "美国" → "amazon.com"
MARKETPLACE_OPTIONS = list(DOMAIN_TO_COUNTRY.values())            # GUI 下拉框选项

_FALLBACK_DOMAIN = "amazon.co.uk"  # 未选站点时的默认域名（英国站）


def _get_seller_central_domain(marketplace: str = "") -> str:
    """根据目标站点获取 Seller Central 域名。"""
    return COUNTRY_TO_DOMAIN.get(marketplace, _FALLBACK_DOMAIN)


def get_seller_central_url(marketplace: str = "") -> str:
    """获取指定站点的 Seller Central 入口 URL。"""
    return f"https://sellercentral.{_get_seller_central_domain(marketplace)}"


def get_orders_page_url(marketplace: str = "") -> str:
    """获取指定站点的订单管理页 URL。"""
    domain = _get_seller_central_domain(marketplace)
    return f"https://sellercentral.{domain}/orders-v3/ref=xx_myo_favb_xx"


def get_messages_page_url(marketplace: str = "") -> str:
    """获取指定站点的消息页 URL。"""
    domain = _get_seller_central_domain(marketplace)
    return f"https://sellercentral.{domain}/messaging/inbox?fi=all"


# 向后兼容：未选站点时的默认 URL（英国站）
AMAZON_SELLER_CENTRAL = get_seller_central_url("")
ORDERS_PAGE_URL = get_orders_page_url("")
MESSAGES_PAGE_URL = get_messages_page_url("")

# 线程局部存储：并发双店铺时每个线程持有独立的站点 URL
_url_store = threading.local()

def _get_sc_url() -> str:
    """获取当前线程的 Seller Central 基础 URL。"""
    return getattr(_url_store, 'seller_central', AMAZON_SELLER_CENTRAL)

def _get_orders_url() -> str:
    """获取当前线程的订单管理页 URL。"""
    return getattr(_url_store, 'orders_page', ORDERS_PAGE_URL)

def _get_messages_url() -> str:
    """获取当前线程的消息页 URL。"""
    return getattr(_url_store, 'messages_page', MESSAGES_PAGE_URL)

# 紫鸟 HTTP API 默认端口（从 ziniao_browser 继承，此处保留以兼容旧引用）
# DEFAULT_SOCKET_PORT 和 ZIGNIAO_API_TIMEOUT 已由上面导入

# 操作间隔（秒），加入随机抖动避免行为检测
MIN_DELAY = 0.2
MAX_DELAY = 0.8

# 应用根目录 —— PyInstaller 单文件模式下 __file__ 指向临时解压目录，
# 需要改用 exe 所在目录，确保 output/、config.json、processed_orders.json
# 在多次运行间持久保留。
if getattr(sys, 'frozen', False):
    _APP_DIR = Path(sys.executable).parent
else:
    _APP_DIR = Path(__file__).parent

# 输出目录
OUTPUT_DIR = _APP_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

# 应用图标路径（PyInstaller --onefile 时图标在临时解压目录，否则在 exe/脚本同级目录）
_ICON_NAME = "amazon_mail_tool.ico"
if getattr(sys, 'frozen', False):
    # --onefile: sys._MEIPASS 是临时解压目录（--add-data 打包的文件在此）
    _MEIPASS = getattr(sys, '_MEIPASS', str(_APP_DIR))
    _ICON_PATH = Path(_MEIPASS) / _ICON_NAME
else:
    _ICON_PATH = _APP_DIR / _ICON_NAME

def get_app_icon_path() -> Optional[Path]:
    """获取应用图标路径，文件存在则返回，否则返回 None。"""
    # 兼容文件系统里可能带 ~tplv 后缀的实际文件名
    if _ICON_PATH.exists():
        return _ICON_PATH
    # 模糊匹配：找目录下以 "amazon_mail_tool" 开头的 .ico 文件
    candidates = sorted(_APP_DIR.glob("amazon_mail_tool*.ico"))
    if candidates:
        return candidates[0]
    return None

# ---- 已处理订单记录（防重复发送）----
# 默认共享文件（向后兼容）
PROCESSED_ORDERS_FILE = OUTPUT_DIR / "processed_orders.json"

def _get_processed_orders_file(store_name: str = "") -> Path:
    """获取指定店铺的已处理订单文件路径。
    空字符串返回默认共享文件（向后兼容）；非空则按店铺名隔离。"""
    if not store_name:
        return PROCESSED_ORDERS_FILE
    safe_name = re.sub(r'[\\/:*?"<>|]', '_', store_name)
    return OUTPUT_DIR / f"processed_orders_{safe_name}.json"

# 文件级锁：保护 load → modify → save 操作为原子操作
_processed_orders_locks: dict[str, threading.Lock] = {}
_processed_orders_locks_lock = threading.Lock()  # 保护锁字典本身

def _get_processed_orders_lock(filepath: Path) -> threading.Lock:
    """获取或创建指定文件的锁（线程安全）。"""
    key = str(filepath)
    with _processed_orders_locks_lock:
        if key not in _processed_orders_locks:
            _processed_orders_locks[key] = threading.Lock()
        return _processed_orders_locks[key]

def load_processed_orders(store_name: str = "") -> set[str]:
    """加载已处理订单号集合。store_name 非空时按店铺隔离。"""
    filepath = _get_processed_orders_file(store_name)
    if filepath.exists():
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            ids = data.get("order_ids", [])
            label = f" ({store_name})" if store_name else ""
            print(f"[INFO] 已加载 {len(ids)} 条历史订单记录{label}")
            return set(ids)
        except Exception as e:
            print(f"[WARN] 读取历史订单记录失败: {e}")
    return set()

def save_processed_order(order_id: str, store_name: str = ""):
    """追加一条订单号到历史记录。store_name 非空时按店铺隔离。
    使用文件级锁确保 load→modify→save 原子性。"""
    filepath = _get_processed_orders_file(store_name)
    lock = _get_processed_orders_lock(filepath)
    with lock:
        existing = load_processed_orders(store_name)
        existing.add(order_id)
        data = {
            "order_ids": sorted(existing),
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(existing),
        }
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[WARN] 保存订单历史失败: {e}")

def clear_processed_orders(store_name: str = "") -> int:
    """清除所有历史记录，返回清除数量。store_name 非空时按店铺隔离。
    使用文件级锁确保读取计数→删除文件为原子操作。"""
    filepath = _get_processed_orders_file(store_name)
    lock = _get_processed_orders_lock(filepath)
    with lock:
        count = len(load_processed_orders(store_name))
        try:
            if filepath.exists():
                filepath.unlink()
            label = f" ({store_name})" if store_name else ""
            print(f"[INFO] 已清除 {count} 条历史订单记录{label}")
        except Exception as e:
            print(f"[WARN] 清除历史记录失败: {e}")
    return count

# ---- 文件日志 ----
_LOG_FILE = OUTPUT_DIR / f"执行日志_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"

class _GuiLogger:
    """同时将输出写入日志文件和 GUI 文本组件（线程安全）。

    - 始终写入日志文件（行缓冲，实时刷新）
    - 如果绑定了 tk.Text 组件，通过 after() 在主线程安全写入
    - 不再写入 sys.stdout（console=False 时无控制台窗口）
    """

    def __init__(self, filepath: Path):
        self.terminal = sys.stdout  # 保留引用，开发模式下仍可用
        self.log = open(filepath, "w", encoding="utf-8", buffering=1)  # 行缓冲
        self._widget: Optional[tk.Text] = None
        self._closed = False

    def attach_widget(self, widget: tk.Text):
        """绑定 GUI 日志显示组件（线程安全——可从任意线程调用）。"""
        self._widget = widget

    def detach_widget(self):
        """解绑 GUI 日志组件。"""
        self._widget = None

    def write(self, message):
        # 写入日志文件（关闭后静默忽略——窗口关闭后仍可能有 print 调用）
        if not self._closed:
            try:
                self.log.write(message)
                self.log.flush()
            except (ValueError, OSError):
                pass  # 文件已被关闭
        # 如果绑定了 GUI 组件，通过 after() 序列化到主线程
        if self._widget is not None:
            try:
                self._widget.after(0, self._append_to_widget, message)
            except tk.TclError:
                pass  # 组件已销毁

    def _append_to_widget(self, message: str):
        """在主线程中追加文本到日志组件（由 after() 回调）。"""
        try:
            self._widget.configure(state='normal')
            self._widget.insert(tk.END, message)
            self._widget.see(tk.END)
            self._widget.configure(state='disabled')
        except tk.TclError:
            pass  # 组件已销毁

    def flush(self):
        if not self._closed:
            try:
                self.log.flush()
            except (ValueError, OSError):
                pass

    def close(self):
        self._closed = True
        self._widget = None
        try:
            self.log.close()
        except Exception:
            pass


_logger = _GuiLogger(_LOG_FILE)
sys.stdout = _logger

print(f"[LOG] 日志文件: {_LOG_FILE}")

# 日期格式校验正则
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 配置文件路径（保存紫鸟路径等持久化设置）
CONFIG_FILE = _APP_DIR / "config.json"

# 紫鸟默认搜索路径（按优先级排列）
SUPERBROWSER_DEFAULT_SEARCH_PATHS = [
    r"D:\紫鸟\SuperBrowser\starter.exe",
    r"D:\软件\SuperBrowser\starter.exe",
    r"C:\Program Files\SuperBrowser\starter.exe",
    r"C:\Program Files (x86)\SuperBrowser\starter.exe",
]

def load_config() -> dict:
    """从配置文件加载持久化设置。"""
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[WARN] 读取配置文件失败: {e}")
    return {}


def save_config(config: dict):
    """保存持久化设置到配置文件。"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        print(f"[INFO] 配置已保存: {CONFIG_FILE}")
    except Exception as e:
        print(f"[WARN] 保存配置文件失败: {e}")


def get_superbrowser_path() -> Optional[str]:
    """
    获取紫鸟浏览器路径。

    优先级：
    1. config.json 中保存的路径（如果文件存在）
    2. 默认搜索路径中第一个存在的
    3. 返回 None（需用户手动输入）
    """
    config = load_config()

    # 1. 从配置读取
    saved_path = config.get("superbrowser_path", "")
    if saved_path and os.path.isfile(saved_path):
        return saved_path

    if saved_path and not os.path.isfile(saved_path):
        print(f"[WARN] 配置中的紫鸟路径已失效: {saved_path}")

    # 2. 搜索默认路径
    for p in SUPERBROWSER_DEFAULT_SEARCH_PATHS:
        if os.path.isfile(p):
            # 自动发现 → 写入配置
            config["superbrowser_path"] = p
            save_config(config)
            print(f"[INFO] 自动发现紫鸟路径: {p}")
            return p

    # 3. 找不到 → 需要用户输入
    return None


# ============================================================================
# 线程安全的 tkinter 辅助工具
# ============================================================================

# 模块级主线程 Tk 根窗口引用
_tk_root: Optional[tk.Tk] = None


def set_tk_root(root: tk.Tk):
    """设置主线程的 Tk 根窗口（在创建子线程前调用）。"""
    global _tk_root
    _tk_root = root


def _run_on_tk_thread(dialog_factory):
    """
    从任意线程安全地创建 Toplevel 对话框。

    dialog_factory(parent) → result
    接收一个 Toplevel 父窗口，创建并运行对话框，返回结果。
    实际执行总是序列化到主线程。
    """
    if _tk_root is None:
        return dialog_factory(None)

    # 检查 root 是否仍然有效
    try:
        _tk_root.winfo_exists()
    except Exception:
        return dialog_factory(None)

    import queue
    result_queue: queue.Queue = queue.Queue()

    def _wrapper():
        try:
            result = dialog_factory(_tk_root)
            result_queue.put(("ok", result))
        except Exception as e:
            result_queue.put(("err", e))

    # 始终通过 after() 排队到主线程，避免 "main thread is not in main loop"
    try:
        _tk_root.after(0, _wrapper)
    except Exception:
        # tk root 已被销毁，回退到无 parent 模式
        return dialog_factory(None)

    try:
        status, value = result_queue.get(timeout=30)
        if status == "err":
            raise value
        return value
    except queue.Empty:
        # 超时（主线程可能已退出），回退
        print("  [WARN] tkinter 对话框超时，结果可能未确认")
        return None


# ============================================================================
# 数据模型
# ============================================================================

@dataclass
class TaskConfig:
    """一次批量发送任务的配置参数"""
    company: str = ""                  # 紫鸟公司名
    username: str = ""                 # 紫鸟用户名
    password: str = ""                 # 紫鸟密码
    store_name: str = ""               # 店铺名称，如 BS002-UK
    asins: list[str] = field(default_factory=list)  # ASIN 列表
    pdf_path: str = ""                 # 说明书 PDF 文件路径
    start_date: str = ""               # 订单日期范围起始 (YYYY-MM-DD)
    end_date: str = ""                 # 订单日期范围结束 (YYYY-MM-DD)
    follow_up_message: str = ""        # 回访信息内容（原始文本）
    follow_up_messages: dict = field(default_factory=dict)  # 站点→回访信息映射，如 {"de": "Guten Tag!...", "fr": "Bonjour!..."}
    socket_port: int = 18888           # 紫鸟 API 端口（--port 参数）
    dry_run: bool = True               # 干跑模式（默认开启，不实际发送）
    marketplace: str = ""              # 目标站点（如"美国"、"英国"、"德国"），留空则使用默认英国站


@dataclass
class OrderInfo:
    """从订单管理页提取的订单信息"""
    order_id: str = ""
    buyer_name: str = ""
    asin: str = ""
    sales_channel: str = ""  # 销售渠道，如 Amazon.de
    page_num: int = 1  # 该订单所在分页（执行阶段回跳定位买家行用）


@dataclass
class FailedRecord:
    """发送失败记录"""
    asin: str = ""
    order_id: str = ""
    buyer_name: str = ""
    reason: str = ""


# ============================================================================
# 工具函数
# ============================================================================

def random_delay(min_s: float = MIN_DELAY, max_s: float = MAX_DELAY):
    """随机延迟，降低被亚马逊行为检测的风险。响应暂停/终止事件。"""
    duration = random.uniform(min_s, max_s)
    elapsed = 0.0
    step = 0.15  # 每 150ms 检查一次事件
    while elapsed < duration:
        _check_stop_global()
        _wait_if_paused_global()
        time.sleep(min(step, duration - elapsed))
        elapsed += step


def timestamp_str() -> str:
    """返回当前时间戳字符串，用于文件命名"""
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def safe_find(page: Page, selectors: list[str], timeout: int = 5000) -> Optional[ElementHandle]:
    """
    尝试多个选择器，返回第一个匹配的元素。
    使用累积超时：每个选择器有合理的等待时间，总计不超过 timeout。
    """
    per_selector = max(1500, timeout // max(1, len(selectors)))
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="attached", timeout=per_selector)
            return loc.element_handle()
        except Exception:
            continue
    return None


def _wait_page_ready(page: Page, label: str = "", timeout: int = 5000):
    """
    安全等待页面加载完成。
    - 使用 domcontentloaded 而非 networkidle：Amazon SPA 有永不关闭的长轮询连接，
      networkidle 永远达不到，每次白白等满超时。domcontentloaded 在 SPA 场景下
      立即返回（DOM 已加载），在偶发的全页跳转时有效等待。
    - 超时不抛异常，打印警告后继续。
    """
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout)
    except Exception:
        if label:
            print(f"  [INFO] '{label}' 等待超时，继续执行...")


def _wait_orders_table_ready(page: Page, label: str = "",
                             timeout: float = 30.0, stable_rounds: int = 5,
                             lazy_load: bool = True) -> bool:
    """
    等待订单表格渲染完成（新版卖家平台 orders-v3 为 SPA + 懒加载）。

    实测渲染生命周期（2026-08-13, Chrome 138）：
      t≈2s   spinner(#orders-table-loading-spinner) 出现，页面显示
             "未找到与指定搜索条件相匹配的订单。"占位文本
      t≈4s   spinner 消失，仅渲染前 15 行（懒加载首波）
      t≈10s  其余行数懒加载补足，期间无 spinner；需向下滚动窗口
             才能触发剩余部分加载（用户实测确认）
    因此等待分两阶段：
      1) 等 spinner 消失（防 0 订单占位符误判）；
      2) "滚到底 → 数行数"循环，行数连续 stable_rounds 轮滚动不变
         才算加载完（覆盖懒加载的假静止期）。

    参数:
        lazy_load: True=完整模式（阶段2滚到底触发懒加载，行数稳定 stable_rounds 轮）；
                   False=轻量模式（不滚动，首波行稳定 2 轮即返回）。
                   搜索 ASIN / 设置时间区间阶段用轻量模式，避免在筛选未定型时
                   反复触发整表懒加载；提取/翻页/回跳阶段用完整模式。

    超时仅告警、不抛异常，由调用方继续原有流程（扫描函数自带诊断）。
    """
    deadline = time.time() + timeout

    def _snapshot() -> Optional[tuple]:
        try:
            return tuple(page.evaluate(
                r"""() => {
                    const el = document.querySelector('#orders-table-loading-spinner');
                    const spinner = !!(el && (el.offsetWidth || el.offsetHeight));
                    const rows = [...document.querySelectorAll('tr')]
                        .filter(r => /\d{3}-\d{7}-\d{7}/.test(r.textContent || '')).length;
                    const txt = (document.body.textContent || '').replace(/\s+/g, ' ');
                    const empty = txt.includes('未找到与指定搜索条件相匹配的订单')
                               || txt.includes('No orders found');
                    return [spinner, rows, empty];
                }"""))
        except Exception:
            return None

    def _scroll_to_bottom() -> None:
        """滚动页面到底部，触发懒加载（异常不影响等待流程）。"""
        try:
            page.evaluate(
                r"""() => {
                    const sc = document.scrollingElement || document.body;
                    sc.scrollTop = sc.scrollHeight;
                    window.scrollTo(0, document.body.scrollHeight);
                }""")
        except Exception:
            pass

    # 阶段1：等 spinner 消失（若出现过）
    while time.time() < deadline:
        _check_stop_global()
        _wait_if_paused_global()
        snap = _snapshot()
        if snap is None:
            time.sleep(0.5)
            continue
        if snap[0]:
            time.sleep(0.3)
            continue
        break

    # 阶段2：滚动加载循环，行数连续稳定才算就绪
    # （轻量模式不滚动：首波行稳定 2 轮即返回，不触发剩余行的懒加载）
    stable = 0
    last_rows, last_empty = -1, False
    while time.time() < deadline:
        _check_stop_global()
        _wait_if_paused_global()
        if lazy_load:
            _scroll_to_bottom()
        time.sleep(1.0)
        snap = _snapshot()
        if snap is None:
            time.sleep(0.5)
            continue
        spinner, rows, empty = snap
        if spinner:
            # 又开始加载，重置稳定计数
            stable = 0
            last_rows, last_empty = -1, False
            continue
        if rows == last_rows and empty == last_empty:
            stable += 1
        else:
            stable = 1
            last_rows, last_empty = rows, empty
        if last_rows > 0 or last_empty:
            # 有订单行：完整模式需 stable_rounds 轮滚动不变
            # （≈7s，覆盖懒加载平台期 ~6s）；轻量模式 2 轮即可（只等首波行）；
            # 空状态：2 轮即可（真·空结果约 3s 即稳定，不必多等）
            if lazy_load and last_rows > 0:
                need = stable_rounds
            else:
                need = 2
            if stable >= need:
                mode = "懒加载完成" if (lazy_load and last_rows > 0) else "轻量就绪"
                state = f"{last_rows} 行订单" if last_rows else "空状态已确认"
                print(f"  [等待就绪] {label}: 表格稳定（{state}，{mode}）")
                return True
        else:
            # 无订单行且无空状态提示：可能仍在初始化，继续等
            stable = 0

    print(f"  [WARN] 等待订单表格就绪超时 ({timeout}s)，继续执行")
    return False


def safe_click(page: Page, selectors: list[str], label: str = "") -> bool:
    """
    尝试点击匹配的第一个元素。成功返回 True。
    """
    el = safe_find(page, selectors)
    if el:
        try:
            el.click()
            if label:
                print(f"  [OK] 点击: {label}")
            random_delay(0.3, 1.0)
            return True
        except Exception:
            pass
    # 回退：尝试按文本内容点击
    for text in [label] if label else []:
        try:
            page.get_by_text(text, exact=False).first.click(timeout=3000)
            print(f"  [OK] 文本点击: {text}")
            random_delay(0.3, 1.0)
            return True
        except Exception:
            continue
    print(f"  [FAIL] 无法点击: {label or selectors}")
    return False


# ============================================================================
# 运行状态追踪 + 浮窗
# ============================================================================

class RunState(Enum):
    """运行状态枚举"""
    IDLE = "等待开始"
    LAUNCHING = "启动紫鸟"
    CONNECTING = "连接浏览器"
    LOGGING_IN = "登录亚马逊"
    SEARCHING = "搜索订单"
    SENDING = "发送邮件"
    VERIFYING = "验证消息"
    FINISHED = "已完成"
    PAUSED = "已暂停"
    STOPPED = "已终止"
    ERROR = "出错"


@dataclass
class TaskStatus:
    """线程间共享的运行状态"""
    state: RunState = RunState.IDLE
    current_asin: str = ""
    current_order_id: str = ""
    asin_index: int = 0
    asin_total: int = 0
    order_index: int = 0
    order_total: int = 0
    success_count: int = 0
    fail_count: int = 0
    message: str = ""


class StatusHolder:
    """轻量级状态容器 —— 不含 Toplevel 窗口，用于统一窗口内联显示状态。

    替代 StatusWindow 在 UnifiedWindow 中使用，仅持有 TaskStatus + 店铺名。
    """

    def __init__(self, store_name: str = ""):
        self.status = TaskStatus()
        self.store_name = store_name



# ============================================================================
# 回访信息站点解析
# ============================================================================

def parse_follow_up_messages(raw_text: str) -> dict[str, str]:
    """
    解析用户输入的回访信息，支持三种格式：

    格式1（JSON二维数组，用户常用）：
        [["Amazon.de", "Guten Tag!..."],["Amazon.fr", "Bonjour!..."]]

    格式2（JSON对象数组）：
        [{"站点":"de","回访信息":"Guten Tag!..."},{"站点":"fr","回访信息":"Bonjour!..."}]

    格式3（内联列表）：
        [[de，Guten Tag!...],[fr，Bonjour!...]]

    返回：站点代码 → 回访消息 的映射字典。
    无法解析为站点映射格式时返回空字典（视为纯文本回访消息）。
    """
    if not raw_text or not raw_text.strip():
        return {}

    text = raw_text.strip()

    # 如果以 [ 开头，尝试解析为 JSON 或 Python 字面量
    if text.startswith("["):
        items = None
        # 先尝试 JSON
        try:
            items = json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            # 再尝试 Python 字面量（支持 """...""" 三引号等多行字符串）
            try:
                import ast
                items = ast.literal_eval(text)
            except (SyntaxError, ValueError):
                pass

        if isinstance(items, list) and len(items) > 0:
            result = {}
            skipped = 0
            for item in items:
                if isinstance(item, list) and len(item) >= 2:
                    # 格式1: ["Amazon.de", "message text"]
                    site = str(item[0]).strip().lower()
                    msg = str(item[1]).strip()
                    if site and msg:
                        result[site] = msg
                    else:
                        skipped += 1
                elif isinstance(item, dict):
                    site = (item.get("站点") or item.get("site") or "").strip().lower()
                    msg = (item.get("回访信息") or item.get("message") or "").strip()
                    if site and msg:
                        result[site] = msg
                    else:
                        skipped += 1
                else:
                    skipped += 1
                    print(f"  [WARN] 跳过无法识别的条目类型: {type(item).__name__}: {str(item)[:80]}")
            if skipped > 0:
                print(f"  [WARN] {skipped} 个条目因格式不匹配被跳过")
            if result:
                print(f"[INFO] 解析站点回访信息 (JSON数组): {list(result.keys())}")
                return result
            else:
                print("[WARN] JSON/列表解析成功但无有效站点条目，请检查数组元素格式")

    # 尝试格式3：[[站点，回访信息],[站点,回访信息]]（内联文本，非JSON）
    if text.startswith("[[") and text.endswith("]]"):
        try:
            pairs = re.findall(r'\[([^\[\]]+?)[，,]([^\[\]]+?)\]', text)
            if pairs:
                result = {}
                for site, msg in pairs:
                    site = site.strip().lower()
                    msg = msg.strip()
                    if site and msg:
                        result[site] = msg
                if result:
                    print(f"[INFO] 解析站点回访信息 (内联列表): {list(result.keys())}")
                    return result
        except Exception:
            pass

    # 无法解析为站点映射
    # 如果输入以 [ 开头（疑似多站点格式），打印警告帮助排查
    if text.startswith("["):
        print("[WARN] 输入疑似多站点回访格式（以 [ 开头），但 JSON 和 Python 字面量解析均失败")
        print("[WARN] 请检查格式是否正确：使用标准 JSON 双引号，或内联 [[站点,消息]] 格式")
    return {}


def get_follow_up_message_for_order(
    follow_up_messages: dict[str, str],
    sales_channel: str,
    fallback_message: str = "",
) -> str:
    """
    根据订单的销售渠道获取对应的回访消息。

    从 sales_channel（如 "Amazon.de"）中提取站点后缀（如 "de"），
    在 follow_up_messages 中查找匹配的回访消息。

    参数：
        follow_up_messages: 站点代码 → 回访消息 映射
        sales_channel: 销售渠道，如 "Amazon.de", "Amazon.fr"
        fallback_message: 如果没有匹配的站点消息，使用的回退消息

    返回：匹配的回访消息，或回退消息
    """
    # 单站点模式（纯文本回访消息）：直接使用回退消息
    if not follow_up_messages:
        # 安全检查：如果回退消息看起来像未成功解析的多站点格式数据
        # （以 [ 开头，如 [["Amazon.de","..."],...]），则不要使用它，
        # 避免将整个站点→消息映射的原始 data 全部发送给用户。
        stripped = (fallback_message or "").strip()
        if stripped.startswith("["):
            print("[WARN] 回访消息格式疑似多站点数据但解析失败，拒绝将原始数据作为消息发送")
            print("[WARN] 请检查回访信息是否使用了正确的 JSON 格式，或切换为纯文本模式")
            return ""
        return fallback_message

    # 多站点模式但无法识别订单站点：不发送，避免将原始 JSON 数据作为消息发出
    if not sales_channel:
        print("[WARN] 多站点模式但无法识别订单站点，跳过回访")
        return ""

    # sales_channel 如 "Amazon.de" → 直接用 lower() 匹配用户输入的 key
    channel_key = sales_channel.lower().strip()

    if channel_key in follow_up_messages:
        print(f"[INFO] 站点匹配: {sales_channel} → 使用站点专用回访消息")
        return follow_up_messages[channel_key]

    # 多站点模式但无匹配 → 不发送
    print(f"[WARN] 站点 '{sales_channel}' 无对应回访消息模板，跳过回访")
    return ""


# ============================================================================
# GUI 输入弹窗
# ============================================================================

class InputDialog:
    """
    tkinter 弹窗：收集用户输入 — 支持最多2个店铺并发执行。

    店铺名称以英文逗号分隔（最多2个），每个店铺可独立设置目标站点、ASIN、
    说明书 PDF、回访信息。店铺2未填的字段自动继承店铺1的设置。
    """

    # ---- 字体常量 ----
    _FONT = ("Microsoft YaHei", 9)
    _FONT_BOLD = ("Microsoft YaHei", 9, "bold")
    _FONT_TITLE = ("Microsoft YaHei", 10, "bold")
    _FONT_SMALL = ("Microsoft YaHei", 8)
    _LABEL_W = 12  # 标签统一宽度（字符数）

    def __init__(self):
        self.results: list[TaskConfig] = []

        # === 执行模式状态 ===
        self._exec_mode = False
        self._stop_event: Optional[threading.Event] = None
        self._pause_event: Optional[threading.Event] = None
        self._return_event: threading.Event = threading.Event()
        self._status_holders: list[StatusHolder] = []
        self._threads: list[threading.Thread] = []
        self._polling_id: Optional[str] = None

        # === 执行模式组件引用（按需创建）===
        self._exec_frame: Optional[tk.Frame] = None
        self._log_text: Optional[tk.Text] = None
        self._status_frames: list[tk.Frame] = []
        self._status_labels: list[dict] = []

        # === 底部按钮引用 ===
        self._bottom_frame: Optional[tk.Frame] = None
        self.btn_start: Optional[tk.Button] = None
        self.btn_cancel: Optional[tk.Button] = None
        self.btn_pause: Optional[tk.Button] = None
        self.btn_stop_btn: Optional[tk.Button] = None
        self.btn_return: Optional[tk.Button] = None
        self._dry_run_cb: Optional[tk.Checkbutton] = None

        self.root = tk.Tk()
        self.root.title("亚马逊批量发送邮件")
        self.root.configure(bg='#F7F8FA')
        self.root.geometry("820x960")
        self.root.resizable(True, True)
        self.root.minsize(820, 800)
        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)

        # 设置窗口图标
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.root.iconbitmap(str(icon_path))
            except Exception:
                pass

        # 居中显示
        self.root.update_idletasks()
        w, h = 820, 960
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.root.geometry(f"{w}x{h}+{x}+{y}")

        self._build_ui()

    # ------------------------------------------------------------------
    # 卡片布局辅助
    # ------------------------------------------------------------------
    def _make_card(self, parent, title):
        """创建一个白色卡片 Frame，返回 (card, content)。"""
        card = tk.Frame(parent, bg='white', highlightthickness=1,
                        highlightbackground='#E5E7EB', highlightcolor='#E5E7EB')
        # 标题行
        header = tk.Frame(card, bg='white')
        header.pack(fill='x', padx=18, pady=(14, 6))
        tk.Label(header, text=title, font=self._FONT_TITLE,
                 bg='white', fg='#1F2937').pack(side='left')
        ttk.Separator(card, orient='horizontal').pack(fill='x', padx=18)
        # 内容区
        content = tk.Frame(card, bg='white')
        content.pack(fill='x', padx=18, pady=(10, 14))
        return card, content

    @staticmethod
    def _label(parent, text, fg='#6B7280', **kw):
        """统一标签样式。"""
        return tk.Label(parent, text=text, font=InputDialog._FONT,
                        bg='white', fg=fg, **kw)

    @staticmethod
    def _entry(parent, width=None, **kw):
        """统一扁平输入框（无阴影，1px 边框）。"""
        opts = dict(font=InputDialog._FONT, relief='flat', borderwidth=1,
                    highlightthickness=1, highlightbackground='#D1D5DB',
                    highlightcolor='#2563EB')
        if width:
            opts['width'] = width
        opts.update(kw)
        return tk.Entry(parent, **opts)

    @staticmethod
    def _btn_secondary(parent, text, command):
        """灰色次要按钮。"""
        return tk.Button(parent, text=text, font=InputDialog._FONT,
                         bg='#F3F4F6', fg='#374151', relief='flat',
                         padx=14, pady=3, command=command,
                         activebackground='#D1D5DB', activeforeground='#374151',
                         cursor='hand2')

    @staticmethod
    def _btn_primary(parent, text, command):
        """蓝色主按钮。"""
        return tk.Button(parent, text=text, font=InputDialog._FONT_BOLD,
                         bg='#2563EB', fg='white', relief='flat',
                         padx=24, pady=5, command=command,
                         activebackground='#1D4ED8', activeforeground='white',
                         cursor='hand2')

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def _build_ui(self):
        """构建 Windows 11 Fluent Design 风格 UI — 4 卡片模块布局。"""
        saved_config = load_config()

        # ---- 全局去阴影：ttk 扁平样式 ----
        style = ttk.Style()
        style.configure('TCombobox', relief='flat', borderwidth=1)

        # ---- 滚动区域（Canvas + Scrollbar）----
        canvas_frame = tk.Frame(self.root, bg='#F7F8FA')
        canvas_frame.pack(fill='both', expand=True)
        self._input_container = canvas_frame  # 保存引用，执行模式切换用

        self._canvas = tk.Canvas(canvas_frame, bg='#F7F8FA', highlightthickness=0)
        scrollbar = ttk.Scrollbar(canvas_frame, orient='vertical', command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side='right', fill='y')
        self._canvas.pack(side='left', fill='both', expand=True)

        # ---- 卡片主容器（Canvas 内部）----
        main = tk.Frame(self._canvas, bg='#F7F8FA')
        self._canvas_window = self._canvas.create_window((0, 0), window=main, anchor='nw')

        # Canvas 宽度变化 → 同步 inner frame 宽度 + 更新滚动区域
        def _on_canvas_configure(event):
            self._canvas.itemconfig(self._canvas_window, width=event.width)
            # 内容未超出时不滚动
            ch = self._canvas.winfo_height()
            fh = self._scroll_inner.winfo_reqheight() + 22
            self._canvas.configure(scrollregion=(0, 0, event.width, max(fh, ch)))
        self._canvas.bind('<Configure>', _on_canvas_configure)

        # 鼠标滚轮滚动
        def _on_mousewheel(event):
            self._canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')
        self._canvas.bind('<Enter>', lambda e: self._canvas.bind_all('<MouseWheel>', _on_mousewheel))
        self._canvas.bind('<Leave>', lambda e: self._canvas.unbind_all('<MouseWheel>'))

        # 卡片内容 padding
        self._scroll_inner = tk.Frame(main, bg='#F7F8FA')
        self._scroll_inner.pack(fill='x', padx=16, pady=(14, 8))
        main = self._scroll_inner  # 后续代码用 main 作为卡片容器

        # Inner frame 大小变化 → 更新滚动区域
        def _on_inner_configure(event):
            ch = self._canvas.winfo_height()
            fh = self._scroll_inner.winfo_reqheight() + 22
            self._canvas.configure(scrollregion=(0, 0, self._canvas.winfo_width(), max(fh, ch)))
        self._scroll_inner.bind('<Configure>', _on_inner_configure)

        # ================================================================
        # Card 1: 基础环境配置
        # ================================================================
        card1, c1 = self._make_card(main, "基础环境配置")

        # 紫鸟浏览器路径
        r1 = tk.Frame(c1, bg='white')
        r1.pack(fill='x', pady=(0, 10))
        self._label(r1, "浏览器路径", width=self._LABEL_W, anchor='w').pack(side='left')
        self.entry_superbrowser = self._entry(r1)
        self.entry_superbrowser.pack(side='left', fill='x', expand=True, padx=(10, 0))
        self._btn_secondary(r1, "浏览", self._select_superbrowser).pack(side='left', padx=(8, 0))

        saved_path = get_superbrowser_path()
        if saved_path:
            self.entry_superbrowser.insert(0, saved_path)

        # 紫鸟登录信息
        r2 = tk.Frame(c1, bg='white')
        r2.pack(fill='x')
        self._label(r2, "登录信息", width=self._LABEL_W, anchor='w').pack(side='left')
        login_frame = tk.Frame(r2, bg='white')
        login_frame.pack(side='left', fill='x', expand=True, padx=(10, 0))

        for lbl, var_name, w in [("公司", "entry_company", 16),
                                  ("用户名", "entry_username", 10),
                                  ("密码", "entry_password", 10),
                                  ("端口", "entry_port", 5)]:
            tk.Label(login_frame, text=lbl, font=self._FONT,
                     bg='white', fg='#9CA3AF').pack(side='left')
            ent = self._entry(login_frame, width=w,
                              show='*' if lbl == '密码' else '')
            ent.pack(side='left', padx=(2, 10) if lbl != '端口' else (2, 0))
            setattr(self, var_name, ent)

        self.entry_port.insert(0, str(saved_config.get('socket_port', DEFAULT_SOCKET_PORT)))

        # 预填登录信息
        for key, attr in [('company', 'entry_company'), ('username', 'entry_username'),
                          ('password', 'entry_password')]:
            if saved_config.get(key):
                getattr(self, attr).insert(0, saved_config[key])

        card1.pack(fill='x', pady=(0, 12))

        # ================================================================
        # Card 2: 店铺任务设置
        # ================================================================
        card2, c2 = self._make_card(main, "店铺任务设置")

        # ---- 模式切换 ----
        mr = tk.Frame(c2, bg='white')
        mr.pack(fill='x', pady=(0, 12))
        self._label(mr, "店铺数量", width=self._LABEL_W, anchor='w').pack(side='left')
        mode_inner = tk.Frame(mr, bg='white')
        mode_inner.pack(side='left', padx=(10, 0))
        self.mode_var = tk.StringVar(value='single')
        tk.Radiobutton(mode_inner, text="单店铺", variable=self.mode_var, value='single',
                       font=self._FONT, bg='white', fg='#1F2937',
                       activebackground='white', activeforeground='#2563EB',
                       selectcolor='white', cursor='hand2',
                       command=self._on_mode_change).pack(side='left')
        tk.Radiobutton(mode_inner, text="双店铺", variable=self.mode_var, value='dual',
                       font=self._FONT, bg='white', fg='#1F2937',
                       activebackground='white', activeforeground='#2563EB',
                       selectcolor='white', cursor='hand2',
                       command=self._on_mode_change).pack(side='left', padx=(20, 0))

        # ---- 店铺1 名称 ----
        rn1 = tk.Frame(c2, bg='white')
        rn1.pack(fill='x', pady=(0, 12))
        self._label(rn1, "店铺名称", width=self._LABEL_W, anchor='w').pack(side='left')
        self.entry_store1 = self._entry(rn1)
        self.entry_store1.pack(side='left', fill='x', expand=True, padx=(10, 0))
        if saved_config.get('store_name'):
            self.entry_store1.insert(0, saved_config['store_name'])

        # ---- 店铺1 设置 ----
        self._store_section_header(c2, "店铺 1")
        self._store_fields(c2, '1',
                           saved_config.get('asins', ''),
                           saved_config.get('pdf_path', ''),
                           saved_config.get('marketplace', ''),
                           saved_config.get('followup_text', ''))

        # 店铺1 日期范围
        self._make_date_row(c2, '1',
                            saved_config.get('start_date', datetime.now().strftime('%Y-%m-01')),
                            saved_config.get('end_date', datetime.now().strftime('%Y-%m-%d')))

        # ---- 店铺2 容器（双店铺模式时才显示）----
        self._store2_container = tk.Frame(c2, bg='white')
        ttk.Separator(self._store2_container, orient='horizontal').pack(fill='x', pady=(8, 10))

        # 店铺2 名称
        rn2 = tk.Frame(self._store2_container, bg='white')
        rn2.pack(fill='x', pady=(0, 10))
        self._label(rn2, "店铺名称", width=self._LABEL_W, anchor='w').pack(side='left')
        self.entry_store2 = self._entry(rn2)
        self.entry_store2.pack(side='left', fill='x', expand=True, padx=(10, 0))
        if saved_config.get('store_name2'):
            self.entry_store2.insert(0, saved_config['store_name2'])

        self._store_section_header(self._store2_container, "店铺 2")
        self._store_fields(self._store2_container, '2',
                           saved_config.get('asins2', ''),
                           saved_config.get('pdf_path2', ''),
                           saved_config.get('marketplace2', ''),
                           saved_config.get('followup_text2', ''))

        # 店铺2 日期范围（留空则继承店铺1）
        self._make_date_row(self._store2_container, '2',
                            saved_config.get('start_date2', ''),
                            saved_config.get('end_date2', ''))

        # 占位行用于 store2_container 的 before= 定位
        self._date_placeholder = tk.Frame(c2, bg='white')
        self._date_placeholder.pack(fill='x', pady=(0, 0))

        card2.pack(fill='x', pady=(0, 12))

        # ================================================================
        # Card 3: 回访消息模板
        # ================================================================
        card3, c3 = self._make_card(main, "回访消息模板")

        # 店铺1 回访信息（始终显示）
        fw1 = tk.Frame(c3, bg='white')
        fw1.pack(fill='x', pady=(0, 8))
        tk.Label(fw1, text="店铺1", font=self._FONT_BOLD,
                 bg='white', fg='#2563EB', width=6, anchor='w').pack(side='left')
        self.text_followup1 = tk.Text(fw1, font=self._FONT, relief='flat', borderwidth=1,
                                       highlightthickness=1, highlightbackground='#E5E7EB',
                                       height=3, wrap='word', undo=True)
        self.text_followup1.pack(side='left', fill='x', expand=True, padx=(6, 0))
        if saved_config.get('followup_text'):
            self.text_followup1.insert('1.0', saved_config['followup_text'])

        # 店铺2 回访信息（双店铺时才显示）
        self._fw2_container = tk.Frame(c3, bg='white')
        tk.Label(self._fw2_container, text="店铺2", font=self._FONT_BOLD,
                 bg='white', fg='#2563EB', width=6, anchor='w').pack(side='left')
        self.text_followup2 = tk.Text(self._fw2_container, font=self._FONT, relief='flat',
                                       borderwidth=1, highlightthickness=1,
                                       highlightbackground='#E5E7EB',
                                       height=3, wrap='word', undo=True)
        self.text_followup2.pack(side='left', fill='x', expand=True, padx=(6, 0))
        if saved_config.get('followup_text2'):
            self.text_followup2.insert('1.0', saved_config['followup_text2'])

        card3.pack(fill='x', pady=(0, 12))

        # 初始化模式显示（Card 2 和 Card 3 都构建完成后）
        self._on_mode_change()

        # ================================================================
        # 底部操作栏（固定在窗口底部，不随卡片滚动）
        # ================================================================
        self._bottom_frame = tk.Frame(self.root, bg='#F7F8FA')
        self._bottom_frame.pack(side='bottom', fill='x', padx=16, pady=(4, 10))

        self.dry_run_var = tk.BooleanVar(value=saved_config.get('dry_run', True))
        self._dry_run_cb = tk.Checkbutton(self._bottom_frame,
            text="干跑模式（邮件正常发送，回访消息发送前停止）",
            variable=self.dry_run_var, font=self._FONT,
            bg='#F7F8FA', fg='#6B7280',
            activebackground='#F7F8FA', activeforeground='#6B7280',
            selectcolor='#F7F8FA', cursor='hand2')
        self._dry_run_cb.pack(side='left')

        # ---- 输入模式按钮 ----
        self.btn_cancel = tk.Button(self._bottom_frame, text="取消", font=self._FONT,
                  bg='#E5E7EB', fg='#374151', relief='flat',
                  padx=22, pady=4, command=self.root.destroy,
                  activebackground='#D1D5DB', activeforeground='#374151',
                  cursor='hand2')
        self.btn_cancel.pack(side='right', padx=(12, 0))

        self.btn_start = tk.Button(self._bottom_frame, text="开始执行", font=self._FONT_BOLD,
                  bg='#2563EB', fg='white', relief='flat',
                  padx=28, pady=6, command=self._on_start,
                  activebackground='#1D4ED8', activeforeground='white',
                  cursor='hand2')
        self.btn_start.pack(side='right')

        # ---- 执行模式按钮（初始隐藏）----
        self.btn_pause = tk.Button(self._bottom_frame, text="暂停", font=self._FONT_BOLD,
                  bg='#2563EB', fg='white', relief='flat',
                  padx=24, pady=5, command=self._on_pause,
                  activebackground='#1D4ED8', activeforeground='white',
                  cursor='hand2')

        self.btn_stop_btn = tk.Button(self._bottom_frame, text="终止", font=self._FONT,
                  bg='#E5E7EB', fg='#374151', relief='flat',
                  padx=22, pady=4, command=self._on_stop,
                  activebackground='#D1D5DB', activeforeground='#374151',
                  cursor='hand2')

        self.btn_return = tk.Button(self._bottom_frame, text="返回启动界面", font=self._FONT,
                  bg='#F3F4F6', fg='#374151', relief='flat',
                  padx=22, pady=4, command=self._on_return,
                  activebackground='#D1D5DB', activeforeground='#374151',
                  cursor='hand2')

    # ------------------------------------------------------------------
    # 店铺行构建辅助
    # ------------------------------------------------------------------
    def _store_section_header(self, parent, text):
        """店铺小节标题条。"""
        bar = tk.Frame(parent, bg='#F9FAFB')
        bar.pack(fill='x', pady=(2, 6))
        tk.Label(bar, text=text, font=self._FONT_BOLD,
                 bg='#F9FAFB', fg='#2563EB').pack(side='left', padx=2, pady=2)

    def _make_date_row(self, parent, idx, default_start, default_end):
        """构建日期范围输入行，挂到 self.entry_start_date{idx} / self.entry_end_date{idx}。"""
        row = tk.Frame(parent, bg='white')
        row.pack(fill='x', pady=(10, 0))
        self._label(row, "订单日期范围", width=self._LABEL_W, anchor='w').pack(side='left')
        inner = tk.Frame(row, bg='white')
        inner.pack(side='left', padx=(10, 0))
        tk.Label(inner, text="从", font=self._FONT, bg='white', fg='#9CA3AF').pack(side='left')
        entry_s = self._entry(inner, width=12)
        entry_s.pack(side='left', padx=(4, 12))
        entry_s.insert(0, default_start)
        tk.Label(inner, text="到", font=self._FONT, bg='white', fg='#9CA3AF').pack(side='left')
        entry_e = self._entry(inner, width=12)
        entry_e.pack(side='left', padx=(4, 0))
        entry_e.insert(0, default_end)
        setattr(self, f'entry_start_date{idx}', entry_s)
        setattr(self, f'entry_end_date{idx}', entry_e)

    def _on_mode_change(self):
        """单/双店铺模式切换：显示/隐藏店铺2设置区域。"""
        is_dual = self.mode_var.get() == 'dual'
        if is_dual:
            self._store2_container.pack(fill='x', before=self._date_placeholder)
            self._fw2_container.pack(fill='x')
        else:
            self._store2_container.pack_forget()
            self._fw2_container.pack_forget()

    def _store_fields(self, parent, idx, asin_default, pdf_default, mkt_default, fw_default):
        """构建单店铺输入行：目标站点 / ASIN / PDF。"""
        # 第1行：目标站点
        r1 = tk.Frame(parent, bg='white')
        r1.pack(fill='x', pady=(0, 6))
        self._label(r1, "目标站点", width=self._LABEL_W, anchor='w').pack(side='left')
        mkt_var = tk.StringVar()
        combo = ttk.Combobox(r1, textvariable=mkt_var, values=MARKETPLACE_OPTIONS,
                             state='readonly', width=14, font=self._FONT)
        combo.pack(side='left', padx=(10, 0))
        setattr(self, f'marketplace_var{idx}', mkt_var)
        setattr(self, f'combo_marketplace{idx}', combo)
        if mkt_default and mkt_default in MARKETPLACE_OPTIONS:
            combo.set(mkt_default)

        # 第2行：ASIN
        r2 = tk.Frame(parent, bg='white')
        r2.pack(fill='x', pady=(0, 6))
        self._label(r2, "ASIN", width=self._LABEL_W, anchor='w').pack(side='left')
        entry_asin = self._entry(r2)
        entry_asin.pack(side='left', fill='x', expand=True, padx=(10, 0))
        setattr(self, f'entry_asins{idx}', entry_asin)
        if asin_default:
            entry_asin.insert(0, asin_default)

        # 第3行：说明书PDF
        r3 = tk.Frame(parent, bg='white')
        r3.pack(fill='x', pady=(0, 4))
        self._label(r3, "说明书PDF", width=self._LABEL_W, anchor='w').pack(side='left')
        entry_pdf = self._entry(r3)
        entry_pdf.pack(side='left', fill='x', expand=True, padx=(10, 0))
        setattr(self, f'entry_pdf{idx}', entry_pdf)
        if pdf_default and os.path.isfile(pdf_default):
            entry_pdf.insert(0, pdf_default)
        select_fn = self._select_pdf1 if idx == '1' else self._select_pdf2
        self._btn_secondary(r3, "选择文件", select_fn).pack(side='left', padx=(8, 0))

    def _select_superbrowser(self):
        """打开文件选择器选紫鸟 starter.exe"""
        path = filedialog.askopenfilename(
            title="选择紫鸟浏览器程序 (starter.exe)",
            filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")]
        )
        if path:
            self.entry_superbrowser.delete(0, tk.END)
            self.entry_superbrowser.insert(0, path)

    def _select_pdf1(self):
        """选择店铺1说明书PDF"""
        path = filedialog.askopenfilename(
            title="选择店铺1说明书 PDF 文件",
            filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")]
        )
        if path:
            self.entry_pdf1.delete(0, tk.END)
            self.entry_pdf1.insert(0, path)

    def _select_pdf2(self):
        """选择店铺2说明书PDF"""
        path = filedialog.askopenfilename(
            title="选择店铺2说明书 PDF 文件",
            filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")]
        )
        if path:
            self.entry_pdf2.delete(0, tk.END)
            self.entry_pdf2.insert(0, path)

    def _on_start(self):
        """用户点击'开始执行'：校验输入 → 封装配置 → 切换到执行模式"""
        # 读取公共字段
        company = self.entry_company.get().strip()
        username = self.entry_username.get().strip()
        password = self.entry_password.get().strip()
        store1 = self.entry_store1.get().strip()
        store2 = self.entry_store2.get().strip()
        superbrowser_raw = self.entry_superbrowser.get().strip()

        # 读取店铺1字段
        asins1_raw = self.entry_asins1.get().strip()
        pdf1 = self.entry_pdf1.get().strip()
        followup1 = self.text_followup1.get("1.0", tk.END).strip()
        market1 = self.marketplace_var1.get()
        start1 = self.entry_start_date1.get().strip()
        end1 = self.entry_end_date1.get().strip()

        # 读取店铺2字段
        asins2_raw = self.entry_asins2.get().strip()
        pdf2 = self.entry_pdf2.get().strip()
        followup2 = self.text_followup2.get("1.0", tk.END).strip()
        market2 = self.marketplace_var2.get()
        start2 = self.entry_start_date2.get().strip()
        end2 = self.entry_end_date2.get().strip()

        # ---- 校验 ----
        errors = []

        if superbrowser_raw and not os.path.isfile(superbrowser_raw):
            errors.append(f"紫鸟浏览器路径无效: {superbrowser_raw}")
        if not company:
            errors.append("紫鸟公司名不能为空")
        if not username:
            errors.append("紫鸟用户名不能为空")
        if not password:
            errors.append("紫鸟密码不能为空")
        if not store1:
            errors.append("店铺1名称不能为空")

        is_dual = self.mode_var.get() == 'dual'
        if is_dual and not store2:
            errors.append("双店铺模式下，店铺2名称不能为空")

        if not asins1_raw:
            errors.append("店铺1的ASIN不能为空")
        if not pdf1:
            errors.append("请选择店铺1的说明书PDF文件")
        elif not os.path.isfile(pdf1):
            errors.append(f"店铺1 PDF文件不存在: {pdf1}")

        for label, val in [("起始日期", start1), ("结束日期", end1)]:
            if not val:
                errors.append(f"店铺1{label}不能为空")
            elif not _DATE_PATTERN.match(val):
                errors.append(f"店铺1{label}格式错误，请使用 YYYY-MM-DD 格式")

        if _DATE_PATTERN.match(start1) and _DATE_PATTERN.match(end1) and end1 < start1:
            errors.append(f"店铺1结束日期（{end1}）不能早于起始日期（{start1}）")

        if is_dual:
            if not start2 and not end2:
                start2, end2 = start1, end1
                print(f"[INFO] 店铺2日期范围未填，继承店铺1: {start1} ~ {end1}")
            else:
                if not start2:
                    start2 = start1
                elif not _DATE_PATTERN.match(start2):
                    errors.append("店铺2起始日期格式错误，请使用 YYYY-MM-DD 格式")
                if not end2:
                    end2 = end1
                elif not _DATE_PATTERN.match(end2):
                    errors.append("店铺2结束日期格式错误，请使用 YYYY-MM-DD 格式")

            if _DATE_PATTERN.match(start2) and _DATE_PATTERN.match(end2) and end2 < start2:
                errors.append(f"店铺2结束日期（{end2}）不能早于起始日期（{start2}）")

            if not asins2_raw:
                errors.append("店铺2的ASIN不能为空（已填写2个店铺名称）")

        if errors:
            messagebox.showerror("输入校验失败", "\n".join(errors))
            return

        # ---- 双店铺自动继承 ----
        if is_dual:
            if not market2:
                market2 = market1
                print(f"[INFO] 店铺2目标站点未填，继承店铺1: {market1}")
            if not pdf2:
                pdf2 = pdf1
                print(f"[INFO] 店铺2说明书PDF未填，继承店铺1: {os.path.basename(pdf1)}")
            elif not os.path.isfile(pdf2):
                errors.append(f"店铺2 PDF文件不存在: {pdf2}")
                messagebox.showerror("输入校验失败", "\n".join(errors))
                return
            if not followup2:
                followup2 = followup1
                print(f"[INFO] 店铺2回访信息未填，继承店铺1")

        # ---- API 端口 ----
        try:
            socket_port = int(self.entry_port.get().strip())
        except ValueError:
            socket_port = DEFAULT_SOCKET_PORT

        # ---- 保存配置 ----
        config = load_config()
        if superbrowser_raw and os.path.isfile(superbrowser_raw):
            old_path = config.get("superbrowser_path", "")
            config["superbrowser_path"] = superbrowser_raw
            if old_path and old_path != superbrowser_raw:
                print(f"[INFO] 紫鸟路径已更新: {old_path} → {superbrowser_raw}")
        config["company"] = company
        config["username"] = username
        config["password"] = password
        config["store_name"] = store1
        config["asins"] = asins1_raw
        config["pdf_path"] = pdf1 if os.path.isfile(pdf1) else ""
        config["start_date"] = start1
        config["end_date"] = end1
        config["followup_text"] = followup1
        config["dry_run"] = self.dry_run_var.get()
        config["socket_port"] = socket_port
        config["marketplace"] = market1
        if is_dual:
            config["store_name2"] = store2
            config["asins2"] = asins2_raw
            config["pdf_path2"] = pdf2 if os.path.isfile(pdf2) else ""
            config["start_date2"] = start2
            config["end_date2"] = end2
            config["followup_text2"] = followup2
            config["marketplace2"] = market2
        save_config(config)

        # ---- 构建 TaskConfig 列表 ----
        asins1 = [a.strip() for a in asins1_raw.split(",") if a.strip()]
        configs: list[TaskConfig] = []

        configs.append(TaskConfig(
            company=company, username=username, password=password,
            store_name=store1, asins=asins1, pdf_path=pdf1,
            start_date=start1, end_date=end1,
            follow_up_message=followup1,
            follow_up_messages=parse_follow_up_messages(followup1),
            socket_port=socket_port, dry_run=self.dry_run_var.get(),
            marketplace=market1,
        ))

        if is_dual:
            asins2 = [a.strip() for a in asins2_raw.split(",") if a.strip()]
            configs.append(TaskConfig(
                company=company, username=username, password=password,
                store_name=store2, asins=asins2, pdf_path=pdf2,
                start_date=start2, end_date=end2,
                follow_up_message=followup2,
                follow_up_messages=parse_follow_up_messages(followup2),
                socket_port=socket_port, dry_run=self.dry_run_var.get(),
                marketplace=market2,
            ))

        if market1:
            print(f"[INFO] 店铺1 ({store1}) 目标站点: {market1}")
        if is_dual and market2:
            print(f"[INFO] 店铺2 ({store2}) 目标站点: {market2}")

        # ---- 切换到执行模式 ----
        mode_str = "干跑模式（邮件正常发送，回访前停止）" if configs[0].dry_run else "正式运行（全部发送）"
        print(f"[INFO] 运行模式: {mode_str}")
        if is_dual:
            print(f"[INFO] 双店铺并发模式: {configs[0].store_name} + {configs[1].store_name}")

        # 创建共享事件
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._return_event = threading.Event()

        # 创建 StatusHolder（每个店铺一个）
        self._status_holders = [StatusHolder(store_name=configs[0].store_name)]
        if is_dual:
            self._status_holders.append(StatusHolder(store_name=configs[1].store_name))

        # 切换到执行模式 UI
        self._transition_to_exec_mode(is_dual)

        # 设置 tk root 供线程安全弹窗使用
        set_tk_root(self.root)

        # 启动 SuperBrowser（一次）
        sb_path = get_superbrowser_path()
        print(f"[INFO] 启动紫鸟浏览器 (端口: {socket_port})...")
        launch_superbrowser(path=sb_path, socket_port=socket_port)

        # 启动工作线程
        test_mode = False

        def _run_store(cfg, sh):
            try:
                run_task(cfg, test_mode=test_mode,
                         stop_event=self._stop_event, pause_event=self._pause_event,
                         status_holder=sh, skip_launch=True)
            except Exception as e:
                print(f"[ERROR] 店铺 {cfg.store_name} 执行异常: {e}")
                try:
                    sh.status.state = RunState.ERROR
                    sh.status.message = str(e)[:80]
                except Exception:
                    pass

        t1 = threading.Thread(target=_run_store,
                              args=(configs[0], self._status_holders[0]), daemon=True)
        t1.start()
        self._threads = [t1]

        if is_dual:
            time.sleep(1.5)  # 错开启动，避免双线程同时调 Ziniao API
            t2 = threading.Thread(target=_run_store,
                                  args=(configs[1], self._status_holders[1]), daemon=True)
            t2.start()
            self._threads.append(t2)

        # 开始轮询状态
        self._poll_status()

    # ------------------------------------------------------------------
    # 执行模式 UI 切换
    # ------------------------------------------------------------------
    def _transition_to_exec_mode(self, is_dual: bool):
        """隐藏输入卡片，显示执行 UI（状态栏 + 日志区 + 执行按钮）。"""
        self._exec_mode = True

        # 1. 隐藏输入区域
        self._input_container.pack_forget()

        # 2. 创建执行框架
        self._exec_frame = tk.Frame(self.root, bg='#F7F8FA')
        self._exec_frame.pack(fill='both', expand=True, padx=10, pady=(8, 0))

        # 3. 状态显示区（每店铺一行）
        status_container = tk.Frame(self._exec_frame, bg='#F7F8FA')
        status_container.pack(fill='x', pady=(0, 4))

        self._status_labels = []
        for i, sh in enumerate(self._status_holders):
            store_label = sh.store_name or f"店铺{i + 1}"
            row_frame = tk.Frame(status_container, bg='white', highlightthickness=1,
                                 highlightbackground='#E5E7EB')
            row_frame.pack(fill='x', pady=(0, 4) if i < len(self._status_holders) - 1 else (0, 0))

            # 状态圆点 + 文本
            state_lbl = tk.Label(row_frame, text="● 等待开始",
                                 font=("Microsoft YaHei", 10, "bold"),
                                 bg='white', fg='black')
            state_lbl.pack(side='left', padx=(10, 5))

            # 店铺名
            tk.Label(row_frame, text=store_label, font=("Microsoft YaHei", 9, "bold"),
                     bg='white', fg='#1F2937').pack(side='left', padx=(0, 15))

            # 进度
            progress_lbl = tk.Label(row_frame, text="", font=("Microsoft YaHei", 9),
                                    bg='white', fg='#374151')
            progress_lbl.pack(side='left', padx=(0, 15))

            # 统计
            stats_lbl = tk.Label(row_frame, text="成功: 0 | 失败: 0",
                                 font=("Microsoft YaHei", 9), bg='white', fg='#374151')
            stats_lbl.pack(side='right', padx=(0, 10))

            self._status_labels.append({
                'state': state_lbl, 'progress': progress_lbl, 'stats': stats_lbl,
            })

        # 4. 日志显示区（深色终端风格，占据大部分空间）
        log_frame = tk.Frame(self._exec_frame, bg='white', highlightthickness=1,
                             highlightbackground='#E5E7EB')
        log_frame.pack(fill='both', expand=True, pady=(4, 0))

        self._log_text = tk.Text(log_frame, font=("Consolas", 9), wrap='word',
                                 bg='#1E1E1E', fg='#D4D4D4', insertbackground='white',
                                 relief='flat', borderwidth=0, state='disabled')
        log_scrollbar = ttk.Scrollbar(log_frame, orient='vertical',
                                      command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=log_scrollbar.set)
        log_scrollbar.pack(side='right', fill='y')
        self._log_text.pack(side='left', fill='both', expand=True)

        # 绑定日志组件到 _GuiLogger
        _logger.attach_widget(self._log_text)

        # 5. 切换按钮
        self._switch_buttons_to_exec_mode()

    def _switch_buttons_to_exec_mode(self):
        """按钮切换：隐藏 [开始执行] [取消] [干跑]，显示 [暂停] [终止] [返回(disabled)]。"""
        self.btn_start.pack_forget()
        self.btn_cancel.pack_forget()
        self._dry_run_cb.pack_forget()
        self.btn_pause.pack(side='left', padx=(0, 10))
        self.btn_stop_btn.pack(side='left')
        self.btn_return.pack(side='left', padx=(10, 0))
        self.btn_return.configure(state='disabled')

    def _switch_buttons_to_done_mode(self):
        """按钮切换：暂停→关闭，终止 disabled，返回 enabled。"""
        self.btn_pause.configure(text="关闭", command=self._safe_close, state='normal')
        self.btn_stop_btn.configure(state='disabled')
        self.btn_return.configure(state='normal')

    def _switch_buttons_to_input_mode(self):
        """按钮切换：恢复输入模式按钮布局。"""
        self.btn_pause.pack_forget()
        self.btn_stop_btn.pack_forget()
        self.btn_return.pack_forget()
        self.btn_pause.configure(text="暂停", command=self._on_pause)  # 重置
        self._dry_run_cb.pack(side='left')
        self.btn_cancel.pack(side='right', padx=(12, 0))
        self.btn_start.pack(side='right')

    # ------------------------------------------------------------------
    # 状态轮询 + 操作按钮
    # ------------------------------------------------------------------
    def _poll_status(self):
        """每 300ms 轮询 StatusHolder，刷新执行 UI。"""
        if not self._exec_mode:
            return

        done_states = (RunState.FINISHED, RunState.STOPPED, RunState.ERROR)
        all_done = True

        for i, sh in enumerate(self._status_holders):
            s = sh.status
            labels = self._status_labels[i] if i < len(self._status_labels) else None
            if labels is None:
                continue

            if s.state not in done_states:
                all_done = False

            # 状态颜色
            state_colors = {
                RunState.ERROR: "red", RunState.STOPPED: "orange",
                RunState.PAUSED: "orange", RunState.FINISHED: "green",
            }
            color = state_colors.get(s.state, "#2563EB")  # 蓝色=运行中
            labels['state'].config(text=f"● {s.state.value}", foreground=color)

            # 进度
            progress_parts = []
            if s.asin_total > 0:
                progress_parts.append(f"ASIN: {s.asin_index}/{s.asin_total}")
            if s.order_total > 0:
                progress_parts.append(f"订单: {s.order_index}/{s.order_total}")
            labels['progress'].config(
                text=" | ".join(progress_parts) if progress_parts else s.message or "")

            # 统计
            labels['stats'].config(text=f"成功: {s.success_count} | 失败: {s.fail_count}")

        # 按钮状态管理
        if all_done:
            self._switch_buttons_to_done_mode()
        elif self._pause_event and self._pause_event.is_set():
            self.btn_pause.configure(text="继续", state='normal')
        else:
            self.btn_pause.configure(text="暂停", state='normal')

        self._polling_id = self.root.after(300, self._poll_status)

    def _on_pause(self):
        """暂停 / 继续切换。"""
        if not self._pause_event:
            return
        if self._pause_event.is_set():
            self._pause_event.clear()
            print("[UI] 用户点击'继续'")
        else:
            self._pause_event.set()
            for sh in self._status_holders:
                sh.status.state = RunState.PAUSED
            print("[UI] 用户点击'暂停'")

    def _on_stop(self):
        """终止当前任务。"""
        if messagebox.askyesno("确认终止", "确定要终止当前任务吗？\n已处理的订单不会被撤销。"):
            if self._stop_event:
                self._stop_event.set()
            if self._pause_event:
                self._pause_event.clear()
            for sh in self._status_holders:
                sh.status.state = RunState.STOPPED
                sh.status.message = "任务已终止"
            print("[UI] 用户点击'终止'")

    def _on_return(self):
        """返回参数输入界面。"""
        done_states = (RunState.FINISHED, RunState.STOPPED, RunState.ERROR)
        states_done = all(
            sh.status.state in done_states for sh in self._status_holders)
        if not states_done:
            # 仍在运行中——先终止
            if self._stop_event:
                self._stop_event.set()
            if self._pause_event:
                self._pause_event.clear()
            for sh in self._status_holders:
                sh.status.state = RunState.STOPPED
                sh.status.message = "正在返回启动界面..."
        self._return_event.set()
        self._reset_to_input_mode()

    def _reset_to_input_mode(self):
        """从执行模式恢复到输入模式。

        关键：必须先确保工作线程完全终止——否则上一轮的"幽灵线程"
        仍会继续发送并记录订单，导致下一轮误跳过未执行的订单。
        """
        # 1. 停止轮询
        if self._polling_id:
            self.root.after_cancel(self._polling_id)
            self._polling_id = None
        self._exec_mode = False

        # 2. 解绑日志组件
        _logger.detach_widget()

        # 3. 等待工作线程结束
        for t in self._threads:
            t.join(timeout=10)

        alive = [t for t in self._threads if t.is_alive()]
        if alive:
            # 线程仍存活（卡在长超时操作中）→ 显示等待提示，禁止开始新一轮
            print(f"[WARN] 仍有 {len(alive)} 个后台线程未停止，"
                  f"等待其完全退出后再返回启动界面...")
            for labels in self._status_labels:
                if labels:
                    try:
                        labels['state'].config(
                            text="● 正在停止后台任务...", foreground="orange")
                    except tk.TclError:
                        pass
            # 禁用所有按钮，防止用户提前开始新一轮
            for b in (self.btn_pause, self.btn_stop_btn, self.btn_return):
                if b:
                    try:
                        b.configure(state='disabled')
                    except tk.TclError:
                        pass
            self.root.after(500, self._finish_reset_after_threads_dead)
            return

        self._complete_reset_to_input()

    def _finish_reset_after_threads_dead(self):
        """轮询等待工作线程完全退出后完成 UI 复位。"""
        if any(t.is_alive() for t in self._threads):
            self.root.after(500, self._finish_reset_after_threads_dead)
            return
        self._complete_reset_to_input()

    def _complete_reset_to_input(self):
        """执行实际的 UI 复位（输入区域恢复、按钮切换、状态清理）。"""
        self._threads = []
        self._status_holders = []
        self._status_labels = []

        # 清空日志区（为下一轮准备）
        if self._log_text:
            try:
                self._log_text.configure(state='normal')
                self._log_text.delete('1.0', tk.END)
                self._log_text.configure(state='disabled')
            except tk.TclError:
                pass

        # 销毁执行框架
        if self._exec_frame:
            self._exec_frame.destroy()
            self._exec_frame = None
            self._log_text = None

        # 重置全局事件
        global _global_stop, _global_pause
        _global_stop = None
        _global_pause = None
        self._stop_event = None
        self._pause_event = None
        self._return_event = threading.Event()

        # 显示输入区域
        self._input_container.pack(fill='both', expand=True)

        # 恢复按钮
        self._switch_buttons_to_input_mode()

        # 重置结果
        self.results = []

        print(f"{'=' * 60}")
        print("  返回启动界面，准备下一轮查询...\n")

    def _on_window_close(self):
        """WM_DELETE_WINDOW：点 X 关闭窗口。"""
        if self._exec_mode:
            done_states = (RunState.FINISHED, RunState.STOPPED, RunState.ERROR)
            states_done = all(
                sh.status.state in done_states for sh in self._status_holders)
            if not states_done:
                # 正在运行——弹出确认
                if messagebox.askyesno("确认退出", "任务正在执行中，确定要终止并退出吗？"):
                    self._on_stop()
                    self._safe_close()
                return
        self._safe_close()

    def _safe_close(self):
        """安全关闭应用窗口。"""
        if self._polling_id:
            self.root.after_cancel(self._polling_id)
        _logger.close()
        self.root.destroy()

    def show(self):
        """显示窗口并进入主循环。窗口关闭后返回。"""
        self.root.mainloop()



# ============================================================================
# 紫鸟 HTTP API 客户端
# （已迁移到 ziniao_browser.py — 此处通过 import 引用 ZigniaoAPI）
# ============================================================================


# ============================================================================
# 紫鸟启动 + 店铺打开 + CDP 连接
# （核心逻辑已迁移到 ziniao_browser.py — 此处为项目适配层）
# ============================================================================

# launch_superbrowser、connect_to_store_cdp 已从 ziniao_browser 导入，直接可用


def show_manual_step(message: str):
    """弹窗引导用户手动完成操作（线程安全）。"""
    result = {"confirmed": False}

    def _dialog(parent):
        dlg = tk.Toplevel(parent) if parent is not None else tk.Tk()
        dlg.title("操作提示")
        # 计算居中位置
        dlg.update_idletasks()
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"420x200+{(sw-420)//2}+{(sh-200)//2}")
        dlg.attributes("-topmost", True)
        dlg.transient(parent)

        def _on_confirm():
            result["confirmed"] = True
            dlg.destroy()

        ttk.Label(dlg, text=message, justify="center", padding=20).pack()
        ttk.Button(dlg, text="已完成，继续执行", command=_on_confirm).pack(pady=10)

        dlg.focus_force()
        dlg.grab_set()
        # 阻塞等待对话框关闭
        dlg.wait_window()
        return result["confirmed"]

    return _run_on_tk_thread(_dialog)


def open_store_via_api(config, stop_event=None, skip_launch: bool = False) -> int:
    """
    通过紫鸟 HTTP API 启动店铺并返回 CDP 调试端口。

    委托给 ziniao_browser.ZiniaoBrowser.open_store()，
    并桥接本项目的 tkinter 弹窗（手动启动）与暂停/终止事件。

    skip_launch=True 时跳过 SuperBrowser 进程启动（双店铺并发时主线程已启动）。
    """
    if stop_event and stop_event.is_set():
        raise RuntimeError("用户终止任务")

    def _manual_launch():
        show_manual_step(
            f"紫鸟未自动启动。\\n\\n请手动完成：\\n"
            f"1. 打开紫鸟客户端\\n"
            f"2. 确认已登录（公司: {config.company}）\\n\\n完成后点击下方按钮继续"
        )

    def _check_stop():
        if stop_event and stop_event.is_set():
            raise RuntimeError("用户终止任务")
        _check_stop_global()

    def _wait_pause():
        _wait_if_paused_global()

    zb = ZiniaoBrowser(
        company=config.company,
        username=config.username,
        password=config.password,
        socket_port=config.socket_port,
        starter_path=get_superbrowser_path(),
    )

    # 启动 SuperBrowser（双店铺模式由主线程统一启动，此处跳过）
    if skip_launch:
        print(f"[INFO] SuperBrowser 已运行，跳过进程启动 (店铺: {config.store_name})")
    else:
        _check_stop()
        launched = zb.launch()
        if not launched:
            _manual_launch()

    _check_stop()

    # 使用底层 API 完成店铺打开（保持与原有日志风格一致）
    api = zb.api
    api.update_core(check_stop=_check_stop, wait_if_paused=_wait_pause)

    _check_stop()
    api.apply_auth()

    _check_stop()
    store = api.find_store(config.store_name)
    if store is None:
        browsers = api.get_browser_list()
        names = [b.get("browserName", "?") for b in browsers[:20]]
        raise RuntimeError(f"未找到店铺 '{config.store_name}'。可用: {', '.join(names)}")

    browser_oauth = store.get("browserOauth", "")
    store_name = store.get("browserName", config.store_name)
    print(f"[OK] 匹配店铺: {store_name}")

    _check_stop()
    result = api.start_browser(browser_oauth, store_name)
    debugging_port = result.get("debuggingPort")
    if not debugging_port:
        raise RuntimeError("startBrowser 未返回 debuggingPort")

    print(f"[OK] CDP 调试端口: {debugging_port}")
    return int(debugging_port)


# connect_to_store_cdp 已从 ziniao_browser 导入，不再需要本地定义


# ============================================================================
# 店铺验证
# （核心逻辑已迁移到 ziniao_browser.validate_store_name — 此处为项目适配层）
# ============================================================================

def validate_store_name_with_dialog(page: Page, expected_name: str) -> bool:
    """
    登录后验证店铺名称，不匹配时弹窗询问用户是否继续。

    委托给 ziniao_browser.validate_store_name() 做提取+对比，
    本函数仅处理 tkinter 弹窗交互。
    """
    result = validate_store_name(page, expected_name)
    if result:
        return True

    # 弹窗警告（线程安全）
    def _dialog(parent):
        return messagebox.askyesno(
            "店铺名称不匹配",
            f"警告：检测到的店铺名称与输入不一致！\n\n"
            f"输入: {expected_name}\n"
            f"是否继续执行？（选择'否'将终止任务）",
            parent=parent,
        )

    return _run_on_tk_thread(_dialog)


# ============================================================================
# 亚马逊登录处理
# ============================================================================

def _ensure_logged_in(page: Page) -> bool:
    """
    防御性登录检查 —— 在页面切换/点击事件后调用，处理亚马逊可能触发的登录验证。

    V2 quick_login 内置预检（URL 白名单 + 表单检测），当页面无需登录时几乎零开销。
    适合在以下场景调用：
      - 导航到新页面后（page.goto 可能被重定向到登录页）
      - 点击买家名称后（新标签页可能要求重新验证）
      - 从消息页返回订单页后（跨页面跳转可能触发站点切换验证）

    返回 True 表示页面正常（在卖家后台），False 表示登录恢复失败。
    """
    try:
        url = page.url
        # 快捷路径：已在卖家后台且不在登录流程中
        if "sellercentral" in url and "signin" not in url.lower():
            return True

        # 需要登录处理
        print(f"  [防御] 检测到页面可能需登录验证: {url[:100]}")
        quick_login(page)

        # 检查恢复结果
        url_after = page.url
        if "sellercentral" in url_after and "signin" not in url_after.lower():
            print(f"  [防御] 登录验证已通过")
            return True
        return False
    except Exception as e:
        print(f"  [防御] 登录检查异常: {e}")
        return "sellercentral" in page.url


def handle_login(page: Page, timeout: int = 120) -> bool:
    """
    处理亚马逊卖家后台登录流程（使用 V2 增强版 quick_login）。

    V2 预检逻辑（比 V1 更智能）：
    1. 已在 sellercentral.* → 跳过（无需重复登录）
    2. 已在 account-switcher / choose-account → 跳过
    3. 不在登录页且无登录表单 → 跳过
    4. 确实需要登录 → 执行标准 LoginHandler 流程
    5. 新增：自动处理 Switch accounts（切换账号）中间页
    6. 新增：OTP/MFA 验证码自动填入 + 确认

    返回：是否成功登录（已进入卖家后台）。
    """
    print("[STEP] 检查登录状态（V2 增强预检）...")

    # 先检查是否已在卖家后台（快捷路径）
    if "sellercentral" in page.url and "signin" not in page.url.lower():
        print("[OK] 已在卖家后台，无需登录")
        return True

    # 使用 V2 quick_login：内置 URL 白名单 + 表单检测 + Switch accounts + OTP
    try:
        logged_in = quick_login(page)
        if logged_in:
            print("[OK] V2 quick_login 返回成功")
            # 二次确认：URL 确实在卖家后台
            if "sellercentral" in page.url and "signin" not in page.url.lower():
                print("[OK] 登录成功，已进入卖家后台")
                return True
    except Exception as e:
        print(f"[WARN] quick_login 异常: {e}，尝试降级方案...")

    # 降级方案：使用标准 LoginHandler（兼容旧版逻辑）
    try:
        print("[INFO] 使用标准 LoginHandler 处理...")
        handler = LoginHandler(page)
        if handler.handle(timeout=timeout):
            print("[OK] LoginHandler 登录成功")
            return True
    except Exception as e:
        print(f"[WARN] LoginHandler 异常: {e}")

    # 最终确认（容错：可能 V2 已完成登录但未正确返回 True）
    url = page.url
    if "sellercentral" in url and "signin" not in url.lower():
        print("[OK] 登录已确认（URL 容错检查）")
        return True

    print("[WARN] 自动登录未完成，请检查页面状态")
    return False


def _prompt_manual_intervention(step_name: str) -> bool:
    """
    弹窗提示用户手动完成某个步骤（如安全验证），
    用户完成后点击确认继续（线程安全）。
    自动根据内容行数调整窗口高度，防止按钮被挤出屏幕。
    """
    result = {"confirmed": False}

    def _dialog(parent):
        dlg = tk.Toplevel(parent) if parent is not None else tk.Tk()
        dlg.title("需要人工操作")
        dlg.update_idletasks()
        sw = dlg.winfo_screenwidth()
        sh = dlg.winfo_screenheight()

        message = f"请在紫鸟浏览器中手动完成【{step_name}】操作。\n\n完成后点击下方按钮继续。"

        # 根据内容行数动态计算窗口高度
        line_count = message.count("\n") + 1
        # 每行约 20px，文本区最小 80px，最大不超过屏幕 70%
        text_height = min(max(line_count * 20 + 20, 80), int(sh * 0.65))
        win_height = text_height + 70  # 按钮区域 70px
        win_width = min(550, sw - 100)

        dlg.geometry(f"{win_width}x{win_height}+{(sw - win_width) // 2}+{(sh - win_height) // 2}")
        dlg.transient(parent)
        dlg.resizable(True, True)
        dlg.minsize(350, 150)

        def _on_confirm():
            result["confirmed"] = True
            dlg.destroy()

        # 使用可滚动 Text 展示内容
        text_frame = ttk.Frame(dlg)
        text_frame.pack(fill="both", expand=True, padx=10, pady=(10, 5))

        scrollbar = ttk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")

        text_widget = tk.Text(
            text_frame,
            wrap="word",
            yscrollcommand=scrollbar.set,
            font=("TkDefaultFont", 10),
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=10,
        )
        text_widget.insert("1.0", message)
        text_widget.configure(state="disabled")  # 只读
        text_widget.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=text_widget.yview)

        # 按钮始终固定在底部
        ttk.Button(dlg, text="已完成，继续执行", command=_on_confirm).pack(pady=(0, 10))

        dlg.focus_force()
        dlg.grab_set()
        dlg.wait_window()
        return result["confirmed"]

    return _run_on_tk_thread(_dialog)


# ============================================================================
# 订单管理操作
# ============================================================================

def navigate_to_orders(page: Page) -> bool:
    """导航到订单管理页面。"""
    print("[STEP] 导航到订单管理页面...")
    try:
        page.goto(_get_orders_url(), timeout=30000, wait_until="domcontentloaded")
        random_delay(0.5, 1.0)
        _wait_page_ready(page, "订单管理页")
        print("[OK] 已进入订单管理页面")
        return True
    except Exception as e:
        print(f"[FAIL] 导航到订单页面失败: {e}")
        return False


def _build_asin_search_url(asin: str, date_range: str) -> str:
    """构造 ASIN 搜索结果页 URL（search_asin 与 _goto_order_page 共用，
    保证首次搜索与回跳分页的 URL 参数完全一致）。
    URL 格式: /orders-v3/search?q=ASIN&qt=asin[&date-range=...]"""
    return f"{_get_sc_url()}/orders-v3/search?q={asin}&qt=asin{date_range}"


def search_asin(page: Page, asin: str, date_range: str = "") -> bool:
    """
    在订单管理页面按 ASIN 搜索。
    通过 URL 参数直接跳转，避免 UI 选择器不稳定的问题。
    URL 格式: /orders-v3/search?q=ASIN&qt=asin
    保留当前已有的 date-range 参数。

    参数:
        date_range: 可选的日期范围参数字符串，如 "&date-range=1782864000000-1784159999000"。
                    传入后直接使用，不再从 page.url 提取。
                    用于从消息页等非订单页返回搜索结果页时保留日期筛选。
    """
    print(f"[STEP] 搜索 ASIN: {asin}")
    random_delay(0.5, 1)

    # 优先使用传入的 date_range；否则从当前 URL 提取已有的 date-range 参数
    if not date_range:
        if "date-range=" in page.url:
            try:
                dr_part = page.url.split("date-range=")[1].split("&")[0]
                if dr_part:
                    date_range = f"&date-range={dr_part}"
            except Exception:
                pass

    search_url = _build_asin_search_url(asin, date_range)

    try:
        page.goto(search_url, timeout=30000, wait_until="domcontentloaded")
        random_delay(0.5, 1.0)
        # 轻量等待：搜索阶段只确认首波行渲染，不滚到底触发懒加载
        # （完整懒加载推迟到时间区间设置完成后的提取阶段）
        _wait_orders_table_ready(page, f"ASIN搜索:{asin}", lazy_load=False)
        print(f"[OK] ASIN '{asin}' 搜索完成: {page.url}")
        return True
    except Exception as e:
        print(f"[FAIL] ASIN 搜索失败: {e}")
        return False


def _goto_order_page(page: Page, asin: str, date_range: str,
                     page_num: int = 1) -> bool:
    """
    回跳 ASIN 搜索结果列表的指定分页，并等待懒加载完成（完整模式）。

    执行阶段每条订单处理前调用：提取结束后浏览器停在最后一页，
    且回访验证会把主 tab 导航到消息页——点击买家名称前必须回到
    该订单所在分页，才能在当前页 DOM 中定位订单行。

    URL 与 search_asin 一致并追加 &page=N；第 1 页不加 page 参数
    （与提取阶段翻页逻辑保持一致）。页面重新加载后行数会重新懒加载，
    因此这里使用完整模式等待（滚到底直到行数稳定）。
    """
    print(f"  [导航] 回跳 ASIN 搜索结果 分页 {page_num} ...")
    target = _build_asin_search_url(asin, date_range)
    if page_num > 1:
        target = f"{target}&page={page_num}"
    try:
        page.goto(target, timeout=30000, wait_until="domcontentloaded")
        random_delay(0.5, 1.0)
        _wait_orders_table_ready(page, f"回跳分页{page_num}")
        print(f"  [导航] 已回到分页 {page_num}")
        return True
    except Exception as e:
        print(f"  [WARN] 回跳分页 {page_num} 导航失败: {e}（将尝试直开联系页兜底）")
        return False


def _build_date_range_param(start_date: str, end_date: str) -> str:
    """
    固化日期范围 URL 参数（epoch 毫秒，本机时区）。

    阶段4 不再单独跳转日期设置页：日期范围直接作为 &date-range=...
    参数并入每个 ASIN 的搜索 URL（search_asin 一次 goto 同时带全
    q/qt/date-range）。后续从消息页返回订单列表时需要该参数
    （page.url 切换后丢失），故本地固化一份备用。
    """
    try:
        _start_dt = datetime.strptime(start_date, "%Y-%m-%d")
        _end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        # time.mktime 使用本机时区，避免 UTC 时差导致日期偏移
        _start_ms = int(time.mktime(_start_dt.timetuple())) * 1000
        _end_ms = (int(time.mktime(_end_dt.timetuple())) + 86399) * 1000
        param = f"&date-range={_start_ms}-{_end_ms}"
        print(f"[INFO] 日期范围参数已固化: {param}")
        return param
    except Exception:
        print("[WARN] 日期范围参数固化失败，回退到从 URL 提取")
        return ""


def _ensure_100_per_page(page: Page) -> bool:
    """
    确保订单列表每页显示 100 条结果。

    Amazon 默认每页可能显示 15、25 或 50 条，不足 100 时需要切换到 100，
    减少翻页次数、加快扫描速度。

    实际 DOM（新版）：
      <select name="myo-table-results-per-page" id="myo-table-results-per-page"
              class="a-native-dropdown a-declarative" tabindex="0">
        <option value="15">15</option> ... <option value="100">100</option>
      </select>
      （旁边的 a-button-dropdown 只是视觉外壳，aria-hidden="true"）

    因此直接对原生 <select> 做 select_option("100") 即可触发亚马逊 JS。
    返回 True 表示当前已是 100（或切换成功），False 表示切换失败。
    """
    def _read_current() -> int:
        """读取原生 select 的当前值（最可靠）。"""
        try:
            v = page.evaluate(
                "document.querySelector('#myo-table-results-per-page')?.value || ''")
            return int(v) if str(v).isdigit() else 0
        except Exception:
            return 0

    # 1. 检测当前每页条数
    current = _read_current()
    if not current:
        # 回退：读 a-dropdown-prompt 文本
        try:
            txt = page.locator('.a-dropdown-prompt').first.text_content(timeout=2000) or ""
            import re as _re
            m = _re.search(r'(\d+)', txt)
            current = int(m.group(1)) if m else 0
        except Exception:
            current = 0
    print(f"  [分页设置] 当前每页: {current or '?'} 条")

    if current == 100:
        print("  [分页设置] 已是每页 100 条，无需切换")
        return True

    # 2. 策略 A：原生 <select> 直接 select_option("100")
    try:
        sel = page.locator('#myo-table-results-per-page').first
        if sel.count() > 0:
            sel.select_option('100', timeout=5000)
            print("  [分页设置] 已提交原生 select 切换为 100")
            random_delay(1, 2)
            _wait_orders_table_ready(page, "切换每页100条")
            # 验证切换结果（页面刷新后 select 元素会重新渲染）
            if _read_current() == 100:
                print("  [分页设置] 已切换到每页 100 条")
                return True
            # 验证失败但可能因页面刷新导致元素未就绪——再读一次 prompt
            try:
                txt = page.locator('.a-dropdown-prompt').first.text_content(timeout=3000) or ""
                if '100' in txt:
                    print("  [分页设置] 已切换到每页 100 条")
                    return True
            except Exception:
                pass
            print("  [分页设置] 原生 select 切换后无法确认，继续使用视觉外壳兜底")
    except Exception as e:
        print(f"  [分页设置] 原生 select 切换失败: {e}，继续使用视觉外壳兜底")

    # 3. 策略 B：点击视觉下拉外壳（a-button-dropdown）→ 点击模拟列表项
    try:
        trigger = page.locator('.myo-dropdown').first
        if trigger.count() > 0:
            trigger.click(timeout=3000)
            random_delay(0.3, 0.5)

        # 亚马逊模拟下拉项 ID 约定：{select_id}_{index}（100 是第 4 项 → _3）
        option_100 = page.locator('#myo-table-results-per-page_3').first
        if option_100.count() > 0 and option_100.is_visible(timeout=3000):
            option_100.click(timeout=3000)
            random_delay(1, 2)
            _wait_orders_table_ready(page, "切换每页100条")
            if _read_current() == 100:
                print("  [分页设置] 已切换到每页 100 条")
                return True

        # 模拟列表项文本匹配（ID 序号不确定时）
        for selector in ('[id^="myo-table-results-per-page_"]', 'xpath=//li | //a'):
            opts = page.locator(selector)
            n = opts.count()
            for i in range(min(n, 10)):
                opt = opts.nth(i)
                try:
                    if opt.is_visible(timeout=1000) and (opt.text_content() or "").strip() == "100":
                        opt.click(timeout=3000)
                        random_delay(1, 2)
                        _wait_orders_table_ready(page, "切换每页100条")
                        if _read_current() == 100:
                            print("  [分页设置] 已切换到每页 100 条")
                            return True
                except Exception:
                    continue
    except Exception as e:
        print(f"  [分页设置] 视觉外壳兜底失败: {e}")

    print("  [分页设置] 未能切换到每页 100 条（将继续翻页，末页判定改用连续空页检测）")
    return False


def _get_total_orders(page: Page) -> int:
    """
    从页面 total-orders-heading 元素提取订单总数（用于计算翻页页数）。

    实测 DOM（2026-08-13, 新版卖家平台）：
      <div class="total-orders-heading">
        <span class="">275 个订单</span>
        <span class="total-orders-sub-heading">...</span>
      </div>
    提取失败返回 0（调用方退回连续空页兜底逻辑）。
    """
    try:
        txt = page.locator(".total-orders-heading").first.text_content(timeout=3000) or ""
        m = re.search(r'(\d[\d,]*)\s*(?:个订单|orders)', txt, re.IGNORECASE)
        if m:
            total = int(m.group(1).replace(",", ""))
            print(f"  [诊断] total-orders-heading: {total} 个订单")
            return total
    except Exception as e:
        print(f"  [WARN] 提取订单总数失败: {e}")
    return 0


def extract_paid_orders(page: Page, asin: str) -> list[OrderInfo]:
    """
    从当前订单列表页提取所有付款/已发货状态的订单。

    自动确保每页 100 条；优先按 total-orders-heading 的订单总数计算
    翻页页数（总数驱动分页），总数提取失败时退回连续空页兜底逻辑。
    """
    print("[STEP] 提取订单（URL翻页，每页100条）...")

    # ASIN 统一大写：页面渲染的 ASIN 均为大写（正则 B0[A-Z0-9]{8} 也只匹配大写），
    # 用户输入可能为小写，未归一化会导致整组 ASIN 并集匹配永远落空
    asin = (asin or "").strip().upper()

    # 先确保每页 100 条（失败时回退到空页检测，不依赖每页条数判断末页）
    page_size_ok = _ensure_100_per_page(page)
    if not page_size_ok:
        print("  [WARN] 未能切换到每页100条，将使用连续空页检测末页（不依赖每页条数）")

    all_orders: list[OrderInfo] = []
    seen_order_ids: set[str] = set()
    max_pages = 50
    empty_streak = 0

    # 构建基础 URL（去除已有的 page 参数）
    base_url = page.url.split("&page=")[0] if "&page=" in page.url else page.url

    # 总数驱动分页：优先从 total-orders-heading 提取总数计算页数
    total = _get_total_orders(page)
    if total > 0:
        total_pages = min(max_pages, (total + 99) // 100)
        print(f"  [INFO] 总数驱动分页: 共 {total} 个订单, {total_pages} 页")
        page_range = range(1, total_pages + 1)
    else:
        total_pages = 0
        page_range = range(1, max_pages + 1)

    for page_num in page_range:
        if page_num > 1:
            # URL 翻页：直接跳转 page=N
            target = f"{base_url}&page={page_num}"
            try:
                page.goto(target, timeout=30000, wait_until="domcontentloaded")
            except Exception as e:
                print(f"  [翻页] page={page_num} 导航失败: {e}")
                break

        random_delay(0.3, 0.6)
        _wait_orders_table_ready(page, f"分页{page_num}")

        print(f"  [分页 {page_num}] 扫描订单...")
        page_orders = _extract_orders_from_current_page(page, asin, page_num)

        new_count = 0
        for order in page_orders:
            if order.order_id and order.order_id not in seen_order_ids:
                seen_order_ids.add(order.order_id)
                all_orders.append(order)
                new_count += 1

        progress = f"（累计 {len(all_orders)}/{total}）" if total > 0 else f"（累计 {len(all_orders)}）"
        print(f"  本页新增 {new_count} 个订单{progress}")

        # 总数驱动模式：扫满预设页数即止（不再按行数推断末页——
        # 懒加载曾导致"本页不足100条"误判而漏翻页）
        if total_pages > 0:
            continue

        # ---- 以下仅 total 提取失败时作为兜底 ----
        # 连续空页提前终止（翻过最后一页时 Amazon 返回空列表或重复数据，均表现为 0 新增）
        if new_count == 0:
            empty_streak += 1
            if empty_streak >= 2:
                print("  连续2页无新订单，停止翻页")
                break
        else:
            empty_streak = 0

        # 仅当确认每页 100 条时，才可用"本页不足100条"辅助判断末页
        if page_size_ok and len(page_orders) < 100:
            print("  本页订单不足100条，已是最后一页")
            break

    print(f"[INFO] 共找到 {len(all_orders)} 个符合条件的订单")
    for o in all_orders:
        ch_info = f", 渠道: {o.sales_channel}" if o.sales_channel else ""
        print(f"  - 订单: {o.order_id}, 买家: {o.buyer_name}, 分页: {o.page_num}{ch_info}")

    return all_orders


def _extract_orders_from_current_page(page: Page, asin: str,
                                      page_num: int = 1) -> list[OrderInfo]:
    """
    从当前页面提取订单（JS 优先，DOM 回退）。
    以订单为单位提取：一单多品时主行（含订单号/买家/状态列）+ 子行
    （仅商品单元格）合并为一个订单，ASIN 取整组并集，状态只从主行
    .order-status-column 读取。只提取"付款完成"等付款/发货状态的订单，
    已申请退款（refund-is-applied）的订单排除。
    买家名称：主行内空 href 的 <a> 标签文本（href="" 或 javascript:void(0)）。

    参数:
        page_num: 当前分页号，记录到 OrderInfo.page_num，
                  执行阶段据此回跳定位买家行。
    """
    orders: list[OrderInfo] = []

    js_extract = r"""(params) => {
  const asin = params.asin;
  const pageNum = params.pageNum;
  const orders = [];
  const statusCounts = {};
  const debugRows = [];  // 逐单诊断日志
  const skippedAsinCounts = {};  // 订单级ASIN过滤统计
  let refundSkipCount = 0;  // 退款订单排除统计
  let productRows = 0;  // 并入所属订单的子行（一单多品）数量
  const MAX_DEBUG = 20;  // 最多记录单数，避免日志过多
  // 匹配各种付款/发货状态（与 DOM 回退路径保持同一语义）
  const paidPatterns = [
    '付款完成', 'Payment complete', '已付款', 'Paid',
    '已配送', 'Shipped', '已送达', 'Delivered',
    '配送中', 'In transit', '待发货', 'Pending',
    'Unshipped', 'Awaiting', 'Dispatched',
  ];
  // 主行判定：实测仅主行带 .order-status-column 状态列；
  // 兜底：行文本匹配订单号格式 123-1234567-1234567 也视为主行。
  const isMainRow = (row) => {
    if (row.querySelector('.order-status-column')) return true;
    return /\d{3}-\d{7}-\d{7}/.test(row.textContent || '');
  };
  // 一单多品：列表 = 主行（rowspan，含订单号/买家/状态列）+ 子行（仅商品单元格）。
  // 以订单为单位提取：主行开启一个订单组，后续非主行并入该组，直到下一个主行。
  const processGroup = (mainRow, groupRows) => {
    const mainText = mainRow.textContent || '';
    const groupText = groupRows.map(r => r.textContent || '').join('\n');
    // 退款订单排除：买家已申请退款的订单虽显示"付款完成"但不处理。
    // 退款标记只出现在主行，类名 refund-is-applied 是语言无关的可靠标记，
    // 文本"已申请退款"作兜底。
    const refundApplied = mainRow.querySelector('.secondary-status.refund-is-applied')
        || mainRow.querySelector('span[class*="refund"]');
    if (refundApplied || mainText.includes('已申请退款')) {
      refundSkipCount++;
      return;
    }
    // 状态：只从主行的 .order-status-column 读取，避免子行"已配送数量"等
    // 商品文本被误判为"已配送"状态；无状态列时（防御）退回主行整行文本匹配。
    const statusCol = mainRow.querySelector('.order-status-column');
    let statusText = '';
    if (statusCol) {
      statusText = (statusCol.textContent || '').replace(/\s+/g, ' ').trim();
    }
    const statusSource = statusText || mainText;
    let isPaidOrShipped = false;
    let matchedStatus = '';
    for (const pat of paidPatterns) {
      if (statusSource.includes(pat)) {
        isPaidOrShipped = true;
        matchedStatus = pat;
        break;
      }
    }
    // 诊断：只统计匹配到的状态；未匹配时记录状态列文本（而非任意 td 文本，
    // 旧逻辑会把"更多信息 «/标准/平邮"等非状态文本混入状态分布）
    if (matchedStatus) {
      statusCounts[matchedStatus] = (statusCounts[matchedStatus] || 0) + 1;
    } else if (statusText) {
      statusCounts[statusText] = (statusCounts[statusText] || 0) + 1;
    }
    if (!isPaidOrShipped) {
      return;
    }
    // 订单号：只从主行文本提取（子行没有订单号）
    const orderMatch = mainText.match(/(\d{3}-\d{7}-\d{7})/);
    const orderId = orderMatch ? orderMatch[1] : '';
    // 订单级 ASIN 校验：取整组（主行+子行）的 ASIN 并集。
    // 目标 ASIN 在任一子行时订单也能被提取；
    // 搜索连带返回的"相关商品"订单因整组不含目标 ASIN 仍被排除
    // （实测 B0GR8JT92N 搜索混入纯 B0G234HY6F 滤芯订单）。
    const groupAsins = [...new Set([...groupText.matchAll(/B0[A-Z0-9]{8}/g)].map(m => m[0]))];
    const hasTargetAsin = groupAsins.includes(asin);
    if (!hasTargetAsin) {
      groupAsins.forEach(a => { skippedAsinCounts[a] = (skippedAsinCounts[a] || 0) + 1; });
    }
    let buyerName = '';
    let buyerDebug = '';  // 记录定位过程
    const buyerLink = mainRow.querySelector('a[data-test-id="buyer-name-with-link"]');
    if (buyerLink) {
      const t = buyerLink.textContent.trim();
      if (t) {
        buyerName = t;
        buyerDebug = 'data-test-id → "' + t + '"';
      } else {
        buyerDebug = 'data-test-id 存在但文本为空';
      }
    } else {
      // 收集所有 <a> 的 href 信息用于诊断
      const linkInfos = [];
      const links = mainRow.querySelectorAll('a');
      links.forEach(a => {
        const href = a.getAttribute('href') || '';
        // 匹配无实际导航的链接：无href、空href、javascript:void(0)、#
        if (!href || href === '#' || href.startsWith('javascript:')) {
          const t = a.textContent.trim();
          linkInfos.push({ text: t.substring(0, 40), href: href.substring(0, 60) || '(空)' });
          if (!buyerName && t && t.length > 0 && t.length < 80
              && !t.includes('退款') && !t.includes('发票')) {
            buyerName = t;
          }
        }
      });
      if (buyerName) {
        buyerDebug = '兜底匹配 → "' + buyerName + '" (候选: ' + JSON.stringify(linkInfos) + ')';
      } else if (linkInfos.length > 0) {
        buyerDebug = '兜底链接均被过滤 (候选: ' + JSON.stringify(linkInfos) + ')';
      } else {
        // 列出所有链接的 href（前 5 个），帮助定位为什么没匹配到
        const allLinks = mainRow.querySelectorAll('a');
        const allLinkInfos = [];
        allLinks.forEach(a => {
          const h = a.getAttribute('href') || '';
          const t = a.textContent.trim().substring(0, 30);
          allLinkInfos.push({ text: t, href: h.substring(0, 80) || '(空)' });
        });
        buyerDebug = '无匹配链接 (全部' + allLinks.length + '个链接: ' + JSON.stringify(allLinkInfos.slice(0, 5)) + ')';
      }
    }
    // 提取销售渠道（如 Amazon.de, Amazon.fr, Amazon.co.uk 等），只看主行
    let salesChannel = '';
    const channelMatch = mainText.match(/Amazon\.([a-z]{2,3}(?:\.[a-z]{2})?)/i);
    if (channelMatch) {
      salesChannel = channelMatch[0];
    }
    const channelDebug = salesChannel ? '匹配 → ' + salesChannel : '未匹配 (主行文本前100字: "' + mainText.substring(0, 100).replace(/\s+/g, ' ') + '")';
    if (orderId && hasTargetAsin) {
      orders.push({ order_id: orderId, buyer_name: buyerName, asin: asin,
                    sales_channel: salesChannel, page_num: pageNum });
    }
    // 记录诊断（限制数量）
    if (debugRows.length < MAX_DEBUG) {
      debugRows.push({
        order_id: orderId || '(未提取到)',
        status: matchedStatus,
        buyer_name: buyerName || '(未提取到)',
        buyer_debug: buyerDebug,
        sales_channel: salesChannel || '(未提取到)',
        channel_debug: channelDebug,
        row_asins: groupAsins.join(','),
        asin_skipped: !hasTargetAsin,
        group_rows: groupRows.length,
      });
    }
  };
  // 遍历所有行：主行开启新订单组，后续非主行并入当前组（首个主行前的表头行忽略）
  let currentMain = null;
  let currentGroup = [];
  document.querySelectorAll('tr').forEach(row => {
    if (isMainRow(row)) {
      if (currentMain) {
        processGroup(currentMain, currentGroup);
      }
      currentMain = row;
      currentGroup = [row];
    } else if (currentMain) {
      currentGroup.push(row);
      productRows++;
    }
  });
  if (currentMain) {
    processGroup(currentMain, currentGroup);
  }
  // 返回订单 + 诊断信息
  return { orders: orders, statusCounts: statusCounts, debugRows: debugRows,
           skippedAsinCounts: skippedAsinCounts, refundSkipCount: refundSkipCount,
           productRows: productRows };
}"""

    try:
        result = page.evaluate(js_extract, {"asin": asin, "pageNum": page_num})
        if result:
            status_counts = result.get("statusCounts", {}) if isinstance(result, dict) else {}
            items = result.get("orders", []) if isinstance(result, dict) else result
            for item in items:
                orders.append(OrderInfo(
                    order_id=item.get("order_id", ""),
                    buyer_name=item.get("buyer_name", ""),
                    asin=asin,
                    sales_channel=item.get("sales_channel", ""),
                    page_num=item.get("page_num", page_num),
                ))
            # 打印诊断：退款订单排除统计
            refund_skips = result.get("refundSkipCount", 0) if isinstance(result, dict) else 0
            if refund_skips:
                print(f"  [诊断] 退款订单过滤: 排除 {refund_skips} 单 (refund-is-applied/已申请退款)")
            # 打印诊断：一单多品子行并入统计
            product_rows = result.get("productRows", 0) if isinstance(result, dict) else 0
            if product_rows:
                print(f"  [诊断] 一单多品行: {product_rows} 行已并入所属订单")
            # 打印诊断：页面上有哪些状态（仅匹配到的状态 / 未匹配时的状态列文本）
            if status_counts:
                matched_list = [f"{k}({v})" for k, v in sorted(status_counts.items(), key=lambda x: -x[1])[:10]]
                print(f"  [诊断] 页面状态分布: {', '.join(matched_list)}")
            # 打印诊断：订单级 ASIN 过滤跳过统计
            skipped_asins = result.get("skippedAsinCounts", {}) if isinstance(result, dict) else {}
            if skipped_asins:
                skip_list = [f"{k}({v})" for k, v in sorted(skipped_asins.items(), key=lambda x: -x[1])]
                print(f"  [诊断] ASIN过滤: 跳过 {sum(skipped_asins.values())} 单 (非目标ASIN: {', '.join(skip_list)})")
            # 打印逐单元素定位诊断
            debug_rows = result.get("debugRows", []) if isinstance(result, dict) else []
            if debug_rows:
                print(f"  [诊断] ── 逐单元素定位详情（前 {len(debug_rows)} 单）──")
                for i, dr in enumerate(debug_rows, 1):
                    print(f"  [诊断] [{i}] 订单={dr.get('order_id','?')} | 状态={dr.get('status','?')}")
                    print(f"  [诊断]     买家: {dr.get('buyer_name','?')}")
                    print(f"  [诊断]     买家定位: {dr.get('buyer_debug','?')}")
                    print(f"  [诊断]     站点: {dr.get('sales_channel','?')}")
                    print(f"  [诊断]     站点定位: {dr.get('channel_debug','?')}")
                    if dr.get('group_rows', 1) > 1:
                        print(f"  [诊断]     一单多品: 共 {dr.get('group_rows')} 行并入本单")
                    if dr.get('asin_skipped'):
                        print(f"  [诊断]     ASIN校验: 已跳过 (组内ASIN: {dr.get('row_asins','?')})")
                print(f"  [诊断] ── 逐单诊断结束 ──")
            elif not orders:
                # 没匹配到订单也没有状态 → 直接打印页面内容摘要
                try:
                    body_text = page.locator("body").inner_text(timeout=3000)[:500]
                    print(f"  [诊断] 页面文本摘要(前500字): {body_text}")
                except Exception:
                    pass
    except Exception as e:
        print(f"  [WARN] JS 提取失败: {e}")

    if not orders:
        orders = _extract_orders_via_dom(page, asin, page_num)

    return orders


def _extract_orders_via_dom(page: Page, asin: str,
                            page_num: int = 1) -> list[OrderInfo]:
    """DOM 遍历方式提取订单（备选方案）。包含详细元素定位诊断日志。
    与 JS 提取路径保持一致：以订单为单位（一单多品时主行+子行合并为一个订单），
    状态只从主行 .order-status-column 读取，排除已申请退款（refund-is-applied）
    订单，并记录分页号。"""
    orders: list[OrderInfo] = []
    debug_rows = []  # 逐单诊断
    skipped_asins: dict = {}  # 订单级ASIN过滤统计
    refund_skips = 0  # 退款订单排除统计
    product_rows = 0  # 并入所属订单的子行（一单多品）数量
    status_counts: dict = {}  # 页面状态分布诊断
    MAX_DEBUG = 20

    # 匹配各种付款/发货状态（与 JS 提取路径保持同一语义）
    paid_patterns = ["付款完成", "Payment complete", "已付款", "Paid",
                     "已配送", "Shipped", "已送达", "Delivered",
                     "配送中", "In transit", "待发货", "Pending", "Unshipped",
                     "Dispatched", "Awaiting"]

    try:
        rows = page.locator('tr').all()
    except Exception as e:
        print(f"  [诊断-DOM] 获取行元素失败: {e}")
        rows = []

    def _is_main_row(row) -> bool:
        """主行判定：实测仅主行带 .order-status-column 状态列；
        兜底：行文本匹配订单号格式 123-1234567-1234567 也视为主行。"""
        try:
            if row.locator('.order-status-column').count() > 0:
                return True
        except Exception:
            pass
        try:
            return bool(re.search(r'\d{3}-\d{7}-\d{7}', row.inner_text(timeout=2000)))
        except Exception:
            return False

    # 一单多品：列表 = 主行（rowspan，含订单号/买家/状态列）+ 子行（仅商品单元格）。
    # 以订单为单位提取：主行开启一个订单组，后续非主行并入该组，直到下一个主行。
    current_main = None
    current_group: list = []

    def _flush_group():
        """处理已收集的订单组（主行 + 子行）。"""
        nonlocal refund_skips
        if current_main is None:
            return
        main_row, group = current_main, current_group
        try:
            main_text = main_row.inner_text(timeout=3000)
        except Exception:
            main_text = ""
        group_text = main_text
        try:
            for r in group[1:]:
                group_text += "\n" + r.inner_text(timeout=3000)
        except Exception:
            pass
        # 退款订单排除：退款标记只出现在主行（与 JS 提取路径保持一致），
        # 文本"已申请退款"作兜底。
        refund_applied = False
        try:
            refund_applied = (main_row.locator('.secondary-status.refund-is-applied').count() > 0
                              or main_row.locator('span[class*="refund"]').count() > 0)
        except Exception:
            pass
        if refund_applied or '已申请退款' in main_text:
            refund_skips += 1
            return
        # 状态：只从主行的 .order-status-column 读取，避免子行"已配送数量"等
        # 商品文本被误判；无状态列时（防御）退回主行整行文本匹配。
        status_text = ""
        try:
            status_text = (main_row.locator('.order-status-column').first
                           .inner_text(timeout=2000) or "").strip()
        except Exception:
            status_text = ""
        status_source = status_text or main_text
        matched_status = ""
        for pat in paid_patterns:
            if pat in status_source:
                matched_status = pat
                break
        # 诊断：只统计匹配到的状态；未匹配时记录状态列文本（而非任意 td 文本，
        # 旧逻辑会把"更多信息 «/标准/平邮"等非状态文本混入状态分布）
        if matched_status:
            status_counts[matched_status] = status_counts.get(matched_status, 0) + 1
        elif status_text:
            status_counts[status_text] = status_counts.get(status_text, 0) + 1
        if not matched_status:
            return
        # 订单号：只从主行文本提取（子行没有订单号）
        order_match = re.search(r'(\d{3}-\d{7}-\d{7})', main_text)
        if not order_match:
            return
        order_id = order_match.group(1)
        if any(o.order_id == order_id for o in orders):
            return
        # 订单级 ASIN 校验：取整组（主行+子行）的 ASIN 并集。
        # 目标 ASIN 在任一子行时订单也能被提取；
        # 搜索连带返回的"相关商品"订单因整组不含目标 ASIN 仍被排除。
        group_asins = re.findall(r'B0[A-Z0-9]{8}', group_text)
        has_target = asin in group_asins
        if not has_target:
            for a in group_asins:
                skipped_asins[a] = skipped_asins.get(a, 0) + 1
            return
        # 买家名称：只从主行定位（data-test-id 优先，空 href 链接兜底，
        # 排除"退款/发票"链接文本，与 JS 提取路径保持一致）
        buyer_name = ""
        buyer_debug = ""
        try:
            link_infos = []
            buyer_link = main_row.locator('a[data-test-id="buyer-name-with-link"]')
            if buyer_link.count() > 0:
                txt = buyer_link.first.inner_text(timeout=1000).strip()
                if txt:
                    buyer_name = txt
                    buyer_debug = f'data-test-id → "{txt}"'
                else:
                    buyer_debug = "data-test-id 存在但文本为空"
            if not buyer_name:
                for link in main_row.locator("a").all():
                    href = link.get_attribute("href") or ""
                    txt = link.inner_text(timeout=1000).strip()
                    if href == "" or href.startswith("javascript:") or href == "#":
                        link_infos.append(f"text=\"{txt[:30]}\" href=\"{href[:40] or '(空)'}\"")
                        if not buyer_name and txt and len(txt) < 80 and "退款" not in txt and "发票" not in txt:
                            buyer_name = txt
                if buyer_name:
                    buyer_debug = buyer_debug or f"兜底匹配 → \"{buyer_name}\" (候选: [{', '.join(link_infos)}])"
                elif link_infos:
                    buyer_debug = f"兜底链接均被过滤 (候选: [{', '.join(link_infos)}])"
                else:
                    buyer_debug = "无匹配链接 (主行内未找到符合条件的 <a> 标签)"
        except Exception as e:
            buyer_debug = f"链接提取异常: {e}"
        # 提取销售渠道（如 Amazon.de, Amazon.fr, Amazon.co.uk 等），只看主行
        sales_channel = ""
        ch_match = re.search(r'Amazon\.[a-z]{2,3}(?:\.[a-z]{2})?', main_text, re.IGNORECASE)
        if ch_match:
            sales_channel = ch_match.group(0)
        channel_debug = sales_channel if sales_channel else f"未匹配 (主行文本前100字: \"{main_text[:100]}\")"
        orders.append(OrderInfo(
            order_id=order_id,
            buyer_name=buyer_name,
            asin=asin,
            sales_channel=sales_channel,
            page_num=page_num,
        ))
        if len(debug_rows) < MAX_DEBUG:
            debug_rows.append({
                "order_id": order_id,
                "status": matched_status,
                "buyer_name": buyer_name or "(未提取到)",
                "buyer_debug": buyer_debug,
                "sales_channel": sales_channel or "(未提取到)",
                "channel_debug": channel_debug,
                "group_rows": len(group),
            })

    # 遍历所有行：主行开启新订单组，后续非主行并入当前组（首个主行前的表头行忽略）
    for row in rows:
        if _is_main_row(row):
            _flush_group()
            current_main = row
            current_group = [row]
        elif current_main is not None:
            current_group.append(row)
            product_rows += 1
    _flush_group()

    # 打印 DOM 回退模式的诊断
    if refund_skips:
        print(f"  [诊断-DOM] 退款订单过滤: 排除 {refund_skips} 单 (refund-is-applied/已申请退款)")
    if product_rows:
        print(f"  [诊断-DOM] 一单多品行: {product_rows} 行已并入所属订单")
    if status_counts:
        matched_list = [f"{k}({v})" for k, v in sorted(status_counts.items(), key=lambda x: -x[1])[:10]]
        print(f"  [诊断-DOM] 页面状态分布: {', '.join(matched_list)}")
    if skipped_asins:
        skip_list = [f"{k}({v})" for k, v in sorted(skipped_asins.items(), key=lambda x: -x[1])]
        print(f"  [诊断-DOM] ASIN过滤: 跳过 {sum(skipped_asins.values())} 单 (非目标ASIN: {', '.join(skip_list)})")
    if debug_rows:
        print(f"  [诊断-DOM] ── 逐单元素定位详情（前 {len(debug_rows)} 单）──")
        for i, dr in enumerate(debug_rows, 1):
            print(f"  [诊断-DOM] [{i}] 订单={dr['order_id']} | 状态={dr['status']}")
            print(f"  [诊断-DOM]     买家: {dr['buyer_name']}")
            print(f"  [诊断-DOM]     买家定位: {dr['buyer_debug']}")
            print(f"  [诊断-DOM]     站点: {dr['sales_channel']}")
            print(f"  [诊断-DOM]     站点定位: {dr['channel_debug']}")
            if dr.get('group_rows', 1) > 1:
                print(f"  [诊断-DOM]     一单多品: 共 {dr.get('group_rows')} 行并入本单")
        print(f"  [诊断-DOM] ── 逐单诊断结束 ──")

    return orders


# ============================================================================
# 邮件发送操作
# ============================================================================

def _click_buyer_name(page: Page, order: OrderInfo) -> Optional[Page]:
    """
    在订单管理页面找到指定订单行，点击买家名称链接。
    联系页面会在新标签页中打开，返回新标签页。
    返回 None 表示点击失败。

    策略：
    1. 点击前关闭所有残留标签（无论 URL 是什么，只保留订单管理页）
    2. 点击后先找任意新标签（不限制 URL），找到后再等它变成 messaging/contact
    3. 验证 orderID 匹配
    """
    # ---- 点击前：关闭所有残留标签页（只保留订单管理页面） ----
    for p in list(page.context.pages):
        if p is page:
            continue
        try:
            print(f"  [清理] 关闭残留标签: {(p.url or 'about:blank')[:80]}")
            p.close()
        except Exception:
            pass

    js_code = """(orderId) => {
  const trs = document.querySelectorAll('tr');
  for (const tr of trs) {
    if (tr.textContent.includes(orderId)) {
      const buyerLink = tr.querySelector('a[data-test-id="buyer-name-with-link"]');
      if (buyerLink) {
        buyerLink.click();
        return { clicked: true, text: buyerLink.textContent.trim() };
      }
      const links = tr.querySelectorAll('a');
      for (const a of links) {
        if (!a.hasAttribute('href')) {
          a.click();
          return { clicked: true, text: a.textContent.trim() };
        }
      }
    }
  }
  return { clicked: false };
}"""

    try:
        # 使用 Playwright 的 expect_page 捕获点击后弹出的新页面
        with page.context.expect_page(timeout=30000) as new_page_event:
            result = page.evaluate(js_code, order.order_id)

        if not (result and result.get("clicked")):
            # ---- 兜底：新版列表页无买家名称链接，直接通过 contact URL 打开联系页 ----
            # 证据：点击买家名称时会先落到 gp/help/contact/contact.html?orderID=xxx，
            # 再由亚马逊重定向到 messaging/contact?orderID=xxx&marketplaceID=xxx
            print(f"  [兜底] 列表页无买家链接，直接打开联系页 URL [{order.order_id}]")
            return _open_contact_page_direct(page, order)

        print(f"  [OK] 已点击买家名称: {result.get('text', '?')} [{order.order_id}]")

        # 获取弹出的新页面
        try:
            new_page = new_page_event.value
        except Exception:
            # 可能是同标签页跳转，检查当前页 URL 是否变了
            cur = page.url or ""
            if "messaging" in cur or "contact" in cur:
                new_page = page
            else:
                print(f"  [FAIL] 点击后未弹出新页面，当前页也不是联系页 [{order.order_id}]")
                return None

        print(f"  [INFO] 获取到页面: {(new_page.url or '加载中...')[:80]}")

        # 等待页面加载完成（最多 60 秒）
        if new_page is not page:
            new_page.bring_to_front()
        for _ in range(120):
            url = new_page.url or ""
            if "messaging" in url or "contact" in url:
                break
            time.sleep(0.5)
        else:
            print(f"  [FAIL] 页面始终不是联系页面: {(new_page.url or '')[:100]}")
            if new_page is not page:
                try:
                    new_page.close()
                except Exception:
                    pass
            return None

        try:
            new_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        # 验证 orderID
        contact_url = new_page.url or ""
        import re as _re
        url_oid = _re.search(r'orderID=([\d-]+)', contact_url)
        if url_oid and url_oid.group(1) != order.order_id:
            print(f"  [FAIL] orderID 不匹配！期望: {order.order_id}, 实际: {url_oid.group(1)}")
            if new_page is not page:
                try:
                    new_page.close()
                except Exception:
                    pass
            return None

        print(f"  [OK] 已切换到联系页面: {contact_url[:120]}")
        return new_page

    except Exception as e:
        print(f"  [FAIL] 点击买家名称异常: {e}")
        return None


def _open_contact_page_direct(page: Page, order: OrderInfo) -> Optional[Page]:
    """
    兜底方案：不依赖列表页的买家名称链接，直接用 contact URL 打开联系页。

    新版亚马逊订单列表页已不再渲染买家名称链接（行内只有订单/商品/药房链接），
    但联系页仍可通过 gp/help/contact/contact.html?orderID=xxx 打开，
    亚马逊会将其重定向到 messaging/contact?orderID=xxx&marketplaceID=xxx。
    """
    contact_url = f"{_get_sc_url()}/gp/help/contact/contact.html?orderID={order.order_id}"

    try:
        # 在新标签页打开联系页（保持订单列表页不动）
        with page.context.expect_page(timeout=30000) as new_page_event:
            page.evaluate("""(url) => { window.open(url, '_blank'); }""", contact_url)

        try:
            new_page = new_page_event.value
        except Exception:
            print(f"  [FAIL] 直接打开联系页失败：未弹出新标签页 [{order.order_id}]")
            return None

        print(f"  [INFO] 获取到页面: {(new_page.url or '加载中...')[:80]}")

        # 等待重定向到 messaging/contact（最多 60 秒）
        # 需要等 contact.html 完成重定向，停留在 contact.html 上后续操作会失败
        if new_page is not page:
            new_page.bring_to_front()
        for _ in range(120):
            url = new_page.url or ""
            if "messaging" in url or ("contact" in url and "contact.html" not in url):
                break
            time.sleep(0.5)
        else:
            print(f"  [FAIL] 页面始终不是联系页面: {(new_page.url or '')[:100]}")
            if new_page is not page:
                try:
                    new_page.close()
                except Exception:
                    pass
            return None

        try:
            new_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        # 验证 orderID 匹配
        import re as _re
        contact_url2 = new_page.url or ""
        url_oid = _re.search(r'orderID=([\d-]+)', contact_url2)
        if url_oid and url_oid.group(1) != order.order_id:
            print(f"  [FAIL] orderID 不匹配！期望: {order.order_id}, 实际: {url_oid.group(1)}")
            if new_page is not page:
                try:
                    new_page.close()
                except Exception:
                    pass
            return None

        print(f"  [OK] 已切换到联系页面: {contact_url2[:120]}")
        return new_page

    except Exception as e:
        print(f"  [FAIL] 直接打开联系页异常: {e}")
        return None


def _confirm_step(step_desc: str) -> bool:
    """弹窗询问用户：当前步骤是否正确完成？返回 True=继续, False=放弃"""
    result = _prompt_manual_intervention(
        f"请确认以下操作已正确完成：\n\n{step_desc}\n\n"
        f"如果操作正确请点击「已完成」继续；\n"
        f"如果出现问题请关闭窗口，程序将跳过此订单。"
    )
    if not result:
        print(f"  [SKIP] 用户确认操作失败，跳过此订单")
    return result


def _is_page_error(exc: Exception) -> bool:
    """判断异常是否为页面导航/刷新/关闭所致。"""
    msg = str(exc).lower()
    return any(kw in msg for kw in [
        'execution context was destroyed',
        'target closed',
        'page has been closed',
        'has been closed',
        'target page, context or browser',
        'navigating',
        'detached frame',
    ])


def _is_page_unstable(page: Page) -> bool:
    """检查页面是否已脱离联系页面（刷新/跳转到非预期 URL）。"""
    try:
        url = page.url or ""
        # 联系页面 URL 应包含 messaging 或 contact
        if "messaging" not in url and "contact" not in url:
            return True
        # 尝试执行简单 JS 确认页面可交互
        page.evaluate("() => 1")
        return False
    except Exception:
        return True


def _is_page_navigated_away(page: Page) -> bool:
    """
    检查页面 URL 是否已完全脱离联系页面。
    与 _is_page_unstable 的区别：本函数仅检查 URL 变化（全页导航），
    不检查 JS 可交互性。用于判断是否需要全局重试（重新点击买家名称）。
    AJAX 内部刷新（URL 不变）不会触发此条件。
    """
    try:
        url = page.url or ""
        return "messaging" not in url and "contact" not in url
    except Exception:
        return True


def _has_loading_overlay(page: Page) -> bool:
    """
    检测联系买家页是否出现「无法找到订单。请重试。」遮罩层（多语言）。

    网络波动时，Amazon 的 AJAX 请求可能临时失败，页面会在同一 URL 下
    弹出 ayb-disabled-overlay 遮罩（含刷新图标 + 错误文案），
    但几十秒后自动恢复。此函数用于检测该状态是否存在。

    返回 True 表示遮罩层存在（页面暂不可用）。
    """
    try:
        return page.evaluate("""() => {
            const overlay = document.querySelector('.ayb-disabled-overlay');
            if (!overlay) return false;
            // 检查 overlay 是否可见（display/visibility 未被隐藏）
            const style = window.getComputedStyle(overlay);
            if (style.display === 'none' || style.visibility === 'hidden') return false;
            // 多语言文案匹配：中文 / 英文
            const text = (overlay.textContent || '').toLowerCase();
            const zh = text.includes('无法找到订单') || text.includes('请重试');
            const en = text.includes('unable to find') || text.includes('cannot find')
                    || text.includes('please retry') || text.includes('try again')
                    || text.includes('please try');
            // 结构特征匹配：ayb-disabled-overlay 内含 kat-icon[name="refresh"]
            const hasRetryIcon = overlay.querySelector('kat-icon[name="refresh"]') !== null;
            return zh || en || hasRetryIcon;
        }""")
    except Exception:
        return False


def _wait_contact_page_recover(page: Page, timeout: int = 90) -> bool:
    """
    等待联系买家页面的临时遮罩层消失（自动恢复）。

    参数：
        timeout: 最长等待秒数（默认 90s，覆盖用户描述的"几十秒"）

    返回：
        True  — 页面已恢复（遮罩消失）
        False — 超时未恢复
    """
    if not _has_loading_overlay(page):
        return True  # 没有遮罩，无需等待

    print("  [INFO] 检测到「无法找到订单。请重试。」遮罩层，等待自动恢复...")
    start = time.time()
    while time.time() - start < timeout:
        _check_stop_global()
        _wait_if_paused_global()
        if not _has_loading_overlay(page):
            elapsed = int(time.time() - start)
            print(f"  [OK] 遮罩已消失，页面恢复正常（等待 {elapsed}s）")
            return True
        time.sleep(2)

    print(f"  [WARN] 等待 {timeout}s 后遮罩仍未消失")
    return False


def _safe_get_url(page: Page) -> str:
    """安全获取页面 URL，页面异常时返回错误提示。"""
    try:
        return page.url or "about:blank"
    except Exception:
        return "<页面不可用>"


def _safe_wait_page(page: Page, label: str, timeout: int = 15000):
    """安全等待页面加载，超时/异常不抛错。"""
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        if label:
            print(f"  [INFO] '{label}' networkidle 超时（属正常现象）")


def _safe_select_radio(page: Page, order: OrderInfo):
    """安全选择 radio + 页面刷新检测。

    按站点类型自动适配：
      - 欧洲区：选择「必要的法律披露信息」(aria-label 含"必要的法律" / "legaldisclosure")
      - 美国区：选择「发送发票消息模板」(aria-label 含"发送发票"/"sendInvoice")
      - 都不存在：返回 None，由调用方跳过该订单
    """
    # 等待 radio 出现
    for _ in range(15):
        _check_stop_global()
        _wait_if_paused_global()
        try:
            count = page.evaluate(
                '() => document.querySelectorAll(\'input[type="radio"]\').length'
            )
            if count > 0:
                break
        except Exception:
            pass
        time.sleep(1)

    try:
        return page.evaluate('''() => {
            // ── 欧洲区：「必要的法律披露信息」──
            const r = document.querySelector('input[aria-label*="必要的法律"]');
            if (r && !r.disabled) { r.click(); return 'ok:legal_disclosure_eu'; }
            const r2 = document.querySelector('input[aria-label*="legaldisclosure"]');
            if (r2 && !r2.disabled) { r2.click(); return 'ok:legaldisclosure'; }

            // ── 美国区：「发送发票消息模板」──
            const r3 = document.querySelector('input[aria-label*="发送发票"]');
            if (r3 && !r3.disabled) { r3.click(); return 'ok:send_invoice_us'; }
            const r4 = document.querySelector('input[value="sendInvoice"]');
            if (r4 && !r4.disabled) { r4.click(); return 'ok:sendInvoice'; }

            return null;
        }''')
    except Exception:
        return None


def _upload_pdf_safe(page: Page, pdf_path: str) -> bool:
    """安全上传 PDF，页面刷新时返回 False 触发重试。"""
    try:
        return _upload_pdf(page, pdf_path)
    except Exception as e:
        print(f"  [WARN] PDF 上传异常: {e}")
        return False


def send_email_with_pdf(
    page: Page,
    order: OrderInfo,
    pdf_path: str,
    test_mode: bool = True,
    dry_run: bool = True,
    max_retries: int = 2,
) -> bool:
    """
    向买家发送附带 PDF 说明书的邮件。

    步骤（非干跑模式下每步有校验）：
    1. 点击买家名称 → 跳转联系页面
    2. 选择主题「必要的法律披露信息」
    3. 上传 PDF 附件
    4. 点击发送按钮
    5. 轮询校验发送成功（检测成功文案/按钮状态/URL变化）

    内置页面刷新恢复：网络波动导致联系页面异常刷新时，
    自动重新打开联系页面并重试全部步骤（最多 max_retries 次）。
    """
    label = f"订单 {order.order_id}"
    print(f"[STEP] 发送邮件 -> {label}")

    contact_page = None
    last_error = ""

    for attempt in range(max_retries + 1):
        if attempt > 0:
            print(f"  [重试] 第 {attempt}/{max_retries} 次重试 -> {label}（原因: {last_error}）")
            # 清理残留的联系页标签
            if contact_page is not None and contact_page is not page:
                try:
                    contact_page.close()
                except Exception:
                    pass
            contact_page = None
            random_delay(0.5, 1.0)

        try:
            # ---- 步骤 1：点击买家名称跳转到联系页面 ----
            if contact_page is None:
                contact_page = _click_buyer_name(page, order)
                if contact_page is None:
                    return False

            random_delay(0.5, 1.0)
            _safe_wait_page(contact_page, "联系页面")
            current_url = _safe_get_url(contact_page)
            print(f"  联系页面: {current_url}")

            # 联系页加载后先检查是否有遮罩层（网络波动导致 AJAX 临时失败）
            if not _wait_contact_page_recover(contact_page):
                print(f"  [FAIL] 联系页面遮罩层未恢复")
                return False

            # ---- 步骤 2：选择 radio ----
            radio_ok = _safe_select_radio(contact_page, order)
            if not radio_ok:
                if _is_page_navigated_away(contact_page):
                    last_error = "选 radio 时页面刷新"
                    continue  # 全页跳转 → 全局重试（重新打开联系页）
                if _has_loading_overlay(contact_page):
                    print("  [INFO] 选 radio 时遇到遮罩，等待恢复后原地重试...")
                    if _wait_contact_page_recover(contact_page):
                        radio_ok = _safe_select_radio(contact_page, order)  # 遮罩消失 → 原地重试
                if not radio_ok:
                    print(f"  [FAIL] 未找到可用的 radio（欧洲区「必要的法律披露信息」或美国区「发送发票消息模板」）")
                    return False
            print(f"  [OK] radio 已选中")

            # ---- 步骤 3：上传 PDF ----
            random_delay(0.5, 1)
            upload_ok = _upload_pdf_safe(contact_page, pdf_path)
            # 上传后主动检测遮罩：即使 set_input_files 返回成功，遮罩层下的文件可能未真正附加上
            if _has_loading_overlay(contact_page):
                print("  [INFO] 上传 PDF 后检测到遮罩，等待恢复后重新上传...")
                if _wait_contact_page_recover(contact_page):
                    upload_ok = _upload_pdf_safe(contact_page, pdf_path)  # 遮罩消失 → 重新上传
            if not upload_ok:
                if _is_page_navigated_away(contact_page):
                    last_error = "上传 PDF 时页面刷新"
                    continue  # 全页跳转 → 全局重试
                print(f"  [FAIL] PDF 上传失败")
                return False
            print(f"  [OK] PDF 已上传")

            # ---- 步骤 4：测试确认 + 点击发送 ----
            if test_mode and not _test_confirm_dialog(order, pdf_path):
                print(f"  [SKIP] 用户取消发送 -> {label}")
                return False

            # 点击发送前主动检测遮罩
            if _has_loading_overlay(contact_page):
                print("  [INFO] 点击发送前检测到遮罩，等待恢复...")
                _wait_contact_page_recover(contact_page)

            send_clicked = _click_send_button(contact_page)
            if not send_clicked:
                if _is_page_navigated_away(contact_page):
                    last_error = "点击发送时页面导航离开"
                    continue  # 全页跳转 → 全局重试
                if _has_loading_overlay(contact_page):
                    print("  [INFO] 点击发送时遇到遮罩，等待恢复后原地重试...")
                    if _wait_contact_page_recover(contact_page):
                        send_clicked = _click_send_button(contact_page)  # 遮罩消失 → 原地重试
                if not send_clicked:
                    print(f"  [FAIL] 未找到可点击的发送按钮 -> {label}")
                    return False
            print(f"  [OK] 已点击发送按钮 -> {label}")

            # ---- 步骤 5：校验发送成功 ----
            send_confirmed = _verify_send_success(contact_page, order, timeout=25)
            if not send_confirmed:
                if _is_page_navigated_away(contact_page):
                    last_error = "校验发送时页面刷新"
                    continue  # 全页跳转 → 全局重试
                if _has_loading_overlay(contact_page):
                    print("  [INFO] 校验发送时遇到遮罩，等待恢复后原地重试...")
                    if _wait_contact_page_recover(contact_page):
                        send_confirmed = _verify_send_success(contact_page, order, timeout=25)
                if not send_confirmed:
                    print(f"  [FAIL] 发送校验未通过（可能未真实发出） -> {label}")
                    return False

            print(f"  [OK] 邮件发送成功 -> {label}")
            # 发送成功后关闭联系页标签
            if contact_page is not None and contact_page is not page:
                try:
                    contact_page.close()
                except Exception:
                    pass
            return True

        except Exception as e:
            last_error = str(e)[:120]
            if _is_page_error(e) and attempt < max_retries:
                print(f"  [WARN] 页面异常，将重试: {last_error}")
                continue
            print(f"  [FAIL] 发送邮件异常: {last_error}")
            # 异常退出前关闭联系页
            if contact_page is not None and contact_page is not page:
                try:
                    contact_page.close()
                except Exception:
                    pass
            return False

    # 重试耗尽：关闭残留联系页
    if contact_page is not None and contact_page is not page:
        try:
            contact_page.close()
        except Exception:
            pass
    print(f"  [FAIL] 已达最大重试次数 ({max_retries}) -> {label}")
    return False


def _upload_pdf(page: Page, pdf_path: str) -> bool:
    """
    上传 PDF 文件到邮件附件区域。

    亚马逊用 <input type="file"> 上传附件。Playwright 可以直接 set_input_files。
    """
    print(f"[INFO] 上传 PDF: {pdf_path}")

    if not os.path.isfile(pdf_path):
        print(f"[FAIL] PDF 文件不存在: {pdf_path}")
        return False

    # 寻找文件上传 input
    file_input_selectors = [
        "input[type='file']",
        "input[name*='attachment']",
        "input[name*='file']",
        "input[accept*='pdf']",
    ]

    for sel in file_input_selectors:
        try:
            file_input = page.locator(sel).first
            if file_input.count() > 0:
                file_input.set_input_files(pdf_path, timeout=10000)
                print(f"[OK] PDF 已上传")
                random_delay(1, 3)  # 等上传完成
                return True
        except Exception:
            continue

    # 备选：可能需要先点击"添加附件"按钮
    print("[INFO] 未找到文件 input，尝试点击添加附件按钮...")
    attach_clicked = safe_click(page, [
        "button:has-text('Attach')",
        "button:has-text('Add attachment')",
        "button:has-text('附件')",
        "button:has-text('添加附件')",
        "a:has-text('Attach')",
        "a:has-text('附件')",
    ], label="添加附件")

    if attach_clicked:
        random_delay(0.5, 1.5)
        # 再次尝试
        for sel in file_input_selectors:
            try:
                file_input = page.locator(sel).first
                if file_input.count() > 0:
                    file_input.set_input_files(pdf_path, timeout=10000)
                    print(f"[OK] PDF 已上传")
                    random_delay(1, 3)
                    return True
            except Exception:
                continue

    # 最后尝试：使用文件选择器对话框
    try:
        with page.expect_file_chooser(timeout=5000) as fc_info:
            safe_click(page, [
                "button:has-text('Attach')",
                "button:has-text('附件')",
                "input[type='file']",
            ], label="触发文件选择器")
        file_chooser = fc_info.value
        file_chooser.set_files(pdf_path)
        print(f"[OK] PDF 通过文件选择器上传")
        random_delay(1, 3)
        return True
    except Exception as e:
        print(f"[FAIL] 文件选择器方式也失败: {e}")

    return False


def _page_still_alive(page: Page) -> bool:
    """检查页面是否仍然存在且可交互（未崩溃/关闭/完全导航走）。"""
    try:
        page.evaluate("() => 1")
        return True
    except Exception:
        return False


def _safe_wait_with_check(page: Page, seconds: float):
    """分步等待并响应暂停/终止，同时检查页面是否存活。"""
    step = 0.5
    elapsed = 0.0
    while elapsed < seconds:
        _check_stop_global()
        _wait_if_paused_global()
        time.sleep(min(step, seconds - elapsed))
        elapsed += step


def _dump_button_diagnostics(page: Page):
    """输出页面按钮状态诊断信息。"""
    try:
        diag = page.evaluate('''() => {
            const info = [];
            const kbs = document.querySelectorAll('kat-button');
            info.push('kat-button 数量: ' + kbs.length);
            kbs.forEach((k, i) => {
                info.push(`  [${i}] label="${k.getAttribute('label')}", disabled=${k.hasAttribute('disabled')}`
                    + `, shadowRoot=${!!k.shadowRoot}`);
                if (k.shadowRoot) {
                    const btns = k.shadowRoot.querySelectorAll('button');
                    info.push(`    shadow buttons: ${btns.length}`);
                    btns.forEach((b, j) => {
                        info.push(`    [${j}] text="${b.textContent}", disabled=${b.disabled}`);
                    });
                }
            });
            const plainBtns = document.querySelectorAll('button');
            info.push('普通 button 数量: ' + plainBtns.length);
            plainBtns.forEach((b, j) => {
                info.push(`  [${j}] text="${b.textContent?.substring(0,50)}", disabled=${b.disabled}`);
            });
            // 也输出页面标题和 URL 片段
            info.push(`页面标题: ${document.title}`);
            info.push(`URL: ${window.location.href?.substring(0, 150)}`);
            return info.join('\\n');
        }''')
        print(f"  [诊断]\n{diag}")
    except Exception as e:
        print(f"  [诊断] 无法获取按钮信息: {e}")


def _click_send_button(page: Page) -> bool:
    """
    点击联系买家页面的「发送」按钮。

    Amazon 使用 kat-button web component，其 shadow DOM 内的 <button>
    需要真实的鼠标事件序列才能触发提交。

    策略（按优先级）：
    1. Playwright locator.click() — 穿透 shadow DOM，真实鼠标事件
    2. Playwright locator.dispatchEvent('click')
    3. JS MouseEvent 序列 — mousedown→mouseup→click
    4. JS 点击宿主 kat-button 元素（兜底）

    内置刷新恢复：上传 PDF 后页面可能因网络波动触发内部列表刷新，
    导致按钮暂时从 DOM 消失。此时等待页面稳定后重试，不慌张返回失败。
    """
    send_locators = [
        'kat-button[label="发送"]',
        'kat-button[label="Send"]',
        'button:has-text("发送")',
        'button:has-text("Send")',
    ]

    for attempt in range(4):  # 最多 4 轮尝试（含等待）
        if attempt > 0:
            wait_sec = min(3 + attempt * 2, 10)
            print(f"  [点击] 发送按钮未出现，等待页面刷新完成（{wait_sec}s）后重试...")
            _safe_wait_with_check(page, wait_sec)

        # ---- 策略 1: Playwright 原生 click ----
        for sel in send_locators:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_enabled(timeout=2000):
                    loc.click(timeout=5000, trial=False)
                    print(f"  [点击] Playwright click 成功: {sel}")
                    return True
            except Exception:
                pass

        # ---- 策略 2: dispatchEvent ----
        try:
            loc = page.locator('kat-button[label="发送"]').first
            if loc.count() > 0:
                loc.dispatch_event('click')
                print(f"  [点击] dispatchEvent click 已触发")
                return True
        except Exception:
            pass

        # ---- 策略 3: JS MouseEvent 序列 ----
        try:
            result = page.evaluate('''() => {
                const kbs = document.querySelectorAll('kat-button');
                for (const k of kbs) {
                    const label = k.getAttribute('label') || '';
                    if ((label === '发送' || label === 'Send') && !k.hasAttribute('disabled')) {
                        const btn = k.shadowRoot
                            ? k.shadowRoot.querySelector('button:not([disabled])')
                            : k;
                        if (btn) {
                            const opts = { bubbles: true, cancelable: true, composed: true };
                            btn.dispatchEvent(new MouseEvent('mousedown', opts));
                            btn.dispatchEvent(new MouseEvent('mouseup', opts));
                            btn.dispatchEvent(new MouseEvent('click', opts));
                            return true;
                        }
                    }
                }
                return false;
            }''')
            if result:
                print(f"  [点击] JS MouseEvent 序列已触发")
                return True
        except Exception:
            pass

        # ---- 策略 4: 兜底 — 点击宿主元素 / 普通 button ----
        try:
            result = page.evaluate('''() => {
                const kbs = document.querySelectorAll('kat-button');
                for (const k of kbs) {
                    const label = k.getAttribute('label') || '';
                    if ((label === '发送' || label === 'Send') && !k.hasAttribute('disabled')) {
                        k.click();
                        return true;
                    }
                }
                for (const b of document.querySelectorAll('button')) {
                    const t = (b.textContent || '').trim();
                    if ((t === '发送' || t === 'Send') && !b.disabled) {
                        b.click();
                        return true;
                    }
                }
                return false;
            }''')
            if result:
                print(f"  [点击] 兜底 click 成功")
                return True
        except Exception:
            pass

        # 本轮未找到按钮 → 检查页面是否仍可交互（排除页面崩溃）
        if not _page_still_alive(page):
            print(f"  [点击] 页面已不可交互，放弃")
            break

    # ---- 全部轮次失败：输出诊断信息 ----
    print(f"  [诊断] 等待后仍未找到发送按钮，输出页面状态：")
    _dump_button_diagnostics(page)
    return False


def _test_confirm_dialog(order: OrderInfo, pdf_path: str) -> bool:
    """
    测试模式：弹窗让开发者确认填写内容后再发送（线程安全）。
    确认 → True，取消 → False。
    """
    result = {"confirmed": False}

    def _dialog(parent):
        dlg = tk.Toplevel(parent) if parent is not None else tk.Tk()
        dlg.title("测试确认 - 发送邮件")
        dlg.update_idletasks()
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"500x300+{(sw-500)//2}+{(sh-300)//2}")
        dlg.transient(parent)

        def _on_close(confirmed):
            result["confirmed"] = confirmed
            dlg.destroy()

        ttk.Label(dlg, text="确认发送邮件？", font=("", 12, "bold")).pack(pady=(15, 5))

        info_frame = ttk.Frame(dlg)
        info_frame.pack(fill="both", padx=20, pady=5)
        ttk.Label(info_frame, text=f"订单编号: {order.order_id}").pack(anchor="w")
        ttk.Label(info_frame, text=f"ASIN: {order.asin}").pack(anchor="w")
        ttk.Label(info_frame, text=f"买家名称: {order.buyer_name}").pack(anchor="w")
        ttk.Label(info_frame, text=f"PDF 文件: {os.path.basename(pdf_path)}").pack(anchor="w")
        ttk.Label(info_frame, text=f"邮件主题: 必要的法律披露信息").pack(anchor="w")

        btn_frame = ttk.Frame(dlg)
        btn_frame.pack(pady=15)
        ttk.Button(btn_frame, text="取消（跳过此订单）",
                   command=lambda: _on_close(False)).pack(side="left", padx=10)
        ttk.Button(btn_frame, text="确认发送",
                   command=lambda: _on_close(True)).pack(side="left", padx=10)

        dlg.focus_force()
        dlg.grab_set()
        dlg.wait_window()
        return result["confirmed"]

    return _run_on_tk_thread(_dialog)


def _verify_send_success(page: Page, order: OrderInfo, timeout: int = 25) -> bool:
    """
    校验邮件是否真正发送成功。

    发送按钮点击后，亚马逊需要时间处理。此函数多策略轮询检测：
    1. 页面出现成功提示文字（如"消息已发送"、"Message sent"）
    2. 页面出现成功横幅 / banner 组件
    3. URL 变化（如从 compose 跳转到 sent 或 conversation 页面）

    注意：按钮变为 disabled 仅表示发送已启动，不代表亚马逊已完成处理。
    过早关闭页面会中断发送，故此函数只接受确定性成功信号。

    返回：True=发送成功，False=超时未检测到成功标识。
    """
    # 先等待最小处理时间（亚马逊至少需要几秒处理发送请求）
    min_wait = 3.0
    print(f"  [校验] 等待亚马逊处理（{min_wait}s 最小等待）...")
    waited = 0.0
    while waited < min_wait:
        _check_stop_global()
        _wait_if_paused_global()
        time.sleep(0.3)
        waited += 0.3

    print(f"  [校验] 开始轮询检测发送结果（最长 {timeout}s）...")
    start_time = time.time()
    check_interval = 1.0
    last_btn_state = "?"
    _overlay_handled = False  # 防止重复触发遮罩恢复流程

    while time.time() - start_time < timeout:
        # 支持暂停/终止
        _check_stop_global()
        _wait_if_paused_global()

        # ---- 遮罩层检测：dispatchEvent 可能触发遮罩而非真实的发送 ----
        # 遮罩出现 = 发送请求失败，需等恢复后重新点击发送
        if _has_loading_overlay(page) and not _overlay_handled:
            print("  [校验] 检测到遮罩层（发送未实际执行），等待恢复后重新点击发送...")
            _overlay_handled = True
            if _wait_contact_page_recover(page):
                print("  [校验] 遮罩已消失，重新点击发送按钮...")
                if _click_send_button(page):
                    print("  [校验] 已重新点击发送，继续校验...")
                    # 重置计时起点，给重新发送留足校验时间
                    start_time = time.time()
                    check_interval = 1.0
                    last_btn_state = "?"
                    continue
                else:
                    print("  [校验] 重新点击发送按钮失败")
                    return False
            else:
                print("  [校验] 遮罩等待超时")
                return False

        try:
            result = page.evaluate('''() => {
                const body = (document.body || document.documentElement).innerText || '';

                // 1. 成功文字（中 / 英 / 德 / 法 / 西 / 意 / 日）
                const successPatterns = [
                    '消息已发送', 'Message sent', '已发送', 'Sent',
                    'Nachricht gesendet', 'Nachricht wurde gesendet',
                    'Message envoyé', 'Message envoyée',
                    'Mensaje enviado', 'Messaggio inviato',
                    'メッセージが送信されました', '送信完了',
                    'Your message has been sent',
                    'has been sent successfully',
                ];
                for (const p of successPatterns) {
                    if (body.includes(p)) return {success: true, reason: 'text:' + p};
                }

                // 2. 发送按钮状态诊断（仅日志，不作为成功依据）
                //    按钮 disabled 只说明发送已启动，不代表亚马逊已完成处理。
                //    过早关闭页面会中断发送，因此必须等待下文确定性信号。
                const kbs = document.querySelectorAll('kat-button');
                let sendBtnState = 'not_found';
                for (const k of kbs) {
                    const label = k.getAttribute('label') || '';
                    if (label === '发送') {
                        if (k.hasAttribute('disabled')) {
                            sendBtnState = 'disabled';
                        } else {
                            let innerDisabled = false;
                            if (k.shadowRoot) {
                                const btn = k.shadowRoot.querySelector('button');
                                if (btn && btn.disabled) innerDisabled = true;
                            }
                            sendBtnState = innerDisabled ? 'disabled' : 'enabled';
                        }
                        break;
                    }
                }
                // 也检查普通 button
                if (sendBtnState === 'not_found') {
                    const buttons = document.querySelectorAll('button');
                    for (const b of buttons) {
                        if ((b.textContent || '').includes('发送')) {
                            sendBtnState = b.disabled ? 'disabled' : 'enabled';
                            break;
                        }
                    }
                }

                // 3. 成功横幅 / banner（Amazon 的 kat-banner / alert 组件）
                const banners = document.querySelectorAll(
                    'kat-banner, [class*="success"], [class*="Success"], '
                    + '[class*="alert-success"], [data-testid="success-banner"], '
                    + '[class*="toast"], [class*="notification"], [role="alert"]'
                );
                for (const b of banners) {
                    const t = (b.textContent || '').trim();
                    if (t && t.length > 2 && t.length < 300) {
                        for (const p of successPatterns) {
                            if (t.includes(p)) return {success: true, reason: 'banner:' + p};
                        }
                    }
                }

                // 4. URL 变化：离开 compose 页面，进入 sent / conversation 页面
                const url = window.location.href || '';
                if (url.includes('/conversation') || url.includes('/thread') || url.includes('/sent')) {
                    return {success: true, reason: 'url:' + url.substring(0, 120)};
                }

                return {success: false, sendBtnState: sendBtnState};
            }''')

            if result and result.get("success"):
                reason = result.get("reason", "?")
                print(f"  [校验] ✓ 发送成功确认: {reason}")
                return True

            # 诊断：每 5 次轮询输出按钮状态
            if result and int((time.time() - start_time) / check_interval) % 5 == 0:
                btn_state = result.get("sendBtnState", "?")
                if btn_state != last_btn_state:
                    print(f"  [校验] 发送按钮状态: {btn_state}")
                    last_btn_state = btn_state

        except Exception as e:
            # 页面可能正在刷新/跳转，evaluate 偶发失败属正常
            print(f"  [校验] 轮询检测异常（继续重试）: {e}")

        time.sleep(check_interval)
        # 渐进式延长检测间隔
        check_interval = min(check_interval + 0.3, 2.0)

    print(f"  [校验] ✗ 超时：未检测到发送成功标识")
    return False


# ============================================================================
# 回访消息与验证
# ============================================================================

def _prompt_unmapped_site_manual(order: OrderInfo) -> bool:
    """
    弹窗提示：当前订单的站点未映射回访消息模板，需操作者手动处理。

    在亚马逊消息页面的对话中手动输入并发送回访消息后，
    点击「已完成手动发送」继续执行下一个订单。
    """
    result = {"action": "skip"}

    def _dialog(parent):
        dlg = tk.Toplevel(parent) if parent is not None else tk.Tk()
        dlg.title("未映射站点 — 需手动处理")
        dlg.update_idletasks()
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"520x300+{(sw - 520) // 2}+{(sh - 300) // 2}")
        dlg.transient(parent)
        dlg.resizable(False, False)

        ttk.Label(dlg, text="⚠ 未映射站点，请手动发送回访消息",
                   font=("", 12, "bold"), foreground="orange").pack(pady=(15, 10))

        info_frame = ttk.Frame(dlg)
        info_frame.pack(fill="x", padx=30, pady=5)
        ttk.Label(info_frame, text=f"订单编号: {order.order_id}").pack(anchor="w")
        ttk.Label(info_frame, text=f"ASIN: {order.asin}").pack(anchor="w")
        ttk.Label(info_frame, text=f"买家名称: {order.buyer_name}").pack(anchor="w")
        ttk.Label(info_frame, text=f"销售站点: {order.sales_channel}（未映射回访消息模板）",
                   foreground="red").pack(anchor="w")

        hint_frame = ttk.Frame(dlg)
        hint_frame.pack(fill="x", padx=30, pady=(10, 5))
        ttk.Label(hint_frame, text="请在浏览器中完成以下操作：",
                   font=("", 10, "bold")).pack(anchor="w")
        ttk.Label(hint_frame, text="1. 在消息页面的对话中输入回访消息",
                   foreground="blue").pack(anchor="w")
        ttk.Label(hint_frame, text="2. 点击发送按钮将消息发出",
                   foreground="blue").pack(anchor="w")
        ttk.Label(hint_frame, text="3. 完成后回到此处点击下方按钮",
                   foreground="blue").pack(anchor="w")

        btn_frame = ttk.Frame(dlg)
        btn_frame.pack(pady=(15, 10))
        ttk.Button(btn_frame, text="跳过（不发送回访）",
                   command=lambda: (_set_action("skip"), dlg.destroy()),
                   width=18).pack(side="left", padx=10)
        ttk.Button(btn_frame, text="已完成手动发送",
                   command=lambda: (_set_action("done"), dlg.destroy()),
                   width=18).pack(side="left", padx=10)

        def _set_action(a):
            result["action"] = a

        dlg.focus_force()
        dlg.grab_set()
        dlg.wait_window()
        return result["action"]

    action = _run_on_tk_thread(_dialog)
    if action == "done":
        print(f"  [OK] 用户已手动完成回访消息发送 -> {order.order_id}")
        return True
    else:
        print(f"  [SKIP] 用户选择跳过回访消息 -> {order.order_id}")
        return True  # PDF 已发送成功，仅跳过回访，不阻断流程


def verify_and_follow_up(
    page: Page,
    order: OrderInfo,
    follow_up_message: str,
    dry_run: bool = True,
    follow_up_messages: dict = None,
    stop_event: threading.Event = None,
) -> bool:
    """
    在消息页面按订单编号搜索，验证邮件是否发送成功，并发送回访消息。

    如果 follow_up_messages 提供了站点→消息映射，则根据订单的 sales_channel
    自动选择对应站点的回访消息；否则使用 follow_up_message 作为默认消息。

    返回：是否在消息页面找到了该订单的对话（说明邮件发送成功）。
    """
    print(f"[STEP] 验证消息 -> 订单: {order.order_id}")

    # 根据站点选择回访消息
    if follow_up_messages is None:
        follow_up_messages = {}
    active_message = get_follow_up_message_for_order(
        follow_up_messages,
        order.sales_channel,
        fallback_message=follow_up_message,
    )
    if order.sales_channel:
        print(f"  [INFO] 销售渠道: {order.sales_channel}")

    # 导航到消息页面
    try:
        page.goto(_get_messages_url(), timeout=20000, wait_until="domcontentloaded")
        random_delay(0.5, 1.0)
        _wait_page_ready(page, "消息页面")
    except Exception as e:
        print(f"[FAIL] 导航到消息页面失败: {e}")
        return False

    # 消息页专用搜索框（注意：不是顶部全局搜索 #sc-search-field）
    # 消息页搜索框 id 为 katal-id-0，placeholder="输入订单编号或电子邮件地址"
    search_selectors = [
        "input[placeholder*='订单编号']",       # 最精确：消息页专用搜索框
        "input[placeholder*='电子邮件地址']",    # 消息页备用
        "#katal-id-0",                          # 消息页搜索框已知 ID
        "input[placeholder*='Search']",
        "input[placeholder*='搜索']",
        "input[type='search']",
    ]

    search_input = safe_find(page, search_selectors, timeout=8000)
    if search_input:
        try:
            search_input.click()
            search_input.fill("")
            random_delay(0.2, 0.5)
            search_input.fill(order.order_id)
            random_delay(0.3, 0.8)
            page.keyboard.press("Enter")
            random_delay(0.5, 1.0)
            _wait_page_ready(page, "消息搜索")
        except Exception as e:
            print(f"[WARN] 搜索订单号失败: {e}")
    else:
        print("[WARN] 找不到消息搜索框")
        return False

    # 验证搜索结果：是否出现了该订单的对话
    # 如果发送过说明书 PDF，消息中必定有该订单的对话记录
    # 消息页从订单页快速跳转而来，加载可能滞后，首次搜索常得到空结果，
    # 因此未找到时每 2s 重新点击搜索（重填订单号+回车），最多重试 5 次
    # （含首次共最多 6 次搜索点击），全部失败才判定验证失败，避免误报。
    found = False
    max_retries = 5  # 首次搜索之外的重试次数上限
    for retry in range(max_retries + 1):  # retry=0 为首次搜索结果检查，1..5 为重试
        try:
            # 在页面中搜索订单号
            found = page.locator(f"text={order.order_id}").count() > 0
        except Exception:
            found = False
        if found:
            break
        if retry >= max_retries:
            break
        # 未找到对话记录：轮询前响应全局停止/暂停，等待 2s 后重新搜索
        _check_stop_global()
        _wait_if_paused_global()
        print(f"  [重试 {retry + 1}/{max_retries}] 未找到对话记录，2s 后重新搜索...")
        time.sleep(2.0)
        try:
            # search_input 是 Playwright locator，每次操作时重新解析当前页面，
            # 可安全跨重试复用，无需重新查找
            search_input.click()
            search_input.fill("")
            search_input.fill(order.order_id)
            page.keyboard.press("Enter")
            random_delay(0.5, 1.0)
            _wait_page_ready(page, "消息搜索重试")
        except Exception as e:
            print(f"[WARN] 重试搜索失败: {e}")
            continue

    if found:
        print(f"[OK] 消息验证成功：订单 {order.order_id} 存在对话记录")

        # 检查是否为未映射站点（多站点模式但当前站点无对应回访消息模板）
        if follow_up_messages and order.sales_channel and not active_message:
            # 未映射站点 → 弹窗提示操作者手动处理
            print(f"  [WARN] 站点 '{order.sales_channel}' 无映射回访消息，需手动处理")
            _prompt_unmapped_site_manual(order)
        elif active_message:
            _send_follow_up_message(page, active_message, dry_run=dry_run, stop_event=stop_event)
        # else: 无回访消息且非多站点模式 → 静默跳过

        return True
    else:
        print(f"[FAIL] 消息验证失败：订单 {order.order_id} 未找到对话记录")
        return False


def _try_reveal_message_input(page: Page) -> bool:
    """
    检测并点击「填写留言」按钮以显示消息输入框。

    部分对话不会直接展示输入框，而是显示一排 kat-button 操作选项：
      - 订单换货消息模板
      - 部分退款消息模板
      - 填写留言          ← 需要点这个
      - 解决案例 (disabled)
      - 举报消息

    点击「填写留言」后输入框才会出现。本函数检测该按钮是否存在，
    存在则点击并等待输入框渲染。
    """
    compose_label_selector = 'kat-button[label="填写留言"]'

    # 检查按钮是否存在
    try:
        loc = page.locator(compose_label_selector).first
        if loc.count() == 0:
            return False  # 按钮不存在，输入框可能已经可见，无需处理
    except Exception:
        return False

    print("  [INFO] 检测到「填写留言」按钮，需点击以显示输入框...")

    # 多策略点击 kat-button（与 _click_send_button 相同的退化链）
    clicked = False

    # 策略 1: Playwright 原生 click
    try:
        loc = page.locator(compose_label_selector).first
        if loc.count() > 0 and loc.is_enabled(timeout=2000):
            loc.click(timeout=5000, trial=False)
            clicked = True
            print("  [OK] Playwright 点击「填写留言」成功")
    except Exception:
        pass

    # 策略 2: dispatchEvent
    if not clicked:
        try:
            loc = page.locator(compose_label_selector).first
            if loc.count() > 0:
                loc.dispatch_event("click")
                clicked = True
                print("  [OK] dispatchEvent 点击「填写留言」成功")
        except Exception:
            pass

    # 策略 3: JS 点击 kat-button 的 shadow DOM（由内到外）
    if not clicked:
        try:
            result = page.evaluate("""() => {
                const kbs = document.querySelectorAll('kat-button');
                for (const k of kbs) {
                    const label = k.getAttribute('label') || '';
                    if (label === '填写留言' && !k.hasAttribute('disabled')) {
                        const btn = k.shadowRoot
                            ? k.shadowRoot.querySelector('button:not([disabled])')
                            : k;
                        if (btn) {
                            const opts = { bubbles: true, cancelable: true, composed: true };
                            btn.dispatchEvent(new MouseEvent('mousedown', opts));
                            btn.dispatchEvent(new MouseEvent('mouseup', opts));
                            btn.dispatchEvent(new MouseEvent('click', opts));
                            return true;
                        }
                    }
                }
                return false;
            }""")
            if result:
                clicked = True
                print("  [OK] JS MouseEvent 点击「填写留言」成功")
        except Exception:
            pass

    # 策略 4: 兜底 — 直接 click 宿主元素
    if not clicked:
        try:
            result = page.evaluate("""() => {
                const kbs = document.querySelectorAll('kat-button');
                for (const k of kbs) {
                    const label = k.getAttribute('label') || '';
                    if (label === '填写留言' && !k.hasAttribute('disabled')) {
                        k.click();
                        return true;
                    }
                }
                return false;
            }""")
            if result:
                clicked = True
                print("  [OK] 兜底 click「填写留言」成功")
        except Exception:
            pass

    if not clicked:
        print("  [WARN] 未能点击「填写留言」按钮")
        return False

    # 等待输入框渲染
    print("  [INFO] 等待输入框渲染...")
    for _ in range(15):  # 最多等 15 × 0.5s = 7.5s
        _check_stop_global()
        _wait_if_paused_global()
        try:
            for sel in ["textarea", "[contenteditable='true']", "[role='textbox']"]:
                if page.locator(sel).first.count() > 0:
                    element = page.locator(sel).first
                    if element.is_visible(timeout=500):
                        print("  [OK] 输入框已就绪")
                        return True
        except Exception:
            pass
        time.sleep(0.5)

    print("  [WARN] 等待输入框渲染超时，继续尝试...")
    return True  # 已点击按钮，即使超时也让调用方继续尝试


def _send_follow_up_message(page: Page, message: str, dry_run: bool = False,
                           stop_event: threading.Event = None) -> bool:
    """
    在已打开的对话中发送回访消息。
    干跑模式：填入消息后通过 stop_event 触发优雅终止（不点击发送按钮）。
    """
    print("[INFO] 发送回访消息...")
    random_delay(0.5, 1)

    # ---- 前置步骤：有些对话不会直接显示输入框，而是显示一排操作按钮 ----
    # ---- 需要先点击「填写留言」按钮才会出现输入框 ----
    _try_reveal_message_input(page)

    # 找到消息输入框（仅匹配消息编辑区元素，排除页面顶部全局搜索框 #sc-search-field）
    msg_input = safe_find(page, [
        "textarea",
        "[contenteditable='true']",
        "[role='textbox']",
    ], timeout=5000)

    if msg_input:
        try:
            msg_input.click()
            msg_input.fill(message)
            random_delay(2, 2)

            # 干跑模式：消息已填入输入框，通过 stop_event 触发优雅终止
            if dry_run:
                print("[DRY-RUN] 回访消息已填入输入框，程序停止（不点击发送）")
                print("[DRY-RUN] 请在浏览器中检查消息内容，确认无误后手动发送或关闭页面")
                print("[DRY-RUN] ========== 程序已停止 ==========")
                if stop_event is not None:
                    stop_event.set()
                raise RuntimeError("干跑模式：回访消息已填入，程序停止")

            # 点击发送（复用统一的 kat-button 点击函数）
            send_clicked = _click_send_button(page)
            if not send_clicked:
                print("[WARN] 回访消息发送按钮点击可能失败")
            print("[OK] 回访消息已发送")
            return True
        except Exception as e:
            print(f"[FAIL] 发送回访消息失败: {e}")
    else:
        print("[WARN] 找不到消息输入框")

    return False


# ============================================================================
# 失败记录导出
# ============================================================================

def export_failed_records(records: list[FailedRecord]) -> str:
    """
    导出失败记录为 CSV 文件，返回文件路径。
    """
    if not records:
        return ""

    filepath = OUTPUT_DIR / f"失败记录_{timestamp_str()}.csv"
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["ASIN", "订单编号", "买家名称", "失败原因"])
        for r in records:
            writer.writerow([r.asin, r.order_id, r.buyer_name, r.reason])

    print(f"[INFO] 失败记录已导出: {filepath}")
    return str(filepath)


def show_failure_summary(
    records: list[FailedRecord],
    csv_path: str = "",
    total_processed: int = 0
):
    """
    弹窗展示失败汇总信息（线程安全）。
    """
    def _dialog(parent):
        dlg = tk.Toplevel(parent) if parent is not None else tk.Tk()
        dlg.title("执行结果汇总")
        dlg.update_idletasks()
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"550x400+{(sw-550)//2}+{(sh-400)//2}")
        dlg.transient(parent)

        ttk.Label(dlg, text="批量发送执行完毕", font=("", 12, "bold")).pack(pady=(15, 5))

        success = total_processed - len(records)
        summary = f"总处理: {total_processed} | 成功: {success} | 失败: {len(records)}"
        ttk.Label(dlg, text=summary, foreground="blue").pack()

        if records:
            ttk.Label(dlg, text="\n失败详情:", font=("", 10, "bold")).pack(anchor="w", padx=20)
            tree_frame = ttk.Frame(dlg)
            tree_frame.pack(fill="both", expand=True, padx=20, pady=5)

            tree = ttk.Treeview(tree_frame, columns=("ASIN", "订单号", "买家", "原因"),
                                show="headings", height=8)
            tree.heading("ASIN", text="ASIN")
            tree.heading("订单号", text="订单编号")
            tree.heading("买家", text="买家名称")
            tree.heading("原因", text="失败原因")
            tree.column("ASIN", width=100)
            tree.column("订单号", width=140)
            tree.column("买家", width=100)
            tree.column("原因", width=150)
            for r in records:
                tree.insert("", "end", values=(r.asin, r.order_id, r.buyer_name, r.reason))
            tree.pack(fill="both", expand=True)

        if csv_path:
            ttk.Label(dlg, text=f"失败记录已保存至: {csv_path}").pack(pady=(5, 0))

        ttk.Button(dlg, text="关闭", command=dlg.destroy).pack(pady=(10, 15))
        dlg.focus_force()
        dlg.grab_set()
        dlg.wait_window()

    _run_on_tk_thread(_dialog)


# ============================================================================
# 主流程编排
# ============================================================================

# 模块级事件，供 random_delay 等函数在不改签名的情况下响应暂停/终止
_global_stop: Optional[threading.Event] = None
_global_pause: Optional[threading.Event] = None


def _set_global_events(stop: threading.Event, pause: threading.Event):
    global _global_stop, _global_pause
    _global_stop = stop
    _global_pause = pause


def _check_stop_global():
    """检查全局终止标志（供 random_delay 等使用）。"""
    if _global_stop and _global_stop.is_set():
        raise RuntimeError("用户终止任务")


def _wait_if_paused_global():
    """检查全局暂停标志（供 random_delay 等使用）。"""
    while _global_pause and _global_pause.is_set():
        if _global_stop and _global_stop.is_set():
            raise RuntimeError("用户终止任务")
        time.sleep(0.2)


def _check_stop(stop_event: threading.Event):
    """检查是否需要终止。如果需要终止，raise RuntimeError。"""
    if stop_event.is_set():
        raise RuntimeError("用户终止任务")


def _wait_if_paused(pause_event: threading.Event, stop_event: threading.Event):
    """如果暂停中，阻塞等待继续或终止。"""
    while pause_event.is_set():
        time.sleep(0.2)
        if stop_event.is_set():
            raise RuntimeError("用户终止任务")


def _update_status(target, **kwargs):
    """安全更新状态（判空 + 异常保护）。

    接受 StatusWindow（旧）或 StatusHolder（新），两者都有 .status 属性。
    """
    if target is None:
        return
    try:
        for k, v in kwargs.items():
            setattr(target.status, k, v)
    except Exception:
        pass


def run_task(
    config: TaskConfig,
    test_mode: bool = True,
    stop_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
    status_holder=None,
    skip_launch: bool = False,
):
    """
    执行完整的批量发送任务（线程安全版本）。
    skip_launch=True 时跳过 SuperBrowser 进程启动（双店铺并发由主线程统一启动）。

    通过 stop_event/pause_event 支持暂停和终止；
    通过 status_holder (StatusHolder 或 StatusWindow) 实时更新运行状态。
    """
    if stop_event is None:
        stop_event = threading.Event()
    if pause_event is None:
        pause_event = threading.Event()

    # 设置全局事件，让 random_delay 等底层函数也能响应暂停/终止
    _set_global_events(stop_event, pause_event)

    sh = status_holder
    _update_status(sh, state=RunState.IDLE)

    print("=" * 60)
    print("  亚马逊批量发送产品说明书邮件")
    print(f"  启动时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)
    print(f"\n配置: 店铺={config.store_name}, ASIN={config.asins}")
    print(f"日期: {config.start_date} ~ {config.end_date}")
    print(f"PDF: {config.pdf_path}")
    print(f"模式: {'干跑(邮件正常发送，回访前停止)' if config.dry_run else '正式运行'}")
    print()

    browser = None
    playwright = None
    failed_records: list[FailedRecord] = []
    total_processed = 0

    try:
        def _fail_check():
            _check_stop(stop_event)
            _wait_if_paused(pause_event, stop_event)

        # ---- [阶段 1/5] 启动紫鸟 + 通过 API 打开店铺 ----
        _fail_check()
        _update_status(sh, state=RunState.LAUNCHING, message="启动紫鸟 (WebDriver模式)...")
        print()
        print("=" * 40)
        print("[阶段 1/5] 启动紫鸟 -> API 打开店铺")
        print("=" * 40)

        debugging_port = open_store_via_api(config, stop_event=stop_event, skip_launch=skip_launch)
        print(f"[OK] 店铺浏览器 CDP 端口: {debugging_port}")

        # ---- [阶段 2/5] CDP 连接店铺浏览器 ----
        _fail_check()
        _update_status(sh, state=RunState.CONNECTING, message="连接店铺浏览器 CDP...")
        print()
        print("=" * 40)
        print("[阶段 2/5] CDP 连接店铺浏览器")
        print("=" * 40)

        playwright, browser, context, page = connect_to_store_cdp(debugging_port)
        print(f"[INFO] CDP 连接成功，当前页面: {page.url}")

        # 根据所选站点设置线程局部 URL（并发双店铺安全）
        _sc_url = get_seller_central_url(config.marketplace)
        _url_store.seller_central = _sc_url
        _url_store.orders_page = get_orders_page_url(config.marketplace)
        _url_store.messages_page = get_messages_page_url(config.marketplace)
        if config.marketplace:
            print(f"[INFO] 目标站点: {config.marketplace} → {_sc_url}")

        # 紫鸟启动后通常是空白页，先导航到亚马逊
        if "sellercentral" not in page.url:
            print("[STEP] 导航到亚马逊卖家后台...")
            try:
                page.goto(_sc_url, timeout=30000, wait_until="domcontentloaded")
                print(f"[OK] 已导航到: {page.url}")
            except Exception as e:
                print(f"[WARN] 导航超时: {e}，继续检查登录状态...")

        # ---- [阶段 3/5] 登录亚马逊 ----
        _fail_check()
        _update_status(sh, state=RunState.LOGGING_IN, message="检查亚马逊登录...")
        print("\n" + "=" * 40)
        print("[阶段 3/5] 检查亚马逊登录状态")
        print("=" * 40)

        if not handle_login(page):
            if "sellercentral" not in page.url:
                raise RuntimeError("登录失败，无法进入卖家后台")

        _fail_check()
        if not validate_store_name_with_dialog(page, config.store_name):
            raise RuntimeError("店铺名称验证失败，用户终止任务")

        # ---- [阶段 3.5/5] 站点检测与切换 (V2 account-switcher) ----
        if config.marketplace:
            _fail_check()
            _update_status(sh, state=RunState.LOGGING_IN,
                           message=f"检测/切换站点 → {config.marketplace}...")
            print("\n" + "=" * 40)
            print(f"[阶段 3.5/5] 站点切换 (V2 account-switcher) → 目标: {config.marketplace}")
            print("=" * 40)

            # V2 switch_to_marketplace：导航到 account-switcher 全页 → 扫描条目 →
            #   匹配目标站点 → 点击确认 → OTP/MFA 重试循环（最多2轮）
            # 比 V1 域名直跳更稳定，不易触发额外登录验证
            switched = switch_to_marketplace(
                page, config.marketplace,
                login_fn=lambda p: quick_login(p),
            )
            if not switched:
                print(f"[WARN] V2 站点切换失败，尝试在当前位置继续...")
                _prompt_manual_intervention(
                    f"站点切换失败\n\n"
                    f"目标站点: {config.marketplace}\n\n"
                    f"请在浏览器中手动切换到 {config.marketplace} 站点后点击下方按钮继续。"
                )
            else:
                print(f"[OK] V2 站点已切换到: {config.marketplace}")
                # 切换后重新验证店铺名称
                _fail_check()
                if not validate_store_name_with_dialog(page, config.store_name):
                    raise RuntimeError("站点切换后店铺名称验证失败，用户终止任务")
            print("=" * 40)

        # 加载历史已处理订单（防重复发送）
        processed_order_ids: set[str] = load_processed_orders(config.store_name)
        skipped_history_count = 0

        # ---- [阶段 4/5] 导航到订单页 → 固化日期参数（并入每个 ASIN 的搜索 URL，不单独跳日期页）----
        _fail_check()
        _update_status(sh, state=RunState.SEARCHING,
                       asin_total=len(config.asins), asin_index=0,
                       message="导航到订单管理页...")
        print("\n" + "=" * 40)
        print("[阶段 4/5] 处理订单")
        print("=" * 40)

        if not navigate_to_orders(page):
            raise RuntimeError("导航到订单页面失败")

        # 防御检查：导航可能触发登录重定向
        _ensure_logged_in(page)

        # 固化日期范围参数：不再单独跳转日期设置页，日期范围直接并入
        # 后续每个 ASIN 的搜索 URL（search_asin 一次 goto 同时带全 q/qt/date-range）
        _date_range_param = _build_date_range_param(config.start_date, config.end_date)

        # ---- [阶段 4.5/5] 逐个 ASIN 处理 ----
        for idx, asin in enumerate(config.asins, 1):
            _fail_check()
            _update_status(sh, state=RunState.SEARCHING,
                           current_asin=asin, asin_index=idx,
                           message=f"搜索 ASIN: {asin}")
            print(f"\n--- ASIN [{idx}/{len(config.asins)}]: {asin} ---")

            # 搜索 ASIN（通过 URL 参数，不会重复刷日期页）
            if not search_asin(page, asin, date_range=_date_range_param):
                failed_records.append(FailedRecord(asin=asin, reason="ASIN 搜索失败"))
                continue

            # 防御检查：搜索页面跳转可能触发登录验证或站点切换
            _ensure_logged_in(page)

            orders = extract_paid_orders(page, asin)

            if not orders:
                print(f"[INFO] ASIN {asin} 没有符合条件的订单，跳过")
                continue

            # 逐个处理订单
            for oi, order in enumerate(orders, 1):
                _fail_check()

                if order.order_id in processed_order_ids:
                    print(f"\n  >> 跳过已处理订单: {order.order_id}")
                    skipped_history_count += 1
                    continue

                total_processed += 1
                _update_status(
                    sh, state=RunState.SENDING,
                    current_asin=asin, current_order_id=order.order_id,
                    asin_index=idx, order_index=oi, order_total=len(orders),
                    success_count=total_processed - len(failed_records),
                    fail_count=len(failed_records),
                )
                print(f"\n  >> 处理订单 [{oi}/{len(orders)}]: {order.order_id}")

                # 回跳该订单所在分页：提取结束后浏览器停在最后一页，
                # 且回访验证会把主 tab 导航到消息页；点击买家名称前
                # 必须回到订单行所在页（页面刷新后重跑懒加载等待）
                _goto_order_page(page, asin, _date_range_param, order.page_num)
                random_delay(0.5, 1)

                # 防御检查：点击买家名称前确保页面正常（防止订单页跳转触发登录）
                if not _ensure_logged_in(page):
                    failed_records.append(FailedRecord(
                        asin=asin, order_id=order.order_id,
                        buyer_name=order.buyer_name,
                        reason="登录验证失败，页面不在卖家后台"))
                    continue

                # 发送邮件（内部会点击买家名称→联系页面→操作→返回）
                _update_status(sh, state=RunState.SENDING,
                               current_order_id=order.order_id,
                               message=f"发送邮件 -> {order.order_id}")
                email_sent = send_email_with_pdf(
                    page, order, config.pdf_path,
                    test_mode=test_mode, dry_run=config.dry_run
                )

                if not email_sent:
                    failed_records.append(FailedRecord(
                        asin=asin, order_id=order.order_id,
                        buyer_name=order.buyer_name,
                        reason="PDF 邮件发送失败或被跳过"))
                    _update_status(sh, fail_count=len(failed_records))
                    continue

                # 发送成功 → 持久化记录，防止后续重复发送
                processed_order_ids.add(order.order_id)
                save_processed_order(order.order_id, config.store_name)

                # 验证消息
                _update_status(sh, state=RunState.VERIFYING,
                               message=f"验证消息 -> {order.order_id}")
                verified = verify_and_follow_up(
                    page, order, config.follow_up_message,
                    dry_run=config.dry_run,
                    follow_up_messages=config.follow_up_messages,
                    stop_event=stop_event,
                )
                if not verified:
                    failed_records.append(FailedRecord(
                        asin=asin, order_id=order.order_id,
                        buyer_name=order.buyer_name,
                        reason="消息验证失败：未找到对话记录"))
                    _update_status(sh, fail_count=len(failed_records))
                else:
                    _update_status(sh, success_count=total_processed - len(failed_records))

                # 下一条订单的处理入口已改为回跳其所在分页
                # （见循环顶部 _goto_order_page），此处不再回第 1 页

        # ---- [阶段 5/5] 结果汇总 ----
        _fail_check()
        _update_status(sh, state=RunState.FINISHED,
                       success_count=total_processed - len(failed_records),
                       fail_count=len(failed_records),
                       message="任务完成")
        print("\n" + "=" * 40)
        print("[阶段 5/5] 结果汇总")
        print("=" * 40)

        success_count = total_processed - len(failed_records)
        print(f"\n总处理订单: {total_processed}")
        print(f"成功: {success_count}")
        print(f"失败: {len(failed_records)}")
        if skipped_history_count > 0:
            print(f"跳过(历史已处理): {skipped_history_count}")

        csv_path = export_failed_records(failed_records)
        show_failure_summary(failed_records, csv_path, total_processed)

    except RuntimeError as e:
        if "终止" in str(e):
            _update_status(sh, state=RunState.STOPPED, message="任务已终止")
            print(f"\n[STOPPED] {e}")
        else:
            _update_status(sh, state=RunState.ERROR, message=str(e))
            print(f"\n[ERROR] {e}")
            if failed_records:
                csv_path = export_failed_records(failed_records)
                show_failure_summary(failed_records, csv_path, total_processed)
    except Exception as e:
        import traceback
        traceback.print_exc()
        _update_status(sh, state=RunState.ERROR, message=str(e)[:80])
        print(f"\n[ERROR] 执行异常: {e}")
        if failed_records:
            csv_path = export_failed_records(failed_records)
            show_failure_summary(failed_records, csv_path, total_processed)

    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if playwright:
            try:
                playwright.stop()
            except Exception:
                pass

    print(f"\n{'=' * 60}")
    print(f"  执行完成: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'=' * 60}")


# ============================================================================
# 程序入口
# ============================================================================

def main():
    """主入口：显示统一窗口，内部管理输入→执行→返回→再执行的完整生命周期。"""
    window = InputDialog()
    window.show()
    print("程序退出")


if __name__ == "__main__":
    main()
