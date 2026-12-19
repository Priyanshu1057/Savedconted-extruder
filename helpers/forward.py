# Copyright (C) @TheSmartBisnu
# Channel: https://t.me/itsSmartDev

from dataclasses import dataclass
from typing import Optional

from pyrogram import Client
from pyrogram.enums import ChatMemberStatus, ChatType
from pyrogram.errors import (
    ChatAdminRequired,
    ChatWriteForbidden,
    UserNotParticipant,
    PeerIdInvalid,
    ChannelPrivate,
    ChatForbidden,
)

from helpers.clients import (
    install_pyroblack_peer_compat,
    is_invalid_peer_type_error,
    migrate_legacy_session_peer_types,
    migrate_sqlite_connection_peer_types,
)


@dataclass
class TargetPermissionReport:
    ok: bool
    chat_id: int
    chat_title: str
    is_forum: bool
    can_change_info: bool
    can_manage_topics: bool
    can_post_messages: bool
    can_delete_messages: bool
    userbot_is_admin: bool
    missing_required: list[str]
    warnings: list[str]
    error: Optional[str] = None


def _repair_client_peer_storage(client: Client) -> None:
    """Install PyroBlack legacy peer-type shim and migrate SQLite peer rows for client."""
    install_pyroblack_peer_compat()
    storage = getattr(client, "storage", None)
    conn = getattr(storage, "conn", None)
    if conn is not None:
        try:
            migrate_sqlite_connection_peer_types(conn)
            return
        except Exception:
            pass
    migrate_legacy_session_peer_types()


async def _get_chat_compat(client: Client, chat_ref):
    """Call client.get_chat(), auto-repairing legacy Kurigram 'forum' peer rows on retry."""
    try:
        return await client.get_chat(chat_ref)
    except Exception as exc:
        if is_invalid_peer_type_error(exc):
            _repair_client_peer_storage(client)
            return await client.get_chat(chat_ref)
        raise


async def _get_chat_member_compat(client: Client, chat_id, user_id):
    """Call client.get_chat_member(), auto-repairing legacy 'forum' peer rows on retry."""
    try:
        return await client.get_chat_member(chat_id, user_id)
    except Exception as exc:
        if is_invalid_peer_type_error(exc):
            _repair_client_peer_storage(client)
            return await client.get_chat_member(chat_id, user_id)
        raise


async def resolve_forward_chat_id(raw: str):
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw


async def check_forward_permission(bot: Client, chat_id) -> tuple[bool, str]:
    try:
        chat = await _get_chat_compat(bot, chat_id)
    except (PeerIdInvalid, ChannelPrivate, ChatForbidden, ValueError):
        return False, "Bot is not a member of the configured forward chat or the chat ID is invalid."
    except Exception as e:
        return False, f"Could not resolve forward chat: {e}"

    try:
        member = await _get_chat_member_compat(bot, chat_id, "me")
    except UserNotParticipant:
        return False, "Bot is not a member of the configured forward chat."
    except (ChatAdminRequired, ChatWriteForbidden):
        return False, "Bot does not have permission to send messages in the configured forward chat."
    except Exception as e:
        return False, f"Could not check bot permissions in forward chat: {e}"

    forum_type = getattr(ChatType, "FORUM", None)
    group_or_channel_types = tuple(
        t for t in (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL, forum_type) if t is not None
    )
    if chat.type in group_or_channel_types:
        status = member.status
        if status in (ChatMemberStatus.BANNED, ChatMemberStatus.LEFT):
            return False, "Bot is banned or not present in the configured forward chat."

        if chat.type == ChatType.CHANNEL:
            if not (member.privileges and member.privileges.can_post_messages):
                return False, "Bot does not have 'Post Messages' permission in the configured forward channel."
        else:
            if status == ChatMemberStatus.RESTRICTED:
                if member.permissions and not member.permissions.can_send_media_messages:
                    return False, "Bot is restricted from sending media in the configured forward chat."

    return True, ""


def _extract_privileges(member, chat_type) -> tuple[bool, bool, bool, bool, bool]:
    """Return (is_admin, change_info, manage_topics, post_messages, delete_messages)."""
    status = getattr(member, "status", None)
    if status == ChatMemberStatus.OWNER:
        return True, True, True, True, True

    if status == ChatMemberStatus.ADMINISTRATOR:
        priv = getattr(member, "privileges", None)
        can_change_info = bool(getattr(priv, "can_change_info", False))
        can_manage_topics = bool(getattr(priv, "can_manage_topics", False))
        can_delete = bool(getattr(priv, "can_delete_messages", False))
        if chat_type == ChatType.CHANNEL:
            can_post = bool(getattr(priv, "can_post_messages", False))
        else:
            # In groups/supergroups/forums, admins can always post unless explicitly restricted
            can_post = True
        return True, can_change_info, can_manage_topics, can_post, can_delete

    # Regular member in a group may still post, but cannot manage info/topics
    forum_type = getattr(ChatType, "FORUM", None)
    group_types = tuple(t for t in (ChatType.GROUP, ChatType.SUPERGROUP, forum_type) if t is not None)
    can_post = False
    if chat_type in group_types and status == ChatMemberStatus.MEMBER:
        can_post = True
    return False, False, False, can_post, False


