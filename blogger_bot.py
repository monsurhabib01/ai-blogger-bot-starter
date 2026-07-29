from groq import Groq
import json
import re
import os
import pickle
import random
import requests
import logging
from datetime import datetime
from difflib import SequenceMatcher
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from config import GROQ_API_KEY, BLOG_ID, UNSPLASH_ACCESS_KEY

# Dynamic base directory — works regardless of drive/folder location
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(BASE_DIR, "bot_execution.log")),
        logging.StreamHandler()
    ]
)

# Groq setup
groq_client = Groq(api_key=GROQ_API_KEY)

FALLBACK_MODEL = "llama-3.1-8b-instant"  # separate TPD pool from the 70b model

MODEL_MAX_TOKENS = {
    "llama-3.3-70b-versatile": 6000,
    "llama-3.1-8b-instant": 4000,  # TPM limit is 6000; leave headroom for prompt tokens
}


class RateLimitHit(Exception):
    """Raised when Groq returns 429/413 rate or size limit — signals 'stop
    retrying this config' rather than 'transient error, try again'.
    is_tpm=True means it's a per-minute/request-size limit (fixable by
    shrinking the request or waiting seconds); False means a daily (TPD)
    cap that won't clear until tomorrow."""
    def __init__(self, message, is_tpm=False):
        super().__init__(message)
        self.is_tpm = is_tpm


SCOPES = ['https://www.googleapis.com/auth/blogger']

# --- Load your niche, persona, and topic list from topics_config.json ---
# Copy topics_config.example.json to topics_config.json and edit it for your blog.
TOPICS_CONFIG_FILE = os.path.join(BASE_DIR, "topics_config.json")

with open(TOPICS_CONFIG_FILE, "r", encoding="utf-8") as f:
    _cfg = json.load(f)

NICHE_PERSONA = _cfg["niche_persona"]
TARGET_READERS = _cfg["target_readers"]
TOPICS = [tuple(t) for t in _cfg["topics"]]

# Social repurposing toggle — set to False in topics_config.json if you only want blog posts
GENERATE_SOCIAL_DRAFTS = _cfg.get("generate_social_drafts", True)

USED_TOPICS_FILE = os.path.join(BASE_DIR, "used_topics.txt")
DATE_LOG_FILE = os.path.join(BASE_DIR, "last_post_date.txt")
TOKEN_FILE = os.path.join(BASE_DIR, "token.pickle")
CLIENT_SECRET_FILE = os.path.join(BASE_DIR, "client_secret.json")
SOCIAL_DRAFTS_FILE = os.path.join(BASE_DIR, "social_drafts.txt")


def get_blogger_service():
    creds = None

    if os.path.exists(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, 'rb') as token:
                creds = pickle.load(token)
        except (pickle.UnpicklingError, EOFError, IOError) as e:
            logging.warning(f"Corrupted or inaccessible token file. Forcing re-auth. Error: {e}")
            try:
                os.remove(TOKEN_FILE)
            except OSError:
                pass
            creds = None

    if not creds or not creds.valid:
        try:
            if creds and creds.expired and creds.refresh_token:
                try:
                    logging.info("Token expired. Attempting to refresh...")
                    creds.refresh(Request())
                except Exception as refresh_err:
                    logging.warning(f"Failed to refresh token: {refresh_err}. Attempting full re-auth.")
                    flow = InstalledAppFlow.from_client_secrets_file(
                        CLIENT_SECRET_FILE, SCOPES)
                    creds = flow.run_local_server(port=0)
            else:
                logging.info("No valid token found. Starting full authentication...")
                flow = InstalledAppFlow.from_client_secrets_file(
                    CLIENT_SECRET_FILE, SCOPES)
                creds = flow.run_local_server(port=0)

            with open(TOKEN_FILE, 'wb') as token:
                pickle.dump(creds, token)
            logging.info("Authentication successful and token saved.")
        except Exception as e:
            logging.error(f"Failed to authenticate with Google: {e}")
            if os.path.exists(TOKEN_FILE):
                logging.info(f"Removing invalid token file: {TOKEN_FILE}")
                os.remove(TOKEN_FILE)
            raise

    try:
        service = build('blogger', 'v3', credentials=creds)
        return service
    except Exception as e:
        logging.error(f"Failed to build Blogger service: {e}")
        raise


