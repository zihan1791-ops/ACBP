# -*- coding: utf-8 -*-
"""
五子棋（Gomoku）规则实现。

规则要点：
1. 黑棋先行，双方轮流在棋盘交叉点空位落子；
2. 任意一方率先在横、竖、斜任意方向形成连续五枚同色棋子即获胜；
3. 棋盘下满仍未连成五子则判平局；
4. 本实现不设置「禁手」规则，属于大众休闲五子棋口径。
"""

from typing import List, Tuple

from core.base_board import BaseBoard, EMPTY, BLACK, WHITE, DRAW


class GomokuBoard(BaseBoard):
    """五子棋棋盘与规则状态机。"""

    # 五子棋只需要检查四个连线方向（水平、垂直、两条斜线）
    _DIRECTIONS = [
        (0, 1),   # 水平
        (1, 0),   # 垂直
        (1, 1),   # 主斜线（左上 → 右下）
        (1, -1),  # 副斜线（右上 → 左下）
    ]

    def __init__(self, size: int = 15) -> None:
        super().__init__(size)

    # -------------------- 规则接口实现 --------------------

    def get_legal_moves(self) -> List[Tuple[int, int]]:
        """
        返回当前全部空位作为合法落子点。

        说明：五子棋在空位落子均合法；为提升 AI 搜索效率，AI 层会在这些
        候选点中按「已有棋子邻域」重新排序，规则层保持简单清晰。
        """
        # 五子棋允许在空点落子。
        # 这里先把全部空点列出来，搜索算法随后再从中挑值得试的点。
        moves: List[Tuple[int, int]] = []
        for r in range(self.size):
            for c in range(self.size):
                # r 是行号，c 是列号。外层循环换行，内层从左到右换列。
                # 每找到一个空点，就记下坐标。
                if self.board[r][c] == EMPTY:
                    moves.append((r, c))
        return moves

    def _apply_unchecked(self, move) -> bool:
        """
        push() 用：调用方已保证 move 合法，跳过重复校验但保留终局判定。
        五子棋落子本身就是 O(1) 数组写入，主要省掉的是 copy() 对象构造。
        """
        # 先把走法拆成行和列。
        # 棋局已结束、坐标越界或这里已有棋子，都会返回 False 拒绝这一步。
        row, col = move
        if self.game_over or not self.in_bounds(row, col):
            return False
        if self.board[row][col] != EMPTY:
            return False
        # 落子并记入棋谱，先判这一手是否结束对局，再决定是否轮到对方。
        self.board[row][col] = self.current_player
        self.last_move = (row, col)
        self.move_count += 1
        self._record_move(row, col, self.current_player)
        # 必须先判断刚刚落子的这一方是否获胜。只有对局还在继续，才切换到对方。
        self._check_game_end()
        if not self.game_over:
            self._swap_player()
        return True

    def apply_move(self, move: Tuple[int, int]) -> bool:
        """在指定位置落子，成功返回 True；非法落子返回 False 且不改变状态。"""
        return self._apply_unchecked(move)

    def _check_game_end(self) -> None:
        """检查最后一手是否连成五子；棋盘下满则判平局。"""
        # 找出最近一颗棋的位置和颜色。
        # 后面只用沿这颗棋所在的横线、竖线和两条斜线去数。
        row, col = self.last_move  # type: ignore[misc]
        player = self.board[row][col]

        # 新形成的五连一定经过刚落下的棋子，从这一点检查四个方向即可。
        if self._count_line(row, col, player) >= 5:
            self.game_over = True
            self.winner = player
            # 找到了五连就直接结束判定。
            # 所以即使恰好下满棋盘，最后一步成五也判落子方赢。
            return

        # 棋盘已满：平局
        if self.move_count >= self.size * self.size:
            self.game_over = True
            self.winner = DRAW

    def copy(self) -> "GomokuBoard":
        """深拷贝一份当前棋盘状态，供 AI 搜索在副本上推演。"""
        # 搜索要比较几个不同走法。先建同尺寸空盘，
        # 再复制眼前的局面，供其中一条分支试走。
        new_board = GomokuBoard(self.size)
        self._base_copy_state(new_board)
        return new_board

    # -------------------- 规则辅助计算 --------------------

    def _count_line(self, row: int, col: int, player: int) -> int:
        """
        从 (row, col) 出发，统计四个方向上与 player 连成一线的最长连续棋子数。
        每个方向向正、反两个方向延伸计数后相加，再计入当前棋子本身。
        """
        # 例如“黑 黑 新 黑 黑”，新落的是黑子。
        # 单独算新子是 1，加上右边 2 颗和左边 2 颗，一共 5。
        best = 1  # 当前棋子自己占 1 枚
        # 每个方向都从落点向两头数，把两侧的同色棋子合成一条连续线。
        for dr, dc in self._DIRECTIONS:
            # 换一个方向就重新从 1 开始，横着数过的棋子不能加到竖着的连线上。
            count = 1  # 当前棋子
            # 正方向延伸
            r, c = row + dr, col + dc
            # 以横向为例，dr 是 0，dc 是 1。
            # 每数到一颗同色棋就往右走一格，遇到空位或对方棋就停。
            while self.in_bounds(r, c) and self.board[r][c] == player:
                count += 1
                r += dr
                c += dc
            # 反方向延伸
            # 回到新落点的另一侧往左数。
            # 这次保留刚才的 count，左右两边属于同一条线。
            r, c = row - dr, col - dc
            while self.in_bounds(r, c) and self.board[r][c] == player:
                count += 1
                r -= dr
                c -= dc
            # 比如横向连了 4 颗、竖向连了 2 颗，best 仍是 4。
            # 最后只交回四个方向中的最大值。
            best = max(best, count)
        return best

    def count_pieces(self) -> Tuple[int, int]:
        """统计当前黑、白棋子数量，返回 (黑棋数, 白棋数)。"""
        black = white = 0
        for row in self.board:
            for cell in row:
                if cell == BLACK:
                    black += 1
                elif cell == WHITE:
                    white += 1
        return black, white
