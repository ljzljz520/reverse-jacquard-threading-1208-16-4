"""功能与流式解析测试：任意切分都必须与完整样稿逐列对齐。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.sample import (
    DEFAULT_NEEDLES,
    DEFAULT_WEFTS,
    FLIP_AT,
    build_sample_stream,
    design_cell,
    reference_layout,
    split_stream,
)
from jacquard.store import BACK, FRONT, PatternStore
from jacquard.stream import DEFAULT_MAX_PENDING, StreamError, StreamParser, parse_stream

N = DEFAULT_NEEDLES
W = DEFAULT_WEFTS


def parse_with_mode(mode):
    data = build_sample_stream()
    return parse_stream(split_stream(data, mode), PatternStore)


class AlignmentTest(unittest.TestCase):
    def setUp(self):
        self.data = build_sample_stream()
        self.ref = reference_layout(N, W)
        self.modes = ["whole", "chunks", "token", "byte"]

    def _store_from(self, mode):
        if mode == "whole":
            return parse_stream([self.data], PatternStore)
        return parse_with_mode(mode)

    def test_all_chunking_modes_identical(self):
        stores = {mode: self._store_from(mode) for mode in self.modes}
        for mode, store in stores.items():
            self.assertEqual(store.wefts, W, mode)
            self.assertEqual(store.needles, N, mode)
        baseline = stores["whole"].packed_bitmap(FRONT)
        for mode in ("chunks", "token", "byte"):
            self.assertEqual(
                stores[mode].packed_bitmap(FRONT), baseline,
                f"{mode} 切分与完整流的正视图不一致",
            )
            self.assertEqual(
                stores[mode].packed_bitmap(BACK),
                stores["whole"].packed_bitmap(BACK),
                f"{mode} 切分与完整流的反视图不一致",
            )

    def test_column_alignment_against_reference_front_view(self):
        """正视图下，每根显示列的每纬状态都必须等于参考布面的同列。"""
        store = self._store_from("byte")
        stride = store.stride
        bitmap = store.packed_bitmap(FRONT)
        for r in range(W):
            for c in range(N):
                bit = 1 if bitmap[r * stride + (c >> 3)] & (0x80 >> (c & 7)) else 0
                self.assertEqual(
                    bit, self.ref[r][c],
                    f"正视图第 {r} 纬第 {c} 列与参考样稿不一致",
                )

    def test_back_view_is_exact_horizontal_mirror(self):
        """反视图 = 正视图逐行水平镜像，一列都不能错位。"""
        store = self._store_from("token")
        front = store.packed_bitmap(FRONT)
        back = store.packed_bitmap(BACK)
        stride = store.stride

        def bit(buf, r, c):
            return 1 if buf[r * stride + (c >> 3)] & (0x80 >> (c & 7)) else 0

        for r in range(W):
            for c in range(N):
                self.assertEqual(
                    bit(back, r, c), bit(front, r, N - 1 - c),
                    f"反视图第 {r} 纬第 {c} 列不是正视图的镜像",
                )

    def test_direction_markers_survive_splits(self):
        store = self._store_from("byte")
        for r in range(W):
            self.assertEqual(
                store.direction(r), FRONT if r < FLIP_AT else BACK
            )

    def test_pending_buffer_never_exceeds_limit(self):
        parser = StreamParser(
            on_needles=lambda n: setattr(self, "_store", PatternStore(n)),
            on_weft=lambda d, row: self._store.append(row, d),
        )
        peak = 0
        max_line = max(len(line) for line in self.data.split(b"\n"))
        for chunk in split_stream(self.data, "byte"):
            parser.feed(chunk)
            peak = max(peak, parser.pending_bytes)
        self.assertTrue(parser.ended)
        # 逐字节喂入时，整行在收到换行前驻留缓存，峰值不超过最长行。
        self.assertLessEqual(peak, max_line)
        self.assertEqual(parser.pending_bytes, 0)
        self.assertLess(DEFAULT_MAX_PENDING, 32 * 1024 * 1024)

    def test_marker_split_across_feeds(self):
        """把 D=B 标记从 D 和 =B 之间劈开，织向仍须正确切换。"""
        data = self.data
        idx = data.find(b"D=B")
        self.assertGreater(idx, 0)
        pieces = [data[:idx + 1], data[idx + 1:]]
        store = parse_stream(pieces, PatternStore)
        self.assertEqual(store.direction(FLIP_AT), BACK)
        self.assertEqual(store.direction(FLIP_AT - 1), FRONT)


class ReverseLookupTest(unittest.TestCase):
    def setUp(self):
        self.store = parse_stream(
            split_stream(build_sample_stream(), "byte"), PatternStore
        )

    def test_round_trip_needle_to_display_and_back(self):
        for view in (FRONT, BACK):
            for r in range(W):
                for needle in range(N):
                    c = self.store.display_index(needle, r, view)
                    back = self.store.reverse_needle(c, r, view)
                    self.assertEqual(back, needle)

    def test_lookup_matches_reference_design(self):
        """反查到的针位状态必须与设计稿在同一物理经位上的状态一致。"""
        for view in (FRONT, BACK):
            for r in range(0, W, 3):
                for c in range(0, N, 5):
                    info = self.store.lookup(r, c, view)
                    self.assertEqual(
                        info["up"],
                        design_cell(r, info["physical_warp"], N),
                    )

    def test_back_weft_needle_is_mirrored_physical_warp(self):
        r = FLIP_AT + 1
        info_front_row_front_view = self.store.lookup(r, 0, FRONT)
        # 反织纬在正视图最左列，对应的原始针位应是最后一针。
        self.assertEqual(info_front_row_front_view["needle"], N - 1)
        info = self.store.lookup(r, N - 1, BACK)
        self.assertEqual(info["needle"], N - 1)
        self.assertEqual(info["physical_warp"], 0)

    def test_asymmetry_guards_against_direction_reversal(self):
        """左右花边不对称：整块布与其水平镜像必须不同，方向接反立刻暴露。"""
        front = self.store.packed_bitmap(FRONT)
        back = self.store.packed_bitmap(BACK)
        self.assertNotEqual(front, back)

        stride = self.store.stride

        def bit(buf, r, c):
            return 1 if buf[r * stride + (c >> 3)] & (0x80 >> (c & 7)) else 0

        # 花边区域（最左 1/4 与最右 1/4）逐列对比，必须能找到差异列。
        quarter = N // 4
        asymmetric_cols = 0
        for offset in range(quarter):
            left = [bit(front, r, offset) for r in range(W)]
            right = [bit(front, r, N - 1 - offset) for r in range(W)]
            if left != right:
                asymmetric_cols += 1
        self.assertGreater(asymmetric_cols, 0)


class ErrorHandlingTest(unittest.TestCase):
    def test_bad_header(self):
        with self.assertRaises(StreamError):
            parse_stream([b"GARBAGE\nN=8\nEND\n"], PatternStore)

    def test_missing_needles(self):
        with self.assertRaises(StreamError):
            parse_stream([b"JACQUARD:1\nD=F\nEND\n"], PatternStore)

    def test_bad_hex_line(self):
        with self.assertRaises(StreamError):
            parse_stream(
                [b"JACQUARD:1\nN=8\nD=F\nzz\nEND\n"], PatternStore
            )

    def test_wrong_row_width(self):
        with self.assertRaises(StreamError):
            parse_stream(
                [b"JACQUARD:1\nN=16\nD=F\naff\nEND\n"], PatternStore
            )

    def test_trailing_data_after_end(self):
        parser = StreamParser()
        parser.feed(b"JACQUARD:1\nN=8\nEND\n")
        with self.assertRaises(StreamError):
            parser.feed(b"D=F\n")

    def test_pending_cap_enforced(self):
        parser = StreamParser(max_pending=16)
        with self.assertRaises(StreamError):
            parser.feed(b"JACQUARD:1" + b"x" * 32)

    def test_padding_bits_must_be_zero(self):
        with self.assertRaises(StreamError):
            parse_stream(
                [b"JACQUARD:1\nN=5\nD=F\n0f\nEND\n"], PatternStore
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
