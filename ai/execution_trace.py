"""Sample the running search thread. The viewer reads complete JSON lines only."""

import json
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache, wraps
from pathlib import Path
from uuid import uuid4

from utils.paths import PROJECT_ROOT
from utils.logger import log_warn


@lru_cache(maxsize=512)
def source_path(filename):
    path = Path(filename)
    if not path.is_absolute():
        return None
    try:
        relative = path.resolve().relative_to(PROJECT_ROOT)
    except (ValueError, OSError):
        return None
    if relative.parts[0] in {"ai", "core", "utils"} and relative.suffix == ".py":
        if relative.as_posix() not in {"ai/execution_trace.py", "ai/analysis_log.py"}:
            return relative.as_posix()
    return None


class ExecutionTrace:
    def __init__(self, folder, ai, board, entry):
        self.ai = ai
        self.entry = entry
        self.thread_id = threading.get_ident()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.files = set()
        self.started = time.monotonic()
        self.last = 0.0
        self.tool_id = None
        self.profile_installed = False
        self.disabled = False
        record = getattr(ai, "record", None)
        if record:
            path = record.path.with_suffix(".lines")
        else:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            path = Path(folder) / f"{stamp}_{ai.name}_{uuid4().hex[:6]}.lines"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.out = path.open("x", encoding="utf-8", newline="\n")
        try:
            self.write(dict(kind="start", algo=ai.name, ply=board.move_count+1, player=ai.player))
            self.worker = threading.Thread(target=self.run, daemon=True, name="ACBP source sampler")
            self.worker.start()
        except Exception:
            self.out.close()
            raise

    def observe_returns(self):
        # Sampling only from a timer thread biases CPython towards places where
        # SQLite releases the GIL. Sample in the search thread as well.
        monitoring = getattr(sys, "monitoring", None)
        if monitoring:
            for tool_id in (3, 4):
                try:
                    monitoring.use_tool_id(tool_id, "ACBP execution view")
                except ValueError:
                    continue
                self.tool_id = tool_id
                monitoring.register_callback(tool_id, monitoring.events.PY_RETURN, self.on_return)
                monitoring.set_events(tool_id, monitoring.events.PY_RETURN)
                return
        if sys.getprofile() is None:
            sys.setprofile(self.on_profile)
            self.profile_installed = True

    def on_return(self, code, offset, value):
        if time.monotonic() - self.last >= .1 and threading.get_ident() == self.thread_id:
            if source_path(code.co_filename):
                self.sample(sys._getframe(1))

    def on_profile(self, frame, event, arg):
        if event == "return" and time.monotonic() - self.last >= .1:
            if source_path(frame.f_code.co_filename):
                self.sample(frame)

    def write(self, data):
        self.out.write(json.dumps(data, ensure_ascii=False) + "\n")
        self.out.flush()

    def sample(self, frame):
        with self.lock:
            now = time.monotonic()
            if self.disabled or now - self.last < .08:
                return
            stack = []
            while frame:
                code = frame.f_code
                path = source_path(code.co_filename)
                if path:
                    stack.append((path, getattr(code, "co_qualname", code.co_name), frame.f_lineno))
                if code is self.entry:
                    break
                frame = frame.f_back
            if not frame or not stack:
                return
            self.last = now
            try:
                for name, _, _ in stack:
                    if name not in self.files:
                        content = (Path(PROJECT_ROOT) / name).read_text(encoding="utf-8-sig")
                        self.write(dict(kind="source", file=name, text=content))
                        self.files.add(name)
                record = getattr(self.ai, "record", None)
                self.write(dict(kind="sample", ms=round((now-self.started)*1000),
                                step=getattr(record, "step", 0), stack=stack[::-1]))
            except (OSError, UnicodeError) as exc:
                self.disabled = True
                log_warn(f"源码采样中断：{exc}")

    def run(self):
        while not self.stop.wait(.10):
            if time.monotonic() - self.last > .22:
                self.sample(sys._current_frames().get(self.thread_id))

    def finish(self, status):
        if self.tool_id is not None:
            monitor = sys.monitoring
            monitor.set_events(self.tool_id, 0)
            monitor.register_callback(self.tool_id, monitor.events.PY_RETURN, None)
            monitor.free_tool_id(self.tool_id)
        if self.profile_installed:
            sys.setprofile(None)
        self.stop.set()
        self.worker.join()
        try:
            self.write(dict(kind="end", status=status))
        except OSError as exc:
            log_warn(f"无法保存源码采样结束标记：{exc}")
        finally:
            self.out.close()


def trace_execution(method):
    @wraps(method)
    def run(ai, board, on_progress=None):
        folder = getattr(ai, "analysis_dir", None) or getattr(ai.config, "analysis_dir", None)
        if not folder:
            return method(ai, board, on_progress)
        try:
            trace = ExecutionTrace(folder, ai, board, method.__code__)
        except (OSError, RuntimeError) as exc:
            log_warn(f"无法开启源码采样：{exc}")
            return method(ai, board, on_progress)
        ai.execution_trace = trace
        status = "搜索中断"
        try:
            trace.observe_returns()
            result = method(ai, board, on_progress)
            status = "本手完成"
            return result
        finally:
            trace.finish(status)
            ai.execution_trace = None
    return run
