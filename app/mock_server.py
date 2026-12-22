"""本地强智（jsxsd）模拟选课演练服务器。

在学校真实选课入口未开放期间，用于在本地 Chrome 上完整演练：
1. 登录 -> 进入嵌套 iframe 的强智选课界面
2. 接口捕获模式（点击满员课程的“选课”自动录制 xsxkOper 接口）
3. 页面表格关键词监控模式（自动点击“查询”并检测余量 > 0 后点击“选课”）
4. 按优先级监控（例如：优先抢 乒乓球-张老师，其次 羽毛球-李老师，抢到任一即停止同组）
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse


class MockCourseStore:
    """线程安全的模拟课程库存与退课状态。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.courses: List[Dict[str, Any]] = [
                {
                    "jx0404id": "202601001",
                    "kcid": "PE101",
                    "kch": "TY1001",
                    "name": "大学体育（乒乓球）",
                    "teacher": "张老师",
                    "time": "周三 3-4节 奉贤体育馆",
                    "capacity": 30,
                    "selected": 30,
                    "is_enrolled": False,
                },
                {
                    "jx0404id": "202601002",
                    "kcid": "PE102",
                    "kch": "TY1002",
                    "name": "大学体育（羽毛球）",
                    "teacher": "李老师",
                    "time": "周三 3-4节 奉贤体育馆",
                    "capacity": 30,
                    "selected": 30,
                    "is_enrolled": False,
                },
                {
                    "jx0404id": "202602001",
                    "kcid": "GE201",
                    "kch": "TS2001",
                    "name": "人工智能导论",
                    "teacher": "王老师",
                    "time": "周四 9-10节 二教201",
                    "capacity": 60,
                    "selected": 60,
                    "is_enrolled": False,
                },
                {
                    "jx0404id": "202602002",
                    "kcid": "GE202",
                    "kch": "TS2002",
                    "name": "社会心理学",
                    "teacher": "赵老师",
                    "time": "周二 9-10节 三教105",
                    "capacity": 80,
                    "selected": 80,
                    "is_enrolled": False,
                },
            ]

    def list_courses(self, keyword: str = "") -> List[Dict[str, Any]]:
        kw = keyword.strip()
        with self._lock:
            result = []
            for c in self.courses:
                row = dict(c)
                row["remaining"] = max(0, row["capacity"] - row["selected"])
                if not kw or kw in row["name"] or kw in row["teacher"] or kw in row["kch"]:
                    result.append(row)
            return result

    def release_seat(self, jx0404id: str, count: int = 1) -> bool:
        with self._lock:
            for c in self.courses:
                if c["jx0404id"] == jx0404id:
                    c["selected"] = max(0, c["selected"] - count)
                    return True
            return False

    def try_select(self, jx0404id: str) -> Dict[str, Any]:
        with self._lock:
            for c in self.courses:
                if c["jx0404id"] == jx0404id:
                    if c["is_enrolled"]:
                        return {"success": False, "flag": "0", "message": "您已选该课程，不能重复选课！"}
                    remaining = c["capacity"] - c["selected"]
                    if remaining <= 0:
                        return {"success": False, "flag": "0", "message": f"选课失败：{c['name']}({c['teacher']})人数已满！"}
                    c["selected"] += 1
                    c["is_enrolled"] = True
                    return {"success": True, "flag": "1", "message": f"选课成功！已选中 {c['name']}({c['teacher']})"}
            return {"success": False, "flag": "0", "message": "未找到对应的教学班ID"}


_INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>华东理工大学教务系统（本地模拟演练版）</title>
<style>
  body { margin: 0; font-family: "Microsoft YaHei", sans-serif; background: #f3f6fb; color: #1f2937; }
  .topbar { background: #1e3a8a; color: #fff; padding: 12px 20px; display: flex; justify-content: space-between; align-items: center; }
  .badge { background: #f59e0b; color: #111; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: bold; }
  .sim-panel { background: #fff7ed; border-bottom: 1px solid #fed7aa; padding: 10px 20px; display: flex; gap: 10px; flex-wrap: wrap; align-items: center; font-size: 13px; }
  .sim-panel button { background: #ea580c; color: #fff; border: none; border-radius: 4px; padding: 6px 12px; cursor: pointer; }
  .sim-panel button.secondary { background: #475569; }
  .sim-panel button:hover { opacity: 0.9; }
  iframe { width: 100%; height: calc(100vh - 108px); border: none; background: #fff; }
</style>
</head>
<body>
  <div class="topbar">
    <div><strong>华东理工大学 · 强智教务选课中心</strong> <span class="badge">本地模拟演练环境</span></div>
    <div style="font-size:13px;">模拟登录态：已登录（无需密码）</div>
  </div>
  <div class="sim-panel">
    <strong>退课模拟器：</strong>
    <button onclick="releaseSeat('202601001')">立即释放：乒乓球(张老师) +1余量</button>
    <button onclick="releaseSeat('202601002')">立即释放：羽毛球(李老师) +1余量</button>
    <button onclick="releaseSeat('202602001')">立即释放：人工智能导论(王老师) +1余量</button>
    <button class="secondary" onclick="scheduleRelease('202601002', 5)">5秒后释放羽毛球</button>
    <button class="secondary" onclick="resetAll()">重置所有课程为满员</button>
    <span id="simTip" style="color:#9a3412; font-weight:bold;"></span>
  </div>
  <iframe id="mainFrame" name="mainFrame" src="/jsxsd/xsxkkc/xsxkkcIndex"></iframe>
<script>
async function releaseSeat(id) {
  await fetch('/mock/release?jx0404id=' + encodeURIComponent(id), {method: 'POST'});
  document.getElementById('simTip').textContent = '已释放 1 个空位！观察助手自动捡漏。';
}
function scheduleRelease(id, sec) {
  document.getElementById('simTip').textContent = sec + ' 秒后将自动释放 1 个空位...';
  setTimeout(() => releaseSeat(id), sec * 1000);
}
async function resetAll() {
  await fetch('/mock/reset', {method: 'POST'});
  document.getElementById('simTip').textContent = '已重置为全部满员。';
  document.getElementById('mainFrame').contentWindow.location.reload();
}
</script>
</body>
</html>
"""


_IFRAME_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>选课列表 - 强智模拟</title>
<style>
  body { font-family: "Microsoft YaHei", sans-serif; padding: 18px; margin: 0; }
  .toolbar { margin-bottom: 14px; display: flex; gap: 10px; align-items: center; }
  input[type=text] { padding: 6px 10px; width: 220px; border: 1px solid #cbd5e1; border-radius: 4px; }
  .btn-query { background: #2563eb; color: #fff; border: none; padding: 7px 16px; border-radius: 4px; cursor: pointer; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { border: 1px solid #cbd5e1; padding: 10px 12px; text-align: center; }
  th { background: #e2e8f0; }
  .full { color: #dc2626; font-weight: bold; }
  .avail { color: #16a34a; font-weight: bold; }
  .btn-xk { background: #0f766e; color: #fff; border: none; padding: 5px 12px; border-radius: 4px; cursor: pointer; }
  .btn-xk:hover { background: #0d9488; }
  .enrolled { color: #2563eb; font-weight: bold; }
  #msgBox { margin-top: 12px; padding: 10px; border-radius: 4px; background: #f8fafc; border: 1px solid #e2e8f0; min-height: 20px; }
</style>
</head>
<body>
  <div class="toolbar">
    <label>课程/教师搜索：</label>
    <input id="kw" type="text" placeholder="输入课程名或教师（留空查全部）" />
    <input type="button" class="btn-query" value="查询" onclick="loadCourses()" />
    <span style="color:#64748b; font-size:12px;">提示：开启助手「接口捕获」后，直接点下方任意课程的「选课」即可自动录制！</span>
  </div>
  <table id="dataList">
    <thead>
      <tr>
        <th>课程号</th>
        <th>课程名称</th>
        <th>授课教师</th>
        <th>上课时间地点</th>
        <th>容量</th>
        <th>已选</th>
        <th>剩余量</th>
        <th>操作</th>
      </tr>
    </thead>
    <tbody id="courseBody"></tbody>
  </table>
  <div id="msgBox">操作提示区</div>

<script>
async function loadCourses() {
  const kw = document.getElementById('kw').value || '';
  const resp = await fetch('/jsxsd/xsxkkc/xsxkkcList?kcxx=' + encodeURIComponent(kw));
  const list = await resp.json();
  const tbody = document.getElementById('courseBody');
  tbody.innerHTML = '';
  for (const c of list) {
    const tr = document.createElement('tr');
    const remClass = c.remaining > 0 ? 'avail' : 'full';
    const actionHtml = c.is_enrolled
      ? '<span class="enrolled">已选中</span>'
      : `<a href="javascript:void(0)" class="btn-xk" onclick="xsxkOper('${c.jx0404id}','${c.kcid}','${c.name}')">选课</a>`;
    tr.innerHTML = `
      <td>${c.kch}</td>
      <td>${c.name}</td>
      <td>${c.teacher}</td>
      <td>${c.time}</td>
      <td>${c.capacity}</td>
      <td>${c.selected}</td>
      <td class="${remClass}">${c.remaining}</td>
      <td>${actionHtml}</td>
    `;
    tbody.appendChild(tr);
  }
}

async function xsxkOper(jx0404id, kcid, courseName) {
  const url = `/jsxsd/xsxkkc/xxxkOper?jx0404id=${encodeURIComponent(jx0404id)}&kcid=${encodeURIComponent(kcid)}&xkzy=&trjf=`;
  const resp = await fetch(url, {
    method: 'GET',
    headers: { 'X-Requested-With': 'XMLHttpRequest' }
  });
  const data = await resp.json();
  document.getElementById('msgBox').textContent = data.message;
  alert(data.message);
  await loadCourses();
}

loadCourses();
</script>
</body>
</html>
"""


class LocalMockQzServer:
    """运行在后台线程的本地强智模拟服务器。"""

    def __init__(self) -> None:
        self.store = MockCourseStore()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/jsxsd/"

    def start(self) -> str:
        if self._server is not None:
            return self.base_url

        store = self.store

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_html(self, html: str, status: int = 200) -> None:
                data = html.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _send_json(self, payload: Any, status: int = 200) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                params = parse_qs(parsed.query)

                if path in ("/", "/jsxsd", "/jsxsd/"):
                    self._send_html(_INDEX_HTML)
                elif path == "/jsxsd/xsxkkc/xsxkkcIndex":
                    self._send_html(_IFRAME_HTML)
                elif path == "/jsxsd/xsxkkc/xsxkkcList":
                    kw = (params.get("kcxx") or [""])[0]
                    self._send_json(store.list_courses(kw))
                elif path == "/jsxsd/xsxkkc/xxxkOper":
                    jx0404id = (params.get("jx0404id") or [""])[0]
                    self._send_json(store.try_select(jx0404id))
                else:
                    self._send_html("Not Found", status=404)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                if parsed.path == "/mock/release":
                    jx0404id = (params.get("jx0404id") or [""])[0]
                    ok = store.release_seat(jx0404id, 1)
                    self._send_json({"ok": ok})
                elif parsed.path == "/mock/reset":
                    store.reset()
                    self._send_json({"ok": True})
                else:
                    self._send_json({"ok": False}, status=404)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
