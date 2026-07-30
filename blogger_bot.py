# =============================================================================
# AI BLOGGER BOT — Multi-Provider Blog + Social Media Automation
# =============================================================================

import json
import re
import os
import sys
import time
import pickle
import random
import requests
import logging
from logging.handlers import RotatingFileHandler
from datetime import datetime
from difflib import SequenceMatcher
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from config import (
    AI_PROVIDER,
    GROQ_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY,
    BLOG_ID, UNSPLASH_ACCESS_KEY
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCHEDULED_MODE = "--scheduled" in sys.argv

# ── Logging setup ─────────────────────────────────────────────────────────────
# RotatingFileHandler caps the log at 5MB x 3 backups so it never grows
# unbounded on a bot that runs daily for months/years.
# force=True ensures our config wins even if Google's libraries already
# touched logging.getLogger() before we get here.
_file_handler = RotatingFileHandler(
    os.path.join(BASE_DIR, "bot_execution.log"),
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8"
)
_console_handler = logging.StreamHandler()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[_file_handler, _console_handler],
    force=True
)

SCOPES = ["https://www.googleapis.com/auth/blogger"]

# --- Load your niche, persona, and topic list from topics_config.json ---
# Copy topics_config.example.json to topics_config.json and edit it for your blog.
TOPICS_CONFIG_FILE = os.path.join(BASE_DIR, "topics_config.json")

with open(TOPICS_CONFIG_FILE, "r", encoding="utf-8") as f:
    _cfg = json.load(f)

NICHE_PERSONA = _cfg["niche_persona"]
TARGET_READERS = _cfg["target_readers"]
TOPICS_RAW = _cfg["topics"]

# Social repurposing toggle — set to false in topics_config.json if you only want blog posts
GENERATE_SOCIAL_DRAFTS = _cfg.get("generate_social_drafts", True)

USED_TOPICS_FILE = os.path.join(BASE_DIR, "used_topics.txt")
DATE_LOG_FILE = os.path.join(BASE_DIR, "last_post_date.txt")
TOKEN_FILE = os.path.join(BASE_DIR, "token.pickle")
CLIENT_SECRET_FILE = os.path.join(BASE_DIR, "client_secret.json")
SOCIAL_DRAFTS_FILE = os.path.join(BASE_DIR, "social_drafts.txt")

PROVIDER = AI_PROVIDER.lower().strip()

# Groq-only: separate free-tier daily-cap pool to fall back to when the
# primary model is rate-limited. OpenAI/Gemini don't need this — their
# rate limits are billed/generous enough that a same-run fallback isn't
# the relevant lever.
GROQ_PRIMARY_MODEL = "llama-3.3-70b-versatile"
GROQ_FALLBACK_MODEL = "llama-3.1-8b-instant"
GROQ_MODEL_MAX_TOKENS = {
    GROQ_PRIMARY_MODEL: 6000,
    GROQ_FALLBACK_MODEL: 4000,  # TPM limit is 6000; leave headroom for prompt tokens
}


class RateLimitHit(Exception):
    """Raised only for Groq 429/413 responses — signals 'this model's quota
    is done for now', distinct from a generic API/network error that's
    worth a plain retry.
    is_tpm=True means it's a per-minute/request-size limit (fixable by
    shrinking the request or waiting seconds); False means a daily (TPD)
    cap that won't clear until tomorrow."""
    def __init__(self, message, is_tpm=False):
        super().__init__(message)
        self.is_tpm = is_tpm


# ─────────────────────────────────────────────
# TOPIC LOADER
# ─────────────────────────────────────────────

def load_topics():
    if not TOPICS_RAW:
        raise ValueError("topics_config.json has an empty 'topics' list. Add at least one topic.")
    topics = []
    for i, t in enumerate(TOPICS_RAW):
        if not isinstance(t, list) or len(t) != 3:
            raise ValueError(
                f"topics_config.json entry #{i + 1} must be a [title, keyword, labels] list."
            )
        topics.append(tuple(t))
    logging.info(f"Loaded {len(topics)} topics.")
    return topics


