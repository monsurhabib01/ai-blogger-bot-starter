# Mac / Linux Setup

## 1. Choose your AI provider and install dependencies

Open `config.py.example`, set `AI_PROVIDER` to `"groq"`, `"openai"`, or `"gemini"`, then install only what you need:
```
pip3 install -r requirements.txt
```
If you picked `openai` or `gemini`, uncomment that line in `requirements.txt` first (or just `pip3 install openai` / `pip3 install google-generativeai` directly).

## 2. Configure your bot
- Rename `config.py.example` → `config.py` and fill in your chosen provider's API key, Blogger `BLOG_ID`, and Unsplash key
- Rename `topics_config.example.json` → `topics_config.json` and fill in your niche persona, target readers, and topic list

## 3. First run (manual auth)
```
python3 blogger_bot.py
```
A browser window will open once for Google OAuth — approve access to your Blogger account. This creates `token.pickle` so future runs are silent.

## 4. Automate with cron

Make the runner executable once:
```
chmod +x run_bot.sh
```

```
crontab -e
```

Add a line to run daily at 9 AM (adjust the path and time):
```
0 9 * * * /full/path/to/blogger-bot/run_bot.sh --scheduled >> /full/path/to/blogger-bot/cron.log 2>&1
```

The `--scheduled` flag matters: if your OAuth token ever expires and can't refresh silently, the bot logs a clear error and exits instead of trying to open a browser cron can never show. If that happens, run `python3 blogger_bot.py` manually once to re-authenticate, then the cron job resumes working.
