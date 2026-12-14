# -*- coding: utf-8 -*-
"""
局面评估函数库。

作用：为 Alpha-Beta 剪枝搜索在叶子节点提供「局面优劣」量化分值；
分值以评估方 player 视角给出：正数表示 player 占优，负数表示对手占优。
不同棋种使用各自适配的评估策略，通过棋盘类名自动分发。

注意：终局胜负由棋盘规则层判定并给出极大 / 极小奖励（在 alpha_beta 中
实现），本模块只负责中盘局面的启发式打分。
"""

from typing import List, Tuple

from core.base_board import EMPTY, BLACK


# -------------------- 黑白棋位置权重表（8×8） --------------------
# 设计思路：角落价值最高且无法被翻转；紧邻角落的位置最容易让对方抢角，
# 价值很低；边中段与中心位置价值居中。该权重表是黑白棋经典位置启发式。
_OTHELLO_WEIGHTS: List[List[int]] = [
    [120, -20,  20,   5,   5,  20, -20, 120],
    [-20, -40,  -5,  -5,  -5,  -5, -40, -20],
    [ 20,  -5,  15,   3,   3,  15,  -5,  20],
    [  5,  -5,   3,   3,   3,   3,  -5,   5],
    [  5,  -5,   3,   3,   3,   3,  -5,   5],
    [ 20,  -5,  15,   3,   3,  15,  -5,  20],
    [-20, -40,  -5,  -5,  -5,  -5, -40, -20],
    [120, -20,  20,   5,   5,  20, -20, 120],
]


def _chess_score(board, player: int) -> float:
    """中国象棋：子力差 + 中心控制（轻量版，避免每次生成全合法步）。"""
    opponent = board.opponent(player)
    # 分别把双方剩余棋子的价值加起来再相减。
    # 比如其他子力一样，我多一辆车，这一项就多 900 分。
    material = board.piece_values(player) - board.piece_values(opponent)
    # 在子力差的基础上计算占中优势，越靠近中路的己方棋子加分越多。
    center = 0
    for r in range(board.rows):
        for c in range(board.cols):
            cell = board.board[r][c]
            if not cell:
                continue
            # 列号从 0 到 8。正中间第 4 号列算 8 分，
            # 最边上的列算 0 分。己方加分，对方扣分。
            weight = (4 - abs(4 - c)) * 2
            center += weight if cell // 10 == player else -weight
    return float(material + center)


def evaluate(board, player: int) -> float:
    """根据棋盘类型自动选择评估器，返回 player 视角的局面分值。"""
    # 以传入的玩家为评分视角，按棋种选用对应的局面评估方法。
    class_name = type(board).__name__
    # 这里拿到的是推演走到一半的棋盘。五子棋看连子，黑白棋看位置和能走的步数。
    # 调用方拿到的是一个用于比较局面的分数，哪种走法更好还要由搜索来决定。
    if class_name == "GomokuBoard":
        return _gomoku_score(board, player)
    if class_name == "OthelloBoard":
        return _othello_score(board, player)
    if class_name == "GoBoard":
        return _go_score(board, player)
    if class_name == "ChessBoard":
        return _chess_score(board, player)
    return 0.0


# ===================== 五子棋评估 =====================

# 五子棋四方向
_GOMOKU_DIRS: List[Tuple[int, int]] = [
    (0, 1), (1, 0), (1, 1), (1, -1),
]


