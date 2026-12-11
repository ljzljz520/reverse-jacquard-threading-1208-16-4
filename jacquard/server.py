"""零依赖 HTTP 预览桌：浏览器里点经线反查原始针位。

接口：
    GET  /                 预览页面
    GET  /api/state        针数、纬数、各纬织向、待收缓存等状态
    GET  /api/bitmap?view=front|back   视图位图（紧凑大端字节）
    GET  /api/lookup?r=&c=&view=       点击反查
    POST /api/reset        清空当前会话
    POST /api/feed         追加原始流字节（可任意切分）
    POST /api/demo         重新载入内置不对称样稿（可按模式切碎后喂入）
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .sample import build_sample_stream, split_stream
from .store import BACK, FRONT, PatternStore
from .stream import DEFAULT_MAX_PENDING, StreamError, StreamParser


class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.max_pending = DEFAULT_MAX_PENDING
        self.reset()

    def reset(self):
        self.store = None
        self.parser = None
        self.error = None
        self.max_observed_pending = 0
        self._new_parser()

    def _new_parser(self):
        def on_needles(n):
            self.store = PatternStore(n)

        self.parser = StreamParser(
            on_needles=on_needles,
            on_weft=lambda direction, row: self.store.append(row, direction),
            max_pending=self.max_pending,
        )

    def feed(self, raw):
        with self.lock:
            try:
                self.parser.feed(raw)
                self.max_observed_pending = max(
                    self.max_observed_pending, self.parser.pending_bytes
                )
            except StreamError as exc:
                self.error = str(exc)
                raise

    def load_demo(self, mode):
        with self.lock:
            self.reset()
            data = build_sample_stream()
            for chunk in split_stream(data, mode):
                self.parser.feed(chunk)
                self.max_observed_pending = max(
                    self.max_observed_pending, self.parser.pending_bytes
                )

    def state(self):
        with self.lock:
            p = self.parser
            store = self.store
            return {
                "needles": store.needles if store else 0,
                "wefts": store.wefts if store else 0,
                "ended": p.ended,
                "error": self.error,
                "pending_bytes": p.pending_bytes,
                "max_observed_pending": self.max_observed_pending,
                "max_pending_limit": self.max_pending,
                "directions": list(store._dirs) if store else [],
            }

    def lookup(self, r, c, view):
        with self.lock:
            return self.store.lookup(r, c, view)

    def bitmap(self, view):
        with self.lock:
            store = self.store
            return store.needles, store.wefts, store.packed_bitmap(view)


SESSION = Session()
_VIEWS = {"front": FRONT, "back": BACK}


class Handler(BaseHTTPRequestHandler):
    def _json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message, status=400):
        self._json({"error": message}, status)

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/":
            return self._serve_page()
        if path == "/api/state":
            return self._json(SESSION.state())
        if path == "/api/bitmap":
            view = qs.get("view", ["front"])[0]
            if view not in _VIEWS:
                return self._error("view 必须为 front 或 back")
            if not SESSION.store:
                return self._error("尚无数据", 409)
            n, w, bitmap = SESSION.bitmap(_VIEWS[view])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("X-Needles", str(n))
            self.send_header("X-Wefts", str(w))
            self.send_header("Content-Length", str(len(bitmap)))
            self.end_headers()
            self.wfile.write(bitmap)
            return
        if path == "/api/lookup":
            if not SESSION.store:
                return self._error("尚无数据", 409)
            try:
                r = int(qs["r"][0])
                c = int(qs["c"][0])
                view = qs.get("view", ["front"])[0]
                if view not in _VIEWS:
                    raise ValueError
            except (KeyError, ValueError):
                return self._error("参数需要 r、c（整数）和 view")
            try:
                return self._json(SESSION.lookup(r, c, _VIEWS[view]))
            except IndexError as exc:
                return self._error(str(exc), 404)
        self._error("not found", 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/reset":
            with SESSION.lock:
                SESSION.reset()
            return self._json({"ok": True})
        if parsed.path == "/api/feed":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b""
            try:
                SESSION.feed(raw)
            except StreamError as exc:
                return self._error(str(exc))
            return self._json(SESSION.state())
        if parsed.path == "/api/demo":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b"{}"
            try:
                mode = json.loads(body or b"{}").get("mode", "byte")
                if mode not in ("byte", "token", "chunks", "whole"):
                    raise ValueError
            except (ValueError, json.JSONDecodeError):
                return self._error("mode 必须为 byte/token/chunks/whole")
            if mode == "whole":
                with SESSION.lock:
                    SESSION.reset()
                    SESSION.feed(build_sample_stream())
            else:
                SESSION.load_demo(mode)
            return self._json(SESSION.state())
        self._error("not found", 404)

    def _serve_page(self):
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>提花纹预览桌</title>
<style>
  body { margin: 0; font-family: system-ui, "PingFang SC", sans-serif;
         background: #1e1f24; color: #e6e6e6; }
  header { padding: 10px 16px; background: #26282f; display: flex;
           gap: 12px; align-items: center; flex-wrap: wrap; }
  button, select { font-size: 14px; padding: 6px 12px; border-radius: 6px;
           border: 1px solid #444; background: #33363f; color: #eee;
           cursor: pointer; }
  button.active { background: #5b6cff; border-color: #5b6cff; }
  #wrap { display: flex; gap: 16px; padding: 16px; align-items: flex-start; }
  canvas { background: #f4f1ea; border: 1px solid #555; cursor: crosshair;
           image-rendering: pixelated; }
  #panel { min-width: 280px; background: #26282f; border-radius: 8px;
           padding: 14px; font-size: 13px; line-height: 1.7; }
  #panel table { border-collapse: collapse; width: 100%; }
  #panel td { border-bottom: 1px solid #3a3d46; padding: 3px 4px; }
  #panel td:first-child { color: #9aa0ad; width: 45%; }
  .up { color: #7cffb2; font-weight: 700; }
  .down { color: #ff9b9b; }
  #meta { color: #9aa0ad; font-size: 12px; }
  canvas.hover { outline: 2px solid #5b6cff; }
</style>
</head>
<body>
<header>
  <strong>提花纹预览桌</strong>
  <button id="viewFront" class="active">正织视图</button>
  <button id="viewBack">反织视图</button>
  <span style="flex:1"></span>
  <label>样稿喂入方式
    <select id="mode">
      <option value="byte">逐字节（最恶劣）</option>
      <option value="token">标记从中间劈开</option>
      <option value="chunks">7 字节碎块</option>
      <option value="whole">完整一次写入</option>
    </select>
  </label>
  <button id="reload">重新载入对照花样</button>
</header>
<div id="wrap">
  <canvas id="cloth"></canvas>
  <div id="panel">
    <div id="meta">载入中…</div>
    <hr style="border-color:#3a3d46">
    <div id="detail">点击布面上任意一个组织点，反查它对应的原始针位。</div>
  </div>
</div>
<script>
const canvas = document.getElementById("cloth");
const ctx = canvas.getContext("2d");
let view = "front";
let state = null;
let bitmap = null;
let cell = 10;
let hover = null;

async function getJSON(url, opts) {
  const resp = await fetch(url, opts);
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || resp.statusText);
  return data;
}

async function loadBitmap() {
  const resp = await fetch("/api/bitmap?view=" + view);
  if (!resp.ok) throw new Error((await resp.json()).error);
  const n = Number(resp.headers.get("X-Needles"));
  const w = Number(resp.headers.get("X-Wefts"));
  const buf = new Uint8Array(await resp.arrayBuffer());
  bitmap = { n, w, buf };
  draw();
}

function draw() {
  if (!bitmap) return;
  const { n, w, buf } = bitmap;
  const stride = Math.ceil(n / 8);
  canvas.width = n * cell;
  canvas.height = w * cell;
  const img = ctx.createImageData(canvas.width, canvas.height);
  for (let r = 0; r < w; r++) {
    for (let c = 0; c < n; c++) {
      const up = buf[r * stride + (c >> 3)] & (0x80 >> (c & 7));
      const base = up ? [37, 31, 28] : [236, 230, 214];
      for (let dy = 0; dy < cell; dy++) {
        for (let dx = 0; dx < cell; dx++) {
          const y = r * cell + dy, x = c * cell + dx;
          const k = (y * canvas.width + x) * 4;
          img.data[k] = base[0]; img.data[k+1] = base[1];
          img.data[k+2] = base[2]; img.data[k+3] = 255;
        }
      }
    }
  }
  ctx.putImageData(img, 0, 0);
  if (hover) {
    ctx.strokeStyle = "#5b6cff";
    ctx.lineWidth = 2;
    ctx.strokeRect(hover.c * cell + 1, hover.r * cell + 1,
                   cell - 2, cell - 2);
  }
}

function paintMeta() {
  const d = state.directions;
  const fronts = d.filter(x => x === 0).length;
  document.getElementById("meta").innerHTML =
    `针数 ${state.needles}　纬数 ${state.wefts}　` +
    `正织纬 ${fronts} / 反织纬 ${state.wefts - fronts}<br>` +
    `当前待收缓存 ${state.pending_bytes} B，` +
    `喂入过程峰值 ${state.max_observed_pending} B ` +
    `（硬上限 ${(state.max_pending_limit / 1048576).toFixed(0)} MiB）` +
    (state.ended ? "" : "<br><b>流尚未收齐</b>") +
    (state.error ? `<br><b style="color:#ff9b9b">${state.error}</b>` : "");
}

async function refresh() {
  state = await getJSON("/api/state");
  paintMeta();
  if (state.wefts > 0) await loadBitmap();
}

async function reload() {
  const mode = document.getElementById("mode").value;
  await getJSON("/api/demo", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({mode})
  });
  await refresh();
}

document.getElementById("viewFront").onclick = async () => {
  view = "front";
  document.getElementById("viewFront").classList.add("active");
  document.getElementById("viewBack").classList.remove("active");
  await loadBitmap();
};
document.getElementById("viewBack").onclick = async () => {
  view = "back";
  document.getElementById("viewBack").classList.add("active");
  document.getElementById("viewFront").classList.remove("active");
  await loadBitmap();
};
document.getElementById("reload").onclick = reload;

canvas.addEventListener("click", async (ev) => {
  const rect = canvas.getBoundingClientRect();
  const c = Math.floor((ev.clientX - rect.left) / cell);
  const r = Math.floor((ev.clientY - rect.top) / cell);
  if (!bitmap || r >= bitmap.w || c >= bitmap.n) return;
  hover = {r, c};
  draw();
  const info = await getJSON(`/api/lookup?r=${r}&c=${c}&view=${view}`);
  document.getElementById("detail").innerHTML = `
    <table>
      <tr><td>纬号 r</td><td>${info.weft}（0 起）</td></tr>
      <tr><td>当前视图</td><td>${info.view === "front" ? "正织" : "反织"}</td></tr>
      <tr><td>点击的显示列</td><td>${info.display_col}</td></tr>
      <tr><td>布面物理经位</td><td>${info.physical_warp}</td></tr>
      <tr><td>该纬固有织向</td><td>${info.direction === "front" ? "正织 F" : "反织 B"}</td></tr>
      <tr><td><b>反查原始针位</b></td><td><b>${info.needle}</b> （第 ${info.needle_1based} 针）</td></tr>
      <tr><td>该针位状态</td><td class="${info.up ? "up" : "down"}">${info.up ? "起针 ▮" : "落针 ▯"}</td></tr>
    </table>`;
});

reload();
</script>
</body>
</html>
"""


def main():
    import argparse

    parser = argparse.ArgumentParser(description="提花纹预览桌")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    SESSION.load_demo("byte")
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"预览桌运行在 http://{args.host}:{args.port}/")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
