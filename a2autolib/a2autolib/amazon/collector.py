#!/usr/bin/env python3
"""
采集编排器
==========
AmazonCollector — 对单个店铺执行完整采集流程的编排类。
"""

import traceback
from datetime import datetime

from playwright.sync_api import Page

from .models import StoreResult, SiteData
from .login import LoginHandler
from .navigate import navigate_to_target
from .marketplace import detect_current_marketplace, switch_marketplace, market_matches
from .parser import collect_health_status, collect_notifications, collect_policy_issues
from .delays import between_sites_delay, page_loaded_delay
from .constants import POPUP_DISMISS_SELECTORS, MARKETPLACE_LANG, DOMAIN_TO_COUNTRY

SHORT_TIMEOUT = 5000
LONG_TIMEOUT = 60000


class AmazonCollector:
    """
    亚马逊卖家后台采集器。

    对单个店铺遍历所有目标国家站点，采集：
        - 账户健康状态
        - 业绩通知（未读）
        - 政策合规性问题

    用法:
        collector = AmazonCollector(lark_api, config)
        result = collector.collect(page, "BS002-UK", ["英国", "德国"], domain_map, lang_map)
    """

    def __init__(self, lark_api=None, config: dict | None = None):
        self.lark_api = lark_api
        self.config = config or {}

    def collect(
        self,
        page: Page,
        store_name: str,
        countries: list[str],
        domain_map: dict[str, str],
        lang_map: dict[str, str] | None = None,
        login_handler: LoginHandler | None = None,
    ) -> StoreResult:
        """
        对单个店铺执行完整采集。

        参数:
            page: Playwright Page（已通过 CDP 连接）
            store_name: 店铺名称
            countries: 要采集的国家列表
            domain_map: 国家→域名字典
            lang_map: 国家→语言参数字典（可选）
            login_handler: 已初始化的 LoginHandler（可选，自动创建）

        返回: StoreResult
        """
        if login_handler is None:
            login_handler = LoginHandler(page)

        print(f"\n[collector] === 开始采集: {store_name} ===")

        # 初始登录检测
        if not login_handler.handle():
            return StoreResult(
                store_name=store_name,
                status="失败",
                error="初始登录失败",
                collected_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )

        site_data_list: list[SiteData] = []

        for i, country in enumerate(countries):
            print(f"\n  [collector] --- 站点 {i+1}/{len(countries)}: {country} ---")
            site_data = self._collect_site(page, country, domain_map, lang_map or {})
            site_data_list.append(site_data)

        # 汇总状态
        has_risk = any(s.状态 in ("存在风险", "已停用") for s in site_data_list)
        has_failure = any(s.状态 == "未知" for s in site_data_list)

        if has_risk:
            overall_status = "存在风险"
        elif has_failure:
            overall_status = "成功"  # 部分站点采集不全，但整体算成功
        else:
            overall_status = "成功"

        return StoreResult(
            store_name=store_name,
            status=overall_status,
            sites=site_data_list,
            collected_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def _collect_site(self, page: Page, country: str,
                      domain_map: dict, lang_map: dict) -> SiteData:
        """采集单个站点的数据。"""
        print(f"\n  [collector] --- 站点: {country} ---")

        domain = domain_map.get(country, "sellercentral.amazon.com")
        lang = lang_map.get(country, "")
        target_url = f"https://{domain}/home"
        if lang:
            target_url += f"?language={lang}"

        print(f"  [collector] 导航: {target_url}")
        site_data = SiteData(站点=country)

        # Phase 1: 使用状态机导航到目标站点首页
        def _site_login_handler(page, _lang):
            return self._handle_site_login(page, _lang)

        reached = navigate_to_target(
            page, target_url, lang,
            handle_site_login_fn=_site_login_handler,
        )

        if not reached:
            site_data.状态 = "未知"
            site_data.问题 = "导航失败"
            return site_data

        # Phase 2: 关闭弹窗
        self._dismiss_popups(page)

        # Phase 3: 检测站点匹配
        detected_market = detect_current_marketplace(page)
        if detected_market and not market_matches(detected_market, country):
            print(f"  [collector] ⚠ 站点不匹配: 期望 {country}, 实际 {detected_market}，尝试自动切换...")
            switched = switch_marketplace(
                page, country, domain,
                login_handler_fn=lambda p: self._handle_site_login(p, lang),
            )
            if switched:
                page_loaded_delay()
                detected_market = detect_current_marketplace(page)
                if detected_market and market_matches(detected_market, country):
                    print(f"  [collector] ✓ 市场切换成功: {country}")

        # Phase 4: 采集数据
        # 4a. 健康状态
        print(f"  [collector] 健康状态(旧版): ", end="")
        try:
            page.goto(f"https://{domain}/account-health", timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
            page_loaded_delay()
        except Exception:
            pass
        health_status = collect_health_status(page)
        print(health_status)
        site_data.状态 = health_status

        # 4b. 业绩通知
        notif_url = f"https://{domain}/performance/notifications"
        print(f"  [collector] goto: {notif_url}")
        try:
            page.goto(notif_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
            page_loaded_delay()
        except Exception:
            pass
        site_data.业绩通知 = collect_notifications(page, domain)

        # 4c. 政策合规性
        dash_url = f"https://{domain}/performance/dashboard"
        print(f"  [collector] goto: {dash_url}")
        try:
            page.goto(dash_url, timeout=LONG_TIMEOUT, wait_until="domcontentloaded")
            page_loaded_delay()
        except Exception:
            pass
        site_data.问题 = collect_policy_issues(page, domain)

        print(f"  [collector] {country}: 状态={site_data.状态}, 问题={site_data.问题}, 通知={len(site_data.业绩通知)}条")
        return site_data

    def _handle_site_login(self, page: Page, lang: str = "") -> bool:
        """处理站点级别的登录拦截。"""
        # 简化版：复用 LoginHandler
        handler = LoginHandler(page)
        return handler.handle()

    def _dismiss_popups(self, page: Page):
        """关闭页面上的各类弹窗。"""
        for sel in POPUP_DISMISS_SELECTORS:
            try:
                btn = page.locator(sel).first
                if btn.count() > 0 and btn.is_visible(timeout=2000):
                    btn.click(timeout=SHORT_TIMEOUT)
                    print(f"  [collector] 关闭弹窗: {sel}")
            except Exception:
                continue
