"""强智教务（jsxsd）选课响应解析器。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ParseOutcome(str, Enum):
    SUCCESS = "success"                  # 选课成功
    FULL_RETRY = "full_retry"            # 人数已满/余量不足，继续蹲
    SESSION_EXPIRED = "session_expired"  # 登录失效/跳转统一身份认证，暂停并提醒
    CONFLICT_STOP = "conflict_stop"      # 时间冲突/学分超限/限制选课，停止该志愿
    ALREADY_SELECTED = "already_selected"  # 已选过该课程，视为成功完成
    RATE_LIMITED = "rate_limited"        # 频率过快/服务器繁忙，退避重试
    UNKNOWN_RETRY = "unknown_retry"      # 其他提示，保守重试


@dataclass
class ParseResult:
    outcome: ParseOutcome
    message: str


_LOGIN_SIGNATURES = (
    "统一身份认证",
    "authserver",
    "请先登录",
    "请重新登录",
    "会话已过期",
    "会话超时",
    "登录超时",
    "logintoxk",
    "name=\"username\"",
    "id=\"useraccount\"",
    "cas/login",
)

_ALREADY_SELECTED_SIGNATURES = (
    "已选该课程",
    "已经选了该课程",
    "不能重复选课",
    "重复选课",
    "您已选过",
)

_CONFLICT_STOP_SIGNATURES = (
    "时间冲突",
    "上课时间冲突",
    "节次冲突",
    "学分超限",
    "超出学分",
    "超过最大选课门数",
    "超出限选门数",
    "不在选课对象范围",
    "不允许跨专业",
    "未满足先修",
    "选课时间未到",
    "当前非选课时间",
    "选课已结束",
)

_FULL_SIGNATURES = (
    "人数已满",
    "余量不足",
    "名额已满",
    "选课人数已达上限",
    "已满",
    "剩余量为0",
    "没有余量",
    "课余量不足",
)

_RATE_LIMIT_SIGNATURES = (
    "操作过于频繁",
    "请求过于频繁",
    "系统繁忙",
    "请稍后再试",
    "too many requests",
    "service unavailable",
)

_SUCCESS_SIGNATURES = (
    "选课成功",
    "操作成功",
    "保存成功",
)

_NEGATIVE_WORDS = (
    "不成功",
    "失败",
    "不能",
    "无法",
    "错误",
    "冲突",
    "已满",
    "不足",
)


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"<style[\s\S]*?</style>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_course_response(
    body: str,
    status_code: int = 200,
    final_url: str = "",
) -> ParseResult:
    """解析强智教务返回的 JSON / HTML / 弹窗文本。"""
    url_lower = (final_url or "").lower()
    raw = (body or "").strip()
    raw_lower = raw.lower()

    # 1. HTTP 状态码与登录跳转判断
    if status_code in (401, 403):
        return ParseResult(ParseOutcome.SESSION_EXPIRED, f"认证状态失效 (HTTP {status_code})")
    if status_code in (429, 502, 503, 504):
        return ParseResult(ParseOutcome.RATE_LIMITED, f"服务器繁忙/限流 (HTTP {status_code})")
    if any(k in url_lower for k in ("authserver", "cas/login", "logintoxk", "/login")):
        return ParseResult(ParseOutcome.SESSION_EXPIRED, "检测到页面跳转到登录页，需要重新登录")

    # 2. 尝试解析 JSON（强智 xsxkkc 选课操作常见返回 {"success":true/false, "message":"..."} 或 {"flag":"1"}）
    extracted_msg: Optional[str] = None
    json_success: Optional[bool] = None
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                msg_candidates = [
                    data.get("message"),
                    data.get("msg"),
                    data.get("info"),
                    data.get("error"),
                    data.get("result"),
                ]
                for item in msg_candidates:
                    if isinstance(item, str) and item.strip():
                        extracted_msg = item.strip()
                        break

                if "success" in data:
                    val = data["success"]
                    if isinstance(val, bool):
                        json_success = val
                    elif isinstance(val, str):
                        json_success = val.lower() in ("true", "1", "yes", "ok")
                    elif isinstance(val, (int, float)):
                        json_success = val == 1
                elif "flag" in data:
                    flag_str = str(data["flag"]).strip().lower()
                    if flag_str in ("1", "true", "success"):
                        json_success = True
                    elif flag_str in ("0", "-1", "false", "fail"):
                        json_success = False
        except Exception:
            pass

    text = extracted_msg if extracted_msg is not None else _strip_html(raw)
    text_lower = text.lower()
    compact_msg = text[:120] if text else f"HTTP {status_code} (空响应)"

    # 3. 登录失效特征
    if any(sig in raw_lower or sig in text_lower for sig in _LOGIN_SIGNATURES):
        return ParseResult(ParseOutcome.SESSION_EXPIRED, f"登录已过期：{compact_msg}")

    # 4. 明确的 JSON success=True
    if json_success is True:
        return ParseResult(ParseOutcome.SUCCESS, compact_msg or "选课成功")

    # 5. 已选过该课程
    if any(sig in text for sig in _ALREADY_SELECTED_SIGNATURES):
        return ParseResult(ParseOutcome.ALREADY_SELECTED, compact_msg)

    # 6. 明确成功文本（排除否定词）
    if any(sig in text for sig in _SUCCESS_SIGNATURES) and not any(neg in text for neg in _NEGATIVE_WORDS):
        if json_success is not False:
            return ParseResult(ParseOutcome.SUCCESS, compact_msg)

    # 7. 人数已满 / 余量不足（继续蹲守）
    if any(sig in text for sig in _FULL_SIGNATURES):
        return ParseResult(ParseOutcome.FULL_RETRY, compact_msg)

    # 8. 限流 / 繁忙
    if any(sig in text_lower for sig in _RATE_LIMIT_SIGNATURES):
        return ParseResult(ParseOutcome.RATE_LIMITED, compact_msg)

    # 9. 硬性冲突 / 非选课时间（停止该志愿，避免无效刷屏）
    if any(sig in text for sig in _CONFLICT_STOP_SIGNATURES):
        return ParseResult(ParseOutcome.CONFLICT_STOP, compact_msg)

    # 10. 兜底
    if json_success is False:
        return ParseResult(ParseOutcome.FULL_RETRY, compact_msg)
    return ParseResult(ParseOutcome.UNKNOWN_RETRY, compact_msg)
