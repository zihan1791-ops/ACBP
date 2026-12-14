# -*- coding: utf-8 -*-
"""
四种群体优化算法的下棋 AI 实现。

全部继承 EvolutionaryAI，对外只有 select_move(board, on_progress)；
每个类只在 _step() 里实现自己的一代算子：
    ImprovedGeneticAI        改进遗传算法（精英保留 + 自适应变异 + 停滞重启）
    DifferentialEvolutionAI  差分进化 DE/rand/1/bin
    ParticleSwarmAI          粒子群 PSO（惯性权重线性递减）
    ArtificialBeeColonyAI    人工蜂群 ABC（雇佣蜂 / 跟随蜂 / 侦察蜂）

连续算子产生的分量统一按模 1 回绕到 [0,1)，由 kernel.decode 负责
翻译成合法着法，算子层不需要知道棋盘规则。
"""

from typing import List

from .base import EvolutionaryAI
from .kernel import VERY_BAD


class ImprovedGeneticAI(EvolutionaryAI):
    """改进遗传算法：锦标赛选择 + 均匀交叉 + 自适应高斯变异。"""

    name = "iga"
    display_name = "改进GA"
    optimizer = "改进遗传算法"

    def __init__(self, player, config) -> None:
        super().__init__(player, config)
        self.elite = max(1, int(getattr(config, "evo_elite", 2)))
        self.stall_limit = max(2, int(getattr(config, "evo_stall_limit", 6)))
        self.base_mutation = 0.35

    def _tournament(self, pop, scores):
        # 一场小组赛随机抽最多三套方案来比，
        # 得分最高的获得一次把自己部分走法传给下一代的机会。
        k = min(3, len(pop))
        best = max(self.rng.sample(range(len(pop)), k),
                   key=lambda i: scores[i])
        return pop[best]

    def _step(self, pop, scores, board, gen):
        n = len(pop)
        order = sorted(range(n), key=lambda i: -scores[i])
        # 变异就是随机修改方案的一部分。代数越靠后，
        # 修改概率越低，已经找到的好走法就更容易保留下来。
        mutation = self.base_mutation * (1.0 - 0.8 * gen / max(1, self.generations))

        # 停滞重启：连续多代无改进时只保留最强个体，其余重新随机化
        keep = 1 if self._stall >= self.stall_limit else self.elite
        # 先原样复制排名靠前的方案。
        # 其余名额由下面的交叉和变异产生，停滞时只原样保留第一名。
        new_pop = [list(pop[i]) for i in order[:keep]]

        while len(new_pop) < n:
            # 从小组竞赛中选两个亲本，子代逐项继承其中一方的走法编码，再随机变异。
            p1 = self._tournament(pop, scores)
            p2 = self._tournament(pop, scores)
            # 每个位置都重新做一次二选一。
            # 例如新方案的第一项可以来自 p1，第二项可以来自 p2。
            child = [p1[d] if self.rng.random() < 0.5 else p2[d]
                     for d in range(self.horizon)]
            for d in range(self.horizon):
                if self.rng.random() < mutation:
                    # 随机改动后，用 % 1.0 把数值绕回范围内。
                    # 例如 1.08 会变成约 0.08。
                    child[d] = (child[d] + self.rng.gauss(0.0, 0.15)) % 1.0
            new_pop.append(child)

        return new_pop, self._assess_population(board, new_pop)


class DifferentialEvolutionAI(EvolutionaryAI):
    """差分进化：DE/rand/1/bin，边界按模 1 回绕。"""

    name = "de"
    display_name = "差分进化"
    optimizer = "差分进化 DE"

    def __init__(self, player, config) -> None:
        super().__init__(player, config)
        self.F = float(getattr(config, "evo_de_f", 0.6))
        self.CR = float(getattr(config, "evo_de_cr", 0.85))

    def _step(self, pop, scores, board, gen):
        n = len(pop)
        new_pop: List[List[float]] = []
        new_scores: List[float] = []

        for i in range(n):
            # 已经超时就把原方案和原分数一起保留，
            # 保持下一代的方案数与成绩数一致。
            if self.timer.timeout:
                new_pop.append(list(pop[i]))
                new_scores.append(scores[i])
                continue
            # 为当前个体挑三个不同的参考个体，用其中两者的差值生成试验向量。
            others = [j for j in range(n) if j != i]
            a, b, c = self.rng.sample(others, 3)
            # jrand 指定一个必须尝试变化的位置，
            # 避免这一轮的所有位置都只照抄原方案。
            jrand = self.rng.randrange(self.horizon)
            trial = []
            for d in range(self.horizon):
                if self.rng.random() < self.CR or d == jrand:
                    # 对同一项，先看 b 与 c 相差多少，再按比例 F 加到 a 上。
                    # 比如 a 为 0.4、b 为 0.7、c 为 0.5，
                    # F 为 0.6，试验值就是 0.52。
                    trial.append((pop[a][d] + self.F * (pop[b][d] - pop[c][d])) % 1.0)
                else:
                    trial.append(pop[i][d])
            # 试验向量至少和原个体一样好时才替换它，否则保留原来的走法序列。
            fs = self._assess(board, trial)
            if fs >= scores[i]:
                new_pop.append(trial)
                new_scores.append(fs)
            else:
                new_pop.append(list(pop[i]))
                new_scores.append(scores[i])
        return new_pop, new_scores


