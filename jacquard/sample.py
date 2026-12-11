"""左右不对称的对照花样，用于校验正反织向是否接反。

花样建立在物理布面坐标上（r=纬号，p=物理经位，0 在最左），
共分三个观感完全不同的区域：

    左花边   p < n//4       竖条 + 下斜对角线，斜向 \\
    中央区   n//4..n*3//4   圆点 + 每 8 列一根竖线
    右花边   p >= n*3//4    竖条 + 上斜对角线，斜向 /

左右花边的斜向相反、中央圆点偏右排布，任何一次水平镜像都会立刻露馅。
样稿前 12 纬正织、之后反织，用于同时校验行内翻向和整视图翻向。
"""

from .store import BACK, FRONT

DEFAULT_NEEDLES = 64
DEFAULT_WEFTS = 24
FLIP_AT = 12


def design_cell(r, p, needles):
    """独立参考实现：物理布面 (r, p) 处的起针状态。"""
    left_end = needles // 4
    right_start = needles * 3 // 4

    if p < left_end:
        # 左花边：稀疏竖条 + 下斜线
        if p % 7 == 0:
            return 1
        return 1 if (p - r) % 9 == 0 else 0

    if p >= right_start:
        # 右花边：密集竖条 + 上斜线，与左侧明显不对称
        if p % 3 == 0:
            return 1
        return 1 if (p + r) % 9 == 0 else 0

    # 中央：每 6 纬一组圆点，圆点中心偏右；每 8 列一根竖线
    if (p - left_end) % 8 == 0:
        return 1
    phase_r = r % 6
    phase_p = (p + 2 * (r // 6)) % 6
    return 1 if phase_r == 2 and phase_p == 3 else 0


def reference_layout(needles, wefts):
    """完整物理参考矩阵，按 [r][p] 排列，不经过存储层。"""
    return [
        [design_cell(r, p, needles) for p in range(needles)]
        for r in range(wefts)
    ]


def _row_bytes(r, direction, needles):
    stride = (needles + 7) // 8
    row = bytearray(stride)
    for p in range(needles):
        up = design_cell(r, p, needles)
        needle = needles - 1 - p if direction == BACK else p
        if up:
            row[needle >> 3] |= 0x80 >> (needle & 7)
    return bytes(row)


def build_sample_stream(needles=DEFAULT_NEEDLES, wefts=DEFAULT_WEFTS,
                        flip_at=FLIP_AT):
    """生成完整的样稿字节流（含中途翻向标记）。"""
    lines = [b"JACQUARD:1", f"N={needles}".encode(), b"D=F"]
    for r in range(wefts):
        if r == flip_at:
            lines.append(b"D=B")
        direction = FRONT if r < flip_at else BACK
        lines.append(_row_bytes(r, direction, needles).hex().encode("ascii"))
    lines.append(b"END")
    return b"\n".join(lines) + b"\n"


def split_stream(data, mode):
    """把完整流按测试需要切碎，模拟各种恶劣的传输边界。

    mode:
        byte    一个字节一个字节
        token   按行切，再把每行从中间劈开
        chunks  固定 7 字节小块
    """
    if mode == "byte":
        return [bytes([b]) for b in data]
    if mode == "chunks":
        return [data[i:i + 7] for i in range(0, len(data), 7)]
    if mode == "token":
        out = []
        for line in data.splitlines(keepends=True):
            mid = len(line) // 2
            out.append(line[:mid])
            out.append(line[mid:])
        return out
    raise ValueError(f"未知切分模式: {mode}")
