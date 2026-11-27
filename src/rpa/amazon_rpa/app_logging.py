"""Logging for both desktop entry points."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import logging
import os
import re
import sys
import threading
import time

from loguru import logger

FORMAT = "{time:YYYY-MM-DD HH:mm:ss.SSS Z} | {level: <8} | {extra[run_id]} | {extra[source]} | {message}"
ROTATION = "10 MB"
RETENTION = 7 * 24 * 60 * 60
LOG_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}(?:\.\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}(?:\.\d+)?)?\.log")
PREFIX = re.compile(r"^\s*\[(DEBUG|DIAG|诊断[^]]*|INFO|WARN(?:ING)?|ERROR|FAIL|CRITICAL)\]\s*")
LEVELS = {"DIAG": "DEBUG", "WARN": "WARNING", "FAIL": "ERROR"}
PRIVATE = re.compile(
    r"buyer|买家|候选|authorization|credential|cookie|response|响应|password|token|secret|"
    r"page[_ -]?source|traceback|页面文本摘要|输入内容|回访(?:消息)?(?:内容|文本)",
    re.I,
)
ORDER_ID = re.compile(r"(?<!\d)\d{3}-\d{7}-\d{7}(?!\d)")
URL = re.compile(r"https?://[^\s\"'<>，）]+", re.I)
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _prune(directory):
    cutoff = time.time() - RETENTION
    for path in directory.iterdir():
        if path.is_symlink() or not LOG_NAME.fullmatch(path.name):
            continue
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _enabled(name, default):
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() not in {"0", "false", "off"}


def _level(name):
    value = os.environ.get(name, "INFO").strip().upper()
    return value if value in {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"} else "INFO"


class _Stream:
    encoding = "utf-8"

    def __init__(self, emit, default):
        self.emit = emit
        self.default = default
        self.local = threading.local()

    def write(self, text):
        frame = sys._getframe(1)
        source = f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_name}:{frame.f_lineno}"
        pending, previous_source = getattr(self.local, "pending", ("", source))
        lines = (pending + text).split("\n")
        trailing = lines.pop()
        self.local.pending = (trailing, source if lines or not pending else previous_source)
        for index, line in enumerate(lines):
            self._line(line, previous_source if index == 0 else source)
        return len(text)

    def _line(self, line, source):
        if not line.strip():
            return
        match = PREFIX.match(line)
        level = match.group(1) if match else self.default
        level = "DEBUG" if level.startswith("诊断") else LEVELS.get(level, level)
        self.emit(level, line[match.end():] if match else line.strip(), source)

    def flush(self):
        pending, source = getattr(self.local, "pending", ("", "?"))
        self.local.pending = ("", source)
        self._line(pending, source)

    def isatty(self):
        return False


class _StandardHandler(logging.Handler):
    def __init__(self, emit):
        super().__init__()
        self.send = emit

    def emit(self, record):
        level = record.levelname if record.levelname in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} else "INFO"
        self.send(level, record.getMessage(), f"{record.name}:{record.funcName}:{record.lineno}")


@contextmanager
def capture_logs(data_dir, run_id, settings=None, *, display=None, console_default=False):
    """Emit a single UTF-8 log line to each enabled destination."""
    settings = settings if isinstance(settings, dict) else {}
    sensitive = sorted({
        value for mapping in (os.environ, settings) for key, value in mapping.items()
        if isinstance(value, str) and value and any(
            word in key.lower() for word in ("secret", "password", "token", "followup_text")
        )
    }, key=len, reverse=True)
    logger.remove()
    console = sys.stderr
    bound = logger.bind(run_id=run_id)
    options = {"format": FORMAT, "colorize": False, "backtrace": False, "diagnose": False, "catch": False}
    if display is not None:
        logger.add(lambda line: display(line.rstrip("\n")), level=_level("AMAZON_LOG_UI_LEVEL"), **options)
    if console is not None and _enabled("AMAZON_LOG_CONSOLE", console_default):
        logger.add(console, level=_level("AMAZON_LOG_CONSOLE_LEVEL"), **options)
    sink = None

    def emit(level, message, source=None):
        nonlocal sink
        if source is None:
            frame = sys._getframe(1)
            source = f"{frame.f_globals.get('__name__', '?')}:{frame.f_code.co_name}:{frame.f_lineno}"
        for value in sensitive:
            message = message.replace(value, "<已隐藏>")
        if PRIVATE.search(message):
            message = "[详情已隐藏]"
        message = URL.sub("<URL>", ORDER_ID.sub("<订单>", message))
        message = CONTROL.sub(" ", message).strip()[:4000]
        try:
            bound.bind(source=source).log(level, message)
        except OSError:
            if sink is not None:
                failed_sink, sink = sink, None
                try:
                    logger.remove(failed_sink)
                    bound.bind(source=__name__).warning("日志文件写入失败，本次运行继续显示实时日志。")
                except OSError:
                    pass

    if data_dir is not None and _enabled("AMAZON_LOG_FILE", True):
        try:
            directory = data_dir / "logs"
            directory.mkdir(parents=True, exist_ok=True)
            _prune(directory)
            sink = logger.add(
                directory / f"{run_id}.log", level=_level("AMAZON_LOG_FILE_LEVEL"),
                rotation=ROTATION, encoding="utf-8", **options,
            )
        except OSError:
            emit("WARNING", "无法打开日志文件，本次运行继续显示实时日志。", __name__)

    out, err = _Stream(emit, "INFO"), _Stream(emit, "ERROR")
    handler = _StandardHandler(emit)
    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    root.handlers = [handler]
    root.setLevel(logging.DEBUG)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            yield emit
    finally:
        out.flush()
        err.flush()
        root.handlers = old_handlers
        root.setLevel(old_level)
        try:
            logger.remove()
        except OSError:
            pass
