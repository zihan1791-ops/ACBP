"""Read the AI worker's source snapshots in a separate, modeless Tk window."""

import io
import keyword
import time
import tkinter as tk
import tokenize
from tkinter import ttk
from uuid import uuid4

from . import analyzer_style as style
from .execution_record import Samples
from ai.execution_trace import LEASE_SECONDS


class ViewerLease:
    """An acknowledgement is valid for one viewer, one search and one line."""
    def __init__(self):
        self.name = f".acbp-{uuid4().hex}.watch"
        self.path = None
        self.granted = None
        self.renew_at = 0

    def attach(self, folder):
        path = folder / self.name
        if path != self.path:
            self.release()
            path.write_text("", encoding="utf-8")
            self.path = path
        # 窗口定期刷新这个小文件的时间，
        # 告诉搜索进程“我还在看，请继续等我放行”。
        if time.monotonic() >= self.renew_at:
            self.path.touch()
            self.renew_at = time.monotonic() + .5

    # 将本手、本次行事件的放行指令写给搜索进程。
    def allow(self, hand, at):
        if self.path and self.granted != (hand, at):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(f"{hand}\n{at}", encoding="utf-8", newline="\n")
            tmp.replace(self.path)
            self.granted = hand, at

    def release(self):
        if self.path:
            try:
                self.path.unlink(missing_ok=True)
                self.path.with_suffix(".tmp").unlink(missing_ok=True)
            except OSError:
                pass  # Expiry also releases a worker if a window or process disappears.
        self.path = self.granted = None


