#!/usr/bin/env python3
"""
HTTP 请求装饰器模块
===================
为飞书 API 请求提供统一的代理 fallback 和 token 过期自动刷新重试。

用法:
    from a2autolib.common.http import feishu_request

    class MyFeishuClient:
        @feishu_request
        def get_data(self, url):
            return requests.get(url, headers=self.headers, timeout=30)
"""

import time
import functools


def feishu_request(method):
    """
    装饰器：自动处理代理 fallback + token 过期重试。

    要求被装饰的方法所属类具有以下属性:
        - self.headers: 含 Authorization 的请求头字典
        - self.proxies: 代理配置 dict 或 None
        - self._is_token_error(res): 判断响应是否为 token 过期的静态方法
        - self._refresh_token(): 刷新 token 的方法
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        import requests as req_lib

        for attempt in range(2):
            try:
                resp = method(self, *args, **kwargs)
            except Exception as e:
                if attempt == 0 and self.proxies:
                    # 代理失败，不使用代理重试
                    time.sleep(1)
                    try:
                        resp = method(self, *args, **kwargs)
                    except Exception:
                        raise e
                else:
                    raise

            # 尝试解析 JSON 响应
            try:
                res = resp.json()
            except Exception:
                return resp  # 非 JSON 响应直接返回

            # Token 过期 → 刷新后重试
            if hasattr(self, '_is_token_error') and self._is_token_error(res):
                if attempt == 0:
                    if hasattr(self, '_refresh_token'):
                        self._refresh_token()
                    continue

            return resp

        return resp  # 不应到达这里
    return wrapper
