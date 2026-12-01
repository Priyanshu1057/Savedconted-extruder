# Full /clonechat workflow:
# Step 1: Select Upload Bot & Userbot Account
# Step 2: Send Source Chat Link / ID -> Auto-detect Forum Topics
# Step 3: Interactive Topic Selection ([OK] toggles, Select All, Done ->)
# Step 4: Target Group Admin Check -> Clone Name, Bio, DP, Topics & All Files into Exact Topics

from __future__ import annotations

import asyncio
import math
import os
import random
from dataclasses import dataclass, field
from time import time
from typing import Callable, Optional

from pyrogram import Client, filters, raw
from pyrogram.enums import ChatType
from pyrogram.errors import BadRequest, ChatNotModified, FloodWait, MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

try:
    from pyrogram.types import PollOption as _PollOption
except ImportError:
    _PollOption = None

from config import PyroConf
from helpers.clients import ClientPool
from helpers.files import (
    cleanup_download,
    get_download_path,
    get_readable_time,
)
from helpers.forward import TargetPermissionReport, check_clone_target_permissions
from helpers.msg import (
    get_file_name,
    get_raw_text,
    link_preview_kwargs,
    parse_chat_reference,
)
from helpers.utils import get_media_info, get_video_thumbnail
from logger import LOGGER

TOPICS_PER_PAGE = 14


@dataclass
class TopicInfo:
    topic_id: int
    title: str
    icon_color: Optional[int] = None
    icon_emoji_id: Optional[int] = None
    is_closed: bool = False
    is_general: bool = False


@dataclass
class TopicProgress:
    topic_id: int
    title: str
    status: str = "waiting"  # waiting | running | done | empty | failed
    uploaded_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    total_items: int = 0


@dataclass
class CloneSession:
    user_id: int
    chat_id: int
    state: str = "SELECT_BOT"  # SELECT_BOT | SELECT_USER | AWAITING_SOURCE | SELECT_TOPICS | AWAITING_TARGET | READY_CONFIRM | RUNNING
    upload_bot_idx: Optional[int] = None
    userbot_idx: Optional[int] = None
    bot_picker_msg_id: Optional[int] = None
    user_picker_msg_id: Optional[int] = None
    wizard_msg_id: Optional[int] = None

    source_chat_id: Optional[int] = None
    source_title: str = ""
    source_description: str = ""
    source_is_forum: bool = False
    source_has_photo: bool = False
    source_photo_file_id: Optional[str] = None
    source_topics: list[TopicInfo] = field(default_factory=list)
    selected_topic_ids: set[int] = field(default_factory=set)
    topic_page: int = 0

    target_chat_id: Optional[int] = None
    target_title: str = ""
    target_is_forum: bool = False
    target_report: Optional[TargetPermissionReport] = None

    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    running_task: Optional[asyncio.Task] = None


# Active /clonechat wizard sessions indexed by Telegram user_id
CLONE_SESSIONS: dict[int, CloneSession] = {}


def is_authorized_user(user_id: int) -> bool:
    if not PyroConf.OWNER_IDS:
        return True
    return user_id in PyroConf.OWNER_IDS


def has_pending_clone_input(user_id: int) -> bool:
    session = CLONE_SESSIONS.get(user_id)
    if not session:
        return False
    return session.state in ("AWAITING_SOURCE", "AWAITING_TARGET")


def is_service_or_empty_message(msg) -> bool:
    """Return True if a message is a service/system notice or contains no clonable payload."""
    if msg is None:
        return True
    if getattr(msg, "empty", False):
        return True
    if getattr(msg, "service", None):
        return True

    has_media = any(
        getattr(msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
            "poll",
        )
    )
    has_text = bool(getattr(msg, "text", None) or getattr(msg, "caption", None))
    return not (has_media or has_text)


def calculate_clone_percent(
    meta_done: bool,
    topics_created: int,
    total_topics: int,
    topic_progress: list[TopicProgress],
) -> int:
    """Compute smooth 0-100% progress across Meta (10%), Topics (10%), and Files (80%)."""
    score = 0.0
    if meta_done:
        score += 10.0

    if total_topics > 0:
        score += 10.0 * min(1.0, topics_created / total_topics)
    else:
        score += 10.0

    if topic_progress:
        per_topic_weight = 80.0 / len(topic_progress)
        for tp in topic_progress:
            if tp.status in ("done", "empty", "failed"):
                score += per_topic_weight
            elif tp.status == "running" and tp.total_items > 0:
                done_items = tp.uploaded_count + tp.skipped_count + tp.failed_count
                score += per_topic_weight * min(1.0, done_items / tp.total_items)
    return min(100, max(0, int(round(score))))


def format_clone_progress_text(
    target_title: str,
    percent: int,
    meta_status: str,
    topic_progress: list[TopicProgress],
) -> str:
    lines = [
        f"**Cloning to {target_title}**",
        f"Progress: `{percent}%` | Meta + Topics + Files",
        f"Metadata: {meta_status}",
        "",
    ]

    for tp in topic_progress:
        if tp.status == "waiting":
            lines.append(f"• **# {tp.title}** — Waiting...")
        elif tp.status == "running":
            total_part = f"/{tp.total_items}" if tp.total_items else ""
            lines.append(
                f"• **# {tp.title}** — `{tp.uploaded_count}{total_part}` uploaded..."
            )
        elif tp.status == "empty":
            lines.append(f"• **# {tp.title}** — Cloned · Empty (kept clean) **[DONE]**")
        elif tp.status == "done":
            noun = "file" if tp.uploaded_count == 1 else "files"
            lines.append(
                f"• **# {tp.title}** — `{tp.uploaded_count}` {noun} uploaded **[DONE]**"
            )
        else:
            lines.append(
                f"• **# {tp.title}** — `{tp.uploaded_count}` uploaded, `{tp.failed_count}` failed **[DONE]**"
            )

    return "\n".join(lines)


def format_completion_summary(
    source_title: str,
    target_title: str,
    cloned_meta_items: list[str],
    topic_progress: list[TopicProgress],
    elapsed_seconds: float,
    cancelled: bool = False,
) -> str:
    total_uploaded = sum(tp.uploaded_count for tp in topic_progress)
    total_skipped = sum(tp.skipped_count for tp in topic_progress)
    total_failed = sum(tp.failed_count for tp in topic_progress)
    topic_count = len(topic_progress)

    meta_summary = ", ".join(cloned_meta_items) if cloned_meta_items else "Metadata"
    header = "⚠️ **Clone Cancelled**" if cancelled else "✅ **Batch Completed!**"

    lines = [
        header,
        f"Cloned {meta_summary} & **{topic_count} Topic(s)**"
        if topic_count > 1 or (topic_count == 1 and topic_progress[0].topic_id != 0)
        else f"Cloned {meta_summary}",
        "Every file uploaded to exact topic!" if not cancelled else "Stopped cleanly by user request.",
        "━━━━━━━━━━━━━━━━━━━",
        f"• **Source:** `{source_title}`",
        f"• **Target:** `{target_title}`",
        f"• **Uploaded:** `{total_uploaded}` item(s)",
        f"• **Skipped:** `{total_skipped}` (empty/service)",
        f"• **Failed:** `{total_failed}` error(s)",
        f"• **Time:** `{get_readable_time(int(elapsed_seconds))}`",
        "",
    ]

    for tp in topic_progress:
        if tp.status == "empty":
            lines.append(f"• **# {tp.title}** — Empty (kept clean)")
        else:
            noun = "item" if tp.uploaded_count == 1 else "items"
            lines.append(f"• **# {tp.title}** — `{tp.uploaded_count}` {noun} uploaded")

    return "\n".join(lines)


