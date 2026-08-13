#!/usr/bin/env python3
"""
a2autolib — 亚马逊自动化共享库
================================
跨项目可复用的亚马逊卖家后台自动化模块集合。

模块列表:
    a2autolib.common     — 通用工具（配置、日志、HTTP、自动化模式）
    a2autolib.browser    — 紫鸟浏览器控制（API、启动、CDP连接）
    a2autolib.feishu     — 飞书 API 客户端（表格、上传、通知）
    a2autolib.amazon     — 亚马逊站点自动化（登录、导航、采集）

版本: 1.0.0
依赖: playwright, requests, pyyaml
"""

__version__ = "1.0.0"
__all__ = ["common", "browser", "feishu", "amazon"]
