# -*- coding: utf-8 -*-
"""
围棋（Go）规则实现 —— 课程作业基础版本。

已实现规则：
1. 黑棋先行，在交叉点空位落子；
2. 气的计算：与棋子上下左右相连的空位称为「气」；
3. 提子：落子后相邻对方连通块若没有气，则被全部提走；
4. 自杀禁着：落子后己方连通块没有气、且没有提走对方棋子时，禁止落子；
5. 简单打劫：禁止一手棋立即把上一手刚被提走的单颗子重新提回；
6. 终局由玩家在界面点击「结束对局」触发，按「棋子 + 包围区域」简化数子判定胜负。

性能设计（本轮改造）：
    原先每个候选点都要用 set / BFS 试探性落子、收集连通块与气，19 路棋盘
    下代价很高（实测 9 路中盘合法步生成 0.17ms，19 路更贵）。现在改为位板
    连通块：整数「或 / 与」扩张求整块，再与空位板相交求气；一次合法步生成
    只构建一次位板，逐候选点复用。二维列表仍是权威表示，试探不再写棋盘。

    另提供 push/pop：搜索推演原地落子 + 回溯，额外保存提子数与打劫禁着点。

本版本未实现（README 中已注明的课程范围限制）：
    全局劫争循环判定、贴目、双活 / 公活的精确处理、专业数子法。
"""

from typing import List, Tuple, Set, Optional

from core.base_board import BaseBoard, EMPTY, BLACK, WHITE, DRAW
from core.bitboard import iter_bits, bit_count


