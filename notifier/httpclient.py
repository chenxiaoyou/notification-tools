"""带重试和代理的 HTTP 请求。只依赖标准库，方便 cron 里直接跑。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Dict, Optional, Tuple

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _scutil_value(output: str, key: str) -> Optional[str]:
    for line in output.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip() == key:
            return value.strip()
    return None


def detect_proxy() -> Optional[str]:
    """优先读环境变量，其次读 macOS 系统代理。返回 http://host:port。"""
    for key in (
        "X_PROXY",
        "HTTPS_PROXY",
        "https_proxy",
        "HTTP_PROXY",
        "http_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        value = os.environ.get(key)
        if value and not value.lower().startswith("socks"):
            return value
    if sys.platform == "darwin":
        scutil = "/usr/sbin/scutil"
        if not os.path.exists(scutil):
            scutil = "scutil"
        try:
            proc = subprocess.run(
                [scutil, "--proxy"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            out = proc.stdout
            for scheme in ("HTTPS", "HTTP"):
                enabled = _scutil_value(out, scheme + "Enable")
                host = _scutil_value(out, scheme + "Proxy")
                port = _scutil_value(out, scheme + "Port")
                if enabled == "1" and host and port:
                    return "http://%s:%s" % (host, port)
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def fetch(
    url: str,
    *,
    proxy: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
    retries: int = 3,
    delay: float = 3.0,
) -> Tuple[bytes, str, int]:
    """GET 一个 URL，返回 (内容, 最终地址, HTTP 状态码)。"""
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    handlers = []
    if proxy:
        handlers.append(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    opener = urllib.request.build_opener(*handlers)
    last = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read(), resp.geturl(), resp.status
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                last = "HTTP %s: %s" % (e.code, detail)
                time.sleep(delay * attempt)
                continue
            raise RuntimeError(
                "请求 %s 失败：HTTP %s %s" % (url, e.code, detail)
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = str(e)
            if attempt < retries:
                time.sleep(delay * attempt)
                continue
    raise RuntimeError("请求 %s 失败，已重试 %s 次：%s" % (url, retries, last))


def fetch_text(
    url: str,
    *,
    proxy: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
    retries: int = 3,
) -> str:
    raw, _, _ = fetch(
        url,
        proxy=proxy,
        headers=headers,
        timeout=timeout,
        retries=retries,
    )
    return raw.decode("utf-8", errors="replace")