def build_topic_keyboard_rows(
    topics: list[TopicInfo],
    selected_ids: set[int],
    page: int = 0,
) -> list[list[tuple[str, str]]]:
    """Pure button-spec builder returning rows of (label, callback_data) tuples."""
    total_pages = max(1, math.ceil(len(topics) / TOPICS_PER_PAGE))
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * TOPICS_PER_PAGE
    page_topics = topics[start : start + TOPICS_PER_PAGE]

    rows: list[list[tuple[str, str]]] = []
    current_row: list[tuple[str, str]] = []
    for topic in page_topics:
        prefix = "[OK] " if topic.topic_id in selected_ids else ""
        title_trim = topic.title[:26] + ("…" if len(topic.title) > 26 else "")
        current_row.append((f"{prefix}{title_trim}", f"clone:topic:{topic.topic_id}"))
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)

    if total_pages > 1:
        nav_row: list[tuple[str, str]] = []
        if safe_page > 0:
            nav_row.append(("◀ Prev", f"clone:tpage:{safe_page - 1}"))
        nav_row.append((f"{safe_page + 1}/{total_pages}", "clone:noop"))
        if safe_page < total_pages - 1:
            nav_row.append(("Next ▶", f"clone:tpage:{safe_page + 1}"))
        rows.append(nav_row)

    all_selected = bool(topics) and len(selected_ids) == len(topics)
    select_all_label = "Deselect All" if all_selected else "Select All"
    rows.append([
        (select_all_label, "clone:tall"),
        ("Done ->", "clone:tdone"),
    ])
    rows.append([("Cancel", "clone:cancel")])
    return rows


def _to_markup(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=cb) for label, cb in row] for row in rows]
    )


def _build_bot_picker_markup(pool: ClientPool, selected_idx: Optional[int]) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for entry in pool.upload_bots:
        suffix = " [Selected]" if selected_idx == entry.index else ""
        rows.append([(f"{entry.label}{suffix}", f"clone:bot:{entry.index}")])
    rows.append([("Cancel", "clone:cancel")])
    return _to_markup(rows)


def _build_user_picker_markup(pool: ClientPool, selected_idx: Optional[int]) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for entry in pool.userbots:
        suffix = " [Selected]" if selected_idx == entry.index else ""
        rows.append([(f"{entry.label}{suffix}", f"clone:user:{entry.index}")])
    rows.append([("Cancel", "clone:cancel")])
    return _to_markup(rows)


async def _safe_edit(message: Message, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None) -> None:
    try:
        try:
            await message.edit_text(text, reply_markup=reply_markup, **link_preview_kwargs(True))
        except TypeError:
            await message.edit_text(text, reply_markup=reply_markup)
    except MessageNotModified:
        pass
    except FloodWait as e:
        wait_s = int(getattr(e, "value", 0) or 0)
        if wait_s > 0:
            await asyncio.sleep(min(wait_s + 1, 10))
    except Exception as e:
        LOGGER(__name__).debug(f"Ignored progress edit error: {e}")


async def _resolve_chat_with_peer_warmup(client: Client, chat_ref):
    """Resolve chat_ref, warming the in-memory session peer cache via get_dialogs on miss."""
    try:
        return await client.get_chat(chat_ref)
    except Exception as first_err:
        # Fresh SESSION_STRING sessions start with an empty peer table until dialogs are scanned
        if hasattr(client, "get_dialogs"):
            try:
                async for _ in client.get_dialogs(limit=250):
                    pass
                return await client.get_chat(chat_ref)
            except Exception:
                pass
        raise first_err


async def _fetch_forum_topics(client: Client, chat_id: int) -> list[TopicInfo]:
    """Fetch all forum topics using Kurigram high-level API with raw MTProto fallback."""
    topics: dict[int, TopicInfo] = {}

    # 1. Try Kurigram/Pyrogram high-level client.get_forum_topics first
    if hasattr(client, "get_forum_topics"):
        try:
            async for ft in client.get_forum_topics(chat_id):
                tid = getattr(ft, "id", None) or getattr(ft, "message_thread_id", None)
                title = (
                    getattr(ft, "title", None)
                    or getattr(ft, "name", None)
                    or (f"Topic {tid}" if tid is not None else None)
                )
                if tid is not None and title is not None:
                    topics[int(tid)] = TopicInfo(
                        topic_id=int(tid),
                        title=str(title),
                        icon_color=getattr(ft, "icon_color", None),
                        icon_emoji_id=(
                            getattr(ft, "icon_custom_emoji_id", None)
                            or getattr(ft, "icon_emoji_id", None)
                        ),
                        is_closed=bool(getattr(ft, "is_closed", False)),
                        is_general=(int(tid) == 1),
                    )
        except Exception as e:
            LOGGER(__name__).warning(f"High-level get_forum_topics fallback triggered: {e}")

    # 2. Fallback to raw MTProto GetForumTopics (messages.* in Kurigram 2.2+, channels.* in older layers)
    if not topics:
        msg_fn = getattr(getattr(raw.functions, "messages", None), "GetForumTopics", None)
        ch_fn = getattr(getattr(raw.functions, "channels", None), "GetForumTopics", None)
        raw_fn = msg_fn or ch_fn
        peer_arg = "peer" if msg_fn is not None else "channel"

        if raw_fn is not None:
            try:
                peer = await client.resolve_peer(chat_id)
                offset_date = 0
                offset_id = 0
                offset_topic = 0

                for _ in range(50):  # up to 5,000 topics safety cap
                    try:
                        req_kwargs = {
                            peer_arg: peer,
                            "offset_date": offset_date,
                            "offset_id": offset_id,
                            "offset_topic": offset_topic,
                            "limit": 100,
                        }
                        res = await client.invoke(raw_fn(**req_kwargs))
                    except FloodWait as e:
                        wait_s = int(getattr(e, "value", 0) or 0)
                        await asyncio.sleep(wait_s + 1)
                        continue

                    raw_topics = getattr(res, "topics", None) or []
                    if not raw_topics:
                        break

                    messages_by_id = {
                        getattr(m, "id", 0): m for m in (getattr(res, "messages", None) or [])
                    }

                    added = 0
                    last_topic = None
                    for rt in raw_topics:
                        tid = getattr(rt, "id", None)
                        title = getattr(rt, "title", None)
                        if tid is None or title is None:
                            continue
                        if tid not in topics:
                            added += 1
                        topics[int(tid)] = TopicInfo(
                            topic_id=int(tid),
                            title=str(title),
                            icon_color=getattr(rt, "icon_color", None),
                            icon_emoji_id=getattr(rt, "icon_emoji_id", None),
                            is_closed=bool(getattr(rt, "closed", False)),
                            is_general=(int(tid) == 1),
                        )
                        last_topic = rt

                    if len(raw_topics) < 100 or added == 0 or last_topic is None:
                        break

                    offset_topic = getattr(last_topic, "id", 0)
                    offset_id = getattr(last_topic, "top_message", 0)
                    top_msg = messages_by_id.get(offset_id)
                    offset_date = getattr(top_msg, "date", 0) if top_msg else 0
            except Exception as e:
                LOGGER(__name__).warning(f"Raw GetForumTopics failed: {e}")

    # Guarantee General topic (id=1) appears first if present or implied in forum
    if 1 not in topics:
        topics[1] = TopicInfo(topic_id=1, title="General", is_general=True)

    ordered = sorted(topics.values(), key=lambda t: (0 if t.topic_id == 1 else 1, t.topic_id))
    return ordered


