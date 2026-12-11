"""单核性能基准：每秒 4 万纬写入、待收内存低于 32 MiB。

直接运行：
    python3 tests/test_perf.py
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.sample import build_sample_stream, split_stream
from jacquard.store import PatternStore
from jacquard.stream import StreamParser, parse_stream

TARGET_WEFTS_PER_SEC = 40_000
MEMORY_LIMIT = 32 * 1024 * 1024

BENCH_NEEDLES = 1280   # 与常见电子提花机针数同量级
BENCH_WEFTS = 200_000  # 约 5 秒目标产量，样本足够大以摊平计时噪声


def _make_stream(needles, wefts, pattern_byte=0xA5):
    """生成规则花纹流：交替字节，保证每行都是合法十六进制位图。"""
    stride = (needles + 7) // 8
    row = bytes(
        pattern_byte if k % 2 == 0 else (pattern_byte ^ 0xFF)
        for k in range(stride)
    )
    if needles % 8:
        mask = 0xFF << (8 - needles % 8) & 0xFF
        row = row[:-1] + bytes([row[-1] & mask])
    hex_row = row.hex().encode("ascii")
    parts = [b"JACQUARD:1\n", f"N={needles}\n".encode(), b"D=F\n"]
    parts.extend([hex_row, b"\n"] * wefts)
    parts.append(b"END\n")
    return b"".join(parts)


class PerformanceTest(unittest.TestCase):
    def test_throughput_single_core(self):
        data = _make_stream(BENCH_NEEDLES, BENCH_WEFTS)
        chunk_size = 4096
        chunks = [
            data[i:i + chunk_size]
            for i in range(0, len(data), chunk_size)
        ]

        store = None

        def on_needles(n):
            nonlocal store
            store = PatternStore(n)

        parser = StreamParser(
            on_needles=on_needles,
            on_weft=lambda d, row: store.append(row, d),
        )

        start = time.perf_counter()
        for chunk in chunks:
            parser.feed(chunk)
        elapsed = time.perf_counter() - start

        self.assertTrue(parser.ended)
        self.assertEqual(store.wefts, BENCH_WEFTS)
        rate = BENCH_WEFTS / elapsed
        print(
            f"\n流式写入 {BENCH_WEFTS} 纬（针数 {BENCH_NEEDLES}，"
            f"{chunk_size} B/块）用时 {elapsed:.3f}s，"
            f"吞吐 {rate:,.0f} 纬/秒"
        )
        self.assertGreaterEqual(
            rate, TARGET_WEFTS_PER_SEC,
            f"单核吞吐 {rate:,.0f} 纬/秒低于目标 {TARGET_WEFTS_PER_SEC:,}",
        )

    def test_pending_memory_under_limit(self):
        """未收齐数据只存在解析器缓存里，峰值必须低于 32 MiB。"""
        data = _make_stream(BENCH_NEEDLES, 64)
        store = None

        def on_needles(n):
            nonlocal store
            store = PatternStore(n)

        parser = StreamParser(
            on_needles=on_needles,
            on_weft=lambda d, row: store.append(row, d),
        )
        peak = 0
        # 从第一条位图行内部切出 256 字节（确定不含换行），制造待收压力。
        d_line = data.index(b"D=F\n") + len(b"D=F\n")
        head, rest = data[:d_line + 256], data[d_line + 256:]
        self.assertNotIn(b"\n", head[d_line:])
        parser.feed(head)
        peak = max(peak, parser.pending_bytes)
        for i in range(0, len(rest), 4096):
            parser.feed(rest[i:i + 4096])
            peak = max(peak, parser.pending_bytes)
        self.assertTrue(parser.ended)
        print(f"\n待收缓存峰值 {peak} B（上限 32 MiB = {MEMORY_LIMIT} B）")
        self.assertLess(peak, MEMORY_LIMIT)
        self.assertLess(parser.max_pending, MEMORY_LIMIT)
        self.assertEqual(parser.pending_bytes, 0)

    def test_char_by_char_correctness_on_real_sample(self):
        """逐字符慢喂只校验正确性与内存，吞吐不做要求。"""
        data = build_sample_stream()
        parser = StreamParser(
            on_needles=lambda n: setattr(self, "_store", PatternStore(n)),
            on_weft=lambda d, row: self._store.append(row, d),
        )
        peak = 0
        for piece in split_stream(data, "byte"):
            parser.feed(piece)
            peak = max(peak, parser.pending_bytes)
        self.assertTrue(parser.ended)
        self.assertEqual(self._store.wefts, 24)
        self.assertLess(peak, MEMORY_LIMIT)

        whole = parse_stream([data], PatternStore)
        self.assertEqual(
            self._store.packed_bitmap(0), whole.packed_bitmap(0)
        )
        self.assertEqual(
            self._store.packed_bitmap(1), whole.packed_bitmap(1)
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
