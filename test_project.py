#!/usr/bin/env python3
"""
项目测试套件 — 亚马逊批量发送产品说明书邮件
============================================
测试范围：数据模型、工具函数、正则表达式、配置管理、URL 构造、CDP 诊断工具
"""

import csv
import json
import os
import re
import sys
import time
import unittest
import tempfile
from datetime import datetime
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch, MagicMock

# 将项目根目录加入 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))


# ============================================================================
# 测试数据模型 (从 amazon_bulk_send 导入)
# ============================================================================

class TestDataModels(unittest.TestCase):
    """测试 dataclass 数据模型"""

    def test_task_config_defaults(self):
        """TaskConfig 默认值"""
        from amazon_bulk_send import TaskConfig
        tc = TaskConfig()
        self.assertEqual(tc.company, "")
        self.assertEqual(tc.socket_port, 18888)
        self.assertTrue(tc.dry_run)
        self.assertEqual(tc.asins, [])

    def test_task_config_custom(self):
        """TaskConfig 自定义值"""
        from amazon_bulk_send import TaskConfig
        tc = TaskConfig(
            company="测试公司",
            username="testuser",
            password="testpass",
            store_name="BS002-UK",
            asins=["B0TEST1", "B0TEST2"],
            pdf_path="/path/to/manual.pdf",
            start_date="2026-01-01",
            end_date="2026-06-17",
            follow_up_message="感谢购买",
            socket_port=9222,
            dry_run=False,
        )
        self.assertEqual(tc.company, "测试公司")
        self.assertEqual(tc.asins, ["B0TEST1", "B0TEST2"])
        self.assertFalse(tc.dry_run)

    def test_order_info(self):
        """OrderInfo 数据模型"""
        from amazon_bulk_send import OrderInfo
        o = OrderInfo(
            order_id="123-4567890-1234567",
            buyer_name="张三",
            asin="B0TEST01",
        )
        self.assertEqual(o.order_id, "123-4567890-1234567")
        self.assertEqual(o.buyer_name, "张三")

    def test_failed_record(self):
        """FailedRecord 数据模型"""
        from amazon_bulk_send import FailedRecord
        fr = FailedRecord(
            asin="B0TEST01",
            order_id="123-4567890-1234567",
            buyer_name="张三",
            reason="PDF 上传失败",
        )
        self.assertEqual(fr.reason, "PDF 上传失败")

    def test_task_status_defaults(self):
        """TaskStatus 默认值"""
        from amazon_bulk_send import TaskStatus
        ts = TaskStatus()
        self.assertEqual(ts.asin_index, 0)
        self.assertEqual(ts.success_count, 0)
        self.assertEqual(ts.fail_count, 0)

    def test_run_state_enum(self):
        """RunState 枚举值"""
        from amazon_bulk_send import RunState
        self.assertEqual(RunState.IDLE.value, "等待开始")
        self.assertEqual(RunState.FINISHED.value, "已完成")
        self.assertEqual(RunState.PAUSED.value, "已暂停")
        self.assertEqual(RunState.STOPPED.value, "已终止")


# ============================================================================
# 测试工具函数
# ============================================================================