async def _create_target_topic(
    primary_client: Client,
    fallback_client: Optional[Client],
    target_chat_id: int,
    topic: TopicInfo,
) -> Optional[int]:
    """Create a forum topic in target chat preserving title, color, and custom emoji."""
    clients = [primary_client] + ([fallback_client] if fallback_client else [])

    msg_create_fn = getattr(getattr(raw.functions, "messages", None), "CreateForumTopic", None)
    ch_create_fn = getattr(getattr(raw.functions, "channels", None), "CreateForumTopic", None)
    raw_create_fn = msg_create_fn or ch_create_fn
    peer_arg = "peer" if msg_create_fn is not None else "channel"

    for client in clients:
        for attempt in range(2):
            try:
                if hasattr(client, "create_forum_topic"):
                    created = None
                    try:
                        kwargs = {"chat_id": target_chat_id, "title": topic.title}
                        if topic.icon_color is not None:
                            kwargs["icon_color"] = topic.icon_color
                        if topic.icon_emoji_id is not None:
                            kwargs["icon_emoji_id"] = str(topic.icon_emoji_id)
                        created = await client.create_forum_topic(**kwargs)
                    except TypeError:
                        try:
                            # Kurigram / forks using positional (chat_id, title/name)
                            created = await client.create_forum_topic(target_chat_id, topic.title)
                        except TypeError:
                            created = None
                    if created is not None:
                        new_id = getattr(created, "id", None) or getattr(created, "message_thread_id", None)
                        if new_id:
                            return int(new_id)

                if raw_create_fn is not None:
                    peer = await client.resolve_peer(target_chat_id)
                    req_kwargs = {
                        peer_arg: peer,
                        "title": topic.title,
                        "icon_color": topic.icon_color,
                        "icon_emoji_id": topic.icon_emoji_id,
                        "random_id": random.randint(1, 2**63 - 1),
                    }
                    updates = await client.invoke(raw_create_fn(**req_kwargs))
                    for upd in getattr(updates, "updates", []) or []:
                        msg = getattr(upd, "message", None)
                        if msg and getattr(msg, "id", None):
                            return int(msg.id)
            except FloodWait as e:
                wait_s = int(getattr(e, "value", 0) or 0)
                if wait_s > 0 and attempt == 0:
                    await asyncio.sleep(wait_s + 1)
                    continue
            except Exception as e:
                LOGGER(__name__).warning(
                    f"Create topic '{topic.title}' failed with client {client.name}: {e}"
                )
                break
    return None


async def _collect_topic_message_ids(
    user_client: Client,
    source_chat_id: int,
    topic_id: int,
    is_forum: bool,
) -> list[int]:
    """Return message IDs belonging to a topic (or entire chat) in chronological order."""
    msg_ids: list[int] = []

    if is_forum and topic_id > 1:
        peer = await user_client.resolve_peer(source_chat_id)
        offset_id = 0
        while True:
            try:
                res = await user_client.invoke(
                    raw.functions.messages.GetReplies(
                        peer=peer,
                        msg_id=topic_id,
                        offset_id=offset_id,
                        offset_date=0,
                        add_offset=0,
                        limit=100,
                        max_id=0,
                        min_id=0,
                        hash=0,
                    )
                )
            except FloodWait as e:
                wait_s = int(getattr(e, "value", 0) or 0)
                await asyncio.sleep(wait_s + 1)
                continue
            except Exception as e:
                LOGGER(__name__).error(f"GetReplies failed for topic {topic_id}: {e}")
                break

            batch = getattr(res, "messages", None) or []
            if not batch:
                break

            for m in batch:
                mid = getattr(m, "id", None)
                if mid and mid != topic_id:
                    msg_ids.append(mid)

            last_id = getattr(batch[-1], "id", 0)
            if not last_id or last_id == offset_id or len(batch) < 100:
                break
            offset_id = last_id

        msg_ids.sort()
        return msg_ids

    if is_forum and topic_id == 1:
        # Try GetReplies on General topic (id=1) first
        try:
            peer = await user_client.resolve_peer(source_chat_id)
            offset_id = 0
            while True:
                try:
                    res = await user_client.invoke(
                        raw.functions.messages.GetReplies(
                            peer=peer,
                            msg_id=1,
                            offset_id=offset_id,
                            offset_date=0,
                            add_offset=0,
                            limit=100,
                            max_id=0,
                            min_id=0,
                            hash=0,
                        )
                    )
                except FloodWait as e:
                    wait_s = int(getattr(e, "value", 0) or 0)
                    await asyncio.sleep(wait_s + 1)
                    continue

                batch = getattr(res, "messages", None) or []
                if not batch:
                    break
                for m in batch:
                    mid = getattr(m, "id", None)
                    if mid and mid != 1:
                        msg_ids.append(mid)
                last_id = getattr(batch[-1], "id", 0)
                if not last_id or last_id == offset_id or len(batch) < 100:
                    break
                offset_id = last_id
        except Exception as e:
            LOGGER(__name__).debug(f"GetReplies(1) fallback to history scan: {e}")

        if not msg_ids:
            # Fallback scan for General topic messages where message_thread_id in (None, 1)
            async for m in user_client.get_chat_history(source_chat_id):
                thread_id = getattr(m, "message_thread_id", None)
                if thread_id in (None, 1) and not is_service_or_empty_message(m):
                    msg_ids.append(m.id)

        msg_ids.sort()
        return msg_ids

    # Non-forum channel or regular group: collect all history chronologically
    async for m in user_client.get_chat_history(source_chat_id):
        if not is_service_or_empty_message(m):
            msg_ids.append(m.id)
    msg_ids.sort()
    return msg_ids


