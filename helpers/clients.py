# Multi-client pool for /clonechat Upload Bot & Userbot Account selection

import asyncio
from dataclasses import dataclass
from typing import Optional

from pyrogram import Client
from pyrogram.enums import ParseMode

from logger import LOGGER


def mask_phone_number(phone: Optional[str]) -> str:
    """Format phone numbers like '+91••••••42' for inline account buttons."""
    if not phone:
        return ""
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) < 4:
        return f"+{digits}" if digits else ""
    prefix = f"+{digits[:2]}"
    suffix = digits[-2:]
    return f"{prefix}••••{suffix}"


@dataclass
class UploadBotEntry:
    index: int
    client: Client
    label: str
    username: str
    is_primary: bool = False


@dataclass
class UserbotEntry:
    index: int
    client: Client
    label: str
    user_id: int = 0
    is_premium: bool = False
    is_primary: bool = False


class ClientPool:
    """Tracks the primary bot/userbot plus any extra upload bots & reader accounts."""

    def __init__(
        self,
        primary_bot: Client,
        primary_user: Client,
        api_id: int,
        api_hash: str,
        extra_bot_tokens: Optional[list[str]] = None,
        extra_session_strings: Optional[list[str]] = None,
        max_concurrent_transmissions: int = 8,
    ):
        self.primary_bot = primary_bot
        self.primary_user = primary_user
        self.api_id = api_id
        self.api_hash = api_hash
        self.extra_bot_tokens = extra_bot_tokens or []
        self.extra_session_strings = extra_session_strings or []
        self.max_concurrent_transmissions = max(1, int(max_concurrent_transmissions or 1))
        self.upload_bots: list[UploadBotEntry] = []
        self.userbots: list[UserbotEntry] = []
        self._extra_clients: list[Client] = []
        self._initialized = False

    async def start_extra_clients(self) -> None:
        """Start optional extra upload bots and reader userbots."""
        if self._initialized:
            return

        running_loop = asyncio.get_running_loop()

        # 1. Start extra upload bots (no_updates=True so only primary bot polls updates)
        for idx, token in enumerate(self.extra_bot_tokens, start=2):
            try:
                extra_bot = Client(
                    f"upload_bot_{idx}",
                    api_id=self.api_id,
                    api_hash=self.api_hash,
                    bot_token=token,
                    no_updates=True,
                    in_memory=True,
                    parse_mode=ParseMode.MARKDOWN,
                    max_concurrent_transmissions=self.max_concurrent_transmissions,
                    sleep_threshold=30,
                )
                try:
                    extra_bot.loop = running_loop
                except Exception:
                    pass
                await extra_bot.start()
                self._extra_clients.append(extra_bot)
                LOGGER(__name__).info(
                    f"Started extra upload bot #{idx}: @{extra_bot.me.username}"
                )
            except Exception as e:
                LOGGER(__name__).error(f"Failed to start extra upload bot #{idx}: {e}")

        # 2. Start extra userbot sessions
        for idx, session_str in enumerate(self.extra_session_strings, start=2):
            try:
                extra_user = Client(
                    f"user_session_{idx}",
                    api_id=self.api_id,
                    api_hash=self.api_hash,
                    session_string=session_str,
                    no_updates=True,
                    in_memory=True,
                    max_concurrent_transmissions=self.max_concurrent_transmissions,
                    sleep_threshold=30,
                )
                try:
                    extra_user.loop = running_loop
                except Exception:
                    pass
                await extra_user.start()
                self._extra_clients.append(extra_user)
                LOGGER(__name__).info(
                    f"Started extra userbot #{idx}: {extra_user.me.first_name}"
                )
            except Exception as e:
                LOGGER(__name__).error(f"Failed to start extra userbot #{idx}: {e}")

        self._initialized = True

    async def refresh_registry(self) -> None:
        """Build fresh display labels once primary bot & userbot are connected."""
        self.upload_bots.clear()
        self.userbots.clear()

        # Primary upload bot
        bot_clients = [self.primary_bot] + [
            c for c in self._extra_clients if getattr(c, "bot_token", None)
        ]
        for idx, client in enumerate(bot_clients):
            me = getattr(client, "me", None)
            if me is None:
                try:
                    me = await client.get_me()
                except Exception:
                    me = None
            username = getattr(me, "username", None) or f"UploadBot{idx + 1}"
            label = f"@{username}"
            self.upload_bots.append(
                UploadBotEntry(
                    index=idx,
                    client=client,
                    label=label,
                    username=username,
                    is_primary=(idx == 0),
                )
            )

        # Primary + extra userbots
        user_clients = [self.primary_user] + [
            c for c in self._extra_clients if not getattr(c, "bot_token", None)
        ]
        for idx, client in enumerate(user_clients):
            me = getattr(client, "me", None)
            if me is None:
                try:
                    me = await client.get_me()
                except Exception:
                    me = None
            masked = mask_phone_number(getattr(me, "phone_number", None))
            if masked:
                label = f"Account {idx + 1} ({masked})"
            else:
                name = getattr(me, "first_name", None) or f"User {idx + 1}"
                label = f"Account {idx + 1} ({name})"
            self.userbots.append(
                UserbotEntry(
                    index=idx,
                    client=client,
                    label=label,
                    user_id=getattr(me, "id", 0) or 0,
                    is_premium=bool(getattr(me, "is_premium", False)),
                    is_primary=(idx == 0),
                )
            )

    def get_upload_bot(self, index: int) -> Optional[UploadBotEntry]:
        if 0 <= index < len(self.upload_bots):
            return self.upload_bots[index]
        return None

    def get_userbot(self, index: int) -> Optional[UserbotEntry]:
        if 0 <= index < len(self.userbots):
            return self.userbots[index]
        return None

    async def stop_extra_clients(self) -> None:
        for client in self._extra_clients:
            try:
                await client.stop()
            except Exception:
                pass
        self._extra_clients.clear()
        self._initialized = False