TOPICS = load_topics()


def pick_topic():
    used = set()
    if os.path.exists(USED_TOPICS_FILE):
        try:
            with open(USED_TOPICS_FILE, "r", encoding="utf-8") as f:
                used = {line.strip() for line in f if line.strip()}
        except IOError as e:
            logging.warning(f"Could not read used_topics.txt: {e}")

    available = [t for t in TOPICS if t[0] not in used]

    if not available:
        logging.info("All topics used — resetting topic history.")
        try:
            open(USED_TOPICS_FILE, "w").close()
        except IOError as e:
            logging.error(f"Failed to reset used_topics.txt: {e}")
        available = TOPICS

    return random.choice(available)


def save_used_topic(title):
    try:
        with open(USED_TOPICS_FILE, "a", encoding="utf-8") as f:
            f.write(title + "\n")
    except IOError as e:
        logging.error(f"Failed to save used topic: {e}")


def get_local_title_history():
    """Extra local record of every title ever generated — a cheap second
    line of defense alongside get_existing_titles(), in case the Blogger
    fetch ever fails partway or the blog has posts from before this bot."""
    path = os.path.join(BASE_DIR, "generated_titles.txt")
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [line.strip().lower() for line in f if line.strip()]
    except IOError as e:
        logging.error(f"Failed to read local title history: {e}")
        return []


def save_local_title(title):
    path = os.path.join(BASE_DIR, "generated_titles.txt")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(title.strip() + "\n")
    except IOError as e:
        logging.error(f"Failed to save local title history: {e}")


def is_similar_title(new_title, existing_titles, threshold=0.65):
    new_lower = new_title.lower().strip()
    for existing in existing_titles:
        ratio = SequenceMatcher(None, new_lower, existing).ratio()
        if ratio >= threshold:
            logging.info(f"Similar title found ({ratio:.0%} match): '{existing}'")
            return True
    return False


# ─────────────────────────────────────────────
# AI PROVIDER
# ─────────────────────────────────────────────

def get_ai_response(prompt_text, model=None):
    """Dispatches to whichever provider is configured. `model` is only
    meaningful for Groq (used by the rate-limit fallback logic in main())."""
    if PROVIDER == "groq":
        try:
            from groq import Groq
        except ImportError:
            raise RuntimeError("Groq package not installed. Run: pip install groq")
        chosen_model = model or GROQ_PRIMARY_MODEL
        client = Groq(api_key=GROQ_API_KEY)
        try:
            resp = client.chat.completions.create(
                model=chosen_model,
                messages=[{"role": "user", "content": prompt_text}],
                temperature=0.85,
                max_tokens=GROQ_MODEL_MAX_TOKENS.get(chosen_model, 4000)
            )
        except Exception as e:
            err_str = str(e)
            if "rate_limit_exceeded" in err_str or "429" in err_str or "413" in err_str:
                is_tpm = "tokens per minute" in err_str.lower() or "tpm" in err_str.lower()
                raise RateLimitHit(err_str, is_tpm=is_tpm) from e
            raise
        return resp.choices[0].message.content.strip()

    elif PROVIDER == "openai":
        try:
            from openai import OpenAI
        except ImportError:
            raise RuntimeError("OpenAI package not installed. Run: pip install openai")
        client = OpenAI(api_key=OPENAI_API_KEY)
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt_text}],
            temperature=0.85,
            max_tokens=6000
        )
        return resp.choices[0].message.content.strip()

    elif PROVIDER == "gemini":
        try:
            import google.generativeai as genai
        except ImportError:
            raise RuntimeError("Gemini package not installed. Run: pip install google-generativeai")
        genai.configure(api_key=GEMINI_API_KEY)
        model_obj = genai.GenerativeModel("gemini-1.5-flash")
        resp = model_obj.generate_content(prompt_text)
        try:
            return resp.text.strip()
        except ValueError as e:
            raise RuntimeError(f"Gemini safety filter blocked content: {e}")

    else:
        raise ValueError(
            f"Unknown AI_PROVIDER: '{AI_PROVIDER}'. Valid values: 'groq', 'openai', 'gemini'"
        )