async def _fetch_messages_by_ids(
    user_client: Client,
    chat_id: int,
    msg_ids: list[int],
) -> list[Message]:
    """Fetch full Pyrogram Message objects in chunks of 100."""
    messages: list[Message] = []
    for i in range(0, len(msg_ids), 100):
        chunk = msg_ids[i : i + 100]
        for attempt in range(2):
            try:
                res = await user_client.get_messages(chat_id, chunk)
                if isinstance(res, list):
                    messages.extend([m for m in res if m is not None])
                elif res is not None:
                    messages.append(res)
                break
            except FloodWait as e:
                wait_s = int(getattr(e, "value", 0) or 0)
                if wait_s > 0 and attempt == 0:
                    await asyncio.sleep(wait_s + 1)
                    continue
                raise
    messages.sort(key=lambda m: m.id)
    return messages


def _thread_kwargs(target_is_forum: bool, target_topic_id: Optional[int]) -> dict:
    """Pass message_thread_id only for non-General forum topics (Telegram routes None to General)."""
    if target_is_forum and target_topic_id and target_topic_id != 1:
        return {"message_thread_id": target_topic_id}
    return {}


async def _clone_single_message(
    user_client: Client,
    upload_bot: Client,
    src_msg: Message,
    target_chat_id: int,
    target_is_forum: bool,
    target_topic_id: Optional[int],
    is_premium: bool,
) -> bool:
    """Download a single message from source via userbot and upload it to exact target topic."""
    if is_service_or_empty_message(src_msg):
        return False

    t_kw = _thread_kwargs(target_is_forum, target_topic_id)
    raw_caption, raw_caption_entities = get_raw_text(
        src_msg.caption, src_msg.caption_entities
    )
    raw_text, raw_text_entities = get_raw_text(src_msg.text, src_msg.entities)

    # 1. Poll message
    if src_msg.poll:
        poll = src_msg.poll
        options = [opt.text for opt in (poll.options or [])]
        if len(options) >= 2:
            for attempt in range(2):
                try:
                    try:
                        await upload_bot.send_poll(
                            chat_id=target_chat_id,
                            question=poll.question,
                            options=options,
                            is_anonymous=poll.is_anonymous,
                            allows_multiple_answers=poll.allows_multiple_answers,
                            **t_kw,
                        )
                    except TypeError:
                        poll_opts = (
                            [_PollOption(text=opt) for opt in options]
                            if _PollOption is not None
                            else options
                        )
                        await upload_bot.send_poll(
                            chat_id=target_chat_id,
                            question=poll.question,
                            options=poll_opts,
                            is_anonymous=poll.is_anonymous,
                            allows_multiple_answers=poll.allows_multiple_answers,
                            **t_kw,
                        )
                    return True
                except FloodWait as e:
                    wait_s = int(getattr(e, "value", 0) or 0)
                    if wait_s > 0 and attempt == 0:
                        await asyncio.sleep(wait_s + 1)
                        continue
                    raise
                except Exception as e:
                    LOGGER(__name__).warning(f"Skipping poll msg {src_msg.id}: {e}")
                    return False
        return False

    # 2. Downloadable media message
    has_media = any(
        getattr(src_msg, attr, None)
        for attr in (
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "video_note",
            "animation",
            "sticker",
        )
    )

    if has_media:
        max_size = 2 * 2097152000 if is_premium else 2097152000
        media_obj = (
            src_msg.document
            or src_msg.video
            or src_msg.audio
            or src_msg.animation
            or src_msg.voice
            or src_msg.video_note
        )
        file_size = getattr(media_obj, "file_size", 0) or 0
        if file_size > max_size:
            LOGGER(__name__).warning(
                f"Skipping oversized media msg {src_msg.id} ({file_size} bytes)"
            )
            return False

        filename = get_file_name(src_msg.id, src_msg)
        download_path = get_download_path(f"clone_{src_msg.chat.id}_{src_msg.id}", filename)
        media_path = None
        thumb_path = None

        try:
            for attempt in range(2):
                try:
                    media_path = await src_msg.download(file_name=download_path)
                    break
                except FloodWait as e:
                    wait_s = int(getattr(e, "value", 0) or 0)
                    if wait_s > 0 and attempt == 0:
                        await asyncio.sleep(wait_s + 1)
                        continue
                    raise

            if not media_path or not os.path.exists(media_path) or os.path.getsize(media_path) == 0:
                return False

            cur_ents = raw_caption_entities or None
            for attempt in range(2):
                try:
                    if src_msg.photo:
                        await upload_bot.send_photo(
                            chat_id=target_chat_id,
                            photo=media_path,
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )
                    elif src_msg.video:
                        duration, _, _, width, height = await get_media_info(media_path)
                        width = width or getattr(src_msg.video, "width", None) or 640
                        height = height or getattr(src_msg.video, "height", None) or 480
                        duration = duration or getattr(src_msg.video, "duration", 0) or 0
                        thumb_path = await get_video_thumbnail(media_path, duration)
                        await upload_bot.send_video(
                            chat_id=target_chat_id,
                            video=media_path,
                            duration=duration,
                            width=width,
                            height=height,
                            thumb=thumb_path,
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            supports_streaming=True,
                            **t_kw,
                        )
                    elif src_msg.audio:
                        duration, artist, title, _, _ = await get_media_info(media_path)
                        await upload_bot.send_audio(
                            chat_id=target_chat_id,
                            audio=media_path,
                            duration=duration or getattr(src_msg.audio, "duration", 0) or 0,
                            performer=artist or getattr(src_msg.audio, "performer", None),
                            title=title or getattr(src_msg.audio, "title", None),
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )
                    elif src_msg.voice:
                        await upload_bot.send_voice(
                            chat_id=target_chat_id,
                            voice=media_path,
                            duration=getattr(src_msg.voice, "duration", 0) or 0,
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )
                    elif src_msg.video_note:
                        await upload_bot.send_video_note(
                            chat_id=target_chat_id,
                            video_note=media_path,
                            duration=getattr(src_msg.video_note, "duration", 0) or 0,
                            length=getattr(src_msg.video_note, "length", 0) or 0,
                            **t_kw,
                        )
                    elif src_msg.animation:
                        await upload_bot.send_animation(
                            chat_id=target_chat_id,
                            animation=media_path,
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )
                    elif src_msg.sticker:
                        await upload_bot.send_sticker(
                            chat_id=target_chat_id,
                            sticker=media_path,
                            **t_kw,
                        )
                    else:
                        await upload_bot.send_document(
                            chat_id=target_chat_id,
                            document=media_path,
                            file_name=filename,
                            caption=raw_caption,
                            caption_entities=cur_ents,
                            **t_kw,
                        )
                    return True
                except FloodWait as e:
                    wait_s = int(getattr(e, "value", 0) or 0)
                    if wait_s > 0 and attempt == 0:
                        await asyncio.sleep(wait_s + 1)
                        continue
                    raise
                except BadRequest as e:
                    if "ENTITY_TEXT_INVALID" in str(e) and attempt == 0:
                        cur_ents = None
                        continue
                    raise
        finally:
            if thumb_path:
                cleanup_download(thumb_path)
            if media_path:
                cleanup_download(media_path)
        return False

    # 3. Pure text message
    if raw_text or raw_caption:
        txt = raw_text or raw_caption
        ents = (raw_text_entities if raw_text else raw_caption_entities) or None
        for attempt in range(2):
            try:
                try:
                    await upload_bot.send_message(
                        chat_id=target_chat_id,
                        text=txt,
                        entities=ents,
                        **link_preview_kwargs(False),
                        **t_kw,
                    )
                except TypeError:
                    await upload_bot.send_message(
                        chat_id=target_chat_id,
                        text=txt,
                        entities=ents,
                        **t_kw,
                    )
                return True
            except FloodWait as e:
                wait_s = int(getattr(e, "value", 0) or 0)
                if wait_s > 0 and attempt == 0:
                    await asyncio.sleep(wait_s + 1)
                    continue
                raise
            except BadRequest as e:
                if "ENTITY_TEXT_INVALID" in str(e) and attempt == 0:
                    ents = None
                    continue
                raise

    return False


