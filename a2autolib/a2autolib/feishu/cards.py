#!/usr/bin/env python3
"""
飞书卡片构建工厂
=================
提供红/绿飞书 Webhook 卡片 JSON 的构建函数。

用法:
    from a2autolib.feishu.cards import build_failure_card, build_summary_card
    failure = build_failure_card(failed_stores, sheet_url="https://...")
    summary = build_summary_card(results, failed_stores, sheet_url="https://...")
"""


def build_failure_card(
    failed_stores: list,
    sheet_url: str = "",
) -> dict:
    """
    构建红色失败通知卡片。

    参数:
        failed_stores: 失败的 StoreResult 列表（需有 .store_name 和 .error 属性）
        sheet_url: 电子表格链接（可选）

    返回:
        飞书卡片 JSON dict
    """
    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**失败店铺 ({len(failed_stores)} 个):**",
            },
        }
    ]

    for r in failed_stores:
        error_msg = getattr(r, 'error', None) or "未知错误"
        store_name = getattr(r, 'store_name', '?')
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"• **{store_name}**: {error_msg}",
            },
        })

    if sheet_url:
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"📊 [查看完整结果]({sheet_url})",
            },
        })

    return {
        "header": {
            "title": {
                "tag": "plain_text",
                "content": "⚠️ 亚马逊绩效检查 — 存在失败",
            },
            "template": "red",
        },
        "elements": elements,
    }


def build_summary_card(
    results: list,
    failed_stores: list,
    sheet_url: str = "",
) -> dict:
    """
    构建绿色汇总卡片。

    参数:
        results: 全部 StoreResult 列表（需有 .sites 和 .status 属性）
        failed_stores: 失败的 StoreResult 列表
        sheet_url: 电子表格链接（可选）

    返回:
        飞书卡片 JSON dict
    """
    success_count = len(results) - len(failed_stores)
    total = len(results)

    total_sites = sum(len(getattr(r, 'sites', [])) for r in results)
    warning_sites = sum(
        1 for r in results
        for s in getattr(r, 'sites', [])
        if getattr(s, '状态', '') in ("存在风险", "已停用")
    )

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "**执行汇总**",
            },
        },
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"处理店铺: {total} 个 | 成功: {success_count} | 失败: {len(failed_stores)}",
            },
        },
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"检查站点: {total_sites} 个",
            },
        },
    ]

    if warning_sites > 0:
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"⚠️ 异常站点: {warning_sites} 个（存在风险/已停用）",
            },
        })

    if sheet_url:
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"📊 [查看完整结果]({sheet_url})",
            },
        })

    return {
        "header": {
            "title": {
                "tag": "plain_text",
                "content": "✅ 亚马逊绩效检查 — 执行完毕",
            },
            "template": "green",
        },
        "elements": elements,
    }
