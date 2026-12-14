# -*- coding: utf-8 -*-
"""
AI 工厂：根据算法名称字符串实例化对应算法对象。

对局层只需传入 'mcts' / 'alphabeta' / 'random'，无需关心具体类构造细节；
后续新增算法时，在注册表 _REGISTRY 中登记即可被主程序识别。
"""

from typing import Optional

from .base_ai import BaseAI
from .mcts import MCTSAI
from .alpha_beta import AlphaBetaAI
from .random_ai import RandomAI
from .evolution import (ImprovedGeneticAI, DifferentialEvolutionAI,
                        ParticleSwarmAI, ArtificialBeeColonyAI)
from utils.logger import log_warn

# 算法标识 → 算法类 的注册表
# 左边是菜单和配置使用的算法名，右边是实现该算法的类。
# 比如选 mcts，后面就会创建 MCTSAI。
_REGISTRY = {
    "mcts": MCTSAI,
    "alphabeta": AlphaBetaAI,
    "random": RandomAI,
    "iga": ImprovedGeneticAI,
    "de": DifferentialEvolutionAI,
    "pso": ParticleSwarmAI,
    "abc": ArtificialBeeColonyAI,
}


def create_ai(algo_name: Optional[str], player: int, config) -> Optional[BaseAI]:
    """
    工厂方法：创建 AI 实例。

    参数：
        algo_name: 算法标识；None 表示该方为人类玩家，返回 None；
        player:    AI 代表的玩家编号（BLACK / WHITE）；
        config:    全局运行配置。
    返回：
        对应 AI 实例；algo_name 为 None 时返回 None。
    """
    # 算法名为 None 表示这一方由人来下，对局程序会等待玩家点击棋盘。
    if algo_name is None:
        return None

    if algo_name == "edax":
        # 延迟导入：未选该算法时不加载适配层，也不检查外部引擎文件
        from .othello_ext.edax_ai import EdaxAI
        return EdaxAI(player, config)

    if algo_name not in _REGISTRY:
        log_warn(f"未知 AI 算法 {algo_name}，已退回随机策略")
        algo_name = "random"

    # 按菜单或配置中的算法名创建实例，传入执棋方和本次对局的搜索参数。
    return _REGISTRY[algo_name](player, config)