class ExecutionWindow:
    def __init__(self, parent):
        self.window = tk.Toplevel(parent)
        self.window.title("ACBP · 执行代码")
        px = style.pixel_scale(self.window)
        style.fit_window(self.window, (990, 680), (670, 450))
        self.window.configure(bg=style.PAPER)
        style.masthead(self.window, "执行代码")
        body = ttk.Frame(self.window, padding=(px(16), px(12)))
        body.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        self.pause_button = ttk.Button(bar, text="暂停搜索", style="Primary.TButton", width=-1, command=self.toggle_pause)
        self.pause_button.pack(side="left")
        self.step_button = ttk.Button(bar, text="执行一行", width=-1, command=self.step_line, state="disabled")
        self.step_button.pack(side="left", padx=(4, 10))
        self.paced = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="逐行跟随", variable=self.paced, command=self.change_speed).pack(side="left")
        self.hold = ttk.Button(bar, text="固定画面", width=-1, command=self.toggle)
        self.hold.pack(side="left", padx=(10, 0))
        ttk.Button(bar, text="上一条", width=-1, command=lambda: self.advance(-1)).pack(side="left", padx=4)
        ttk.Button(bar, text="下一条", width=-1, command=lambda: self.advance(1)).pack(side="left")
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
                              selectbackground="#485c81", padx=px(10), pady=px(9), spacing3=px(2))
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
        # frozen 控制画面停在哪一条历史记录，
        # paused 控制搜索进程能否继续执行。两者可以同时生效。
        self.frozen = False
        self.paused = False
        self.lease = ViewerLease()
        self.folder = self.tree_path = self.tree_step = None
        self.latest_path = None
        self.scan_at = self.advance_at = 0
        self.ready = None
        self.tick_id = self.window.after(40, self.tick)
        self.window.bind("<Destroy>", self.on_destroy, add="+")

    def on_destroy(self, event):
        if event.widget == self.window:
            self.window.after_cancel(self.tick_id)
            self.lease.release()

    def tick(self):
        try:
            self.update_view()
        finally:
            self.tick_id = self.window.after(40, self.tick)

    def change_speed(self):
        self.update_view()

    def toggle_pause(self):
        # 切换暂停时先回到当前搜索的位置，这样看到的是 AI 现在停住的地方。
        self.paused = not self.paused
        self.frozen = False
        self.display_key = None
        self.hold.configure(text="固定画面")
        self.update_view()

    def step_line(self):
        # 单步只放行当前已确认的停点，到下一个行事件时再次等待。
        if self.paused and self.ready:
            self.frozen = False
            self.hold.configure(text="固定画面")
            try:
                self.lease.allow(*self.ready)
            except OSError as exc:
                self.status.set(f"等待发送单步指令 · {exc}")
            self.update_view()

    def toggle(self):
        self.frozen = not self.frozen
        self.hold.configure(text="恢复跟随" if self.frozen else "固定画面")
        self.update_view()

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
        self.lease.release()
        self.folder = self.tree_path = self.tree_step = self.latest_path = self.ready = None
        self.paused = self.frozen = False
        self.hold.configure(text="固定画面")
        self.scan_at = 0
        self.feed = None
        self.empty("等待 AI 开始搜索")

    def sync(self, folder, tree_path, step):
        if self.folder != folder:
            self.reset()
        self.folder, self.tree_path, self.tree_step = folder, tree_path, step
        self.scan_at = 0
        self.update_view()

    def update_view(self):
        folder, tree_path, step = self.folder, self.tree_path, self.tree_step
        self.pause_button.configure(text="继续搜索" if self.paused else "暂停搜索", state="disabled")
        self.step_button.configure(state="disabled")
        self.ready = None
        if not folder:
            self.empty("从搜索分析器启动对局，或打开一组已有记录。")
            return
        try:
            # Keep the real worker stopped while inspecting other frames or tree events.
            if self.paused:
                step = None
            # 只有实时逐行查看或实际暂停时，才需要搜索进程等待。
            # 全速模式下窗口会读取最新进度。
            watching = step is None and (self.paused or self.paced.get() and not self.frozen)
            if watching:
                try:
                    self.lease.attach(folder)
                except OSError:
                    self.lease.release()  # Read-only recordings still support replay.
            else:
                self.lease.release()
            if step is not None and tree_path:
                path = tree_path.with_suffix(".lines")
            else:
                now = time.monotonic()
                if now >= self.scan_at:
                    self.latest_path = max(folder.glob("*.lines"), default=None)
                    self.scan_at = now + .2
                path = self.latest_path
                if tree_path and not path:
                    path = tree_path.with_suffix(".lines")
            if self.frozen and self.feed:
                path = self.feed.path
            if not path or not path.exists():
                self.feed = None
                if not tree_path and step is None:
                    self.pause_button.configure(state="normal")
                message = "等待 AI 开始思考 · 将在第一行暂停" if self.paused else "等待 AI 开始思考"
                self.empty("这手记录没有源码采样。" if tree_path else message)
                return
            if not self.feed or self.feed.path != path:
                self.feed = Samples(path)
                self.empty("正在读取执行记录")
            feed = self.feed
            feed.read(time_budget=.015)
            if (not self.frozen and step is None and tree_path and tree_path.stem > path.stem
                    and feed.end and not tree_path.with_suffix(".lines").exists()):
                self.empty("这手记录没有源码采样。")
                return
            live = (step is None and feed.info.get("mode") == "line" and not feed.end
                    and time.monotonic() - feed.last_activity < LEASE_SECONDS)
            if live or self.paused:
                self.pause_button.configure(state="normal")
            if self.paused and feed.end:
                self.paused = False
                self.pause_button.configure(text="暂停搜索", state="disabled")
            # 核对搜索进程正在等的行与窗口读到的行，防止旧的放行指令误触发。
            stop = (path.name, feed.waiting)
            if (live and self.lease.path and feed.viewer == self.lease.name
                    and feed.waiting == len(feed.samples) and stop != self.lease.granted):
                self.ready = stop
            # 实时跟随取最新行，回看树事件则找该事件发生时已记录的最后一行。
            index = (len(feed.samples)-1 if step is None else feed.samples.at_step(step))
            if self.frozen and self.index >= 0:
                index = self.index
            if index < 0:
                self.empty("等待第一行代码" if step is None else "该事件之前尚无执行记录")
                return
            self.show(index)
            # 先显示本行。暂停时等用户点“执行一行”，
            # 正常跟随时等显示时间到了再自动放行。
            if self.ready:
                if self.paused:
                    self.step_button.configure(state="normal")
                elif time.monotonic() >= self.advance_at:
                    self.lease.allow(*self.ready)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.lease.release()
            self.status.set(f"等待读取执行记录 · {exc}")

    def show(self, index):
        feed = self.feed
        side = "黑方" if feed.info["player"] == 1 else "白方"
        sample = feed.samples[index]
        state = feed.end or ("逐行跟随" if self.paced.get() else "全速搜索")
        if self.paused:
            state = "搜索已暂停" if self.ready else "正在暂停搜索"
        if self.frozen:
            state += " · 固定画面"
        unit = "行事件" if feed.info.get("mode") == "line" else "历史采样"
        self.status.set(f'第 {feed.info["ply"]} 手   {side} · {feed.info["algo"]}     '
                        f'{state}     {unit} {index+1}/{len(feed.samples)}   +{sample["ms"]} ms')
        key = (feed.path, index)
        if key == self.display_key:
            return
        self.display_key = key
        self.index = index
        self.frames.delete(0, "end")
        # Innermost call first, with outer callers directly underneath.
        # 调用栈最上面是当前运行的函数，往下一项是从哪里调用它的。
        # 递归时同名函数可能出现多次。
        for _, name, line in reversed(sample["stack"]):
            self.frames.insert("end", f" {name}  · {line}")
        self.frames.selection_set(0)
        self.paint_frame(0)
        self.advance_at = time.monotonic() + .08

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
        # 从一个源文件跳到另一个时，载入当时保存的源码文本。
        # 回放旧对局时，看到的也是当时的注释。
        if key != self.file_key:
            self.file_key = key
            self.load_source(self.feed.sources[name])
        # 把高亮移到所选函数的当前行，并将这行滚入可见区域。
        self.source.tag_remove("active", "1.0", "end")
        self.source.tag_add("active", f"{line}.0", f"{line+1}.0")
        # 先让高亮行上方的几行进入视野，
        # 再确认高亮行本身可见，便于同时阅读前面的说明。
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
