#!/usr/bin/env python3
"""
飞书 API 客户端模块
===================
提供飞书电子表格 CRUD、消息发送、结果上传、通知分发等功能。

依赖: requests
"""

from .client import LarkAPIClient, CustomError
from .uploader import FeishuUploader, SHEET_HEADERS
from .notify import Notifier
from .cards import build_failure_card, build_summary_card
from .constants import (
    NOTIFY_TABLE_TOKEN,
    USER_ID_TABLE_TOKEN,
    USER_ID_SHEET_ID,
    TEMPLATE_ID,
)

__all__ = [
    "LarkAPIClient",
    "CustomError",
    "FeishuUploader",
    "Notifier",
    "build_failure_card",
    "build_summary_card",
    "SHEET_HEADERS",
    "NOTIFY_TABLE_TOKEN",
    "TEMPLATE_ID",
]
