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
# 前两个数指明哪次函数调用、哪一行代码。后两个数记录树事件序号和已用毫秒数。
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
        # 有搜索树时，两份文件共用同一个文件名主体。
        # .sqlite 存树，.lines 存源码和执行顺序。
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
        # 每条记录的长度相同。先攒成一批再压缩保存，
        # 窗口要回看某一行时只需读对应的那一批。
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
            # 比如 select_move 调用了 _search。
            # 沿 f_back 往回找，就能知道是哪一行把程序带到了这里。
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
            # 同一个函数可能从不同地方被叫到。
            # 把上一层、调用行和当前函数一起编号，回放时才能还原路径。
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
        # Python 即将执行一行代码时会通知这里。
        # 循环回到同一行也会再次通知，所以它会反复高亮。
        elif event == "line" and not self.disabled:
            try:
                now = time.perf_counter()
                # count 是这手棋触发的第几次行事件。
                # 即使代码从第 90 行跳回第 80 行，这个计数仍会增加。
                self.count += 1
                # 把执行行和当时的树事件序号记在一起，便于从搜索树定位到代码。
                self.batch.extend(LINE.pack(self.frames[id(frame)], frame.f_lineno,
                                            self.record.step if self.record else 0,
                                            int((now - self.started) * 1000)))
                if now >= self.next_check:
                    self.next_check = now + .1
                    self.pulse(now)
                    self.flush()
                    # 定期检查有没有新打开的代码窗口。
                    # 即使搜索已经开始，窗口也能跟上后面的步骤。
                    if self.viewer is None:
                        for path in self.path.parent.glob(".acbp-*.watch"):
                            if self.permit(path) is not None:
                                self.viewer = path
                                break
                elif len(self.batch) >= 4096 * LINE.size:
                    self.flush()
                # 有窗口要求逐行查看时，
                # 先让窗口显示将要执行的这一行，等它放行后再继续。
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
        # 搜索暂停时也要定期通知对局窗口“进程仍在工作”，
        # 让它知道等待读代码属于正常情况。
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
            # 先把最新的树节点和源码位置都写出去，
            # 这样暂停时两个窗口能看到刚才的搜索进度。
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
                # 如果窗口已经关闭或长时间没有更新标记，
                # 就结束等待，避免 AI 一直停在这里。
                if permit is None:
                    self.viewer = None
                    return
                # 例如程序正在等这一手的第 28 次高亮，
                # 只有对应第 28 次的指令才能让它继续一步。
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
        # 普通对局没设记录目录时，直接调用算法。
        # 已经在跟踪外层搜索时，也沿用原来的跟踪过程。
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
            # 从这里开始接收 Python 的调用和逐行执行通知。
            # 本手选步结束后，在 finally 中恢复原来的设置。
            sys.settrace(trace.alongside(previous) if previous else trace.on_call)
            result = method(ai, board, on_progress)
            status = "本手完成"
            return result
        finally:
            sys.settrace(previous)
            move_clock.reset(token)
            trace.finish(status)
    return run