async def _clone_media_group(
    upload_bot: Client,
    group_msgs: list[Message],
    target_chat_id: int,
    target_is_forum: bool,
    target_topic_id: Optional[int],
) -> int:
    """Download and upload a Telegram media album into the exact target topic."""
    t_kw = _thread_kwargs(target_is_forum, target_topic_id)
    valid_media = []
    temp_paths: list[str] = []

    try:
        for msg in group_msgs:
            if not (msg.photo or msg.video or msg.document or msg.audio):
                continue
            filename = get_file_name(msg.id, msg)
            dl_path = get_download_path(f"clone_grp_{msg.chat.id}_{msg.id}", filename)
            path = None
            for attempt in range(2):
                try:
                    path = await msg.download(file_name=dl_path)
                    break
                except FloodWait as e:
                    wait_s = int(getattr(e, "value", 0) or 0)
                    if wait_s > 0 and attempt == 0:
                        await asyncio.sleep(wait_s + 1)
                        continue
                    raise
            if not path or not os.path.exists(path):
                continue
            temp_paths.append(path)
            cap, ents = get_raw_text(msg.caption, msg.caption_entities)
            if msg.photo:
                valid_media.append(InputMediaPhoto(media=path, caption=cap, caption_entities=ents or None))
            elif msg.video:
                valid_media.append(InputMediaVideo(media=path, caption=cap, caption_entities=ents or None))
            elif msg.document:
                valid_media.append(InputMediaDocument(media=path, caption=cap, caption_entities=ents or None))
            elif msg.audio:
                valid_media.append(InputMediaAudio(media=path, caption=cap, caption_entities=ents or None))

        if not valid_media:
            return 0

        for attempt in range(2):
            try:
                await upload_bot.send_media_group(
                    chat_id=target_chat_id,
                    media=valid_media,
                    **t_kw,
                )
                return len(valid_media)
            except FloodWait as e:
                wait_s = int(getattr(e, "value", 0) or 0)
                if wait_s > 0 and attempt == 0:
                    await asyncio.sleep(wait_s + 1)
                    continue
                raise
            except BadRequest as e:
                if "ENTITY_TEXT_INVALID" in str(e) and attempt == 0:
                    for item in valid_media:
                        item.caption_entities = None
                    continue
                raise
    except Exception as e:
        LOGGER(__name__).warning(f"Album send failed, falling back to individual uploads: {e}")
        sent = 0
        for item in valid_media:
            try:
                if isinstance(item, InputMediaPhoto):
                    await upload_bot.send_photo(target_chat_id, item.media, caption=item.caption, **t_kw)
                elif isinstance(item, InputMediaVideo):
                    await upload_bot.send_video(target_chat_id, item.media, caption=item.caption, **t_kw)
                elif isinstance(item, InputMediaDocument):
                    await upload_bot.send_document(target_chat_id, item.media, caption=item.caption, **t_kw)
                elif isinstance(item, InputMediaAudio):
                    await upload_bot.send_audio(target_chat_id, item.media, caption=item.caption, **t_kw)
                sent += 1
            except Exception as ind_err:
                LOGGER(__name__).error(f"Individual album item upload failed: {ind_err}")
        return sent
    finally:
        for p in temp_paths:
            cleanup_download(p)
    return 0


async def _sync_chat_metadata(
    session: CloneSession,
    upload_bot: Client,
    user_client: Client,
) -> list[str]:
    """Clone group/channel Name, Bio/Description, and Profile Photo (DP)."""
    cloned: list[str] = []
    report = session.target_report
    if not report or not report.can_change_info:
        return cloned

    target_id = session.target_chat_id
    clients = [upload_bot, user_client]
    service_msgs_to_delete: list[int] = []

    # 1. Clone Chat Name / Title
    if session.source_title:
        for client in clients:
            try:
                res = await client.set_chat_title(target_id, session.source_title)
                if getattr(res, "id", None):
                    service_msgs_to_delete.append(res.id)
                cloned.append("Name")
                session.target_title = session.source_title
                break
            except ChatNotModified:
                cloned.append("Name")
                break
            except Exception as e:
                LOGGER(__name__).debug(f"set_chat_title with {client.name}: {e}")

    # 2. Clone Chat Bio / Description
    if session.source_description is not None:
        for client in clients:
            try:
                await client.set_chat_description(target_id, session.source_description)
                cloned.append("Bio")
                break
            except ChatNotModified:
                cloned.append("Bio")
                break
            except Exception as e:
                LOGGER(__name__).debug(f"set_chat_description with {client.name}: {e}")

    # 3. Clone Profile Photo (DP)
    if session.source_has_photo and session.source_photo_file_id:
        dp_path = None
        try:
            dp_target = get_download_path(f"clone_dp_{session.source_chat_id}", "chat_dp.jpg")
            dp_path = await user_client.download_media(
                session.source_photo_file_id, file_name=dp_target
            )
            if dp_path and os.path.exists(dp_path):
                for client in clients:
                    try:
                        res = await client.set_chat_photo(target_id, photo=dp_path)
                        if getattr(res, "id", None):
                            service_msgs_to_delete.append(res.id)
                        cloned.append("DP")
                        break
                    except Exception as e:
                        LOGGER(__name__).debug(f"set_chat_photo with {client.name}: {e}")
        except Exception as e:
            LOGGER(__name__).warning(f"Failed to download/clone DP: {e}")
        finally:
            if dp_path:
                cleanup_download(dp_path)

    # 4. Clean up "Title / Photo changed" service messages if Delete Messages is enabled
    if report.can_delete_messages and service_msgs_to_delete:
        try:
            await upload_bot.delete_messages(target_id, service_msgs_to_delete)
        except Exception:
            pass

    return cloned


