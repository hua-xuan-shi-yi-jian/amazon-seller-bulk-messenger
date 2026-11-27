"""Run one Amazon task over private stdin/stdout pipes."""

import argparse
from contextlib import contextmanager, redirect_stdout
from dataclasses import fields
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid

from .app_logging import capture_logs

MAX_FRAME = 1024 * 1024


@contextmanager
def lock_data(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "execution.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Runner:
    def __init__(self, *, fixture=False):
        self.fixture = fixture
        self.wire = sys.stdout.buffer
        self.write_lock = threading.Lock()
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.run_id = None
        self.worker = None
        self.prompt = None
        self.answer = None
        self.seq = 0

    def emit(self, kind, payload=None, request_id=None):
        with self.write_lock:
            message = {"v": 1, "type": kind}
            if self.run_id:
                message["runId"] = self.run_id
            if request_id is not None:
                message["requestId"] = request_id
            elif kind != "hello":
                self.seq += 1
                message["seq"] = self.seq
            if payload is not None:
                message["payload"] = payload
            self.wire.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wire.flush()

    def ask(self, kind, message, choices):
        with self.condition:
            self.prompt = {"promptId": uuid.uuid4().hex, "kind": kind,
                           "message": message, "choices": choices}
            self.answer = None
            self.emit("prompt", self.prompt)
            self.condition.wait_for(lambda: self.answer is not None or self.stop.is_set())
            answer = self.answer
            self.prompt = None
            if self.stop.is_set():
                raise RuntimeError("用户终止任务")
            self.emit("state", {"status": "running"})
            return answer

    def pause_point(self):
        if self.pause.is_set():
            self.emit("state", {"status": "paused"})
            with self.condition:
                self.condition.wait_for(lambda: not self.pause.is_set() or self.stop.is_set())
            if not self.stop.is_set():
                self.emit("state", {"status": "running"})
        if self.stop.is_set():
            raise RuntimeError("用户终止任务")

    def accept(self, frame):
        request_id = frame.get("requestId")
        candidate = frame.get("runId")
        if (frame.get("v") != 1 or not isinstance(request_id, str) or not request_id
                or not isinstance(candidate, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", candidate)):
            raise ValueError("无效协议请求")
        kind = frame.get("type")
        payload = frame.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("无效请求数据")
        if kind == "start" and self.worker is None:
            self.run_id = candidate
            self.emit("ack", request_id=request_id)
            self.worker = threading.Thread(target=self.run, args=(payload,), daemon=True)
            self.worker.start()
            return
        if candidate != self.run_id or self.worker is None:
            raise ValueError("运行编号不匹配")
        with self.condition:
            if kind == "prompt_response":
                if (self.prompt is None or self.answer is not None
                        or payload.get("promptId") != self.prompt["promptId"]
                        or payload.get("choice") not in self.prompt["choices"]):
                    raise ValueError("人工确认已失效或选项无效")
                self.answer = payload["choice"]
            elif kind == "stop":
                self.stop.set()
                self.pause.clear()
            elif kind == "pause" and not self.stop.is_set():
                self.pause.set()
            elif kind == "resume" and not self.stop.is_set():
                self.pause.clear()
            else:
                raise ValueError("当前运行无法接受此操作")
            self.emit("ack", {"command": kind}, request_id=request_id)
            if kind == "stop":
                self.emit("state", {"status": "stopping"})
            self.condition.notify_all()

    def simulate(self):
        print("模拟执行器已启动。")
        outcomes = {"total": 6, "failed": 0, "success": 0, "skipped": 0}
        for step, outcome in enumerate(("success", "success", "skipped", "failed", "success", "success"), 1):
            self.pause_point()
            outcomes[outcome] += 1
            self.emit("progress", {"stage": "模拟执行", "orderIndex": step, "orderTotal": 6,
                                   "orderOutcomes": outcomes})
            if step == 3:
                answer = self.ask("fixture", "确认继续模拟任务？", ["continue", "cancel"])
                if answer == "cancel":
                    self.stop.set()
                    self.pause_point()
            time.sleep(0.4)
        return {"outcome": "completed", "successCount": outcomes["success"],
                "failCount": outcomes["failed"], "skipCount": outcomes["skipped"], "feishuSync": "simulated"}

    def run(self, payload):
        result = {"outcome": "failed", "feishuSync": "pending_review"}
        try:
            root = Path(payload["dataDir"])
            if not root.is_absolute():
                raise ValueError("运行数据目录必须是绝对路径")
            with lock_data(root), capture_logs(
                root, self.run_id, payload.get("config"),
                display=lambda line: self.emit("log", {"message": line}),
            ) as log:
                try:
                    log("INFO", "任务开始。")
                    self.emit("state", {"status": "running"})
                    self.pause_point()
                    if self.fixture:
                        result = self.simulate()
                    else:
                        ledger_dir = Path(payload.get("ledgerDir", ""))
                        if ledger_dir.parent != root / "output" / "stores" or not ledger_dir.is_dir():
                            raise ValueError("店铺订单账本目录无效，请更新桌面应用或检查数据目录")
                        task_id = payload.get("taskId")
                        if task_id is not None:
                            if not isinstance(task_id, str) or str(uuid.UUID(task_id)) != task_id:
                                raise ValueError("任务 ID 格式无效")
                        result = self.run_workflow(root, ledger_dir, payload["config"], task_id)
                except Exception as error:
                    if self.stop.is_set():
                        result["outcome"] = "stopped"
                    else:
                        message = str(error) if isinstance(error, ValueError) else (
                            f"执行器运行失败（{type(error).__name__}）。")
                        log("ERROR", message)
                log("INFO", f"任务结束，状态 {result['outcome']}。")
        except Exception:
            if self.stop.is_set():
                result["outcome"] = "stopped"
            else:
                with capture_logs(None, self.run_id, display=lambda line: self.emit("log", {"message": line})) as log:
                    log("ERROR", "执行器初始化失败，请检查运行数据目录。")
        finally:
            self.emit("result", result)
            # stdin is owned by the daemon control reader and may still be blocked.
            os._exit(0)

    def run_workflow(self, root, ledger_dir, settings, task_id=None):
        report_dir = root / "output" / self.run_id
        report_dir.mkdir(parents=True, exist_ok=True)
        os.environ["AMAZON_RPA_DATA_DIR"] = str(root)
        os.environ["AMAZON_RPA_REPORT_DIR"] = str(report_dir)
        from . import amazon_bulk_send as workflow, feishu_sync
        from .task_models import RunState, StatusHolder, TaskConfig

        config = task_config(settings, TaskConfig, workflow.parse_follow_up_messages)
        if config.marketplace and config.marketplace not in workflow.MARKETPLACE_OPTIONS:
            raise ValueError("请填写有效的亚马逊站点名称，例如美国、英国。")
        if any(channel not in workflow.SALES_CHANNEL_OPTIONS for channel in config.sales_channels):
            raise ValueError("实发站点使用 Amazon.com、Amazon.co.uk 等销售渠道名称。")
        workflow._headless_prompt = self.ask
        workflow._headless_settings = settings
        workflow._headless_pause_point = self.pause_point
        workflow._order_ledger_dir = ledger_dir
        feishu_sync._runner_settings = settings
        (report_dir / "order-history.txt").touch()
        (report_dir / "order-outcomes.txt").touch()
        holder = StatusHolder(store_name=config.store_name)

        def publish(status):
            self.emit("progress", {
                "stage": status.state.value,
                "orderIndex": status.order_index,
                "orderTotal": status.order_total,
                "asinIndex": status.asin_index,
                "asinTotal": status.asin_total,
                "successCount": status.success_count,
                "failCount": status.fail_count,
                "orderOutcomes": status.order_outcomes,
            })

        holder.publish = publish
        retry_file = ledger_dir / f"followup-retry-{task_id}.json" if task_id else None
        summary = workflow.run_task(config, test_mode=False, stop_event=self.stop,
                                    pause_event=self.pause, status_holder=holder,
                                    followup_retry_path=retry_file)
        for key in ("report", "failures"):
            if summary[key]:
                summary[key] = Path(summary[key]).relative_to(root).as_posix()
        return {
            **summary,
            "outcome": ("stopped" if self.stop.is_set() or holder.status.state is RunState.STOPPED
                        else "completed" if holder.status.state is RunState.FINISHED else "failed"),
        }

    def serve(self):
        self.emit("hello", {"runnerVersion": "0.1.0", "fixture": self.fixture, "orderLedger": "store-id"})
        while True:
            raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
            if not raw or len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
                break
            frame = None
            try:
                frame = json.loads(raw)
                if not isinstance(frame, dict):
                    raise ValueError("消息必须是 JSON 对象")
                self.accept(frame)
            except (ValueError, UnicodeError):
                request_id = frame.get("requestId") if isinstance(frame, dict) else None
                self.emit("error", {"message": "请求无效或操作已失效。"},
                          request_id=request_id if isinstance(request_id, str) else None)
        if self.worker:
            with self.condition:
                self.stop.set()
                self.pause.clear()
                self.condition.notify_all()
            self.worker.join()


def task_config(settings, model, parse_messages):
    if not isinstance(settings, dict):
        raise ValueError("任务配置必须是对象")
    for key in ("company", "username", "password", "store_name"):
        if not isinstance(settings.get(key), str) or not settings[key].strip():
            raise ValueError("请补全紫鸟账号、密码及店铺名称。")
    path = Path(settings.get("pdf_path", ""))
    if path.suffix.lower() != ".pdf" or not path.is_absolute() or not path.is_file():
        raise ValueError("请选择可读的本地 PDF 文件。")
    asins_raw = settings.get("asins", "")
    asins = [item.strip().upper() for item in re.split(r"[,，\s]+", asins_raw) if item.strip()]
    if not asins or any(not re.fullmatch(r"[A-Z0-9]{10}", item) for item in asins):
        raise ValueError("请输入有效的 10 位 ASIN。")
    try:
        first, last = (date.fromisoformat(settings.get(key, "")) for key in ("start_date", "end_date"))
    except (TypeError, ValueError):
        raise ValueError("请填写有效的起止日期。") from None
    if first > last:
        raise ValueError("开始日期晚于结束日期。")
    port = settings.get("socket_port", 18888)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("紫鸟端口无效。")
    if settings.get("superbrowser_path"):
        starter = Path(settings["superbrowser_path"])
        if not starter.is_absolute() or not starter.is_file() or starter.name.lower() != "starter.exe":
            raise ValueError("紫鸟启动程序路径无效。")
    followup = settings.get("followup_text", "")
    messages = settings.get("followup_messages")
    if messages is None:
        messages = parse_messages(followup)
    elif not isinstance(messages, dict) or not all(
        isinstance(site, str) and isinstance(text, str) for site, text in messages.items()
    ):
        raise ValueError("回访方案格式无效。")
    values = {field.name: settings[field.name] for field in fields(model) if field.name in settings}
    values.update(asins=list(dict.fromkeys(asins)), socket_port=port,
                  sales_channels=[value.strip() for value in settings.get("sales_channels", [])
                                  if value.strip()],
                  follow_up_message=followup, follow_up_messages=messages,
                  product_table_url=settings.get("feishu_product_table_url")
                  or settings.get("feishu_product_sheet_url", ""))
    return model(**values)


def discover_stores(settings):
    from .ziniao_browser import ZigniaoAPI, api_port_ready, find_superbrowser_path, launch_superbrowser

    credentials = [settings.get(key, "") for key in ("company", "username", "password")]
    if not all(isinstance(value, str) and value.strip() for value in credentials):
        raise ValueError("请在设置中填写紫鸟公司、用户名和密码。")
    port = settings.get("socket_port", 18888)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("紫鸟 API 端口无效。")
    if not api_port_ready(port):
        saved_path = settings.get("superbrowser_path") or ""
        if saved_path and (not Path(saved_path).is_absolute() or Path(saved_path).name.lower() != "starter.exe"):
            raise ValueError("请选择紫鸟客户端 starter.exe。")
        path = find_superbrowser_path(saved_path=saved_path)
        if not path or not launch_superbrowser(path, port, wait=0):
            raise ValueError("紫鸟客户端无法启动，请检查设置中的客户端路径。")
        deadline = time.monotonic() + 15
        while not api_port_ready(port):
            if time.monotonic() >= deadline:
                raise ValueError("紫鸟 API 未就绪，请检查客户端后刷新。")
            time.sleep(0.25)
    api = ZigniaoAPI(port, *credentials)
    api.update_core()
    api.apply_auth()
    records = api.get_browser_list()
    stores = {(item["browserName"], str(item["browserOauth"])) for item in records
              if isinstance(item.get("browserName"), str) and item.get("browserOauth")}
    return [{"id": oauth, "name": name} for name, oauth in sorted(stores, key=lambda item: (item[0].casefold(), item[1]))]


def serve_store_list(fixture):
    runner = Runner(fixture=fixture)
    try:
        raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
        frame = json.loads(raw) if len(raw) <= MAX_FRAME and raw.endswith(b"\n") else {}
        if frame.get("v") != 1 or frame.get("type") != "list_stores":
            raise ValueError("无效的店铺刷新请求。")
        if fixture:
            stores = [{"id": "demo-us", "name": "演示店铺 · 美国"}, {"id": "demo-eu", "name": "演示店铺 · 欧洲"}]
        else:
            with redirect_stdout(sys.stderr):
                stores = discover_stores(frame["payload"]["config"])
        runner.emit("stores", {"stores": stores}, request_id="list-stores")
    except (ValueError, RuntimeError) as error:
        runner.emit("error", {"message": str(error)}, request_id="list-stores")
    except (KeyError, AttributeError, TypeError):
        runner.emit("error", {"message": "紫鸟返回的店铺数据格式无效。"}, request_id="list-stores")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdio", action="store_true", required=True)
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--list-stores", action="store_true")
    args = parser.parse_args()
    if args.list_stores:
        serve_store_list(args.fixture)
    else:
        Runner(fixture=args.fixture).serve()


if __name__ == "__main__":
    main()
