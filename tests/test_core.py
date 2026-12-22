"""核心模块、优先级调度器与本地模拟强智服务器自动化测试。"""

from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.browser_engine import BrowserSnipeEngine, EngineCallbacks
from app.mock_server import LocalMockQzServer
from app.models import AppConfig, CapturedRequest, CourseTask
from app.response_parser import ParseOutcome, parse_course_response
from app.win_utils import find_browser_executable


def test_response_parser_cases() -> None:
    # 强智成功 JSON
    r1 = parse_course_response('{"success": true, "message": "选课成功"}')
    assert r1.outcome == ParseOutcome.SUCCESS

    # 强智 flag=1 成功
    r2 = parse_course_response('{"flag": "1", "msg": "操作成功"}')
    assert r2.outcome == ParseOutcome.SUCCESS

    # 强智人数已满 JSON
    r3 = parse_course_response('{"success": false, "message": "选课失败：人数已满"}')
    assert r3.outcome == ParseOutcome.FULL_RETRY

    # 登录过期（统一身份认证跳转或 HTML）
    r4 = parse_course_response("<html><title>华东理工大学统一身份认证</title></html>")
    assert r4.outcome == ParseOutcome.SESSION_EXPIRED

    r5 = parse_course_response("", status_code=200, final_url="https://authserver.ecust.edu.cn/authserver/login")
    assert r5.outcome == ParseOutcome.SESSION_EXPIRED

    # 时间冲突 / 学分超限
    r6 = parse_course_response('{"success": false, "message": "上课时间冲突，无法选课"}')
    assert r6.outcome == ParseOutcome.CONFLICT_STOP

    # 已选过课程
    r7 = parse_course_response('{"success": false, "message": "您已选该课程，不能重复选课"}')
    assert r7.outcome == ParseOutcome.ALREADY_SELECTED

    # 限流/繁忙
    r8 = parse_course_response("系统繁忙，请稍后再试", status_code=503)
    assert r8.outcome == ParseOutcome.RATE_LIMITED

    # 防止包含“选课成功”的反话误判
    r9 = parse_course_response("选课不成功，名额已满")
    assert r9.outcome == ParseOutcome.FULL_RETRY


def test_config_persistence_and_safe_interval(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    req = CapturedRequest(
        url="https://inquiry.ecust.edu.cn/jsxsd/xsxkkc/xxxkOper?jx0404id=123&kcid=456",
        method="GET",
        referer="https://inquiry.ecust.edu.cn/jsxsd/xsxkkc/xsxkkcIndex",
    )
    t1 = CourseTask(name="乒乓球-张老师", group="第1组", priority=1, mode="api", captured=req, status="已抢到 ✓")
    t2 = CourseTask(name="羽毛球-李老师", group="第1组", priority=2, mode="dom", keywords=["羽毛球", "李老师"])

    cfg = AppConfig(interval_seconds=0.3, jitter_seconds=1.5, stop_policy="group_first", tasks=[t1, t2])
    cfg.save(cfg_file)

    loaded = AppConfig.load(cfg_file)
    assert loaded.interval_seconds == 2.0  # 强制安全下限
    assert loaded.browser == "chrome"
    assert loaded.stop_policy == "group_first"
    assert len(loaded.tasks) == 2
    assert loaded.tasks[0].status == "待机"  # 运行时状态重置
    assert loaded.tasks[0].captured is not None
    assert loaded.tasks[0].captured.url == req.url
    assert loaded.tasks[1].keywords == ["羽毛球", "李老师"]


def test_mock_qz_server_end_to_end() -> None:
    server = LocalMockQzServer()
    base = server.start()
    try:
        # 1. 访问主页和 iframe 页
        with urllib.request.urlopen(base) as resp:
            html = resp.read().decode("utf-8")
            assert "华东理工大学" in html
            assert "xsxkkcIndex" in html

        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/jsxsd/xsxkkc/xsxkkcList") as resp:
            courses = json.loads(resp.read().decode("utf-8"))
            assert len(courses) == 4
            assert courses[0]["remaining"] == 0

        # 2. 满员时尝试选课 -> 返回人数已满
        sel_url = f"http://127.0.0.1:{server.port}/jsxsd/xsxkkc/xxxkOper?jx0404id=202601001&kcid=PE101"
        with urllib.request.urlopen(sel_url) as resp:
            res_full = parse_course_response(resp.read().decode("utf-8"))
            assert res_full.outcome == ParseOutcome.FULL_RETRY

        # 3. 模拟有人退课释放 1 个名额
        rel_req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/mock/release?jx0404id=202601001",
            method="POST",
        )
        with urllib.request.urlopen(rel_req) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True

        # 4. 再次请求选课 -> 成功抢到！
        with urllib.request.urlopen(sel_url) as resp:
            res_ok = parse_course_response(resp.read().decode("utf-8"))
            assert res_ok.outcome == ParseOutcome.SUCCESS

        # 5. 重复请求 -> 返回已选过
        with urllib.request.urlopen(sel_url) as resp:
            res_dup = parse_course_response(resp.read().decode("utf-8"))
            assert res_dup.outcome == ParseOutcome.ALREADY_SELECTED
    finally:
        server.stop()


