# -*- coding: utf-8 -*-
"""
中国象棋规则实现（9 列 × 10 行，红方先手）。

棋子编码：cell = side * 10 + kind，side 复用 BaseBoard 的 BLACK(1)/WHITE(2)，
即 1=红方(先手)、2=黑方(后手)；kind: 1 将帅 / 2 士仕 / 3 象相 /
4 马 / 5 车 / 6 炮 / 7 卒兵。0 表示空位。

走法统一用二元组 (from_idx, to_idx)，idx = row * 9 + col，
与项目其它棋种「move 是二元组整数」的契约完全一致：
AI 层、棋谱、ThinkState、控制器均无需区分棋种。

性能设计（本轮改造）：
    二维列表 board 仍是权威表示（UI / 棋谱 / 评估 / 试探性落子都直接读它）。
    每次合法步生成 / 将军探测时，用 _bitboards() 一次性构建位板，整轮热点
    全部走位运算：
      · 棋子遍历改为扫描 side 位板（16 枚棋子，而非 90 个格子）；
      · _in_check 从「枚举对手全部伪合法步」改为「从将位反向探测」——
        车炮按射线找第一/第二个挡子、马反查 8 个来源位与马腿、兵反查
        前进格与过河横吃格，复杂度从 O(棋子数 × 走法数) 降到 O(射线长度)；
      · _try_move_bb 在试走时同步更新位板，整轮只构建一次；
      · 合法步缓存 key 用位板整数元组，替代嵌套 tuple(board) 构造。
    这样外部直接写 board.board 也天然生效，不存在位板失同步问题。

另提供 push/pop（make/unmake）：搜索推演原地落子 + 回溯，省掉 copy() 与
重复的合法性校验。

已实现：九宫、蹩马腿、塞象眼、炮架、过河兵、将帅照面、将军过滤、
将死 / 困毙终局判定，以及「禁止连续重复走法」（长打须变着的简化口径：
同一方连续 3 次走相同 / 原路返回的着法时，该重复着法被禁止）。
未实现（课程范围）：完整的长将 / 长捉判定、三次重复局面判和、
60 回合自然限着。
"""

from typing import List, Tuple, Optional

from core.base_board import BaseBoard, EMPTY, BLACK, WHITE
from core.bitboard import BitboardGeometry, iter_bits

ROWS, COLS = 10, 9

KING, ADVISOR, ELEPHANT, HORSE, ROOK, CANNON, PAWN = 1, 2, 3, 4, 5, 6, 7
_ALL_KINDS = (KING, ADVISOR, ELEPHANT, HORSE, ROOK, CANNON, PAWN)

# 「禁止连续重复走法」（长打须变着的简化口径）：同一方连续走出相同走法，
# 或把刚走的那枚棋子原路走回，累计达到该次数后该走法被禁止。
# 允许一次来回试探（streak 1→2），第三次重复时要求变着。
REPEAT_LIMIT = 3

_RED_NAMES = {KING: "帅", ADVISOR: "仕", ELEPHANT: "相",
              HORSE: "马", ROOK: "车", CANNON: "炮", PAWN: "兵"}
_BLACK_NAMES = {KING: "将", ADVISOR: "士", ELEPHANT: "象",
                HORSE: "马", ROOK: "车", CANNON: "炮", PAWN: "卒"}

_ORTHO = [(-1, 0), (1, 0), (0, -1), (0, 1)]
_DIAG = [(-1, -1), (-1, 1), (1, -1), (1, 1)]
_HORSE_STEPS = [(1, 2), (2, 1), (-1, 2), (-2, 1),
                (1, -2), (2, -1), (-1, -2), (-2, -1)]
_ELEPHANT_STEPS = [(2, 2), (2, -2), (-2, 2), (-2, -2)]


def encode_sq(row: int, col: int) -> int:
    # 每行 9 个位置，从 0 编号。
    # 例如坐标 (2, 3) 编成 2 × 9 + 3 = 21，一步棋用起点和终点两个编号表示。
    return row * COLS + col


