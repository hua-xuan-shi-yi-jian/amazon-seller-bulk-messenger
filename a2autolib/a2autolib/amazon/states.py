#!/usr/bin/env python3
"""
页面状态检测模块
================
根据 URL + DOM 检测当前页面状态（卖家后台/登录/MFA/账户选择等）。
"""

import enum
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout


class PageState(enum.Enum):
    """页面状态枚举 — URL 模式匹配为第一判断依据，DOM 检测为辅助。"""
    SELLER_CENTRAL = "seller_central"        # 正常卖家后台（/home, /, /amazonsell/business）
    SIGNIN = "signin"                        # 登录页 /ap/signin
    MFA = "mfa"                              # 多因素认证 /ap/mfa
    ACCOUNT_SWITCHER = "account_switcher"    # 账户选择页 /account-switcher
    ACCOUNT_CHOOSER = "account_chooser"      # Switch accounts 页（signin URL 但内容为账户列表）
    REGISTRATION_LANDING = "registration"    # 注册落地页
    WELCOME_PAGE = "welcome"                 # Welcome 页（header 含登录链接）


# URL 模式常量
URL_PATTERNS = {
    PageState.SIGNIN: ["/ap/signin"],
    PageState.MFA: ["/ap/mfa"],
    PageState.ACCOUNT_SWITCHER: ["/account-switcher/"],
}

# 注册落地页 title 匹配模式（多语言）
REGISTRATION_TITLE_PATTERNS = [
    "selling on amazon", "卖家平台", "verkäufer", "werden sie",
    "registrieren", "register to start", "diventa",
]


def detect_page_state(page: Page) -> PageState:
    """
    根据当前 URL + DOM 检测页面状态。

    优先级：URL 模式（快） → DOM 元素（辅助）。
    """
    url = page.url.lower()

    if "sellercentral" not in url:
        return PageState.SELLER_CENTRAL  # 信任调用方，继续导航

    # URL 模式匹配
    matched_state = None
    for state, patterns in URL_PATTERNS.items():
        for p in patterns:
            if p in url:
                matched_state = state
                break
        if matched_state:
            break

    # signin URL 可能是账户选择页（Switch accounts）→ DOM 检测区分
    if matched_state == PageState.SIGNIN:
        try:
            h1_el = page.locator("h1").first
            if h1_el.count() > 0:
                h1_text = h1_el.inner_text(timeout=3000).strip().lower()
                if "switch accounts" in h1_text:
                    return PageState.ACCOUNT_CHOOSER
        except Exception:
            pass
        try:
            container = page.locator("[data-test-id='switchableAccounts']").first
            if container.count() > 0:
                return PageState.ACCOUNT_CHOOSER
        except Exception:
            pass
        return PageState.SIGNIN

    if matched_state:
        return matched_state

    # 已在正常卖家后台
    if "/home" in url or "amazonsell/business" in url:
        return PageState.SELLER_CENTRAL

    # 可能的注册落地页
    try:
        title = page.title().lower()
        if any(p in title for p in REGISTRATION_TITLE_PATTERNS):
            return PageState.REGISTRATION_LANDING
    except Exception:
        pass

    # 可能的 Welcome 页
    try:
        login_indicators = [
            "a[href*='signin']", "[id*='LOGIN'] a", "[id*='ZALOGUJ'] a",
            "[id*='ANMELDEN'] a", "[id*='ACCEDI'] a", "[id*='CONNECTER'] a",
        ]
        for sel in login_indicators:
            try:
                el = page.locator(sel).first
                if el.count() > 0 and el.is_visible(timeout=1000):
                    return PageState.WELCOME_PAGE
            except Exception:
                continue
    except Exception:
        pass

    return PageState.SELLER_CENTRAL
