# -*- coding: utf-8 -*-
"""
进化类下棋 AI 的统一基类。

对外契约与 MCTS / Alpha-Beta 完全一致：
    select_move(board, on_progress=None) -> (row, col) | None

种群初始化、适应度评估、时间预算、思考状态可视化、强制预检全部在此闭环；
子类只实现 _step() —— 即各自算法的进化算子。四种算法共用同一套
「棋局 → 个体 → 适应度 → 落子」内部管线，外部层完全无感知。

效率：个体适应度缓存 + 整代批量局面评估（numpy / 可选 CUDA），
避免 10 秒预算被重复的纯 Python 推演吃光。
"""

import random
from ai.execution_trace import trace_execution
from typing import List, Optional, Tuple

from ai.accel import backend_name, batch_scores
from ai.base_ai import BaseAI
from ai.evaluator import evaluate
from core.base_board import DRAW
from utils.helpers import MoveTimer
from .kernel import (VERY_BAD, WIN_SCORE, current_candidates, decode,
                     fitness, forced_move, prior_vectors)


class EvolutionaryAI(BaseAI):
    """群体优化下棋 AI 的公共骨架。"""

    name = "evolution"
    display_name = "进化算法"
    optimizer = "群体优化"

    def __init__(self, player, config) -> None:
        super().__init__(player, config)
        # getattr 同时兼容主进程 Config 与多进程 worker 的 SimpleNamespace
        # 一个“个体”是一套准备试下的方案。
        # pop_size 是同时保留多少套，generations 是改进多少轮。
        # horizon 控制每套方案最多安排几次己方选步，中间还会穿插对方的回应。
        self.pop_size = max(4, int(getattr(config, "evo_population", 30)))
        self.generations = max(1, int(getattr(config, "evo_generations", 50)))
        self.horizon = max(1, int(getattr(config, "evo_horizon", 6)))
        self.time_limit = float(getattr(config, "evo_time", 8.0))
        self.rng = random.Random(getattr(config, "random_seed", None))
        self.timer = MoveTimer(self.time_limit)
        self._backend = backend_name()   # numpy / cuda / cpu，仅探测一次
        self._reset_search()

    # -------------------- 搜索状态 --------------------

    def _reset_search(self) -> None:
        # 换了棋盘，同一组数字可能指向完全不同的走法，
        # 所以每手都把旧评分、旧最佳方案清掉。
        self._evaluated = 0
        self._fitness_cache = {}      # 相同个体不重复推演
        self._best_score = VERY_BAD
        self._best_vec: Optional[List[float]] = None
        self._best_move: Optional[Tuple[int, int]] = None
        self._move_scores = {}
        self._last_best = VERY_BAD
        self._stall = 0
        # 供 PSO / ABC 复用的跨代状态
        # 这几项供具体算法使用。
        # 粒子群记录速度和个人最好成绩，蜂群记录每个方案多久没有进步。
        self._velocity = None
        self._pbest = None
        self._pbest_scores = None
        self._trials = None

    def _assess(self, board, vector) -> float:
        """评估一个个体，并维护全局最优与「每个首步的最好分」。"""
        # 如果本手已经超时，
        # 就用极低分 VERY_BAD 标记这次未完成的尝试，避免它排到前面。
        if self.timer.timeout:
            return VERY_BAD
        # 将向量各项取到七位小数作为缓存键；键相同时，直接复用评分和首步。
        key = tuple(round(float(x), 7) for x in vector)
        cached = self._fitness_cache.get(key)
        if cached is None:
            # 以前没评过这个方案，就按顺序试下去。
            # score 是整套方案的成绩，first 是它建议现在走的第一步。
            score, first = fitness(board, vector, self.player, self.horizon)
            if len(self._fitness_cache) > 20000:
                self._fitness_cache.clear()
            self._fitness_cache[key] = (score, first)
        else:
            score, first = cached
        return self._record(vector, score, first)

    def _assess_population(self, board, population):
        """
        整代批量评估：推演在 CPU 逐个体完成，末局面打分交给 numpy / CUDA
        一次性批量计算；后端不可用时回退逐局面 evaluator。
        """
        # 给每套方案各开一份模拟棋盘。
        # decode 会交回首步、推演后的棋盘和己方实际走了几步。
        decoded = [decode(board, v, self.player, self.horizon)
                   for v in population]
        # 挑出有首步且尚需估分的局面集中打分，已分胜负的个体另按结果计分。
        pending = [i for i, (first, state, _) in enumerate(decoded)
                   if first is not None and not (state.game_over and state.winner)]
        bulk = {}
        if pending:
            values = batch_scores([decoded[i][1] for i in pending], self.player)
            if values is not None:
                # 例如只有第 2、5 号方案还需要估分，
                # 就把两份计算结果分别放回 2、5 号的位置。
                bulk = {i: float(v) for i, v in zip(pending, values)}

        scores = []
        for i, (vector, (first, state, steps)) in enumerate(zip(population, decoded)):
            # 连第一步都找不到的方案记极低分。
            # 已经结束的棋局按输赢算，其余棋局再估分。
            if first is None:
                score = VERY_BAD
            elif state.game_over and state.winner:
                if state.winner == self.player:
                    # 例如两个方案分别用 2 步和 4 步取胜，
                    # 前者少扣 2 分，排名就更靠前。
                    score = WIN_SCORE - steps
                elif state.winner == DRAW:
                    score = 0.0
                else:
                    score = -WIN_SCORE + steps
            else:
                score = bulk.get(i)
                # 这一盘没拿到批量评分，就单独调用它所属棋种的局面评估函数。
                if score is None:
                    score = evaluate(state, self.player)
            key = tuple(round(float(x), 7) for x in vector)
            self._fitness_cache[key] = (score, first)
            scores.append(self._record(vector, score, first))
        return scores

    def _record(self, vector, score, first) -> float:
        self._evaluated += 1
        if first is not None:
            # 同时记录每种首步的最高分和整个种群的最高分，用于展示候选和最终落子。
            # 例如两套方案都先走 A，分别得 30 和 50 分。
            # 候选表只给 A 留下较高的 50 分。
            if score > self._move_scores.get(first, VERY_BAD):
                self._move_scores[first] = score
            # 如果这个成绩还超过了所有首步的历史最好成绩，
            # 就把整套方案和它的第一步都保存下来。
            if score > self._best_score:
                self._best_score = score
                self._best_vec = list(vector)
                self._best_move = first
        return score

    def _random_vector(self) -> List[float]:
        # 比如计划为己方选三次走法，这里就生成三个小数。
        # 每个小数稍后用来选择对应回合的一步棋。
        return [self.rng.random() for _ in range(self.horizon)]

    def _init_population(self, board) -> List[List[float]]:
        # 先让一部分方案从棋理上值得考虑的走法开始，余下的名额用随机方案填满。
        pop = prior_vectors(board, self.player, self.horizon, self.rng,
                            min(self.pop_size // 3, 10))
        while len(pop) < self.pop_size:
            pop.append(self._random_vector())
        return pop[:self.pop_size]

    def _top_moves(self):
        # 把不同首步按各自的最高成绩排序，选出前三名。
        # i 从 0 开始，所以显示名次时加 1。
        ranked = sorted(self._move_scores.items(),
                        key=lambda kv: -kv[1])[:3]
        return [(m, i + 1, s) for i, (m, s) in enumerate(ranked)]

    def _publish(self, gen: int, note: str = "") -> None:
        # 这里的进度按评过多少套方案统计，depth 显示的是改进到了第几代。
        self.think.done = self._evaluated
        self.think.total = self.pop_size * self.generations
        self.think.depth = gen
        self.think.max_depth = self.generations
        self.think.elapsed = self.timer.elapsed()
        self.think.phase = "%s · 第 %d/%d 代 [%s]" % (
            self.optimizer, gen, self.generations, self._backend)
        self.think.best_move = self._best_move
        self.think.best_value = (self._best_score
                                if self._best_score > VERY_BAD else 0.0)
        self.think.top_moves = self._top_moves()
        self.think.note = note
        # 如果最好成绩提高，就把连续停滞次数清零。
        # 否则加 1，供遗传算法判断是否要改换搜索方向。
        if self._best_score > self._last_best + 1e-9:
            self._last_best = self._best_score
            self._stall = 0
        else:
            self._stall += 1

    # -------------------- 对外唯一入口 --------------------

    @trace_execution
    def select_move(self, board, on_progress=None) -> Optional[Tuple[int, int]]:
        # 遗传、差分进化、粒子群和蜂群都从这里开始选步。
        # 它们共用推演和评分方法，改进方案的办法各不相同。
        self._begin_think()
        # 推演视野按棋种自适应：象棋将军过滤贵、19 路围棋气计算贵
        if type(board).__name__ == "ChessBoard":
            self.horizon = min(self.horizon, 3)
        elif type(board).__name__ == "GoBoard" and board.size >= 19:
            self.horizon = min(self.horizon, 4)
        # 准备好这一手的计数和计时器。
        # 后面每一代开始前，都会问这只计时器还有没有时间。
        self._reset_search()
        self.timer.start()

        legal = board.get_legal_moves()
        if not legal:
            self.think.note = "无合法步，停一手"
            self.think.finish()
            self._emit(on_progress)
            return None

        # 先在五子棋里检查有没有可以直接赢或必须堵的位置。
        # 有明确走法，就跳过后面的多轮试验。
        forced, note = forced_move(board, self.player)
        if forced is not None:
            self.think.phase = "强制预检"
            self.think.note = note
            self.think.best_move = forced
            self.think.best_value = WIN_SCORE
            self.think.done = self.think.total = 1
            self.think.top_moves = [(forced, 1, WIN_SCORE)]
            self.think.elapsed = self.timer.elapsed()
            self.think.finish()
            self._emit(on_progress)
            return forced

        # 先给初始种群打一轮分，作为后续每一代改进走法的起点。
        pop = self._init_population(board)
        # pop 存放各套方案，scores 按同样的顺序放成绩。
        # 例如 scores[2] 就是第三套方案的分数。
        scores = self._assess_population(board, pop)
        self._publish(0, "棋理先验已注入")
        self._emit(on_progress)

        # 每轮把上一批方案和成绩交给所选算法。
        # 改进后的方案再打分，就成了下一轮的起点。
        for gen in range(1, self.generations + 1):
            if self.timer.timeout:
                break
            # 由所选优化器生成下一代，随后把这一代的最佳走法和进度发送给界面。
            pop, scores = self._step(pop, scores, board, gen)
            self._publish(gen)
            self._emit(on_progress)

        # 即使改到一半就用完时间，
        # 也能取出各轮中见过的最高分方案，拿它的第一步去下。
        move = self._best_move
        if move is None or move not in legal:
            # 如果最佳方案没有给出合法首步，
            # 就从本局面可用的候选或合法走法里取第一步。
            cands = current_candidates(board)
            move = cands[0] if cands else legal[0]
        self.think.best_move = move
        if self.timer.timeout:
            self.think.note = "预算用尽，返回当前最优"
        else:
            self.think.note = "搜索完成"
        self.think.finish()
        self._emit(on_progress)
        return move

    def _step(self, pop, scores, board, gen):
        """由子类实现：执行一代进化，返回 (新种群, 新适应度)。"""
        raise NotImplementedError