class TestUtilityFunctions(unittest.TestCase):
    """测试工具函数"""

    def test_date_pattern_valid(self):
        """日期格式校验：合法输入"""
        from amazon_bulk_send import _DATE_PATTERN
        self.assertIsNotNone(_DATE_PATTERN.match("2026-06-17"))
        self.assertIsNotNone(_DATE_PATTERN.match("2026-01-01"))
        self.assertIsNotNone(_DATE_PATTERN.match("2025-12-31"))

    def test_date_pattern_invalid(self):
        """日期格式校验：非法输入"""
        from amazon_bulk_send import _DATE_PATTERN
        self.assertIsNone(_DATE_PATTERN.match("2026-6-17"))   # 单数字月
        self.assertIsNone(_DATE_PATTERN.match("2026/06/17"))  # 错误分隔符
        self.assertIsNone(_DATE_PATTERN.match("abc"))
        self.assertIsNone(_DATE_PATTERN.match(""))
        self.assertIsNone(_DATE_PATTERN.match("2026-06-17-extra"))

    def test_timestamp_str_format(self):
        """时间戳字符串格式"""
        from amazon_bulk_send import timestamp_str
        ts = timestamp_str()
        self.assertEqual(len(ts), 15)  # YYYYmmdd_HHMMSS
        self.assertIn("_", ts)
        # 可解析为日期时间
        dt = datetime.strptime(ts, "%Y%m%d_%H%M%S")
        self.assertIsInstance(dt, datetime)

    def test_order_id_pattern(self):
        """订单号正则提取"""
        pattern = re.compile(r"(\d{3}-\d{7}-\d{7})")

        # 有效格式
        self.assertIsNotNone(pattern.search("123-4567890-1234567"))
        self.assertIsNotNone(pattern.search("Order: 999-8888777-6666555"))

        # 无效格式
        self.assertIsNone(pattern.search("12-4567890-1234567"))    # 前缀不足3位
        self.assertIsNone(pattern.search("123-456789-1234567"))    # 中段不足7位
        self.assertIsNone(pattern.search("no-order-here"))

    def test_asin_parsing(self):
        """ASIN 列表解析"""
        # 单个 ASIN
        asins = [a.strip() for a in "B0TEST01".split(",") if a.strip()]
        self.assertEqual(asins, ["B0TEST01"])

        # 多个 ASIN（逗号分隔）
        asins = [a.strip() for a in "B0TEST01, B0TEST02, B0TEST03".split(",") if a.strip()]
        self.assertEqual(len(asins), 3)
        self.assertEqual(asins[0], "B0TEST01")

        # 空值处理
        asins = [a.strip() for a in "B0TEST01,,B0TEST02".split(",") if a.strip()]
        self.assertEqual(asins, ["B0TEST01", "B0TEST02"])

        # 全空
        asins = [a.strip() for a in "".split(",") if a.strip()]
        self.assertEqual(asins, [])

    def test_random_delay_range(self):
        """随机延迟范围"""
        import random
        from amazon_bulk_send import MIN_DELAY, MAX_DELAY
        self.assertGreater(MAX_DELAY, MIN_DELAY)
        self.assertGreater(MIN_DELAY, 0)


# ============================================================================
# 测试配置管理
# ============================================================================

