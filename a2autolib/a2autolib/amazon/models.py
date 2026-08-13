#!/usr/bin/env python3
"""
数据模型
========
亚马逊店铺采集结果的数据结构定义。
"""

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path


@dataclass
class SiteData:
    """单个站点的采集数据。"""
    站点: str = ""
    状态: str = ""              # 健康 / 已停用 / 存在风险
    问题: str = "无"            # 政策合规性问题名称，无则为"无"
    业绩通知: list[dict] = field(default_factory=list)  # [{"主题": "", "日期": ""}, ...]


@dataclass
class StoreResult:
    """一个店铺的完整采集结果。"""
    store_name: str = ""
    status: str = ""            # 成功 / 失败
    collected_at: str = ""      # 采集时间
    sites: list[SiteData] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "店铺名称": self.store_name,
            "采集时间": self.collected_at,
            "采集状态": self.status,
            "错误信息": self.error,
            "账户状况": [asdict(s) for s in self.sites],
        }

    def save_json(self, output_dir: str):
        """保存结果到 {output_dir}/{store_name}/.json。"""
        path = Path(output_dir) / self.store_name
        path.mkdir(parents=True, exist_ok=True)
        file_path = path / f".json"
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
