"""Regression checks for complete desktop recordings and timeline navigation."""
import json
import random
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

from ai.factory import create_ai
from analyzer import Analyzer, open_record, position
from config.args import load_config
from core.base_board import BLACK
from core.othello.board import OthelloBoard
from ui.ai_runner import AiRunner
from ui.execution_view import Samples


def settings():
    return load_config(["--ab-depth", "4", "--ab-time", "0",
                        "--mcts-iterations", "48", "--mcts-time", "0"])


class SearchTreeTests(unittest.TestCase):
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
                    for sample in feed.samples:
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
                # A quick first Python call may already have returned at root event 1.
                eligible = [i for i, s in enumerate(code.feed.samples) if s["step"] <= viewer.cursor]
                self.assertEqual(code.index, eligible[-1] if eligible else -1)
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


if __name__ == "__main__":
    unittest.main()
