"""提花花纹的紧凑位图存储与正反织向映射。

存储约定（大端位序）：
    针位 j 的状态位于第 j // 8 字节的第 (7 - j % 8) 位，1 = 起针。
每纬另用 1 字节记录其固有织向：0 = 正织，1 = 反织。
"""

FRONT = 0
BACK = 1

_DIRECTION_CODE = {b"F": FRONT, b"B": BACK}
_DIRECTION_NAME = {FRONT: "front", BACK: "back"}

_REV_BITS = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


class PatternStore:
    def __init__(self, needles):
        if not isinstance(needles, int) or needles <= 0:
            raise ValueError("needles 必须为正整数")
        self.needles = needles
        self.stride = (needles + 7) // 8
        self._packed = bytearray()
        self._dirs = bytearray()

    @property
    def wefts(self):
        return len(self._dirs)

    def clone(self):
        """深拷贝一份只读快照：领取件按领取时刻的纹路冻结回查。"""
        other = PatternStore(self.needles)
        other._packed = bytearray(self._packed)
        other._dirs = bytearray(self._dirs)
        return other

    def direction(self, r):
        return self._dirs[r]

    def append(self, row, direction):
        if len(row) != self.stride:
            raise ValueError(
                f"行长度应为 {self.stride} 字节，实际 {len(row)} 字节"
            )
        if direction not in (FRONT, BACK):
            raise ValueError("direction 必须为 FRONT 或 BACK")
        if self.needles % 8:
            unused = row[-1] & ((1 << (8 - self.needles % 8)) - 1)
            if unused:
                raise ValueError("行尾填充位必须为 0")
        self._packed.extend(row)
        self._dirs.append(direction)

    def row_bytes(self, r):
        start = r * self.stride
        return bytes(self._packed[start:start + self.stride])

    def needle_bit(self, r, needle):
        """原始针位 needle 在第 r 纬的起针状态。"""
        if not (0 <= needle < self.needles):
            raise IndexError("针位越界")
        row = self._packed[r * self.stride:(r + 1) * self.stride]
        return 1 if (row[needle >> 3] & (0x80 >> (needle & 7))) else 0

    def physical_warp(self, needle, direction):
        """某针位在给定织向下落到布面的物理经位。"""
        return self.needles - 1 - needle if direction == BACK else needle

    def display_index(self, needle, r, view):
        """针位 -> 当前预览视图下的显示列（0 在最左）。"""
        p = self.physical_warp(needle, self._dirs[r])
        return self.needles - 1 - p if view == BACK else p

    def reverse_needle(self, display_col, r, view):
        """反查核心：显示列 -> 该纬对应的原始针位。"""
        n = self.needles
        if not (0 <= display_col < n):
            raise IndexError("显示列越界")
        physical = n - 1 - display_col if view == BACK else display_col
        d = self._dirs[r]
        return n - 1 - physical if d == BACK else physical

    def lookup(self, r, display_col, view):
        if not (0 <= r < self.wefts):
            raise IndexError("纬号越界")
        needle = self.reverse_needle(display_col, r, view)
        d = self._dirs[r]
        physical = self.physical_warp(needle, d)
        return {
            "weft": r,
            "view": _DIRECTION_NAME[view],
            "display_col": display_col,
            "physical_warp": physical,
            "direction": _DIRECTION_NAME[d],
            "needle": needle,
            "needle_1based": needle + 1,
            "up": self.needle_bit(r, needle),
        }

    def packed_bitmap(self, view):
        """按当前视图铺出整块位图，列顺序即显示列顺序。"""
        n = self.needles
        stride = self.stride
        pad = stride * 8 - n
        out = bytearray(self.wefts * stride)
        packed = self._packed
        dirs = self._dirs
        for r in range(self.wefts):
            start = r * stride
            row = packed[start:start + stride]
            if dirs[r] == view:
                out[start:start + stride] = row
                continue
            tmp = bytearray(stride)
            for k in range(stride):
                tmp[k] = _REV_BITS[row[stride - 1 - k]]
            if pad:
                value = int.from_bytes(tmp, "big") << pad
                out[start:start + stride] = value.to_bytes(stride, "big")
            else:
                out[start:start + stride] = tmp
        return bytes(out)