# ─────────────────────────────────────────────
# POST DATA VALIDATION
# ─────────────────────────────────────────────

def validate_post_data(data):
    if not isinstance(data, dict):
        raise ValueError(f"AI returned non-dict type: {type(data)}")

    for key in ("title", "content", "labels"):
        if key not in data:
            raise ValueError(f"AI response missing required field: '{key}'")

    if not isinstance(data["title"], str) or not data["title"].strip():
        raise ValueError("AI returned empty or non-string title")

    if not isinstance(data["content"], str) or not data["content"].strip():
        raise ValueError("AI returned empty or non-string content")

    # labels sometimes comes back as a comma-separated string — coerce to list
    if isinstance(data["labels"], str):
        data["labels"] = [l.strip() for l in data["labels"].split(",") if l.strip()]
        logging.warning("AI returned labels as string — converted to list.")
    if not isinstance(data["labels"], list) or not data["labels"]:
        raise ValueError("AI returned invalid labels (must be a non-empty list)")

    # ig_hashtags sometimes comes back as a single string too — coerce the same way
    if "ig_hashtags" in data and isinstance(data["ig_hashtags"], str):
        data["ig_hashtags"] = [h.strip() for h in data["ig_hashtags"].split(",") if h.strip()]

    return data


def _strip_fences(raw):
    """Strip markdown code fences only if they wrap the ENTIRE response —
    avoids corrupting <pre><code> blocks that legitimately live inside the
    JSON content field."""
    stripped = raw.strip()
    if stripped.startswith("```json") and stripped.endswith("```"):
        stripped = stripped[7:-3].strip()
    elif stripped.startswith("```") and stripped.endswith("```") and len(stripped) > 6:
        stripped = stripped[3:-3].strip()
    return stripped


# ─────────────────────────────────────────────
# CONTENT GENERATION
# ─────────────────────────────────────────────

