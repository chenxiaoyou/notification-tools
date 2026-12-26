"""飞书群自定义机器人：发送卡片/文本，支持签名和重试。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional

from .config import get, md_escape, require_webhook
from .textnorm import normalize_payload


class FeishuError(RuntimeError):
    """飞书明确拒绝了消息，或者网络重试后仍失败。"""


# 飞书整点高峰等场景会返回 11232 (frequency limited)，群消息过密会返回 11233 (chat rate limit)，
# 等几秒重试通常就能成功。卡片被限流时不应立刻降级成纯文本，否则群里会突然出现一条没有卡片样式的消息。
RATE_LIMIT_CODES = {11232, 11233}
RATE_LIMIT_DELAYS = (2, 5, 10, 15)


def _sign(timestamp: str, secret: str) -> str:
    # 飞书规则：以 timestamp + "\n" + 密钥 为 key，对空串做 HmacSHA256，再 Base64
    digest = hmac.new(
        ("%s\n%s" % (timestamp, secret)).encode(), b"", hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode()


def _redact(text: str, webhook: Optional[str] = None) -> str:
    if webhook:
        text = text.replace(webhook, "<FEISHU_WEBHOOK>")
    secret = get("FEISHU_SECRET")
    if secret:
        text = text.replace(secret, "<FEISHU_SECRET>")
    return text


def redact(text: str) -> str:
    """替换文本里的 Webhook 与签名密钥，便于写入日志或告警。"""
    return _redact(text, get("FEISHU_WEBHOOK"))


def send_payload(
    payload: Dict,
    webhook: Optional[str] = None,
    secret: Optional[str] = None,
    retries: int = 3,
    timeout: int = 20,
) -> None:
    """POST 一条消息到飞书机器人（统一按 normalize-doc 规则规范化文本）。webhook 为空时从环境变量读取。"""
    payload = normalize_payload(payload)
    webhook = webhook or require_webhook()
    secret = secret if secret is not None else (get("FEISHU_SECRET") or "")
    body_payload = dict(payload)
    if secret:
        timestamp = str(int(time.time()))
        body_payload["timestamp"] = timestamp
        body_payload["sign"] = _sign(timestamp, secret)
    body = json.dumps(body_payload, ensure_ascii=False).encode("utf-8")
    last = None
    attempt = 0
    rate_attempt = 0
    while attempt < retries:
        attempt += 1
        req = urllib.request.Request(
            webhook,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            try:
                result = json.loads(raw)
            except ValueError:
                raise FeishuError(
                    _redact("飞书返回了无法解析的响应：%s" % raw[:300], webhook)
                ) from None
            code = result.get("code", result.get("StatusCode", 0))
            if code == 0:
                return
            detail = _redact(
                "飞书拒绝了消息：%s" % json.dumps(result, ensure_ascii=False)[:500],
                webhook,
            )
            if code in RATE_LIMIT_CODES and rate_attempt < len(RATE_LIMIT_DELAYS):
                delay = RATE_LIMIT_DELAYS[rate_attempt]
                rate_attempt += 1
                print(
                    "飞书限流 (code %s)，%d 秒后重试 (%d/%d)"
                    % (code, delay, rate_attempt, len(RATE_LIMIT_DELAYS)),
                    file=sys.stderr,
                )
                time.sleep(delay)
                last = detail
                attempt -= 1  # 限流不占用网络失败的重试次数
                continue
            raise FeishuError(detail)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            raise FeishuError(
                _redact("飞书返回 HTTP %s：%s" % (e.code, detail), webhook)
            ) from None
        except FeishuError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = _redact(str(e), webhook)
            if attempt < retries:
                time.sleep(3 * attempt)
    raise FeishuError("发送失败，已重试 %s 次：%s" % (retries, last))


def send_card(
    card: Dict,
    fallback_text: Optional[str] = None,
    webhook: Optional[str] = None,
    secret: Optional[str] = None,
) -> None:
    """先发交互卡片；卡片被拒绝时退回纯文本，保证话能带到。"""
    try:
        send_payload(
            {"msg_type": "interactive", "card": card},
            webhook=webhook,
            secret=secret,
        )
    except FeishuError as e:
        if not fallback_text:
            raise
        print("卡片被飞书拒绝，改用文本重发：%s" % e, file=sys.stderr)
        send_payload(
            {"msg_type": "text", "content": {"text": fallback_text}},
            webhook=webhook,
            secret=secret,
        )


def send_text(
    text: str,
    webhook: Optional[str] = None,
    secret: Optional[str] = None,
) -> None:
    """直接发送纯文本消息（卡片预检超限或无需卡片时使用）。"""
    send_payload(
        {"msg_type": "text", "content": {"text": text}},
        webhook=webhook,
        secret=secret,
    )


def make_card(
    title: str,
    subtitle: Optional[str],
    template: str,
    elements: List[Dict],
) -> Dict:
    """构造飞书卡片 2.0。"""
    header: Dict = {
        "title": {"tag": "plain_text", "content": title},
        "template": template,
    }
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": subtitle}
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": header,
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 20px 12px",
            "vertical_spacing": "8px",
            "elements": elements,
        },
    }


def md(content: str, size: Optional[str] = None) -> Dict:
    element = {"tag": "markdown", "content": content}
    if size:
        element["text_size"] = size
    return element


def note(content: str) -> Dict:
    return {
        "tag": "markdown",
        "content": "<font color='grey'>%s</font>" % content,
        "text_size": "notation",
    }


def link(label: str, url: str) -> str:
    return "[%s](%s)" % (md_escape(label), url)
