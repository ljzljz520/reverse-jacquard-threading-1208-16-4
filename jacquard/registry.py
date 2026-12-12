"""30 套同底色实样的配幅台账：锁、占用、修订链与双人复核。

每套一对实卷（左幅/右幅卷号）。锁定即占用：锁住的套不参与新的配幅；
拆包重配只释放目标套自己的两卷，绝不动其他套已锁住的占用。

织向纠正、补边、重送都挂在修订链上：旧修订冻结，已按原向领走的幅面
仍可按领取时刻的纹路快照回查；迟到流（本次补边与上次重送）续进该套
当前修订的对幅器，只有未配对部分获得新配幅资格。双人复核时，复核人
各自独立把成品刻线（物理坐标逐纬摘要）与原始解析状态对照。
"""

import hashlib
import threading

from .pairing import LEFT, RIGHT, PairingSession, _normalize


class RegistryError(ValueError):
    pass


def _row_fingerprint(store, r):
    """一纬的成品刻线：物理经位坐标下的位图摘要。"""
    row = _normalize(store.row_bytes(r), store.direction(r), store.needles)
    return hashlib.sha256(row).hexdigest()


def build_engraved_lines(store):
    """从解析状态生成成品刻线参照（物理坐标逐纬摘要）。"""
    return [_row_fingerprint(store, r) for r in range(store.wefts)]


class _Revision:
    """一套实样名下的一版解析状态；被接替后冻结，只读可回查。"""

    __slots__ = ("seq", "kind", "session", "stores", "mismatch",
                 "compared", "log")

    def __init__(self, seq, kind):
        self.seq = seq
        self.kind = kind            # "base" / "supplement" / "resend"
        self.session = None         # 当前修订的流式对幅器（迟到流续读用）
        self.stores = {LEFT: None, RIGHT: None}
        self.mismatch = None
        self.compared = 0
        self.log = []               # (kind, side, 纬数) 迟到流登记


class _SetEntry:
    __slots__ = ("set_id", "rolls", "locked", "paired", "revisions",
                 "claimed", "approvals")

    def __init__(self, set_id, left_roll, right_roll):
        self.set_id = set_id
        self.rolls = (left_roll, right_roll)
        self.locked = False
        self.paired = False
        self.revisions = [_Revision(0, "base")]
        self.claimed = {}           # side -> (修订号, 领取时刻纹路快照)
        self.approvals = {}         # reviewer -> True


