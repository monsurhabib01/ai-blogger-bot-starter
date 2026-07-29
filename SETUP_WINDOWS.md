# Windows Setup

## 1. Install dependencies
```
pip install -r requirements.txt
```

## 2. Configure your bot
- Rename `config.py.example` → `config.py` and fill in your Groq, Blogger, and Unsplash keys
- Rename `topics_config.example.json` → `topics_config.json` and fill in your niche persona and topic list

## 3. First run (manual auth)
```
python blogger_bot.py
```
A browser window will open once for Google OAuth — approve access to your Blogger account. This creates `token.pickle` so future runs are silent.

## 4. Automate with Task Scheduler

**Common failure:** if your bot folder path contains spaces (e.g. `C:\Users\Your Name\AI\blogger-bot`), Task Scheduler will fail silently or throw error `0x800710E0` when calling python.exe directly with arguments.

**Fix — use a `.bat` wrapper instead of calling python.exe directly:**

Create `run_bot.bat` in the same folder as `blogger_bot.py`:
```bat
@echo off
cd /d "%~dp0"
python blogger_bot.py
```

Then in Task Scheduler:
1. Create Basic Task → set your daily trigger time
2. Action: **Start a program**
3. Program/script: full path to `run_bot.bat` (e.g. `C:\Users\Your Name\AI\blogger-bot\run_bot.bat`)
4. Leave "Add arguments" and "Start in" blank — the `.bat` handles its own directory via `%~dp0`
5. Under the task's Properties → General tab, check **"Run whether user is logged on or not"**

This avoids the path-space/quoting issue entirely, since Task Scheduler is just launching a `.bat` file, not parsing a python.exe command line with nested quotes.
