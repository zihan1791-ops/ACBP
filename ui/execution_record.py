"""Index a growing trace by byte offset and decode source lines on demand."""

import base64
import bisect
import json
import time
import zlib

from ai.execution_trace import LINE


# 为逐行记录建立文件位置索引，查看某一行时才解压它所在的数据块。
class LineHistory:
    def __init__(self, path):
        self.path = path
        self.starts = []
        self.offsets = []
        self.frames = {}
        self.count = 0
        self.cached = (-1, None)

    def append_block(self, offset, count):
        self.starts.append(self.count)
        self.offsets.append(offset)
        self.count += count

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError(index)
        block = bisect.bisect_right(self.starts, index) - 1
        if block != self.cached[0]:
            with self.path.open("rb") as stream:
                stream.seek(self.offsets[block])
                item = json.loads(stream.readline())
            data = item
            if item["kind"] == "lines":
                try:
                    data = zlib.decompress(base64.b64decode(item["data"], validate=True))
                except zlib.error as exc:
                    raise ValueError("逐行记录数据损坏") from exc
                if len(data) != item["n"] * LINE.size:
                    raise ValueError("逐行记录长度不匹配")
            self.cached = block, data
        data = self.cached[1]
        if isinstance(data, dict):  # Older recordings contain individual stack samples.
            return data
        context, line, step, ms = LINE.unpack_from(data, (index-self.starts[block])*LINE.size)
        stack = []
        # 从当前函数沿父调用向上查，拼出这一时刻的函数栈和每层停留的行号。
        while context:
            frame = self.frames[context]
            stack.append((frame["file"], frame["name"], line))
            context, line = frame["parent"], frame["caller"]
        return dict(ms=ms, step=step, stack=stack[::-1])

    def at_step(self, step):
        return bisect.bisect_right(self, step, key=lambda item: item["step"]) - 1


class Samples:
    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.sources = {}
        self.samples = LineHistory(path)
        self.info = {}
        self.end = ""
        self.viewer = None
        self.waiting = 0   # One-based sequence number of a worker's pre-execution stop.
        self.last_activity = 0

    def read(self, time_budget=None):
        start = self.offset
        deadline = time.monotonic() + time_budget if time_budget is not None else None
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            for raw in stream:
                # 搜索进程可能还在写最后一条记录，读到换行符后再把它纳入索引。
                if not raw.endswith(b"\n"):
                    break
                item = json.loads(raw)
                kind = item["kind"]
                if kind == "start":
                    self.info = item
                elif kind == "source":
                    self.sources[item["file"]] = item["text"]
                elif kind == "frame":
                    self.samples.frames[item["id"]] = item
                elif kind == "lines":
                    self.samples.append_block(self.offset, item["n"])
                elif kind == "sample" and item["stack"]:
                    self.samples.append_block(self.offset, 1)
                elif kind == "wait":
                    self.viewer, self.waiting = item["viewer"], item["at"]
                elif kind == "end":
                    self.end = item["status"]
                self.offset += len(raw)
                if deadline is not None and time.monotonic() >= deadline:
                    break
        if self.offset != start:
            self.last_activity = time.monotonic()