class PairingRegistry:
    """套级台账：全部公开操作在内部锁下串行，重配不连带他套。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._sets = {}
        self._roll_owner = {}       # roll_id -> set_id

    # ---- 建档 -----------------------------------------------------

    def register_set(self, set_id, left_roll, right_roll):
        """登记一套同底色实样（左右两卷卷号）。"""
        with self._lock:
            if set_id in self._sets:
                raise RegistryError(f"套号 {set_id} 已存在")
            for roll in (left_roll, right_roll):
                if roll in self._roll_owner:
                    raise RegistryError(
                        f"卷 {roll} 已挂在套 {self._roll_owner[roll]} 名下"
                    )
            self._sets[set_id] = _SetEntry(set_id, left_roll, right_roll)
            self._roll_owner[left_roll] = set_id
            self._roll_owner[right_roll] = set_id

    # ---- 对幅 -----------------------------------------------------

    def pair_set(self, set_id, left_chunks, right_chunks):
        """对一套实样跑流式对幅，结果记入当前修订。

        指令流未收齐时不报错：状态留在当前修订里，等迟到流续读。
        """
        with self._lock:
            entry = self._require(set_id)
            if entry.locked:
                raise RegistryError(f"套 {set_id} 已锁定，禁止重配")
            rev = entry.revisions[-1]
            if rev.stores[LEFT] is not None or rev.stores[RIGHT] is not None:
                raise RegistryError(
                    f"套 {set_id} 当前修订已有解析状态，须先拆包重配"
                )
            session = PairingSession()
            for chunk in left_chunks:
                session.feed_chunk(LEFT, chunk)
            for chunk in right_chunks:
                session.feed_chunk(RIGHT, chunk)
            rev.session = session
            rev.stores = {LEFT: session.store(LEFT),
                          RIGHT: session.store(RIGHT)}
            rev.mismatch = session.mismatch
            rev.compared = session.compared_wefts
            if session.matched:
                entry.paired = True
            return self._verdict(entry, session)

    def lock_set(self, set_id):
        """判定吻合后锁定：两卷转为已占用，他套不得染指。"""
        with self._lock:
            entry = self._require(set_id)
            if not entry.paired:
                raise RegistryError(f"套 {set_id} 尚未配对成功，不能锁定")
            entry.locked = True

    def unlock_and_repair(self, set_id):
        """拆包重配：只释放这一套自己的两卷占用，另起修订。

        其他套已锁住的占用保持原样；旧修订冻结留存，领取件照样回查。
        """
        with self._lock:
            entry = self._require(set_id)
            entry.locked = False
            entry.paired = False
            entry.approvals.clear()
            entry.revisions.append(
                _Revision(len(entry.revisions), "supplement")
            )
            return entry.rolls

    # ---- 迟到流：补边 / 重送 --------------------------------------

    def feed_late(self, set_id, side, kind, wefts, final=False):
        """把迟到纬数据续进该套当前修订的对幅器。

        kind: "supplement"（本次补边）或 "resend"（上次重送）。
        wefts: [(direction, row), ...] 按原纬序续送。已配对的历史纬
        原样保留，只有此前未配对的部分获得新配幅资格。
        final: 本次迟到流即齐边（该侧不再等 END 标记）。
        """
        if kind not in ("supplement", "resend"):
            raise RegistryError("kind 必须为 supplement 或 resend")
        if side not in (LEFT, RIGHT):
            raise RegistryError(f"未知侧别: {side!r}")
        with self._lock:
            entry = self._require(set_id)
            if entry.locked:
                raise RegistryError(f"套 {set_id} 已锁定，迟到流拒收")
            rev = entry.revisions[-1]
            if rev.session is None:
                raise RegistryError(f"套 {set_id} 尚无对幅状态可续读")
            for direction, row in wefts:
                rev.session.feed_weft(side, direction, row)
            if final:
                rev.session.seal(side)
            rev.log.append((kind, side, len(wefts)))
            rev.stores[side] = rev.session.store(side)
            rev.mismatch = rev.session.mismatch
            rev.compared = rev.session.compared_wefts
            if rev.session.matched:
                entry.paired = True
            return self._verdict(entry, rev.session)

    # ---- 领取与回查 -----------------------------------------------

    def claim(self, set_id, side):
        """按当前纹路领走一幅；领取时刻的纹路快照随件归档。"""
        with self._lock:
            entry = self._require(set_id)
            rev = entry.revisions[-1]
            store = rev.stores[side]
            if store is None:
                raise RegistryError(f"套 {set_id} 的 {side} 侧尚无纹路")
            entry.claimed[side] = (rev.seq, store.clone())
            return rev.seq

    def recall_claim(self, set_id, side):
        """回查领取件的旧纹路：返回领取时刻冻结的解析状态快照。"""
        with self._lock:
            entry = self._require(set_id)
            if side not in entry.claimed:
                raise RegistryError(f"套 {set_id} 的 {side} 侧未被领取过")
            return entry.claimed[side][1]

    # ---- 双人复核 -------------------------------------------------

    def review(self, set_id, reviewer, engraved):
        """复核人对照成品刻线：逐纬物理坐标摘要与原始解析状态比对。

        engraved: {side: [每纬刻线摘要, ...]}（见 build_engraved_lines）。
        两名不同复核人都通过，套才进入已复核状态。
        """
        with self._lock:
            entry = self._require(set_id)
            rev = entry.revisions[-1]
            for side in (LEFT, RIGHT):
                store = rev.stores[side]
                lines = engraved.get(side)
                if store is None or lines is None:
                    raise RegistryError(
                        f"套 {set_id} 缺少 {side} 侧复核材料"
                    )
                if len(lines) != store.wefts:
                    return {"set": set_id, "reviewer": reviewer,
                            "approved": False, "reason": "刻线纬数不符"}
                for r in range(store.wefts):
                    if lines[r] != _row_fingerprint(store, r):
                        return {
                            "set": set_id, "reviewer": reviewer,
                            "approved": False,
                            "reason": (
                                f"{side} 侧第 {r} 纬刻线与解析状态不符"
                            ),
                        }
            entry.approvals[reviewer] = True
            return {"set": set_id, "reviewer": reviewer, "approved": True}

    def double_checked(self, set_id):
        """是否已有两名不同复核人各自通过。"""
        with self._lock:
            return len(self._require(set_id).approvals) >= 2

    # ---- 查询 -----------------------------------------------------

    def status(self, set_id=None):
        """台账快照：各套锁定/配对/修订情况。"""
        with self._lock:
            ids = [set_id] if set_id is not None else sorted(self._sets)
            out = {}
            for sid in ids:
                entry = self._require(sid)
                rev = entry.revisions[-1]
                out[sid] = {
                    "rolls": entry.rolls,
                    "locked": entry.locked,
                    "paired": entry.paired,
                    "revisions": len(entry.revisions),
                    "compared_wefts": rev.compared,
                    "mismatch": rev.mismatch,
                    "claimed": sorted(entry.claimed),
                    "approvals": sorted(entry.approvals),
                    "late_log": list(rev.log),
                }
            return out

    def locked_rolls(self):
        """当前所有被套锁住的卷号（验证重配不连带释放用）。"""
        with self._lock:
            return {
                roll
                for entry in self._sets.values() if entry.locked
                for roll in entry.rolls
            }

    # ---- 内部 -----------------------------------------------------

    def _verdict(self, entry, session):
        left_roll, right_roll = entry.rolls
        return {
            "left_roll": left_roll,
            "right_roll": right_roll,
            "ended": session.finished,
            "matched": session.matched,
            "compared_wefts": session.compared_wefts,
            "mismatch": session.mismatch,
        }

    def _require(self, set_id):
        entry = self._sets.get(set_id)
        if entry is None:
            raise RegistryError(f"套号 {set_id} 不存在")
        return entry


__all__ = [
    "PairingRegistry",
    "RegistryError",
    "build_engraved_lines",
]
