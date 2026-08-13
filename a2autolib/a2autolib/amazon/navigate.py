#!/usr/bin/env python3
"""
导航状态机模块
==============
亚马逊卖家后台导航调度器，自动检测并处理中间状态页面。
每轮检测页面状态 → 分发到对应 handler → 最多3轮。
"""

import re
import time
from urllib.parse import unquote

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

from .states import PageState, detect_page_state
from .delays import page_loaded_delay, between_actions_delay
from .constants import (
    DOMAIN_TO_COUNTRY, COUNTRY_NAME_ALIASES,
    ACCOUNT_SWITCHER_LABEL, ACCOUNT_SWITCHER_BUTTON,
    ACCOUNT_SWITCHER_CONFIRM,
)

LONG_TIMEOUT = 60000
SHORT_TIMEOUT = 5000
MAX_ROUNDS = 3


@staticmethod
def _country_label_matches(label_text: str, candidates: list) -> bool:
    """
    检查市场条目标签是否匹配目标国家。
    使用词边界正则匹配，防止短字符串误匹配（如 "US" 误匹配 "Australia"）。
    """
    for name in candidates:
        try:
            if re.search(r'\b' + re.escape(name) + r'\b', label_text, re.IGNORECASE):
                return True
        except Exception:
            if name.lower() in label_text.lower():
                return True
    return False