class GoBoard(BaseBoard):
    """围棋棋盘与基础规则状态机。"""

    def __init__(self, size: int = 9) -> None:
        super().__init__(size)
        # 提子计数：black_captured 为黑方提掉的白子总数；white_captured 反之
        self.black_captured = 0
        self.white_captured = 0
        # 打劫禁着点：上一手刚被提走的单颗子位置，下一手禁止落子于此；None 表示无禁着点
        self.ko_point: Optional[Tuple[int, int]] = None

    # -------------------- 位板上下文 --------------------

    def _go_ctx(self):
        """(geometry, {取值: 位板}, occupied, empty)：一次构建，整轮复用。"""
        geo, masks = self._bitboards()
        # 先把黑子和白子的位置合在一起，得到所有已占位置。
        # 全盘去掉这些位置，剩下的就是空点。
        occupied = masks[BLACK] | masks[WHITE]
        return geo, masks, occupied, geo.full ^ occupied

    # -------------------- 规则接口实现 --------------------

    def get_legal_moves(self) -> List[Tuple[int, int]]:
        """返回当前玩家全部合法空位（排除自杀点与打劫禁着点）。"""
        geo, masks, occupied, empty = self._go_ctx()
        player = self.current_player
        # 如果有一个暂时不能回提的位置，就把它单独标成 1。
        # 没有劫点时，ko_bit 为 0。
        ko_bit = (1 << (self.ko_point[0] * self.size + self.ko_point[1])) \
            if self.ko_point is not None else 0
        moves: List[Tuple[int, int]] = []
        # 只遍历空位所在的位，不再逐格判断是否为空格
        # 排除禁止立即回提的劫点，再逐个试算余下空位能否落子。
        for idx in iter_bits(empty & ~ko_bit):
            row, col = divmod(idx, self.size)
            # 试算会返回两件事，“能不能下”和“会提掉哪些子”。
            # 此处只取第一个结果 [0] 来筛走法。
            if self._placement_is_legal(row, col, player,
                                        (geo, masks, occupied, empty))[0]:
                moves.append((row, col))
        return moves

    def _placement_is_legal(self, row: int, col: int, player: int,
                            ctx=None) -> Tuple[bool, List[Tuple[int, int]]]:
        """
        位板版试探：返回 (是否合法, 落子后将被提走的对方棋子坐标列表)。

        不修改棋盘，也就不会破坏二维列表与位板的一致性。逻辑顺序：
            1. 逻辑上落子 → 得到 occupied / empty；
            2. 四个相邻方向上的对方连通块，无气者整块计入 captured；
            3. 提子后重新求己方所在块的气，有气或提了子才合法（自杀禁着）。
        """
        # 扫全盘时多个候选共用一份棋子分布。
        # 单独问某一步能否落子时，才需要在这里重新算。
        if ctx is None:
            ctx = self._go_ctx()
        geo, masks, occupied, empty = ctx
        idx = row * self.size + col
        place = 1 << idx
        opponent = self.opponent(player)
        opp_mask = masks[opponent]
        # 先假设这格已经有了我的棋。
        # 把它加入己方棋子和已占位置，同时从空点里去掉。
        my_mask = masks[player] | place
        occ_after = occupied | place
        empty_after = empty & ~place

        # captured 记需要提掉的对方棋子，seen 记已经检查过的棋子。
        # 两份记录一开始都是空的。
        captured = 0
        seen = 0
        # 只检查紧邻落点的敌方棋块；落子后失去最后一口气的整块棋都要提走。
        for ni in iter_bits(geo.neighbor_mask[idx] & opp_mask):
            # 一块对方棋可能有两颗子都挨着这个落点。
            # 第一颗检查过整块后，遇到第二颗就直接跳过。
            if (seen >> ni) & 1:
                continue
            group, libs = geo.group(opp_mask, ni)
            seen |= group
            # 气是棋块上下左右紧挨着的空点。
            # 若我刚好占了它的最后一口气，这块棋就要整块移走。
            if not (libs & empty_after):
                captured |= group

        # 先扣除被提走的敌子，再检查己方新棋块有没有气，避免把提子误判为自杀。
        occ_final = occ_after & ~captured
        empty_final = geo.full ^ occ_final
        _, my_libs = geo.group(my_mask, idx)
        # 例如刚才四周都被围住，但这一手能提掉邻近的白子。
        # 空出来的位置就让新下的黑子有了气。
        legal = bool(my_libs & empty_final) or bool(captured)
        return legal, geo.cells_of(captured) if captured else []

    def _apply_core(self, row: int, col: int, captured) -> None:
        """落子 + 提子 + 打劫 / 计数更新（不含合法性校验）。"""
        player = self.current_player
        self.board[row][col] = player
        # 这里才把刚才算出的提子落实到棋盘。
        # 把被提的点逐个改成空位，再给落子方累计提子数。
        for cr, cc in captured:
            self.board[cr][cc] = EMPTY
        if player == BLACK:
            self.black_captured += len(captured)
        else:
            self.white_captured += len(captured)

        # 这里用简化的劫规则：若刚好提掉一子，就把该位置设为下一手的禁入点。
        if len(captured) == 1:
            self.ko_point = captured[0]
        else:
            self.ko_point = None

        self.last_move = (row, col)
        self.move_count += 1
        self._record_move(row, col, player)
        self._swap_player()

    def _apply_unchecked(self, move) -> bool:
        """push() 用：调用方保证 move 合法；提子计算仍须按规则执行。"""
        row, col = move
        if self.game_over or not self.in_bounds(row, col):
            return False
        if self.board[row][col] != EMPTY:
            return False
        # 例如上一步黑方刚提掉一颗白子，白方马上点同一格就会在这里被拒绝。
        if self.ko_point is not None and (row, col) == self.ko_point:
            return False
        # 此时既需要判断能不能下，也需要知道提哪些子。
        # 通过检查后，下面会把提子名单交给落子函数。
        legal, captured = self._placement_is_legal(row, col, self.current_player)
        if not legal:
            return False
        self._apply_core(row, col, captured)
        return True

    def apply_move(self, move: Tuple[int, int]) -> bool:
        """落子、提子并更新打劫禁着点；非法落子返回 False 且状态不变。"""
        return self._apply_unchecked(move)

    def _check_game_end(self) -> None:
        """围棋不自动判定终局；终局由 end_game_manually() 手动触发。"""
        return

    def end_game_manually(self) -> None:
        """
        玩家主动结束对局：执行简化数子并写入 winner。

        简化口径：区域只被一种颜色包围则计入该方；同时接触黑白两色的空位
        视为中立区域，不计分；本版本不计算贴目。
        """
        black_score, white_score = self.score_territory()
        self.game_over = True
        if black_score > white_score:
            self.winner = BLACK
        elif white_score > black_score:
            self.winner = WHITE
        else:
            self.winner = DRAW

    def copy(self) -> "GoBoard":
        """深拷贝当前棋盘状态（含提子数与打劫禁着点），供 AI 搜索推演。"""
        new_board = GoBoard(self.size)
        self._base_copy_state(new_board)
        # 复制局面时也要带上双方已提子数和劫点。
        # 否则搜索可能把眼下禁止回提的点算成合法走法。
        new_board.black_captured = self.black_captured
        new_board.white_captured = self.white_captured
        new_board.ko_point = self.ko_point
        return new_board

    # -------------------- push/pop 额外状态 --------------------

    def _snapshot(self) -> tuple:
        return super()._snapshot() + (self.black_captured,
                                      self.white_captured, self.ko_point)

    def _restore(self, snap: tuple) -> None:
        # 撤销试走时，先恢复棋盘和行棋方，再把这一步改变的提子数和劫点也退回去。
        super()._restore(snap)
        self.black_captured = snap[7]
        self.white_captured = snap[8]
        self.ko_point = snap[9]

    # -------------------- 规则辅助计算 --------------------

    def _collect_group(self, row: int, col: int) -> Tuple[Set[Tuple[int, int]], Set[Tuple[int, int]]]:
        """
        从 (row, col) 出发求同色连通块及其气；位板版，供外部 / 测试调用。

        返回 (连通块坐标集合, 气的坐标集合)，与旧 set-BFS 实现语义一致。
        """
        color = self.board[row][col]
        if color == EMPTY:
            return set(), set()
        geo, masks, occupied, empty = self._go_ctx()
        idx = row * self.size + col
        group, libs = geo.group(masks[color], idx)
        return set(geo.cells_of(group)), set(geo.cells_of(libs & empty))

    def score_territory(self) -> Tuple[float, float]:
        """
        简化数子：返回 (黑方得分, 白方得分)。

        得分 = 己方棋子数 + 己方单独包围的空位区域；
        同时接触黑白两色的空位为中立区域，不计入任何一方。
        """
        black_stones, white_stones = self.count_pieces()
        visited: Set[Tuple[int, int]] = set()
        black_area = white_area = 0

        for r in range(self.size):
            for c in range(self.size):
                if self.board[r][c] != EMPTY or (r, c) in visited:
                    continue
                # BFS 遍历一片连通空位区域
                region: List[Tuple[int, int]] = []
                boundary: Set[int] = set()
                queue: List[Tuple[int, int]] = [(r, c)]
                visited.add((r, c))
                # 先拿出一个待检查的空点，
                # 再把它旁边尚未检查的空点加入列表，直到走遍这一整片空地。
                while queue:
                    cr, cc = queue.pop()
                    region.append((cr, cc))
                    for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                        nr, nc = cr + dr, cc + dc
                        if not self.in_bounds(nr, nc):
                            continue
                        if self.board[nr][nc] == EMPTY and (nr, nc) not in visited:
                            visited.add((nr, nc))
                            queue.append((nr, nc))
                        elif self.board[nr][nc] != EMPTY:
                            # 集合只记颜色，每种颜色只记一次。
                            # 遇到十颗黑子和两颗白子，也只记黑、白。
                            boundary.add(self.board[nr][nc])

                # 区域只接触一种颜色时，整片区域计入该方
                if boundary == {BLACK}:
                    black_area += len(region)
                elif boundary == {WHITE}:
                    white_area += len(region)

        # 两种颜色都挨着的空地不给任何一方。
        # 各方得分是盘上自己的棋子数加上独占的空点数。
        return black_stones + black_area, white_stones + white_area

    def count_pieces(self) -> Tuple[int, int]:
        """统计黑、白棋子数量，返回 (黑棋数, 白棋数)。"""
        _, masks = self._bitboards()
        return bit_count(masks[BLACK]), bit_count(masks[WHITE])
