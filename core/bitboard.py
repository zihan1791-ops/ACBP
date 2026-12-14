# -*- coding: utf-8 -*-
"""
位板（bitboard）工具层 —— 把棋盘格子映射到一个大整数的各个二进制位。

设计取舍（重要）：
    本项目 UI、棋谱、评估函数、历史遗留测试都直接读写二维列表 `board.board`，
    且存在「试探性落子 → 读 → 立刻还原」的写法（ai/candidates.py、ai/mcts.py）。
    若把位板做成需要双向同步的持久状态，这些直接写入会让位板悄悄失同步，
    进而产生难以复现的非法着法。

    因此这里把**二维列表继续作为权威表示**，位板作为规则计算时的加速结构：
    每次代价较高的一次规则计算（合法步生成 / 将军探测 / 气计算）开始时，
    用 `_bitboards()` 从二维列表一次性构建，然后整轮热点全部走位运算 / 位扫描。
    构建成本 O(格子数) 的整数循环，远低于原先的二维列表 + 对象分配开销，
    同时外部任何直接修改都天然生效，不需要 refresh()。

对外提供：
    BitboardGeometry  —— 尺寸相关的预计算表（射线、四邻、方向移位、边界掩码）
    iter_bits / bit_count / cells_of —— 位集合工具
    build_bitboards   —— 从二维列表构建 (occ, mine, opp) 或按取值分组的位板
"""

from typing import Dict, Iterator, List, Tuple

# 八个方向（dr, dc），与 core.base_board.ALL_DIRECTIONS 保持一致
DIRECTIONS_8: Tuple[Tuple[int, int], ...] = (
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1), (0, 1),
    (1, -1), (1, 0), (1, 1),
)
DIRECTIONS_4: Tuple[Tuple[int, int], ...] = (
    (-1, 0), (1, 0), (0, -1), (0, 1),
)


# 位板就是用一串 0 和 1 表示一组格子，每格占一位。
# 从最右边的第 0 位开始数，0101 代表第 0 格和第 2 格被选中。
def iter_bits(mask: int) -> Iterator[int]:
    """按低位到高位逐个产出置位的位索引；比反复扫二维列表快。"""
    # 取出最右边的一个置位，得到一个格子编号，再清掉它去找下一个格子。
    while mask:
        # 例如 mask 是二进制 1100，这个写法只留下最右边的 1，得到 0100。
        low = mask & -mask
        # 0100 有效长度是 3，减 1 得到格子编号 2。
        # yield 先把编号交出去，下次从这里接着走。
        yield low.bit_length() - 1
        # 异或会把刚取出的那一位清零。
        # 1100 变成 1000，下一轮就轮到编号 3 的格子。
        mask ^= low


def bit_count(mask: int) -> int:
    """Python 3.8/3.10 兼容的 popcount。"""
    # 一个 1 代表一个选中的格子。
    # 比如 1011 有三个 1，用它表示黑子位置就说明有三颗黑子。
    return mask.bit_count() if hasattr(mask, "bit_count") else bin(mask).count("1")


