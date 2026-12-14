# -*- coding: utf-8 -*-
"""
AI 候选走法裁剪与启发式评分。

作用：
1. candidate_moves —— 把「全盘所有空位」裁剪为「已有棋子邻域内的空位」，
   大幅缩小搜索分支因子（五子棋 225 → 约 40~80 个候选），是搜索变强的关键；
2. gomoku_winning_moves —— 找出「下一手直接连成五子」的落点，供 AI 强制
   进攻 / 防守兜底；
3. move_heuristic_score —— 给单个候选步打「棋理分」，用于走法排序（Alpha-Beta
   优先搜索高价值分支、更快触发剪枝）与 MCTS 扩展 / 模拟的启发式选步。

本模块只依赖规则层与 evaluator 的纯棋型打分，不依赖 pygame。
"""

from typing import List, Tuple

from core.base_board import EMPTY
from ai.evaluator import _pattern_score, _GOMOKU_DIRS, _OTHELLO_WEIGHTS

# 邻域裁剪半径（格）：离已有棋子多远仍视为「相关候选」
CANDIDATE_RADIUS = 2

# 中国象棋走法为 (起点编码, 终点编码)，编码 = row * 9 + col
_CHESS_COLS = 9
_CHESS_GAIN = {1: 10000, 2: 200, 3: 200, 4: 400, 5: 900, 6: 450, 7: 100}


def is_near_stone(board, move: Tuple[int, int], radius: int = 1) -> bool:
    """判断 move 是否落在已有棋子 radius 格邻域内。"""
    # move 中的两个数依次表示行和列。dr、dc 表示从这里出发，要走几行、几列。
    r, c = move
    # 半径为 1 时，两层循环分别尝试 -1、0、1，
    # 合起来正好覆盖以这个点为中心的九个格子。
    for dr in range(-radius, radius + 1):
        for dc in range(-radius, radius + 1):
            # 行、列都移动 0 格会回到中心。
            # continue 跳过中心，半径为 1 时只检查周围八格。
            if dr == 0 and dc == 0:
                continue
            nr, nc = r + dr, c + dc
            # 先确认邻格在棋盘内，再看有没有棋子。
            # 找到一个邻居就能回答“附近有棋”。
            if board.in_bounds(nr, nc) and board.board[nr][nc] != EMPTY:
                return True
    return False


def candidate_moves(board) -> List[Tuple[int, int]]:
    """
    返回当前玩家应优先搜索的候选走法列表。

    - 黑白棋：合法步天然很少，直接返回全部合法步（不做裁剪）；
    - 五子棋：只返回已有棋子 2 格邻域内的空位；棋盘为空时返回中心附近点位；
    - 围棋（规则代码保留）：同样采用邻域裁剪。
    """
    # 先向棋盘询问符合本棋种规则的走法，再决定哪些值得交给搜索。
    legal = board.get_legal_moves()
    # 空列表 [] 表示规则允许的走法已经用完了，后面也就没有需要筛选的点。
    if not legal:
        return []

    # 看棋盘属于哪种游戏。
    # 同一个叫 get_legal_moves 的函数，各棋种用自己的规则找走法。
    kind = type(board).__name__
    if kind in ("OthelloBoard", "ChessBoard"):
        # 合法步本身已足够少（或走法含起止点），不做邻域裁剪
        return legal

    # 棋盘尚无棋子：五子棋落在中心附近即可，围棋同理
    # 逐行逐列找出已经有棋子的坐标，黑子和白子都算。
    # 后面会沿着它们寻找附近的空位。
    stones = [(r, c) for r in range(board.size)
              for c in range(board.size) if board.board[r][c] != EMPTY]
    if not stones:
        # 例如 15 路棋盘的行列编号是 0 到 14。
        # 15 除以 2，// 只取整数部分 7，中心就是 (7, 7)。
        mid = board.size // 2
        if kind == "GomokuBoard":
            # 空盘时还没有棋子可供参考，
            # 五子棋先列出中心和它左上、上方、左方的三个点。
            return [(mid, mid), (mid - 1, mid - 1), (mid - 1, mid), (mid, mid - 1)]
        return [(mid, mid)]

    # 邻域裁剪：收集已有棋子 CANDIDATE_RADIUS 格内的空位
    # cand 是集合。同一个空位可能靠近好几颗棋，用集合只会把它记一次。
    cand: set = set()
    for r, c in stones:
        # 半径为 2 时，每颗棋都向上、下、左、右各看两格。
        # 两层循环扫过一个 5×5 的方形区域。
        for dr in range(-CANDIDATE_RADIUS, CANDIDATE_RADIUS + 1):
            for dc in range(-CANDIDATE_RADIUS, CANDIDATE_RADIUS + 1):
                nr, nc = r + dr, c + dc
                # nr、nc 是刚算出的新位置。越过边界或已经有棋的格子都要跳过。
                if board.in_bounds(nr, nc) and board.board[nr][nc] == EMPTY:
                    cand.add((nr, nc))

    # 兜底：若裁剪结果为空（理论不发生），退回全部合法步
    # 只保留同时满足“规则允许”和“靠近棋子”的点，顺序沿用原来的合法步列表。
    result = [m for m in legal if m in cand]
    return result or legal


