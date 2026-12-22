"""华东理工大学选课捡漏助手 - Windows 图形界面。"""

from __future__ import annotations

import ctypes
import datetime
import queue
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Dict, List, Optional, Tuple

from app.browser_engine import BrowserSnipeEngine, EngineCallbacks
from app.mock_server import LocalMockQzServer
from app.models import AppConfig, CapturedRequest, CourseTask, DEFAULT_ECUST_URL
from app.win_utils import SoundNotifier


POLICY_LABELS = {
    "group_first": "同组抢到即停（推荐）",
    "any_first": "任一抢到全部停止",
    "all": "全部志愿抢完才停",
}
LABEL_TO_POLICY = {v: k for k, v in POLICY_LABELS.items()}

BROWSER_LABELS = {
    "chrome": "Google Chrome（默认）",
    "msedge": "Microsoft Edge",
}
LABEL_TO_BROWSER = {v: k for k, v in BROWSER_LABELS.items()}


class TaskDialog(tk.Toplevel):
    """添加/编辑课程监控任务的弹窗。"""

    def __init__(
        self,
        parent: tk.Tk,
        title: str,
        initial: Optional[CourseTask] = None,
        captured: Optional[CapturedRequest] = None,
        default_group: str = "第1组",
        default_priority: int = 1,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.result: Optional[CourseTask] = None
        self._initial = initial
        self._captured = captured or (initial.captured if initial else None)
        is_api = self._captured is not None or (initial is not None and initial.mode == "api")
        self._mode = "api" if is_api else "dom"

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        row = 0
        ttk.Label(frame, text="任务模式：").grid(row=row, column=0, sticky="w", pady=4)
        mode_text = "接口捕获直连（推荐，速度快）" if self._mode == "api" else "页面表格关键词监控（备用）"
        ttk.Label(frame, text=mode_text, foreground="#0f766e", font=("Microsoft YaHei UI", 9, "bold")).grid(
            row=row, column=1, sticky="w", pady=4
        )
        row += 1

        ttk.Label(frame, text="课程名称/备注：").grid(row=row, column=0, sticky="w", pady=4)
        self.var_name = tk.StringVar(value=initial.name if initial else "")
        ttk.Entry(frame, textvariable=self.var_name, width=38).grid(row=row, column=1, sticky="ew", pady=4)
        row += 1

        ttk.Label(frame, text="志愿组（同组互斥）：").grid(row=row, column=0, sticky="w", pady=4)
        self.var_group = tk.StringVar(value=initial.group if initial else default_group)
        ttk.Entry(frame, textvariable=self.var_group, width=20).grid(row=row, column=1, sticky="w", pady=4)
        row += 1

        ttk.Label(frame, text="组内优先级（1最高）：").grid(row=row, column=0, sticky="w", pady=4)
        self.var_priority = tk.IntVar(value=initial.priority if initial else default_priority)
        ttk.Spinbox(frame, from_=1, to=99, textvariable=self.var_priority, width=8).grid(row=row, column=1, sticky="w", pady=4)
        row += 1

        if self._mode == "api" and self._captured is not None:
            ttk.Label(frame, text="捕获的接口：").grid(row=row, column=0, sticky="nw", pady=4)
            info = f"{self._captured.method} {self._captured.url}"
            if self._captured.post_data:
                info += f"\nPOST: {self._captured.post_data[:120]}"
            lbl = ttk.Label(frame, text=info, wraplength=340, foreground="#334155")
            lbl.grid(row=row, column=1, sticky="w", pady=4)
            row += 1
        else:
            ttk.Label(frame, text="匹配关键词（逗号分隔）：").grid(row=row, column=0, sticky="w", pady=4)
            kw_str = ", ".join(initial.keywords) if initial else ""
            self.var_keywords = tk.StringVar(value=kw_str)
            ttk.Entry(frame, textvariable=self.var_keywords, width=38).grid(row=row, column=1, sticky="ew", pady=4)
            row += 1

            ttk.Label(frame, text="提示：").grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(
                frame,
                text="同一行同时包含所有关键词才算匹配，例如：乒乓球, 张老师",
                foreground="#64748b",
            ).grid(row=row, column=1, sticky="w", pady=2)
            row += 1

            ttk.Label(frame, text="刷新/查询按钮文字：").grid(row=row, column=0, sticky="w", pady=4)
            self.var_query_btn = tk.StringVar(value=initial.query_button_text if initial else "查询")
            ttk.Entry(frame, textvariable=self.var_query_btn, width=16).grid(row=row, column=1, sticky="w", pady=4)
            row += 1

            ttk.Label(frame, text="选课按钮文字：").grid(row=row, column=0, sticky="w", pady=4)
            self.var_select_btn = tk.StringVar(value=initial.select_button_text if initial else "选课")
            ttk.Entry(frame, textvariable=self.var_select_btn, width=16).grid(row=row, column=1, sticky="w", pady=4)
            row += 1

        btns = ttk.Frame(frame)
        btns.grid(row=row, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="保存志愿", command=self._on_ok).pack(side="right")

        self.bind("<Return>", lambda _e: self._on_ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.update_idletasks()
        self._center_on_parent(parent)

    def _center_on_parent(self, parent: tk.Tk) -> None:
        px = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")

    def _on_ok(self) -> None:
        name = self.var_name.get().strip()
        group = self.var_group.get().strip() or "第1组"
        try:
            priority = max(1, int(self.var_priority.get()))
        except Exception:
            priority = 1

        if not name:
            messagebox.showwarning("提示", "请填写课程名称或备注（方便区分志愿）。", parent=self)
            return

        if self._mode == "api":
            task = CourseTask(
                id=self._initial.id if self._initial else CourseTask().id,
                name=name,
                group=group,
                priority=priority,
                mode="api",
                enabled=self._initial.enabled if self._initial else True,
                captured=self._captured,
            )
        else:
            raw_kw = self.var_keywords.get().replace("，", ",")
            keywords = [k.strip() for k in raw_kw.split(",") if k.strip()]
            if not keywords:
                messagebox.showwarning("提示", "请至少填写一个关键词（例如：课程名 或 教师名）。", parent=self)
                return
            task = CourseTask(
                id=self._initial.id if self._initial else CourseTask().id,
                name=name,
                group=group,
                priority=priority,
                mode="dom",
                enabled=self._initial.enabled if self._initial else True,
                keywords=keywords,
                query_button_text=self.var_query_btn.get().strip() or "查询",
                select_button_text=self.var_select_btn.get().strip() or "选课",
            )

        self.result = task
        self.destroy()


class CourseHelperApp:
    """主窗口控制器。"""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.config_path = base_dir / "config.json"
        self.logs_dir = base_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.config = AppConfig.load(self.config_path)
        self.mock_server = LocalMockQzServer()
        self._ui_queue: queue.Queue[Tuple[str, Any]] = queue.Queue()
        self._is_monitoring = False
        self._capture_on = False
        self._browser_connected = False

        # Windows 高 DPI 清晰渲染
        if sys.platform == "win32":
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

        self.root = tk.Tk()
        self.root.title("华东理工大学选课捡漏助手（强智教务 · Chrome 联动版）")
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win_w = min(1160, max(900, int(sw * 0.82)))
        win_h = min(840, max(680, int(sh * 0.85)))
        pos_x = max(0, (sw - win_w) // 2)
        pos_y = max(0, (sh - win_h) // 2 - 20)
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self.root.minsize(820, 620)

        self._setup_style()
        self._build_ui()

        callbacks = EngineCallbacks(
            on_log=lambda lvl, msg: self._ui_queue.put(("log", (lvl, msg))),
            on_browser_state=lambda ok, txt: self._ui_queue.put(("browser_state", (ok, txt))),
            on_capture_candidate=lambda req, name: self._ui_queue.put(("capture", (req, name))),
            on_task_update=lambda task: self._ui_queue.put(("task_update", task)),
            on_monitor_state=lambda running, reason: self._ui_queue.put(("monitor_state", (running, reason))),
            on_alert_popup=lambda title, msg: self._ui_queue.put(("popup", (title, msg))),
        )
        self.engine = BrowserSnipeEngine(profile_dir=base_dir / "browser_profile", callbacks=callbacks)

        self._refresh_tree()
        self._append_log("INFO", "软件已就绪。默认入口为华东理工大学教务系统，且默认使用 Google Chrome。")
        self._append_log("INFO", "如果现在选课未开放，可点击上方「开启本地模拟演练」在 Chrome 中提前完整测试流程。")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll_ui_queue)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
        default_font = ("Microsoft YaHei UI", 9)
        self.root.option_add("*Font", default_font)
        style.configure("Treeview", rowheight=26, font=("Microsoft YaHei UI", 9))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)

        # ---------------- 1. 顶部浏览器与入口控制栏 ----------------
        top_box = ttk.LabelFrame(main, text="第一步：启动 Chrome 并手动登录教务系统（不保存密码，兼容统一身份认证/验证码）", padding=8)
        top_box.pack(fill="x", pady=(0, 6))

        row1 = ttk.Frame(top_box)
        row1.pack(fill="x")

        ttk.Label(row1, text="浏览器：").pack(side="left")
        self.var_browser = tk.StringVar(value=BROWSER_LABELS.get(self.config.browser, BROWSER_LABELS["chrome"]))
        cmb_browser = ttk.Combobox(
            row1,
            textvariable=self.var_browser,
            values=list(BROWSER_LABELS.values()),
            state="readonly",
            width=18,
        )
        cmb_browser.pack(side="left", padx=(2, 10))

        ttk.Label(row1, text="教务入口：").pack(side="left")
        self.var_url = tk.StringVar(value=self.config.target_url)
        ttk.Entry(row1, textvariable=self.var_url, width=32).pack(side="left", fill="x", expand=True, padx=(2, 0))

        row1_btns = ttk.Frame(top_box)
        row1_btns.pack(fill="x", pady=(6, 0))

        tk.Button(
            row1_btns,
            text="启动 Chrome 打开教务",
            bg="#1d4ed8",
            fg="white",
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._on_launch_real,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            row1_btns,
            text="开启本地模拟演练",
            bg="#d97706",
            fg="white",
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._on_launch_mock,
        ).pack(side="left", padx=(0, 6))

        ttk.Button(row1_btns, text="测试报警音", command=SoundNotifier.play_success).pack(side="left", padx=(0, 6))
        ttk.Button(row1_btns, text="使用指引", command=self._show_guide).pack(side="left")

        self.lbl_monitor_state = ttk.Label(row1_btns, text="● 监控状态：待机", foreground="#475569")
        self.lbl_monitor_state.pack(side="right")

        row2 = ttk.Frame(top_box)
        row2.pack(fill="x", pady=(4, 0))
        self.lbl_browser_state = ttk.Label(row2, text="● 浏览器状态：未启动", foreground="#64748b")
        self.lbl_browser_state.pack(side="left")

        # ---------------- 2. 中部志愿优先级列表 ----------------
        mid_box = ttk.LabelFrame(main, text="第二步：添加蹲课志愿并排好优先级（同组按 P1->P2->P3 检测，抢到高优先级自动停备选）", padding=8)
        mid_box.pack(fill="both", expand=True, pady=(0, 6))

        toolbar1 = ttk.Frame(mid_box)
        toolbar1.pack(fill="x", pady=(0, 4))

        self.btn_capture = tk.Button(
            toolbar1,
            text="● 开启接口捕获（推荐）",
            bg="#0f766e",
            fg="white",
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._on_toggle_capture,
        )
        self.btn_capture.pack(side="left", padx=(0, 8))

        self.var_capture_all = tk.BooleanVar(value=self.config.capture_all_xhr)
        ttk.Checkbutton(
            toolbar1,
            text="捕获全部异步请求(备用)",
            variable=self.var_capture_all,
            command=self._on_capture_all_changed,
        ).pack(side="left", padx=(0, 10))

        ttk.Button(toolbar1, text="+ 添加页面关键词监控", command=self._on_add_dom_task).pack(side="left")

        toolbar2 = ttk.Frame(mid_box)
        toolbar2.pack(fill="x", pady=(0, 6))
        ttk.Button(toolbar2, text="编辑", command=self._on_edit_task).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar2, text="启用/停用", command=self._on_toggle_task_enabled).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar2, text="优先级上移 ↑", command=lambda: self._on_shift_priority(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(toolbar2, text="优先级下移 ↓", command=lambda: self._on_shift_priority(1)).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar2, text="删除选中", command=self._on_delete_task).pack(side="right")

        cols = ("enabled", "group", "priority", "name", "mode", "summary", "status", "message")
        tree_wrap = ttk.Frame(mid_box)
        tree_wrap.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse", height=5)
        headings = {
            "enabled": ("启用", 44, "center"),
            "group": ("志愿组", 66, "center"),
            "priority": ("优先级", 54, "center"),
            "name": ("课程名称/备注", 150, "w"),
            "mode": ("模式", 68, "center"),
            "summary": ("捕获接口 / 匹配关键词", 190, "w"),
            "status": ("当前状态", 110, "center"),
            "message": ("最新教务反馈", 180, "w"),
        }
        for col, (text, width, anchor) in headings.items():
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, minwidth=40, anchor=anchor)

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self._on_edit_task())

        # ---------------- 3. 第三步：策略参数与开始监控 ----------------
        ctrl_box = ttk.LabelFrame(main, text="第三步：设置安全间隔与停止策略，开始挂机捡漏", padding=8)
        ctrl_box.pack(fill="x", pady=(0, 6))

        c_row1 = ttk.Frame(ctrl_box)
        c_row1.pack(fill="x")

        ttk.Label(c_row1, text="间隔(秒≥2)：").pack(side="left")
        self.var_interval = tk.DoubleVar(value=self.config.normalized_interval())
        ttk.Spinbox(c_row1, from_=2.0, to=60.0, increment=0.5, textvariable=self.var_interval, width=5).pack(
            side="left", padx=(2, 8)
        )

        ttk.Label(c_row1, text="抖动(±秒)：").pack(side="left")
        self.var_jitter = tk.DoubleVar(value=self.config.normalized_jitter())
        ttk.Spinbox(c_row1, from_=0.0, to=5.0, increment=0.5, textvariable=self.var_jitter, width=4).pack(
            side="left", padx=(2, 10)
        )

        ttk.Label(c_row1, text="停止策略：").pack(side="left")
        self.var_policy = tk.StringVar(value=POLICY_LABELS.get(self.config.stop_policy, POLICY_LABELS["group_first"]))
        ttk.Combobox(
            c_row1,
            textvariable=self.var_policy,
            values=list(POLICY_LABELS.values()),
            state="readonly",
            width=22,
        ).pack(side="left", padx=(2, 8))

        self.btn_monitor = tk.Button(
            c_row1,
            text="▶ 开始蹲课捡漏",
            bg="#16a34a",
            fg="white",
            font=("Microsoft YaHei UI", 10, "bold"),
            relief="flat",
            padx=14,
            pady=4,
            cursor="hand2",
            command=self._on_toggle_monitor,
        )
        self.btn_monitor.pack(side="right")

        c_row2 = ttk.Frame(ctrl_box)
        c_row2.pack(fill="x", pady=(6, 0))
        self.var_prevent_sleep = tk.BooleanVar(value=self.config.prevent_sleep)
        ttk.Checkbutton(c_row2, text="挂机防休眠", variable=self.var_prevent_sleep).pack(side="left", padx=(0, 10))

        self.var_sound = tk.BooleanVar(value=self.config.sound_alert)
        ttk.Checkbutton(c_row2, text="成功/失效声音报警", variable=self.var_sound).pack(side="left", padx=(0, 10))

        self.var_notify_only = tk.BooleanVar(value=self.config.notify_only)
        ttk.Checkbutton(c_row2, text="仅提醒不自动提交(页面模式)", variable=self.var_notify_only).pack(side="left")

        ttk.Button(c_row2, text="保存配置", command=self._save_config_with_tip).pack(side="right")

        # ---------------- 4. 实时日志面板 ----------------
        log_box = ttk.LabelFrame(main, text="运行日志（自动保存到 logs/ 目录）", padding=6)
        log_box.pack(fill="both", expand=False)

        log_head = ttk.Frame(log_box)
        log_head.pack(fill="x", pady=(0, 4))
        ttk.Label(
            log_head,
            text="安全提示：建议间隔 3~5 秒，避免高频刷新触发风控；登录失效会自动暂停报警。",
            foreground="#64748b",
        ).pack(side="left")
        ttk.Button(log_head, text="清空日志", command=self._clear_log).pack(side="right")

        log_wrap = ttk.Frame(log_box)
        log_wrap.pack(fill="both", expand=True)
        self.txt_log = tk.Text(
            log_wrap,
            height=5,
            bg="#0f172a",
            fg="#e2e8f0",
            font=("Consolas", 9),
            state="disabled",
            wrap="word",
        )
        lscroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=lscroll.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        lscroll.pack(side="right", fill="y")

        self.txt_log.tag_configure("INFO", foreground="#cbd5e1")
        self.txt_log.tag_configure("CAPTURE", foreground="#38bdf8")
        self.txt_log.tag_configure("SUCCESS", foreground="#4ade80")
        self.txt_log.tag_configure("WARN", foreground="#fbbf24")
        self.txt_log.tag_configure("ERROR", foreground="#f87171")

    # ----------------- 事件处理 -----------------

    def _sync_config_from_ui(self) -> AppConfig:
        self.config.target_url = self.var_url.get().strip() or DEFAULT_ECUST_URL
        self.config.browser = LABEL_TO_BROWSER.get(self.var_browser.get(), "chrome")
        try:
            self.config.interval_seconds = max(2.0, float(self.var_interval.get()))
        except Exception:
            self.config.interval_seconds = 4.0
        try:
            self.config.jitter_seconds = max(0.0, float(self.var_jitter.get()))
        except Exception:
            self.config.jitter_seconds = 1.0
        self.config.stop_policy = LABEL_TO_POLICY.get(self.var_policy.get(), "group_first")
        self.config.prevent_sleep = bool(self.var_prevent_sleep.get())
        self.config.sound_alert = bool(self.var_sound.get())
        self.config.notify_only = bool(self.var_notify_only.get())
        self.config.capture_all_xhr = bool(self.var_capture_all.get())
        return self.config

    def _save_config_quietly(self) -> None:
        self._sync_config_from_ui().save(self.config_path)

    def _save_config_with_tip(self) -> None:
        self._save_config_quietly()
        self._append_log("SUCCESS", f"配置已保存到 {self.config_path}")

    def _on_launch_real(self) -> None:
        cfg = self._sync_config_from_ui()
        self.engine.launch_browser(cfg.target_url, cfg.browser)

    def _on_launch_mock(self) -> None:
        cfg = self._sync_config_from_ui()
        mock_url = self.mock_server.start()
        self._append_log("INFO", f"本地强智模拟选课服务器已启动：{mock_url}")
        self.engine.launch_browser(mock_url, cfg.browser)

        if not self.config.tasks:
            add_demo = messagebox.askyesno(
                "本地模拟演练",
                "已在 Chrome 打开本地强智模拟选课页！\n\n"
                "是否自动添加一组「页面关键词监控」演练任务（第1组：P1 乒乓球-张老师，P2 羽毛球-李老师）？\n"
                "（你也可以选「否」，然后点击「开启接口捕获」自己去网页里点选课录制接口。）",
            )
            if add_demo:
                self.config.tasks.extend(
                    [
                        CourseTask(
                            name="大学体育（乒乓球）-张老师",
                            group="第1组",
                            priority=1,
                            mode="dom",
                            keywords=["乒乓球", "张老师"],
                        ),
                        CourseTask(
                            name="大学体育（羽毛球）-李老师",
                            group="第1组",
                            priority=2,
                            mode="dom",
                            keywords=["羽毛球", "李老师"],
                        ),
                    ]
                )
                self._refresh_tree()
                self._append_log("SUCCESS", "已导入演练志愿：第1组 P1 乒乓球(张老师) / P2 羽毛球(李老师)。点「开始蹲课捡漏」后在网页顶部点释放余量即可体验！")

    def _on_toggle_capture(self) -> None:
        if self._is_monitoring:
            messagebox.showinfo("提示", "请先停止监控，再开启接口捕获。")
            return
        if not self._browser_connected:
            messagebox.showwarning("提示", "请先点击「启动 Chrome 打开教务」（或本地模拟演练）。")
            return
        self._capture_on = not self._capture_on
        self.engine.set_capture_mode(self._capture_on, bool(self.var_capture_all.get()))
        self._update_capture_button()

    def _on_capture_all_changed(self) -> None:
        if self._capture_on:
            self.engine.set_capture_mode(True, bool(self.var_capture_all.get()))

    def _update_capture_button(self) -> None:
        if self._capture_on:
            self.btn_capture.configure(text="■ 停止接口捕获（监听中...）", bg="#dc2626")
        else:
            self.btn_capture.configure(text="● 开启接口捕获（推荐）", bg="#0f766e")

    def _next_default_group_priority(self) -> Tuple[str, int]:
        if not self.config.tasks:
            return "第1组", 1
        last_group = self.config.tasks[-1].group
        same_group = [t.priority for t in self.config.tasks if t.group == last_group]
        return last_group, (max(same_group) + 1 if same_group else 1)

    def _on_add_dom_task(self) -> None:
        grp, pri = self._next_default_group_priority()
        dlg = TaskDialog(self.root, "添加页面关键词监控志愿", default_group=grp, default_priority=pri)
        self.root.wait_window(dlg)
        if dlg.result is not None:
            self.config.tasks.append(dlg.result)
            self._sort_tasks()
            self._refresh_tree()
            self._save_config_quietly()
            self._append_log("INFO", f"已添加志愿：【{dlg.result.group} P{dlg.result.priority}】{dlg.result.name}")

    def _get_selected_task(self) -> Optional[CourseTask]:
        sel = self.tree.selection()
        if not sel:
            return None
        tid = sel[0]
        for t in self.config.tasks:
            if t.id == tid:
                return t
        return None

    def _on_edit_task(self) -> None:
        task = self._get_selected_task()
        if not task:
            return
        dlg = TaskDialog(self.root, "编辑选课志愿", initial=task)
        self.root.wait_window(dlg)
        if dlg.result is not None:
            for idx, existing in enumerate(self.config.tasks):
                if existing.id == task.id:
                    self.config.tasks[idx] = dlg.result
                    break
            self._sort_tasks()
            self._refresh_tree()
            self._save_config_quietly()

    def _on_toggle_task_enabled(self) -> None:
        task = self._get_selected_task()
        if not task:
            return
        task.enabled = not task.enabled
        self._refresh_tree()
        self._save_config_quietly()

    def _on_shift_priority(self, delta: int) -> None:
        task = self._get_selected_task()
        if not task:
            return
        task.priority = max(1, task.priority + delta)
        self._sort_tasks()
        self._refresh_tree()
        self.tree.selection_set(task.id)
        self._save_config_quietly()

    def _on_delete_task(self) -> None:
        task = self._get_selected_task()
        if not task:
            return
        self.config.tasks = [t for t in self.config.tasks if t.id != task.id]
        self._refresh_tree()
        self._save_config_quietly()

    def _on_toggle_monitor(self) -> None:
        if self._is_monitoring:
            self.engine.stop_monitoring()
            return
        cfg = self._sync_config_from_ui()
        self._save_config_quietly()
        if self._capture_on:
            self._capture_on = False
            self._update_capture_button()
        self.engine.start_monitoring(cfg)

    def _sort_tasks(self) -> None:
        self.config.tasks.sort(key=lambda t: (t.group, t.priority))

    def _refresh_tree(self) -> None:
        selected = self.tree.selection()
        for item in self.tree.get_children():
            self.tree.delete(item)
        for t in self.config.tasks:
            mode_label = "接口直连" if t.mode == "api" else "页面监控"
            self.tree.insert(
                "",
                "end",
                iid=t.id,
                values=(
                    "✓" if t.enabled else "×",
                    t.group,
                    f"P{t.priority}",
                    t.name,
                    mode_label,
                    t.match_summary(),
                    t.status,
                    t.last_message,
                ),
            )
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])

    # ----------------- 引擎回调队列处理 -----------------

    def _poll_ui_queue(self) -> None:
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "log":
                    lvl, msg = payload
                    self._append_log(lvl, msg)
                elif kind == "browser_state":
                    connected, text = payload
                    self._browser_connected = connected
                    color = "#16a34a" if connected else "#64748b"
                    self.lbl_browser_state.configure(text=f"● 浏览器状态：{text}", foreground=color)
                elif kind == "monitor_state":
                    running, reason = payload
                    self._is_monitoring = running
                    if running:
                        self.btn_monitor.configure(text="■ 停止监控", bg="#dc2626")
                        self.lbl_monitor_state.configure(text=f"● 监控状态：{reason}", foreground="#16a34a")
                    else:
                        self.btn_monitor.configure(text="▶ 开始蹲课捡漏", bg="#16a34a")
                        self.lbl_monitor_state.configure(text=f"● 监控状态：待机（{reason}）", foreground="#475569")
                elif kind == "task_update":
                    task: CourseTask = payload
                    if self.tree.exists(task.id):
                        mode_label = "接口直连" if task.mode == "api" else "页面监控"
                        self.tree.item(
                            task.id,
                            values=(
                                "✓" if task.enabled else "×",
                                task.group,
                                f"P{task.priority}",
                                task.name,
                                mode_label,
                                task.match_summary(),
                                task.status,
                                task.last_message,
                            ),
                        )
                elif kind == "capture":
                    req, suggested_name = payload
                    self._handle_captured_request(req, suggested_name)
                elif kind == "popup":
                    title, msg = payload
                    self.root.lift()
                    messagebox.showinfo(title, msg, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_ui_queue)

    def _handle_captured_request(self, req: CapturedRequest, suggested_name: str) -> None:
        grp, pri = self._next_default_group_priority()
        self.root.lift()
        temp_task = CourseTask(name=suggested_name, group=grp, priority=pri, mode="api", captured=req)
        dlg = TaskDialog(
            self.root,
            "捕获到选课接口 — 确认加入蹲课志愿",
            initial=temp_task,
            captured=req,
            default_group=grp,
            default_priority=pri,
        )
        self.root.wait_window(dlg)
        if dlg.result is not None:
            self.config.tasks.append(dlg.result)
            self._sort_tasks()
            self._refresh_tree()
            self._save_config_quietly()
            self._append_log("SUCCESS", f"已保存捕获接口：【{dlg.result.group} P{dlg.result.priority}】{dlg.result.name}")

    def _append_log(self, level: str, message: str) -> None:
        now = datetime.datetime.now()
        ts = now.strftime("%H:%M:%S")
        line = f"[{ts}] [{level}] {message}\n"

        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", line, level)
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

        try:
            log_file = self.logs_dir / f"run_{now.strftime('%Y%m%d')}.log"
            with log_file.open("a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _show_guide(self) -> None:
        guide = (
            "【华东理工大学（强智教务）蹲课捡漏 4 步指南】\n\n"
            "1. 点击「启动 Chrome 打开教务」，在弹出的 Chrome 中手动完成华理统一身份认证登录，并进入选课列表页。\n"
            "2. 添加你想蹲的课程志愿（两种方式任选其一）：\n"
            "   • 方式 A（推荐 · 接口捕获）：点击「开启接口捕获」，然后去 Chrome 里把你想蹲的几门满员课程逐个点一次「选课」。"
            "每次点击都会自动弹窗让你起名、选志愿组和优先级（如 第1组 P1、第1组 P2）。录制完后点「停止接口捕获」。\n"
            "   • 方式 B（备用 · 页面关键词）：点击「+ 添加页面关键词监控」，输入课程名和老师名（如：乒乓球, 张老师），"
            "软件会定时自动点页面的「查询」并识别余量 > 0 后自动点击「选课」。\n"
            "3. 确认停止策略为「同组抢到即停」：同一志愿组里会按 P1 -> P2 -> P3 顺序检测，抢到任意一门后会自动停止同组其他备选，并播放声音报警。\n"
            "4. 建议刷新间隔保持在 3~5 秒（自带随机抖动），开启「防休眠」后即可放心挂机！\n\n"
            "💡 选课未开放时，可随时点击「开启本地模拟演练」在 Chrome 中提前完整体验上述全部流程。"
        )
        messagebox.showinfo("使用指引", guide, parent=self.root)

    def _on_close(self) -> None:
        if self._is_monitoring:
            if not messagebox.askyesno("确认退出", "当前正在蹲课监控中，确定要停止并退出吗？", parent=self.root):
                return
        self._save_config_quietly()
        self.engine.shutdown()
        self.mock_server.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
