"""命令行演示：流式喂入不对称样稿，打印正反视图并示范点击反查。

用法：
    python3 -m jacquard.demo            # 逐字节喂入
    python3 -m jacquard.demo token      # 标记从中间劈开
"""

import sys

from .sample import build_sample_stream, reference_layout, split_stream
from .store import BACK, FRONT, PatternStore
from .stream import parse_stream


def render(store, view):
    chars = " ▮"
    stride = store.stride
    bitmap = store.packed_bitmap(view)
    lines = []
    for r in range(store.wefts):
        row = []
        for c in range(store.needles):
            up = bitmap[r * stride + (c >> 3)] & (0x80 >> (c & 7))
            row.append(chars[1 if up else 0])
        lines.append("".join(row))
    return "\n".join(lines)


def main(argv):
    mode = argv[1] if len(argv) > 1 else "byte"
    data = build_sample_stream()
    chunks = [data] if mode == "whole" else split_stream(data, mode)

    store = parse_stream(chunks, PatternStore)
    print(f"喂入模式: {mode}，针数 {store.needles}，纬数 {store.wefts}\n")
    print("正织视图（布面从左到右）：")
    print(render(store, FRONT))
    print("\n反织视图（整幅水平镜像）：")
    print(render(store, BACK))

    # 与独立参考稿逐列核对
    ref = reference_layout(store.needles, store.wefts)
    stride = store.stride
    front = store.packed_bitmap(FRONT)
    errors = 0
    for r in range(store.wefts):
        for c in range(store.needles):
            bit = 1 if front[r * stride + (c >> 3)] & (0x80 >> (c & 7)) else 0
            if bit != ref[r][c]:
                errors += 1
    print(f"\n与参考样稿逐列对齐核对：{errors} 列错误")

    # 示范：点击反织视图第 15 纬第 3 列
    info = store.lookup(15, 3, BACK)
    print("\n点击反织视图 r=15、显示列 c=3：")
    for key, label in (
        ("physical_warp", "布面物理经位"),
        ("direction", "该纬固有织向"),
        ("needle", "反查原始针位（0 起）"),
        ("needle_1based", "原始针位（1 起）"),
        ("up", "起针状态"),
    ):
        print(f"  {label}: {info[key]}")
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
