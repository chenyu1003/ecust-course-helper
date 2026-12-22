"""基于 Playwright 的 Chrome/Edge 浏览器控制与双模式优先级捡漏引擎。"""

from __future__ import annotations

import asyncio
import random
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

from app.models import AppConfig, CapturedRequest, CourseTask
from app.response_parser import ParseOutcome, parse_course_response
from app.win_utils import AntiSleepManager, SoundNotifier, find_browser_executable


# 强智教务常见选课操作 URL 特征（大小写不敏感）
_QZ_SELECT_URL_HINTS = (
    "xsxk",
    "xkoper",
    "savexk",
    "xxxkoper",
    "ggxxkxkoper",
    "bxqjhxkoper",
    "knjxkoper",
    "fawxkoper",
    "jx0404id=",
    "jxbid=",
    "kcid=",
    "xkzy=",
)

# 排除静态资源与列表查询接口（避免捕获时混入图片/CSS/纯列表刷新）
_IGNORE_URL_HINTS = (
    ".js",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".woff",
    ".ttf",
    "xsxkkclist",
    "clazzlist",
    "/mock/release",
    "/mock/reset",
)


@dataclass
class EngineCallbacks:
    on_log: Callable[[str, str], None]                      # (level, message)
    on_browser_state: Callable[[bool, str], None]           # (connected, text)
    on_capture_candidate: Callable[[CapturedRequest, str], None]  # (req, suggested_name)
    on_task_update: Callable[[CourseTask], None]            # task
    on_monitor_state: Callable[[bool, str], None]           # (running, reason)
    on_alert_popup: Callable[[str, str], None]              # (title, message)


