# Windows Setup

## 1. Choose your AI provider and install dependencies

Open `config.py.example`, set `AI_PROVIDER` to `"groq"`, `"openai"`, or `"gemini"`, then install only what you need:
```
pip install -r requirements.txt
```
If you picked `openai` or `gemini`, uncomment that line in `requirements.txt` first (or just `pip install openai` / `pip install google-generativeai` directly).

## 2. Configure your bot
- Rename `config.py.example` → `config.py` and fill in your chosen provider's API key, Blogger `BLOG_ID`, and Unsplash key
- Rename `topics_config.example.json` → `topics_config.json` and fill in your niche persona, target readers, and topic list

## 3. First run (manual auth)
```
python blogger_bot.py
```
A browser window will open once for Google OAuth — approve access to your Blogger account. This creates `token.pickle` so future runs are silent.

## 4. Automate with Task Scheduler

**Common failure:** if your bot folder path contains spaces (e.g. `C:\Users\Your Name\AI\blogger-bot`), Task Scheduler will fail silently or throw error `0x800710E0` when calling python.exe directly with arguments.

**Fix — use the included `run_bot.bat` wrapper instead of calling python.exe directly:**

In Task Scheduler:
1. Create Basic Task → set your daily trigger time
2. Action: **Start a program**
3. Program/script: full path to `run_bot.bat` (e.g. `C:\Users\Your Name\AI\blogger-bot\run_bot.bat`)
4. Add arguments: `--scheduled`
5. Leave "Start in" blank — the `.bat` handles its own directory via `%~dp0`
6. Under the task's Properties → General tab, check **"Run whether user is logged on or not"**

The `--scheduled` flag matters: if your OAuth token ever expires and can't refresh silently, the bot logs a clear error and exits instead of hanging on a browser popup Task Scheduler can never show. If that happens, just run `python blogger_bot.py` manually once to re-authenticate, then the schedule resumes working.

This avoids the path-space/quoting issue entirely, since Task Scheduler is just launching a `.bat` file, not parsing a python.exe command line with nested quotes.
