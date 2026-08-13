#!/usr/bin/env python3
"""
反爬延时模块
============
随机延时函数，模拟人类操作速度，降低反爬风控概率。
"""

import time
import random


def human_delay(min_s: float = 0.5, max_s: float = 2.0):
    """随机延时，模拟人类操作速度。"""
    time.sleep(random.uniform(min_s, max_s))


def page_loaded_delay():
    """页面加载后的阅读延时（2~5秒）。"""
    human_delay(2.0, 5.0)


def between_sites_delay():
    """站点切换之间的延时（3~7秒）。"""
    human_delay(3.0, 7.0)


def between_actions_delay():
    """操作之间的短暂延时（0.5~1.5秒）。"""
    human_delay(0.5, 1.5)
