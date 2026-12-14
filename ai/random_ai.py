# -*- coding: utf-8 -*-
"""随机基线 AI：从合法步中随机选择一步。

用途：
1. 跑通对局流程、验证规则与界面；
2. 作为算法 PK 的对照基线，方便观察 MCTS / Alpha-Beta 的提升效果。
"""

import random
from ai.execution_trace import trace_execution
from typing import Optional, Tuple

from .base_ai import BaseAI


class RandomAI(BaseAI):
    """随机策略 AI。"""

    name = "random"
    display_name = "随机"

    @trace_execution
    def select_move(self, board, on_progress=None) -> Optional[Tuple[int, int]]:
        # 先问棋盘这一方现在能走哪几步。
        # 如果列表为空，就交回 None，避免从空列表抽签。
        legal = board.get_legal_moves()
        if not legal:
            return None

        self._begin_think()
        self.think.phase = "随机选步"
        # 从所有合法走法中等概率抽取一步，作为其他搜索算法的对照。
        # 例如只有 4 个合法点，
        # 每个点都有四分之一的机会被选中，抽到哪个就走哪个。
        move = random.choice(legal)
        self.think.best_move = move
        self.think.note = "随机基线"
        # 先通知界面抽中了哪一步，再把这一步返回给对局程序，由它负责正式落子。
        self._emit(on_progress)
        self.think.finish()
        return move