def get_unsplash_image(keyword):
    try:
        url = "https://api.unsplash.com/photos/random"
        params = {
            "query": keyword,
            "orientation": "landscape",
            "client_id": UNSPLASH_ACCESS_KEY
        }
        response = requests.get(url, params=params, timeout=20)
        response.raise_for_status()
        data = response.json()
        img_url = data['urls']['regular']
        photographer = data['user']['name']
        unsplash_link = data['links']['html']
        img_html = (
            f'<div style="text-align:center;margin-bottom:20px;">'
            f'<img src="{img_url}" alt="{keyword}" style="max-width:100%;height:auto;border-radius:8px;"/>'
            f'<p style="font-size:12px;color:#888;">Photo by '
            f'<a href="{unsplash_link}?utm_source=blogger_bot&utm_medium=referral" target="_blank">{photographer}</a>'
            f' on <a href="https://unsplash.com/?utm_source=blogger_bot&utm_medium=referral" target="_blank">Unsplash</a>'
            f'</p></div>'
        )
        return img_html
    except requests.exceptions.RequestException as e:
        logging.error(f"Network error fetching Unsplash image: {e}")
        return ""
    except (KeyError, ValueError) as e:
        logging.error(f"Invalid response from Unsplash: {e}")
        return ""
    except Exception as e:
        logging.error(f"Unexpected error fetching image: {e}")
        return ""


def get_existing_titles(service, max_pages=5):
    """Paginates so dedup isn't blind past the first 50 posts."""
    titles = []
    try:
        request = service.posts().list(blogId=BLOG_ID, maxResults=50)
        pages = 0
        while request is not None and pages < max_pages:
            posts = request.execute()
            for post in posts.get('items', []):
                titles.append(post['title'].lower().strip())
            request = service.posts().list_next(request, posts)
            pages += 1
    except HttpError as e:
        logging.error(f"Google API Error fetching existing titles: {e}")
        return None
    except Exception as e:
        logging.error(f"Could not fetch existing titles: {e}")
        return None
    return titles


def get_local_title_history():
    """Permanent local record of every title ever generated — survives
    beyond whatever window get_existing_titles() can see on Blogger."""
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
    new_title_lower = new_title.lower().strip()
    for existing in existing_titles:
        ratio = SequenceMatcher(None, new_title_lower, existing).ratio()
        if ratio >= threshold:
            logging.info(f"Similar title found ({ratio:.0%} match): '{existing}'")
            return True
    return False


def pick_topic():
    used = set()
    if os.path.exists(USED_TOPICS_FILE):
        try:
            with open(USED_TOPICS_FILE, "r") as f:
                used = set(f.read().splitlines())
        except IOError as e:
            logging.error(f"Failed to read used topics file: {e}")

    available = [t for t in TOPICS if t[0] not in used]

    if not available:
        logging.info("All topics used. Resetting topic history.")
        try:
            open(USED_TOPICS_FILE, "w").close()
        except IOError as e:
            logging.error(f"Failed to reset used topics file: {e}")
        available = TOPICS

    chosen = random.choice(available)
    return chosen


def save_used_topic(topic_title):
    try:
        with open(USED_TOPICS_FILE, "a") as f:
            f.write(topic_title + "\n")
    except IOError as e:
        logging.error(f"Failed to save used topic: {e}")


def save_social_drafts(post_title, post_url, ig_caption, ig_hashtags, fb_post):
    """Appends a timestamped block of ready-to-copy social drafts.
    These are NOT auto-posted — Instagram/Facebook API access requires
    app review, so v1 gives you copy-paste-ready drafts instead. Safer
    to ship, zero API approval wait for the buyer."""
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


def generate_post(topic_title, image_keyword, labels_str, avoid_titles=None, model="llama-3.3-70b-versatile"):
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

    try:
        response = groq_client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.85,
            max_tokens=MODEL_MAX_TOKENS.get(model, 4000)
        )
    except Exception as e:
        err_str = str(e)
        if "rate_limit_exceeded" in err_str or "429" in err_str or "413" in err_str:
            logging.error(f"Groq rate/size limit hit on model {model}: {e}")
            is_tpm = "tokens per minute" in err_str.lower() or "TPM" in err_str
            raise RateLimitHit(err_str, is_tpm=is_tpm) from e
        logging.error(f"Groq API Error: {e}")
        raise

    text = response.choices[0].message.content.strip()

    if text.startswith('```json'):
        text = text[7:]
    elif text.startswith('```'):
        text = text[3:]
    if text.endswith('```'):
        text = text[:-3]
    text = text.strip()
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)

    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError as e:
        logging.error(f"Failed to decode JSON from Groq. Raw output saved to debug_groq.txt")
        try:
            with open(os.path.join(BASE_DIR, "debug_groq.txt"), "w", encoding="utf-8") as f:
                f.write(text)
        except IOError:
            pass
        raise