async def _execute_clone_job(
    session: CloneSession,
    status_msg: Message,
    pool: ClientPool,
    get_semaphore: Callable[[], Optional[asyncio.Semaphore]],
) -> None:
    """Run the full Meta + Topics + Exact-Topic Files cloning pipeline."""
    start_time = time()
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    if not upload_entry or not user_entry:
        await _safe_edit(status_msg, "**❌ Clone aborted:** Selected bot or userbot is unavailable.")
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    upload_bot = upload_entry.client
    user_client = user_entry.client
    cancel_markup = _to_markup([[("Cancel Clone", "clone:stop")]])

    # Determine selected topics (or single virtual bucket for non-forum chats)
    if session.source_is_forum:
        selected_topics = [
            t for t in session.source_topics if t.topic_id in session.selected_topic_ids
        ]
        if not selected_topics:
            selected_topics = list(session.source_topics)
    else:
        selected_topics = [TopicInfo(topic_id=0, title=session.source_title or "All Messages")]

    progress_list = [TopicProgress(topic_id=t.topic_id, title=t.title) for t in selected_topics]
    progress_by_id = {tp.topic_id: tp for tp in progress_list}

    meta_done = False
    meta_status = "Cloning Name, Bio & DP..."
    topics_created = 0
    total_topics = len(selected_topics)
    last_edit_ts = 0.0

    async def refresh_ui(force: bool = False):
        nonlocal last_edit_ts
        now = time()
        if not force and (now - last_edit_ts) < 3.0:
            return
        last_edit_ts = now
        pct = calculate_clone_percent(meta_done, topics_created, total_topics, progress_list)
        text = format_clone_progress_text(
            session.target_title or str(session.target_chat_id),
            pct,
            meta_status,
            progress_list,
        )
        await _safe_edit(status_msg, text, reply_markup=cancel_markup)

    cloned_meta_items: list[str] = []
    cancelled = False

    try:
        await refresh_ui(force=True)

        # Phase 1: Sync Name, Bio & DP
        cloned_meta_items = await _sync_chat_metadata(session, upload_bot, user_client)
        meta_done = True
        meta_status = (
            f"Cloned {', '.join(cloned_meta_items)}"
            if cloned_meta_items
            else "Skipped (Change Group Info OFF)"
        )
        await refresh_ui(force=True)

        if session.cancel_event.is_set():
            cancelled = True
            raise asyncio.CancelledError()

        # Phase 2: Map / Create Forum Topics in Target Forum
        topic_map: dict[int, Optional[int]] = {}
        existing_target_by_name: dict[str, int] = {}

        if session.source_is_forum and session.target_is_forum:
            try:
                existing_topics = await _fetch_forum_topics(user_client, session.target_chat_id)
                for et in existing_topics:
                    existing_target_by_name[et.title.strip().lower()] = et.topic_id
            except Exception as e:
                LOGGER(__name__).debug(f"Could not list existing target topics: {e}")

            for t in selected_topics:
                if session.cancel_event.is_set():
                    cancelled = True
                    raise asyncio.CancelledError()

                if t.topic_id == 1:
                    topic_map[1] = 1
                    topics_created += 1
                    continue

                existing_id = existing_target_by_name.get(t.title.strip().lower())
                if existing_id:
                    topic_map[t.topic_id] = existing_id
                else:
                    created_id = await _create_target_topic(
                        upload_bot, user_client, session.target_chat_id, t
                    )
                    topic_map[t.topic_id] = created_id
                    await asyncio.sleep(0.6)
                topics_created += 1
                await refresh_ui()
        else:
            for t in selected_topics:
                topic_map[t.topic_id] = None
                topics_created += 1

        await refresh_ui(force=True)

        # Phase 3: Clone Messages & Files into Exact Topics
        semaphore = get_semaphore()

        for topic in selected_topics:
            if session.cancel_event.is_set():
                cancelled = True
                raise asyncio.CancelledError()

            tp = progress_by_id[topic.topic_id]
            tp.status = "running"
            target_tid = topic_map.get(topic.topic_id)
            await refresh_ui(force=True)

            msg_ids = await _collect_topic_message_ids(
                user_client,
                session.source_chat_id,
                topic.topic_id,
                session.source_is_forum,
            )

            if not msg_ids:
                tp.status = "empty"
                await refresh_ui(force=True)
                continue

            full_messages = await _fetch_messages_by_ids(
                user_client, session.source_chat_id, msg_ids
            )
            clonable = [m for m in full_messages if not is_service_or_empty_message(m)]
            tp.skipped_count += len(full_messages) - len(clonable)

            if not clonable:
                tp.status = "empty"
                await refresh_ui(force=True)
                continue

            tp.total_items = len(clonable)
            processed_groups: set[str] = set()
            idx = 0

            while idx < len(clonable):
                if session.cancel_event.is_set():
                    cancelled = True
                    raise asyncio.CancelledError()

                msg = clonable[idx]
                mgid = getattr(msg, "media_group_id", None)

                async def _transfer():
                    nonlocal idx
                    if mgid:
                        if mgid in processed_groups:
                            idx += 1
                            return
                        processed_groups.add(mgid)
                        album_msgs = [m for m in clonable[idx:] if getattr(m, "media_group_id", None) == mgid]
                        # Advance past contiguous album items
                        while idx < len(clonable) and getattr(clonable[idx], "media_group_id", None) == mgid:
                            idx += 1
                        sent_cnt = await _clone_media_group(
                            upload_bot,
                            album_msgs,
                            session.target_chat_id,
                            session.target_is_forum,
                            target_tid,
                        )
                        if sent_cnt > 0:
                            tp.uploaded_count += sent_cnt
                        else:
                            tp.failed_count += len(album_msgs)
                    else:
                        idx += 1
                        ok = await _clone_single_message(
                            user_client,
                            upload_bot,
                            msg,
                            session.target_chat_id,
                            session.target_is_forum,
                            target_tid,
                            user_entry.is_premium,
                        )
                        if ok:
                            tp.uploaded_count += 1
                        else:
                            tp.skipped_count += 1

                try:
                    if semaphore:
                        async with semaphore:
                            await _transfer()
                    else:
                        await _transfer()
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                except Exception as e:
                    LOGGER(__name__).error(
                        f"Clone failed on topic '{topic.title}' msg {msg.id}: {e}"
                    )
                    tp.failed_count += 1

                await refresh_ui()
                if PyroConf.CLONE_DELAY > 0:
                    await asyncio.sleep(PyroConf.CLONE_DELAY)

            if tp.uploaded_count == 0 and tp.failed_count == 0:
                tp.status = "empty"
            elif tp.failed_count > 0:
                tp.status = "failed"
            else:
                tp.status = "done"
            await refresh_ui(force=True)

    except asyncio.CancelledError:
        cancelled = True
    except Exception as e:
        LOGGER(__name__).error(f"Unexpected error in /clonechat execution: {e}")
        await _safe_edit(
            status_msg,
            f"**❌ Clone stopped due to an error:**\n`{e}`\n\nCheck `/logs` for details.",
        )
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    elapsed = time() - start_time
    summary = format_completion_summary(
        source_title=session.source_title or str(session.source_chat_id),
        target_title=session.target_title or str(session.target_chat_id),
        cloned_meta_items=cloned_meta_items,
        topic_progress=progress_list,
        elapsed_seconds=elapsed,
        cancelled=cancelled,
    )
    await _safe_edit(status_msg, summary, reply_markup=None)
    CLONE_SESSIONS.pop(session.user_id, None)


