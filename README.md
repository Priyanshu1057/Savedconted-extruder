<h1 align="center">SavedContent Extruder — Restricted Content Downloader & Full Chat/Forum Cloner</h1>

<p align="center">
  <em>High-speed Telegram bot powered by <a href="https://github.com/eyMarv/pyroblack">PyroBlack</a> (<code>pyroblack[fast]</code> + <code>TgCrypto-pyroblack</code> + <code>uvloop</code>) to download restricted posts &amp; stories, plus one-command full Channel &amp; Forum Group cloning via <code>/clonechat</code>.</em>
</p>

<hr>

## Features

- **Powered by PyroBlack (`pyroblack[fast]`)**:
  - Uses persistent media-session pooling, bounded parallel chunk transfers, `TgCrypto-pyroblack` native C pack/unpack crypto, and `uvloop` for significantly faster downloads and uploads.
- **Full Channel & Forum Cloning (`/clonechat`)**:
  - Interactive inline picker for **Upload Bot** and **Userbot Account** (supports single or multiple connected bots/accounts).
  - Auto-detects **Forum Topics** and displays an interactive topic picker (`[OK]` toggles, `Select All`, pagination, `Done ->`).
  - Clones **Group/Channel Name, Description/Bio, Profile Photo (DP)** and creates all selected topics in the target Forum.
  - **Zero-Reupload Exact-Sequence Topic Sync**: detects already-uploaded files in existing target topics, skips duplicates, forwards out-of-order target files without sender name to restore exact source order, and uploads only missing items.
  - **Live Transfer Screen & Failed Source Links**: real-time Downloading/Uploading byte progress, speed, ETA, automatic `FILE_REFERENCE_EXPIRED` refresh, and a live **Failed Files** section with direct Telegram source links.
- Download restricted media (photos, videos, audio, documents) and media groups (`/dl`, `/bdl`).
- Download restricted Telegram stories and story ranges (`/dls`, `/bdls`).
- Real-time download/upload progress bars, automatic FloodWait handling, and disk auto-cleanup.

## Target Group Admin Setup (for `/clonechat`)

Before running `/clonechat`, add **both your Upload Bot and Userbot account** as Administrators in your target group/forum with:
- `Change Group Info` — required to clone Name, Bio, and DP
- `Manage Topics` — required to create Forum topics automatically
- `Post Messages` — required to upload files/messages
- `Delete Messages` — recommended to clean up old copies when reordering & remove service notices

## Configuration (`config.env`)

| Variable | Required | Description |
| --- | --- | --- |
| `API_ID` | Yes | Telegram API ID from [my.telegram.org](https://my.telegram.org) |
| `API_HASH` | Yes | Telegram API Hash from [my.telegram.org](https://my.telegram.org) |
| `BOT_TOKEN` | Yes | Primary bot token from `@BotFather` |
| `SESSION_STRING` | Yes | Primary PyroBlack / Pyrogram userbot session string |
| `EXTRA_BOT_TOKENS` | No | Comma-separated extra upload bot tokens for `/clonechat` bot picker |
| `EXTRA_SESSION_STRINGS` | No | Comma-separated extra userbot session strings for `/clonechat` account picker |
| `MAX_CONCURRENT_TRANSMISSIONS` | No | PyroBlack concurrent media transmissions per client (default: `8`) |
| `CLONE_DELAY` | No | Delay in seconds between cloned messages (default: `2.0`) |
| `FORWARD_CHAT_ID` | No | Auto-forward chat ID (also available as a 1-tap target shortcut in `/clonechat`) |
| `OWNER_IDS` | No | Comma-separated user IDs allowed to run `/clonechat` (empty = open) |

## Deploy with Docker

```sh
docker compose up -d --build --remove-orphans
docker compose logs -f
```

## Commands

- `/clonechat` — Interactive full Channel / Forum Group cloner (Meta + Topics + Files).
- `/dl <post_URL>` — Download a single post.
- `/bdl <start_link> <end_link>` — Batch download a range of posts.
- `/dls <story_URL>` — Download a single restricted story.
- `/bdls <start_link> <end_link>` — Batch download a range of stories.
- `/killall` — Cancel all running downloads or clone jobs.
- `/cleanup` — Delete temporary downloaded files from disk.
- `/stats` — Server and bot status.
- `/logs` — Download `logs.txt`.
