# -*- coding: utf-8 -*-
"""OBF（Othello Board Format）局面序列化与 Edax 代数坐标换算。"""

import re

from core.base_board import BLACK, WHITE

# Edax 输出的主变例首着形如 d3 / F5；A~H 为列、1~8 为行
MOVE_RE = re.compile(r"\b([A-Ha-h])([1-8])\b")


def board_to_obf(board) -> str:
    """项目二维棋盘 → 64 字符行优先 + 轮次标记（X 黑 / O 白 / - 空）。"""
    cells = []
    # 按从上到下、从左到右的顺序读棋盘，每格写成一个字符。
    # X 表示黑子，O 表示白子，短横线表示空格。
    for row in board.board:
        for value in row:
            if value == BLACK:
                cells.append("X")
            elif value == WHITE:
                cells.append("O")
            else:
                cells.append("-")
    # 在逐格编码的棋盘后附上行棋方，供引擎判断轮到哪种颜色走。
    turn = "X" if board.current_player == BLACK else "O"
    return "".join(cells) + " " + turn + ";"


def notation_to_rc(text):
    """把 D3 / f5 之类的记法换成项目 (row, col)，行从 0 开始。"""
    m = MOVE_RE.search(text)
    if m is None:
        return None
    # 例如 D3 表示 D 列、第 3 行。
    # 行和列都从 0 编号，先写行再写列，就得到 (2, 3)。
    return int(m.group(2)) - 1, ord(m.group(1).upper()) - ord("A")