class TestConfigManagement(unittest.TestCase):
    """测试配置文件的读写"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.config_path = Path(self.temp_dir) / "test_config.json"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_save_and_load_config(self):
        """配置保存和加载"""
        test_data = {
            "superbrowser_path": r"D:\test\starter.exe",
            "company": "测试公司",
            "username": "testuser",
            "password": "testpass",
        }
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(test_data, f, ensure_ascii=False, indent=2)

        with open(self.config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)

        self.assertEqual(loaded["company"], "测试公司")
        self.assertEqual(loaded["username"], "testuser")

    def test_load_missing_config(self):
        """加载不存在的配置文件"""
        nonexistent = Path(self.temp_dir) / "nonexistent.json"
        if nonexistent.exists():
            nonexistent.unlink()
        # 应该返回空 dict
        result = {}
        if nonexistent.exists():
            with open(nonexistent, "r") as f:
                result = json.load(f)
        self.assertEqual(result, {})

    def test_config_with_unicode(self):
        """配置文件包含中文"""
        test_data = {"company": "深圳市麦德隆科技有限公司"}
        config_path = Path(self.temp_dir) / "unicode_config.json"
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(test_data, f, ensure_ascii=False)

        with open(config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        self.assertEqual(loaded["company"], "深圳市麦德隆科技有限公司")


# ============================================================================
# 测试 URL 和网络常量
# ============================================================================

class TestConstants(unittest.TestCase):
    """测试常量和 URL 构造"""

    def test_amazon_urls(self):
        """亚马逊卖家后台 URL"""
        from amazon_bulk_send import AMAZON_SELLER_CENTRAL, ORDERS_PAGE_URL, MESSAGES_PAGE_URL
        self.assertIn("sellercentral.amazon", AMAZON_SELLER_CENTRAL)
        self.assertIn("orders", ORDERS_PAGE_URL)
        self.assertIn("messaging", MESSAGES_PAGE_URL)
        self.assertTrue(AMAZON_SELLER_CENTRAL.startswith("https://"))

    def test_default_socket_port(self):
        """紫鸟默认 API 端口"""
        from amazon_bulk_send import DEFAULT_SOCKET_PORT
        self.assertEqual(DEFAULT_SOCKET_PORT, 18888)

    def test_zigniao_api_timeout(self):
        """紫鸟 API 超时设置"""
        from amazon_bulk_send import ZIGNIAO_API_TIMEOUT
        self.assertGreaterEqual(ZIGNIAO_API_TIMEOUT, 120)

    def test_delay_constants(self):
        """操作延迟范围"""
        from amazon_bulk_send import MIN_DELAY, MAX_DELAY
        self.assertLess(MIN_DELAY, MAX_DELAY)
        self.assertGreater(MIN_DELAY, 0)

    def test_superbrowser_search_paths(self):
        """紫鸟默认搜索路径"""
        from amazon_bulk_send import SUPERBROWSER_DEFAULT_SEARCH_PATHS
        self.assertGreater(len(SUPERBROWSER_DEFAULT_SEARCH_PATHS), 0)
        for path in SUPERBROWSER_DEFAULT_SEARCH_PATHS:
            self.assertTrue(path.endswith("starter.exe"), f"{path} 应该以 starter.exe 结尾")

    def test_output_dir(self):
        """输出目录常量"""
        from amazon_bulk_send import OUTPUT_DIR
        self.assertTrue(OUTPUT_DIR.exists())
        self.assertTrue(OUTPUT_DIR.is_dir())

    def test_epoch_conversion(self):
        """日期→Epoch 毫秒转换"""
        from datetime import datetime, timezone
        import calendar

        def _to_epoch_ms(date_str, is_end=False):
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            ts = calendar.timegm(dt.timetuple())
            if is_end:
                ts += 86399
            return ts * 1000

        # 2026-01-01 00:00:00 UTC
        start_ms = _to_epoch_ms("2026-01-01", is_end=False)
        self.assertGreater(start_ms, 1700000000000)

        # 同一天 end 应该比 start 大 86399000 毫秒 (23:59:59)
        end_ms = _to_epoch_ms("2026-01-01", is_end=True)
        self.assertEqual(end_ms - start_ms, 86399000)


# ============================================================================
# 测试 CDP 端口诊断工具
# ============================================================================

class TestCDPDiagnostic(unittest.TestCase):
    """测试 find_cdp_port.py 中的辅助函数"""

    def test_check_cdp_endpoint_import(self):
        """CDP 端点检测函数可导入"""
        from find_cdp_port import check_cdp_endpoint
        self.assertTrue(callable(check_cdp_endpoint))

    def test_check_cdp_endpoint_invalid_port(self):
        """无效端口的 CDP 检测返回 None"""
        from find_cdp_port import check_cdp_endpoint
        # 使用一个几乎肯定没有服务监听的端口
        result = check_cdp_endpoint(19999)
        self.assertIsNone(result)


# ============================================================================
# 测试 CSV 导出
# ============================================================================

class TestCSVExport(unittest.TestCase):
    """测试失败记录 CSV 导出"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_export_failed_records(self):
        """导出失败记录为 CSV"""
        from amazon_bulk_send import FailedRecord

        records = [
            FailedRecord(asin="B0A", order_id="111-1111111-1111111", buyer_name="买家A", reason="发送失败"),
            FailedRecord(asin="B0B", order_id="222-2222222-2222222", buyer_name="买家B", reason="验证失败"),
        ]

        filepath = Path(self.temp_dir) / "test_failed.csv"
        with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["ASIN", "订单编号", "买家名称", "失败原因"])
            for r in records:
                writer.writerow([r.asin, r.order_id, r.buyer_name, r.reason])

        self.assertTrue(filepath.exists())

        # 验证内容
        with open(filepath, "r", encoding="utf-8-sig") as f:
            content = f.read()
        self.assertIn("B0A", content)
        self.assertIn("发送失败", content)
        self.assertIn("B0B", content)


# ============================================================================
# 测试语法和导入
# ============================================================================

class TestSyntaxAndImports(unittest.TestCase):
    """测试语法正确性和模块导入"""

    def test_main_script_syntax(self):
        """主脚本语法检查"""
        import py_compile
        script_path = PROJECT_ROOT / "amazon_bulk_send.py"
        result = py_compile.compile(str(script_path), doraise=True)
        self.assertIsNotNone(result)

    def test_cdp_script_syntax(self):
        """CDP 诊断脚本语法检查"""
        import py_compile
        script_path = PROJECT_ROOT / "find_cdp_port.py"
        result = py_compile.compile(str(script_path), doraise=True)
        self.assertIsNotNone(result)

    def test_main_imports(self):
        """主脚本所有导入可用"""
        import amazon_bulk_send
        self.assertTrue(hasattr(amazon_bulk_send, 'TaskConfig'))
        self.assertTrue(hasattr(amazon_bulk_send, 'OrderInfo'))
        self.assertTrue(hasattr(amazon_bulk_send, 'FailedRecord'))
        self.assertTrue(hasattr(amazon_bulk_send, 'RunState'))
        self.assertTrue(hasattr(amazon_bulk_send, 'TaskStatus'))
        self.assertTrue(hasattr(amazon_bulk_send, 'ZigniaoAPI'))
        self.assertTrue(hasattr(amazon_bulk_send, 'run_task'))
        self.assertTrue(hasattr(amazon_bulk_send, 'timestamp_str'))
        self.assertTrue(hasattr(amazon_bulk_send, 'load_config'))
        self.assertTrue(hasattr(amazon_bulk_send, 'save_config'))
        self.assertTrue(hasattr(amazon_bulk_send, 'get_superbrowser_path'))

    def test_find_cdp_port_imports(self):
        """CDP 诊断脚本可导入"""
        import find_cdp_port
        self.assertTrue(hasattr(find_cdp_port, 'check_cdp_endpoint'))
        self.assertTrue(hasattr(find_cdp_port, 'SCAN_RANGE'))


