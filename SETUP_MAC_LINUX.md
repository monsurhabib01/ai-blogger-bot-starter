# Mac / Linux Setup

## 1. Install dependencies
```
pip3 install -r requirements.txt
```

## 2. Configure your bot
- Rename `config.py.example` → `config.py` and fill in your Groq, Blogger, and Unsplash keys
- Rename `topics_config.example.json` → `topics_config.json` and fill in your niche persona and topic list

## 3. First run (manual auth)
```
python3 blogger_bot.py
```
A browser window will open once for Google OAuth — approve access to your Blogger account. This creates `token.pickle` so future runs are silent.

## 4. Automate with cron

```
crontab -e
```

Add a line to run daily at 9 AM (adjust the path and time):
```
0 9 * * * cd /full/path/to/blogger-bot && /usr/bin/python3 blogger_bot.py >> cron.log 2>&1
```

The `cd` before the command matters — without it, relative file paths (logs, token, used-topics file) can land in the wrong directory depending on cron's default working directory.
