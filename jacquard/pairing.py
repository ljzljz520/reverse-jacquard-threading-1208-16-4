"""成对门帘的配幅模块。

两卷织样的实时花纹指令各自喂入增量解析器，按吊挂方向把边线归一到
布面物理坐标后互查镜像：左幅的右拼边（物理经位 n-1 起向内）必须等于
右幅的左拼边（物理经位 0 起向内），中间拼缝纹路才连得上。

流式对幅器 PairingSession 与整卷对照器 compare_stores 共用同一套
逐纬镜像判定，混流续送、掐断翻向标记或纬号后的结果，与两卷分别整卷
读完再算的结果毫无二致。对幅状态只是一个比较指针：已配对的历史纬
不再回访，迟到流补进来的未配对部分才获得新配幅资格。
"""

from .store import BACK, FRONT, PatternStore
from .stream import StreamError, StreamParser

LEFT = "left"
RIGHT = "right"

_DIR_NAME = {FRONT: "front", BACK: "back"}

_REV_BITS = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


class PairingError(ValueError):
    pass


def _reverse_row(row):
    """整行大端位图水平镜像（针位 j <-> n-1-j），行宽按整字节计。"""
    rev = _REV_BITS
    return bytes(rev[b] for b in reversed(row))


def _normalize(row, direction, needles):
    """把一纬从原始针位坐标归一到布面物理经位坐标（0 在最左）。

    反织纬的针位顺序与物理经位相反，整行镜像后两种坐标的位序一致，
    因此归一化后的行可直接按字节比较。针数不足整字节时，镜像后的
    有效位要移回高位对齐，尾位保持补 0。
    """
    if direction == FRONT:
        return row
    rev = _reverse_row(row)
    pad = len(row) * 8 - needles
    if pad:
        rev = (int.from_bytes(rev, "big") << pad).to_bytes(len(row), "big")
    return rev


def _locate_mismatch(needles, r, left_row, right_row, left_dir, right_dir):
    """在物理经位坐标上找首个不同位，并反查两侧原始针位。

    left_row/right_row 必须已归一到物理坐标（见 _normalize）。
    """
    xor = int.from_bytes(left_row, "big") ^ int.from_bytes(right_row, "big")
    j = len(left_row) * 8 - xor.bit_length()  # 最高不同位 = 最左物理经位
    left_needle = j if left_dir == FRONT else needles - 1 - j
    right_needle = j if right_dir == FRONT else needles - 1 - j
    return {
        "weft": r,
        "physical_warp": j,
        "left_needle": left_needle,
        "right_needle": right_needle,
        "left_direction": _DIR_NAME[left_dir],
        "right_direction": _DIR_NAME[right_dir],
        "left_up": (left_row[j >> 3] >> (7 - (j & 7))) & 1,
        "right_up": (right_row[j >> 3] >> (7 - (j & 7))) & 1,
    }


