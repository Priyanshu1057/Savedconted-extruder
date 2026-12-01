<h1 align="center">SavedContent Extruder — Restricted Content Downloader & Full Chat/Forum Cloner</h1>

<p align="center">
  <em>Advanced Telegram bot to download restricted posts & stories, plus one-command full Channel & Forum Group cloning via <code>/clonechat</code> (Name, Bio, DP, Forum Topics & exact-topic file uploads).</em>
</p>
<hr>

## Features

- **Full Channel & Forum Cloning (`/clonechat`)**:
  - Interactive inline picker for **Upload Bot** and **Userbot Account** (supports single or multiple connected bots/accounts).
  - Auto-detects **Forum Topics** and displays an interactive topic picker (`[OK]` toggles, `Select All`, pagination, `Done ->`).
  - Clones **Group/Channel Name, Description/Bio, Profile Photo (DP)** and creates all selected topics in the target Forum.
  - Uploads every media file, album, text message, and poll directly into its **exact matching topic** with live progress tracking.
- Download restricted media (photos, videos, audio, documents) and media groups (`/dl`, `/bdl`).
- Download restricted Telegram stories and story ranges (`/dls`, `/bdls`).
- Real-time download/upload progress bars, automatic FloodWait handling, and disk auto-cleanup.

## Target Group Admin Setup (for `/clonechat`)

Before running `/clonechat`, add **both your Upload Bot and Userbot account** as Administrators in your target group/forum with:

- `Change Group Info` — required to clone Name, Bio, and DP
- `Manage Topics` — required to create Forum topics automatically
- `Post Messages` — required to upload files/messages
- `Delete Messages` — optional, keeps service messages clean

## Configuration (`config.env`)

| Variable | Required | Description |
| --- | --- | --- |
| `API_ID` | Yes | Telegram API ID from [my.telegram.org](https://my.telegram.org) |
| `API_HASH` | Yes | Telegram API Hash from [my.telegram.org](https://my.telegram.org) |
| `BOT_TOKEN` | Yes | Primary bot token from `@BotFather` |
| `SESSION_STRING` | Yes | Primary Pyrogram/Kurigram userbot session string |
| `EXTRA_BOT_TOKENS` | No | Comma-separated extra upload bot tokens for `/clonechat` bot picker |
| `EXTRA_SESSION_STRINGS` | No | Comma-separated extra userbot session strings for `/clonechat` account picker |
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
