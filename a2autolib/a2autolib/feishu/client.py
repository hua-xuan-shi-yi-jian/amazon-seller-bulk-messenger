#!/usr/bin/env python3
"""
飞书 API 客户端（独立版）
===========================
不依赖 xbot/影刀框架，仅使用 requests。
提供电子表格 CRUD + 消息发送 + token 自动刷新。

用法:
    from a2autolib.feishu.client import LarkAPIClient
    api = LarkAPIClient(config)
    rows = api.get_table_data("table_token", "sheet_id")
"""

import json
import time
import requests

from .constants import (
    SHEETS_API_BASE,
    SHEETS_API_V3_BASE,
    MESSAGE_API_BASE,
    IM_API_BASE,
    USER_ID_TABLE_TOKEN,
    USER_ID_SHEET_ID,
    TEMPLATE_ID,
    TOKEN_ERROR_CODES,
)


class CustomError(Exception):
    """飞书 API 通用异常。"""
    def __init__(self, msg):
        super().__init__(msg)


class LarkAPIClient:
    """
    飞书 API 客户端（独立版）。

    特性:
        - 自动管理 tenant_access_token 生命周期
        - 所有写入方法自带 token 过期自动刷新 + 重试
        - 代理支持（从 config 读取）
        - 遵守飞书限流（每次 API 调用前 sleep 1s）

    用法::

        from a2autolib.feishu.client import LarkAPIClient
        api = LarkAPIClient({"feishu": {"app_id": "...", "app_secret": "..."}})
        rows = api.get_table_data("tbl_xxx", "sheet_yyy")
        api.write_table_data("tbl_xxx", "sheet_yyy!A1:D1", [["列1", "列2"]])
    """

    def __init__(self, config: dict | None = None):
        cfg = config or {}
        feishu_cfg = cfg.get("feishu", {})
        self.app_id = feishu_cfg.get("app_id", "")
        self.app_secret = feishu_cfg.get("app_secret", "")
        self.proxies = {
            "http": cfg.get("proxy", {}).get("http", ""),
            "https": cfg.get("proxy", {}).get("https", ""),
        }
        if not self.proxies["http"]:
            self.proxies = None

        self.token = self._get_token()
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json;charset=utf-8",
        }

    # ------------------------------------------------------------------
    # Token 管理
    # ------------------------------------------------------------------

    def _get_token(self) -> str:
        """获取 tenant_access_token。"""
        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        data = {"app_id": self.app_id, "app_secret": self.app_secret}
        try:
            resp = requests.post(url, headers={"Content-Type": "application/json"}, json=data, timeout=30)
        except Exception:
            resp = requests.post(url, headers={"Content-Type": "application/json"}, json=data, timeout=30, proxies=self.proxies)
        return resp.json()["tenant_access_token"]

    def _refresh_token(self):
        """刷新过期的 token 并更新 headers。"""
        print("[feishu] token 过期，刷新中...")
        self.token = self._get_token()
        self.headers["Authorization"] = f"Bearer {self.token}"

    @staticmethod
    def _is_token_error(res: dict) -> bool:
        """检查是否为 token 过期错误。"""
        return res.get("code", 0) in TOKEN_ERROR_CODES

    # ------------------------------------------------------------------
    # 电子表格 — 读取
    # ------------------------------------------------------------------

    def get_table_data(self, table_token: str, sheet: str,
                       get_type: str = "FormattedValue",
                       format_time: bool = False) -> list[list]:
        """读取表格单个范围，返回二维列表。"""
        time.sleep(1)
        if format_time:
            req_url = (f"{SHEETS_API_BASE}/{table_token}/values/{sheet}"
                       f"?valueRenderOption={get_type}&dateTimeRenderOption=FormattedString")
        else:
            req_url = (f"{SHEETS_API_BASE}/{table_token}/values/{sheet}"
                       f"?valueRenderOption={get_type}")
        try:
            resp = requests.get(req_url, headers=self.headers, timeout=60)
        except Exception:
            time.sleep(1)
            resp = requests.get(req_url, headers=self.headers, timeout=60, proxies=self.proxies)

        res = resp.json()
        if resp.status_code != 200 or res.get("code") != 0:
            raise CustomError(f"读取表格失败: {res}")
        return res["data"]["valueRange"]["values"]

    def get_sheet_list(self, file_token: str) -> dict[str, str]:
        """获取电子表格的 sheet 名称 → sheet_id 字典。"""
        time.sleep(1)
        url = f"{SHEETS_API_V3_BASE}/{file_token}/sheets/query"
        try:
            resp = requests.get(url, headers=self.headers, timeout=60)
        except Exception:
            resp = requests.get(url, headers=self.headers, timeout=60, proxies=self.proxies)

        res = resp.json()
        if res.get("code") != 0:
            raise CustomError(f"获取工作表列表失败: {res}")
        return {item["title"]: item["sheet_id"] for item in res["data"]["sheets"]}

    # ------------------------------------------------------------------
    # 电子表格 — 写入
    # ------------------------------------------------------------------

    def add_table_data(self, file_token: str, sheet_c: str, data: list[list],
                       add_type: str = "INSERT_ROWS") -> str:
        """追加数据到表格。token 过期自动刷新重试。"""
        if not data:
            return ""
        time.sleep(1)
        payload = {"valueRange": {"range": sheet_c, "values": data}}
        url = f"{SHEETS_API_BASE}/{file_token}/values_append?insertDataOption={add_type}"

        for attempt in range(2):
            try:
                resp = requests.post(url, headers=self.headers, json=payload, timeout=60)
            except Exception:
                time.sleep(1)
                resp = requests.post(url, headers=self.headers, json=payload, timeout=60, proxies=self.proxies)

            res = resp.json()
            if res.get("code") == 0:
                return res.get("data", {}).get("tableRange", "")

            if self._is_token_error(res) and attempt == 0:
                self._refresh_token()
                continue

            raise CustomError(f"追加数据失败: {res}")

    def write_table_data(self, file_token: str, sheet_c: str, data: list[list]):
        """覆盖写入数据到指定范围。token 过期自动刷新重试。"""
        time.sleep(1)
        payload = {"valueRange": {"range": sheet_c, "values": data}}
        url = f"{SHEETS_API_BASE}/{file_token}/values"

        for attempt in range(2):
            try:
                resp = requests.put(url, headers=self.headers, json=payload, timeout=60)
            except Exception:
                time.sleep(1)
                resp = requests.put(url, headers=self.headers, json=payload, timeout=60, proxies=self.proxies)

            res = resp.json()
            if res.get("code") == 0:
                return

            if self._is_token_error(res) and attempt == 0:
                self._refresh_token()
                continue

            raise CustomError(f"写入数据失败: {res}")

    def create_sheet(self, file_token: str, sheet_name: str, index: int = 0) -> str:
        """创建工作表，返回 sheet_id。token 过期自动刷新重试。"""
        time.sleep(1)
        payload = {"requests": [{"addSheet": {"properties": {"title": sheet_name, "index": index}}}]}
        url = f"{SHEETS_API_BASE}/{file_token}/sheets_batch_update"

        for attempt in range(2):
            try:
                resp = requests.post(url, headers=self.headers, json=payload, timeout=30)
            except Exception:
                resp = requests.post(url, headers=self.headers, json=payload, timeout=30, proxies=self.proxies)

            res = resp.json()
            if res.get("code") == 0:
                return res["data"]["replies"][0]["addSheet"]["properties"]["sheetId"]

            if self._is_token_error(res) and attempt == 0:
                self._refresh_token()
                continue

            raise CustomError(f"创建工作表失败: {res}")

    def del_table_data(self, table_token: str, sheet: str,
                       start_row: int = 1, end_row: int | None = None):
        """删除行。"""
        if start_row == 1 and end_row is None:
            return
        time.sleep(1)
        if end_row is None:
            info = self.get_table_data(table_token, sheet)
            end_row = len(info) if info else 2
        if start_row >= end_row:
            return

        payload = {
            "dimension": {
                "sheetId": sheet,
                "majorDimension": "ROWS",
                "startIndex": start_row,
                "endIndex": end_row,
            }
        }
        url = f"{SHEETS_API_BASE}/{table_token}/dimension_range"

        try:
            resp = requests.delete(url, headers=self.headers, json=payload, timeout=60)
        except Exception:
            time.sleep(1)
            resp = requests.delete(url, headers=self.headers, json=payload, timeout=60, proxies=self.proxies)

        res = resp.json()
        if res.get("code") != 0:
            raise CustomError(f"删除行失败: {res}")

    # ------------------------------------------------------------------
    # 用户查询
    # ------------------------------------------------------------------

    def _lookup_user_ids(self, user_names: list[str]) -> dict[str, str]:
        """
        从飞书用户映射表查询用户名 → user_id。

        参数:
            user_names: 用户名列表（如 ["曾思海", "刘艳红"]）

        返回:
            {"曾思海": "1c4aeb53", ...}

        异常:
            CustomError: 有用户名在映射表中不存在
        """
        user_to_id = self.get_table_data(USER_ID_TABLE_TOKEN, USER_ID_SHEET_ID)
        user_obj = {str(u[0]).strip(): str(u[1]).strip() for u in user_to_id[1:] if len(u) >= 2}

        missing = [u for u in user_names if u not in user_obj]
        if missing:
            raise CustomError(f"不存在的用户: {missing}")
        return {name: user_obj[name] for name in user_names}

    # ------------------------------------------------------------------
    # 消息发送
    # ------------------------------------------------------------------

    def send_msg(self, msg_type: str = "interactive", msg_title: str = "",
                 msg_user: list[str] | None = None, msg: str = ""):
        """
        批量发送模板消息给用户。

        参数:
            msg_type: "interactive"（模板卡片）或 "text"
            msg_title: 模板消息标题
            msg_user: 接收者用户名列表（如 ["曾思海", "刘艳红"]）
            msg: 模板消息内容（支持 Markdown）
        """
        if not msg_user:
            return
        time.sleep(1)

        payload: dict = {"msg_type": msg_type}
        if msg_type == "interactive":
            payload["card"] = {
                "type": "template",
                "data": {
                    "template_id": TEMPLATE_ID,
                    "template_variable": {"title": msg_title, "msg": msg},
                },
            }
        elif msg_type == "text":
            payload["content"] = {"text": msg}

        user_ids_map = self._lookup_user_ids(msg_user)
        payload["user_ids"] = list(user_ids_map.values())

        url = f"{MESSAGE_API_BASE}/batch_send"
        try:
            resp = requests.post(url, headers=self.headers, json=payload, timeout=30)
        except Exception:
            resp = requests.post(url, headers=self.headers, json=payload, timeout=30, proxies=self.proxies)

        res = resp.json()
        if resp.status_code != 200 or res.get("code") != 0:
            raise CustomError(f"消息发送失败: {res}")
