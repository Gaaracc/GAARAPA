"""F07 Official Telegram Bot Gateway (`python-telegram-bot >= 21` Long-Polling + Transport).

Strictly write-side & admin-only:
- Wraps `telegram.Bot` into `TelegramTransport`, cleanly separating `TimedOut`
  (-> `AmbiguousDeliveryTimeoutError`) from `RetryAfter` / `NetworkError` (-> `DefiniteNotSentError`).
- Registers all 8 admin commands, callback query handler, and contextual reply capture handler.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Awaitable, Callable, Optional

from src.delivery.callbacks import AdminAuthGuard, CallbackRouter
from src.delivery.commands import AdminCommandRouter
from src.delivery.formatter import FormattedTelegramMessage, InlineButtonSpec, truncate_html_safe
from src.delivery.outbox_dispatcher import (
    AmbiguousDeliveryTimeoutError,
    DefiniteNotSentError,
    TelegramTransport,
)

logger = logging.getLogger(__name__)


def _to_ptb_markup(buttons: list[list[InlineButtonSpec]]):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    if not buttons:
        return None
    rows = [
        [InlineKeyboardButton(text=b.text, callback_data=b.callback_data) for b in row]
        for row in buttons
    ]
    return InlineKeyboardMarkup(rows)


class PTBTelegramTransport(TelegramTransport):
    """Production `python-telegram-bot >= 21` transport implementing `TelegramTransport`."""

    def __init__(self, bot: object):
        self._bot = bot

    async def send_formatted(
        self,
        chat_id: int,
        message: FormattedTelegramMessage,
    ) -> int:
        from telegram import InputMediaPhoto
        from telegram.constants import ParseMode
        from telegram.error import NetworkError, RetryAfter, TimedOut

        markup = _to_ptb_markup(message.buttons)
        existing_photos = [p for p in message.photo_paths if Path(p).exists()]

        try:
            primary_msg_id: int
            if len(existing_photos) >= 2:
                # P1 multi-chart flow: first send 2-4 chart MediaGroup, then card + buttons
                opened = [open(p, "rb") for p in existing_photos[:4]]
                try:
                    media = [InputMediaPhoto(media=fh) for fh in opened]
                    await self._bot.send_media_group(  # type: ignore[attr-defined]
                        chat_id=chat_id,
                        media=media,
                        disable_notification=True,
                    )
                finally:
                    for fh in opened:
                        fh.close()
                sent = await self._bot.send_message(  # type: ignore[attr-defined]
                    chat_id=chat_id,
                    text=message.caption_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    disable_notification=message.disable_notification,
                )
                primary_msg_id = int(sent.message_id)
            elif len(existing_photos) == 1:
                with open(existing_photos[0], "rb") as fh:
                    sent = await self._bot.send_photo(  # type: ignore[attr-defined]
                        chat_id=chat_id,
                        photo=fh,
                        caption=message.caption_html,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                        disable_notification=message.disable_notification,
                    )
                primary_msg_id = int(sent.message_id)
            else:
                sent = await self._bot.send_message(  # type: ignore[attr-defined]
                    chat_id=chat_id,
                    text=message.caption_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    disable_notification=message.disable_notification,
                )
                primary_msg_id = int(sent.message_id)

            for cont_html in message.continuation_htmls:
                await self._bot.send_message(  # type: ignore[attr-defined]
                    chat_id=chat_id,
                    text=cont_html,
                    parse_mode=ParseMode.HTML,
                    disable_notification=True,
                )
            return primary_msg_id
        except TimedOut as exc:
            raise AmbiguousDeliveryTimeoutError(str(exc)) from exc
        except RetryAfter as exc:
            raise DefiniteNotSentError(str(exc), retry_after_sec=int(exc.retry_after) + 1) from exc
        except NetworkError as exc:
            raise DefiniteNotSentError(str(exc)) from exc


def build_telegram_application(
    bot_token: str,
    callback_router: CallbackRouter,
    command_router: AdminCommandRouter,
    proxy_url: Optional[str] = None,
    auth_guard: Optional[AdminAuthGuard] = None,
    photo_qa_handler: Optional[Callable[[bytes, str, str], Awaitable[str]]] = None,
    text_qa_handler: Optional[Callable[[str], Awaitable[str]]] = None,
):
    """Build configured `telegram.ext.Application` wiring commands, callbacks, replies, photo & text PA Q&A."""
    from telegram.constants import ChatAction, ParseMode
    from telegram.ext import (
        ApplicationBuilder,
        CallbackQueryHandler,
        CommandHandler,
        MessageHandler,
        filters,
    )

    builder = ApplicationBuilder().token(bot_token)
    if proxy_url:
        builder = builder.proxy(proxy_url).get_updates_proxy(proxy_url)
    app = builder.build()

    async def _on_command(update, context) -> None:
        if not update.effective_chat or not update.message:
            return
        cmd_raw = (update.message.text or "").split()[0]
        res = await command_router.dispatch(
            chat_id=update.effective_chat.id,
            command=cmd_raw,
            args=list(context.args or []),
        )
        if not res.authorized:
            return
        if res.photo_path and Path(res.photo_path).exists():
            with open(res.photo_path, "rb") as fh:
                await update.message.reply_photo(
                    photo=fh,
                    caption=truncate_html_safe(res.text_html, 950) if res.text_html else None,
                    parse_mode=ParseMode.HTML,
                    reply_markup=_to_ptb_markup(res.buttons or []),
                )
        elif res.document_path and Path(res.document_path).exists():
            with open(res.document_path, "rb") as fh:
                await update.message.reply_document(
                    document=fh,
                    filename=res.document_filename or Path(res.document_path).name,
                    caption=truncate_html_safe(res.text_html, 950) if res.text_html else None,
                    parse_mode=ParseMode.HTML,
                    reply_markup=_to_ptb_markup(res.buttons or []),
                )
        elif res.text_html:
            await update.message.reply_text(
                text=res.text_html,
                parse_mode=ParseMode.HTML,
                reply_markup=_to_ptb_markup(res.buttons or []),
            )
        if res.deferred_html_coro is not None:
            try:
                await context.bot.send_chat_action(
                    chat_id=update.effective_chat.id,
                    action=ChatAction.TYPING,
                )
                followup_html = await res.deferred_html_coro()
                if followup_html:
                    await context.bot.send_message(
                        chat_id=update.effective_chat.id,
                        text=followup_html,
                        parse_mode=ParseMode.HTML,
                    )
            except Exception as exc:
                logger.warning("Deferred command %s failed: %s", cmd_raw, exc)
                await context.bot.send_message(
                    chat_id=update.effective_chat.id,
                    text="⚠️ 实时分析时遇到网络或模型波动，请稍后重试。",
                    parse_mode=ParseMode.HTML,
                )

    async def _on_callback(update, context) -> None:
        query = update.callback_query
        if not query or not update.effective_chat:
            return
        res = await callback_router.handle_callback(
            chat_id=update.effective_chat.id,
            callback_query_id=query.id,
            callback_data=query.data or "",
        )
        if not res.authorized:
            return
        await query.answer(text=res.toast_text[:180] if res.toast_text else None)
        if res.edit_text_html:
            try:
                await query.edit_message_text(
                    text=res.edit_text_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=_to_ptb_markup(res.locked_buttons or []),
                )
            except Exception as exc:
                logger.debug("Ignoring unchanged message text edit: %s", exc)
        elif res.locked_buttons and not res.photo_path:
            try:
                await query.edit_message_reply_markup(
                    reply_markup=_to_ptb_markup(res.locked_buttons)
                )
            except Exception as exc:
                logger.debug("Ignoring unchanged markup edit: %s", exc)
        if res.photo_path and Path(res.photo_path).exists():
            from telegram import InputMediaPhoto

            markup = _to_ptb_markup(res.locked_buttons or [])
            cap = truncate_html_safe(res.followup_html, 950) if res.followup_html else None
            if res.edit_media_photo:
                try:
                    with open(res.photo_path, "rb") as fh:
                        await query.edit_message_media(
                            media=InputMediaPhoto(media=fh, caption=cap, parse_mode=ParseMode.HTML),
                            reply_markup=markup,
                        )
                    return
                except Exception as exc:
                    logger.debug("Falling back to send_photo after edit_message_media: %s", exc)
            with open(res.photo_path, "rb") as fh:
                await context.bot.send_photo(
                    chat_id=update.effective_chat.id,
                    photo=fh,
                    caption=cap,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
        elif res.document_path and Path(res.document_path).exists():
            with open(res.document_path, "rb") as fh:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=fh,
                    filename=res.document_filename or Path(res.document_path).name,
                    caption=truncate_html_safe(res.followup_html, 950) if res.followup_html else None,
                    parse_mode=ParseMode.HTML,
                )
        elif res.followup_html:
            sent = await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=res.followup_html,
                parse_mode=ParseMode.HTML,
            )
            if res.prompt_kind and res.prompt_target_id:
                callback_router.register_reply_prompt(
                    prompt_msg_id=int(sent.message_id),
                    kind=res.prompt_kind,
                    target_id=res.prompt_target_id,
                )

    async def _on_text_message(update, context) -> None:
        if not update.effective_chat or not update.message:
            return
        chat_id = update.effective_chat.id
        body = (update.message.text or "").strip()
        if not body:
            return

        # 1. Preserve contextual reply prompts first (entry price / close price / false-positive note)
        if update.message.reply_to_message is not None:
            res = await callback_router.handle_reply_message(
                chat_id=chat_id,
                reply_to_msg_id=int(update.message.reply_to_message.message_id),
                text_body=body,
            )
            if not res.authorized:
                return
            if res.matched_prompt and res.reply_html:
                await update.message.reply_text(text=res.reply_html, parse_mode=ParseMode.HTML)
                return

        # 1.5. Catch slash commands with leading space, full-width `／`, or missing bot_command entity
        # so `/watchlist ...` or `/analyze ...` NEVER leaks into free-text PA Q&A!
        if body.startswith(("/", "／")):
            tokens = body.split()
            cmd_raw = "/" + tokens[0].lstrip("/／")
            res = await command_router.dispatch(
                chat_id=chat_id,
                command=cmd_raw,
                args=tokens[1:],
            )
            if not res.authorized:
                return
            if res.photo_path and Path(res.photo_path).exists():
                with open(res.photo_path, "rb") as fh:
                    await update.message.reply_photo(
                        photo=fh,
                        caption=truncate_html_safe(res.text_html, 950) if res.text_html else None,
                        parse_mode=ParseMode.HTML,
                        reply_markup=_to_ptb_markup(res.buttons or []),
                    )
            elif res.document_path and Path(res.document_path).exists():
                with open(res.document_path, "rb") as fh:
                    await update.message.reply_document(
                        document=fh,
                        filename=res.document_filename or Path(res.document_path).name,
                        caption=truncate_html_safe(res.text_html, 950) if res.text_html else None,
                        parse_mode=ParseMode.HTML,
                        reply_markup=_to_ptb_markup(res.buttons or []),
                    )
            elif res.text_html:
                await update.message.reply_text(
                    text=res.text_html,
                    parse_mode=ParseMode.HTML,
                    reply_markup=_to_ptb_markup(res.buttons or []),
                )
            if res.deferred_html_coro is not None:
                try:
                    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                    followup_html = await res.deferred_html_coro()
                    if followup_html:
                        await context.bot.send_message(
                            chat_id=chat_id,
                            text=followup_html,
                            parse_mode=ParseMode.HTML,
                        )
                except Exception as exc:
                    logger.warning("Deferred fallback command %s failed: %s", cmd_raw, exc)
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text="⚠️ 执行指令时遇到网络波动，请稍后重试。",
                        parse_mode=ParseMode.HTML,
                    )
            return

        # 2. Free-text Al Brooks PA concept / playbook Q&A
        if text_qa_handler is None:
            return
        if auth_guard is not None and not auth_guard.is_authorized(chat_id, source="text_qa"):
            return
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            answer_html = await text_qa_handler(body)
            if answer_html:
                await update.message.reply_text(text=answer_html, parse_mode=ParseMode.HTML)
        except Exception as exc:
            logger.warning("Text PA Q&A failed: %s", exc)
            await update.message.reply_text(
                text="⚠️ 检索笔记并回答时遇到模型波动，请稍后再试。",
                parse_mode=ParseMode.HTML,
            )

    async def _on_photo_or_image_doc(update, context) -> None:
        if not update.effective_chat or not update.message or photo_qa_handler is None:
            return
        chat_id = update.effective_chat.id
        if auth_guard is not None and not auth_guard.is_authorized(chat_id, source="photo_qa"):
            return
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            caption = (update.message.caption or "").strip()
            mime_type = "image/jpeg"
            if update.message.photo:
                tg_file = await update.message.photo[-1].get_file()
            elif update.message.document:
                tg_file = await update.message.document.get_file()
                mime_type = update.message.document.mime_type or "image/png"
            else:
                return
            img_bytes = bytes(await tg_file.download_as_bytearray())
            answer_html = await photo_qa_handler(img_bytes, mime_type, caption)
            if answer_html:
                await update.message.reply_text(text=answer_html, parse_mode=ParseMode.HTML)
        except Exception as exc:
            logger.warning("Photo PA chart analysis failed: %s", exc)
            await update.message.reply_text(
                text="⚠️ 解析这张 K 线图时遇到网络或模型波动，请稍后重发。",
                parse_mode=ParseMode.HTML,
            )

    for cmd_name in (
        "start",
        "help",
        "macro",
        "macro_chart",
        "analyze",
        "scan",
        "ask",
        "positions",
        "review",
        "mute",
        "health",
        "watchlist",
        "log",
    ):
        app.add_handler(CommandHandler(cmd_name, _on_command))
    app.add_handler(CallbackQueryHandler(_on_callback))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, _on_photo_or_image_doc))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _on_text_message))
    return app
