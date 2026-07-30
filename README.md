# AI Blogger Bot

Automatically writes and publishes blog posts to Blogger (Blogspot) — daily, hands-free — with your choice of AI provider (Groq free tier, OpenAI, or Gemini).

Also generates ready-to-post **Instagram captions + hashtags** and a **Facebook post** for every blog post, so one bot run gives you content for three channels.

## Why this exists

Most auto-blogging bots on the market either:
- Lock you into one paid AI provider
- Break silently on Windows Task Scheduler due to path/quoting issues, or hang forever waiting for a browser popup that headless scheduling can never show
- Ship as a generic script with no real deployment proof
- Only handle the blog and leave you to manually write social copy for every post

This bot is running in production on a live blog. It handles:
- Daily topic rotation (no repeats until your full list cycles)
- Choice of AI provider — Groq (free), OpenAI (paid, best quality), or Gemini (free tier)
- Full-pagination duplicate-title detection against your entire post history (not just the first ~250)
- Automatic fallback to a smaller Groq model if you hit a daily rate limit (Groq only), instead of just crashing
- A "no post twice in one day" guard, so a scheduler misfire doesn't double-post
- A `--scheduled` mode that fails with a clear log message instead of hanging when OAuth needs re-authentication headlessly
- Rotating log file (caps at 5MB x 3 backups) so logs never grow unbounded
- Auto-fetches a relevant image from Unsplash for every post
- Generates an Instagram caption + hashtags and a Facebook post alongside every blog post, saved to `social_drafts.txt` for you to copy-paste and publish manually

## Why social drafts are copy-paste, not auto-posted

Instagram and Facebook's posting APIs require Meta app review, which takes days-to-weeks and isn't something a starter kit can bundle reliably. Generating ready-to-post drafts gets you most of the time savings with zero API approval wait.

## What you customize

Everything niche-specific lives in `topics_config.json` — your writing persona, target readers, topic list, and whether you want social drafts generated at all (`generate_social_drafts: true/false`). Your AI provider and API keys live in `config.py`.

## Setup

- [Windows setup guide](./SETUP_WINDOWS.md) — includes the fix for the common `0x800710E0` Task Scheduler error
- [Mac/Linux setup guide](./SETUP_MAC_LINUX.md)

## Choose your AI provider

Set `AI_PROVIDER` in `config.py` to whichever fits your budget/quality needs:

| Provider | Cost | Notes |
|---|---|---|
| `groq` | Free tier | Default. Fast, good quality, daily free-tier cap — bot auto-falls-back to a smaller Groq model if you hit it mid-run. |
| `openai` | Paid | Best quality (`gpt-4o-mini`), no daily free-tier cap to worry about. |
| `gemini` | Free tier | Google's free tier (`gemini-1.5-flash`), generous limits. |

## Requirements

- Python 3.9+
- An API key for your chosen provider: [Groq](https://console.groq.com) (free), [OpenAI](https://platform.openai.com/api-keys) (paid), or [Gemini](https://aistudio.google.com/apikey) (free tier)
- A Blogger blog + Google Cloud OAuth credentials (Blogger API enabled)
- A free [Unsplash API key](https://unsplash.com/developers) (optional — only used for post images)

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `0x800710E0` in Task Scheduler | Folder path has spaces, Task Scheduler mishandles quoting | Use `run_bot.bat` as the scheduled program, not `python.exe` directly — see [SETUP_WINDOWS.md](./SETUP_WINDOWS.md) |
| Bot hangs / never runs when scheduled | OAuth token expired, no browser available headlessly | Pass `--scheduled` (already set up in the guides) — logs a clear error instead of hanging; re-run manually once to fix |
| `FileNotFoundError: topics_config.json` | Setup step skipped | Rename `topics_config.example.json` → `topics_config.json` |
| `FileNotFoundError: config.py` | Setup step skipped | Rename `config.py.example` → `config.py` and fill in your keys |
| JSON decode error from AI response | Model occasionally returns malformed JSON | Bot auto-retries up to 5 times; check `debug_ai.txt` if it keeps failing |
| Blogger rejects post as duplicate (HTTP 409) | Title collided with an existing post despite the dedup check | Bot logs it and exits cleanly — just re-run |

## Changelog

- **v3** — Multi-provider support (Groq / OpenAI / Gemini via `AI_PROVIDER` in `config.py`); `--scheduled` flag for safe headless Task Scheduler/cron runs; rotating log file; explicit AI-response validation; full-pagination duplicate title detection (no longer capped at ~250 posts); Blogger duplicate-post (HTTP 409) handling.
- **v2** — Added Instagram caption + hashtag generation and Facebook post generation per blog post (`social_drafts.txt`), with an on/off toggle in `topics_config.json`.
- **v1** — Initial release: daily blog automation with topic rotation, dedup, and rate-limit fallback.

## License

Personal/commercial use permitted for buyers of this kit. Do not resell or redistribute the source code as-is.