def generate_post(topic_title, image_keyword, labels_str, avoid_titles=None, model=None):
    today = datetime.now().strftime("%B %d, %Y")

    avoid_block = ""
    if avoid_titles:
        avoid_list = "\n".join(f"- {t}" for t in avoid_titles[:20])
        avoid_block = f"""
CRITICAL — TITLE UNIQUENESS: The titles below are ALREADY PUBLISHED or already rejected as too similar. Your new title must not share the same opening phrase pattern, the same core noun phrase, or the same narrative frame as ANY of these. Do not just swap a synonym — pick a genuinely different angle such as: a specific failure/mistake story, a myth you're busting, a numbers-driven headline, a direct comparison of two approaches, a "how I built X" narrative, a real-world audit/case angle, or a beginner-mistake angle.
ALREADY USED — DO NOT REPEAT THESE OR ANYTHING STRUCTURALLY CLOSE TO THEM:
{avoid_list}
"""

    social_fields_instructions = ""
    social_json_fields = ""
    if GENERATE_SOCIAL_DRAFTS:
        social_fields_instructions = """
10. SOCIAL REPURPOSING: After writing the blog post, also generate:
    - An Instagram caption (120-200 words) that hooks in the first line, summarizes the single most useful insight from the post in a conversational tone, and ends with a soft CTA ("Full breakdown on the blog — link in bio").
    - 12-15 relevant Instagram hashtags (no # symbol needed, just the words, mix of broad and niche-specific tags).
    - A Facebook post (60-100 words) — slightly more direct/informational tone than Instagram, written for a feed that rewards clear value statements over aesthetic hooks.
"""
        social_json_fields = """
- "ig_caption": string, Instagram caption as described above
- "ig_hashtags": array of 12-15 strings (no # symbol)
- "fb_post": string, Facebook post as described above"""

    prompt = f"""You are {NICHE_PERSONA}. Write a highly engaging, uniquely humanized blog post.

DATE: {today}
TOPIC: {topic_title}
{avoid_block}

TARGET READERS: {TARGET_READERS}

MANDATORY WRITING RULES FOR 100% HUMANIZED & AI-DETECTION-FREE CONTENT:
1. WRITING STYLE: High burstiness and perplexity. Mix very short punchy sentences (2-4 words) with complex, analytical ones. Use active voice. Avoid perfectly symmetrical paragraph lengths. Include conversational transitions, not academic ones (avoid "Furthermore," "Moreover," "In conclusion," "It is important to note").
2. PERSONALITY & IMPERFECTIONS: Write like a real practitioner talking to a colleague over coffee. Share frustrations, personal opinions, moments of doubt, or mistakes you've made. Keep it professional but deeply personal and authentic.
3. BANNED AI WORDS: delve, leverage, transformative, unleash, revolutionize, game-changer, seamlessly, robust, harness, pivotal, crucial, streamline, furthermore, moreover, ultimately, vital, landscape, testament.
4. THE HOOK: Start with a high-stakes, gripping real-world scenario. Don't warm up—drop the reader right into a tense situation.
5. RICH BREAKDOWN: Provide a genuine, deep-dive explanation. If relevant to your niche, include a code block or a concrete step-by-step process, and explain *why* you chose this approach over an alternative.
6. NICHE-SPECIFIC CONTEXT: Hyper-local, hyper-specific details are mandatory — real numbers, real tools, real edge cases from your niche.
7. FORMATTING FOR READABILITY: Use <h2> and <h3> tags, <b>bold text</b> for emphasis, short <ul>/<ol> lists, and blockquotes for rules/guidelines to make the post visually rich.
8. WORD COUNT: MINIMUM 2000 words. Go extremely deep into the nuances. Do not pad. Add value through detailed edge cases, alternative solutions, and FAQs.
9. THE CTA (Call to Action): End with a compelling CTA. Ask readers to comment on their experiences or apply a specific technique.
{social_fields_instructions}
STRUCTURE TO FOLLOW (expand heavily to hit word count):
- High-Stakes Hook (Drop the reader into a real scenario with numbers/metrics)
- The Hidden Problem (Why standard approaches fail)
- Deep Breakdown & Logic Flow (Step-by-step explanation of the solution)
- Practical Implementation (Concrete example, code if relevant, with deep inline explanation)
- Real-World Application (How this fits your niche's actual constraints)
- Common Pitfalls & Edge Cases (What goes wrong in practice)
- Counterintuitive Insight (A surprising finding from your experience)
- Conclusion & CTA (Wrap up and tell them exactly what to do next)

Return ONLY a valid JSON object. No markdown, no code fences, no extra text outside JSON.
JSON fields:
- "title": string (use the topic but rephrase into engaging title — use formats like 'How I...', 'Why Most...', 'The Hidden Problem in...', 'X Steps to...')
- "content": string with HTML using only <p>, <h2>, <h3>, <b>, <blockquote>, <pre>, <code>, <ul>, <ol>, <li> tags. No raw newlines inside string values.
- "labels": array of exactly 3 strings from: {labels_str}
- "image_keyword": single word for image search{social_json_fields}"""

    raw = get_ai_response(prompt, model=model)
    raw = _strip_fences(raw)
    raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw)

    try:
        data = json.loads(raw, strict=False)
    except json.JSONDecodeError as e:
        logging.error(f"JSON decode failed at position {e.pos}: {e.msg}. Raw output saved to debug_ai.txt")
        try:
            with open(os.path.join(BASE_DIR, "debug_ai.txt"), "w", encoding="utf-8") as f:
                f.write(raw)
        except IOError:
            pass
        raise

    return validate_post_data(data)


# ─────────────────────────────────────────────
# UNSPLASH IMAGE
# ─────────────────────────────────────────────

