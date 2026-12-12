"""Record Python line events and, with a live viewer, wait before executing each line."""

import base64
import json
import struct
import sys
import time
import zlib
from datetime import datetime
from functools import lru_cache, wraps
from pathlib import Path
from uuid import uuid4

from utils.helpers import move_clock
from utils.logger import log_warn
from utils.paths import PROJECT_ROOT


# Context id, source line, tree step and elapsed milliseconds, in execution order.
LINE = struct.Struct("<IIII")
LEASE_SECONDS = 4


@lru_cache(maxsize=512)
def source_path(filename):
    path = Path(filename)
    if not path.is_absolute():
        return None
    try:
        relative = path.resolve().relative_to(PROJECT_ROOT)
    except (ValueError, OSError):
        return None
    # 只跟随项目里的搜索、规则和工具代码，跳过记录器自身的调用。
    if relative.parts[0] in {"ai", "core", "utils"} and relative.suffix == ".py":
        if relative.as_posix() not in {"ai/execution_trace.py", "ai/analysis_log.py"}:
            return relative.as_posix()
    return None


class ExecutionTrace:
    def __init__(self, folder, ai, board, entry):
        self.entry = entry
        self.record = getattr(ai, "record", None)
        self.heartbeat = getattr(ai, "_analysis_heartbeat", None)
        if self.record:
            self.path = self.record.path.with_suffix(".lines")
        else:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            self.path = Path(folder) / f"{stamp}_{ai.name}_{uuid4().hex[:6]}.lines"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.files = set()
        self.contexts = {}
        self.frames = {}
        self.batch = bytearray()
        self.count = 0
        self.started = time.perf_counter()
        self.wait_time = self.next_check = self.next_heartbeat = 0.0
        self.viewer = None
        self.disabled = False
        self.out = self.path.open("x", encoding="utf-8", newline="\n")
        try:
            self.write(dict(kind="start", mode="line", algo=ai.name, ply=board.move_count+1, player=ai.player))
            self.out.flush()
        except Exception:
            self.out.close()
            raise

    def clock(self):
        return time.perf_counter() - self.wait_time

    def write(self, data):
        self.out.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")

    def flush(self):
        if self.batch:
            packed = base64.b64encode(zlib.compress(self.batch, 1)).decode("ascii")
            self.write(dict(kind="lines", n=len(self.batch)//LINE.size, data=packed))
            self.batch.clear()
        self.out.flush()

    def on_call(self, frame, event, arg):
        if self.disabled or event != "call":
            return None
        code = frame.f_code
        path = source_path(code.co_filename)
        if not path:
            return None
        parent = caller_line = 0
        if code is not self.entry:
            caller = frame.f_back
            while caller is not None and id(caller) not in self.frames:
                caller = caller.f_back
            if caller is None:
                return None
            parent, caller_line = self.frames[id(caller)], caller.f_lineno
        try:
            # 每个源文件首次出现时保存当时的文本，回放时行号始终对应这份源码。
            if path not in self.files:
                self.write(dict(kind="source", file=path, text=(Path(PROJECT_ROOT) / path).read_text(encoding="utf-8-sig")))
                self.files.add(path)
            key = (parent, caller_line, code)
            context = self.contexts.get(key)
            if context is None:
                context = len(self.contexts) + 1
                self.contexts[key] = context
                self.write(dict(kind="frame", id=context, parent=parent, caller=caller_line,
                                file=path, name=getattr(code, "co_qualname", code.co_name)))
            self.frames[id(frame)] = context
            return self.on_event
        except (OSError, UnicodeError) as exc:
            self.fail(exc)
            return None

    def on_event(self, frame, event, arg):
        if event == "return":
            self.frames.pop(id(frame), None)
        elif event == "line" and not self.disabled:
            try:
                now = time.perf_counter()
                self.count += 1
                # 把执行行和当时的树事件序号记在一起，便于从搜索树定位到代码。
                self.batch.extend(LINE.pack(self.frames[id(frame)], frame.f_lineno,
                                            self.record.step if self.record else 0,
                                            int((now - self.started) * 1000)))
                if now >= self.next_check:
                    self.next_check = now + .1
                    self.pulse(now)
                    self.flush()
                    if self.viewer is None:
                        for path in self.path.parent.glob(".acbp-*.watch"):
                            if self.permit(path) is not None:
                                self.viewer = path
                                break
                elif len(self.batch) >= 4096 * LINE.size:
                    self.flush()
                if self.viewer:
                    self.wait_for_display()
            except (OSError, UnicodeError, struct.error) as exc:
                self.fail(exc)
        return self.on_event

    def alongside(self, previous):
        # Preserve an IDE debugger or a coverage tool attached to this thread.
        def trace_call(frame, event, arg):
            other = previous(frame, event, arg)
            ours = self.on_call(frame, event, arg)
            if other is None:
                return ours
            if ours is None:
                return other

            def both(frame, event, arg):
                nonlocal other
                other = other(frame, event, arg) or other
                ours(frame, event, arg)
                return both
            return both
        return trace_call

    def fail(self, exc):
        self.disabled = True
        log_warn(f"源码逐行记录中断：{exc}")

    def pulse(self, now):
        if self.heartbeat and now >= self.next_heartbeat:
            self.next_heartbeat = now + .5
            self.heartbeat()

    @staticmethod
    def permit(path):
        try:
            if time.time() - path.stat().st_mtime < LEASE_SECONDS:
                return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        return None

    def wait_for_display(self):
        started = time.perf_counter()
        try:
            if self.record:
                self.record.commit()
            self.flush()
            self.write(dict(kind="wait", viewer=self.viewer.name, at=self.count))
            self.out.flush()
            # 放行指令必须同时匹配本手记录和当前行事件序号，单步才只走一次。
            expected = f"{self.path.name}\n{self.count}"
            next_alive = started + 1
            while True:
                permit = self.permit(self.viewer)
                if permit is None:
                    self.viewer = None
                    return
                if permit == expected:
                    return
                now = time.perf_counter()
                self.pulse(now)
                if now >= next_alive:
                    self.write(dict(kind="alive"))
                    self.out.flush()
                    next_alive = now + 1
                time.sleep(.012)
        finally:
            # 把等待源码窗口的时间单独累计，计算搜索用时的时候扣除。
            self.wait_time += time.perf_counter() - started

    def finish(self, status):
        try:
            self.flush()
            self.write(dict(kind="end", status="逐行记录中断" if self.disabled else status))
        except OSError as exc:
            log_warn(f"无法保存源码记录：{exc}")
        finally:
            try:
                self.out.close()
            except OSError as exc:
                log_warn(f"无法关闭源码记录：{exc}")


def trace_execution(method):
    @wraps(method)
    def run(ai, board, on_progress=None):
        folder = getattr(ai, "analysis_dir", None) or getattr(ai.config, "analysis_dir", None)
        if not folder or move_clock.get() is not time.perf_counter:
            return method(ai, board, on_progress)
        try:
            trace = ExecutionTrace(folder, ai, board, method.__code__)
        except (OSError, RuntimeError) as exc:
            log_warn(f"无法开启源码逐行记录：{exc}")
            return method(ai, board, on_progress)
        previous = sys.gettrace()
        token = move_clock.set(trace.clock)
        status = "搜索中断"
        try:
            sys.settrace(trace.alongside(previous) if previous else trace.on_call)
            result = method(ai, board, on_progress)
            status = "本手完成"
            return result
        finally:
            sys.settrace(previous)
            move_clock.reset(token)
            trace.finish(status)
    return run
