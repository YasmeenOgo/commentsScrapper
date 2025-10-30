Insta Comments Scraper
======================

Fast path to scrape comments from your own Instagram profile using Playwright.

Important
---------
- Use only on accounts and content you own or have explicit permission to access.
- Respect Instagram's Terms of Use and applicable laws. Automated access may violate site terms or trigger rate limiting/challenges.
- Store credentials securely (use environment variables or a `.env` file). Never hardcode secrets.

Quick Start
-----------
1) Install deps (Python 3.9+ recommended)

   - `python -m venv .venv && source .venv/bin/activate`
   - `pip install -r requirements.txt`
   - `python -m playwright install`

2) Configure environment

   - Copy `.env.example` to `.env` and fill:
     - `IG_USERNAME`, `IG_PASSWORD`
     - Optional: `IG_PAGE_URL` (e.g., `https://www.instagram.com/your_username/`)

3) Scrape comments

   - `python scrape_instagram.py --page-url https://www.instagram.com/your_username/`
   - Output: `data/comments.csv`

   Flags:
   - `--max-posts` limit number of posts visited (default: all found)
   - `--max-comment-loads` times to click “View more comments” (default: 15)
   - `--headless/--no-headless` toggle browser headless (default: headless)

What You Get
------------
- `data/comments.csv` — raw comments with post URLs

Notes & Tips
------------
- Login flows change; the scraper includes best-effort handling for cookie/notification prompts.
- If Instagram presents additional verification (e.g., checkpoint), re-run after completing it in a normal browser session.
- For large profiles, consider raising timeouts or reducing `--max-posts`.

