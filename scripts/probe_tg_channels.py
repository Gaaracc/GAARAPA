"""Utility script to probe public Telegram channel previews (https://t.me/s/<username>).

Never prints secrets or proxy credentials; only reports whether a proxy is configured
and each channel's public preview availability, title, language/content sample, and latest post timestamp.
"""

from __future__ import annotations

import html
import os
import re
import sys
from pathlib import Path

import httpx

DEFAULT_CHANNELS = [
    "fnnew",
    "FinanceNewsDaily",
    "GlobalFinance_ZH",
    "finguider_official",
    "Conchstreet120",
    "DNSPODT",
]


def _resolve_proxy() -> str | None:
    proxy = os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
    if proxy:
        return proxy.strip() or None
    env_path = Path(".env")
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith(("HTTP_PROXY=", "HTTPS_PROXY=")):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return None


def _strip_tags(text: str) -> str:
    cleaned = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def probe(channels: list[str]) -> int:
    proxy = _resolve_proxy()
    print(f"PROXY_CONFIGURED={bool(proxy)}")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    }
    kwargs: dict = {"timeout": 15.0, "follow_redirects": True, "headers": headers}
    if proxy:
        kwargs["proxy"] = proxy

    errors = 0
    with httpx.Client(**kwargs) as client:
        for ch in channels:
            username = ch.strip().lstrip("@").split("/")[-1]
            url = f"https://t.me/s/{username}"
            try:
                resp = client.get(url)
                body = resp.text
                title_m = re.search(
                    r'<div class="tgme_channel_info_header_title"[^>]*>(.*?)</div>',
                    body,
                    re.S,
                )
                title = _strip_tags(title_m.group(1)) if title_m else "(no public title)"
                desc_m = re.search(
                    r'<div class="tgme_channel_info_description"[^>]*>(.*?)</div>',
                    body,
                    re.S,
                )
                desc = _strip_tags(desc_m.group(1))[:160] if desc_m else ""
                subs_m = re.search(
                    r'<div class="tgme_channel_info_counter"[^>]*>\s*<span class="counter_value">(.*?)</span>',
                    body,
                    re.S,
                )
                subs = _strip_tags(subs_m.group(1)) if subs_m else "N/A"
                posts = re.findall(r'data-post="([^"]+)"', body)
                times = re.findall(r'<time[^>]+datetime="([^"]+)"', body)
                msg_texts = re.findall(
                    r'<div class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>',
                    body,
                    re.S,
                )
                samples = [_strip_tags(t)[:120] for t in msg_texts[-3:]]
                print(
                    f"=== @{username} | HTTP {resp.status_code} | posts={len(posts)} | subs={subs} ==="
                )
                print(f"  Title: {title}")
                if desc:
                    print(f"  Desc : {desc}")
                print(
                    f"  Last : post={posts[-1] if posts else 'N/A'} | time={times[-1] if times else 'N/A'}"
                )
                for idx, s in enumerate(samples, 1):
                    print(f"  Msg-{idx}: {s}")
            except Exception as exc:
                errors += 1
                print(f"=== @{username} | ERROR: {type(exc).__name__}: {exc} ===")
    return 1 if errors == len(channels) else 0


if __name__ == "__main__":
    targets = sys.argv[1:] if len(sys.argv) > 1 else DEFAULT_CHANNELS
    sys.exit(probe(targets))