def test_priority_group_stops_lower_priority_on_success(tmp_path: Path) -> None:
    """验证按优先级调度：同组 P1 抢到后立即停止同组 P2，不再请求 P2。"""
    server = LocalMockQzServer()
    server.start()
    server.store.release_seat("202601001", 1)  # P1 乒乓球有余量
    server.store.release_seat("202601002", 1)  # P2 羽毛球也有余量（但 P1 抢到后不应去抢 P2）

    popups: List[Tuple[str, str]] = []
    callbacks = EngineCallbacks(
        on_log=lambda _l, _m: None,
        on_browser_state=lambda _o, _t: None,
        on_capture_candidate=lambda _r, _n: None,
        on_task_update=lambda _t: None,
        on_monitor_state=lambda _r, _msg: None,
        on_alert_popup=lambda title, msg: popups.append((title, msg)),
    )

    class _FakeResp:
        def __init__(self, status: int, url: str, body: str) -> None:
            self.status = status
            self.url = url
            self._body = body

        async def text(self) -> str:
            return self._body

    class _FakeRequestAPI:
        async def fetch(self, url: str, **_kwargs: Any) -> _FakeResp:
            with urllib.request.urlopen(url) as resp:
                return _FakeResp(resp.status, resp.geturl(), resp.read().decode("utf-8"))

    class _FakePage:
        def is_closed(self) -> bool:
            return False

    class _FakeContext:
        def __init__(self) -> None:
            self.request = _FakeRequestAPI()
            self.pages = [_FakePage()]

    engine = BrowserSnipeEngine(profile_dir=tmp_path / "prof", callbacks=callbacks)
    try:
        engine._context = _FakeContext()
        engine._stop_monitor_event = asyncio.Event()

        t1 = CourseTask(
            name="乒乓球-张老师",
            group="第1组",
            priority=1,
            mode="api",
            captured=CapturedRequest(url=f"http://127.0.0.1:{server.port}/jsxsd/xsxkkc/xxxkOper?jx0404id=202601001"),
        )
        t2 = CourseTask(
            name="羽毛球-李老师",
            group="第1组",
            priority=2,
            mode="api",
            captured=CapturedRequest(url=f"http://127.0.0.1:{server.port}/jsxsd/xsxkkc/xxxkOper?jx0404id=202601002"),
        )
        cfg = AppConfig(
            interval_seconds=2.0,
            jitter_seconds=0.0,
            stop_policy="group_first",
            prevent_sleep=False,
            sound_alert=False,
            tasks=[t2, t1],  # 故意乱序，验证调度器严格按 priority=1 先执行
        )

        fut = asyncio.run_coroutine_threadsafe(engine._monitor_loop(cfg), engine._loop)
        fut.result(timeout=10.0)

        assert t1.status == "已抢到 ✓"
        assert t1.attempts == 1
        assert t2.attempts == 0  # 同组 P1 已抢到，P2 一次都不应该被提交！
        assert "同组已抢到" in t2.status
        assert len(popups) == 1
        # 校验服务器库存：乒乓球被选中，羽毛球仍保持未选中
        courses = {c["jx0404id"]: c for c in server.store.list_courses()}
        assert courses["202601001"]["is_enrolled"] is True
        assert courses["202601002"]["is_enrolled"] is False
    finally:
        engine.shutdown()
        server.stop()


def test_gui_and_engine_imports() -> None:
    import app.browser_engine  # noqa: F401
    import app.gui  # noqa: F401
    import main  # noqa: F401

    assert find_browser_executable("chrome") is not None
