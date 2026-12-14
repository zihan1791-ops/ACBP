# -*- coding: utf-8 -*-
"""
Alpha-Beta 剪枝极大极小（Minimax）搜索 —— 强化版。

相比基础版的四项强化：
1. 候选裁剪：只在已有棋子邻域内搜索，分支因子大幅缩小；
2. 强制预检：己方下一手可成五则直接赢；对手下一手可成五则必须防守；
3. 威胁排序：按「落子后棋型分 + 对手在此落子的防守分」排序走法，
   高价值分支优先搜索、更快触发剪枝；
4. 迭代加深：从第 1 层逐步加深到预算上限，上层最佳走法作为下层首选，
   配合时间上限「超时立即停止」，在有限时间内拿到尽可能深的结论。

另外：思考过程通过 ThinkState + on_progress 回调实时推送到界面。
"""

import math
from ai.execution_trace import trace_execution
from typing import Optional, Tuple

from .base_ai import BaseAI
from .analysis_log import record_search
from .evaluator import evaluate
from .candidates import (
    candidate_moves, gomoku_winning_moves, gomoku_attack_points,
    gomoku_defense_points, gomoku_forced_move, sort_moves_by_heuristic,
)
from utils.helpers import MoveTimer
from utils.logger import log_debug

# 终局极端分值（远大于任何中盘启发式评分）
_WIN_SCORE = 1_000_000
_LOSE_SCORE = -1_000_000


