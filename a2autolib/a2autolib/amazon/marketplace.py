#!/usr/bin/env python3
"""
市场检测与切换模块
==================
检测当前亚马逊卖家后台的市场（国家），并在必要时切换到目标市场。
"""

import time
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

from .states import PageState, detect_page_state
from .delays import page_loaded_delay, between_actions_delay
from .constants import (
    CURRENT_MARKET_SELECTOR,
    ACCOUNT_SWITCHER_LABEL,
    ACCOUNT_SWITCHER_BUTTON,
    COUNTRY_NAME_ALIASES,
)
from .login import LoginHandler

LONG_TIMEOUT = 60000
SHORT_TIMEOUT = 5000


def detect_current_marketplace(page: Page) -> str:
    """
    从首页站点选择元素读取当前显示的市场名称。

    返回如 "美国"、"德国"、"比利时" 等，失败返回空字符串。
    """
    try:
        el = page.locator(CURRENT_MARKET_SELECTOR).first
        if el.count() > 0:
            text = el.inner_text(timeout=SHORT_TIMEOUT).strip()
            print(f"  [collector] 检测到当前市场: {text}")
            return text
    except Exception as e:
        print(f"  [collector] 读取当前市场失败: {e}")
    return ""


def switch_marketplace(page: Page, target_country: str, domain: str,
                       login_handler_fn=None) -> bool:
    """
    通过账户选择页面切换到目标市场。

    流程:
        1. 导航到 .com/account-switcher/default/merchantMarketplace
        2. 在列表中查找目标国家的按钮并点击
        3. 点击"选择账户"确认
        4. 等待跳转回 /home 页面

    返回 True 表示切换成功。
    """
    switcher_url = "https://sellercentral.amazon.com/account-switcher/default/merchantMarketplace"
    print(f"  [collector] 打开账户选择页: {switcher_url}（via .com）")

    try:
        page.goto(switcher_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
        page_loaded_delay()
    except Exception as e:
        print(f"  [collector] 账户选择页加载失败: {e}")
        return False

    # 检查登录拦截
    current_url = page.url.lower()
    if "signin" in current_url:
        print(f"  [collector] 账户选择页触发登录验证，处理中...")
        if login_handler_fn:
            login_ok = login_handler_fn(page)
            if not login_ok:
                return False
            try:
                page.goto(switcher_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
                page_loaded_delay()
            except Exception:
                return False
        else:
            handler = LoginHandler(page)
            if not handler.handle():
                return False

    # 等待列表加载
    try:
        page.wait_for_selector(ACCOUNT_SWITCHER_LABEL, timeout=LONG_TIMEOUT)
    except PlaywrightTimeout:
        print("  [collector] 账户列表未加载")
        return False

    # 遍历按钮，找到匹配目标国家的条目
    buttons = page.locator(ACCOUNT_SWITCHER_BUTTON)
    btn_count = buttons.count()
    print(f"  [collector] 账户列表共 {btn_count} 个条目")

    candidates = [target_country] + COUNTRY_NAME_ALIASES.get(target_country, [])
    found = False

    for i in range(btn_count):
        try:
            btn = buttons.nth(i)
            label = btn.locator(ACCOUNT_SWITCHER_LABEL)
            if label.count() == 0:
                continue
            text = label.inner_text(timeout=SHORT_TIMEOUT).strip()

            from .navigate import _country_label_matches
            if _country_label_matches(text, candidates):
                print(f"  [collector] 选择市场: {text}")
                btn.click(timeout=SHORT_TIMEOUT)
                found = True
                break
        except Exception:
            continue

    if not found:
        # 列出可用标签辅助排查
        available = []
        for j in range(min(btn_count, 20)):
            try:
                lbl = buttons.nth(j).locator(ACCOUNT_SWITCHER_LABEL)
                if lbl.count() > 0:
                    available.append(lbl.inner_text(timeout=2000).strip())
            except Exception:
                pass
        print(f"  [collector] 未在市场列表中找到 '{target_country}'，可用: {available}")
        # 切换失败后返回原站点首页
        home_url = f"https://{domain}/home"
        print(f"  [collector] 切换失败，尝试返回首页: {home_url}")
        try:
            page.goto(home_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
            page_loaded_delay()
        except Exception:
            pass
        return False

    # 点击确认按钮
    between_actions_delay()
    for confirm_sel in [
        "kat-button[data-test='confirm-selection']",
        "button:has-text('Select account')",
        "button:has-text('选择账户')",
        "button:has-text('Confirm')",
    ]:
        try:
            confirm_btn = page.locator(confirm_sel).first
            if confirm_btn.count() > 0 and confirm_btn.is_visible(timeout=2000):
                confirm_btn.click(timeout=SHORT_TIMEOUT)
                print(f"  [collector] 已点击确认: {confirm_sel}")
                time.sleep(3)
                break
        except Exception:
            continue

    # 等待跳转
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    time.sleep(3)

    current_url = page.url.lower()
    if "home" in current_url or "amazonsell" in current_url:
        print("  [collector] 已跳转回首页")
        return True

    print(f"  [collector] 切换后 URL: {current_url[:100]}")
    return True


def market_matches(detected: str, expected: str) -> bool:
    """
    使用双向别名匹配检查市场名是否一致。

    例如 detected="Netherlands" expected="荷兰" → True
    """
    expected_aliases = [expected] + COUNTRY_NAME_ALIASES.get(expected, [])
    if detected in expected_aliases:
        return True

    for cn_name, aliases in COUNTRY_NAME_ALIASES.items():
        if cn_name == expected or cn_name in expected_aliases:
            if detected in aliases or detected == cn_name:
                return True

    # 降级：检测英文别名
    if detected.lower() == expected.lower():
        return True
    for alias in expected_aliases:
        if detected.lower() == alias.lower():
            return True

    return False