def _format_preflight_summary(session: CloneSession, pool: ClientPool) -> str:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    report = session.target_report

    if session.source_is_forum:
        chosen = [t.title for t in session.source_topics if t.topic_id in session.selected_topic_ids]
        topic_line = ", ".join(chosen[:8]) + (f" (+{len(chosen) - 8} more)" if len(chosen) > 8 else "")
        src_kind = f"Forum ({len(chosen)}/{len(session.source_topics)} topics)"
    else:
        topic_line = "All Messages"
        src_kind = "Channel / Group"

    def _flag(val: bool) -> str:
        return "ON" if val else "OFF"

    lines = [
        "**Preparing Chat Clone...**",
        f"Source: `{session.source_title}` ({src_kind})",
        f"Target: `{session.target_title}`",
        f"Topics: `{topic_line}`",
        f"Upload Bot: `{upload_entry.label if upload_entry else 'Primary'}`",
        f"Userbot: `{user_entry.label if user_entry else 'Account 1'}`",
        "",
        "**Target Admin Permissions:**",
        f"• Change Group Info: `{_flag(report.can_change_info if report else False)}`",
        f"• Manage Topics: `{_flag(report.can_manage_topics if report else False)}`",
        f"• Post Messages: `{_flag(report.can_post_messages if report else False)}`",
        f"• Delete Messages: `{_flag(report.can_delete_messages if report else False)}`",
    ]

    if report and report.warnings:
        lines.append("")
        lines.append("**Notes:**")
        for w in report.warnings:
            lines.append(f"• {w}")

    return "\n".join(lines)


async def handle_clone_text_input(
    bot: Client,
    message: Message,
    pool: ClientPool,
) -> bool:
    """Process source/target chat link text replies during an active /clonechat session."""
    user_id = message.from_user.id if message.from_user else 0
    session = CLONE_SESSIONS.get(user_id)
    if not session or session.state not in ("AWAITING_SOURCE", "AWAITING_TARGET"):
        return False

    raw_text = (message.text or "").strip()
    if not raw_text:
        return False

    # Step 2: Source Chat Link / ID
    if session.state == "AWAITING_SOURCE":
        try:
            chat_ref = parse_chat_reference(raw_text)
        except ValueError as e:
            await message.reply(
                f"**❌ {e}**\n\nPaste `@username`, `-100id`, or a `t.me` link (e.g. `https://t.me/c/19847261/1`)."
            )
            return True

        user_entry = pool.get_userbot(session.userbot_idx or 0)
        if not user_entry:
            await message.reply("**❌ Selected userbot is not connected.** Run `/clonechat` again.")
            CLONE_SESSIONS.pop(user_id, None)
            return True

        checking = await message.reply("🔍 **Inspecting source chat & topics...**")
        try:
            src_chat = await _resolve_chat_with_peer_warmup(user_entry.client, chat_ref)
        except Exception as e:
            await _safe_edit(
                checking,
                "**❌ Cannot access source chat.**\n"
                f"Make sure `{user_entry.label}` has joined this channel/group.\n\n"
                f"**Details:** `{e}`",
            )
            return True

        if getattr(src_chat, "id", None) is None:
            await _safe_edit(
                checking,
                "**❌ Source chat is not joined by the userbot yet.**\n"
                f"Join this chat with `{user_entry.label}` first, then send its `@username`, `-100id`, or `t.me/c/...` link.",
            )
            return True

        session.source_chat_id = src_chat.id
        session.source_title = getattr(src_chat, "title", None) or getattr(src_chat, "first_name", None) or str(src_chat.id)
        session.source_description = getattr(src_chat, "description", None) or ""
        forum_type = getattr(ChatType, "FORUM", None)
        session.source_is_forum = bool(
            getattr(src_chat, "is_forum", False)
            or (forum_type is not None and getattr(src_chat, "type", None) == forum_type)
        )
        photo = getattr(src_chat, "photo", None)
        session.source_has_photo = bool(photo and getattr(photo, "big_file_id", None))
        session.source_photo_file_id = getattr(photo, "big_file_id", None) if photo else None

        if session.source_is_forum:
            topics = await _fetch_forum_topics(user_entry.client, src_chat.id)
            session.source_topics = topics
            session.selected_topic_ids = set()
            session.topic_page = 0
            session.state = "SELECT_TOPICS"

            kb_rows = build_topic_keyboard_rows(topics, session.selected_topic_ids, 0)
            await _safe_edit(
                checking,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(topics)} Topics)\n"
                "Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            session.wizard_msg_id = checking.id
            return True

        # Non-forum channel or group -> proceed straight to Target Chat prompt
        session.source_topics = []
        session.selected_topic_ids = set()
        session.state = "AWAITING_TARGET"
        await _prompt_for_target(checking, session, pool)
        session.wizard_msg_id = checking.id
        return True

    # Step 3: Target Group / Forum Link / ID
    if session.state == "AWAITING_TARGET":
        try:
            target_ref = parse_chat_reference(raw_text)
        except ValueError as e:
            await message.reply(f"**❌ {e}**\n\nSend target `@username`, `-100id`, or `t.me` link.")
            return True

        checking = await message.reply("🔍 **Verifying target group admin permissions...**")
        await _validate_and_confirm_target(checking, session, target_ref, pool)
        return True

    return False


async def _prompt_for_target(msg: Message, session: CloneSession, pool: ClientPool) -> None:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    rows: list[list[tuple[str, str]]] = []
    if PyroConf.FORWARD_CHAT_ID:
        rows.append([(f"Use Configured Chat ({PyroConf.FORWARD_CHAT_ID})", "clone:use_fwd")])
    rows.append([("Cancel", "clone:cancel")])

    await _safe_edit(
        msg,
        "**Send Target Group / Forum Link or ID**\n"
        "Paste `@username`, `-100id` or `t.me` link.\n\n"
        "**Admin Setup Checklist (Target Group):**\n"
        f"Add `{upload_entry.label if upload_entry else 'Upload Bot'}` & `{user_entry.label if user_entry else 'Userbot'}` as Admin with:\n"
        "• `Change Group Info` (Name, Bio & DP)\n"
        "• `Manage Topics` (Forum topics)\n"
        "• `Post Messages` & `Delete Messages`",
        reply_markup=_to_markup(rows),
    )


async def _validate_and_confirm_target(
    status_msg: Message,
    session: CloneSession,
    target_ref,
    pool: ClientPool,
) -> None:
    upload_entry = pool.get_upload_bot(session.upload_bot_idx or 0)
    user_entry = pool.get_userbot(session.userbot_idx or 0)
    if not upload_entry or not user_entry:
        await _safe_edit(status_msg, "**❌ Client session lost.** Run `/clonechat` again.")
        CLONE_SESSIONS.pop(session.user_id, None)
        return

    require_topics = session.source_is_forum and any(
        tid != 1 for tid in session.selected_topic_ids
    )
    report = await check_clone_target_permissions(
        upload_entry.client,
        user_entry.client,
        target_ref,
        require_topics=require_topics,
    )

    if report.error or not report.ok:
        missing_text = "\n".join(f"• {m}" for m in report.missing_required)
        detail = report.error or f"Missing required admin permissions:\n{missing_text}"
        await _safe_edit(
            status_msg,
            f"**❌ Target Group Admin Setup Required**\n\n{detail}\n\n"
            "Enable `Change Group Info`, `Manage Topics`, `Post Messages`, and `Delete Messages` "
            "in Target Group Administrators, then send the Target Link/ID again.",
            reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
        )
        return

    if report.chat_id == session.source_chat_id:
        await _safe_edit(
            status_msg,
            "**❌ Source and Target cannot be the same chat.**\nSend a different Target Group ID or link.",
            reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
        )
        return

    session.target_chat_id = report.chat_id
    session.target_title = report.chat_title
    session.target_is_forum = report.is_forum
    session.target_report = report
    session.state = "READY_CONFIRM"

    summary_text = _format_preflight_summary(session, pool)
    await _safe_edit(
        status_msg,
        summary_text,
        reply_markup=_to_markup([
            [("Start Clone ->", "clone:start")],
            [("Cancel", "clone:cancel")],
        ]),
    )