def _pattern_score(count: int, open_ends: int) -> int:
    """
    根据连续棋子数与开放端数量给出棋型分值。

    参数：
        count:     连续同色棋子数量；
        open_ends: 连段两端的空位数量（0=两端被堵，1=一端开放，2=两端开放）。

    关键修正：双端被堵的连段（open_ends==0）是死型——永远不会再延伸成五，
    即使四连也不具威胁，分值必须接近 0；真正的价值集中在至少一端开放
    （活三 / 活四 / 冲四）的棋型上。此修正让「堵住对手活三 / 活四」的
    防守价值能在局面评估中如实体现。
    """
    # 下面用 X 表示同色棋，用点号表示空位。
    # 连续 X 的个数是 count，两端空位数是 open_ends。
    if count >= 5:
        # 五连（理论上终局已提前判定，这里作为兜底高分）
        return 100000
    if count == 4:
        # 例如 .XXXX. 两头都能下，叫活四。
        # 如果左端被堵，只剩右端能下，就叫冲四。
        if open_ends == 2:
            return 12000   # 活四：双端可成五，必胜威胁
        if open_ends == 1:
            return 1500    # 冲四：单端可成五，必须立即防守
        return 5           # 双端封死的四连：死型，无威胁
    if count == 3:
        # 例如 .XXX. 有两个开放端。这里按“三连、两端空”这一条规则给它估分。
        if open_ends == 2:
            return 1200    # 活三：下一步活四
        if open_ends == 1:
            return 120     # 眠三 / 冲三：有限威胁
        return 10          # 双端封死的三连：死型
    # 短连线也能继续发展。两头都能延长的二连，比只能从一头延长的二连分数高。
    if count == 2:
        if open_ends == 2:
            return 120
        if open_ends == 1:
            return 12
        return 2
    if count == 1:
        # 嵌套条件按开放端数依次选分。
        # 孤立的一颗棋在这个方向上可得 8、2 或 1 分。
        return 8 if open_ends == 2 else (2 if open_ends == 1 else 1)
    return 0


def _gomoku_line_score(board, r: int, c: int, dr: int, dc: int, player: int) -> int:
    """
    统计 (r, c) 处沿 (dr, dc) 方向属于 player 的连段分值。
    仅在连段起点（前一格不是己方棋子）统计一次，避免同一棋型重复计分。
    """
    # 前一格不是己方棋子，说明当前点是该连段在本方向上的起点
    pr, pc = r - dr, c - dc
    if board.in_bounds(pr, pc) and board.board[pr][pc] == player:
        # 举例，横着有三颗黑棋。
        # 从第二颗、第三颗往左都还能看到黑棋，就返回 0，避免一串算三遍。
        return 0

    # 向后统计连续己方棋子长度
    count = 0
    rr, cc = r, c
    # 从这串棋的第一颗数起。离开循环时，
    # rr、cc 指向尾部外侧，后面要看这里还能不能下。
    while board.in_bounds(rr, cc) and board.board[rr][cc] == player:
        count += 1
        rr += dr
        cc += dc

    # 统计两端是否为空位（开放端数量）
    open_ends = 0
    # 棋盘外没有可落子点，视为封闭端而不是开放端。
    if board.in_bounds(pr, pc) and board.board[pr][pc] == EMPTY:
        open_ends += 1
    if board.in_bounds(rr, cc) and board.board[rr][cc] == EMPTY:
        open_ends += 1

    # 把刚数出的“连了几颗”和“有几头能接着下”交给上面的棋型分值表。
    return _pattern_score(count, open_ends)


def _gomoku_score(board, player: int) -> float:
    """五子棋局面评估：己方全部棋型得分之和减去对手棋型得分之和。"""
    opponent = board.opponent(player)
    player_score = 0
    opponent_score = 0

    # 分别累计双方在横、竖和两条斜线上的棋型分，供随后计算攻守差值。
    for r in range(board.size):
        for c in range(board.size):
            piece = board.board[r][c]
            if piece == EMPTY:
                continue
            # 同一颗棋可以同时参与一条横线和一条斜线，
            # 所以四个方向都要分别检查。
            for dr, dc in _GOMOKU_DIRS:
                if piece == player:
                    player_score += _gomoku_line_score(board, r, c, dr, dc, player)
                else:
                    opponent_score += _gomoku_line_score(board, r, c, dr, dc, opponent)

    # 同时关注「威胁反制」：对手高分棋型要更重地扣分
    # 例如双方各有 1000 分，最后是 1000 - 1100 = -100。
    # 这样相同大小的对手威胁会扣得更重。
    return player_score - opponent_score * 1.1


# ===================== 黑白棋评估 =====================