def decode_sq(idx: int) -> Tuple[int, int]:
    # 把编号拆回坐标。例如 21 除以 9，
    # 商为 2、余数为 3，所以回到第 2 号行、第 3 号列。
    return divmod(idx, COLS)


def piece_side(cell: int) -> int:
    """从棋子编码取阵营；空格返回 EMPTY。"""
    # 十位表示阵营，个位表示棋种。以 15 为例，
    # 整除 10 得到第 1 方，取余得到 5 号棋子“车”。
    return cell // 10 if cell else EMPTY


def piece_kind(cell: int) -> int:
    return cell % 10 if cell else EMPTY


def piece_name(cell: int) -> str:
    if not cell:
        return ""
    side, kind = piece_side(cell), piece_kind(cell)
    # 项目用 BLACK 表示先手。切换到象棋时，先手用红方的“帅、仕、相”等名称。
    table = _RED_NAMES if side == BLACK else _BLACK_NAMES
    return table.get(kind, "")


def _piece(side: int, kind: int) -> int:
    return side * 10 + kind


class _Bitboards:
    """一次规则计算内复用的可变位板上下文（__slots__ 避免 dict 开销）。"""

    __slots__ = ("geo", "side", "kind", "occ")

    def __init__(self, geo, side, kind):
        self.geo = geo
        self.side = side          # {BLACK: 位板, WHITE: 位板}
        self.kind = kind          # {兵种: 位板}，不分阵营
        self.occ = side[BLACK] | side[WHITE]

    def cache_key(self, player: int) -> tuple:
        return (player, self.side[BLACK], self.side[WHITE],
                *(self.kind[k] for k in _ALL_KINDS))


