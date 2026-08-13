#!/usr/bin/env python3
"""
自动化操作模式模块
==================
提供可复用的 Playwright 自动化操作模式。

覆盖场景:
    - 多选择器降级点击
    - 弹窗关闭
    - 等待任一选择器出现
"""

import time
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout


def click_first_match(
    page: Page,
    selectors: list[str],
    timeout: int = 5000,
    delay_after: float = 0.5,
) -> bool:
    """
    遍历选择器列表，点击第一个可见的匹配元素。

    参数:
        page: Playwright Page
        selectors: CSS 选择器列表（按优先级排列）
        timeout: 每个选择器的等待超时（毫秒）
        delay_after: 点击后的等待时间（秒）

    返回:
        是否成功点击
    """
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.count() > 0 and el.is_visible(timeout=timeout):
                el.click(timeout=timeout)
                if delay_after:
                    time.sleep(delay_after)
                return True
        except Exception:
            continue
    return False


def dismiss_popups(
    page: Page,
    popup_selectors: list[str],
    timeout: int = 2000,
) -> int:
    """
    检测并关闭页面上的弹窗。

    参数:
        page: Playwright Page
        popup_selectors: 弹窗关闭按钮选择器列表
        timeout: 检测超时（毫秒）

    返回:
        成功关闭的弹窗数量
    """
    closed = 0
    for sel in popup_selectors:
        try:
            btn = page.locator(sel).first
            if btn.count() > 0 and btn.is_visible(timeout=timeout):
                btn.click(timeout=5000)
                closed += 1
                time.sleep(0.5)
        except Exception:
            continue
    return closed


def wait_any(page: Page, selectors: list[str], timeout: int = 30000) -> str | None:
    """
    等待任意一个选择器可见。

    参数:
        page: Playwright Page
        selectors: CSS 选择器列表
        timeout: 总超时时间（毫秒）

    返回:
        第一个可见的选择器字符串，或 None
    """
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        for sel in selectors:
            try:
                el = page.locator(sel).first
                if el.count() > 0 and el.is_visible(timeout=1000):
                    return sel
            except Exception:
                continue
        time.sleep(0.5)
    return None