def publish_post(service, title, content, labels):
    post_body = {
        'title': title,
        'content': content,
        'labels': labels
    }
    try:
        post = service.posts().insert(
            blogId=BLOG_ID,
            body=post_body,
            isDraft=False
        ).execute()
        return post.get('url', 'Published successfully')
    except HttpError as e:
        logging.error(f"Google API Error publishing post: {e}")
        raise
    except Exception as e:
        logging.error(f"Unexpected error publishing post: {e}")
        raise


def main():
    logging.info(f"Starting blog bot - {datetime.now().strftime('%Y-%m-%d %H:%M')}")

    today_str = datetime.now().strftime("%Y-%m-%d")
    if os.path.exists(DATE_LOG_FILE):
        try:
            with open(DATE_LOG_FILE, "r") as f:
                last_date = f.read().strip()
            if last_date == today_str:
                logging.info(f"Already posted today ({today_str}). Exiting.")
                return
        except IOError as e:
            logging.warning(f"Could not read date log file: {e}")

    logging.info("Connecting to Blogger...")
    try:
        service = get_blogger_service()
    except Exception:
        logging.error("Exiting due to Blogger API connection failure.")
        return

    logging.info("Fetching existing titles...")
    existing_titles = get_existing_titles(service)
    if existing_titles is None:
        logging.error("Exiting because we cannot verify existing posts (to prevent duplicates).")
        return
    logging.info(f"Found {len(existing_titles)} existing posts (paginated).")

    local_history = get_local_title_history()
    # Combine both dedup sources — Blogger's window can go blind past ~250 posts,
    # local_history never does.
    all_known_titles = list(dict.fromkeys(existing_titles + local_history))
    logging.info(f"Local title history: {len(local_history)} entries.")

    topic_title, image_keyword, labels_str = pick_topic()
    logging.info(f"Selected topic: {topic_title}")

    max_attempts = 5
    post_data = None
    rejected_titles = []  # titles Groq already tried and got flagged this run
    current_model = "llama-3.3-70b-versatile"
    rate_limited_models = set()

    for attempt in range(1, max_attempts + 1):
        logging.info(f"Generating content (attempt {attempt}, model={current_model})...")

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
                model=current_model
            )
            logging.info(f"Generated title: {post_data['title']}")
            if not is_similar_title(post_data['title'], all_known_titles):
                break
            logging.warning("Title too similar — regenerating...")
            rejected_titles.append(post_data['title'])
        except RateLimitHit as e:
            rate_limited_models.add(current_model)
            if e.is_tpm:
                # Per-minute/request-size limit — MODEL_MAX_TOKENS already fixes
                # the request size for next attempt on this same model. Don't
                # burn a model switch on this; just let the loop retry.
                logging.warning(f"'{current_model}' hit a per-minute/size limit — retrying with corrected budget.")
                rate_limited_models.discard(current_model)
                continue
            # True daily (TPD) cap — retrying this model today is pointless.
            if current_model != FALLBACK_MODEL and FALLBACK_MODEL not in rate_limited_models:
                logging.warning(f"'{current_model}' TPD exhausted. Switching to fallback model '{FALLBACK_MODEL}'.")
                current_model = FALLBACK_MODEL
            else:
                logging.error("All available models are rate-limited today. Exiting cleanly (no point retrying).")
                return
        except Exception as e:
            logging.error(f"Generation error on attempt {attempt}: {e}")
    else:
        logging.error("Could not generate unique content after 5 attempts. Exiting.")
        return

    if not post_data:
        logging.error("No post data generated. Exiting.")
        return

    logging.info("Fetching image from Unsplash...")
    img_html = get_unsplash_image(image_keyword)

    full_content = img_html + post_data['content']

    logging.info("Publishing post...")
    try:
        url = publish_post(service, post_data['title'], full_content, post_data['labels'])
        logging.info(f"Published: {url}")
    except Exception:
        logging.error("Exiting due to publish failure.")
        return

    if GENERATE_SOCIAL_DRAFTS:
        ig_caption = post_data.get('ig_caption', '')
        ig_hashtags = post_data.get('ig_hashtags', [])
        fb_post = post_data.get('fb_post', '')
        if ig_caption or fb_post:
            save_social_drafts(post_data['title'], url, ig_caption, ig_hashtags, fb_post)
        else:
            logging.warning("Social draft fields missing from Groq response — skipping social_drafts.txt for this run.")

    try:
        with open(DATE_LOG_FILE, "w") as f:
            f.write(today_str)
        save_used_topic(topic_title)
        save_local_title(post_data['title'])
        logging.info("Date log and topic log updated.")
    except IOError as e:
        logging.error(f"Post was published, but failed to update local logs: {e}")


if __name__ == "__main__":
    main()