def gomoku_winning_moves(board, player: int) -> List[Tuple[int, int]]:
    """
    找出 player 下一手落子即可连成五子的全部位置（五子棋专用）。

    原理：在副本的棋格上临时放置一枚 player 棋子，用规则层的连子统计
    判断是否达到五连；检查后立即恢复空位，不改变棋盘状态。
    """
    moves: List[Tuple[int, int]] = []
    # 只有五子棋靠连五获胜。其他棋种在这里交回空列表，调用方会继续下一项检查。
    if type(board).__name__ != "GomokuBoard":
        return moves

    # 假设轮到 player 下，依次尝试每个空点。
    # 传入对方颜色时，同一段代码就能找出需要堵的位置。
    for r in range(board.size):
        for c in range(board.size):
            if board.board[r][c] != EMPTY:
                continue
            # 临时落子（不经过 apply_move，避免副作用）
            board.board[r][c] = player
            # 比如“黑 黑 空 黑 黑”，在空格补黑后最长连线变成 5，
            # 就把这个空格的坐标记下来。
            if board._count_line(r, c, player) >= 5:
                moves.append((r, c))
            # 无论这个点能不能赢，都撤掉刚试的棋，再试下一个空点。
            board.board[r][c] = EMPTY
    return moves


def gomoku_attack_points(board, player: int) -> List[Tuple[int, int]]:
    """
    五子棋进攻成四点：player 落子后能立即形成「活四」（双端开放的 4 连）
    的全部位置。

    用途：己方活三存在时，先手成活四必胜（对手必须防守，否则下一步五连），
    进攻价值高于被动堵对手活三。用棋型分判定：活四 12000 分；冲四 1500
    分只是单端威胁（对手可堵死），不视为必胜进攻点。
    """
    points: List[Tuple[int, int]] = []
    if type(board).__name__ != "GomokuBoard":
        return points

    # 这次找的是下一手能造出强威胁的空点。
    # 例如把两头都空的三连扩成两头都空的四连。
    for r in range(board.size):
        for c in range(board.size):
            if board.board[r][c] != EMPTY:
                continue
            # 用活四的分值门槛筛进攻点，供强制预检判断哪些位置能形成强威胁。
            # 12000 来自 _pattern_score 的活四分值。
            # 用大于等于，也会收下分数更高的五连。
            if _gomoku_point_score(board, r, c, player) >= 12000:
                points.append((r, c))
    return points


