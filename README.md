# 亚马逊卖家后台批量发送产品说明书

一个面向已购订单的 Windows 桌面工具：按 ASIN 和日期筛选订单，逐单发送说明书 PDF，并记录发送与回访结果，减少手工重复查单、上传附件和核对状态的工作。

> **隐私说明：** 公开源码只提供不含真实业务值的示例配置。真实账号、飞书标识、订单记录、日志和产品 PDF 请保留在本机，不要提交到仓库。

## 能做什么

- 通过紫鸟本地 API 打开指定店铺，再用 Playwright 的 CDP 连接到该店铺浏览器。
- 在 Seller Central 按 ASIN、日期和销售渠道筛选订单，只处理符合条件的订单。
- 在联系买家页面发送说明书 PDF，在消息页按订单号查找对话并发送回访文本。
- 按店铺保存已处理、发送结果未确认、联系主题禁用和待人工回访的订单状态，避免直接重发不确定订单。
- 将本次尝试、成功和失败汇总到本地报告与失败 CSV，并尝试同步飞书多维表格；同步失败时保留待核对报告。

## 数据流

`Tauri 界面` → `Rust 主进程` → `Python 执行器` → `紫鸟和 Playwright CDP` → `订单筛选、发送与回访` → `本地记录和飞书多维表格`。

## 项目目录

```text
assets/icons/          应用、安装包和托盘图标
config/
  examples/           配置样例
  packaging/          PyInstaller 配置和入口
  vite.config.ts      前端构建配置
docs/                 开发和打包文档
scripts/              Tauri 命令入口和 Windows 构建脚本
src/
  main/               Tauri 配置、Rust 主进程、存储和进程管理
  renderer/           React 界面、Tauri 调用和 TypeScript 配置
  rpa/                Python 执行器、任务流程、日志和紫鸟库
  shared/protocol/    Rust 与 Python 的消息协议
build/                本机生成，installer 放安装包，artifacts 放构建产物
```

Node 和 uv 依赖清单在根目录，Cargo 清单在 `src/main/`。现有本机配置、日志和订单记录继续使用原位置。

## 技术选型

| 技术 | 在项目中的用途与取舍 |
| --- | --- |
| Python 3.11 和 uv | Python 执行业务流程，uv 管理解释器和锁定依赖。 |
| Playwright + CDP | 直接接入紫鸟已打开的 Chromium 店铺环境；相较为 Selenium 单独维护驱动与会话，更贴合当前连接方式，也能用 Locator 重新解析动态 DOM。页面选择器仍需随 Seller Central 改版维护。 |
| Tauri 2 + React | 桌面任务界面、托盘和日志。原 Tkinter 入口可用于回退。 |
| 紫鸟本地 API | 根据店铺名称打开隔离浏览器并取得调试端口；项目因此依赖已安装且可登录的紫鸟，不是独立浏览器。 |
| 飞书开放 API + `urllib` | 直接处理表格读写、附件上传和 HTTP 错误，不增加飞书 SDK 依赖；代价是 API 协议与字段校验由本项目维护。 |

这些是根据当前实现解释的技术取舍，不代表所有替代方案都经过实测对比。

## 快速开始（Windows PowerShell）

新版桌面端使用 Tauri。开发、旧版数据导入和 Windows 安装包生成见 [Tauri 开发与打包](docs/TAURI_DEVELOPMENT.md)。下面的启动命令适用于迁移期间保留的 Tkinter 入口。

运行旧版入口需要 Windows、uv、可用的紫鸟店铺与 Amazon Seller Central 账号。飞书回传还需要应用凭据、目标多维表格权限和表结构。

```powershell
if (!(Test-Path .\config.json)) { Copy-Item .\config\examples\config.example.json .\config.json }
uv run --locked --managed-python python -m amazon_rpa.amazon_bulk_send
```

打开旧版 GUI 后，填写紫鸟登录信息、店铺、ASIN、日期范围、自己的 PDF、回访文本、飞书应用凭据、美规回传表 ID 和产品映射表 ID。若要同步名称以“欧规”结尾的产品，还需在本机 `config.json` 填写 `feishu_eu_table_id`。飞书多维表格的 `feishu_app_token` 与 `feishu_wiki_token` 至少配置一个，也可分别使用 `FEISHU_APP_TOKEN`、`FEISHU_WIKI_TOKEN` 环境变量。这些值会以**明文**保存在已被 Git 忽略的本机 `config.json`。请限制本机访问并自行备份。 [配置样例](config/examples/config.example.json)

**发送前务必确认：GUI 的“干跑”仍会真正发送 PDF，只在发送回访文本前停止；它不是零发送的沙盒。** 初次运行请使用授权的测试店铺与测试订单，并在发送前核对收件对象和附件。程序还会将订单号、买家信息、日志和同步报告写入 `output/`，不要把该目录上传或用作未经脱敏的截图。

飞书表格须具备 `发送日期`、`店铺`、`产品名称`、`ASIN`、`订单日期范围`、`订单数`、`发送成功`、`发送失败`、`邮件内容`、`PDF文档`、`备注` 字段；产品映射表须提供 ASIN 与产品名称。同步失败后先核对远端是否写入，再手动重试本地待同步报告，避免重复累加。

## 旧版打包

```powershell
uv run --locked --managed-python --group build python -m PyInstaller --noconfirm --workpath build/pyinstaller --distpath build/artifacts config/packaging/legacy.spec
```

构建使用 `config/packaging/hooks/` 与 `assets/icons/` 中的文件。旧版可执行文件生成在 `build/artifacts/`。

## 许可证

许可证建议：先确认代码、图标及 `src/rpa/ziniao_amz2.0/` 的再分发权利，再确定开源许可证。