def navigate_to_target(page: Page, target_url: str, lang: str = "",
                       handle_site_login_fn=None) -> bool:
    """
    导航到目标 URL，自动检测并处理中间状态。

    最多 3 轮调度循环，返回 True 表示已到达卖家后台。

    参数:
        page: Playwright Page
        target_url: 目标卖家后台 URL
        lang: 语言参数
        handle_site_login_fn: 外部提供的站点登录回调函数
    """
    for round_num in range(1, MAX_ROUNDS + 1):
        if round_num == 1:
            print(f"  [navigate] goto: {target_url[:100]}")
            try:
                page.goto(target_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
                page_loaded_delay()
            except Exception as e:
                print(f"  [navigate] goto 失败: {e}")
                return False

        state = detect_page_state(page)
        current_url = page.url.lower()
        print(f"  [navigate] 第{round_num}轮检测: state={state.value}, url={current_url[:100]}")

        if state == PageState.SELLER_CENTRAL:
            print(f"  [navigate] ✓ 已到达卖家后台")
            return True

        is_last_round = round_num >= MAX_ROUNDS
        if is_last_round and state not in (PageState.ACCOUNT_SWITCHER, PageState.ACCOUNT_CHOOSER):
            print(f"  [navigate] ✗ {MAX_ROUNDS} 轮后仍在状态 {state.value}，放弃")
            return False

        print(f"  [navigate] 状态 {state.value} → 调用 handler")
        handled = False

        if state == PageState.ACCOUNT_SWITCHER:
            handled = _handle_account_switcher(page, current_url, target_url)
        elif state == PageState.ACCOUNT_CHOOSER:
            handled = _handle_account_chooser(page)
        elif state in (PageState.SIGNIN, PageState.MFA, PageState.REGISTRATION_LANDING, PageState.WELCOME_PAGE):
            if handle_site_login_fn:
                handled = handle_site_login_fn(page, lang)
            else:
                print(f"  [navigate] 无登录处理器，放弃")
                return False

        if handled:
            print(f"  [navigate] handler 处理完成，继续下一轮")
            if is_last_round:
                new_state = detect_page_state(page)
                if new_state == PageState.SELLER_CENTRAL:
                    print(f"  [navigate] ✓ 最后一轮 handler 后已到达卖家后台")
                    return True
        else:
            print(f"  [navigate] handler 处理失败，继续下一轮")

    return False


def _handle_account_switcher(page: Page, current_url: str, target_url: str = "") -> bool:
    """
    处理账户选择页。

    策略:
        1. 从 URL 解析域名 → 目标国家 → 在当前页精确匹配市场条目
        2. 降级到 .com 统一市场选择页
        3. 坚决不盲点第一个条目（可能是分组折叠/展开 toggle）
    """
    print(f"  [navigate] 检测到账户选择页（已认证），尝试跳过...")

    # Step 0: 确定目标国家（按域名长度降序，防止 .com 短路 .com.mx）
    target_country = ""
    for url_src in [target_url, current_url]:
        if target_country or not url_src:
            continue
        url_lower = url_src.lower()
        for domain, country in sorted(DOMAIN_TO_COUNTRY.items(), key=lambda x: -len(x[0])):
            if domain in url_lower:
                target_country = country
                break

    if target_country:
        print(f"  [navigate] 目标国家: {target_country}")

    # Step 1: 多选择器查找市场条目
    button_selectors = [
        ACCOUNT_SWITCHER_BUTTON,
        "kat-button.full-page-account-switcher-account-details",
        "[data-test-id='switchableAccounts'] a[role='button']",
    ]
    label_selectors = [
        ACCOUNT_SWITCHER_LABEL,
        "kat-button.full-page-account-switcher-account-details span",
        "button.full-page-account-switcher-account-details span",
    ]

    market_buttons = None
    for btn_sel in button_selectors:
        try:
            btns = page.locator(btn_sel)
            if btns.count() > 0:
                market_buttons = btns
                break
        except Exception:
            continue

    # Step 2: 精确匹配目标国家
    if market_buttons and market_buttons.count() > 0 and target_country:
        btn_count = market_buttons.count()
        print(f"  [navigate] 当前页找到 {btn_count} 个市场条目，查找 '{target_country}'...")
        candidates = [target_country] + COUNTRY_NAME_ALIASES.get(target_country, [])

        for i in range(btn_count):
            try:
                btn = market_buttons.nth(i)
                label_text = ""
                for label_sel in label_selectors:
                    try:
                        lbl = btn.locator(label_sel)
                        if lbl.count() > 0:
                            label_text = lbl.inner_text(timeout=3000).strip()
                            if label_text:
                                break
                    except Exception:
                        continue
                if not label_text:
                    try:
                        label_text = btn.inner_text(timeout=3000).strip()
                    except Exception:
                        pass
                if not label_text:
                    continue

                if _country_label_matches(label_text, candidates):
                    print(f"  [navigate] 选择市场: {label_text}")
                    btn.click(timeout=SHORT_TIMEOUT)
                    between_actions_delay()
                    # 点击确认
                    for confirm_sel in [
                        "kat-button[data-test='confirm-selection']",
                        "button:has-text('Select account')",
                        "button:has-text('选择账户')",
                        "kat-button:has-text('选择账户')",
                    ]:
                        try:
                            c = page.locator(confirm_sel).first
                            if c.count() > 0 and c.is_visible(timeout=2000):
                                c.click(timeout=SHORT_TIMEOUT)
                                print(f"  [navigate] 已点击确认: {confirm_sel}")
                                time.sleep(3)
                                return True
                        except Exception:
                            continue
                    return True
            except Exception:
                continue

        # 输出可用条目辅助排查
        available = []
        for j in range(min(btn_count, 20)):
            try:
                txt = market_buttons.nth(j).inner_text(timeout=2000).strip()
                available.append(txt.split("\n")[0][:40])
            except Exception:
                available.append("(error)")
        print(f"  [navigate] 未找到 '{target_country}'，可用条目: {available}")

    # Step 3: 降级 — 导航到 .com 统一市场选择页
    print(f"  [navigate] 降级到 .com 市场选择页...")
    try:
        page.goto(
            "https://sellercentral.amazon.com/account-switcher/default/merchantMarketplace",
            timeout=LONG_TIMEOUT, wait_until="domcontentloaded",
        )
        page_loaded_delay()
        new_state = detect_page_state(page)
        if new_state == PageState.SELLER_CENTRAL:
            return True
        elif new_state in (PageState.SIGNIN, PageState.MFA):
            print(f"  [navigate] 跳转触发 {new_state.value} 认证，交由状态机处理")
            return False
    except Exception as e:
        print(f"  [navigate] .com 选择页跳转失败: {e}")

    return False


def _handle_account_chooser(page: Page) -> bool:
    """
    处理 Switch accounts 页面（signin URL 但内容是账户列表）。
    点击第一个可用账户 → 进入密码登录页。
    """
    print(f"  [navigate] 检测到 Switch accounts 页面，选择第一个可用账户...")

    try:
        btn = page.locator("a[data-name='switch_account_request']").first
        if btn.count() > 0 and btn.is_visible(timeout=3000):
            btn.click(timeout=SHORT_TIMEOUT)
            print(f"  [navigate] 已点击 'switch_account_request'")
            time.sleep(3)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            return True
    except Exception as e:
        print(f"  [navigate] switch_account_request 点击失败: {e}")

    try:
        account_btn = page.locator(".cvf-account-switcher a[role='button']").first
        if account_btn.count() > 0 and account_btn.is_visible(timeout=3000):
            account_btn.click(timeout=SHORT_TIMEOUT)
            print(f"  [navigate] 已点击账户按钮")
            time.sleep(3)
            return True
    except Exception as e:
        print(f"  [navigate] 账户按钮点击失败: {e}")

    return False
