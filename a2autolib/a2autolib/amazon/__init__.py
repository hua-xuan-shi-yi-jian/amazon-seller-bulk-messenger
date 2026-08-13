#!/usr/bin/env python3
"""
亚马逊站点自动化模块
====================
提供亚马逊卖家后台自动化操作的完整能力：
登录处理 → 导航状态机 → 市场切换 → 数据采集。

依赖: playwright
"""

from .models import SiteData, StoreResult
from .collector import AmazonCollector
from .login import LoginHandler
from .constants import DOMAIN_TO_COUNTRY, COUNTRY_NAME_ALIASES, MARKETPLACE_LANG

__all__ = [
    "SiteData",
    "StoreResult",
    "AmazonCollector",
    "LoginHandler",
    "DOMAIN_TO_COUNTRY",
    "COUNTRY_NAME_ALIASES",
    "MARKETPLACE_LANG",
]