def get_unsplash_image(keyword):
    if not UNSPLASH_ACCESS_KEY or UNSPLASH_ACCESS_KEY == "your_unsplash_access_key_here":
        logging.warning("Unsplash key not configured. Skipping cover image.")
        return ""
    try:
        resp = requests.get(
            "https://api.unsplash.com/photos/random",
            params={"query": keyword, "orientation": "landscape", "client_id": UNSPLASH_ACCESS_KEY},
            timeout=20
        )
        if resp.status_code == 403:
            logging.warning("Unsplash: rate limit or invalid key (HTTP 403). Skipping image.")
            return ""
        if resp.status_code == 404:
            logging.warning(f"Unsplash: no image for '{keyword}' (HTTP 404). Skipping image.")
            return ""
        resp.raise_for_status()
        data = resp.json()
        img_url = data["urls"]["regular"]
        photographer = data["user"]["name"]
        unsplash_link = data["links"]["html"]
        return (
            f'<div style="text-align:center;margin-bottom:20px;">'
            f'<img src="{img_url}" alt="{keyword}" style="max-width:100%;height:auto;border-radius:8px;"/>'
            f'<p style="font-size:12px;color:#888;">Photo by '
            f'<a href="{unsplash_link}?utm_source=blogger_bot&utm_medium=referral" target="_blank">{photographer}</a>'
            f' on <a href="https://unsplash.com/?utm_source=blogger_bot&utm_medium=referral" target="_blank">Unsplash</a>'
            f'</p></div>'
        )
    except requests.exceptions.Timeout:
        logging.error("Unsplash: request timed out. Skipping image.")
        return ""
    except KeyError as e:
        logging.error(f"Unsplash: unexpected response structure — missing key {e}. Skipping image.")
        return ""
    except Exception as e:
        logging.error(f"Unsplash: unexpected error: {e}. Skipping image.")
        return ""


# ─────────────────────────────────────────────
# GOOGLE BLOGGER AUTH
# ─────────────────────────────────────────────

def get_blogger_service():
    """Returns an authenticated Blogger API service object.

    Scheduled/headless mode: if the token is missing or can't be silently
    refreshed, raises RuntimeError with clear instructions instead of hanging
    on a browser popup that Task Scheduler can never show.
    Interactive mode: opens a browser for the full OAuth flow as normal."""
    creds = None

    if os.path.exists(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, "rb") as f:
                creds = pickle.load(f)
        except Exception as e:
            logging.warning(f"Token file corrupt — will re-authenticate: {e}")
            try:
                os.remove(TOKEN_FILE)
            except OSError:
                pass
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                logging.info("OAuth token refreshed silently.")
                with open(TOKEN_FILE, "wb") as f:
                    pickle.dump(creds, f)
                return build("blogger", "v3", credentials=creds)
            except Exception as e:
                logging.warning(f"Silent token refresh failed: {e}")
                creds = None

        if SCHEDULED_MODE:
            raise RuntimeError(
                "OAuth token missing or expired and cannot be refreshed silently.\n"
                "Fix: run  python blogger_bot.py  manually once to re-authenticate,\n"
                "then the scheduled task will work again."
            )

        logging.info("Starting interactive Google OAuth authentication...")
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
        logging.info("Authentication successful. Token saved.")

    try:
        return build("blogger", "v3", credentials=creds)
    except Exception as e:
        logging.error(f"Failed to build Blogger service: {e}")
        raise


def get_existing_titles(service):
    """Fetches ALL post titles via pagination, requesting only the title
    field (fields="items(title),nextPageToken") so a blog with hundreds of
    long posts doesn't risk hitting the Blogger API's response size limit."""
    titles = []
    page_token = None
    page = 1
    try:
        while True:
            kwargs = {
                "blogId": BLOG_ID,
                "maxResults": 500,
                "fields": "items(title),nextPageToken"
            }
            if page_token:
                kwargs["pageToken"] = page_token

            result = service.posts().list(**kwargs).execute()
            for post in result.get("items", []):
                titles.append(post["title"].lower().strip())

            page_token = result.get("nextPageToken")
            logging.info(f"Fetched titles page {page} — {len(titles)} total.")
            page += 1
            if not page_token:
                break
    except HttpError as e:
        logging.error(f"Blogger API error fetching titles: {e}")
        return None
    except Exception as e:
        logging.error(f"Unexpected error fetching titles: {e}")
        return None

    return titles