class ChessBoard(BaseBoard):
    """中国象棋棋盘与规则状态机。"""

    def __init__(self, size: int = ROWS) -> None:
        super().__init__(ROWS)
        self.rows, self.cols = ROWS, COLS
        # 象棋有 10 行、9 列，这里按实际行列数建立棋盘，再摆放开局棋子。
        self.board = [[EMPTY for _ in range(COLS)] for _ in range(ROWS)]
        self._init_pieces()
        # 同一局面的合法步缓存：将军过滤很贵，搜索中重复局面极多
        self._legal_cache = {}
        # 禁止连续重复走法：每方上一手 + 连续重复计数
        self._last_own_move = {BLACK: None, WHITE: None}
        self._repeat_streak = {BLACK: 0, WHITE: 0}

    def _init_pieces(self) -> None:
        back = [ROOK, HORSE, ELEPHANT, ADVISOR, KING,
                ADVISOR, ELEPHANT, HORSE, ROOK]
        # 两方的车马象士按同一列顺序摆在棋盘两端，将帅都在中间一列。
        for col, kind in enumerate(back):
            self.board[0][col] = _piece(WHITE, kind)
            self.board[9][col] = _piece(BLACK, kind)
        for col in (1, 7):
            self.board[2][col] = _piece(WHITE, CANNON)
            self.board[7][col] = _piece(BLACK, CANNON)
        for col in (0, 2, 4, 6, 8):
            self.board[3][col] = _piece(WHITE, PAWN)
            self.board[6][col] = _piece(BLACK, PAWN)

    # -------------------- 位板构建 --------------------

    def _bitboards(self) -> _Bitboards:
        """从二维列表一次性构建位板；O(90) 整数循环，整轮规则计算复用。"""
        # 同一个位置要能按两个条件找到。
        # 比如红车的位置既记在红方里，也记在所有车里。
        side = {BLACK: 0, WHITE: 0}
        kind = {k: 0 for k in _ALL_KINDS}
        bit = 1
        for row in self.board:
            for cell in row:
                if cell:
                    # 当前格有子，就把这一位标在对应的阵营和兵种里。
                    # 每过一格 bit 都左移一位。
                    side[cell // 10] |= bit
                    kind[cell % 10] |= bit
                bit <<= 1
        return _Bitboards(BitboardGeometry(ROWS, COLS), side, kind)

    # -------------------- 基础接口 --------------------

    def in_bounds(self, row: int, col: int) -> bool:
        return 0 <= row < self.rows and 0 <= col < self.cols

    def piece_side(self, cell: int) -> int:
        return piece_side(cell)

    def count_pieces(self) -> Tuple[int, int]:
        red = dark = 0
        for row in self.board:
            for cell in row:
                if piece_side(cell) == BLACK:
                    red += 1
                elif piece_side(cell) == WHITE:
                    dark += 1
        return red, dark

    def copy(self) -> "ChessBoard":
        new_board = ChessBoard(self.size)
        self._base_copy_state(new_board)
        # 相同的棋子布局可能有不同的往返记录。
        # 搜索副本也要知道某一方是否必须变招。
        new_board._last_own_move = dict(self._last_own_move)
        new_board._repeat_streak = dict(self._repeat_streak)
        return new_board

    # -------------------- 禁止连续重复走法 --------------------

    def in_check(self, side=None) -> bool:
        """当前行棋方（或指定方）是否正被将军，供界面做醒目提示。"""
        if side is None:
            side = self.current_player
        return self._in_check(side)

    def is_repeat_move(self, move, side=None) -> bool:
        """本次走法是否与同一方上一手相同，或互为逆向（原路走回）。"""
        if side is None:
            side = self.current_player
        prev = self._last_own_move.get(side)
        if prev is None:
            return False
        # 例如上次我从 A 走到 B，这次又从 B 原路退到 A，
        # 按本项目的简化规则记为重复一次。
        src, dst = move
        ps, pd = prev
        return (src, dst) == (ps, pd) or (src, dst) == (pd, ps)

    def repeat_status(self, side=None):
        """返回 (当前连续重复次数, 禁止阈值)，供界面提示。"""
        if side is None:
            side = self.current_player
        return self._repeat_streak.get(side, 0), REPEAT_LIMIT

    def repeat_block_reason(self, move, side=None) -> str:
        """该走法若因连续重复被禁，返回提示文案；否则返回空串。"""
        if side is None:
            side = self.current_player
        # 把准备走的这一步也算上。连续次数达到上限，
        # 且走法仍然重复时，要求这一方换一步。
        if (self._repeat_streak.get(side, 0) + 1 >= REPEAT_LIMIT
                and self.is_repeat_move(move, side)):
            return "禁止连续重复走法（长打须变着），请改走其它着法"
        return ""

    def _repeat_blocked(self, move, side) -> bool:
        return bool(self.repeat_block_reason(move, side))

    def _note_move(self, src: int, dst: int, side: int) -> None:
        """落子后累计该方连续重复次数（推演路径也调用，保持规则一致）。"""
        repeat = self.is_repeat_move((src, dst), side)
        # 同一方继续往返就累加次数。换了一条路线，新的连续记录从 1 开始。
        self._repeat_streak[side] = (self._repeat_streak.get(side, 0) + 1
                                     if repeat else 1)
        self._last_own_move[side] = (src, dst)

    def _snapshot(self) -> tuple:
        return super()._snapshot() + (dict(self._last_own_move),
                                      dict(self._repeat_streak))

    def _restore(self, snap: tuple) -> None:
        super()._restore(snap)
        self._last_own_move = snap[7]
        self._repeat_streak = snap[8]

    # -------------------- 走法生成 --------------------

    @staticmethod
    def _in_palace(row: int, col: int, side: int) -> bool:
        # 九宫只有中央三列。红方在棋盘下方三行，
        # 另一方在上方三行，将帅和士都要检查这个范围。
        if not (3 <= col <= 5):
            return False
        return 7 <= row <= 9 if side == BLACK else 0 <= row <= 2

    @staticmethod
    def _own_half(row: int, side: int) -> bool:
        return row >= 5 if side == BLACK else row <= 4

    def _king_square(self, side: int, bb: Optional[_Bitboards] = None):
        """将位定位：位板 bit_length 一次得到，替代原先 90 格全扫描。"""
        if bb is None:
            bb = self._bitboards()
        mask = bb.kind[KING] & bb.side[side]
        if not mask:
            return None
        return divmod(mask.bit_length() - 1, COLS)

    def _facing_kings(self, bb: Optional[_Bitboards] = None) -> bool:
        """将帅同列且中间无子：视为非法局面（白脸将）。"""
        if bb is None:
            bb = self._bitboards()
        # 从“所有将帅的位置”中分别挑出红帅和黑将，得到两个单独的位置。
        red = bb.kind[KING] & bb.side[BLACK]
        dark = bb.kind[KING] & bb.side[WHITE]
        # 与旧实现保持一致：任一方将缺失 / 不同列时均不算照面
        if not red or not dark:
            return False
        ri, di = red.bit_length() - 1, dark.bit_length() - 1
        rr, rc = divmod(ri, COLS)
        dr, dc = divmod(di, COLS)
        # 将帅的列号不同就不会照面。同列时再从红帅开始，沿着黑将的方向往前找。
        if rc != dc:
            return False
        step = 1 if dr > rr else -1
        # 从一方将帅沿同一列寻找第一个棋子，若直接遇到对方将帅，两将就已照面。
        for i in bb.geo.ray(ri, step, 0):
            if (bb.occ >> i) & 1:
                # 碰到的第一颗棋就是对方将，说明中间空无一子。
                # 碰到其他棋子就说明有人挡着。
                return i == di
        return False

    def _slide(self, row: int, col: int, side: int,
               cannon: bool, bb: Optional[_Bitboards] = None) -> List[int]:
        """车 / 炮的直线目标；cannon=True 时吃子必须隔恰好一个炮架。"""
        if bb is None:
            bb = self._bitboards()
        geo, occ, own = bb.geo, bb.occ, bb.side[side]
        idx = row * COLS + col
        result: List[int] = []
        # 车和炮都沿上下左右走，换一个方向就要重新判断有没有棋子挡路。
        for dr, dc in _ORTHO:
            jumped = False
            for i in geo.ray(idx, dr, dc):
                bit = 1 << i
                occupied = bool(occ & bit)
                if cannon:
                    # 炮遇到第一颗棋子后有了炮架，此后只检查下一颗挡路的棋子能否吃掉。
                    if not jumped:
                        # 炮还没碰到炮架时，可以停在沿途任意空位。
                        # 第一颗挡路的棋只充当炮架。
                        if not occupied:
                            result.append(i)
                        else:
                            jumped = True
                    elif occupied:
                        # 已经隔了一颗棋。再遇到一颗棋时，
                        # 若属于对方就能吃，无论哪方都要停止往前找。
                        if not (own & bit):
                            result.append(i)
                        break
                else:
                    # 轮到车的规则。一路上的空位都能停，
                    # 第一颗挡路的棋如果属于对方也能吃。
                    if not occupied:
                        result.append(i)
                    else:
                        if not (own & bit):
                            result.append(i)
                        break
        return result

    def _pseudo_targets(self, row: int, col: int, cell: int,
                        bb: Optional[_Bitboards] = None) -> List[int]:
        """单枚棋子的伪合法目标（不含将军过滤）。"""
        if bb is None:
            bb = self._bitboards()
        occ, own = bb.occ, bb.side[piece_side(cell)]
        side, kind = piece_side(cell), piece_kind(cell)
        targets: List[int] = []

        # 各兵种共用这个检查。目标必须在棋盘里面，
        # 而且不能落在自己已有棋子的格子上。
        def add(r: int, c: int) -> None:
            if 0 <= r < ROWS and 0 <= c < COLS:
                idx = r * COLS + c
                if not (own & (1 << idx)):
                    targets.append(idx)

        # 将帅在九宫里横竖走一格。下面的士也受九宫限制，但只能斜走一格。
        if kind == KING:
            for dr, dc in _ORTHO:
                r, c = row + dr, col + dc
                if self._in_palace(r, c, side):
                    add(r, c)
        elif kind == ADVISOR:
            for dr, dc in _DIAG:
                r, c = row + dr, col + dc
                if self._in_palace(r, c, side):
                    add(r, c)
        elif kind == ELEPHANT:
            for dr, dc in _ELEPHANT_STEPS:
                r, c = row + dr, col + dc
                if not (0 <= r < ROWS and 0 <= c < COLS):
                    continue
                # 象只能在己方半场活动。
                # 目标已经过河就直接跳过，留在本方再检查象眼。
                if not self._own_half(r, side):
                    continue
                # 相走两步斜线，先检查斜线中点的象眼是否被占住。
                er, ec = row + dr // 2, col + dc // 2
                if not (0 <= er < ROWS and 0 <= ec < COLS):
                    continue
                if not (occ & (1 << (er * COLS + ec))):
                    add(r, c)
        elif kind == HORSE:
            for dr, dc in _HORSE_STEPS:
                r, c = row + dr, col + dc
                if not (0 <= r < ROWS and 0 <= c < COLS):
                    continue
                # 找出马起跳时先经过的直邻格，马腿被堵就排除这一落点。
                # 例如马要下移两行、右移一列，先看正下方一格。
                # 那里有子挡着，这个“日”字就跳不过去。
                lr = row + (dr // 2 if abs(dr) == 2 else 0)
                lc = col + (dc // 2 if abs(dc) == 2 else 0)
                if not (0 <= lr < ROWS and 0 <= lc < COLS):
                    continue
                if occ & (1 << (lr * COLS + lc)):
                    continue
                add(r, c)
        elif kind in (ROOK, CANNON):
            targets.extend(self._slide(row, col, side, kind == CANNON, bb))
        elif kind == PAWN:
            # 兵卒始终能尝试向前走。
            # 过河后再增加向左、向右两个选择，仍然不能后退。
            forward = -1 if side == BLACK else 1
            add(row + forward, col)
            crossed = row <= 4 if side == BLACK else row >= 5
            if crossed:
                add(row, col - 1)
                add(row, col + 1)
        return targets

    def _pseudo_moves(self, side: int,
                      bb: Optional[_Bitboards] = None) -> List[Tuple[int, int]]:
        """只遍历该方棋子所在的位，不再逐格扫过整张 10×9 棋盘。"""
        if bb is None:
            bb = self._bitboards()
        result: List[Tuple[int, int]] = []
        # src 是选中的己方棋子所在位置。
        # 逐一找出它按兵种规则能到的 dst，再把它们配成一步棋。
        for src in iter_bits(bb.side[side]):
            r, c = divmod(src, COLS)
            cell = self.board[r][c]
            for dst in self._pseudo_targets(r, c, cell, bb):
                result.append((src, dst))
        return result

    def _in_check(self, side: int, bb: Optional[_Bitboards] = None) -> bool:
        """
        将位反向探测将军 —— 与「枚举对手全部伪合法步」完全等价，但只需
        检查将位周围 4 条射线 + 8 个马来源位 + 3 个兵来源位。

        威胁将位的兵种只有车、炮、马、兵（士 / 象受九宫与河界限制，
        不可能走到对方将位；将帅照面由 _facing_kings 单独处理）。
        """
        if bb is None:
            bb = self._bitboards()
        # 将军检查从自己的将帅出发。先找到将帅，
        # 再反过来看敌方哪些棋能攻击到这个位置。
        king_mask = bb.kind[KING] & bb.side[side]
        if not king_mask:
            return True                # 将已被吃掉
        ki = king_mask.bit_length() - 1
        kr, kc = divmod(ki, COLS)
        opp = self.opponent(side)
        enemy = bb.side[opp]
        rooks = bb.kind[ROOK] & enemy
        cannons = bb.kind[CANNON] & enemy
        horses = bb.kind[HORSE] & enemy
        pawns = bb.kind[PAWN] & enemy
        occ, geo = bb.occ, bb.geo

        # 1) 车：射线上第一个挡子即敌车；炮：第二个挡子是敌炮（第一个当炮架）
        for dr, dc in _ORTHO:
            first = second = -1
            # 每条直线上只需记住最先遇到的两颗棋，
            # 分别用来判断敌车直攻和敌炮隔子攻击。
            for i in geo.ray(ki, dr, dc):
                if (occ >> i) & 1:
                    if first < 0:
                        first = i
                    else:
                        second = i
                        break
            if first < 0:
                continue
            if (rooks >> first) & 1:
                return True
            if second >= 0 and (cannons >> second) & 1:
                return True

        # 2) 马：反查 8 个「能跳到将位」的来源格，并校验马腿是否为空
        for dr, dc in _HORSE_STEPS:
            mr, mc = kr - dr, kc - dc
            if not (0 <= mr < ROWS and 0 <= mc < COLS):
                continue
            # 只有这个起点真的有对方的马，才需要接着检查马腿。
            # 马腿畅通就说明己方正在被将军。
            if not (horses >> (mr * COLS + mc)) & 1:
                continue
            lr = mr + (dr // 2 if abs(dr) == 2 else 0)
            lc = mc + (dc // 2 if abs(dc) == 2 else 0)
            if not (occ >> (lr * COLS + lc)) & 1:
                return True

        # 3) 兵 / 卒：正前方一格，或过河后左右横吃
        fwd = -1 if opp == BLACK else 1
        pr, pc = kr - fwd, kc
        if (0 <= pr < ROWS and 0 <= pc < COLS
                and (pawns >> (pr * COLS + pc)) & 1):
            return True
        # 再看将帅的左右两格。只有过河的敌兵或敌卒才有横向攻击能力。
        for dc in (-1, 1):
            pr, pc = kr, kc + dc
            if not (0 <= pr < ROWS and 0 <= pc < COLS):
                continue
            if not (pawns >> (pr * COLS + pc)) & 1:
                continue
            if not self._own_half(pr, opp):
                return True
        return False

    def _try_move(self, src: int, dst: int):
        """原地试走，返回恢复函数；不修改 history / 回合等状态。"""
        fr, fc = decode_sq(src)
        tr, tc = decode_sq(dst)
        saved = self.board[tr][tc]
        moving = self.board[fr][fc]
        self.board[fr][fc] = EMPTY
        self.board[tr][tc] = moving

        def restore() -> None:
            self.board[fr][fc] = moving
            self.board[tr][tc] = saved

        return restore

    def _try_move_bb(self, src: int, dst: int, bb: _Bitboards):
        """
        试走并同步更新位板，使整轮合法步生成只需构建一次位板。
        restore() 同时还原二维列表与位板。
        """
        fr, fc = decode_sq(src)
        tr, tc = decode_sq(dst)
        # 保存终点原来的棋子。即使这次试走把它吃掉了，稍后也能原样放回。
        saved = self.board[tr][tc]
        moving = self.board[fr][fc]
        self.board[fr][fc] = EMPTY
        self.board[tr][tc] = moving

        # 除了挪动棋盘上的棋子，还要更新查找用的二进制位置。
        # sb 代表起点，tb 代表终点。
        sb, tb = 1 << src, 1 << dst
        ms, mk = moving // 10, moving % 10
        bb.side[ms] = (bb.side[ms] & ~sb) | tb
        bb.kind[mk] = (bb.kind[mk] & ~sb) | tb
        if saved:
            ss, sk = saved // 10, saved % 10
            bb.side[ss] &= ~tb
            bb.kind[sk] &= ~tb
        bb.occ = bb.side[BLACK] | bb.side[WHITE]

        # 先定义好撤销操作，等外面查完将军和照面再调用。
        # 移动的棋和被吃的棋都要还原。
        def restore() -> None:
            self.board[fr][fc] = moving
            self.board[tr][tc] = saved
            bb.side[ms] = (bb.side[ms] & ~tb) | sb
            bb.kind[mk] = (bb.kind[mk] & ~tb) | sb
            if saved:
                bb.side[ss] |= tb
                bb.kind[sk] |= tb
            bb.occ = bb.side[BLACK] | bb.side[WHITE]

        return restore

    def _is_legal_move(self, src: int, dst: int, side: int,
                       bb: Optional[_Bitboards] = None) -> bool:
        if bb is None:
            bb = self._bitboards()
        fr, fc = decode_sq(src)
        # 先确认起点是这一方的棋，再看终点是否符合它的走法。比如车不能斜着走。
        if piece_side(self.board[fr][fc]) != side:
            return False
        if dst not in self._pseudo_targets(fr, fc, self.board[fr][fc], bb):
            return False
        # 临时走出候选步，排除让己方受将或两将照面的走法，随后撤回试走。
        restore = self._try_move_bb(src, dst, bb)
        try:
            # 例如一辆车本来挡在两将中间，横移虽符合车的走法，
            # 但会暴露两将，因此这步仍要排除。
            ok = not self._in_check(side, bb) and not self._facing_kings(bb)
        finally:
            restore()
        return ok

    def _cache_key(self) -> tuple:
        """
        缓存键：命中路径用 C 层面的嵌套 tuple 构造（比重建位板更便宜），
        未命中时才由 get_legal_moves 构建位板做规则计算。
        连续重复状态会影响合法步集合，必须一并进键，避免不同历史误命中。
        """
        # 把谁走、棋子摆在哪里、最近有没有重复走法合起来，
        # 作为查找同一局面的依据。
        side = self.current_player
        return (side, tuple(tuple(row) for row in self.board),
                self._repeat_streak.get(side, 0),
                self._last_own_move.get(side))

    def get_legal_moves(self) -> List[Tuple[int, int]]:
        key = self._cache_key()
        cached = self._legal_cache.get(key)
        # 以前算过这个局面就直接复制走法列表，省去逐步试走、查将军、撤销的过程。
        if cached is not None:
            return list(cached)
        bb = self._bitboards()
        side = self.current_player
        # 按棋子的走法生成候选，再过滤将帅安全和连续重复走法两项限制。
        moves = [(src, dst) for src, dst in self._pseudo_moves(side, bb)
                 if self._is_legal_move(src, dst, side, bb)
                 and not self._repeat_blocked((src, dst), side)]
        # 最多保留一批近期算过的局面，容器超过这里的阈值后清空，再记下本次答案。
        if len(self._legal_cache) > 2048:
            self._legal_cache.clear()
        self._legal_cache[key] = tuple(moves)
        return moves

    def _has_legal_move(self) -> bool:
        """
        终局判定专用：只要找到第一步合法走法就返回，不必算完整列表。
        搜索中绝大多数局面都有合法步，这能把落子后的终局检查降一个量级；
        被「禁止连续重复走法」挡掉的步同样不算数。
        """
        key = self._cache_key()
        cached = self._legal_cache.get(key)
        if cached is not None:
            return bool(cached)
        bb = self._bitboards()
        side = self.current_player
        # 判定是否还有棋可走时，找到第一步合法走法即可结束检查。
        for src, dst in self._pseudo_moves(side, bb):
            if (self._is_legal_move(src, dst, side, bb)
                    and not self._repeat_blocked((src, dst), side)):
                return True
        return False

    # -------------------- 落子与终局 --------------------

    def _apply_core(self, src: int, dst: int) -> None:
        """落子 + 状态更新 + 终局判定（不含合法性校验）。"""
        fr, fc = decode_sq(src)
        tr, tc = decode_sq(dst)
        side = self.current_player
        # 把起点的棋子移到终点，再清空起点。
        # 终点若原来有对方棋子，这一步就完成了吃子。
        self.board[tr][tc] = self.board[fr][fc]
        self.board[fr][fc] = EMPTY
        self.last_move = (src, dst)
        self.move_count += 1
        self._note_move(src, dst, side)
        self._record_move(tr, tc, side)
        # 换到下一方再判终局。
        # 如果下一方已经没有任何合法走法，胜者就是刚走完棋的这一方。
        self._swap_player()
        self._check_game_end()

    def _apply_unchecked(self, move) -> bool:
        """push() 用：调用方保证 move 合法，跳过重复校验但保留终局判定。"""
        if self.game_over:
            return False
        src, dst = move
        if self._repeat_blocked(move, self.current_player):
            return False
        self._apply_core(src, dst)
        return True

    def apply_move(self, move: Tuple[int, int]) -> bool:
        # 正式走棋先检查输入。
        # 例如起点和终点都必须是 0 到 89 的整数编号，然后才检查具体棋规。
        if self.game_over or not isinstance(move, tuple) or len(move) != 2:
            return False
        src, dst = move
        if not isinstance(src, int) or not isinstance(dst, int):
            return False
        if not (0 <= src < ROWS * COLS and 0 <= dst < ROWS * COLS):
            return False
        if self._repeat_blocked(move, self.current_player):
            return False
        if not self._is_legal_move(src, dst, self.current_player):
            return False
        self._apply_core(src, dst)
        return True

    def fast_apply(self, move: Tuple[int, int]) -> bool:
        """
        搜索内部快速落子：调用方已保证 move 合法，跳过将军复检与终局判定。

        AI 推演（MCTS rollout / 进化算法解码）每步只需移动棋子和切换回合，
        重复做完整的将军过滤会把 10 秒预算全耗在规则层。
        """
        # 这是模拟时的快速走法。
        # 它直接移动棋子、更新重复次数并换方，省去常规走法中的终局检查。
        src, dst = move
        fr, fc = decode_sq(src)
        tr, tc = decode_sq(dst)
        side = self.current_player
        self.board[tr][tc] = self.board[fr][fc]
        self.board[fr][fc] = EMPTY
        self.last_move = move
        self.move_count += 1
        self._note_move(src, dst, side)
        self._swap_player()
        return True

    def _check_game_end(self) -> None:
        """对方无合法步（将死或困毙）即终局，胜方为刚落子的一方。"""
        if self._has_legal_move():
            return
        self.game_over = True
        self.winner = self.opponent(self.current_player)

    # -------------------- 供 UI / 评估使用 --------------------

    def move_from_clicks(self, first, second):
        """把两次点击 (row, col) 转成棋盘走法；不合法返回 None。"""
        if first is None or second is None:
            return None
        move = (encode_sq(*first), encode_sq(*second))
        return move if self._is_legal_move(*move, self.current_player) else None

    def last_player(self) -> int:
        """返回刚落子一方的阵营，供棋谱记录（编码棋子不是 1/2）。"""
        if self.last_move is None:
            return EMPTY
        tr, tc = decode_sq(self.last_move[1])
        return piece_side(self.board[tr][tc])

    def piece_name_at(self, row: int, col: int) -> str:
        return piece_name(self.board[row][col]) if self.in_bounds(row, col) else ""

    def piece_values(self, side: int) -> int:
        """简易子力总分，供评估函数使用。"""
        # 把棋子换成便于比较的分值。比如一辆车按 900 算，
        # 两匹马共 800，前者在子力上多 100 分。
        values = {KING: 10000, ROOK: 900, CANNON: 450, HORSE: 400,
                  ELEPHANT: 200, ADVISOR: 200, PAWN: 100}
        total = 0
        for row in self.board:
            for cell in row:
                if piece_side(cell) == side:
                    total += values.get(piece_kind(cell), 0)
        return total
