#!/usr/bin/env python3
"""
飞书通知分发器
===============
根据采集结果向相关责任人发送飞书通知。

规则:
    - 全部成功 → 飞书模板消息通知负责人
    - 存在失败 → Webhook 卡片消息通知 IT 群组（不通知负责人）

用法:
    from a2autolib.feishu.notify import Notifier
    notifier = Notifier(lark_api, config)
    notifier.notify(results, failed_stores)
"""

import json
import requests
from typing import Optional

from .cards import build_failure_card, build_summary_card
from .constants import NOTIFY_TABLE_TOKEN, NOTIFY_SHEET_RANGE_DEFAULT


class Notifier:
    """
    通知分发器。

    参数:
        lark_api: LarkAPIClient 实例
        config: 完整配置 dict（含 feishu.notify、webhook、proxy 节）
    """

    def __init__(self, lark_api, config: dict):
        self.api = lark_api
        self.config = config

        feishu_cfg = config.get("feishu", {})
        notify_cfg = feishu_cfg.get("notify", {})
        self.notify_table_token = notify_cfg.get("table_token", NOTIFY_TABLE_TOKEN)
        self.notify_sheet_range = notify_cfg.get("sheet_range", NOTIFY_SHEET_RANGE_DEFAULT)
        self.notify_key = notify_cfg.get("key", "绩效检查")

        self.webhook_url = config.get("webhook", {}).get("it_group_url", "")
        proxy = config.get("proxy")
        self.proxies = None
        if proxy and proxy.get("http"):
            self.proxies = {"http": proxy["http"], "https": proxy.get("https", "")}

        output_cfg = feishu_cfg.get("output", {})
        self.sheet_url = (
            f"https://fabdtml3v0i.feishu.cn/sheets/"
            f"{output_cfg.get('table_token', '')}?sheet={output_cfg.get('sheet_id', '')}"
        )

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------

    def notify(self, results: list, failed_stores: list):
        """
        根据结果发送通知。

        参数:
            results: 全部 StoreResult 对象列表
            failed_stores: 失败的 StoreResult 对象列表（空=全部成功）
        """
        if not results:
            print("[notify] 无结果，跳过通知")
            return

        if not failed_stores:
            self._notify_success(results)
        else:
            self._notify_failure(results, failed_stores)

    # ------------------------------------------------------------------
    # 成功通知
    # ------------------------------------------------------------------

    def _notify_success(self, results: list):
        """全部成功：飞书模板消息通知负责人。"""
        print("[notify] 全部成功，通知负责人...")
        try:
            user_names = self._get_recipients()
            if not user_names:
                print("[notify] 未找到负责人，跳过通知")
                return

            msg_lines = [
                f"本次检查 {len(results)} 个店铺全部成功",
                "",
                f"📊 [查看结果]({self.sheet_url})",
            ]

            self.api.send_msg(
                msg_type="interactive",
                msg_title="亚马逊绩效检查 — 全部正常",
                msg_user=user_names,
                msg="\n".join(msg_lines),
            )
            print(f"[notify] 已通知: {', '.join(user_names)}")
        except Exception as e:
            print(f"[notify] 通知负责人失败: {e}")

    # ------------------------------------------------------------------
    # 失败通知
    # ------------------------------------------------------------------

    def _notify_failure(self, results: list, failed_stores: list):
        """
        失败场景：Webhook 卡片消息通知 IT 群组。
        发送两张卡片：红色失败详情 + 绿色执行汇总。
        """
        print(f"[notify] 存在 {len(failed_stores)} 个失败，通知 IT 群组...")

        if not self.webhook_url:
            print("[notify] 警告: webhook.it_group_url 未配置，跳过通知")
            self._fallback_print(results, failed_stores)
            return

        try:
            # 红色卡片 — 失败详情
            failure_card = build_failure_card(failed_stores, self.sheet_url)
            self._send_webhook({"msg_type": "interactive", "card": failure_card})

            # 绿色卡片 — 执行汇总
            summary_card = build_summary_card(results, failed_stores, self.sheet_url)
            self._send_webhook({"msg_type": "interactive", "card": summary_card})

            print("[notify] IT 群组通知已发送")
        except Exception as e:
            print(f"[notify] Webhook 通知失败: {e}")
            self._fallback_print(results, failed_stores)

    def _send_webhook(self, payload: dict):
        """发送 Webhook 请求。"""
        resp = requests.post(self.webhook_url, json=payload, proxies=self.proxies, timeout=30)
        print(f"[notify] Webhook 响应: {resp.status_code} {resp.text[:200]}")

    def _fallback_print(self, results: list, failed_stores: list):
        """通知不可用时的本地输出。"""
        print("\n" + "=" * 60)
        print("通知发送失败，结果汇总如下:")
        print(f"  总店铺: {len(results)}")
        print(f"  成功: {len(results) - len(failed_stores)}")
        print(f"  失败: {len(failed_stores)}")
        if failed_stores:
            print("  失败详情:")
            for f in failed_stores:
                name = getattr(f, 'store_name', '?')
                err = getattr(f, 'error', '?')
                print(f"    - {name}: {err}")
        print(f"  电子表格: {self.sheet_url}")
        print("=" * 60)

    # ------------------------------------------------------------------
    # 查询负责人
    # ------------------------------------------------------------------

    def _get_recipients(self) -> list[str]:
        """
        从飞书通知配置表格查询负责人列表。

        返回: 用户名列表（如 ["张三", "李四"]）
        """
        try:
            sheet_id, _ = self.notify_sheet_range.split("!")
            data = self.api.get_table_data(self.notify_table_token, sheet_id)

            if not data or len(data) < 2:
                print("[notify] 通知表格无数据")
                return []

            for row in data[1:]:
                if row and row[0] and str(row[0]).strip() == self.notify_key:
                    if len(row) > 1 and row[1]:
                        return [u.strip() for u in str(row[1]).split("#") if u.strip()]

            print(f"[notify] 未找到 key='{self.notify_key}' 的通知配置")
            return []
        except Exception as e:
            print(f"[notify] 查询负责人失败: {e}")
            return []