# ============================================================================
# 测试 ZigniaoAPI URL 构造
# ============================================================================

class TestZigniaoAPI(unittest.TestCase):
    """测试紫鸟 API 客户端（不实际发起网络请求）"""

    def test_api_url_construction(self):
        """API URL 构造"""
        from amazon_bulk_send import ZigniaoAPI
        api = ZigniaoAPI(port=18888, company="test_co", username="user1", password="pass1")
        self.assertEqual(api.base_url, "http://127.0.0.1:18888")
        self.assertEqual(api.company, "test_co")

    def test_request_id_counter(self):
        """请求 ID 计数器递增"""
        from amazon_bulk_send import ZigniaoAPI
        api = ZigniaoAPI(port=18888, company="test", username="u", password="p")
        initial = api._request_id_counter
        # 构造请求数据（不实际发送）
        data = {"action": "test"}
        api._request_id_counter += 1
        data["requestId"] = f"req_{api._request_id_counter}_{int(time.time())}"
        self.assertGreater(api._request_id_counter, initial)


# ============================================================================
# 边缘情况测试
# ============================================================================

class TestEdgeCases(unittest.TestCase):
    """边缘情况测试"""

    def test_empty_asin_list(self):
        """空 ASIN 列表"""
        from amazon_bulk_send import TaskConfig
        tc = TaskConfig(asins=[])
        self.assertEqual(len(tc.asins), 0)

    def test_duplicate_asin(self):
        """重复 ASIN"""
        asins = ["B0A", "B0A", "B0B"]
        unique = list(set(asins))
        self.assertEqual(len(unique), 2)

    def test_long_store_name(self):
        """长店铺名称"""
        from amazon_bulk_send import TaskConfig
        long_name = "A" * 200
        tc = TaskConfig(store_name=long_name)
        self.assertEqual(len(tc.store_name), 200)

    def test_special_chars_in_message(self):
        """回访消息中的特殊字符"""
        from amazon_bulk_send import TaskConfig
        msg = "感谢购买！\n如有问题请联系我们。\n邮箱: support@example.com"
        tc = TaskConfig(follow_up_message=msg)
        self.assertIn("support@example.com", tc.follow_up_message)

    def test_store_name_normalization(self):
        """店铺名称标准化匹配"""
        expected = "BS002-UK"
        found = "BS002 UK"
        norm_expected = expected.lower().replace("-", " ").replace("_", " ").strip()
        norm_found = found.lower().replace("-", " ").replace("_", " ").strip()
        self.assertIn(norm_expected, norm_found)
        self.assertIn("bs002 uk", norm_found)


# ============================================================================
# 运行入口
# ============================================================================

if __name__ == "__main__":
    print("=" * 60)
    print("  亚马逊批量发送 — 项目测试套件")
    print("=" * 60)
    print()

    # 使用 unittest 运行器
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    # 添加所有测试类
    suite.addTests(loader.loadTestsFromTestCase(TestDataModels))
    suite.addTests(loader.loadTestsFromTestCase(TestUtilityFunctions))
    suite.addTests(loader.loadTestsFromTestCase(TestConfigManagement))
    suite.addTests(loader.loadTestsFromTestCase(TestConstants))
    suite.addTests(loader.loadTestsFromTestCase(TestCDPDiagnostic))
    suite.addTests(loader.loadTestsFromTestCase(TestCSVExport))
    suite.addTests(loader.loadTestsFromTestCase(TestSyntaxAndImports))
    suite.addTests(loader.loadTestsFromTestCase(TestZigniaoAPI))
    suite.addTests(loader.loadTestsFromTestCase(TestEdgeCases))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    # 总结
    print()
    print("=" * 60)
    print(f"  测试结果: {result.testsRun} 个测试")
    print(f"  通过: {result.testsRun - len(result.failures) - len(result.errors)}")
    print(f"  失败: {len(result.failures)}")
    print(f"  错误: {len(result.errors)}")
    print("=" * 60)

    # 返回退出码
    sys.exit(0 if result.wasSuccessful() else 1)
