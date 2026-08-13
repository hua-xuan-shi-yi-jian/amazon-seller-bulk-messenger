#!/usr/bin/env python3
"""
数据解析模块
============
从亚马逊卖家后台页面解析健康状态、业绩通知、政策合规性数据。
"""

import time
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

from .delays import page_loaded_delay, between_actions_delay

POLICY_NAME_ZH_MAP = {
    "regulatory compliance": "监管合规性",
    "food and product safety issues": "食品和商品安全问题",
    "listing policy violations": "上架政策违规",
    "intellectual property complaints": "知识产权投诉",
    "product authenticity complaints": "商品真实性投诉",
    "product condition complaints": "商品状况投诉",
    "shipping performance": "配送绩效",
    "invoice defect rate": "发票缺陷率",
    "valid tracking rate": "有效追踪率",
    "on-time delivery": "准时送达率",
    "order defect rate": "订单缺陷率",
    "cancellation rate": "取消率",
    "late shipment rate": "迟发率",
    "return dissatisfaction rate": "退货不满意率",
}

SHORT_TIMEOUT = 5000
LONG_TIMEOUT = 60000


def collect_health_status(page: Page) -> str:
    """
    从账户状况页面采集健康状态。

    返回: "健康" / "已停用" / "存在风险" / "未知"
    """
    try:
        # 新版：通过颜色或状态标签判断
        status_selectors = [
            "[data-testid='account-health-status']",
            ".account-health-status",
            "span.a-color-success",
            "span.a-color-danger",
        ]
        for sel in status_selectors:
            try:
                el = page.locator(sel).first
                if el.count() > 0:
                    text = el.inner_text(timeout=3000).strip().lower()
                    if any(w in text for w in ["at risk", "存在风险", "at-risk"]):
                        return "存在风险"
                    elif any(w in text for w in ["deactivated", "已停用", "suspended"]):
                        return "已停用"
                    elif any(w in text for w in ["healthy", "健康"]):
                        return "健康"
                    elif text:
                        return "健康"  # 有文本但不含风险/停用 → 默认健康
            except Exception:
                continue
    except Exception as e:
        print(f"  [collector] 新版健康状态检测失败: {e}")

    # Fallback: 旧版页面
    try:
        rating_el = page.locator("#ahbRating .ahb-rating-value").first
        if rating_el.count() > 0:
            text = rating_el.inner_text(timeout=3000).strip().lower()
            if "healthy" in text or "健康" in text:
                return "健康"
            elif "at risk" in text or "存在风险" in text:
                return "存在风险"
            elif "unhealthy" in text or "已停用" in text:
                return "已停用"
    except Exception:
        pass

    return "未知"


def collect_notifications(page: Page, domain: str = "") -> list[dict]:
    """
    从业绩通知页面采集未读通知。

    返回: [{"主题": "...", "日期": "..."}, ...]
    """
    notifications = []
    try:
        rows = page.locator("table#performance-notifications-table tbody tr").all()
        count = len(rows)
        print(f"  [collector] 业绩通知: 共 {count} 行")

        for i, row in enumerate(rows):
            try:
                cols = row.locator("td").all()
                if len(cols) < 2:
                    cols = row.locator("th, td").all()
                if len(cols) >= 2:
                    subject = cols[0].inner_text(timeout=3000).strip()
                    date_str = cols[1].inner_text(timeout=3000).strip()
                else:
                    text = row.inner_text(timeout=3000).strip()
                    parts = text.split("\t") if "\t" in text else [text, ""]
                    subject = parts[0]
                    date_str = parts[1] if len(parts) > 1 else ""

                if subject:
                    # 判断是否未读（加粗或有未读标记）
                    try:
                        strong = row.locator("strong, b, [class*='unread']").first
                        is_unread = strong.count() > 0
                    except Exception:
                        is_unread = False

                    prefix = "[未读]" if is_unread else "[已读]"
                    print(f"    {prefix} {subject[:50]} | {date_str[:20]}")
                    if is_unread:
                        notifications.append({"主题": subject, "日期": date_str})
            except Exception as e:
                print(f"  [collector] 解析通知行 {i} 失败: {e}")

        print(f"  [collector] 未读通知: {len(notifications)} 条")
    except Exception as e:
        print(f"  [collector] 业绩通知采集失败: {e}")

    return notifications


def collect_policy_issues(page: Page, domain: str = "") -> str:
    """
    从政策合规性页面采集问题列表。

    返回: 问题名称（如 "监管合规性, 食品和商品安全问题"），无问题返回 "无"
    """
    issues = []
    try:
        rows = page.locator("table#policy-violations-table tbody tr, "
                           "[data-testid='policy-compliance-table'] tbody tr").all()
        if not rows:
            rows = page.locator("[class*='policy'] table tr, .compliance-table tr").all()

        print(f"  [collector] 政策合规性: 共 {len(rows)} 项")

        for row in rows:
            try:
                cells = row.locator("td").all()
                if len(cells) >= 2:
                    name_en = cells[0].inner_text(timeout=2000).strip().lower()
                    count = cells[1].inner_text(timeout=2000).strip()
                else:
                    text = row.inner_text(timeout=2000).strip()
                    name_en = text
                    count = "1"

                name_zh = POLICY_NAME_ZH_MAP.get(name_en, name_en)
                try:
                    cnt = int(count) if count.isdigit() else 1
                except ValueError:
                    cnt = 1

                if cnt > 0:
                    issues.append(name_zh)
                    print(f"    [问题] {name_zh}: {cnt}")
            except Exception:
                continue

    except Exception as e:
        print(f"  [collector] 政策合规性采集失败: {e}")

    return ", ".join(issues) if issues else "无"