class PairingSession:
    """两卷指令混流续送的流式对幅器。

    feed_chunk() 把任意切分的字节块投给指定一侧；两侧解析器各自增量
    解出纬行后，比较指针逐纬推进并立即做拼边镜像判定。首处错缝格的
    坐标以布面物理量报告：纬号、物理经位、两侧原始针位与起针状态。
    """

    def __init__(self, max_pending=None):
        self._stores = {}
        self._parsers = {}
        self._needles = {}
        self._next_weft = 0          # 比较指针：下一待配对纬号
        self._mismatch = None        # 首处错缝格（物理坐标）
        self._ended = set()
        kwargs = {"max_pending": max_pending} if max_pending else {}
        for side in (LEFT, RIGHT):
            self._stores[side] = None
            self._parsers[side] = StreamParser(
                on_needles=self._make_on_needles(side),
                on_weft=self._make_on_weft(side),
                on_end=lambda side=side: self._ended.add(side),
                **kwargs,
            )

    # ---- 解析回调 -------------------------------------------------

    def _make_on_needles(self, side):
        def on_needles(n):
            other_side = RIGHT if side == LEFT else LEFT
            other = self._needles.get(other_side)
            if other is not None and other != n:
                raise PairingError(
                    f"两卷针数不一致：{side} 侧 {n} 针，"
                    f"{other_side} 侧 {other} 针"
                )
            self._needles[side] = n
            self._stores[side] = PatternStore(n)
        return on_needles

    def _make_on_weft(self, side):
        def on_weft(direction, row):
            self._ingest(side, direction, row)
        return on_weft

    def _ingest(self, side, direction, row):
        self._stores[side].append(row, direction)
        self._drain()

    # ---- 对外接口 -------------------------------------------------

    def feed_chunk(self, side, data):
        """向指定一侧续送一段原始指令字节（可任意切分、可两侧交错）。"""
        if side not in (LEFT, RIGHT):
            raise PairingError(f"未知侧别: {side!r}")
        try:
            self._parsers[side].feed(data)
        except StreamError as exc:
            raise PairingError(f"{side} 侧流解析失败: {exc}") from exc

    def feed_weft(self, side, direction, row):
        """直接注入一纬（供迟到补边/重送按序补入，无需走字节流）。"""
        if side not in (LEFT, RIGHT):
            raise PairingError(f"未知侧别: {side!r}")
        if self._stores[side] is None:
            raise PairingError(f"{side} 侧尚未收到针数声明")
        if direction not in (FRONT, BACK):
            raise PairingError("direction 必须为 FRONT 或 BACK")
        self._ingest(side, direction, bytes(row))

    def seal(self, side):
        """宣告一侧齐边：迟到流补足余纬后不再等 END 标记。"""
        if side not in (LEFT, RIGHT):
            raise PairingError(f"未知侧别: {side!r}")
        self._ended.add(side)

    # ---- 配对核心 -------------------------------------------------

    def _drain(self):
        """比较指针推进：只判未配对部分，已配对历史纬不回访。"""
        if self._mismatch is not None:
            return
        left = self._stores[LEFT]
        right = self._stores[RIGHT]
        if left is None or right is None:
            return
        r = self._next_weft
        needles = left.needles
        while r < left.wefts and r < right.wefts:
            left_dir = left.direction(r)
            right_dir = right.direction(r)
            left_row = _normalize(left.row_bytes(r), left_dir, needles)
            right_row = _normalize(right.row_bytes(r), right_dir, needles)
            if left_row != right_row:
                self._mismatch = _locate_mismatch(
                    left.needles, r, left_row, right_row, left_dir, right_dir
                )
                return
            r += 1
        self._next_weft = r

    # ---- 状态查询 -------------------------------------------------

    @property
    def compared_wefts(self):
        """已完成拼边判定的纬数。"""
        return self._next_weft

    @property
    def mismatch(self):
        """首处错缝格坐标（物理量），无错缝或尚未比到则为 None。"""
        return self._mismatch

    @property
    def aligned(self):
        """两卷纬数齐平且全部判定完毕（无未配对余纬）。"""
        left = self._stores[LEFT]
        right = self._stores[RIGHT]
        if left is None or right is None:
            return False
        return left.wefts == right.wefts == self._next_weft

    @property
    def finished(self):
        """两侧流都收到 END，且判定已有结论（吻合或错缝）。"""
        return self._ended == {LEFT, RIGHT} and (
            self._mismatch is not None or self.aligned
        )

    @property
    def matched(self):
        """成对捆包判定：流收齐、纬数齐平、全部纬拼边吻合。"""
        return (
            self._ended == {LEFT, RIGHT}
            and self._mismatch is None
            and self.aligned
        )

    def result(self, left_roll, right_roll):
        """汇总成对结果；卷号原样登记，供镜像错配回溯到原始实卷。"""
        if self._ended != {LEFT, RIGHT}:
            raise PairingError("两侧流尚未都收齐 END，不能判定")
        if self._mismatch is None and not self.aligned:
            raise PairingError("两卷纬数不一致，存在未配对余纬")
        return {
            "left_roll": left_roll,
            "right_roll": right_roll,
            "needles": self._needles.get(LEFT),
            "wefts": self._next_weft,
            "matched": self._mismatch is None,
            "mismatch": self._mismatch,
        }

    def directions(self, side):
        """某侧已收纬的固有织向序列（吊挂方向核对用）。"""
        store = self._stores[side]
        return list(store._dirs) if store else []

    def store(self, side):
        return self._stores[side]


def compare_stores(left_store, right_store):
    """整卷对照：两卷分别读完后统一判定，是流式对幅的基准。

    返回 (matched, mismatch)；mismatch 与 PairingSession 同坐标系。
    """
    if left_store.needles != right_store.needles:
        raise PairingError(
            f"两卷针数不一致：{left_store.needles} vs {right_store.needles}"
        )
    if left_store.wefts != right_store.wefts:
        raise PairingError(
            f"两卷纬数不一致：{left_store.wefts} vs {right_store.wefts}"
        )
    stride = left_store.stride
    needles = left_store.needles
    packed_l = left_store._packed
    packed_r = right_store._packed
    dirs_l = left_store._dirs
    dirs_r = right_store._dirs
    for r in range(left_store.wefts):
        start = r * stride
        row_l = _normalize(packed_l[start:start + stride], dirs_l[r], needles)
        row_r = _normalize(packed_r[start:start + stride], dirs_r[r], needles)
        if row_l != row_r:
            return False, _locate_mismatch(
                needles, r, row_l, row_r, dirs_l[r], dirs_r[r]
            )
    return True, None
