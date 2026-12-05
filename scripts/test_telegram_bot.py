"""One-click Telegram Bot connectivity verification & chat_id auto-discovery (never prints secrets).

Usage:
    uv run python scripts/test_telegram_bot.py
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import EnvSettings
from src.delivery.formatter import FormattedTelegramMessage, InlineButtonSpec
from src.delivery.tg_bot import PTBTelegramTransport


def _persist_admin_chat_id(env_path: Path, chat_id: int) -> None:
    """Safely update TG_ADMIN_CHAT_ID in local .env without printing any secrets."""
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    if re.search(r"^TG_ADMIN_CHAT_ID=.*$", text, flags=re.MULTILINE):
        updated = re.sub(
            r"^TG_ADMIN_CHAT_ID=.*$",
            f"TG_ADMIN_CHAT_ID={chat_id}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        updated = f"{text}{sep}TG_ADMIN_CHAT_ID={chat_id}\n"
    env_path.write_text(updated, encoding="utf-8")


async def main() -> int:
    env = EnvSettings()
    if not env.tg_bot_token:
        print("ERROR: TG_BOT_TOKEN is empty in .env. Please create a bot via @BotFather first.")
        return 1

    from telegram.ext import ApplicationBuilder

    builder = ApplicationBuilder().token(env.tg_bot_token)
    if env.http_proxy:
        builder = builder.proxy(env.http_proxy).get_updates_proxy(env.http_proxy)
    app = builder.build()

    await app.initialize()
    try:
        me = await app.bot.get_me()
        print(f"BOT_CONNECTED: @{me.username} (bot_id={me.id})")

        chat_id = env.tg_admin_chat_id
        if not chat_id:
            updates = await app.bot.get_updates(timeout=3)
            for upd in reversed(updates):
                if upd.effective_chat and upd.effective_chat.type == "private":
                    chat_id = int(upd.effective_chat.id)
                    break
            if not chat_id:
                print(
                    f"AWAITING_START: Please open https://t.me/{me.username} in Telegram and click Start, "
                    "then re-run this test so TG_ADMIN_CHAT_ID can be auto-detected."
                )
                return 2
            _persist_admin_chat_id(ROOT / ".env", chat_id)
            print(f"AUTO_DETECTED_ADMIN_CHAT_ID: {chat_id} (saved to .env)")

        transport = PTBTelegramTransport(app.bot)
        msg = FormattedTelegramMessage(
            caption_html=(
                "✅ <b>Al Brooks PA + 美股宏观机器人连通测试成功！</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "• 当前模式：<b>方案 A（$0 额外 API 费 · Antigravity 原生看图协作）</b>\n"
                "• 公开电报源：6 个美股/宏观频道免账号直连就绪\n"
                "• 行情源：Alpaca SIP 18 只美股 + SPY/QQQ/^VIX 就绪\n"
                "• 可用指令：<code>/macro</code> <code>/analyze NVDA</code> <code>/positions</code> "
                "<code>/review</code> <code>/mute 4h</code> <code>/health</code> <code>/watchlist</code> <code>/log</code>\n\n"
                "💡 系统仅提供开仓建议与持仓结构失效预警，绝不自动下单。"
            ),
            continuation_htmls=[],
            photo_paths=[],
            buttons=[[InlineButtonSpec("🩺 连通正常（测试按钮）", "noop:ping")]],
            disable_notification=False,
        )
        msg_id = await transport.send_formatted(chat_id, msg)
        print(f"TELEGRAM_BOT_LIVE_TEST_PASSED (chat_id={chat_id}, message_id={msg_id})")
        return 0
    finally:
        await app.shutdown()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