def register_clone_handlers(
    bot: Client,
    pool: ClientPool,
    track_task: Callable,
    get_semaphore: Callable[[], Optional[asyncio.Semaphore]],
) -> None:
    """Register /clonechat command and interactive inline button callbacks on the main bot."""

    @bot.on_message(filters.command("clonechat") & filters.private)
    async def clonechat_command(_, message: Message):
        user_id = message.from_user.id if message.from_user else 0
        if not is_authorized_user(user_id):
            await message.reply("**❌ You are not authorized to use `/clonechat`.**")
            return

        await pool.refresh_registry()

        existing = CLONE_SESSIONS.get(user_id)
        if existing and existing.state == "RUNNING":
            await message.reply(
                "**⚠️ A `/clonechat` job is already running.**\n"
                "Cancel it first using its **Cancel Clone** button or `/killall`."
            )
            return

        session = CloneSession(
            user_id=user_id,
            chat_id=message.chat.id,
            state="SELECT_BOT",
        )
        CLONE_SESSIONS[user_id] = session

        sent = await message.reply(
            "**Select Upload Bot**\nPick a connected bot for uploads:",
            reply_markup=_build_bot_picker_markup(pool, None),
        )
        session.bot_picker_msg_id = sent.id

    @bot.on_callback_query(filters.regex(r"^clone:"))
    async def clonechat_callback(_, query: CallbackQuery):
        user_id = query.from_user.id if query.from_user else 0
        data = query.data or ""
        session = CLONE_SESSIONS.get(user_id)

        if data == "clone:noop":
            await query.answer()
            return

        if data == "clone:cancel":
            if session and session.running_task and not session.running_task.done():
                session.cancel_event.set()
                session.running_task.cancel()
            CLONE_SESSIONS.pop(user_id, None)
            await query.answer("Clone wizard cancelled.")
            await _safe_edit(query.message, "**Cancelled `/clonechat` session.**")
            return

        if data == "clone:stop":
            if session and session.state == "RUNNING":
                session.cancel_event.set()
                if session.running_task and not session.running_task.done():
                    session.running_task.cancel()
                await query.answer("Stopping clone job...")
            else:
                await query.answer("No active clone job.")
            return

        if not session:
            await query.answer("Session expired. Send /clonechat to start again.", show_alert=True)
            return

        # Step 1a: Upload Bot picked
        if data.startswith("clone:bot:"):
            idx = int(data.split(":")[2])
            if not pool.get_upload_bot(idx):
                await query.answer("Upload bot unavailable.", show_alert=True)
                return
            session.upload_bot_idx = idx
            session.state = "SELECT_USER"
            await query.answer("Upload bot selected")
            await _safe_edit(
                query.message,
                "**Select Upload Bot**\nPick a connected bot for uploads:",
                reply_markup=_build_bot_picker_markup(pool, idx),
            )
            user_msg = await query.message.reply(
                "**Select Userbot Account**\nPick account to read source chat:",
                reply_markup=_build_user_picker_markup(pool, None),
            )
            session.user_picker_msg_id = user_msg.id
            return

        # Step 1b: Userbot Account picked
        if data.startswith("clone:user:"):
            idx = int(data.split(":")[2])
            if not pool.get_userbot(idx):
                await query.answer("Userbot unavailable.", show_alert=True)
                return
            session.userbot_idx = idx
            session.state = "AWAITING_SOURCE"
            await query.answer("Userbot account selected")
            await _safe_edit(
                query.message,
                "**Select Userbot Account**\nPick account to read source chat:",
                reply_markup=_build_user_picker_markup(pool, idx),
            )
            await query.message.reply(
                "**Send Source Chat Link / ID**\n"
                "Paste `@username`, `-100id` or `t.me` link",
                reply_markup=_to_markup([[("Cancel", "clone:cancel")]]),
            )
            return

        # Step 2: Topic toggles / Select All / Pagination / Done
        if data.startswith("clone:topic:"):
            tid = int(data.split(":")[2])
            if tid in session.selected_topic_ids:
                session.selected_topic_ids.remove(tid)
            else:
                session.selected_topic_ids.add(tid)
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer()
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data.startswith("clone:tpage:"):
            session.topic_page = int(data.split(":")[2])
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer()
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data == "clone:tall":
            if len(session.selected_topic_ids) == len(session.source_topics):
                session.selected_topic_ids.clear()
            else:
                session.selected_topic_ids = {t.topic_id for t in session.source_topics}
            kb_rows = build_topic_keyboard_rows(
                session.source_topics, session.selected_topic_ids, session.topic_page
            )
            await query.answer("Updated topic selection")
            await _safe_edit(
                query.message,
                f"**Topic Selection (Forum)**\n"
                f"Source: `{session.source_title}` ({len(session.source_topics)} Topics)\n"
                f"Selected: `{len(session.selected_topic_ids)}` · Tap topics or **Select All**:",
                reply_markup=_to_markup(kb_rows),
            )
            return

        if data == "clone:tdone":
            if not session.selected_topic_ids:
                await query.answer("Please select at least 1 topic first.", show_alert=True)
                return
            session.state = "AWAITING_TARGET"
            await query.answer("Topics confirmed")
            await _prompt_for_target(query.message, session, pool)
            return

        if data == "clone:use_fwd":
            if not PyroConf.FORWARD_CHAT_ID:
                await query.answer("No FORWARD_CHAT_ID configured.", show_alert=True)
                return
            await query.answer("Checking configured forward chat...")
            try:
                target_ref = parse_chat_reference(PyroConf.FORWARD_CHAT_ID)
            except ValueError:
                target_ref = PyroConf.FORWARD_CHAT_ID
            await _validate_and_confirm_target(query.message, session, target_ref, pool)
            return

        # Step 4: Start Cloning
        if data == "clone:start":
            if session.state != "READY_CONFIRM":
                await query.answer("Please finish target setup first.", show_alert=True)
                return
            session.state = "RUNNING"
            session.cancel_event.clear()
            await query.answer("Starting full chat clone...")
            task = track_task(
                _execute_clone_job(session, query.message, pool, get_semaphore)
            )
            session.running_task = task
            return
