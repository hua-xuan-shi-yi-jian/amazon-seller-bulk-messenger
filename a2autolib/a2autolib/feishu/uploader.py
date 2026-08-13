#!/usr/bin/env python3
"""
飞书电子表格上传器
===================
将采集结果增量更新到飞书电子表格。

策略:
    1. 已有店铺 → 原地覆盖更新对应行
    2. 新增店铺 → 在表格末尾追加
    3. fallback → 全量清空 + 重新插入
"""

SHEET_HEADERS = [
    "店铺名称",
    "采集时间",
    "站点状态",
    "政策合规性问题",
    "业绩绩效通知",
    "是否采集成功",
]


class FeishuUploader:
    """
    飞书表格上传器。

    将采集结果列表转换为表格行并写入飞书。

    用法:
        uploader = FeishuUploader(lark_api, config)
        uploader.upload([store_result_1, store_result_2])
    """

    def __init__(self, lark_api, config: dict):
        self.api = lark_api
        self.config = config
        feishu_cfg = config["feishu"]["output"]
        self.table_token = feishu_cfg["table_token"]
        self.sheet_id = feishu_cfg.get("sheet_id", "")
        self.sheet_name = feishu_cfg.get("sheet_name", "绩效检查结果")

    def upload(self, results: list) -> bool:
        """
        上传采集结果到飞书表格。

        参数:
            results: 所有店铺的采集结果对象列表
                     （需有 store_name、status、error、sites、collected_at 等属性）

        返回: 是否成功
        """
        if not results:
            print("[feishu] 无结果需上传")
            return True

        sheet_id = self._ensure_sheet()
        self.api.write_table_data(self.table_token, f"{sheet_id}!A1:F1", [SHEET_HEADERS])

        existing_rows = self._read_existing_data(sheet_id)
        new_rows = [SHEET_HEADERS] + [self._result_to_row(r) for r in results]

        try:
            self._incremental_update(sheet_id, existing_rows, results)
            print(f"[feishu] 增量更新完成: {len(results)} 条记录")
        except Exception as e:
            print(f"[feishu] 增量更新失败 ({e})，回退到全量写入...")
            self._full_replace(sheet_id, new_rows)

        return True

    def _ensure_sheet(self) -> str:
        """查找或创建工作表，返回 sheet_id。"""
        sheets = {}
        try:
            sheets = self.api.get_sheet_list(self.table_token)
        except Exception:
            pass

        if self.sheet_id and self.sheet_id in sheets.values():
            actual_name = next(k for k, v in sheets.items() if v == self.sheet_id)
            print(f"[feishu] 工作表已存在: {actual_name} ({self.sheet_id})")
            return self.sheet_id

        if self.sheet_name in sheets:
            self.sheet_id = sheets[self.sheet_name]
            print(f"[feishu] 找到工作表: {self.sheet_name} ({self.sheet_id})")
            return self.sheet_id

        print(f"[feishu] 创建工作表: {self.sheet_name}")
        self.sheet_id = self.api.create_sheet(self.table_token, self.sheet_name)
        self.api.add_table_data(self.table_token, self.sheet_id, [SHEET_HEADERS])
        return self.sheet_id

    def _read_existing_data(self, sheet_id: str) -> list[list]:
        """读取工作表所有现有数据（含表头）。"""
        try:
            rows = self.api.get_table_data(self.table_token, sheet_id)
            if not rows:
                return []
            print(f"[feishu] 读取现有数据: {len(rows)} 行")
            return rows
        except Exception as e:
            print(f"[feishu] 读取现有数据失败: {e}")
            return []

    def _incremental_update(self, sheet_id: str, existing_rows: list[list], results: list):
        """增量更新：覆盖已有 + 清理重复 + 追加新增。"""
        store_rows: dict[str, list[int]] = {}
        if existing_rows and len(existing_rows) > 1:
            for i, row in enumerate(existing_rows[1:], start=2):
                if row and row[0]:
                    name = str(row[0]).strip()
                    store_rows.setdefault(name, []).append(i)

        to_update: list[tuple[int, list[str]]] = []
        to_clear: list[int] = []
        to_append: list[list[str]] = []

        for r in results:
            row_data = self._result_to_row(r)
            store_name = getattr(r, 'store_name', '')

            if store_name in store_rows:
                rows = store_rows[store_name]
                to_update.append((rows[0], row_data))
                print(f"[feishu] 覆盖更新: {store_name} (行 {rows[0]})")
                for dup_row in rows[1:]:
                    to_clear.append(dup_row)
                    print(f"[feishu] 清理重复行: {store_name} (行 {dup_row})")
            else:
                to_append.append(row_data)
                print(f"[feishu] 新增追加: {store_name}")

        for row_num, row_data in to_update:
            try:
                self.api.write_table_data(self.table_token, f"{sheet_id}!A{row_num}:F{row_num}", [row_data])
            except Exception as e:
                print(f"[feishu] 行 {row_num} 更新失败: {e}")
                to_append.append(row_data)

        for row_num in to_clear:
            try:
                self.api.write_table_data(
                    self.table_token,
                    f"{sheet_id}!A{row_num}:F{row_num}",
                    [["" for _ in range(6)]],
                )
            except Exception as e:
                print(f"[feishu] 清理行 {row_num} 失败: {e}")

        if to_append:
            self.api.add_table_data(self.table_token, sheet_id, to_append)

    def _full_replace(self, sheet_id: str, all_rows: list[list]):
        """清空并重新写入全部数据。"""
        try:
            self.api.del_table_data(self.table_token, sheet_id, start_row=2)
        except Exception as e:
            print(f"[feishu] 清空数据失败: {e}")
        self.api.write_table_data(self.table_token, sheet_id, all_rows)
        print(f"[feishu] 全量写入完成: {len(all_rows) - 1} 条记录")

    @staticmethod
    def _result_to_row(r) -> list[str]:
        """
        将单个结果对象转换为飞书表格行。

        期望对象属性:
            store_name, collected_at, status, error, sites[]
            sites[].站点, sites[].状态, sites[].问题, sites[].业绩通知[]
            业绩通知[].主题, 业绩通知[].日期
        """
        status_lines = []
        policy_lines = []
        notification_lines = []

        sites = getattr(r, 'sites', [])
        for s in sites:
            site_name = getattr(s, '站点', '?')
            site_status = getattr(s, '状态', '?')
            status_lines.append(f"{site_name}-{site_status}")

            issue = getattr(s, '问题', None)
            policy_lines.append(f"{site_name}-{issue if issue and issue != '无' else '无'}")

            notifs = getattr(s, '业绩通知', [])
            if not notifs:
                notification_lines.append(f"{site_name}-无")
            else:
                items = [f"{n.get('主题', '')}-{n.get('日期', '')}" for n in notifs]
                notification_lines.append(f"{site_name}-[{', '.join(items)}]")

        store_name = getattr(r, 'store_name', '')
        collected_at = getattr(r, 'collected_at', '')
        status = getattr(r, 'status', '成功')
        error = getattr(r, 'error', '')

        if status == "成功":
            is_success = "成功"
        elif error:
            is_success = f"失败: {error}"
        else:
            is_success = "失败"

        return [
            store_name,
            collected_at,
            "\n".join(status_lines),
            "\n".join(policy_lines),
            "\n".join(notification_lines),
            is_success,
        ]
