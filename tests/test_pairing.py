"""配幅验收：混流续送、掐断翻向标记/纬号，结果与整卷对照毫无二致。"""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.pairing import (
    LEFT,
    RIGHT,
    PairingError,
    PairingSession,
    compare_stores,
)
from jacquard.sample import design_cell
from jacquard.store import BACK, FRONT, PatternStore
from jacquard.stream import parse_stream

N = 64
W = 24

# 两卷各自的吊挂织向序列：翻向位置刻意不同，归一化必须把它们拉回同一
# 物理坐标后仍逐纬吻合。
LEFT_DIRS = [FRONT] * 8 + [BACK] * 8 + [FRONT] * 8
RIGHT_DIRS = [FRONT] * 5 + [BACK] * 15 + [FRONT] * 4

# 首处错缝格的植入位置（物理坐标）
BAD_WEFT = 17
BAD_WARP = 30


def encode_roll(needles, directions, cell):
    """按物理花样与逐纬织向生成一卷的指令流（按行给出）。"""
    lines = [b"JACQUARD:1", f"N={needles}".encode("ascii")]
    weft_lines = []
    marker_lines = []
    cur = None
    for r, d in enumerate(directions):
        if d != cur:
            marker_lines.append(len(lines))
            lines.append(b"D=F" if d == FRONT else b"D=B")
            cur = d
        row = bytearray((needles + 7) // 8)
        for p in range(needles):
            if cell(r, p):
                needle = needles - 1 - p if d == BACK else p
                row[needle >> 3] |= 0x80 >> (needle & 7)
        weft_lines.append(len(lines))
        lines.append(bytes(row).hex().encode("ascii"))
    lines.append(b"END")
    return lines, weft_lines, marker_lines


def join(lines):
    return b"\n".join(lines) + b"\n"


def nl(lines):
    """逐行喂入时给每行补回换行符。"""
    return [line + b"\n" for line in lines]


def cut_line(lines, k):
    """把第 k 行从中间掐断，返回前后两段流字节（拼回原流）。"""
    line = lines[k]
    mid = len(line) // 2
    head = b"\n".join(lines[:k] + [line[:mid]])
    tail = b"\n".join([line[mid:]] + lines[k + 1:]) + b"\n"
    return head, tail


def good_cell(r, p):
    return design_cell(r, p, N)


def bad_cell(r, p):
    bit = design_cell(r, p, N)
    if r == BAD_WEFT and p == BAD_WARP:
        return 1 - bit
    return bit


def make_pair(cell_right=good_cell):
    left_lines, left_wefts, left_markers = encode_roll(N, LEFT_DIRS, good_cell)
    right_lines, right_wefts, right_markers = encode_roll(
        N, RIGHT_DIRS, cell_right
    )
    return (
        (left_lines, left_wefts, left_markers),
        (right_lines, right_wefts, right_markers),
    )


def baseline(left_lines, right_lines):
    """两卷分别整卷读完再算，作为一切流式结果的基准。"""
    left_store = parse_stream([join(left_lines)], PatternStore)
    right_store = parse_stream([join(right_lines)], PatternStore)
    return compare_stores(left_store, right_store)


def feed_interleaved(session, left_chunks, right_chunks):
    """两卷指令混着续送：逐块交替投给两侧（块数可不等）。"""
    for i in range(max(len(left_chunks), len(right_chunks))):
        if i < len(left_chunks):
            session.feed_chunk(LEFT, left_chunks[i])
        if i < len(right_chunks):
            session.feed_chunk(RIGHT, right_chunks[i])


class StreamingEqualsWholeRollTest(unittest.TestCase):
    def setUp(self):
        (self.left, self.right) = make_pair()
        self.left_lines, self.left_wefts, self.left_markers = self.left
        self.right_lines, self.right_wefts, self.right_markers = self.right

    def _run_session(self, left_chunks, right_chunks):
        session = PairingSession()
        feed_interleaved(session, left_chunks, right_chunks)
        return session

    def test_matched_pair_whole_and_streaming(self):
        expected = baseline(self.left_lines, self.right_lines)
        self.assertEqual(expected, (True, None))
        session = self._run_session([join(self.left_lines)],
                                    [join(self.right_lines)])
        self.assertTrue(session.matched)
        self.assertIsNone(session.mismatch)
        self.assertEqual(session.compared_wefts, W)

    def test_line_by_line_interleaved_feed(self):
        session = self._run_session(nl(self.left_lines), nl(self.right_lines))
        self.assertTrue(session.matched)
        self.assertIsNone(session.mismatch)

    def test_byte_by_byte_interleaved_feed(self):
        left_bytes = join(self.left_lines)
        right_bytes = join(self.right_lines)
        session = PairingSession()
        for i in range(max(len(left_bytes), len(right_bytes))):
            if i < len(left_bytes):
                session.feed_chunk(LEFT, left_bytes[i:i + 1])
            if i < len(right_bytes):
                session.feed_chunk(RIGHT, right_bytes[i:i + 1])
        self.assertTrue(session.matched)
        self.assertEqual(session.compared_wefts, W)

    def test_cut_every_direction_marker(self):
        """挨个掐断两卷里的每一条翻向标记，判定必须不变。"""
        for lines, markers in (
            (self.left_lines, self.left_markers),
            (self.right_lines, self.right_markers),
        ):
            for k in markers:
                self._check_cut(lines, k)

    def test_cut_every_weft_line(self):
        """挨个掐断两卷里的每一条纬号行，判定必须不变。"""
        for lines, wefts in (
            (self.left_lines, self.left_wefts),
            (self.right_lines, self.right_wefts),
        ):
            for k in wefts:
                self._check_cut(lines, k)

    def _check_cut(self, lines, k):
        head, tail = cut_line(lines, k)
        if lines is self.left_lines:
            left_chunks = [head, tail]
            right_chunks = [join(self.right_lines)]
        else:
            left_chunks = [join(self.left_lines)]
            right_chunks = [head, tail]
        session = PairingSession()
        # 掐断点前后各喂一半，中间穿插另一卷，模拟混流续送。
        feed_interleaved(session, left_chunks, right_chunks)
        self.assertTrue(
            session.matched, f"掐断第 {k} 行后判定改变"
        )
        self.assertIsNone(session.mismatch)

    def test_random_chunked_interleave(self):
        rng = random.Random(20261212)

        def chop(data):
            out = []
            i = 0
            while i < len(data):
                step = rng.randint(1, 23)
                out.append(data[i:i + step])
                i += step
            return out

        for _ in range(5):
            left_chunks = chop(join(self.left_lines))
            right_chunks = chop(join(self.right_lines))
            session = PairingSession()
            for i in range(max(len(left_chunks), len(right_chunks))):
                if i < len(left_chunks):
                    session.feed_chunk(LEFT, left_chunks[i])
                if i < len(right_chunks):
                    session.feed_chunk(RIGHT, right_chunks[i])
            self.assertTrue(session.matched)

    def test_weft_count_mismatch_raises(self):
        # 右卷少 4 纬：判不了，必须报纬数不一致。
        right_short = self.right_lines[:self.right[1][20]] + [b"END"]
        session = PairingSession()
        feed_interleaved(session, [join(self.left_lines)],
                         [join(right_short)])
        self.assertFalse(session.matched)
        with self.assertRaises(PairingError):
            session.result("L", "R")

    def test_late_weft_continuation(self):
        """右卷流先缺 3 纬，迟到的 3 纬补入后只剩未配对部分被判定。"""
        cut_at = self.right[1][21]  # 第 21 纬行号
        right_short = self.right_lines[:cut_at] + [b"END"]
        session = PairingSession()
        feed_interleaved(session, [join(self.left_lines)],
                         [join(right_short)])
        self.assertEqual(session.compared_wefts, 21)
        self.assertFalse(session.matched)
        # 迟到流按原纬序补入（直接给解析态的纬数据），补完齐边。
        full_right = parse_stream([join(self.right_lines)], PatternStore)
        for r in range(21, W):
            session.feed_weft(
                RIGHT, full_right.direction(r), full_right.row_bytes(r)
            )
        session.seal(RIGHT)
        self.assertEqual(session.compared_wefts, W)
        self.assertTrue(session.aligned)
        self.assertIsNone(session.mismatch)
        self.assertTrue(session.matched)


class MismatchCoordinateTest(unittest.TestCase):
    """镜像错配：首处错缝格坐标，流式与整卷必须完全一致。"""

    def setUp(self):
        (self.left, self.right) = make_pair(cell_right=bad_cell)
        self.left_lines = self.left[0]
        self.right_lines = self.right[0]
        self.expected = baseline(self.left_lines, self.right_lines)

    def test_baseline_finds_planted_mismatch(self):
        matched, mismatch = self.expected
        self.assertFalse(matched)
        self.assertEqual(
            mismatch,
            {
                "weft": BAD_WEFT,
                "physical_warp": BAD_WARP,
                "left_needle": BAD_WARP,            # 左幅该纬正织
                "right_needle": N - 1 - BAD_WARP,   # 右幅该纬反织
                "left_direction": "front",
                "right_direction": "back",
                "left_up": design_cell(BAD_WEFT, BAD_WARP, N),
                "right_up": 1 - design_cell(BAD_WEFT, BAD_WARP, N),
            },
        )

    def test_streaming_matches_baseline_exactly(self):
        modes = []
        modes.append(([join(self.left_lines)], [join(self.right_lines)]))
        modes.append((nl(self.left_lines), nl(self.right_lines)))
        # 掐断错缝所在纬行
        head, tail = cut_line(self.right_lines, self.right[1][BAD_WEFT])
        modes.append((nl(self.left_lines), [head, tail]))
        # 掐断左卷的翻向标记
        head_l, tail_l = cut_line(self.left_lines, self.left[2][1])
        modes.append(([head_l, tail_l], nl(self.right_lines)))

        for left_chunks, right_chunks in modes:
            session = PairingSession()
            feed_interleaved(session, left_chunks, right_chunks)
            self.assertFalse(session.matched)
            self.assertEqual(session.mismatch, self.expected[1])
            self.assertEqual(session.compared_wefts, BAD_WEFT)

    def test_result_carries_roll_numbers(self):
        session = PairingSession()
        feed_interleaved(session, nl(self.left_lines), nl(self.right_lines))
        result = session.result("BL-118", "BR-118")
        self.assertEqual(result["left_roll"], "BL-118")
        self.assertEqual(result["right_roll"], "BR-118")
        self.assertFalse(result["matched"])
        self.assertEqual(result["mismatch"], self.expected[1])

    def test_needles_mismatch_raises(self):
        other_lines, _, _ = encode_roll(N + 8, RIGHT_DIRS, good_cell)
        session = PairingSession()
        session.feed_chunk(LEFT, join(self.left_lines))
        with self.assertRaises(PairingError):
            session.feed_chunk(RIGHT, join(other_lines))


class OddNeedlesTest(unittest.TestCase):
    """针数不足整字节（尾位补 0）时，镜像归一化仍须逐位对齐。"""

    N2 = 52   # stride 7，尾字节补 4 位
    W2 = 12

    def setUp(self):
        rng = random.Random(99)
        self.rows = [
            [rng.randint(0, 1) for _ in range(self.N2)]
            for _ in range(self.W2)
        ]
        self.left_dirs = [FRONT] * 4 + [BACK] * 8
        self.right_dirs = [BACK] * 6 + [FRONT] * 6

    def _cell(self, r, p):
        return self.rows[r][p]

    def test_padded_rows_align(self):
        left_lines, _, _ = encode_roll(self.N2, self.left_dirs, self._cell)
        right_lines, _, _ = encode_roll(self.N2, self.right_dirs, self._cell)
        matched, mismatch = baseline(left_lines, right_lines)
        self.assertTrue(matched)
        self.assertIsNone(mismatch)

        session = PairingSession()
        left_bytes = join(left_lines)
        right_bytes = join(right_lines)
        for i in range(max(len(left_bytes), len(right_bytes))):
            if i < len(left_bytes):
                session.feed_chunk(LEFT, left_bytes[i:i + 1])
            if i < len(right_bytes):
                session.feed_chunk(RIGHT, right_bytes[i:i + 1])
        self.assertTrue(session.matched)

    def test_padded_rows_locate_mismatch(self):
        def flipped(r, p):
            bit = self._cell(r, p)
            return 1 - bit if (r, p) == (7, 50) else bit

        left_lines, _, _ = encode_roll(self.N2, self.left_dirs, self._cell)
        right_lines, _, _ = encode_roll(self.N2, self.right_dirs, flipped)
        matched, mismatch = baseline(left_lines, right_lines)
        self.assertFalse(matched)
        # 第 7 纬：左幅反织（针位 52-1-50=1）、右幅正织（针位即 50）。
        self.assertEqual(mismatch["weft"], 7)
        self.assertEqual(mismatch["physical_warp"], 50)
        self.assertEqual(mismatch["left_needle"], self.N2 - 1 - 50)
        self.assertEqual(mismatch["right_needle"], 50)

        session = PairingSession()
        feed_interleaved(session, nl(left_lines), nl(right_lines))
        self.assertEqual(session.mismatch, mismatch)


class DirectionCheckTest(unittest.TestCase):
    def test_directions_follow_hanging(self):
        (left, right) = make_pair()
        session = PairingSession()
        feed_interleaved(session, nl(left[0]), nl(right[0]))
        self.assertEqual(session.directions(LEFT), LEFT_DIRS)
        self.assertEqual(session.directions(RIGHT), RIGHT_DIRS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