class BrowserSnipeEngine:
    """运行在独立 asyncio 线程中的浏览器自动化与捡漏引擎。"""

    def __init__(self, profile_dir: Path, callbacks: EngineCallbacks) -> None:
        self.profile_dir = profile_dir
        self.cb = callbacks
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="PlaywrightEngineLoop", daemon=True)
        self._thread.start()

        self._playwright: Any = None
        self._context: Any = None
        self._pages: List[Any] = []
        self._attached_page_ids: Set[int] = set()

        self._capture_enabled = False
        self._capture_all_xhr = False
        self._recent_captures: Dict[str, float] = {}

        self._monitor_task: Optional[asyncio.Task[Any]] = None
        self._stop_monitor_event: Optional[asyncio.Event] = None
        self._auto_accept_dialogs = False
        self._dialog_messages: List[str] = []

        self._anti_sleep = AntiSleepManager()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def _log(self, level: str, message: str) -> None:
        try:
            self.cb.on_log(level, message)
        except Exception:
            pass

    # ----------------- 公共线程安全控制接口 -----------------

    def launch_browser(self, url: str, browser: str = "chrome") -> None:
        self._submit(self._async_launch_browser(url, browser))

    def open_url(self, url: str) -> None:
        self._submit(self._async_open_url(url))

    def set_capture_mode(self, enabled: bool, capture_all_xhr: bool = False) -> None:
        self._capture_enabled = enabled
        self._capture_all_xhr = capture_all_xhr
        if enabled:
            self._log("CAPTURE", "接口捕获已开启：请在 Chrome 选课页点击一次目标课程的「选课」（即使满员也会自动录制）。")
        else:
            self._log("INFO", "接口捕获已关闭。")

    def start_monitoring(self, config: AppConfig) -> None:
        self._submit(self._async_start_monitoring(config))

    def stop_monitoring(self) -> None:
        self._submit(self._async_stop_monitoring("用户手动停止"))

    def shutdown(self) -> None:
        try:
            fut = self._submit(self._async_shutdown())
            fut.result(timeout=6.0)
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass

    # ----------------- 浏览器启动与页面监听 -----------------

    async def _async_launch_browser(self, url: str, browser: str = "chrome") -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            self._log("ERROR", "未检测到 playwright 库！请先双击运行目录中的「安装依赖.bat」。")
            self.cb.on_alert_popup("缺少依赖", "请先双击运行「安装依赖.bat」（或执行 pip install playwright）。")
            return

        # 如果已有存活的浏览器上下文，直接跳转新 URL
        if self._context is not None and self._get_live_pages():
            await self._async_open_url(url)
            return

        await self._close_browser_quietly()
        self._log("INFO", f"正在启动本地 {browser.upper()} 浏览器...")

        try:
            self._playwright = await async_playwright().start()
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            user_data_dir = str(self.profile_dir / f"profile_{browser}")

            launch_kwargs: Dict[str, Any] = {
                "user_data_dir": user_data_dir,
                "headless": False,
                "viewport": None,
                "args": [
                    "--start-maximized",
                    "--disable-blink-features=AutomationControlled",
                ],
            }

            exe_path = find_browser_executable(browser)
            if exe_path:
                launch_kwargs["executable_path"] = exe_path
                self._log("INFO", f"使用本机浏览器：{exe_path}")
            else:
                launch_kwargs["channel"] = browser

            try:
                self._context = await self._playwright.chromium.launch_persistent_context(**launch_kwargs)
            except Exception as first_err:
                # 兜底尝试另一种已安装浏览器（如 Chrome 失败则尝试 Edge）
                alt = "msedge" if browser == "chrome" else "chrome"
                alt_exe = find_browser_executable(alt)
                if alt_exe:
                    self._log("WARN", f"启动 {browser} 失败（{first_err}），自动尝试 {alt}...")
                    launch_kwargs.pop("channel", None)
                    launch_kwargs["executable_path"] = alt_exe
                    self._context = await self._playwright.chromium.launch_persistent_context(**launch_kwargs)
                else:
                    raise

            self._context.on("page", lambda p: asyncio.create_task(self._attach_page(p)))
            self._context.on("close", self._on_context_closed)

            for p in self._context.pages:
                await self._attach_page(p)

            page = self._context.pages[0] if self._context.pages else await self._context.new_page()
            await self._attach_page(page)

            self.cb.on_browser_state(True, f"已连接 {browser.upper()}（等待你手动登录）")
            self._log("SUCCESS", f"浏览器已启动，正在打开：{url}")
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            self._log("ERROR", f"启动浏览器失败：{exc}")
            self.cb.on_browser_state(False, "未连接浏览器")
            await self._close_browser_quietly()

    async def _async_open_url(self, url: str) -> None:
        live_pages = self._get_live_pages()
        if not live_pages:
            self._log("WARN", "浏览器尚未启动，请先点击「启动 Chrome」。")
            return
        try:
            page = live_pages[-1]
            await page.bring_to_front()
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            self._log("INFO", f"已打开页面：{url}")
        except Exception as exc:
            self._log("ERROR", f"打开页面失败：{exc}")

    def _on_context_closed(self) -> None:
        self._context = None
        self._pages.clear()
        self._attached_page_ids.clear()
        self.cb.on_browser_state(False, "浏览器已关闭")
        self._log("WARN", "检测到 Chrome 窗口已关闭。")
        if self._stop_monitor_event and not self._stop_monitor_event.is_set():
            self._stop_monitor_event.set()

    def _get_live_pages(self) -> List[Any]:
        if self._context is None:
            return []
        try:
            return [p for p in self._context.pages if not p.is_closed()]
        except Exception:
            return []

    async def _attach_page(self, page: Any) -> None:
        pid = id(page)
        if pid in self._attached_page_ids:
            return
        self._attached_page_ids.add(pid)
        self._pages.append(page)

        page.on("request", lambda req: self._on_request(req))
        page.on("dialog", lambda dlg: asyncio.create_task(self._on_dialog(dlg)))

    async def _on_dialog(self, dialog: Any) -> None:
        msg = dialog.message or ""
        dtype = dialog.type or ""
        if self._auto_accept_dialogs:
            self._dialog_messages.append(msg)
            self._log("INFO", f"自动确认浏览器弹窗 [{dtype}]：{msg}")
            try:
                await dialog.accept()
            except Exception:
                pass
        else:
            # 非自动监控阶段不干扰用户手动操作；仅在捕获模式下做记录
            if self._capture_enabled and msg:
                self._log("CAPTURE", f"页面提示弹窗：{msg}")
            try:
                await dialog.accept()
            except Exception:
                pass

    def _on_request(self, request: Any) -> None:
        if not self._capture_enabled:
            return

        url: str = request.url or ""
        url_lower = url.lower()
        resource_type: str = (request.resource_type or "").lower()

        if any(ign in url_lower for ign in _IGNORE_URL_HINTS):
            return

        is_xhr_or_fetch = resource_type in ("xhr", "fetch")
        matches_qz_hint = any(hint in url_lower for hint in _QZ_SELECT_URL_HINTS)

        if self._capture_all_xhr:
            if not (is_xhr_or_fetch or matches_qz_hint):
                return
        else:
            if not matches_qz_hint:
                return
            # 过滤非动作型的普通页面框架加载（如纯 xsxkkcIndex）
            if url_lower.endswith("xsxkkcindex") or url_lower.endswith("/jsxsd/"):
                return

        # 1.5 秒内去重
        method = (request.method or "GET").upper()
        post_data = request.post_data
        dedup_key = f"{method}|{url}|{post_data or ''}"
        now = time.monotonic()
        if now - self._recent_captures.get(dedup_key, 0.0) < 1.5:
            return
        self._recent_captures[dedup_key] = now

        headers = request.headers or {}
        extra_headers: Dict[str, str] = {}
        if headers.get("x-requested-with"):
            extra_headers["X-Requested-With"] = headers["x-requested-with"]

        captured = CapturedRequest(
            url=url,
            method=method,
            post_data=post_data,
            content_type=headers.get("content-type", ""),
            referer=headers.get("referer", ""),
            extra_headers=extra_headers,
        )

        suggested = self._suggest_name_from_request(url, post_data)
        self._log("CAPTURE", f"捕获到选课请求：{method} {url}")
        SoundNotifier.play_capture()
        try:
            self.cb.on_capture_candidate(captured, suggested)
        except Exception:
            pass

    @staticmethod
    def _suggest_name_from_request(url: str, post_data: Optional[str]) -> str:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if post_data and "=" in post_data and not post_data.strip().startswith("{"):
            for k, v in parse_qs(post_data).items():
                qs.setdefault(k, v)
        for key in ("kcmc", "kcxx", "jx0404id", "jxbid", "kcid", "kch"):
            vals = qs.get(key)
            if vals and vals[0].strip():
                return f"课程({key}={vals[0].strip()})"
        tail = parsed.path.rstrip("/").split("/")[-1] or "选课请求"
        return f"捕获接口-{tail}"

    # ----------------- 优先级捡漏监控主循环 -----------------

    async def _async_start_monitoring(self, config: AppConfig) -> None:
        if self._monitor_task and not self._monitor_task.done():
            self._log("WARN", "监控已在运行中。")
            return

        live_pages = self._get_live_pages()
        if not live_pages or self._context is None:
            self._log("ERROR", "请先启动 Chrome 并手动登录教务系统，再开始蹲课。")
            self.cb.on_monitor_state(False, "浏览器未启动")
            return

        active_tasks = [t for t in config.tasks if t.enabled]
        if not active_tasks:
            self._log("WARN", "当前没有启用的目标课程，请先捕获接口或添加关键词任务。")
            self.cb.on_monitor_state(False, "无启用任务")
            return

        # 监控时自动关闭捕获，防止自己发出的请求又触发捕获弹窗
        if self._capture_enabled:
            self._capture_enabled = False

        self._stop_monitor_event = asyncio.Event()
        self._auto_accept_dialogs = True
        if config.prevent_sleep:
            self._anti_sleep.enable()
            self._log("INFO", "已启用 Windows 防休眠保护（挂机期间不会自动休眠）。")

        self.cb.on_monitor_state(True, "蹲课监控中...")
        self._monitor_task = asyncio.create_task(self._monitor_loop(config))

    async def _async_stop_monitoring(self, reason: str) -> None:
        if self._stop_monitor_event is not None:
            self._stop_monitor_event.set()
        if self._monitor_task is not None and not self._monitor_task.done():
            try:
                await asyncio.wait_for(self._monitor_task, timeout=4.0)
            except Exception:
                self._monitor_task.cancel()
        self._monitor_task = None
        self._auto_accept_dialogs = False
        self._anti_sleep.disable()
        self.cb.on_monitor_state(False, reason)
        self._log("INFO", f"监控已停止（{reason}）。")

    async def _sleep_interruptible(self, seconds: float) -> bool:
        """可被停止信号打断的休眠；返回 True 表示被要求停止。"""
        assert self._stop_monitor_event is not None
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self._stop_monitor_event.is_set():
                return True
            await asyncio.sleep(min(0.2, max(0.01, end - time.monotonic())))
        return self._stop_monitor_event.is_set()

    async def _monitor_loop(self, config: AppConfig) -> None:
        assert self._stop_monitor_event is not None
        stop_reason = "监控结束"

        try:
            # 按志愿组整理，组内严格按 priority 升序
            grouped: Dict[str, List[CourseTask]] = defaultdict(list)
            for t in config.tasks:
                if t.enabled:
                    t.status = "排队监控中"
                    t.last_message = ""
                    t.attempts = 0
                    self.cb.on_task_update(t)
                    grouped[t.group].append(t)

            for grp in grouped:
                grouped[grp].sort(key=lambda x: x.priority)

            completed_groups: Set[str] = set()
            stopped_tasks: Set[str] = set()
            round_no = 0
            base_interval = config.normalized_interval()
            jitter = config.normalized_jitter()

            self._log(
                "INFO",
                f"开始蹲课！共 {len(grouped)} 个志愿组，刷新间隔 {base_interval:.1f}s ± {jitter:.1f}s，策略：{config.stop_policy}",
            )

            while not self._stop_monitor_event.is_set():
                if self._context is None or not self._get_live_pages():
                    stop_reason = "浏览器窗口已关闭"
                    break

                round_no += 1
                any_remaining_work = False
                extra_backoff = 0.0
                dom_refreshed_this_round = False

                for group_name, tasks in grouped.items():
                    if self._stop_monitor_event.is_set():
                        break
                    if group_name in completed_groups:
                        continue

                    pending_in_group = [t for t in tasks if t.id not in stopped_tasks]
                    if not pending_in_group:
                        completed_groups.add(group_name)
                        continue

                    any_remaining_work = True

                    for task in pending_in_group:
                        if self._stop_monitor_event.is_set():
                            break

                        task.attempts += 1
                        task.status = f"第{round_no}轮检测中"
                        self.cb.on_task_update(task)

                        if task.mode == "api":
                            outcome, msg = await self._execute_api_task(task, config.notify_only)
                        else:
                            outcome, msg, dom_refreshed_this_round = await self._execute_dom_task(
                                task,
                                notify_only=config.notify_only,
                                already_refreshed=dom_refreshed_this_round,
                            )

                        task.last_message = msg

                        if outcome in (ParseOutcome.SUCCESS, ParseOutcome.ALREADY_SELECTED):
                            task.status = "已抢到 ✓" if not config.notify_only else "发现余量 ✓"
                            self.cb.on_task_update(task)
                            stopped_tasks.add(task.id)
                            self._log("SUCCESS", f"【{task.group} P{task.priority}】{task.name} -> {msg}")

                            if config.sound_alert:
                                SoundNotifier.play_success()
                            self.cb.on_alert_popup(
                                "捡漏成功！" if not config.notify_only else "发现课程余量！",
                                f"志愿组：{task.group}（优先级 {task.priority}）\n课程：{task.name}\n详情：{msg}",
                            )

                            if config.stop_policy == "any_first":
                                stop_reason = f"已抢到「{task.name}」（任一成功即停）"
                                self._stop_monitor_event.set()
                                break
                            elif config.stop_policy == "group_first":
                                completed_groups.add(group_name)
                                for other in tasks:
                                    if other.id != task.id and other.id not in stopped_tasks:
                                        other.status = f"同组已抢到(停止)"
                                        other.last_message = f"同组「{task.name}」已成功，跳过低优先级"
                                        stopped_tasks.add(other.id)
                                        self.cb.on_task_update(other)
                                self._log("SUCCESS", f"志愿组「{group_name}」已达成目标，自动停止该组其他备选志愿。")
                                break

                        elif outcome == ParseOutcome.SESSION_EXPIRED:
                            task.status = "登录失效(已暂停)"
                            self.cb.on_task_update(task)
                            self._log("ERROR", f"检测到登录态失效：{msg}。已自动暂停，请在 Chrome 重新登录！")
                            if config.sound_alert:
                                SoundNotifier.play_warning()
                            self.cb.on_alert_popup("登录已失效", f"{msg}\n\n请在 Chrome 重新登录教务系统后再点击「开始蹲课捡漏」。")
                            stop_reason = "登录失效，等待重新登录"
                            self._stop_monitor_event.set()
                            break

                        elif outcome == ParseOutcome.CONFLICT_STOP:
                            task.status = "已停用(冲突/限制)"
                            stopped_tasks.add(task.id)
                            self.cb.on_task_update(task)
                            self._log("WARN", f"【{task.group} P{task.priority}】{task.name} 不可选并已跳过：{msg}")

                        elif outcome == ParseOutcome.RATE_LIMITED:
                            task.status = "服务器繁忙(退避中)"
                            self.cb.on_task_update(task)
                            extra_backoff = max(extra_backoff, random.uniform(6.0, 10.0))
                            self._log("WARN", f"服务器繁忙/限流（{msg}），本轮结束后自动额外等待 {extra_backoff:.1f}s。")

                        else:
                            task.status = f"蹲守中(第{task.attempts}次)"
                            self.cb.on_task_update(task)
                            self._log("INFO", f"[第{round_no}轮] {task.group} P{task.priority} {task.name}：{msg}")

                        # 同一轮内不同志愿之间保持礼貌微间隔
                        if await self._sleep_interruptible(random.uniform(0.35, 0.7)):
                            break

                # 检查是否所有志愿组都已完成
                all_done = all(
                    (g in completed_groups) or all(t.id in stopped_tasks for t in ts)
                    for g, ts in grouped.items()
                )
                if not any_remaining_work or all_done:
                    stop_reason = "全部目标志愿组已完成"
                    break

                if self._stop_monitor_event.is_set():
                    break

                wait_sec = max(2.0, base_interval + random.uniform(-jitter, jitter) + extra_backoff)
                if await self._sleep_interruptible(wait_sec):
                    stop_reason = "用户手动停止"
                    break

        except asyncio.CancelledError:
            stop_reason = "任务已取消"
        except Exception as exc:
            stop_reason = f"运行异常：{exc}"
            self._log("ERROR", f"监控循环出现异常：{exc}")
        finally:
            self._auto_accept_dialogs = False
            self._anti_sleep.disable()
            self.cb.on_monitor_state(False, stop_reason)

    # ----------------- 模式一：捕获接口直连 -----------------

    async def _execute_api_task(self, task: CourseTask, notify_only: bool) -> Tuple[ParseOutcome, str]:
        if task.captured is None:
            return ParseOutcome.CONFLICT_STOP, "缺少捕获的请求信息"
        if notify_only:
            return ParseOutcome.CONFLICT_STOP, "「仅提醒不自动提交」仅适用于页面表格关键词模式；接口模式会直接尝试提交选课"

        req = task.captured
        headers: Dict[str, str] = {"X-Requested-With": "XMLHttpRequest"}
        headers.update(req.extra_headers)
        if req.referer:
            headers["Referer"] = req.referer
        if req.content_type:
            headers["Content-Type"] = req.content_type

        try:
            kwargs: Dict[str, Any] = {
                "method": req.method.upper(),
                "headers": headers,
                "timeout": 15000,
            }
            if req.post_data is not None and req.method.upper() not in ("GET", "HEAD"):
                kwargs["data"] = req.post_data

            resp = await self._context.request.fetch(req.url, **kwargs)
            status = resp.status
            final_url = resp.url
            try:
                body = await resp.text()
            except Exception:
                body = ""

            parsed = parse_course_response(body=body, status_code=status, final_url=final_url)
            return parsed.outcome, parsed.message
        except Exception as exc:
            return ParseOutcome.UNKNOWN_RETRY, f"网络请求异常：{exc}"

    # ----------------- 模式二：页面表格关键词监控（含强智 iframe 支持） -----------------

    async def _execute_dom_task(
        self,
        task: CourseTask,
        notify_only: bool,
        already_refreshed: bool,
    ) -> Tuple[ParseOutcome, str, bool]:
        if not task.keywords:
            return ParseOutcome.CONFLICT_STOP, "未设置匹配关键词", already_refreshed

        live_pages = self._get_live_pages()
        if not live_pages:
            return ParseOutcome.SESSION_EXPIRED, "未找到打开的浏览器标签页", already_refreshed

        # 优先在最新的标签页（强智点击进入选课通常会开新标签页）及其所有 iframe 中查找
        candidate_frames: List[Any] = []
        for page in reversed(live_pages):
            if any(k in (page.url or "").lower() for k in ("authserver", "cas/login", "logintoxk")):
                continue
            candidate_frames.extend(page.frames)

        if not candidate_frames:
            return ParseOutcome.SESSION_EXPIRED, "当前标签页处于登录页面，请重新登录并进入选课列表", already_refreshed

        # 本轮仅刷新一次「查询」按钮，减少重复请求
        refreshed = already_refreshed
        if not refreshed:
            q_text = task.query_button_text.strip() or "查询"
            for frame in candidate_frames:
                try:
                    clicked = await frame.evaluate(
                        """(btnText) => {
                            const els = Array.from(document.querySelectorAll('button, input[type="button"], input[type="submit"], a'));
                            for (const el of els) {
                                const txt = (el.innerText || el.value || '').trim();
                                if (txt === btnText || (txt.includes(btnText) && txt.length <= 6)) {
                                    if (el.offsetParent !== null) {
                                        el.click();
                                        return true;
                                    }
                                }
                            }
                            return false;
                        }""",
                        q_text,
                    )
                    if clicked:
                        refreshed = True
                        await asyncio.sleep(0.8)
                        break
                except Exception:
                    continue

        # 扫描所有 frame 中的表格，查找匹配全部关键词的行
        select_text = task.select_button_text.strip() or "选课"
        for frame in candidate_frames:
            try:
                scan_res = await frame.evaluate(
                    """({keywords, selectText}) => {
                        const tables = Array.from(document.querySelectorAll('table'));
                        for (const table of tables) {
                            const rows = Array.from(table.querySelectorAll('tr'));
                            if (rows.length < 2) continue;

                            // 识别“剩余量/余量”所在列索引
                            let remCol = -1;
                            const headerCells = Array.from(rows[0].querySelectorAll('th, td'));
                            headerCells.forEach((cell, idx) => {
                                const h = (cell.innerText || '').trim();
                                if (h.includes('剩余') || h.includes('余量') || h.includes('空余') || h.includes('可选')) {
                                    remCol = idx;
                                }
                            });

                            for (let r = 1; r < rows.length; r++) {
                                const tr = rows[r];
                                const rowText = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
                                if (!rowText) continue;
                                const allMatch = keywords.every(kw => rowText.includes(kw));
                                if (!allMatch) continue;

                                const cells = Array.from(tr.querySelectorAll('td'));
                                let remaining = null;
                                if (remCol >= 0 && remCol < cells.length) {
                                    const numMatch = (cells[remCol].innerText || '').match(/-?\\d+/);
                                    if (numMatch) remaining = parseInt(numMatch[0], 10);
                                }

                                // 查找该行里的“选课”按钮或链接
                                const actionEls = Array.from(tr.querySelectorAll('a, button, input[type="button"]'));
                                let hasSelectBtn = false;
                                for (const el of actionEls) {
                                    const txt = (el.innerText || el.value || '').trim();
                                    if (txt.includes(selectText)) {
                                        hasSelectBtn = true;
                                        break;
                                    }
                                }
                                const alreadyEnrolled = rowText.includes('已选') && !hasSelectBtn;
                                return {
                                    found: true,
                                    remaining,
                                    hasSelectBtn,
                                    alreadyEnrolled,
                                    rowText: rowText.slice(0, 120)
                                };
                            }
                        }
                        return { found: false };
                    }""",
                    {"keywords": task.keywords, "selectText": select_text},
                )

                if not scan_res or not scan_res.get("found"):
                    continue

                if scan_res.get("alreadyEnrolled"):
                    return ParseOutcome.ALREADY_SELECTED, "页面显示该课程已选中", refreshed

                remaining = scan_res.get("remaining")
                if remaining is not None and remaining <= 0:
                    return ParseOutcome.FULL_RETRY, f"当前剩余量：{remaining}（满员）", refreshed

                if remaining is not None and remaining > 0:
                    if notify_only:
                        return ParseOutcome.SUCCESS, f"检测到空余名额！剩余量：{remaining}", refreshed

                if not scan_res.get("hasSelectBtn"):
                    return ParseOutcome.FULL_RETRY, "匹配到课程行，但未出现可点击的选课按钮", refreshed

                # 发现余量（或无余量列但有选课按钮），自动点击选课！
                self._dialog_messages.clear()
                clicked_sel = await frame.evaluate(
                    """({keywords, selectText}) => {
                        const tables = Array.from(document.querySelectorAll('table'));
                        for (const table of tables) {
                            const rows = Array.from(table.querySelectorAll('tr'));
                            for (let r = 1; r < rows.length; r++) {
                                const tr = rows[r];
                                const rowText = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
                                if (!keywords.every(kw => rowText.includes(kw))) continue;
                                const actionEls = Array.from(tr.querySelectorAll('a, button, input[type="button"]'));
                                for (const el of actionEls) {
                                    const txt = (el.innerText || el.value || '').trim();
                                    if (txt.includes(selectText)) {
                                        el.click();
                                        return true;
                                    }
                                }
                            }
                        }
                        return false;
                    }""",
                    {"keywords": task.keywords, "selectText": select_text},
                )

                if not clicked_sel:
                    return ParseOutcome.FULL_RETRY, "尝试点击选课按钮未成功", refreshed

                await asyncio.sleep(1.0)
                if self._dialog_messages:
                    combined = " | ".join(self._dialog_messages)
                    parsed = parse_course_response(combined, status_code=200)
                    return parsed.outcome, parsed.message, refreshed

                return ParseOutcome.UNKNOWN_RETRY, "已点击选课按钮，等待下一轮确认结果", refreshed
            except Exception:
                continue

        return ParseOutcome.FULL_RETRY, "当前选课页未匹配到目标课程（请确认已打开对应选课分类页）", refreshed

    # ----------------- 清理与关闭 -----------------

    async def _close_browser_quietly(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        self._pages.clear()
        self._attached_page_ids.clear()

    async def _async_shutdown(self) -> None:
        if self._stop_monitor_event is not None:
            self._stop_monitor_event.set()
        if self._monitor_task is not None and not self._monitor_task.done():
            self._monitor_task.cancel()
        self._anti_sleep.disable()
        await self._close_browser_quietly()