def _othello_score(board, player: int) -> float:
    """
    黑白棋评估（三要素加权）：
    1. 位置权重差：角 > 边 > 中心，是最重要的长期价值；
    2. 机动性差：合法步数多的一方更主动，是黑白棋经典中期指标；
    3. 子力差的方向随阶段切换：中盘鼓励「少子灵活」（避免贪翻子被反杀），
       残局鼓励「多子取胜」（终局以子数定胜负）。
    """
    opponent = board.opponent(player)
    player_weight = opponent_weight = 0
    player_count = opponent_count = 0

    # 扫一次棋盘，同时统计双方各占多少格，以及占据这些位置能得多少分。
    for r in range(board.size):
        for c in range(board.size):
            cell = board.board[r][c]
            weight = _OTHELLO_WEIGHTS[r][c]
            # 在 8×8 棋盘上，黑方占一个角，子数加 1，位置分加 120。
            # 空格不给任何一方加分。
            if cell == player:
                player_weight += weight
                player_count += 1
            elif cell == opponent:
                opponent_weight += weight
                opponent_count += 1

    # 机动性：分别统计双方合法步数（临时切换 current_player，结束后恢复）
    saved = board.current_player
    board.current_player = player
    # 假设现在让我下，能选 7 步，再换对手试，他只有 3 步。
    # 两者相差 4，就是我的机动性优势。
    player_mobility = len(board.get_legal_moves())
    board.current_player = opponent
    opponent_mobility = len(board.get_legal_moves())
    # 两次询问都结束了，把行棋方改回进入函数时的值，免得后续推演走错颜色。
    board.current_player = saved

    total = player_count + opponent_count
    midgame = total < 44  # 8×8 共 64 格：44 子以前视为中盘
    piece_diff = player_count - opponent_count
    # 比如我比对手多 2 子。
    # 全盘还不到 44 子时这项扣 2 分，达到 44 子后这项加 6 分。
    if midgame:
        piece_term = -piece_diff * 1.0     # 中盘：子少反而加分（保持灵活）
    else:
        piece_term = piece_diff * 3.0      # 残局：子多获胜

    # 合并位置优势、双方可走步数之差，以及随对局阶段调整的子数分。
    # 位置差每点算 10 分，可走步数差每步算 5 分，最后再加上这一阶段的子数得分。
    return ((player_weight - opponent_weight) * 10.0
            + (player_mobility - opponent_mobility) * 5.0
            + piece_term)


# ===================== 围棋简化评估 =====================

def _go_liberties(board, player: int) -> int:
    """粗略统计 player 全部棋子的气数（相邻空位计数，不做连通块去重）。"""
    liberties = 0
    # 按每颗己方棋子的相邻空点累计气，同一个空点可能被多颗棋子计入。
    for r in range(board.size):
        for c in range(board.size):
            if board.board[r][c] != player:
                continue
            # 与棋子紧挨着的空点叫“气”。
            # 这里只看上下左右，斜角的空点不计入。
            for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                nr, nc = r + dr, c + dc
                if board.in_bounds(nr, nc) and board.board[nr][nc] == EMPTY:
                    liberties += 1
    return liberties


def _go_score(board, player: int) -> float:
    """
    围棋中盘简化评估：棋子数差 + 气数差 + 提子差。
    专业布局 / 厚薄判断不在课程版本评估范围内。
    """
    opponent = board.opponent(player)
    # count_pieces 按黑子、白子的固定顺序返回数量。
    # 下面第一项用的就是黑子数减白子数。
    p_stones, o_stones = board.count_pieces()

    # 提子差按归属方换算
    if player == BLACK:
        p_captured = board.black_captured
        o_captured = board.white_captured
    else:
        p_captured = board.white_captured
        o_captured = board.black_captured

    # 这份简化估分把盘面子数差、相邻空点差和提子数差分别按 3、1、4 倍合在一起。
    score = (p_stones - o_stones) * 3.0
    score += (_go_liberties(board, player) - _go_liberties(board, opponent)) * 1.0
    score += (p_captured - o_captured) * 4.0
    return score
