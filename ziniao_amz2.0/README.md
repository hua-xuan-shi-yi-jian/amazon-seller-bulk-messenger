# ziniao_amz2 — 紫鸟浏览器 + 亚马逊自动化模块 V2.0

从亚马逊提款 V1.0-python 项目提取的可复用模块，封装了紫鸟浏览器管理、亚马逊登录、站点切换和付款页面处理的完整操作。

## V2 相比 V1 (ziniao_amz) 的主要升级

| 模块 | V1 (旧版) | V2 (新版) |
|------|-----------|-----------|
| 登录 | LoginHandler 标准流程 | 增强预检：URL白名单+表单检测，避免无效登录触发 |
| 站点切换 | `switch_marketplace` 域名直跳，易触发额外验证 | 直接导航 account-switcher 全页 + 条目匹配 + OTP重试循环 |
| 付款处理 | `:has-text()` 多语言文本匹配 → DOM预置hidden文本假阳性 | `#request-transfer-button` + `is_visible()` ID+可见性判断 |
| 常量 | 基础域名/国家映射 | 新增：站点匹配关键词、货币符号映射、繁体→简体归一化、付款选择器 |
| 金额兜底 | 无 | 仪表盘余额自动捕获，disburse页无金额时回退 |

## 安装

```bash
pip install -e /path/to/ziniao_amz2.0
playwright install chromium
```

## 模块结构

```
a2autolib2/
├── amazon/
│   ├── constants.py      # 域名映射、站点别名、付款选择器、繁简转换
│   ├── login.py           # 带预检的增强登录处理器
│   ├── marketplace.py     # 账户选择页站点切换 + OTP重试
│   ├── payment.py         # 基于ID+可见性的付款页面处理器
│   └── utils.py           # URL域名提取等工具函数
├── browser/
│   ├── api.py             # 紫鸟 WebDriver HTTP API
│   ├── cdp.py             # CDP 连接 + ZiniaoBrowser 封装
│   ├── constants.py       # 紫鸟常量
│   └── launcher.py        # 进程生命周期管理
└── common/
    ├── config.py           # YAML 配置加载
    └── logging.py          # 双写日志（控制台+文件）
```

## 快速开始

```python
from a2autolib2.browser.cdp import ZiniaoBrowser
from a2autolib2.amazon.login import quick_login
from a2autolib2.amazon.marketplace import switch_to_marketplace
from a2autolib2.amazon.payment import PaymentHandler

# 1. 打开紫鸟店铺
zb = ZiniaoBrowser("公司", "用户", "密码", starter_path="D:\\\\紫鸟\\\\...")
pw, browser, ctx, page = zb.open_and_connect("BS002-UK")

# 2. 登录
quick_login(page)

# 3. 切换站点
switch_to_marketplace(page, "西班牙")

# 4. 付款处理
def login_fn(p):
    return quick_login(p)

handler = PaymentHandler(page, login_fn)
result = handler.handle("BS002-UK", "西班牙")
print(result)  # PaymentResult(store='BS002-UK', site='西班牙', success=True, ...)

# 5. 清理
zb.close()
```
