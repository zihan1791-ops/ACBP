"""Regression checks for complete desktop recordings and timeline navigation."""
import json
import random
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path

from ai.factory import create_ai
from ai.execution_trace import LEASE_SECONDS, source_path
from analyzer import Analyzer, open_record, position
from config.args import load_config
from core.base_board import BLACK
from core.othello.board import OthelloBoard
from ui.ai_runner import AiRunner
from ui.execution_view import Samples, ViewerLease


def settings():
    return load_config(["--ab-depth", "4", "--ab-time", "0",
                        "--mcts-iterations", "48", "--mcts-time", "0"])


class SearchTreeTests(unittest.TestCase):
    def test_each_executed_line_including_loops_and_calls(self):
        board = OthelloBoard(4)
        board.get_legal_moves()  # Both runs use the same cached bitboard geometry.
        ai = create_ai("random", BLACK, settings())
        expected = []
        def collect(frame, event, arg):
            if event == "line":
                path = source_path(frame.f_code.co_filename)
                if path:
                    expected.append((path, frame.f_lineno))
            return collect

        previous = sys.gettrace()
        try:
            sys.settrace(collect)
            ai.select_move(board)
        finally:
            sys.settrace(previous)
        with tempfile.TemporaryDirectory() as tmp:
            ai.analysis_dir = tmp
            ai.select_move(board)
            feed = Samples(next(Path(tmp).glob("*.lines")))
            feed.read()
            actual = [(s["stack"][-1][0], s["stack"][-1][2]) for s in feed.samples]
            self.assertEqual(expected, actual)
            self.assertGreater(len(actual), len(set(actual)))
            self.assertTrue(any(file.startswith("core/") for file, _ in actual))

    def test_quick_search_and_incomplete_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            ai = create_ai("random", BLACK, settings())
            ai.analysis_dir = tmp
            ai.select_move(OthelloBoard(8))
            self.assertFalse(list(Path(tmp).glob("*.sqlite")))
            feed = Samples(next(Path(tmp).glob("*.lines")))
            feed.read()
            self.assertTrue(feed.samples)
            offset = feed.offset
            with feed.path.open("ab") as out:
                out.write(b'{"kind":"end",')
            feed.read()
            self.assertEqual(feed.offset, offset)
            with feed.path.open("ab") as out:
                out.write(b'"status":"ok"}\n')
            feed.read()
            self.assertEqual(feed.end, "ok")

    def test_wait_does_not_consume_mcts_move_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ai = create_ai("mcts", BLACK, settings())
            ai.analysis_dir = tmp
            ai.iterations, ai.time_limit = 1, .5
            lease = ViewerLease()
            timer_started = threading.Event()

            def attach_after_timer_start(board):
                lease.attach(folder)
                timer_started.set()
                time.sleep(.12)  # Let the search discover the new viewer at its next line.

            ai._forced_move = attach_after_timer_start
            board = OthelloBoard(4)
            moves = []
            worker = threading.Thread(target=lambda: moves.append(ai.select_move(board)))
            worker.start()
            try:
                self.assertTrue(timer_started.wait(5))
                feed = Samples(next(folder.glob("*.lines")))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not feed.waiting:
                    feed.read()
                    time.sleep(.01)
                self.assertTrue(feed.waiting)
                time.sleep(.65)
            finally:
                lease.release()
                worker.join(8)
            self.assertEqual(ai.think.done, 1)
            self.assertIn(moves[0], board.get_legal_moves())
            self.assertLess(ai.think.elapsed, ai.time_limit)

    def test_replay_legacy_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.lines"
            sample = dict(kind="sample", ms=50, step=3, stack=[["ai/example.py", "search", 2]])
            path.write_text(json.dumps(sample) + "\n", encoding="utf-8")
            history = Samples(path)
            history.read()
            self.assertEqual(history.samples[0], sample)
            self.assertEqual(history.samples.at_step(2), -1)
            self.assertEqual(history.samples.at_step(3), 0)

    def test_record_all_nodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "rollouts.enabled").touch()
            for algo in ("mcts", "alphabeta"):
                ai = create_ai(algo, BLACK, settings())
                board = OthelloBoard(8)
                random.seed(17)
                expected = ai.select_move(board)
                ai.analysis_dir = folder
                random.seed(17)
                selected = ai.select_move(board)
                self.assertEqual(selected, expected)
                path = next(folder.glob(f"*_{algo}_*.sqlite"))
                db, info = open_record(path)
                try:
                    last = db.execute("select kind,data from events order by step desc limit 1").fetchone()
                    self.assertEqual(last[0], "完成")
                    self.assertEqual(json.loads(last[1])["move"], list(selected))
                    feed = Samples(path.with_suffix(".lines"))
                    feed.read()
                    self.assertEqual(feed.end, "本手完成")
                    self.assertTrue(feed.samples)
                    for i in (0, len(feed.samples)//2, len(feed.samples)-1):
                        sample = feed.samples[i]
                        self.assertTrue(sample["stack"][0][1].endswith("select_move"))
                        for file, _, line in sample["stack"]:
                            self.assertTrue(feed.sources[file].splitlines()[line-1].strip())
                    positions = {0: []}
                    for node, parent, raw, label in db.execute("select * from nodes order by id"):
                        move = json.loads(raw)
                        moves = positions[parent] + ([move] if move is not None else [])
                        positions[node] = moves
                        self.assertTrue(position(info, moves))
                    self.assertGreater(max(map(len, positions.values())), 2)
                    if algo == "mcts":
                        iterations = list(db.execute("select data from events where kind='模拟回传'"))
                        self.assertEqual(len(iterations), 48)
                        self.assertTrue(json.loads(iterations[0][0])["rollout"])
                        stat = db.execute("select data from stats where node=1 order by step desc").fetchone()
                        self.assertEqual(json.loads(stat[0])["visits"], 48)
                    else:
                        count = db.execute("select count(*) from nodes where label in ('MIN','MAX')").fetchone()[0]
                        self.assertEqual(count, ai.think.done)
                        self.assertTrue(db.execute("select 1 from nodes where label='剪枝跳过'").fetchone())
                finally:
                    db.close()

    def test_worker_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            runner = AiRunner()
            try:
                cfg = dict(settings().to_dict(), analysis_dir=folder)
                cfg.update(mcts_iterations=50000, mcts_time=1.2)
                self.assertTrue(runner.submit(OthelloBoard(8), "mcts", BLACK, cfg))
                deadline = time.monotonic() + 12
                feed = None
                live_sample = False
                while time.monotonic() < deadline:
                    if feed is None:
                        path = next(Path(folder).glob("*.lines"), None)
                        if path:
                            feed = Samples(path)
                    if feed:
                        feed.read()
                        live_sample |= bool(feed.samples and not feed.end)
                    msg = runner.poll()
                    if msg and msg[0] in ("done", "error"):
                        break
                    time.sleep(.01)
                self.assertTrue(msg and msg[0] == "done", msg)
                self.assertTrue(live_sample)
                self.assertTrue(any(len(s["stack"]) > 1 for s in feed.samples))
                db, info = open_record(next(Path(folder).glob("*.sqlite")))
                try:
                    move = db.execute("select data from events where kind='完成'").fetchone()[0]
                    self.assertEqual(json.loads(move)["move"], list(msg[2]))
                finally:
                    db.close()
            finally:
                runner.shutdown()

    def test_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ai = create_ai("alphabeta", BLACK, settings())
            ai.analysis_dir = folder
            move = ai.select_move(OthelloBoard(8))
            root = tk.Tk()
            root.withdraw()
            viewer = Analyzer(root, folder)
            try:
                root.update_idletasks()
                self.assertGreater(viewer.latest, 50)
                viewer.locate_choice()
                node = int(viewer.tree.selection()[0])
                self.assertEqual(viewer.ancestors(node)[-1][1], list(move))
                viewer.seek(1)
                self.assertFalse(viewer.tree.get_children("1"))
                viewer.unit.current(2)
                viewer.advance(1)
                self.assertEqual(viewer.ancestors(viewer.event_node)[-1][2], "剪枝跳过")
                viewer.follow.set(True)
                viewer.refresh()
                self.assertEqual(viewer.cursor, viewer.latest)
                viewer.open_code()
                code = viewer.code_window
                self.assertGreaterEqual(code.index, 0)
                self.assertTrue(code.source.tag_ranges("active"))
                code.toggle()
                index = code.index
                viewer.seek(1)
                self.assertEqual(code.index, index)
                code.toggle()
                viewer.sync_code()
                history = code.feed.samples
                self.assertLessEqual(history[code.index]["step"], viewer.cursor)
                if code.index + 1 < len(history):
                    self.assertGreater(history[code.index+1]["step"], viewer.cursor)
                viewer.follow.set(True)
                code.feed.path.unlink()   # older recordings have only the tree
                viewer.sync_code()
                self.assertIn("没有源码采样", code.status.get())
                self.assertTrue(viewer.tree.exists("1"))
                code.window.destroy()
                viewer.open_code()
                self.assertTrue(viewer.code_window.window.winfo_exists())
            finally:
                viewer.close()

    def test_live_window_pauses_and_releases_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root = tk.Tk()
            root.withdraw()
            viewer = Analyzer(root, folder)
            runner = AiRunner()
            try:
                viewer.open_code()
                code = viewer.code_window
                def until(condition, timeout=8):
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        root.update()
                        if condition():
                            return
                        time.sleep(.01)
                    self.fail(f"未达到预期的执行行：{code.status.get()}")

                cfg = dict(settings().to_dict(), analysis_dir=tmp, mcts_iterations=50000, mcts_time=1.2)
                self.assertTrue(runner.submit(OthelloBoard(4), "mcts", BLACK, cfg))
                # A normal viewing cycle must paint every consecutive line before releasing it.
                seen = []
                def observe():
                    if code.index >= 0 and (not seen or seen[-1] != code.index):
                        seen.append(code.index)
                    return len(seen) == 4
                until(observe)
                self.assertEqual(seen, [0, 1, 2, 3])
                code.pause_button.invoke()
                until(lambda: code.ready and code.paused)
                stopped = code.index
                count = len(code.feed.samples)
                expires = time.monotonic() + LEASE_SECONDS + .5
                until(lambda: time.monotonic() >= expires)
                self.assertEqual(len(code.feed.samples), count)
                self.assertEqual(code.index, stopped)
                self.assertTrue(runner.busy)
                self.assertEqual(runner.poll()[0], "analysis_alive")
                self.assertTrue(code.ready)
                self.assertTrue(code.source.tag_ranges("active"))
                self.assertIsNotNone(code.source.dlineinfo(code.source.tag_ranges("active")[0]))
                code.step_button.invoke()
                until(lambda: code.ready and code.index == stopped + 1)
                self.assertTrue(code.paused)
                code.pause_button.invoke()
                until(lambda: code.index >= stopped + 3)
                code.paced.set(False)
                code.change_speed()
                until(lambda: code.index > stopped + 20)
                code.pause_button.invoke()
                until(lambda: code.ready and code.paused)
                code.window.destroy()  # Closing a paused inspector releases this exact worker.
                msg = None
                def done():
                    nonlocal msg
                    msg = runner.poll()
                    return msg and msg[0] in ("done", "error")
                until(done)
                self.assertEqual(msg[0], "done", msg)
                self.assertIn(msg[2], OthelloBoard(4).get_legal_moves())
                self.assertFalse(list(folder.glob("*.watch")))
            finally:
                runner.shutdown()
                viewer.close()


if __name__ == "__main__":
    unittest.main()
