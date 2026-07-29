# AI Blogger Bot

Automatically writes and publishes blog posts to Blogger (Blogspot) — daily, hands-free — using the **Groq API** (free tier available) instead of paid OpenAI credits.

Now also generates ready-to-post **Instagram captions + hashtags** and a **Facebook post** for every blog post, so one bot run gives you content for three channels.

## Why this exists

Most auto-blogging bots on the market either:
- Require a paid OpenAI subscription to run
- Break silently on Windows Task Scheduler due to path/quoting issues
- Ship as a generic script with no real deployment proof
- Only handle the blog and leave you to manually write social copy for every post

This bot is running in production on a live blog. It handles:
- Daily topic rotation (no repeats until your full list cycles)
- Duplicate-title detection (checks both Blogger's post history and a local record, so it doesn't miss duplicates once you're past ~250 posts)
- Automatic fallback to a smaller Groq model if you hit a daily rate limit, instead of just crashing
- A "no post twice in one day" guard, so a scheduler misfire doesn't double-post
- Auto-fetches a relevant image from Unsplash for every post
- **v2:** Generates an Instagram caption + hashtags and a Facebook post alongside every blog post, saved to `social_drafts.txt` for you to copy-paste and publish manually

## Why social drafts are copy-paste, not auto-posted

Instagram and Facebook's posting APIs require Meta app review, which takes days-to-weeks and isn't something a starter kit can bundle reliably. Generating ready-to-post drafts gets you 90% of the time savings with zero API approval wait. Auto-posting can be a future paid upgrade once you have your own Meta app approved.

## What you customize

Everything niche-specific lives in `topics_config.json` — your writing persona, target readers, topic list, and whether you want social drafts generated at all (`generate_social_drafts: true/false`).

## Setup

- [Windows setup guide](./SETUP_WINDOWS.md) — includes the fix for the common `0x800710E0` Task Scheduler error
- [Mac/Linux setup guide](./SETUP_MAC_LINUX.md)

## Requirements

- Python 3.9+
- A free [Groq API key](https://console.groq.com)
- A Blogger blog + Google Cloud OAuth credentials (Blogger API enabled)
- A free [Unsplash API key](https://unsplash.com/developers) (optional — only used for post images)

## Changelog

**v2** — Added Instagram caption + hashtag generation and Facebook post generation per blog post (`social_drafts.txt`), with an on/off toggle in `topics_config.json`.
**v1** — Initial release: Groq-powered daily blog automation with topic rotation, dedup, and rate-limit fallback.

## License

Personal/commercial use permitted for buyers of this kit. Do not resell or redistribute the source code as-is.
