"""Local, indexed search recordings shared by the AI and the desktop viewer."""

import json
import os
import sqlite3
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from uuid import uuid4

from core import BOARD_CLASSES
from utils.logger import log_warn


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# 每手搜索单独记录到 SQLite，分析器靠节点编号和事件序号还原树的变化。
class Recording:
    def __init__(self, folder, ai, board):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        game = next(k for k, cls in BOARD_CLASSES.items() if isinstance(board, cls))
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        side = "黑" if ai.player == 1 else "白"
        # 每次选步使用独立文件。例如棋盘上已下完 7 手，
        # 当前记录名里写的就是即将下的第 8 手。
        self.path = folder / f"{stamp}_{game}_{board.move_count+1:03}_{side}_{ai.name}_{uuid4().hex[:6]}.sqlite"
        self.db = sqlite3.connect(self.path)
        self.enabled = True
        # 使用 WAL，让分析窗口能在搜索写入新事件的同时读取已提交的记录。
        self.db.execute("pragma journal_mode=WAL")
        self.db.execute("pragma synchronous=NORMAL")
        # 四张表分工不同。meta 保存起点，
        # nodes 描述从哪个局面走哪一步能到下一个局面。
        # events 按先后次序记发生了什么，
        # stats 记每个节点在当时的分数、访问数等。
        self.db.executescript("""
            create table meta(data text);
            create table events(step integer primary key, node integer, kind text, data text);
            create index by_kind on events(kind,step);
            create table nodes(id integer primary key, parent integer, move text, label text);
            create index by_parent on nodes(parent,id);
            create table stats(node integer, step integer, data text, primary key(node,step));
        """)
        # 保存搜索开始时的棋盘和行棋方，之后沿节点上的走法即可重建分支局面。
        info = dict(game=game, algo=ai.name, player=ai.player, cells=board.board,
                    size=board.size, ply=board.move_count, pid=os.getpid())
        for key in ("ko_point", "black_captured", "white_captured", "_last_own_move", "_repeat_streak"):
            if hasattr(board, key):
                info[key] = getattr(board, key)
        self.db.execute("insert into meta values (?)", (dumps(info),))
        # 事件数 step 和模拟轮数 iteration 分别计算。
        # 一次模拟可能既创建了新节点，又产生了回传事件。
        self.step = 0
        self.iteration = 0
        self.last_commit = time.monotonic()
        self.rollouts = (folder / "rollouts.enabled").exists()
        self.root = self.add(0, None, "根局面")
        self.db.commit()

    def write(self, sql, args=()):
        if self.enabled:
            try:
                self.db.execute(sql, args)
            except sqlite3.Error as exc:
                self.enabled = False
                log_warn(f"搜索记录写入中断：{exc}")

    def commit(self):
        if self.db.in_transaction:
            self.write("commit")

    def event(self, node, kind, data=None):
        self.step += 1
        # Commit previous complete events before starting the next one.
        # 每隔一段时间或累计一批事件，
        # 就把前面写完的内容提交给数据库，分析器这时能读到新进度。
        if self.step % 512 == 0 or time.monotonic() - self.last_commit >= .12:
            self.commit()
            self.last_commit = time.monotonic()
        self.write("insert into events values (?,?,?,?)", (self.step, node, kind, dumps(data or {})))

    def add(self, parent, move, label, **state):
        # 节点的创建事件序号同时充当节点编号，因此回放时可以判断它何时出现。
        node = self.step + 1
        self.event(node, label)
        self.write("insert into nodes values (?,?,?,?)", (node, parent, dumps(move), label))
        if state:
            self.stat(node, state)
        return node

    def stat(self, node, state):
        # 同一个节点可以留下多次统计。
        # 例如回看第 5 轮时，分析器能查出当时的访问数。
        self.write("insert into stats values (?,?,?)", (node, self.step, dumps(state)))

    def simulation(self, leaf, outcome, moves):
        self.iteration += 1
        self.event(leaf.record_id, "模拟回传", dict(iteration=self.iteration, outcome=outcome, rollout=moves))
        # 给回传路径上的每个节点保存此刻的访问数和累计收益，供时间轴回看。
        while leaf is not None:
            self.stat(leaf.record_id, dict(visits=leaf.visits, wins=leaf.wins))
            leaf = leaf.parent

    def returned(self, node, score, alpha, beta, bound):
        # Alpha-Beta 从一个局面往上一层交回分数时，
        # 也要记录该分数是准确值、上界还是下界。
        self.event(node, "返回")
        self.stat(node, dict(score=score, alpha=alpha, beta=beta, bound=bound))


def record_search(select_move):
    @wraps(select_move)
    def run(ai, board, on_progress=None):
        folder = getattr(ai, "analysis_dir", None) or getattr(ai.config, "analysis_dir", None)
        ai.record = None
        if folder:
            try:
                ai.record = Recording(folder, ai, board)
            except (OSError, sqlite3.Error) as exc:
                log_warn(f"无法创建搜索记录：{exc}")
        try:
            # 到这里才由算法挑选实际走法。
            # 等它返回，再记录“完成”，供树窗口定位最终选择。
            move = select_move(ai, board, on_progress)
            if ai.record:
                ai.record.event(ai.record.root, "完成", dict(move=move, note=ai.think.note))
                ai.record.commit()
            return move
        finally:
            if ai.record:
                ai.record.db.close()
                ai.record = None
    return run
