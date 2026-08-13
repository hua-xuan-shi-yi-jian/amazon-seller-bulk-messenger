#!/usr/bin/env python3
"""
紫鸟浏览器控制模块
==================
通过 WebDriver HTTP API 启动紫鸟、管理店铺、获取 CDP 调试端口、
连接 Playwright 进行浏览器自动化。

依赖: playwright
"""

from .api import ZigniaoAPI
from .launcher import find_superbrowser_path, kill_existing_superbrowser, launch_superbrowser
from .cdp import connect_to_store_cdp, ZiniaoBrowser
from .constants import (
    DEFAULT_SOCKET_PORT,
    ZIGNIAO_API_TIMEOUT,
    SUPERBROWSER_DEFAULT_SEARCH_PATHS,
    GENERIC_STORE_NAMES,
)

__all__ = [
    "ZigniaoAPI",
    "ZiniaoBrowser",
    "find_superbrowser_path",
    "kill_existing_superbrowser",
    "launch_superbrowser",
    "connect_to_store_cdp",
    "DEFAULT_SOCKET_PORT",
    "ZIGNIAO_API_TIMEOUT",
]
