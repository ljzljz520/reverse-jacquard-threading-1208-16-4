"""提花数据流的增量解析器。

流格式（纯 ASCII 行协议，每行以 \\n 结束）：

    JACQUARD:1          文件头
    N=<针数>            总针位数量
    D=F                 织向标记，F=正织，B=反织，持续到下一个 D 行
    <十六进制位图行>     每纬一行，大端位序，1=起针；不足整字节的尾位补 0
    END                 结束标记

解析器不假设每次 feed() 的切分边界：标记行可能被从正中间截成两半，
也可以一个字节一个字节地喂入。所有未凑齐一行的数据都留在内部缓存中，
缓存大小受 max_pending 硬限制（默认 8 MiB，远低于 32 MiB 上限）。
"""

import binascii

from .store import BACK, FRONT

HEADER = b"JACQUARD:1"
END_MARKER = b"END"

# 8 MiB：未收齐行数据的硬上限，保证最大待收内存低于 32 MiB。
DEFAULT_MAX_PENDING = 8 * 1024 * 1024


class StreamError(ValueError):
    pass


class StreamParser:
    def __init__(self, on_needles=None, on_weft=None, on_end=None,
                 max_pending=DEFAULT_MAX_PENDING):
        self._on_needles = on_needles
        self._on_weft = on_weft
        self._on_end = on_end
        self.max_pending = max_pending

        self._buf = bytearray()
        self._stage = 0  # 0=等文件头 1=等针数 2=织向/数据 3=已结束
        self._needles = None
        self._hex_len = None
        self._row_len = None
        self._direction = FRONT
        self.wefts = 0

    @property
    def pending_bytes(self):
        """当前缓存的、尚未凑成完整行的字节数。"""
        return len(self._buf)

    @property
    def ended(self):
        return self._stage == 3

    def feed(self, data):
        if self._stage == 3:
            raise StreamError("END 之后不允许继续写入数据")
        if isinstance(data, str):
            data = data.encode("ascii")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise StreamError("feed 只接受 bytes 或 str")
        if len(self._buf) + len(data) > self.max_pending:
            raise StreamError(
                f"待收缓存超过上限 {self.max_pending} 字节"
            )
        self._buf.extend(data)

        while True:
            nl = self._buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._buf[:nl]).rstrip(b"\r")
            del self._buf[:nl + 1]
            if line:
                self._handle_line(line)
                if self._stage == 3:
                    if self._buf:
                        raise StreamError("END 之后不允许尾随数据")
                    break

    def _handle_line(self, line):
        if self._stage == 0:
            if line != HEADER:
                raise StreamError(f"非法文件头: {line!r}")
            self._stage = 1
            return

        if self._stage == 1:
            if not line.startswith(b"N="):
                raise StreamError(f"缺少针数声明，实际收到: {line!r}")
            try:
                n = int(line[2:])
            except ValueError:
                raise StreamError(f"非法针数声明: {line!r}")
            if n <= 0:
                raise StreamError("针数必须为正整数")
            self._needles = n
            self._row_len = (n + 7) // 8
            self._hex_len = self._row_len * 2
            self._stage = 2
            if self._on_needles:
                self._on_needles(n)
            return

        if line.startswith(b"D="):
            code = line[2:]
            if code not in (b"F", b"B"):
                raise StreamError(f"非法织向标记: {line!r}")
            self._direction = FRONT if code == b"F" else BACK
            return

        if line == END_MARKER:
            self._stage = 3
            if self._on_end:
                self._on_end()
            return

        self._handle_weft(line)

    def _handle_weft(self, line):
        if len(line) != self._hex_len:
            raise StreamError(
                f"位图行长度应为 {self._hex_len} 个十六进制字符，"
                f"实际 {len(line)}: {line[:32]!r}..."
            )
        try:
            row = binascii.unhexlify(line)
        except binascii.Error:
            raise StreamError(f"位图行含非法十六进制字符: {line[:32]!r}...")
        pad = self._needles % 8
        if pad and (row[-1] & ((1 << (8 - pad)) - 1)):
            raise StreamError("位图行尾填充位必须为 0")
        self.wefts += 1
        if self._on_weft:
            self._on_weft(self._direction, row)


def parse_stream(chunks, store_factory):
    """便捷入口：把任意切分的字节块流解析进一个 PatternStore。"""
    store = None

    def on_needles(n):
        nonlocal store
        store = store_factory(n)

    def on_weft(direction, row):
        store.append(row, direction)

    parser = StreamParser(on_needles=on_needles, on_weft=on_weft)
    for chunk in chunks:
        parser.feed(chunk)
    if not parser.ended:
        raise StreamError("数据流在 END 之前结束")
    return store