class AlphaBetaAI(BaseAI):
    """Alpha-Beta 剪枝 AI（迭代加深 + 威胁排序 + 强制预检）。"""

    name = "alphabeta"
    display_name = "Alpha-Beta"

    def __init__(self, player: int, config) -> None:
        super().__init__(player, config)
        # 迭代加深的最大深度与每步时间上限，来自配置
        self.max_depth = max(1, int(config.ab_depth))
        self.time_limit = float(config.ab_time)
        # 本轮已评估的搜索节点数（用于可视化与日志）
        self._nodes = 0
        self.record = None
        self._progress = None

    # -------------------- 对外接口 --------------------

    # 看这两行 @ 时，可以把它们理解成给“选一步棋”加上两种记录。
    # 第一种记搜索树发生了什么，第二种记执行到哪个文件的哪一行。
    @record_search
    @trace_execution
    def select_move(self, board, on_progress=None) -> Optional[Tuple[int, int]]:
        """在候选步中选出 Alpha-Beta 迭代加深评估最优的一步。"""
        # 轮到 AI 落子了。board 是眼前的棋盘，
        # self.player 是这个 AI 执的颜色。
        # 先列出值得试的走法。高亮会跳到 candidate_moves。
        # 等它把列表交回来，再逐个试走，看对手怎么回。
        legal = candidate_moves(board)
        # 如果候选列表为空，None 就表示这次没有走法可以交给棋局。
        if not legal:
            return None

        # 从这一手重新计数。比如两次推演都走到同一局面，进入两次就算两个节点。
        self._begin_think()
        self.think.total = self.max_depth
        self.think.max_depth = self.max_depth
        self._nodes = 0

        # ---- 1. 强制预检：能赢先赢，该挡必挡 ----
        quick_move = self._forced_move(board)
        # 例如我方已有四颗相连，补一颗就赢。找到这样的点，就直接选它。
        if quick_move is not None:
            self.think.best_move = quick_move
            self.think.done = 1
            self.think.phase = "强制预检"
            # 把选中的点和选它的理由发给界面。下面的 return 会结束本手搜索。
            self._emit(on_progress)
            self.think.finish()
            return quick_move

        # ---- 2. 迭代加深搜索 ----
        # 先用棋型等信息粗排顺序。好走法越早被发现，后面越有机会少算几步。
        ordered = sort_moves_by_heuristic(board, legal, self.player)
        # 五子棋：对手活三 / 冲三防守点前置，优先搜索防守分支
        if type(board).__name__ == "GomokuBoard":
            defs = gomoku_defense_points(board, self.player)
            if defs:
                # 两个列表拼起来。前半是需要堵的点，
                # 后半是其余候选，每个候选只排一次。
                ordered = ([m for m in defs if m in ordered]
                           + [m for m in ordered if m not in defs])
        # 先记住排在第一位的走法，即使时间短到没开始第一轮，也有一步可走。
        # 负无穷比任何正常评分都小，所以第一份评分一定能替换它。
        best_move = ordered[0]
        best_score = -math.inf
        timer = MoveTimer(self.time_limit)
        timer.start()
        # 递归到很深时也要汇报进度，把回调函数和本手计时器留给 _search 使用。
        self._progress = on_progress
        self._timer = timer
        self._next_update = 0.0

        # 每轮从同一个根局面重新搜索，把可向前推演的深度增加一层。
        # 深度按“一方走一步”来数。
        # 深度 1 看我落子后的局面，深度 2 再看对方的应手。
        # 假如上限是 3，循环就依次算深度 1、2、3，每轮都重新比较第一步。
        for depth in range(1, self.max_depth + 1):
            if timer.timeout:
                break  # 时间用完，停止加深，使用已有结论

            # 新深度从完整评分区间开始；根节点每找到更好的走法，就提高下界 α。
            # 所有分数都站在这位 AI 的角度看，越大越好。
            # α 记我方已有多好的选择，β 记对手能把我的分数压到多低。
            # 起初双方都没试走。
            alpha, beta = -math.inf, math.inf
            layer_best_move, layer_best_score = ordered[0], -math.inf

            # 树中写着“深度 2”的那一行是这一轮的分组标题，
            # 所以走法位置填 None。
            layer = self.record.add(self.record.root, None, f"深度 {depth}", role="MAX",
                                    alpha=alpha, beta=beta) if self.record else None
            self.think.depth = depth
            self.think.phase = f"迭代加深 · 第 {depth} 层"
            completed = 0
            # 在根局面的副本上试走一个候选，把剩余深度交给递归搜索。
            for move in ordered:
                # 假设候选是 A 和 B。
                # 试 A、试 B 各复制一份棋盘，两个分支从相同的局面出发。
                child = board.copy()
                child.apply_move(move)
                # 刚才已经走了一步，所以还剩 depth - 1 步。
                # 等 _search 算完，score 就是这条路的评分。
                score = self._search(child, depth - 1, alpha, beta, move, layer)
                completed += 1
                # 例如先算出 A 得 6 分，再算出 B 得 9 分，
                # 就把“当前第一名”从 A 换成 B。
                # 这里用严格大于号，同分时保留先试的走法。
                if score > layer_best_score:
                    layer_best_score, layer_best_move = score, move
                # 如果已有一步能拿到 9 分，接下来只需找比 9 分更好的走法。
                # 把这个标准传给后面的分支。
                if score > alpha:
                    alpha = score
                if self.record:
                    self.record.stat(layer, dict(alpha=alpha, beta=beta, best=layer_best_move))
                # 每算完一个首步再检查用时。
                # 超时就停止试下一个首步，保留已经算出的结果。
                if timer.timeout:
                    break  # 单层内部也检查超时

            # 该层结论成为新的最优，且作为下一层的首选走法
            best_move, best_score = layer_best_move, layer_best_score
            # completed 只数这一轮试完了几个首步。
            # 比如试了 3 个，还有 2 个没试，本层就标为未搜完。
            layer_complete = completed == len(ordered)
            # 上一轮 B 得分最高，就把 B 移到队首。
            # 下一轮多看一步，看看 B 还值不值得走。
            ordered = [layer_best_move] + [m for m in ordered if m != layer_best_move]

            # 更新思考状态并推送可视化
            self.think.depth = depth
            # 界面的“节点数”累计了各轮考察的局面数。
            # “深度”表示这一轮打算往前看几步。
            self.think.done = self._nodes
            self.think.best_move = best_move
            self.think.best_value = best_score
            self.think.elapsed = timer.elapsed()
            self.think.phase = f"迭代加深 · 第 {depth} 层"
            if self.record:
                status = "本层完成" if layer_complete else "本层未搜完"
                self.record.event(layer, status, dict(move=best_move, score=best_score))
            self._emit(on_progress)

        self.think.best_move = best_move
        if not self.think.depth:
            self.think.phase = "预算耗尽，采用首个候选"
        self._progress = None
        log_debug(f"{self.label} 深度 {self.think.depth}，节点 {self._nodes}，"
                  f"选定 {best_move}，评分 {best_score:.1f}")
        self.think.finish()
        # 把本手最终选中的走法交回对局程序。前面为比较走法而下的棋都在副本上。
        return best_move

    # -------------------- 强制预检 --------------------

    def _forced_move(self, board) -> Optional[Tuple[int, int]]:
        """
        五子棋四层战术预检，统一复用 ai.candidates.gomoku_forced_move。
        第四层额外覆盖跳三 1101 / 1011 补中间成活四的强制堵点。
        """
        # 这个函数专门检查五子棋的紧急走法。
        # 返回 None 时，调用方接着做常规搜索。
        result = gomoku_forced_move(board, self.player)
        if result is not None:
            # 返回的一对值分别是落子坐标和文字理由，
            # 例如“这里能直接连成五子”。
            move, note = result
            self.think.note = note
            return move
        return None

    # -------------------- 搜索核心 --------------------

    def _search(self, board, depth: int, alpha: float, beta: float, move=None, parent=None) -> float:
        """
        递归极大极小搜索。返回值始终以 self.player（本 AI 一方）视角表示。
        """
        # 每进来一次，就在问“如果棋走到了这里，这条路对我有多好？”
        # 这里的 depth 表示还能试走几步。
        # 每往下一层减 1，减到 0 就给眼前局面打分。
        self._nodes += 1
        # 根据局面中实际轮到的一方决定取最大值还是最小值，兼容黑白棋跳过回合的情况。
        # 假设可选的两步分别给我 3 分和 8 分。
        # 轮到我走就取 8（MAX），轮到对手就按他会选 3（MIN）来算。
        maximizing = board.current_player == self.player
        node = None
        # parent 是上一层在分析器里的编号，move 是从那里走到当前局面的那一步。
        if self.record:
            node = self.record.add(parent, move, "MAX" if maximizing else "MIN",
                                   alpha=alpha, beta=beta)
        # 到了约定的刷新时间才发送进度。
        # 树里即使又多了很多节点，界面也只需定期刷新。
        if self._progress and self._timer.elapsed() >= self._next_update:
            self.think.done = self._nodes
            self.think.elapsed = self._timer.elapsed()
            self._emit(self._progress)
            self._next_update = self._timer.elapsed() + 0.1

        # 终局：直接返回极端分值
        # 棋局结束、用完计划步数或找不到可走的一步，都会在这里停下。
        # 前两种直接令 legal 为空，第三种由 candidate_moves 返回空列表。
        legal = candidate_moves(board) if depth and not board.game_over else []
        if not legal:
            # 已分胜负时按终局结果打分；推演到深度上限时，用棋型等特征估计局面优劣。
            score = self._terminal_score(board) if board.game_over else evaluate(board, self.player)
            if node is not None:
                self.record.returned(node, score, alpha, beta, "=")
            # 把分数交回上一层正在等待的那条 _search 调用，
            # 上一层还要用它比较别的走法。
            return score

        # 轮到谁就按谁的利益排顺序。
        # 比如轮到对手，应尽早看他最可能用来反击的那一步。
        ordered = sort_moves_by_heuristic(board, legal, board.current_player)

        # make/unmake：原地落子 + 回溯，取代每个分支一次 copy() + apply_move()。
        # 这样既省掉棋盘对象构造（象棋构造器还会重摆 32 枚棋子），也省掉
        # apply_move 里重复的合法性校验；try/finally 保证异常时也能还原。
        # 先记下进来时的 α 和 β。后面两个数还会变，
        # 返回时要用原值判断这次算到了什么程度。
        initial_alpha, initial_beta = alpha, beta
        # MAX 从最低处向上找，MIN 从最高处向下找。
        # 第一步算完，best 就有了可以比较的值。
        best = -math.inf if maximizing else math.inf
        for index, child_move in enumerate(ordered):
            # push 先记住眼前的棋盘，再试走一步。试走失败就跳到下一候选。
            if not board.push(child_move):
                continue
            try:
                # 函数在这里又调用自己，这叫递归。
                # 当前层先等着，下一层去替下一位行棋者挑应手。
                score = self._search(board, depth - 1, alpha, beta, child_move, node)
            finally:
                # 例如刚才试了“对手走左边”，现在撤销这一步，
                # 才可以从原处试“对手走右边”。
                board.pop()
            # 收回子分支的评分后，本方保留最高分并抬高 α，对手保留最低分并压低 β。
            if maximizing:
                # 这里轮到我。刚算出 8 分，原来最好是 6 分，best 就改成 8。
                # 如果 8 也比之前的 α 大，下一行就把 α 提高到 8。
                best = max(best, score)
                alpha = max(alpha, best)
            else:
                # 这里轮到对手。他已经找到能把我压到 3 分的走法，
                # 以后还可能把分数压得更低，所以 β 只能变小或保持原值。
                best = min(best, score)
                beta = min(beta, best)
            if node is not None:
                self.record.stat(node, dict(alpha=alpha, beta=beta))
            # 当 β ≤ α，余下走法已无法改善祖先的选择，跳过本节点剩余的分支。
            # 假设我走 A 能拿 6 分，所以 α = 6。现在改试 B。
            # 对手只要有一种应手能把我压到 3 分，B 最多就值 3 分，β = 3。
            # 因为 3 ≤ 6，A 已经比 B 好。
            # 对手还有没有招能把我压到 1 分，已经不影响这次比较。
            if beta <= alpha:
                if self.record:
                    # 把还没试的走法标成“剪枝跳过”。
                    # 树里能看到它们，但程序不会继续往下算。
                    for skipped in ordered[index + 1:]:
                        self.record.add(node, skipped, "剪枝跳过", alpha=alpha, beta=beta)
                # break 只结束当前局面的候选循环。
                # 上一层仍然可以继续试别的走法。
                break
        if node is not None:
            # 用进入节点时的窗口判断返回值是上界、下界还是确切评分，供分析器标注。
            # 上例里的“≤ 3”表示最多 3 分。
            # “≥”表示至少能拿到这个分数，“=”表示算出了该深度的评分。
            bound = "≤" if best <= initial_alpha else "≥" if best >= initial_beta else "="
            self.record.returned(node, best, alpha, beta, bound)
        return best

    def _terminal_score(self, board) -> float:
        """终局局面打分：己方大胜、己方大败、平局分别给极端 / 中性分值。"""
        # 这一盘已有结果。赢给一百万分，输给负一百万分，
        # 和棋给零分，优先考虑能直接取胜的走法。
        opponent = board.opponent(self.player)
        if board.winner == self.player:
            return _WIN_SCORE
        if board.winner == opponent:
            return _LOSE_SCORE
        return 0.0  # 平局