class ParticleSwarmAI(EvolutionaryAI):
    """粒子群：全局版 PSO，惯性权重随代数从 0.9 线性降到 0.4。"""

    name = "pso"
    display_name = "粒子群"
    optimizer = "粒子群 PSO"

    def _step(self, pop, scores, board, gen):
        n = len(pop)
        # 粒子代表一套走法方案，位置是一串选步用的小数，
        # 速度表示下一轮每个小数准备改变多少。
        if self._velocity is None:
            self._velocity = [[self.rng.uniform(-0.1, 0.1)
                               for _ in range(self.horizon)] for _ in pop]
            # 先把每个粒子的出发位置记作它自己的最好位置。
            # 以后只有成绩更好时才会更新。
            self._pbest = [list(v) for v in pop]
            self._pbest_scores = list(scores)

        # w 决定保留多少上轮的速度。代数越大，旧速度的影响越小。
        # 下两行找出全体曾经到过的最好位置。
        w = 0.9 - 0.5 * min(1.0, gen / max(1, self.generations))
        g = max(range(n), key=lambda i: self._pbest_scores[i])
        gbest = self._pbest[g]

        new_pop: List[List[float]] = []
        for i in range(n):
            vel, pos = self._velocity[i], pop[i]
            nv, nx = [], []
            for d in range(self.horizon):
                r1, r2 = self.rng.random(), self.rng.random()
                # 粒子的速度由惯性、靠近自身最佳位置和靠近群体最佳位置三部分组成。
                v = (w * vel[d]
                     + 1.6 * r1 * (self._pbest[i][d] - pos[d])
                     + 1.6 * r2 * (gbest[d] - pos[d]))
                # 限制一次最多改变 0.3。
                # 例如当前位置是 0.4、算出的速度是 0.5，就只走到 0.7。
                v = max(-0.3, min(0.3, v))
                nv.append(v)
                nx.append((pos[d] + v) % 1.0)
            self._velocity[i] = nv
            new_pop.append(nx)

        new_scores = self._assess_population(board, new_pop)
        for i, s in enumerate(new_scores):
            # 拿这个粒子的新成绩和它自己的历史最高分比。
            # 破纪录才更新它记住的位置。
            if s > self._pbest_scores[i]:
                self._pbest_scores[i] = s
                self._pbest[i] = list(new_pop[i])
        return new_pop, new_scores


class ArtificialBeeColonyAI(EvolutionaryAI):
    """人工蜂群：雇佣蜂邻域搜索 + 跟随蜂轮盘赌 + 侦察蜂重置。"""

    name = "abc"
    display_name = "人工蜂群"
    optimizer = "人工蜂群 ABC"

    def __init__(self, player, config) -> None:
        super().__init__(player, config)
        self.limit = max(2, int(getattr(config, "evo_abc_limit", 5)))

    def _perturb(self, pop, i):
        # 复制一套方案，只随机挑其中一项 d 修改。
        # 其余项保留，方便比较这一次小改动有没有用。
        v = list(pop[i])
        d = self.rng.randrange(self.horizon)
        k = self.rng.randrange(len(pop))
        phi = self.rng.uniform(-1.0, 1.0)
        v[d] = (v[d] + phi * (v[d] - pop[k][d])) % 1.0
        return v

    def _step(self, pop, scores, board, gen):
        n = len(pop)
        # 蜂群里每个“食物源”就是一套方案。
        # 每套方案分别记录连续多少次尝试都没能提分。
        if self._trials is None:
            self._trials = [0] * n

        # 雇佣蜂：每个食物源做一次邻域扰动
        for i in range(n):
            if self.timer.timeout:
                break
            cand = self._perturb(pop, i)
            fs = self._assess(board, cand)
            # 改完得分更高就用新方案顶替旧的，失败次数归零。
            # 没提高就保留原方案，记一次失败。
            if fs > scores[i]:
                pop[i], scores[i], self._trials[i] = cand, fs, 0
            else:
                self._trials[i] += 1

        # 跟随蜂：按适应度轮盘赌选择更值得开发的食物源
        valid = [s for s in scores if s > VERY_BAD]
        base = min(valid) if valid else 0.0
        # 减去最低有效分再加 1，把分数变成抽取权重。
        # 例如 -3 分和 1 分会变成 1 份和 5 份机会。
        weights = [(s - base + 1.0) if s > VERY_BAD else 0.0 for s in scores]
        total = sum(weights)
        if total > 0:
            for _ in range(n):
                if self.timer.timeout:
                    break
                # 累加各食物源的权重，选中覆盖本次随机数的食物源，再尝试改进它。
                r = self.rng.random() * total
                acc, pick = 0.0, 0
                for i, w in enumerate(weights):
                    acc += w
                    # 如果权重是 1 和 5，抽到 3 时，第一个累计值 1 还不够，
                    # 第二个累计到 6，就选中第二套方案。
                    if acc >= r:
                        pick = i
                        break
                cand = self._perturb(pop, pick)
                fs = self._assess(board, cand)
                if fs > scores[pick]:
                    pop[pick], scores[pick], self._trials[pick] = cand, fs, 0
                else:
                    self._trials[pick] += 1

        # 侦察蜂：长期未改进的食物源直接放弃
        for i in range(n):
            if self._trials[i] >= self.limit:
                # 同一套方案反复修改都没有改好，
                # 换一套随机方案重新试，给其他方向一次机会。
                pop[i] = self._random_vector()
                scores[i] = self._assess(board, pop[i])
                self._trials[i] = 0
        return pop, scores
