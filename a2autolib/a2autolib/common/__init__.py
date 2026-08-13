#!/usr/bin/env python3
"""
通用工具模块
============
提供配置加载、日志双写、HTTP 请求装饰器、自动化操作模式等。
"""

from .config import load_config
from .logging import setup_file_logging, ConsoleAndFile
from .http import feishu_request
from .patterns import click_first_match, dismiss_popups

__all__ = [
    "load_config",
    "setup_file_logging",
    "ConsoleAndFile",
    "feishu_request",
    "click_first_match",
    "dismiss_popups",
]
