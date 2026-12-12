"""双核批量配幅校验基准：9 万组待配幅对，总时间卡在 1.4 秒以内。

直接运行：
    python3 tests/test_batch_perf.py
"""

import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.batch import compare_pair_fast, validate_batch
from jacquard.pairing import _normalize, compare_stores
from jacquard.store import BACK, FRONT, PatternStore

NEEDLES = 64
WEFTS = 24
STRIDE = (NEEDLES + 7) // 8

UNIQUE_PAIRS = 4_500          # 池内独立对数（含错配对的物理花样两两不同）
REPEATS = 20                  # 池子重复铺开后凑满 9 万组
TOTAL_PAIRS = UNIQUE_PAIRS * REPEATS
MISMATCH_EVERY = 15           # 每 15 对植 1 对镜像错配
TIME_LIMIT = 1.4              # 双核总时限（秒）


def random_dirs(rng):
    a, b = sorted((rng.randint(0, WEFTS), rng.randint(0, WEFTS)))
    return [FRONT] * a + [BACK] * (b - a) + [FRONT] * (WEFTS - b)


def make_roll(physical_rows, directions):
    store = PatternStore(NEEDLES)
    for r in range(WEFTS):
        row = physical_rows[r]
        if directions[r] == BACK:
            row = _normalize(row, BACK, NEEDLES)  # 物理坐标 -> 针位坐标
        store.append(row, directions[r])
    return store


def build_pool():
    """构造独立对池：同物理花样、两卷各自随机织向；部分对植错配。"""
    rng = random.Random(20261212)
    pool = []
    expected_mismatches = set()
    for k in range(UNIQUE_PAIRS):
        physical_rows = [
            rng.getrandbits(NEEDLES).to_bytes(STRIDE, "big")
            for _ in range(WEFTS)
        ]
        left_dirs = random_dirs(rng)
        right_dirs = random_dirs(rng)
        left = make_roll(physical_rows, left_dirs)
        right = make_roll(physical_rows, right_dirs)
        if k % MISMATCH_EVERY == 0:
            # 在右卷第 17 纬第 30 针植一个镜像错配。
            right._packed[17 * STRIDE + 30 // 8] ^= 0x80 >> (30 % 8)
            expected_mismatches.add(k)
        pool.append((left, right))
    return pool, expected_mismatches


class BatchCorrectnessTest(unittest.TestCase):
    def test_fast_compare_agrees_with_reference(self):
        pool, expected_mismatches = build_pool()
        for k, (left, right) in enumerate(pool[:300]):
            fast_matched, fast_mismatch = compare_pair_fast(left, right)
            ref_matched, ref_mismatch = compare_stores(left, right)
            self.assertEqual(fast_matched, ref_matched, f"第 {k} 对判定不一致")
            self.assertEqual(fast_mismatch, ref_mismatch, f"第 {k} 对坐标不一致")
            self.assertEqual(fast_matched, k not in expected_mismatches)

    def test_fast_compare_with_padded_needles(self):
        """针数不足整字节时，快速比对与整卷对照仍一致。"""
        rng = random.Random(7)
        n2, w2 = 52, 12
        stride2 = (n2 + 7) // 8
        pad2 = stride2 * 8 - n2
        for _ in range(20):
            rows = [
                (rng.getrandbits(n2) << pad2).to_bytes(stride2, "big")
                for _ in range(w2)
            ]
            dirs_l = [FRONT] * 4 + [BACK] * 8
            dirs_r = [BACK] * 6 + [FRONT] * 6
            left = PatternStore(n2)
            right = PatternStore(n2)
            for r in range(w2):
                row_l = rows[r] if dirs_l[r] == FRONT else _normalize(
                    rows[r], BACK, n2
                )
                row_r = rows[r] if dirs_r[r] == FRONT else _normalize(
                    rows[r], BACK, n2
                )
                left.append(row_l, dirs_l[r])
                right.append(row_r, dirs_r[r])
            self.assertEqual(
                compare_pair_fast(left, right), compare_stores(left, right)
            )
            # 植一个错配后再对一次。
            bad_r, bad_p = 7, 50
            right._packed[bad_r * stride2 + bad_p // 8] ^= 0x80 >> (bad_p % 8)
            fast = compare_pair_fast(left, right)
            ref = compare_stores(left, right)
            self.assertEqual(fast, ref)
            self.assertFalse(fast[0])
            self.assertEqual(fast[1]["weft"], bad_r)
            self.assertEqual(fast[1]["physical_warp"], bad_p)

    def test_batch_results_ordered_and_counted(self):
        pool, expected_mismatches = build_pool()
        pairs = pool[:150]
        results = validate_batch(pairs * 3, workers=2)
        self.assertEqual(len(results), 450)
        for rep in range(3):
            for k, (matched, _) in enumerate(results[rep * 150:(rep + 1) * 150]):
                self.assertEqual(matched, k not in expected_mismatches)


class BatchPerformanceTest(unittest.TestCase):
    def test_dual_core_90k_pairs_within_1_4s(self):
        pool, expected_mismatches = build_pool()
        pairs = pool * REPEATS
        self.assertEqual(len(pairs), TOTAL_PAIRS)

        start = time.perf_counter()
        results = validate_batch(pairs, workers=2)
        elapsed = time.perf_counter() - start

        self.assertEqual(len(results), TOTAL_PAIRS)
        mismatched = sum(1 for matched, _ in results if not matched)
        expected = len(expected_mismatches) * REPEATS
        self.assertEqual(mismatched, expected)
        # 错配位置按池内序号周期复现，抽验结果与输入同序。
        for k in sorted(expected_mismatches):
            self.assertFalse(results[k][0])
            self.assertEqual(results[k][1]["weft"], 17)
            self.assertTrue(results[k + TOTAL_PAIRS // 2][0] is False)
        print(
            f"\n双核批量校验 {TOTAL_PAIRS} 组（独立对池 {UNIQUE_PAIRS}，"
            f"错配 {expected} 组）用时 {elapsed:.3f}s，"
            f"均值 {elapsed / TOTAL_PAIRS * 1e6:.1f}µs/组"
        )
        self.assertLessEqual(
            elapsed, TIME_LIMIT,
            f"双核批量校验用时 {elapsed:.3f}s 超过 {TIME_LIMIT}s 上限",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
