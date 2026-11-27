import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from amazon_rpa import amazon_bulk_send as workflow, feishu_sync, runner, ziniao_browser


class DesktopRegressions(unittest.TestCase):
    def test_store_refresh_initializes_and_authorizes_new_ziniao_session(self):
        actions = []

        def respond(_api, request, **_options):
            action = request["action"]
            actions.append(action)
            if action == "getBrowserList":
                if actions[:-1] != ["updateCore", "applyAuth"]:
                    return {"statusCode": -10003}
                return {"statusCode": 0, "browserList": [{"browserName": "Demo", "browserOauth": "demo"}]}
            return {"statusCode": "0"}

        with patch.object(ziniao_browser, "api_port_ready", return_value=True), \
                patch.object(ziniao_browser.ZigniaoAPI, "_post", respond):
            stores = runner.discover_stores({"company": "fixture", "username": "fixture", "password": "demo"})
        self.assertEqual(actions, ["updateCore", "applyAuth", "getBrowserList"])
        self.assertEqual(stores, [{"id": "demo", "name": "Demo"}])

    def test_ziniao_error_displays_msg_without_echoing_password(self):
        api = ziniao_browser.ZigniaoAPI(18888, "fixture", "fixture", "fixture-password")
        with self.assertRaisesRegex(RuntimeError, r"\[applyAuth\].*code=-10003.*Device approval") as raised:
            api._check({"statusCode": -10003, "msg": "Device approval: fixture-password"}, "applyAuth")
        self.assertNotIn("fixture-password", str(raised.exception))

    def test_pending_followup_keeps_first_time_until_resolved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.object(workflow, "_order_ledger_dir", path), patch.object(workflow, "datetime") as clock:
                ledger = workflow._get_followup_not_sent_orders_file("Demo")
                ledger.write_text(
                    '{"order_ids": ["old"], "completed": {"done": {"completed_at": 1790000000}}}',
                    encoding="utf-8",
                )
                first_time = 1_790_000_100
                second_time = 1_790_000_200
                clock.now.return_value = datetime.fromtimestamp(first_time, timezone.utc)
                self.assertTrue(workflow.save_followup_not_sent_order("first", "Demo", sales_channel="Amazon.ca"))
                clock.now.return_value = datetime.fromtimestamp(second_time, timezone.utc)
                self.assertTrue(workflow.save_followup_not_sent_order("first", "Demo"))
                self.assertTrue(workflow.save_followup_not_sent_order("second", "Demo", sales_channel="Amazon.de"))
                self.assertEqual(json.loads(ledger.read_bytes())["recorded_at"],
                                 {"first": first_time, "second": second_time})
                self.assertEqual(json.loads(ledger.read_bytes())["sales_channels"],
                                 {"first": "Amazon.ca", "second": "Amazon.de"})
                workflow._clear_order_intent(ledger, "first")
                self.assertEqual(workflow.load_followup_not_sent_orders("Demo"), {"old", "second"})
                self.assertEqual(json.loads(ledger.read_bytes())["recorded_at"], {"second": second_time})
                self.assertEqual(json.loads(ledger.read_bytes())["sales_channels"], {"second": "Amazon.de"})
                self.assertTrue(workflow.save_followup_not_sent_order("done", "Demo"))
                self.assertEqual(workflow.load_followup_not_sent_orders("Demo"), {"old", "second"})
                self.assertEqual(json.loads(ledger.read_bytes())["completed"],
                                 {"done": {"completed_at": 1_790_000_000}})

    @unittest.skipUnless(os.name == "nt", "Windows startup options")
    def test_ziniao_starter_requests_minimized_without_activation(self):
        with tempfile.TemporaryDirectory() as directory:
            starter = Path(directory) / "starter.exe"
            starter.touch()
            with patch.object(ziniao_browser.subprocess, "Popen") as launch:
                self.assertTrue(ziniao_browser.launch_superbrowser(str(starter), wait=0))
        startup = launch.call_args.kwargs["startupinfo"]
        self.assertTrue(startup.dwFlags & ziniao_browser.subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(startup.wShowWindow, ziniao_browser.SW_SHOWMINNOACTIVE)

    @unittest.skipUnless(os.name == "nt", "Windows store window behavior")
    def test_cdp_connection_survives_unsupported_window_minimization(self):
        with patch.object(ziniao_browser, "sync_playwright") as playwright:
            browser = playwright.return_value.start.return_value.chromium.connect_over_cdp.return_value
            context, page = MagicMock(), MagicMock()
            browser.contexts, context.pages = [context], [page]
            page.context = context
            session = context.new_cdp_session.return_value
            session.send.side_effect = ziniao_browser.PlaywrightError("Unsupported")
            self.assertEqual(ziniao_browser.connect_to_store_cdp(9222)[1:], (browser, context, page))
        context.new_cdp_session.assert_called_once_with(page)
        session.detach.assert_called_once()

    def test_executor_uses_same_ledger_after_store_rename(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.multiple(workflow, _order_ledger_dir=path, REPORT_DIR=path):
                self.assertTrue(workflow.save_processed_order("sent", "Old name"))
                self.assertEqual(workflow.load_processed_orders("New name"), {"sent"})
                self.assertEqual((path / "order-history.txt").read_text(encoding="utf-8"), "sent\n")

    def test_task_feishu_settings_win_and_explicit_wiki_does_not_use_env_app_token(self):
        env = {"FEISHU_APP_TOKEN": "env-app", "FEISHU_EU_TABLE_ID": "tblEnv"}
        settings = {"feishu_wiki_token": "task-wiki", "feishu_eu_table_id": "tblTask"}
        with patch.dict(os.environ, env, clear=True), patch.object(feishu_sync, "_runner_settings", settings):
            client = feishu_sync.FeishuBitable("id", "secret", report_table_id="tblUS")
            self.assertEqual(client.app_token, "")
            self.assertEqual(feishu_sync._setting("feishu_wiki_token", "FEISHU_WIKI_TOKEN"), "task-wiki")
            self.assertEqual(feishu_sync._report_table_for_product("Widget(\u6b27\u89c4)", "tblUS"), "tblTask")
            settings["feishu_app_token"] = "task-app"
            self.assertEqual(feishu_sync.FeishuBitable("id", "secret", report_table_id="tblUS").app_token, "task-app")
            settings.clear()
            self.assertEqual(feishu_sync.FeishuBitable("id", "secret", report_table_id="tblUS").app_token, "env-app")

    def test_manual_followup_prompt_identifies_the_order(self):
        order = workflow.OrderInfo(order_id="111-1111111-1111111", asin="B000000001", sales_channel="Amazon.de")
        with patch.object(workflow, "_headless_prompt", return_value="done") as prompt:
            self.assertTrue(workflow._prompt_unmapped_site_manual(order))
        _, message, choices = prompt.call_args.args
        self.assertIn(order.order_id, message)
        self.assertIn(order.asin, message)
        self.assertEqual(choices, ["done", "skip"])

    def test_dry_run_stops_after_one_pdf_even_without_a_followup(self):
        self.assert_dry_run_sends_once(True, workflow.load_processed_orders)

    def test_dry_run_stops_after_an_unconfirmed_pdf_and_keeps_its_ledger(self):
        self.assert_dry_run_sends_once("unconfirmed", workflow.load_unconfirmed_orders, outcome="failed")

    def test_dry_run_followup_skip_keeps_the_pdf_ledger(self):
        self.assert_dry_run_sends_once(True, workflow.load_processed_orders, followup="skipped", outcome="skipped")

    def test_dry_run_fills_followup_without_sending(self):
        page = MagicMock()
        stop = threading.Event()
        with patch.multiple(workflow, random_delay=MagicMock(), _wait_messaging_loading_done=MagicMock(),
                            _click_send_button=MagicMock()):
            self.assertEqual(workflow._send_follow_up_message(page, "Demo", dry_run=True, stop_event=stop),
                             "skipped")
            page.locator.return_value.first.fill.assert_called_once_with("Demo")
            workflow._click_send_button.assert_not_called()
        self.assertTrue(stop.is_set())

    def test_manual_followup_skip_is_not_a_send_failure(self):
        page = MagicMock()
        order = workflow.OrderInfo(order_id="111-1111111-1111111", sales_channel="Amazon.de")
        with patch.multiple(
            workflow,
            _HEADLESS=True,
            _global_stop=None,
            _global_pause=None,
            random_delay=MagicMock(),
            _wait_page_ready=MagicMock(),
            safe_find=MagicMock(),
            _trigger_messaging_search=MagicMock(),
            _wait_messaging_loading_done=MagicMock(),
            _wait_conversation_open=MagicMock(return_value=True),
            _prompt_unmapped_site_manual=MagicMock(return_value=False),
            _send_follow_up_message=MagicMock(),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.verify_and_follow_up(
                page, order, "", dry_run=False, follow_up_messages={"Amazon.com": "Demo"}), "skipped")
            workflow._send_follow_up_message.assert_not_called()

    def test_desktop_uses_the_template_for_the_order_sales_channel(self):
        order = workflow.OrderInfo(order_id="111-1111111-1111111", sales_channel="Amazon.de")
        inbox = workflow.get_messages_page_url()
        page = MagicMock(url=inbox)
        templates = {"Amazon.com": "US follow-up", "Amazon.de": "German follow-up"}
        with patch.multiple(
            workflow, _get_messages_url=MagicMock(return_value=inbox), _global_stop=None, _global_pause=None,
            random_delay=MagicMock(), _wait_page_ready=MagicMock(), safe_find=MagicMock(),
            _trigger_messaging_search=MagicMock(), _wait_messaging_loading_done=MagicMock(return_value=True),
            _wait_conversation_open=MagicMock(return_value=True), _prompt_unmapped_site_manual=MagicMock(),
            _send_follow_up_message=MagicMock(return_value=False),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(workflow.verify_and_follow_up(
                page, order, "", dry_run=False, follow_up_messages=templates))
            workflow._send_follow_up_message.assert_called_once_with(
                page, "German follow-up", dry_run=False, stop_event=None)
            workflow._prompt_unmapped_site_manual.assert_not_called()

    def test_page_progress_counts_only_resolved_orders_and_resets_between_pages(self):
        asin = "B000000001"
        historical, sent, failed, disabled, invalid_link, cancelled, next_page = [
            workflow.OrderInfo(order_id=f"{index:03}-0000000-0000000", asin=asin)
            for index in range(1, 8)
        ]
        page = MagicMock(url="https://sellercentral.amazon.co.uk/orders-v3/search")
        holder = workflow.StatusHolder()
        snapshots = []
        holder.publish = lambda status: snapshots.append(status.order_outcomes)
        send = MagicMock(side_effect=[True, False, "disabled", None, "skipped"])
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = Path(directory)
            with patch.multiple(
                workflow,
                _HEADLESS=True,
                _order_ledger_dir=path,
                REPORT_DIR=path,
                open_store_via_api=MagicMock(return_value=9222),
                connect_to_store_cdp=MagicMock(return_value=(MagicMock(), MagicMock(), MagicMock(), page)),
                _poll_login=MagicMock(return_value=True),
                navigate_to_orders=MagicMock(return_value=True),
                _ensure_logged_in=MagicMock(return_value=True),
                search_asin=MagicMock(return_value=True),
                _iter_paid_order_pages=MagicMock(return_value=iter([
                    [historical, sent, failed, disabled, invalid_link, cancelled], [next_page],
                ])),
                _order_row_on_current_page=MagicMock(return_value=True),
                send_email_with_pdf=send,
                verify_and_follow_up=MagicMock(return_value=True),
                export_failed_records=MagicMock(return_value=""),
                show_failure_summary=MagicMock(),
                save_run_report=MagicMock(return_value=Path("unused.json")),
                sync_saved_report=MagicMock(return_value=(0, 0)),
            ):
                self.assertTrue(workflow.save_processed_order(historical.order_id, "Demo"))
                self.assertTrue(workflow.save_processed_order(next_page.order_id, "Demo"))
                summary = workflow.run_task(workflow.TaskConfig(store_name="Demo", asins=[asin], dry_run=False),
                                            test_mode=False, status_holder=holder)
                entries = (path / "order-outcomes.txt").read_text(encoding="utf-8").splitlines()
                self.assertEqual(entries, [
                    f"skipped\t{historical.order_id}", f"success\t{sent.order_id}",
                    f"failed\t{failed.order_id}\t发送 PDF\t发送 PDF失败", f"skipped\t{disabled.order_id}",
                    f"skipped\t{invalid_link.order_id}", f"skipped\t{cancelled.order_id}",
                    f"skipped\t{next_page.order_id}",
                ])
                self.assertEqual(workflow.load_processed_orders("Demo"),
                                 {historical.order_id, sent.order_id, next_page.order_id})
                self.assertEqual(workflow.load_disabled_orders("Demo"), {disabled.order_id})

        self.assertEqual(send.call_count, 5)
        self.assertEqual((summary["successCount"], summary["failCount"], summary["skipCount"]), (1, 1, 5))
        self.assertIn({"total": 6, "success": 0, "failed": 0, "skipped": 1}, snapshots)
        self.assertIn({"total": 6, "success": 1, "failed": 1, "skipped": 4}, snapshots)
        self.assertEqual(snapshots[-1], {"total": 1, "success": 0, "failed": 0, "skipped": 1})
        self.assertEqual((holder.status.order_index, holder.status.order_total), (6, 6))

    def test_followup_retry_asks_again_after_defer_and_never_sends_pdf(self):
        asin = "B000000001"
        retry_order, pdf_failure, conversation_failure, send_confirmed, skipped, navigation_failure = [
            workflow.OrderInfo(order_id=f"{i:03}-0000000-0000000", asin=asin)
            for i in range(1, 7)
        ]
        config = workflow.TaskConfig(store_name="Demo", asins=[asin], dry_run=False, follow_up_message="Demo")
        page = MagicMock(url="https://sellercentral.amazon.co.uk/orders-v3/search")

        def send_pdf(_page, order, _path, **options):
            if order is pdf_failure:
                options["on_step"]("上传 PDF")
                return False
            return True

        def verify(_page, order, message, **options):
            if "retry_case" in options:
                self.assertEqual(message, "Current follow-up")
                self.assertEqual(options["retry_case"], "original-case" if order.order_id == retry_order.order_id else "")
                original_site = "美国" if order.order_id == retry_order.order_id else ""
                self.assertEqual(workflow._get_messages_url(), workflow.get_messages_page_url(original_site))
                return retry_results[order.order_id].pop(0)
            if order is navigation_failure:
                return False
            options["on_followup_pending"]("")
            if order is retry_order:
                options["on_followup_pending"]("original-case")
                return None
            if order is send_confirmed:
                return True
            if order is skipped:
                return "skipped"
            return False

        retry_results = {retry_order.order_id: [False, True], conversation_failure.order_id: [False, True]}
        queued = set(retry_results)
        prompt = MagicMock(side_effect=["defer", "retry", "retry"])
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            queue = root / "followup-retry-task.json"
            with patch.multiple(
                workflow, _HEADLESS=True, _order_ledger_dir=root, _headless_prompt=prompt,
                open_store_via_api=MagicMock(return_value=9222),
                connect_to_store_cdp=MagicMock(return_value=(MagicMock(), MagicMock(), MagicMock(), page)),
                _poll_login=MagicMock(return_value=True), navigate_to_orders=MagicMock(return_value=True),
                _ensure_logged_in=MagicMock(return_value=True), search_asin=MagicMock(return_value=True),
                _iter_paid_order_pages=MagicMock(return_value=iter([[
                    retry_order, pdf_failure, conversation_failure, send_confirmed, skipped, navigation_failure,
                ]])),
                _order_row_on_current_page=MagicMock(return_value=True),
                send_email_with_pdf=MagicMock(side_effect=send_pdf), verify_and_follow_up=MagicMock(side_effect=verify),
                export_failed_records=MagicMock(return_value=""), build_report=MagicMock(return_value={}),
                save_run_report=MagicMock(return_value=Path("unused.json")), sync_saved_report=MagicMock(return_value=(0, 0)),
            ):
                def run(name, retry_file=queue):
                    report = root / name
                    report.mkdir()
                    with patch.object(workflow, "REPORT_DIR", report):
                        summary = workflow.run_task(config, test_mode=False, followup_retry_path=retry_file)
                    return summary, (report / "order-outcomes.txt").read_text(encoding="utf-8") if (
                        report / "order-outcomes.txt").exists() else ""

                initial, journal = run("initial")
                self.assertEqual(initial["failCount"], 4)
                self.assertIn(f"failed\t{pdf_failure.order_id}\t上传 PDF\t", journal)
                self.assertIn(f"failed\t{conversation_failure.order_id}\t查找订单对话\t", journal)
                entries = json.loads(queue.read_bytes())
                self.assertEqual(set(entries), queued)
                self.assertEqual(entries[conversation_failure.order_id]["case"], "")
                # Older releases saved a hash even when no template had been selected.
                entries[conversation_failure.order_id]["message_hash"] = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
                entries[retry_order.order_id].update(marketplace="美国", message_hash="old-template-hash")
                queue.write_text(json.dumps(entries), encoding="utf-8")
                workflow.send_email_with_pdf.reset_mock()
                workflow._iter_paid_order_pages.return_value = iter([[pdf_failure]])

                other, _ = run("other-task", root / "other-task.json")
                self.assertEqual(other["skipCount"], 1)
                self.assertIn(pdf_failure.order_id,
                              json.loads((root / "processed_manual_review_orders.json").read_bytes())["order_ids"])
                workflow._iter_paid_order_pages.return_value = iter([])
                prompt.assert_not_called()
                config.follow_up_message = "Current follow-up"
                run("defer")
                prompt.assert_called_once()
                self.assertEqual(set(json.loads(queue.read_bytes())), queued)
                uncertain, journal = run("uncertain")
                self.assertEqual(workflow._get_messages_url(), workflow.get_messages_page_url(config.marketplace))
                self.assertEqual(uncertain["failCount"], 2)
                self.assertIn(f"failed\t{retry_order.order_id}\t核对并补发回访\t", journal)
                self.assertIn(retry_order.order_id, workflow.load_followup_not_sent_orders("Demo"))
                confirmed, _ = run("confirmed")
                self.assertEqual(confirmed["successCount"], 2)
                self.assertEqual(json.loads(queue.read_bytes()), {})
                self.assertEqual(workflow.load_followup_not_sent_orders("Demo"), {skipped.order_id, navigation_failure.order_id})
                self.assertIn(retry_order.order_id, workflow.load_processed_orders("Demo"))
                workflow.send_email_with_pdf.assert_not_called()
                self.assertTrue(all(call.args[0] == "retry_followup" for call in prompt.call_args_list))
                self.assertEqual(prompt.call_count, 3)
                attempted = workflow.build_report.call_args.args[1]
                self.assertEqual(attempted, {asin: set()})

    def test_entering_messages_records_pending_even_without_a_conversation(self):
        order = workflow.OrderInfo(order_id="111-1111111-1111111")
        page = MagicMock(url=workflow.get_messages_page_url())
        pending = MagicMock()
        with patch.multiple(
            workflow, random_delay=MagicMock(), _wait_page_ready=MagicMock(),
            _get_messages_url=MagicMock(return_value=page.url), safe_find=MagicMock(return_value=None),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(workflow.verify_and_follow_up(
                page, order, "Demo", dry_run=False, on_followup_pending=pending), False)
            pending.assert_called_once_with("")
            pending.reset_mock()
            page.goto.side_effect = TimeoutError("The page opened but did not finish loading")
            self.assertIs(workflow.verify_and_follow_up(
                page, order, "Demo", dry_run=False, on_followup_pending=pending), False)
            pending.assert_called_once_with("")
            page.goto.side_effect = None
            pending.reset_mock()
            page.url = "https://sellercentral.amazon.co.uk/ap/signin"
            self.assertIs(workflow.verify_and_follow_up(
                page, order, "Demo", dry_run=False, on_followup_pending=pending), False)
            pending.assert_not_called()

    def test_message_page_keeps_pending_when_composer_or_send_confirmation_fails(self):
        order = workflow.OrderInfo(order_id="111-1111111-1111111")
        inbox = workflow.get_messages_page_url()
        page = MagicMock(url=inbox)
        pending = MagicMock()
        with patch.multiple(
            workflow, _get_messages_url=MagicMock(return_value=inbox), _global_stop=None, _global_pause=None,
            random_delay=MagicMock(), _wait_page_ready=MagicMock(), safe_find=MagicMock(),
            _trigger_messaging_search=MagicMock(), _wait_messaging_loading_done=MagicMock(return_value=True),
            _wait_conversation_open=MagicMock(return_value=False), _return_from_contact_buyer=MagicMock(return_value=False),
            _send_follow_up_message=MagicMock(return_value=False),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.verify_and_follow_up(
                page, order, "Demo", dry_run=False, on_followup_pending=pending), "input_unavailable")
            pending.assert_called_once_with("")
            workflow._send_follow_up_message.assert_not_called()
            pending.reset_mock()
            workflow._wait_conversation_open.return_value = True
            self.assertIsNone(workflow.verify_and_follow_up(
                page, order, "Demo", dry_run=False, on_followup_pending=pending))
            pending.assert_called_once_with("")
            workflow._send_follow_up_message.assert_called_once()

    def test_retry_without_case_id_requires_a_unique_order_and_verified_conversation(self):
        order = workflow.OrderInfo(order_id="111-1111111-1111111")
        inbox = workflow.get_messages_page_url()
        page = MagicMock(url=inbox)
        exact_result = page.locator.return_value
        exact_result.count.return_value = 1
        exact_result.get_attribute.return_value = "?cc=verified-case"
        exact_result.click.side_effect = lambda **_: setattr(page, "url", inbox + "&cc=verified-case")

        def wait_for_url(check, **_options):
            if not check(page.url):
                raise TimeoutError

        page.wait_for_url.side_effect = wait_for_url
        with patch.multiple(
            workflow, _get_messages_url=MagicMock(return_value=inbox), _global_stop=None, _global_pause=None,
            random_delay=MagicMock(), _wait_page_ready=MagicMock(), safe_find=MagicMock(),
            _trigger_messaging_search=MagicMock(), _wait_messaging_loading_done=MagicMock(return_value=True),
            _wait_conversation_open=MagicMock(return_value=True), _sent_follow_up_count=MagicMock(return_value=0),
            _send_follow_up_message=MagicMock(return_value=True),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(workflow.verify_and_follow_up(page, order, "Demo", dry_run=False, retry_case=""), True)
            workflow._send_follow_up_message.assert_called_once_with(
                page, "Demo", stop_event=None, retry_case="verified-case")
            exact_result.count.return_value = 2
            workflow._send_follow_up_message.reset_mock()
            self.assertIs(workflow.verify_and_follow_up(page, order, "Demo", dry_run=False, retry_case=""), False)
            workflow._send_follow_up_message.assert_not_called()
            exact_result.count.return_value = 1
            exact_result.click.side_effect = lambda **_: setattr(page, "url", inbox + "&cc=other-case")
            self.assertIs(workflow.verify_and_follow_up(page, order, "Demo", dry_run=False, retry_case=""), False)
            workflow._send_follow_up_message.assert_not_called()

    def test_retry_waits_for_sent_body_after_composer_is_available(self):
        page = MagicMock(url=workflow.get_messages_page_url() + "&cc=expected")
        body = page.locator(workflow.get_selectors("sent_message_body")[0]).first
        page.locator.return_value.count.return_value = 1
        with patch.multiple(
            workflow, _get_messages_url=MagicMock(return_value=workflow.get_messages_page_url()),
            _wait_messaging_loading_done=MagicMock(return_value=True), _global_stop=None, _global_pause=None,
        ), contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertTrue(workflow._retry_conversation_ready(page, "expected"))
            body.wait_for.assert_called_once_with(state="visible", timeout=8000)
            body.wait_for.side_effect = workflow.PlaywrightError("fixture timeout")
            self.assertFalse(workflow._retry_conversation_ready(page, "expected"))
            self.assertIn("已发送正文未加载", log.getvalue())

    def test_retry_checks_already_sent_message_and_clicks_only_once_if_absent(self):
        page = MagicMock()
        composer = page.locator.return_value
        button = composer.locator.return_value
        button.count.return_value = 1
        with patch.multiple(
            workflow, random_delay=MagicMock(), _wait_messaging_loading_done=MagicMock(return_value=True),
            _retry_conversation_ready=MagicMock(return_value=True), _global_stop=None, _global_pause=None,
            _sent_follow_up_count=MagicMock(return_value=1), _click_send_button=MagicMock(),
            _wait_for_follow_up_confirmation=MagicMock(return_value=True),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(workflow._send_follow_up_message(page, "Demo", retry_case="original-case"))
            button.click.assert_not_called()
            workflow._sent_follow_up_count.return_value = 0
            self.assertTrue(workflow._send_follow_up_message(page, "Demo", retry_case="original-case"))
            button.click.assert_called_once()
            workflow._click_send_button.assert_not_called()
            workflow._retry_conversation_ready.return_value = False
            self.assertFalse(workflow._send_follow_up_message(page, "Demo", retry_case="original-case"))
            self.assertEqual(button.click.call_count, 1)

    def assert_dry_run_sends_once(self, send_outcome, load_orders, followup=True, outcome="success"):
        page = MagicMock()
        page.url = "https://sellercentral.amazon.co.uk/orders-v3/search"
        first = workflow.OrderInfo(order_id="111-1111111-1111111", asin="B000000001")
        second = workflow.OrderInfo(order_id="222-2222222-2222222", asin=first.asin)
        config = workflow.TaskConfig(store_name="Demo", asins=[first.asin], dry_run=True)
        stop = threading.Event()
        holder = workflow.StatusHolder()
        send = MagicMock(return_value=send_outcome)
        if followup == "skipped":
            config.follow_up_message = "Demo"
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = Path(directory)
            with patch.multiple(
                workflow,
                _HEADLESS=True,
                _order_ledger_dir=path,
                REPORT_DIR=path,
                open_store_via_api=MagicMock(return_value=9222),
                connect_to_store_cdp=MagicMock(return_value=(MagicMock(), MagicMock(), MagicMock(), page)),
                _poll_login=MagicMock(return_value=True),
                navigate_to_orders=MagicMock(return_value=True),
                _ensure_logged_in=MagicMock(return_value=True),
                _build_date_range_param=MagicMock(return_value=""),
                search_asin=MagicMock(return_value=True),
                _iter_paid_order_pages=MagicMock(return_value=iter([[first, second]])),
                _order_row_on_current_page=MagicMock(return_value=True),
                send_email_with_pdf=send,
                verify_and_follow_up=MagicMock(return_value=followup),
                export_failed_records=MagicMock(return_value=""),
                build_report=MagicMock(return_value={}),
                save_run_report=MagicMock(return_value=Path("unused.json")),
                sync_saved_report=MagicMock(return_value=(0, 0)),
            ):
                workflow.run_task(config, test_mode=False, stop_event=stop, status_holder=holder)
                self.assertEqual(load_orders("Demo"), {first.order_id})
                record = (path / "order-outcomes.txt").read_text(encoding="utf-8").strip().split("\t")
                self.assertEqual(record[:2], [outcome, first.order_id])
                if outcome == "failed":
                    self.assertEqual(record[2], "确认 PDF 发送结果")
                if followup == "skipped":
                    self.assertEqual(workflow.load_followup_not_sent_orders("Demo"), {first.order_id})
                if send_outcome == "unconfirmed":
                    later = path / "later"
                    later.mkdir()
                    workflow._iter_paid_order_pages.return_value = iter([[first]])
                    with patch.object(workflow, "REPORT_DIR", later):
                        summary = workflow.run_task(config, test_mode=False, status_holder=workflow.StatusHolder())
                    self.assertEqual(summary["skipCount"], 1)
                    self.assertEqual((later / "order-outcomes.txt").read_text(encoding="utf-8"),
                                     f"skipped\t{first.order_id}\n")
                    self.assertEqual(load_orders("Demo"), {first.order_id})
        send.assert_called_once()
        self.assertTrue(stop.is_set())
        self.assertIs(holder.status.state, workflow.RunState.STOPPED)


if __name__ == "__main__":
    unittest.main()