async def check_clone_target_permissions(
    upload_bot: Client,
    user_client: Optional[Client],
    target_ref,
    require_topics: bool = False,
) -> TargetPermissionReport:
    """Verify target group/forum permissions for Upload Bot & Userbot."""
    try:
        chat = await _get_chat_compat(upload_bot, target_ref)
    except (PeerIdInvalid, ChannelPrivate, ChatForbidden, ValueError) as e:
        return TargetPermissionReport(
            ok=False,
            chat_id=0,
            chat_title="",
            is_forum=False,
            can_change_info=False,
            can_manage_topics=False,
            can_post_messages=False,
            can_delete_messages=False,
            userbot_is_admin=False,
            missing_required=["Add Upload Bot as Admin in target chat"],
            warnings=[],
            error=f"Upload bot cannot access target chat: {e}",
        )
    except Exception as e:
        return TargetPermissionReport(
            ok=False,
            chat_id=0,
            chat_title="",
            is_forum=False,
            can_change_info=False,
            can_manage_topics=False,
            can_post_messages=False,
            can_delete_messages=False,
            userbot_is_admin=False,
            missing_required=[],
            warnings=[],
            error=f"Failed to resolve target chat: {e}",
        )

    forum_type = getattr(ChatType, "FORUM", None)
    is_forum = bool(
        getattr(chat, "is_forum", False)
        or (forum_type is not None and getattr(chat, "type", None) == forum_type)
    )
    chat_title = getattr(chat, "title", None) or str(chat.id)

    try:
        bot_member = await _get_chat_member_compat(upload_bot, chat.id, "me")
    except Exception as e:
        return TargetPermissionReport(
            ok=False,
            chat_id=chat.id,
            chat_title=chat_title,
            is_forum=is_forum,
            can_change_info=False,
            can_manage_topics=False,
            can_post_messages=False,
            can_delete_messages=False,
            userbot_is_admin=False,
            missing_required=["Add Upload Bot as Administrator"],
            warnings=[],
            error=f"Upload bot is not a member of target chat: {e}",
        )

    bot_admin, b_info, b_topics, b_post, b_del = _extract_privileges(bot_member, chat.type)

    u_admin = u_info = u_topics = u_del = False
    if user_client is not None:
        try:
            u_member = await _get_chat_member_compat(user_client, chat.id, "me")
            u_admin, u_info, u_topics, _, u_del = _extract_privileges(u_member, chat.type)
        except Exception:
            if hasattr(user_client, "get_dialogs"):
                try:
                    async for _ in user_client.get_dialogs(limit=250):
                        pass
                    u_member = await _get_chat_member_compat(user_client, chat.id, "me")
                    u_admin, u_info, u_topics, _, u_del = _extract_privileges(u_member, chat.type)
                except Exception:
                    u_admin = False
            else:
                u_admin = False

    can_change_info = b_info or u_info
    can_manage_topics = b_topics or u_topics
    can_post_messages = b_post
    can_delete_messages = b_del or u_del

    missing_required: list[str] = []
    warnings: list[str] = []

    if not can_post_messages:
        missing_required.append("Post Messages (Upload Bot)")
    if require_topics and not is_forum:
        warnings.append("Target group does not have Topics (Forum mode) enabled; files will be uploaded into the main chat.")
    elif require_topics and not can_manage_topics:
        missing_required.append("Manage Topics")
    if not can_change_info:
        warnings.append("Change Group Info permission is OFF — Name, Bio & DP cloning will be skipped.")
    if not can_delete_messages:
        warnings.append("Delete Messages permission is OFF — Telegram service messages will not be auto-cleaned.")
    if not bot_admin:
        warnings.append("Upload Bot is not an Administrator in the target chat.")

    return TargetPermissionReport(
        ok=len(missing_required) == 0,
        chat_id=chat.id,
        chat_title=chat_title,
        is_forum=is_forum,
        can_change_info=can_change_info,
        can_manage_topics=can_manage_topics,
        can_post_messages=can_post_messages,
        can_delete_messages=can_delete_messages,
        userbot_is_admin=u_admin,
        missing_required=missing_required,
        warnings=warnings,
    )
