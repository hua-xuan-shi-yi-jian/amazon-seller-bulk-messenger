#!/usr/bin/env python3
"""
飞书模块常量
============
集中管理飞书相关表格 token、模板 ID 等硬编码常量。
"""

# 通知人员查询表
NOTIFY_TABLE_TOKEN = "RdLesCCWJhyn0sto4vZczV8AnUN"
NOTIFY_SHEET_RANGE_DEFAULT = "bMoRqg!A:B"

# 用户名 → user_id 映射表
USER_ID_TABLE_TOKEN = "RdLesCCWJhyn0sto4vZczV8AnUN"
USER_ID_SHEET_ID = "YsALXC"

# 消息模板 ID（飞书「模板消息」卡片）
TEMPLATE_ID = "ctp_AAifT4gldxy7"

# 电子表格 API 基础 URL
SHEETS_API_BASE = "https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
SHEETS_API_V3_BASE = "https://open.feishu.cn/open-apis/sheets/v3/spreadsheets"
MESSAGE_API_BASE = "https://open.feishu.cn/open-apis/message/v4"
IM_API_BASE = "https://open.feishu.cn/open-apis/im/v1"

# Token 相关的飞书错误码
TOKEN_ERROR_CODES = {99991663, 99991664}