class BitboardGeometry:
    """
    某个 (rows, cols) 棋盘的尺寸相关预计算表。

    采用「行优先」位编号：idx = row * cols + col。
    Python 整数没有位数上限，19 路围棋 (361 位) 与 10×9 象棋 (90 位) 都适用。
    """

    _CACHE: Dict[Tuple[int, int], "BitboardGeometry"] = {}

    def __new__(cls, rows: int, cols: int) -> "BitboardGeometry":
        # 同样尺寸的棋盘共用一套邻格与射线表，搜索复制局面时也能复用。
        key = (rows, cols)
        obj = cls._CACHE.get(key)
        # 如果第一次遇到这种尺寸，就算出每个格子的邻居。
        # 以后再遇到同尺寸，直接用之前算好的表。
        if obj is None:
            obj = super().__new__(cls)
            obj._init(key)
            cls._CACHE[key] = obj
        return obj

    def _init(self, key: Tuple[int, int]) -> None:
        rows, cols = key
        self.rows, self.cols = rows, cols
        self.cell_count = rows * cols
        # 例如 4×4 棋盘有 16 个位置。
        # 把 1 左移 16 位再减 1，就得到连续的 16 个 1，覆盖全盘。
        self.full = (1 << self.cell_count) - 1

        left = 0
        right = 0
        # 以每行 8 格为例，最左列编号为 0、8、16…，
        # 最右列是 7、15、23…。这里逐行标出两边。
        for r in range(rows):
            left |= 1 << (r * cols)
            right |= 1 << (r * cols + cols - 1)
        self.left_col = left
        self.right_col = right
        # 从全盘的 1 中去掉边列，得到“可以往左移”和“可以往右移”的起点集合。
        self.not_left_col = self.full ^ left
        self.not_right_col = self.full ^ right

        # 四邻扩张表：neighbor_mask[idx] 是 idx 的上下左右邻居位集合
        neighbors: List[int] = []
        rays: Dict[Tuple[int, int, int], Tuple[int, ...]] = {}
        # 这段在给每格计算邻居和直线方向。
        # 高亮反复回到这里，表示程序正在换下一个格子做准备。
        for idx in range(self.cell_count):
            # 比如一行 8 格，编号 19 除以 8 得商 2、余 3，对应坐标 (2, 3)。
            r, c = divmod(idx, cols)
            n = 0
            # 逐一试上、下、左、右四个方向。
            # 行号加 dr，列号加 dc，得到相邻位置。
            for dr, dc in DIRECTIONS_4:
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < cols:
                    # 1 左移到邻居的编号上，再用按位或把这个位置加入 n。
                    # 已经记下的邻居仍会保留。
                    n |= 1 << (nr * cols + nc)
            neighbors.append(n)
            # 从当前格沿八个方向走到边界，把途经格子按距离存下，供直线查找使用。
            for dr, dc in DIRECTIONS_8:
                seq: List[int] = []
                nr, nc = r + dr, c + dc
                # 每次沿同一方向前进一格。
                # 比如向右就只增加列号，一直走到棋盘外。
                while 0 <= nr < rows and 0 <= nc < cols:
                    seq.append(nr * cols + nc)
                    nr += dr
                    nc += dc
                # 下次问“从这个点往这个方向能经过哪些格”，
                # 用起点和方向就能直接查到这串编号。
                rays[(idx, dr, dc)] = tuple(seq)
        self.neighbor_mask = tuple(neighbors)
        self.rays = rays

    # -------------------- 基础换算 --------------------

    def bit(self, row: int, col: int) -> int:
        # 行号乘每行格数，再加列号得到编号。
        # 把唯一的 1 移到这个编号处，就只选中了该格。
        return 1 << (row * self.cols + col)

    def index(self, row: int, col: int) -> int:
        return row * self.cols + col

    def cell(self, idx: int) -> Tuple[int, int]:
        return divmod(idx, self.cols)

    def cells_of(self, mask: int) -> List[Tuple[int, int]]:
        """位集合 → (row, col) 列表，用于把位运算结果交回二维列表契约。"""
        cols = self.cols
        # iter_bits 逐个给出被选中的编号，
        # divmod 再把编号拆成行、列，让搜索程序能直接使用。
        return [divmod(i, cols) for i in iter_bits(mask)]

    def ray(self, idx: int, dr: int, dc: int) -> Tuple[int, ...]:
        """从 idx 出发沿 (dr, dc) 的射线位索引，按距离由近到远排列。"""
        return self.rays.get((idx, dr, dc), ())

    # -------------------- 方向移位（带防串列保护） --------------------

    def shift(self, mask: int, dr: int, dc: int) -> int:
        """
        把整个位集合沿 (dr, dc) 平移一格；左/右移位会先屏蔽边界列，
        避免第 0 列与最后一列互相「绕回」到相邻行。
        """
        # 水平移动前屏蔽边列，防止一行末端的棋子移位后绕到相邻行。
        if dc < 0:
            # 例如每行 8 格，编号 8 在第二行最左侧。
            # 先把它排除，才不会左移到上一行的 7 号格。
            mask = (mask & self.not_left_col) >> (-dc)
        elif dc > 0:
            mask = (mask & self.not_right_col) << dc
        # 上下移动一行要跨过整行的格数。
        # 在 8 列棋盘上，往下走一格就把编号增加 8。
        if dr > 0:
            mask = (mask << (dr * self.cols)) & self.full
        elif dr < 0:
            mask = mask >> (-dr * self.cols)
        # 最后和 full 做按位与，只保留棋盘范围内的位置。
        # 移出棋盘的部分会被丢弃。
        return mask & self.full

    def expand4(self, mask: int) -> int:
        """
        位集合的上下左右四邻并集 —— 纯整数位移，零 Python 循环。

        左右移位前先屏蔽第 0 列 / 最后一列，防止「绕回」到相邻行；
        上下用整行位移，越界部分由 & full 自然截断。
        """
        cols = self.cols
        # 把同一组格子分别向上、下、左、右移一格，
        # 再把四份结果合起来，就得到了所有相邻位置。
        return (((mask >> cols) | (mask << cols)
                 | ((mask & self.not_left_col) >> 1)
                 | ((mask & self.not_right_col) << 1)) & self.full)

    def group(self, color_mask: int, start: int) -> Tuple[int, int]:
        """
        位板连通块：返回 (连通块位集合, 该块的四邻位集合)。

        用整数 flood fill 反复扩张直到收敛，替代 set/BFS 与逐位查表；
        气位集合由调用方与 empty 位板相交得到。
        """
        # 先只选中起点这颗棋。每次循环都找紧挨着它们的同色棋，把新找到的并进来。
        group = 1 << start
        # 从起点沿上下左右扩张，每轮只留下同色棋子，直到收齐整块棋。
        while True:
            grown = (group | self.expand4(group)) & color_mask
            # 如果新旧两组完全一样，
            # 说明再也找不到相连的同色棋了，这一块就数完了。
            if grown == group:
                break
            group = grown
        # 第一个结果是整块棋，第二个结果是相邻位置。
        # 还要挑出空位，才是这块棋的气。
        return group, self.expand4(group)

    def group_liberties(self, color_mask: int, start: int,
                        empty_mask: int) -> Tuple[int, int]:
        """带空位掩码的连通块：返回 (连通块, 气)。"""
        group, libs = self.group(color_mask, start)
        return group, libs & empty_mask


def build_masks(board_rows, rows: int, cols: int,
                values=(0, 1, 2)) -> Tuple["BitboardGeometry", Dict[int, int]]:
    """
    从二维列表构建「取值 → 位板」映射，一次性 O(格子数) 的整数循环。

    rows/cols 单独传参，因为中国象棋是 10×9 的非方形棋盘。
    返回 (geometry, {取值: 位板})；occupied 由调用方用
    `masks[BLACK] | masks[WHITE]` 得到，empty 用 `geo.full ^ occupied`。
    """
    geo = BitboardGeometry(rows, cols)
    # 例如空格、黑子、白子各用一个整数存放。
    # 初始全是 0，表示还没把任何格子记进去。
    masks = {v: 0 for v in values}
    bit = 1
    # 按棋盘行序给每格分配一位，把相同取值的格子收进同一个整数掩码。
    for row in board_rows:
        for cell in row:
            target = masks.get(cell)
            if target is not None:
                # 当前格是黑子就把这一位添到黑子的集合里，
                # 是空格就添到空格集合里。
                masks[cell] = target | bit
            # bit 起初为 1，每看完一格就往左移一位，
            # 依次是二进制 1、10、100、1000。
            bit <<= 1
    return geo, masks
