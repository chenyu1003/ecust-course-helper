"""数据模型与本地配置持久化（不保存任何密码或 Cookie）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_ECUST_URL = "https://inquiry.ecust.edu.cn/jsxsd/"


@dataclass
class CapturedRequest:
    """从浏览器实时捕获的选课 HTTP 请求模板（不含敏感 Cookie，请求时复用实时登录态）。"""

    url: str
    method: str = "GET"
    post_data: Optional[str] = None
    content_type: str = ""
    referer: str = ""
    extra_headers: Dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        short_url = self.url.split("?")[0]
        if len(short_url) > 48:
            short_url = "..." + short_url[-45:]
        return f"{self.method.upper()} {short_url}"


@dataclass
class CourseTask:
    """单个监控/捡漏任务。"""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = ""
    group: str = "第1组"
    priority: int = 1
    mode: str = "api"  # "api" (捕获接口直连) 或 "dom" (页面表格关键词监控)
    enabled: bool = True

    # API 模式参数
    captured: Optional[CapturedRequest] = None

    # DOM 表格监控模式参数
    keywords: List[str] = field(default_factory=list)
    query_button_text: str = "查询"
    select_button_text: str = "选课"

    # 运行时状态（不强制要求持久化）
    status: str = "待机"
    last_message: str = ""
    attempts: int = 0

    def match_summary(self) -> str:
        if self.mode == "api" and self.captured:
            return self.captured.summary()
        if self.keywords:
            return "关键词: " + " + ".join(self.keywords)
        return "未配置"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        # 运行时状态重置后保存，避免下次打开显示旧状态
        data["status"] = "待机"
        data["last_message"] = ""
        data["attempts"] = 0
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CourseTask":
        captured_raw = data.get("captured")
        captured = CapturedRequest(**captured_raw) if isinstance(captured_raw, dict) else None
        return cls(
            id=data.get("id") or uuid.uuid4().hex[:8],
            name=data.get("name", ""),
            group=data.get("group", "第1组"),
            priority=int(data.get("priority", 1)),
            mode=data.get("mode", "api"),
            enabled=bool(data.get("enabled", True)),
            captured=captured,
            keywords=list(data.get("keywords") or []),
            query_button_text=data.get("query_button_text", "查询"),
            select_button_text=data.get("select_button_text", "选课"),
        )


@dataclass
class AppConfig:
    """全局应用配置。"""

    target_url: str = DEFAULT_ECUST_URL
    browser: str = "chrome"  # "chrome" 或 "msedge"
    interval_seconds: float = 4.0
    jitter_seconds: float = 1.0
    stop_policy: str = "group_first"  # "group_first" | "any_first" | "all"
    prevent_sleep: bool = True
    sound_alert: bool = True
    notify_only: bool = False
    capture_all_xhr: bool = False
    tasks: List[CourseTask] = field(default_factory=list)

    def normalized_interval(self) -> float:
        """强制最小安全间隔 >= 2.0 秒，防止高频请求触发学校教务风控。"""
        return max(2.0, float(self.interval_seconds))

    def normalized_jitter(self) -> float:
        return max(0.0, min(5.0, float(self.jitter_seconds)))

    def save(self, path: Path) -> None:
        payload = {
            "target_url": self.target_url,
            "browser": self.browser,
            "interval_seconds": self.normalized_interval(),
            "jitter_seconds": self.normalized_jitter(),
            "stop_policy": self.stop_policy,
            "prevent_sleep": self.prevent_sleep,
            "sound_alert": self.sound_alert,
            "notify_only": self.notify_only,
            "capture_all_xhr": self.capture_all_xhr,
            "tasks": [t.to_dict() for t in self.tasks],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "AppConfig":
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        tasks = [CourseTask.from_dict(item) for item in raw.get("tasks", []) if isinstance(item, dict)]
        return cls(
            target_url=raw.get("target_url", DEFAULT_ECUST_URL),
            browser=raw.get("browser", "chrome"),
            interval_seconds=max(2.0, float(raw.get("interval_seconds", 4.0))),
            jitter_seconds=max(0.0, float(raw.get("jitter_seconds", 1.0))),
            stop_policy=raw.get("stop_policy", "group_first"),
            prevent_sleep=bool(raw.get("prevent_sleep", True)),
            sound_alert=bool(raw.get("sound_alert", True)),
            notify_only=bool(raw.get("notify_only", False)),
            capture_all_xhr=bool(raw.get("capture_all_xhr", False)),
            tasks=tasks,
        )