def gomoku_defense_points(board, defender: int) -> List[Tuple[int, int]]:
    """
    五子棋软性防守点：对手「活三 / 冲三 / 跳三」威胁的开放两端。

    覆盖成五预检之外的早期威胁：对手三连若不及时堵端，下一步即成
    活四 / 冲四，再下一步必胜。返回的端点用于候选排序前置与 rollout
    战术优先，属于「强优先」而非「绝对强制」。

    支持两类三连威胁：
    1. 连续三连（XXX，两端皆空）——经典活三；
    2. 跳三（X_XX / XX_X，4 格内 3 子 1 空、两端皆空）——跳活三，
       补中间空位即成连续活四，威胁等级与连活三一致；
    四连及以上由 gomoku_winning_moves 的强制预检处理。
    """
    points: List[Tuple[int, int]] = []
    if type(board).__name__ != "GomokuBoard":
        return points

    # defender 是要防守的一方。先换到对手的颜色，找出哪些连续的棋可能形成威胁。
    opponent = board.opponent(defender)
    seen: set = set()

    for r in range(board.size):
        for c in range(board.size):
            if board.board[r][c] != opponent:
                continue
            # dr、dc 决定现在沿哪条线数。
            # 例如 (0, 1) 表示行号不变、列号加 1，也就是往右看。
            for dr, dc in _GOMOKU_DIRS:
                # 只统计起点恰为段首的完整段（避免同段重复扫描）
                br, bc = r - dr, c - dc
                if board.in_bounds(br, bc) and board.board[br][bc] == opponent:
                    # 如果左边还是同色棋，
                    # 横向的这一段就已经从更左边开始算过了，换个方向看。
                    continue

                # 沿该方向数出 opponent 的连续段
                count = 0
                rr, cc = r, c
                # 每遇到一颗相连的对方棋，count 加 1。
                # 退出时 rr、cc 停在这串棋后面的第一格。
                while (board.in_bounds(rr, cc)
                       and board.board[rr][cc] == opponent):
                    count += 1
                    rr += dr
                    cc += dc
                if count > 3:
                    continue  # 四连及以上交给成五强制层

                # 段尾（第一个非 opponent 格）必须为空，否则被堵
                if not board.in_bounds(rr, cc) or board.board[rr][cc] != EMPTY:
                    continue

                # 跳子检测：段尾空位后是否紧跟 opponent 子（跳三形态）
                jr, jc = rr + dr, cc + dc
                # 例如“白 白 空 白”，前半段 count 是 2。
                # 跨过空格再数，后半段 jcount 是 1。
                jcount = 0
                while (board.in_bounds(jr, jc)
                       and board.board[jr][jc] == opponent):
                    jcount += 1
                    jr += dr
                    jc += dc

                # 总子数必须为 3：count==3（连续活三）或 count+跳子==3（跳三）
                if count + jcount != 3:
                    continue

                # 两端必须为空：段首前 + 段尾（无跳子时）或跳子后
                end1 = (r - dr, c - dc)
                # 有跳空时，第二个端点要取最后一颗棋的外侧。
                # 中间的空格由前面的进攻点检查处理。
                end2 = (rr, cc) if jcount == 0 else (jr, jc)
                if (board.in_bounds(*end1)
                        and board.board[end1[0]][end1[1]] == EMPTY
                        and board.in_bounds(*end2)
                        and board.board[end2[0]][end2[1]] == EMPTY):
                    for pt in (end1, end2):
                        # 一个点可能同时挡住横向和斜向的威胁。
                        # seen 记住已经收过的坐标，避免重复添加。
                        if pt not in seen:
                            seen.add(pt)
                            points.append(pt)
    return points


def gomoku_forced_move(board, player):
    """
    五子棋战术强制预检（四层优先级），命中返回 (move, note)，否则 None。

    1. 己方一手成五 → 直接取胜；
    2. 对手一手成五 → 必须堵；
    3. 己方可成活四 → 抢先制造必胜威胁；
    4. 对手可成活四 → 强制占掉该点。这一层覆盖连续活三两端，以及
       跳三 1011 / 1101（X_XX / XX_X）补中间空位直接连成活四的情形；
       若没有成活四点，再退回活三 / 跳三的堵端点。

    供 MCTS / Alpha-Beta / 群体优化 AI 共用，避免三份预检逻辑各自漂移。
    """
    # 这里做的是五子棋开搜前的快速判断。
    # 只要某一项选出了走法，return 就会结束整次预检。
    if type(board).__name__ != "GomokuBoard":
        return None
    opponent = board.opponent(player)

    # 按紧迫程度检查战术：己方能立即成五就取胜，否则先堵住对手下一手的成五点。
    my_wins = gomoku_winning_moves(board, player)
    if my_wins:
        # [0] 取找到的第一个制胜点。一起返回的文字会显示在 AI 的思考说明里。
        return my_wins[0], "发现制胜点，直接成五"

    # 刚才试的是我下哪里会赢。现在交换颜色再试一次，找出对手下一手就能赢的位置。
    opp_wins = gomoku_winning_moves(board, opponent)
    if opp_wins:
        return opp_wins[0], "检测到对手成五点，强制防守"

    # 双方都没有立即取胜的点，再看我能否做出活四。
    # 两头都能成五，对手一手只能堵一头。
    attacks = gomoku_attack_points(board, player)
    if attacks:
        return attacks[0], "己方活三成四，抢先制造活四"

    # 对手下一手能直接做成活四的点最致命，含跳三补中间（1101 / 1011）
    opp_attacks = gomoku_attack_points(board, opponent)
    # 例如“空 白 白 空 白 空”，白方补中间就成活四。黑方可以先占住中间的空格。
    if opp_attacks:
        return opp_attacks[0], "检测到对手活三 / 跳三成活四点，强制堵点"

    # 再检查能否从两端阻止对方延长三连。所有检查都没选出一步，才交回常规搜索。
    defs = gomoku_defense_points(board, player)
    if defs:
        return defs[0], "检测到对手活三 / 跳三，堵端防守"
    return None


