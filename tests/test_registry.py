"""台账验收：30 套实样的锁隔离、迟到流续读、领取回查与双人复核。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.pairing import LEFT, RIGHT
from jacquard.registry import (
    PairingRegistry,
    RegistryError,
    build_engraved_lines,
)
from jacquard.sample import design_cell
from jacquard.store import BACK, FRONT, PatternStore
from jacquard.stream import parse_stream

N = 64
W = 24

DIRS_A_LEFT = [FRONT] * 8 + [BACK] * 8 + [FRONT] * 8
DIRS_A_RIGHT = [FRONT] * 5 + [BACK] * 15 + [FRONT] * 4
# 织向纠正后的序列：同一物理花样，翻向位置不同。
DIRS_B_LEFT = [FRONT] * 12 + [BACK] * 12
DIRS_B_RIGHT = [FRONT] * 24


def encode_stream(needles, directions, cell):
    lines = [b"JACQUARD:1", f"N={needles}".encode("ascii")]
    cur = None
    for r, d in enumerate(directions):
        if d != cur:
            lines.append(b"D=F" if d == FRONT else b"D=B")
            cur = d
        row = bytearray((needles + 7) // 8)
        for p in range(needles):
            if cell(r, p):
                needle = needles - 1 - p if d == BACK else p
                row[needle >> 3] |= 0x80 >> (needle & 7)
        lines.append(bytes(row).hex().encode("ascii"))
    lines.append(b"END")
    return b"\n".join(lines) + b"\n"


def good_cell(r, p):
    return design_cell(r, p, N)


def make_streams(left_dirs=DIRS_A_LEFT, right_dirs=DIRS_A_RIGHT,
                 cell=good_cell):
    return (
        encode_stream(N, left_dirs, cell),
        encode_stream(N, right_dirs, cell),
    )


def store_of(stream):
    return parse_stream([stream], PatternStore)


class ThirtySetsIsolationTest(unittest.TestCase):
    """30 套同底色实样：拆包重配只动自己，别套的锁一律不连带。"""

    SETS = 30

    def setUp(self):
        self.registry = PairingRegistry()
        self.left_stream, self.right_stream = make_streams()
        for i in range(1, self.SETS + 1):
            sid = f"S{i:02d}"
            self.registry.register_set(sid, f"L{i:02d}", f"R{i:02d}")
            verdict = self.registry.pair_set(
                sid, [self.left_stream], [self.right_stream]
            )
            self.assertTrue(verdict["matched"], sid)
            self.registry.lock_set(sid)

    def test_all_locked_after_pairing(self):
        expected = {
            f"{side}{i:02d}"
            for i in range(1, self.SETS + 1) for side in ("L", "R")
        }
        self.assertEqual(self.registry.locked_rolls(), expected)

    def test_repair_releases_only_its_own_set(self):
        before = self.registry.locked_rolls()
        rolls = self.registry.unlock_and_repair("S07")
        self.assertEqual(set(rolls), {"L07", "R07"})
        after = self.registry.locked_rolls()
        self.assertEqual(after, before - {"L07", "R07"})
        # 其余 29 套的锁定与修订状态原封不动。
        status = self.registry.status()
        self.assertEqual(len(status), self.SETS)
        for sid, info in status.items():
            if sid == "S07":
                self.assertFalse(info["locked"])
                self.assertEqual(info["revisions"], 2)
            else:
                self.assertTrue(info["locked"], sid)
                self.assertEqual(info["revisions"], 1)

    def test_repair_then_repair_again_locks_back(self):
        self.registry.unlock_and_repair("S07")
        left_b, right_b = make_streams(DIRS_B_LEFT, DIRS_B_RIGHT)
        verdict = self.registry.pair_set("S07", [left_b], [right_b])
        self.assertTrue(verdict["matched"])
        self.registry.lock_set("S07")
        self.assertEqual(len(self.registry.locked_rolls()), 2 * self.SETS)

    def test_locked_set_rejects_repair_flow(self):
        with self.assertRaises(RegistryError):
            self.registry.pair_set("S03", [self.left_stream],
                                   [self.right_stream])
        with self.assertRaises(RegistryError):
            self.registry.feed_late("S03", LEFT, "supplement", [])

    def test_duplicate_roll_rejected(self):
        with self.assertRaises(RegistryError):
            self.registry.register_set("S99", "L01", "R99")
        with self.assertRaises(RegistryError):
            self.registry.register_set("S01", "X1", "X2")


class MirrorMismatchTraceTest(unittest.TestCase):
    """镜像错配必须能直接追到原始实卷号。"""

    def test_mismatch_verdict_points_at_rolls(self):
        registry = PairingRegistry()
        registry.register_set("S01", "BL-118", "BR-118")

        def flipped(r, p):
            bit = good_cell(r, p)
            return 1 - bit if (r, p) == (17, 30) else bit

        left_stream = encode_stream(N, DIRS_A_LEFT, good_cell)
        right_stream = encode_stream(N, DIRS_A_RIGHT, flipped)
        verdict = registry.pair_set("S01", [left_stream], [right_stream])
        self.assertFalse(verdict["matched"])
        self.assertEqual(verdict["left_roll"], "BL-118")
        self.assertEqual(verdict["right_roll"], "BR-118")
        self.assertEqual(verdict["mismatch"]["weft"], 17)
        self.assertEqual(verdict["mismatch"]["physical_warp"], 30)
        # 错配未决，禁止锁定。
        with self.assertRaises(RegistryError):
            registry.lock_set("S01")
        self.assertEqual(registry.locked_rolls(), set())
        status = registry.status("S01")["S01"]
        self.assertFalse(status["paired"])
        self.assertEqual(status["mismatch"]["weft"], 17)


class ClaimAndRecallTest(unittest.TestCase):
    """织向纠正前已按原向领走一幅：领取件仍可按旧纹路回查。"""

    def test_claimed_piece_keeps_old_pattern(self):
        registry = PairingRegistry()
        registry.register_set("S01", "L01", "R01")
        left_a, right_a = make_streams()
        verdict = registry.pair_set("S01", [left_a], [right_a])
        self.assertTrue(verdict["matched"])
        registry.lock_set("S01")

        # 对幅途中有人按原向领走了左幅。
        rev_seq = registry.claim("S01", LEFT)
        self.assertEqual(rev_seq, 0)

        # 织向纠正：拆包重配，换用纠正后的织向序列重新对幅。
        registry.unlock_and_repair("S01")
        left_b, right_b = make_streams(DIRS_B_LEFT, DIRS_B_RIGHT)
        verdict = registry.pair_set("S01", [left_b], [right_b])
        self.assertTrue(verdict["matched"])

        # 领取件回查到的仍是领取时刻的旧纹路（原织向序列）。
        recalled = registry.recall_claim("S01", LEFT)
        self.assertEqual(list(recalled._dirs), DIRS_A_LEFT)
        # 新旧两版物理花样一致，只是织向标记不同。
        current = store_of(left_b)
        self.assertEqual(
            recalled.packed_bitmap(FRONT), current.packed_bitmap(FRONT)
        )
        self.assertNotEqual(list(recalled._dirs), list(current._dirs))
        # 快照已冻结：后续操作不影响回查结果。
        registry.unlock_and_repair("S01")
        again = registry.recall_claim("S01", LEFT)
        self.assertEqual(list(again._dirs), DIRS_A_LEFT)

    def test_recall_without_claim_raises(self):
        registry = PairingRegistry()
        registry.register_set("S01", "L01", "R01")
        with self.assertRaises(RegistryError):
            registry.recall_claim("S01", RIGHT)


class LateStreamTest(unittest.TestCase):
    """迟到流含本次补边与上次重送两类；只有未配对部分得到新配幅资格。"""

    def test_supplement_and_resend_continue_pairing(self):
        registry = PairingRegistry()
        registry.register_set("S01", "L01", "R01")
        left_stream, right_stream = make_streams()

        # 右卷指令流在途中断掉：只到第 20 纬（缺 21..23）。
        right_lines = right_stream.split(b"\n")
        weft_seen = 0
        cut = 0
        for i, line in enumerate(right_lines):
            if line and not line.startswith((b"JACQUARD", b"N=", b"D=")):
                if line == b"END":
                    break
                weft_seen += 1
                if weft_seen == 22:  # 保留前 21 纬（0..20）
                    cut = i
                    break
        right_short = b"\n".join(right_lines[:cut]) + b"\n"

        verdict = registry.pair_set("S01", [left_stream], [right_short])
        self.assertFalse(verdict["ended"])
        self.assertFalse(verdict["matched"])
        self.assertEqual(verdict["compared_wefts"], 21)

        full_right = store_of(right_stream)
        late = [
            (full_right.direction(r), full_right.row_bytes(r))
            for r in range(21, W)
        ]
        # 上次重送的 1 纬先到，本次补边的 2 纬随后并齐边。
        verdict = registry.feed_late("S01", RIGHT, "resend", late[:1])
        self.assertEqual(verdict["compared_wefts"], 22)
        self.assertFalse(verdict["matched"])
        verdict = registry.feed_late(
            "S01", RIGHT, "supplement", late[1:], final=True
        )
        self.assertEqual(verdict["compared_wefts"], W)
        self.assertTrue(verdict["matched"])

        status = registry.status("S01")["S01"]
        self.assertTrue(status["paired"])
        self.assertEqual(
            status["late_log"],
            [("resend", RIGHT, 1), ("supplement", RIGHT, 2)],
        )
        registry.lock_set("S01")
        self.assertEqual(registry.locked_rolls(), {"L01", "R01"})

    def test_late_feed_rejects_unknown_kind(self):
        registry = PairingRegistry()
        registry.register_set("S01", "L01", "R01")
        left_stream, right_stream = make_streams()
        registry.pair_set("S01", [left_stream], [right_stream])
        with self.assertRaises(RegistryError):
            registry.feed_late("S01", RIGHT, "mystery", [])


class DoubleReviewTest(unittest.TestCase):
    """双人复核：成品刻线与原始解析状态逐纬对照，两人独立通过。"""

    def setUp(self):
        self.registry = PairingRegistry()
        self.registry.register_set("S01", "L01", "R01")
        self.left_stream, self.right_stream = make_streams()
        self.registry.pair_set("S01", [self.left_stream], [self.right_stream])
        self.engraved = {
            LEFT: build_engraved_lines(store_of(self.left_stream)),
            RIGHT: build_engraved_lines(store_of(self.right_stream)),
        }

    def test_two_independent_reviews_pass(self):
        first = self.registry.review("S01", "alice", self.engraved)
        self.assertTrue(first["approved"])
        self.assertFalse(self.registry.double_checked("S01"))
        second = self.registry.review("S01", "bob", self.engraved)
        self.assertTrue(second["approved"])
        self.assertTrue(self.registry.double_checked("S01"))

    def test_tampered_engraving_rejected(self):
        tampered = {
            LEFT: list(self.engraved[LEFT]),
            RIGHT: list(self.engraved[RIGHT]),
        }
        tampered[RIGHT][9] = "0" * 64
        result = self.registry.review("S01", "alice", tampered)
        self.assertFalse(result["approved"])
        self.assertIn("第 9 纬", result["reason"])
        self.assertFalse(self.registry.double_checked("S01"))

    def test_wrong_weft_count_rejected(self):
        short = {
            LEFT: self.engraved[LEFT][:-1],
            RIGHT: self.engraved[RIGHT],
        }
        result = self.registry.review("S01", "alice", short)
        self.assertFalse(result["approved"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
