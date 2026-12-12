"""双核批量配幅校验：9 万组待配幅对，总时限 1.4 秒。

每组就是两卷实样的 (left_store, right_store)。每卷先把全部纬归一到
布面物理坐标（一次性的整卷预处理，批内缓存复用），之后每组比对就是
一次整块内存比较；只有命中差异时才退到 Python 层定位首处错缝格的
物理坐标。线程池按块分发，默认 2 个 worker（双核）。
"""

from concurrent.futures import ThreadPoolExecutor

from .pairing import _REV_BITS, _locate_mismatch
from .store import BACK, FRONT  # noqa: F401  再导出，便于调用方


def _normalized_packed(store):
    """整卷归一到物理经位坐标：返回 (归一位图 bytes, 织向序列 bytes)。"""
    packed = store._packed
    dirs = store._dirs
    if not dirs or not any(dirs):
        return bytes(packed), bytes(dirs)
    stride = store.stride
    pad = stride * 8 - store.needles
    rev = _REV_BITS
    out = bytearray(len(packed))
    for r in range(store.wefts):
        start = r * stride
        row = packed[start:start + stride]
        if dirs[r] == BACK:
            row = bytes(rev[b] for b in reversed(row))
            if pad:
                row = (int.from_bytes(row, "big") << pad).to_bytes(
                    stride, "big"
                )
        out[start:start + stride] = row
    return bytes(out), bytes(dirs)


def _cached_norm(cache, store):
    """批内缓存：同一卷参与多组比对时只归一化一次。

    键为 id(store)，值里回存卷对象本身做身份核对，防止 id 复用串档。
    """
    key = id(store)
    entry = cache.get(key)
    if entry is None or entry[0] is not store:
        entry = (store, _normalized_packed(store))
        cache[key] = entry
    return entry[1]


def compare_pair_fast(left_store, right_store, cache=None):
    """单组快速比对：返回 (matched, mismatch)，与 compare_stores 同坐标系。"""
    if left_store.needles != right_store.needles:
        return False, {"error": "needles_mismatch",
                       "left": left_store.needles,
                       "right": right_store.needles}
    if left_store.wefts != right_store.wefts:
        return False, {"error": "wefts_mismatch",
                       "left": left_store.wefts,
                       "right": right_store.wefts}
    if cache is None:
        norm_l, dirs_l = _normalized_packed(left_store)
        norm_r, dirs_r = _normalized_packed(right_store)
    else:
        norm_l, dirs_l = _cached_norm(cache, left_store)
        norm_r, dirs_r = _cached_norm(cache, right_store)
    if norm_l == norm_r:
        return True, None
    # 整块异或：最高不同位即最早一纬的最左物理经位。
    xor = int.from_bytes(norm_l, "big") ^ int.from_bytes(norm_r, "big")
    stride = left_store.stride
    row_bits = stride * 8
    k = len(norm_l) * 8 - xor.bit_length()
    r = k // row_bits
    start = r * stride
    return False, _locate_mismatch(
        left_store.needles, r,
        norm_l[start:start + stride], norm_r[start:start + stride],
        dirs_l[r], dirs_r[r],
    )


def validate_batch(pairs, workers=2):
    """批量校验 [(left_store, right_store), ...]，结果与输入同序。"""
    pairs = list(pairs)
    if not pairs:
        return []
    workers = max(1, workers)
    cache = {}
    chunk = max(1, -(-len(pairs) // (workers * 8)))

    def run(lo, hi):
        out = []
        append = out.append
        for left_store, right_store in pairs[lo:hi]:
            append(compare_pair_fast(left_store, right_store, cache))
        return out

    bounds = [
        (lo, min(lo + chunk, len(pairs)))
        for lo in range(0, len(pairs), chunk)
    ]
    if len(bounds) == 1:
        return run(*bounds[0])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(lambda b: run(*b), bounds))
    return [item for part in parts for item in part]