def save_social_drafts(post_title, post_url, ig_caption, ig_hashtags, fb_post):
    """Appends a timestamped block of ready-to-copy social drafts.
    These are NOT auto-posted — Instagram/Facebook API access requires
    app review, so this gives copy-paste-ready drafts instead. Safer to
    ship, zero API approval wait for the buyer."""
    try:
        with open(SOCIAL_DRAFTS_FILE, "a", encoding="utf-8") as f:
            f.write("=" * 60 + "\n")
            f.write(f"Blog Post: {post_title}\n")
            f.write(f"URL: {post_url}\n")
            f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")
            f.write("-" * 60 + "\n")
            f.write("INSTAGRAM CAPTION:\n")
            f.write(ig_caption.strip() + "\n\n")
            f.write("HASHTAGS:\n")
            f.write(" ".join(f"#{h.strip().lstrip('#')}" for h in ig_hashtags) + "\n\n")
            f.write("FACEBOOK POST:\n")
            f.write(fb_post.strip() + "\n")
            f.write("=" * 60 + "\n\n")
        logging.info("Social drafts saved to social_drafts.txt")
    except IOError as e:
        logging.error(f"Failed to save social drafts: {e}")


def publish_post(service, title, content, labels):
    try:
        post = service.posts().insert(
            blogId=BLOG_ID,
            body={"title": title, "content": content, "labels": labels},
            isDraft=False
        ).execute()
        return post.get("url", "Published successfully")
    except HttpError as e:
        # e.resp.status is a STRING in googleapiclient — must cast to int
        if int(e.resp.status) == 409:
            raise RuntimeError(f"Blogger rejected post as duplicate: '{title}'")
        logging.error(f"Blogger API error (HTTP {e.resp.status}): {e}")
        raise
    except Exception as e:
        logging.error(f"Unexpected publish error: {e}")
        raise


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    mode_label = "SCHEDULED" if SCHEDULED_MODE else "INTERACTIVE"
    logging.info(f"=== AI Blogger Bot [{mode_label}] ({PROVIDER}) — {datetime.now().strftime('%Y-%m-%d %H:%M')} ===")

    # ── One post per day guard ────────────────────────────────────────────────
    today_str = datetime.now().strftime("%Y-%m-%d")
    if os.path.exists(DATE_LOG_FILE):
        try:
            with open(DATE_LOG_FILE, "r") as f:
                if f.read().strip() == today_str:
                    logging.info(f"Already posted today ({today_str}). Exiting.")
                    return
        except IOError as e:
            logging.warning(f"Date log unreadable: {e}")

    # ── Connect to Blogger ────────────────────────────────────────────────────
    logging.info("Connecting to Google Blogger...")
    try:
        service = get_blogger_service()
    except RuntimeError as e:
        logging.error(str(e))
        return
    except Exception as e:
        logging.error(f"Could not connect to Blogger: {e}")
        return

    # ── Fetch all post titles for duplicate detection ─────────────────────────
    existing_titles = get_existing_titles(service)
    if existing_titles is None:
        logging.error("Cannot fetch existing titles — aborting to prevent duplicates.")
        return
    logging.info(f"Fetched {len(existing_titles)} existing post titles.")

    local_history = get_local_title_history()
    all_known_titles = list(dict.fromkeys(existing_titles + local_history))
    logging.info(f"Local title history: {len(local_history)} entries.")

    # ── Pick topic ────────────────────────────────────────────────────────────
    topic_title, image_keyword, labels_str = pick_topic()
    logging.info(f"Selected topic: {topic_title}")

    # ── Generate content ──────────────────────────────────────────────────────
    # Up to 5 attempts total. For Groq specifically: a RateLimitHit switches
    # to the fallback model (daily cap) or just retries with a corrected
    # token budget (per-minute cap) rather than burning an attempt on the
    # same doomed request. For any provider: a title collision regenerates;
    # any other error gets a short sleep-and-retry.
    max_attempts = 5
    post_data = None
    rejected_titles = []
    current_model = GROQ_PRIMARY_MODEL  # only used when PROVIDER == "groq"
    rate_limited_models = set()

    for attempt in range(1, max_attempts + 1):
        logging.info(f"Generating content (attempt {attempt}/{max_attempts}, model={current_model if PROVIDER == 'groq' else PROVIDER})...")

        if attempt == 2 and rejected_titles:
            logging.warning(f"Topic '{topic_title}' exhausted after 1 attempt — switching topic.")
            new_topic_title, new_image_keyword, new_labels_str = pick_topic()
            if new_topic_title != topic_title:
                topic_title, image_keyword, labels_str = new_topic_title, new_image_keyword, new_labels_str
                logging.info(f"New topic selected: {topic_title}")

        try:
            post_data = generate_post(
                topic_title, image_keyword, labels_str,
                avoid_titles=rejected_titles + local_history[-20:],
                model=current_model if PROVIDER == "groq" else None
            )
            logging.info(f"Generated title: {post_data['title']}")
            if not is_similar_title(post_data["title"], all_known_titles):
                break
            logging.warning("Title too similar — regenerating...")
            rejected_titles.append(post_data["title"])
            post_data = None
        except RateLimitHit as e:
            rate_limited_models.add(current_model)
            if e.is_tpm:
                logging.warning(f"'{current_model}' hit a per-minute/size limit — retrying with corrected budget.")
                rate_limited_models.discard(current_model)
                continue
            if current_model != GROQ_FALLBACK_MODEL and GROQ_FALLBACK_MODEL not in rate_limited_models:
                logging.warning(f"'{current_model}' daily cap exhausted. Switching to fallback model '{GROQ_FALLBACK_MODEL}'.")
                current_model = GROQ_FALLBACK_MODEL
            else:
                logging.error("All available Groq models are rate-limited today. Exiting cleanly.")
                return
        except (json.JSONDecodeError, ValueError, RuntimeError) as e:
            logging.warning(f"Generation attempt {attempt} failed: {e}")
            if attempt < max_attempts:
                time.sleep(3)
        except Exception as e:
            logging.warning(f"Unexpected generation error on attempt {attempt}: {e}")
            if attempt < max_attempts:
                time.sleep(3)

    if not post_data:
        logging.error("Could not generate unique content after all attempts. Exiting.")
        return

    logging.info(f"Final title: '{post_data['title']}'")

    # ── Fetch cover image ──────────────────────────────────────────────────────
    keyword_for_image = post_data.get("image_keyword") or image_keyword
    logging.info(f"Fetching Unsplash image for: '{keyword_for_image}'")
    img_html = get_unsplash_image(keyword_for_image)

    # ── Publish ────────────────────────────────────────────────────────────────
    full_content = img_html + post_data["content"]
    logging.info("Publishing to Blogger...")
    try:
        url = publish_post(service, post_data["title"], full_content, post_data["labels"])
        logging.info(f"Published: {url}")
    except Exception as e:
        logging.error(f"Publish failed: {e}")
        return

    # ── Social drafts ──────────────────────────────────────────────────────────
    if GENERATE_SOCIAL_DRAFTS:
        ig_caption = post_data.get("ig_caption", "")
        ig_hashtags = post_data.get("ig_hashtags", [])
        fb_post = post_data.get("fb_post", "")
        if ig_caption or fb_post:
            save_social_drafts(post_data["title"], url, ig_caption, ig_hashtags, fb_post)
        else:
            logging.warning("Social draft fields missing from AI response — skipping social_drafts.txt for this run.")

    # ── Update state ───────────────────────────────────────────────────────────
    try:
        with open(DATE_LOG_FILE, "w") as f:
            f.write(today_str)
        save_used_topic(topic_title)
        save_local_title(post_data["title"])
        logging.info("State logs updated.")
    except IOError as e:
        logging.warning(f"Post published but state log update failed: {e}")

    logging.info("=== Run complete ===")


if __name__ == "__main__":
    main()
