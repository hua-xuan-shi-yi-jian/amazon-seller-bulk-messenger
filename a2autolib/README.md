# a2autolib — 亚马逊自动化共享库

跨项目可复用的亚马逊卖家后台自动化模块集合。

## 安装

```bash
pip install -e /path/to/a2autolib
```

## 模块结构

```
a2autolib/
├── common/       # 通用工具（配置、日志、HTTP、自动化模式）
├── browser/      # 紫鸟浏览器控制（API、启动、CDP连接）
├── feishu/       # 飞书API客户端（表格、上传、通知）
└── amazon/       # 亚马逊站点自动化（登录、导航、采集）
```

## 快速开始

```python
from a2autolib.common.config import load_config
from a2autolib.common.logging import setup_file_logging
from a2autolib.browser.api import ZigniaoAPI
from a2autolib.browser.cdp import connect_to_store_cdp
from a2autolib.feishu.client import LarkAPIClient
from a2autolib.amazon.collector import AmazonCollector

config = load_config("config.yaml")
setup_file_logging("logs")

# 紫鸟
api = ZigniaoAPI(18888, "公司", "用户", "密码")
api.update_core()
api.apply_auth()

# 启动店铺 → CDP 连接
store = api.find_store("BS002-UK")
result = api.start_browser(store["browserOauth"])
pw, br, ctx, page = connect_to_store_cdp(result["debuggingPort"])

# 采集
collector = AmazonCollector()
result = collector.collect(page, "BS002-UK", ["英国", "德国"], domain_map)
result.save_json("output")

# 飞书上传
from a2autolib.feishu.uploader import FeishuUploader
uploader = FeishuUploader(LarkAPIClient(config), config)
uploader.upload([result])
```

## 依赖

- Python >= 3.10
- playwright
- requests
- pyyaml