def _gomoku_point_score(board, r: int, c: int, player: int) -> int:
    """
    计算 player 若在 (r, c) 落子后，能形成的最大四方向棋型分。

    只做临时落子 + 恢复，不改变棋盘最终状态。
    """
    # 在空点暂放一子，比较经过它的四个方向，取最强棋型后恢复空点。
    board.board[r][c] = player
    best = 0
    for dr, dc in _GOMOKU_DIRS:
        # 统计以 (r, c) 为中心、沿 (dr, dc) 方向的连续段与开放端
        # 刚试放的这颗也算一颗，所以 count 从 1 开始。
        # open_ends 数这条线两端还有几个空位。
        count = 1
        open_ends = 0
        # 正方向延伸
        rr, cc = r + dr, c + dc
        # 以向右为例，遇到同色就把长度加 1，再往右移。
        # 碰到空格、异色或棋盘外就停。
        while board.in_bounds(rr, cc) and board.board[rr][cc] == player:
            count += 1
            rr += dr
            cc += dc
        # 棋盘外没有可落子点，视为封闭端而不是开放端。
        if board.in_bounds(rr, cc) and board.board[rr][cc] == EMPTY:
            open_ends += 1
        # 反方向延伸
        # 从原落点重新往反方向看，沿用前面数到的长度，落点本身只算一次。
        rr, cc = r - dr, c - dc
        while board.in_bounds(rr, cc) and board.board[rr][cc] == player:
            count += 1
            rr -= dr
            cc -= dc
        if board.in_bounds(rr, cc) and board.board[rr][cc] == EMPTY:
            open_ends += 1
        # 例如同一落点横向形成活三、纵向形成二连，就用其中更高的分数代表这个点。
        best = max(best, _pattern_score(count, open_ends))
    # 把格子恢复为空，下一次可以在完全相同的局面里试放另一方的棋。
    board.board[r][c] = EMPTY
    return best


def move_heuristic_score(board, move: Tuple[int, int], player: int) -> float:
    """
    给候选步 move 打棋理分（以将要落子方 player 视角）：

    - 五子棋：己方在此落子形成的最大棋型分 + 对手若在此落子形成的棋型分
      （防守价值，权重稍高），再加邻域位置小奖励；
    - 黑白棋：直接使用位置权重表（角 > 边 > 中心）。
    分值仅供排序与加权随机使用，不参与终局判定。
    """
    r, c = move
    kind = type(board).__name__

    if kind == "ChessBoard":
        # 象棋的 move 里存的是起点和终点编号。
        # 把终点 c 除以 9，商是行，余数是列。
        tr, tc = divmod(c, _CHESS_COLS)
        victim = board.board[tr][tc] if board.in_bounds(tr, tc) else 0
        # 目标格有对手棋子时，取个位数识别兵种。吃到车的分值比吃到兵高。
        gain = _CHESS_GAIN.get(victim % 10, 0) if victim else 0
        return float(gain + (4 - abs(4 - tc)) * 2)

    if kind == "OthelloBoard":
        if board.in_bounds(r, c):
            # 用坐标查位置分。在标准黑白棋盘上，
            # 角落得 120 分，紧挨角落的某些格子会扣分。
            return float(_OTHELLO_WEIGHTS[r][c])
        return 0.0

    # 同一空点分别让双方试下；既能进攻又能挡住对手的点，在候选排序中得分更高。
    if kind == "GomokuBoard":
        opponent = board.opponent(player)
        attack = _gomoku_point_score(board, r, c, player)
        # 假设对手占到这里，分越高就代表越值得提前去堵。
        # 下行还给靠近已有棋子的点加 4 分。
        defend = _gomoku_point_score(board, r, c, opponent)
        near = 4.0 if is_near_stone(board, (r, c)) else 0.0
        # 例如进攻得 100、防守得 200，另外有 4 分邻近奖励，
        # 合计 100 + 200 × 1.3 + 4 = 364。
        return float(attack) + defend * 1.3 + near

    # 其它棋种（围棋等）：邻域优先即可
    return 4.0 if is_near_stone(board, (r, c)) else 0.0


def sort_moves_by_heuristic(board, moves: List[Tuple[int, int]],
                            player: int) -> List[Tuple[int, int]]:
    """按启发式评分从高到低排序候选走法（评分高的优先搜索 / 优先扩展）。"""
    # sorted 默认从小到大排。给评分加负号后，
    # 原来分数最高的走法就会排在列表最前面。
    return sorted(moves, key=lambda m: -move_heuristic_score(board, m, player))
