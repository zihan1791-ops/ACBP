"""Read the AI worker's source snapshots in a separate, modeless Tk window."""

import bisect
import io
import json
import keyword
import tkinter as tk
import tokenize
from tkinter import ttk

from . import analyzer_style as style


class Samples:
    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.sources = {}
        self.samples = []
        self.steps = []
        self.info = {}
        self.end = ""

    def read(self):
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            for raw in stream:
                if not raw.endswith(b"\n"):
                    break
                item = json.loads(raw)
                if item["kind"] == "start":
                    self.info = item
                elif item["kind"] == "source":
                    self.sources[item["file"]] = item["text"]
                elif item["kind"] == "sample" and item["stack"]:
                    self.samples.append(item)
                    self.steps.append(item["step"])
                elif item["kind"] == "end":
                    self.end = item["status"]
                self.offset += len(raw)


class ExecutionWindow:
    def __init__(self, parent):
        self.window = tk.Toplevel(parent)
        self.window.title("ACBP · 执行代码")
        self.window.geometry("990x680")
        self.window.minsize(670, 450)
        self.window.configure(bg=style.PAPER)
        style.masthead(self.window, "执行代码")
        body = ttk.Frame(self.window, padding=(16, 12))
        body.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        self.hold = ttk.Button(bar, text="固定画面", command=self.toggle)
        self.hold.pack(side="left")
        ttk.Button(bar, text="上一采样", command=lambda: self.advance(-1)).pack(side="left", padx=4)
        ttk.Button(bar, text="下一采样", command=lambda: self.advance(1)).pack(side="left")
        self.status = tk.StringVar()
        ttk.Label(body, textvariable=self.status, style="Muted.TLabel").pack(fill="x", pady=(8, 10))
        panes = ttk.Panedwindow(body, orient="horizontal")
        panes.pack(fill="both", expand=True)
        sidebar = ttk.Frame(panes)
        editor = ttk.Frame(panes)
        panes.add(sidebar, weight=1)
        panes.add(editor, weight=4)
        ttk.Label(sidebar, text="调用栈", style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        frame_list = ttk.Frame(sidebar)
        frame_list.pack(fill="both", expand=True)
        self.frames = tk.Listbox(frame_list, width=25, relief="flat", borderwidth=0,
                                bg=style.WHITE, fg=style.INK, selectbackground="#dce6ff",
                                selectforeground=style.BLUE, font=(style.MONO,10),
                                exportselection=False, activestyle="none")
        horizontal = ttk.Scrollbar(frame_list, orient="horizontal", command=self.frames.xview)
        horizontal.pack(side="bottom", fill="x")
        self.frames.configure(xscrollcommand=horizontal.set)
        self.frames.pack(fill="both", expand=True)
        self.frames.bind("<<ListboxSelect>>", self.select_frame)
        self.location = tk.StringVar(value="源码")
        ttk.Label(editor, textvariable=self.location, style="Section.TLabel").pack(anchor="w", pady=(0, 6))
        panel = ttk.Frame(editor)
        panel.pack(fill="both", expand=True)
        self.source = tk.Text(panel, font=(style.MONO,11), wrap="none", width=45, height=16,
                              bg="#182339", fg="#e8edf8", relief="flat", insertwidth=0,
                              selectbackground="#485c81", padx=10, pady=9, spacing3=2)
        sy = ttk.Scrollbar(panel, command=self.source.yview)
        sx = ttk.Scrollbar(panel, orient="horizontal", command=self.source.xview)
        self.source.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        self.source.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        for tag, color in [("number", "#94a5c2"), ("keyword", "#b9b2ff"),
                           ("comment", "#9aaec8"), ("string", "#a6dacc")]:
            self.source.tag_configure(tag, foreground=color)
        self.source.tag_configure("active", background="#354e82")
        self.source.configure(state="disabled")
        self.feed = self.display_key = self.file_key = None
        self.index = -1
        self.frozen = False

    def toggle(self):
        self.frozen = not self.frozen
        self.hold.configure(text="恢复跟随" if self.frozen else "固定画面")
        if self.feed and self.index >= 0:
            self.show(self.index)

    def advance(self, delta):
        if self.feed and self.feed.samples:
            if not self.frozen:
                self.toggle()
            self.show(max(0, min(self.index + delta, len(self.feed.samples)-1)))

    def empty(self, message):
        self.status.set(message)
        if self.display_key is not None:
            self.frames.delete(0, "end")
            self.source.configure(state="normal")
            self.source.delete("1.0", "end")
            self.source.configure(state="disabled")
        self.location.set("源码")
        self.display_key = self.file_key = None
        self.index = -1

    def reset(self):
        if self.frozen:
            self.toggle()
        self.feed = None
        self.empty("等待新的搜索采样")

    def sync(self, folder, tree_path, step):
        if self.frozen:
            return
        if not folder:
            self.empty("从搜索分析器启动对局，或打开一组已有记录。")
            return
        try:
            if step is not None and tree_path:
                path = tree_path.with_suffix(".lines")
            else:
                path = max(folder.glob("*.lines"), default=None)
                if tree_path and (not path or tree_path.stem > path.stem):
                    path = tree_path.with_suffix(".lines")
            if not path or not path.exists():
                self.feed = None
                self.empty("这手记录没有源码采样。" if tree_path else "等待 AI 开始思考")
                return
            if not self.feed or self.feed.path != path:
                self.feed = Samples(path)
                self.empty("正在读取源码采样")
            self.feed.read()
            index = (len(self.feed.samples)-1 if step is None else
                     bisect.bisect_right(self.feed.steps, step)-1)
            if index < 0:
                self.empty("本手尚无可显示的源码采样" if step is None else "该事件之前尚无源码采样")
                return
            self.show(index)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.empty(f"无法读取源码采样 · {exc}")

    def show(self, index):
        feed = self.feed
        sample = feed.samples[index]
        side = "黑方" if feed.info["player"] == 1 else "白方"
        state = "固定画面" if self.frozen else feed.end or "最近采样"
        self.status.set(f'第 {feed.info["ply"]} 手   {side} · {feed.info["algo"]}     '
                        f'{state}     采样 {index+1}/{len(feed.samples)}   +{sample["ms"]} ms')
        key = (feed.path, index)
        if key == self.display_key:
            return
        self.display_key = key
        self.index = index
        self.frames.delete(0, "end")
        # Innermost call first, with outer callers directly underneath.
        for _, name, line in reversed(sample["stack"]):
            self.frames.insert("end", f" {name}  · {line}")
        self.frames.selection_set(0)
        self.paint_frame(0)

    def select_frame(self, _):
        selected = self.frames.curselection()
        if selected and self.index >= 0:
            if not self.frozen:
                self.toggle()
            self.paint_frame(selected[0])

    def paint_frame(self, depth):
        name, _, line = self.feed.samples[self.index]["stack"][-1-depth]
        self.location.set(f"{name}   ·   第 {line} 行")
        key = (self.feed.path, name)
        if key != self.file_key:
            self.file_key = key
            self.load_source(self.feed.sources[name])
        self.source.tag_remove("active", "1.0", "end")
        self.source.tag_add("active", f"{line}.0", f"{line+1}.0")
        self.source.see(f"{max(1,line-4)}.0")
        self.source.see(f"{line}.0")

    def load_source(self, text):
        view = self.source
        view.configure(state="normal")
        view.delete("1.0", "end")
        lines = text.splitlines()
        width = max(3, len(str(len(lines))))
        pad = width + 3
        view.insert("end", "\n".join(f"{i:>{width}}   {s}" for i,s in enumerate(lines, 1)))
        for i in range(1, len(lines)+1):
            view.tag_add("number", f"{i}.0", f"{i}.{width}")
        try:
            for t in tokenize.generate_tokens(io.StringIO(text).readline):
                tag = {tokenize.COMMENT:"comment", tokenize.STRING:"string"}.get(t.type)
                if t.type == tokenize.NAME and keyword.iskeyword(t.string):
                    tag = "keyword"
                if tag:
                    view.tag_add(tag, f"{t.start[0]}.{pad+t.start[1]}", f"{t.end[0]}.{pad+t.end[1]}")
        except (tokenize.TokenError, IndentationError):
            pass
        view.configure(state="disabled")
