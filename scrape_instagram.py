import asyncio
import csv
import os
import re
from dataclasses import dataclass
from typing import List, Set, Optional

from dotenv import load_dotenv
from playwright.async_api import async_playwright, Page


@dataclass
class ScrapeOptions:
    page_url: str
    max_posts: Optional[int] = None
    max_comment_loads: int = 15
    headless: bool = True
    debug: bool = False
    browser_channel: Optional[str] = None


def ensure_data_dir() -> str:
    data_dir = os.path.join(os.getcwd(), "data")
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


async def safe_click_first(page: Page, selector: str, timeout: int = 3000) -> bool:
    try:
        loc = page.locator(selector).first
        if await loc.count() > 0:
            await loc.click(timeout=timeout)
            return True
    except Exception:
        pass
    return False


async def login(page: Page, username: str, password: str) -> None:
    print("[login] Navigating to login page…")
    await page.goto("https://www.instagram.com/accounts/login/")
    await page.wait_for_load_state("domcontentloaded")
    try:
        await page.wait_for_load_state("networkidle")
    except Exception:
        pass
    # Cookie banner variants
    for sel in [
        "text=Allow essential cookies",
        "text=Accept all",
        "text=Accept",
        "text=Only allow essential cookies",
    ]:
        await safe_click_first(page, sel)

    # If already logged in, login form won't appear
    if await page.locator('input[name="username"]').count() > 0:
        print("[login] Filling credentials…")
        await page.fill('input[name="username"]', username)
        await page.fill('input[name="password"]', password)
        await safe_click_first(page, 'button[type="submit"]')
        try:
            await page.wait_for_load_state("networkidle")
        except Exception:
            pass
        # Wait for either home or any logged-in nav
        try:
            await page.wait_for_selector('nav, a[href="/accounts/overview/"]', timeout=40000)
        except Exception:
            # Sometimes a checkpoint appears; give it extra time so user can resolve outside
            print("[login] Extra wait after submit (possible checkpoint)…")
            await page.wait_for_timeout(12000)
    else:
        # Not showing inputs; assume session is alive
        print("[login] Login form not visible; assuming session is active.")
        await page.wait_for_timeout(1000)

    # Dismiss possible dialogs
    for sel in [
        "text=Save info",
        "text=Save Login Info",
        "text=Not Now",
        "text=Turn On",
        "text=Cancel",
        "text=Not now",
    ]:
        await safe_click_first(page, sel)


async def collect_post_links(page: Page, profile_url: str, max_posts: Optional[int]) -> List[str]:
    await page.goto(profile_url)
    try:
        await page.wait_for_load_state("networkidle")
    except Exception:
        pass
    # Try to ensure the grid tab is selected (UI often has Posts/Reels/Tagged)
    for sel in [
        'a[role="tab"]:has-text("Posts")',
        'button[role="tab"]:has-text("Posts")',
        'svg[aria-label="Posts"]',
    ]:
        await safe_click_first(page, sel)

    # Wait for any grid-like container
    try:
        await page.wait_for_selector('div[role="grid"], article, main', timeout=30000)
    except Exception:
        pass
    # Give anchors a chance to render
    try:
        await page.wait_for_selector('a[href*="/p/"], a[href*="/reel/"], a[href*="/tv/"]', timeout=8000)
    except Exception:
        pass

    seen: Set[str] = set()
    last_size = -1

    def is_detail_url(url: str) -> bool:
        # Accept only actual post detail URLs, not tabs like "/reels/"
        if "/reels/" in url and "/reel/" not in url:
            return False
        return any(p in url for p in ["/p/", "/reel/", "/tv/"])

    async def grab_links() -> None:
        selectors = [
            'article a[href*="/p/"]',
            'article a[href*="/reel/"]',
            'article a[href*="/tv/"]',
            'div[role="grid"] a[href*="/p/"]',
            'div[role="grid"] a[href*="/reel/"]',
            'main section a[href*="/p/"]',
            'main section a[href*="/reel/"]',
        ]
        total_examined = 0
        for sel in selectors:
            anchors = page.locator(sel)
            count = await anchors.count()
            total_examined += count
            for i in range(count):
                try:
                    href = await anchors.nth(i).get_attribute("href")
                    if not href:
                        continue
                    url = f"https://www.instagram.com{href}" if href.startswith("/") else href
                    url = url.split("?")[0]
                    if is_detail_url(url):
                        seen.add(url)
                except Exception:
                    continue

        # Fallback: scan all anchors via JS if selectors above yielded nothing new
        if total_examined == 0 or len(seen) == 0:
            try:
                hrefs = await page.evaluate(
                    "Array.from(document.querySelectorAll('a')).map(a => a.getAttribute('href') || '').filter(Boolean)"
                )
                for href in hrefs:
                    url = f"https://www.instagram.com{href}" if href.startswith("/") else href
                    url = url.split("?")[0]
                    if is_detail_url(url):
                        seen.add(url)
                total_examined = len(hrefs)
            except Exception:
                pass

        print(f"  scanned ~{total_examined} anchors, collected {len(seen)} unique post links")

    # Scroll to load grid lazily
    for _ in range(60):  # cap scrolls
        await grab_links()
        if max_posts and len(seen) >= max_posts:
            break
        # Scroll down a bit; try both wheel and window.scrollBy
        await page.mouse.wheel(0, 2500)
        try:
            await page.evaluate("window.scrollBy(0, 2000)")
        except Exception:
            pass
        await page.wait_for_timeout(900)
        if len(seen) == last_size:
            # nothing new loaded
            break
        last_size = len(seen)

    links = list(seen)
    links.sort()
    if max_posts:
        links = links[: max_posts]
    return links


async def load_all_comments(page: Page, max_iters: int) -> None:
    selectors = [
        'button:has-text("View all comments")',
        'button:has-text("View more comments")',
        'button:has-text("Load more comments")',
        'svg[aria-label="Load more comments"]',
        "text=View all",
        "text=View more",
    ]
    root = ""
    try:
        if await page.locator('div[role="dialog"]').count() > 0:
            root = 'div[role="dialog"] '
    except Exception:
        pass

    last_comment_count = -1
    for i in range(max_iters):
        # First, try to click any "load more" buttons
        clicked = False
        for sel in selectors:
            try:
                button = page.locator(sel).first
                if await button.is_visible():
                    await button.click(timeout=1500)
                    await page.wait_for_timeout(1000) # Wait for new comments to load
                    clicked = True
                    break
            except Exception:
                continue
        
        # Then, scroll to load more
        try:
            # A more robust way to find the last comment
            comment_list = page.locator(root + "ul, " + root + "div[role=list]")
            last_comment = comment_list.locator("li, div[role=listitem]").last
            if await last_comment.count() > 0:
                await last_comment.scroll_into_view_if_needed()
                await page.wait_for_timeout(800)
        except Exception:
            # Fallback to aggressive scrolling
            await page.mouse.wheel(0, 2000)
            await page.wait_for_timeout(500)
            try:
                await page.evaluate("window.scrollBy(0, 2000)")
            except Exception:
                pass
            await page.wait_for_timeout(500)

        # Check if we are stuck
        current_comment_count = await page.locator(root + "ul li, " + root + "div[role=listitem]").count()
        if not clicked and current_comment_count == last_comment_count:
            print("  - No new comments loaded, stopping.")
            break
        last_comment_count = current_comment_count

    # Final pass to expand any "more" text within comments
    try:
        more_buttons = page.locator(root + "button:has-text('more')")
        for i in range(await more_buttons.count()):
            try:
                await more_buttons.nth(i).click(timeout=500)
            except Exception:
                pass
    except Exception:
        pass


async def extract_comments(page: Page, post_url: str) -> List[dict]:
    root_selector = ""
    try:
        if await page.locator('div[role="dialog"]').count() > 0:
            root_selector = 'div[role="dialog"]'
    except Exception:
        pass

    # Ultimate multi-strategy extraction script
    data = await page.evaluate(
        """
        (rootSel) => {
            const scope = rootSel ? document.querySelector(rootSel) : document;
            if (!scope) return [];
            let results = [];

            // Strategy 1: Specific, structured query
            const commentDivs = scope.querySelectorAll('div:has(> div > a[href])');
            if (commentDivs.length > 0) {
                for (const div of commentDivs) {
                    const usernameAnchor = div.querySelector('a[href]');
                    const commentSpan = div.querySelector(':scope > div > span');
                    if (usernameAnchor && commentSpan) {
                        const username = (usernameAnchor.textContent || '').trim();
                        const text = (commentSpan.textContent || '').trim();
                        if (username && text) results.push({ username, text });
                    }
                }
            }
            if (results.length > 0) return results;

            // Strategy 2: General list item query
            const items = scope.querySelectorAll('ul li');
            if (items.length > 0) {
                for (const item of items) {
                    const usernameAnchor = item.querySelector('a[href]');
                    const commentSpan = item.querySelector('span');
                    if (usernameAnchor && commentSpan) {
                        const username = (usernameAnchor.textContent || '').trim();
                        const text = (commentSpan.textContent || '').trim();
                        if (username && text && !text.includes('Like') && !text.includes('Reply')) {
                            results.push({ username, text });
                        }
                    }
                }
            }
            if (results.length > 0) return results;

            // Strategy 3: Brute-force text dump
            const container = scope.querySelector('section, main');
            if (container) {
                const lines = (container.innerText || '').split('\\n');
                for (const line of lines) {
                    const text = line.trim();
                    if (text.length > 5) { // Simple filter for noise
                        results.push({ username: 'unknown', text });
                    }
                }
            }
            return results;
        }
        """,
        root_selector,
    )

    comments = []
    for item in data or []:
        text = str(item.get("text", "")).strip()
        username = str(item.get("username", "")).strip()
        if text and username:
            comments.append({"post": post_url, "username": username, "comment": text})

    # Deduplicate
    uniq = []
    seen = set()
    for c in comments:
        key = (c.get("username", ""), c["comment"])
        if key not in seen:
            uniq.append(c)
            seen.add(key)
    return uniq


async def scrape_comments(opts: ScrapeOptions) -> List[dict]:
    username = os.getenv("IG_USERNAME")
    password = os.getenv("IG_PASSWORD")
    if not username or not password:
        raise RuntimeError("IG_USERNAME and IG_PASSWORD must be set in env or .env")

    async with async_playwright() as p:
        # Always create a fresh browser instance (no persisted profile)
        try:
            browser = await p.chromium.launch(headless=opts.headless, channel=opts.browser_channel)
        except Exception as e:
            print(f"[browser] Launch with channel '{opts.browser_channel}' failed ({e}); falling back to bundled Chromium…")
            browser = await p.chromium.launch(headless=opts.headless)
        context = await browser.new_context()
        # Slightly relaxed defaults for slower pages
        context.set_default_timeout(30_000)
        context.set_default_navigation_timeout(35_000)
        page = await context.new_page()

        await login(page, username, password)
        if opts.debug:
            try:
                data_dir = ensure_data_dir()
                await page.screenshot(path=os.path.join(data_dir, "login_debug.png"), full_page=True)
            except Exception:
                pass

        links = await collect_post_links(page, opts.page_url, opts.max_posts)
        if opts.debug:
            try:
                data_dir = ensure_data_dir()
                await page.screenshot(path=os.path.join(data_dir, "profile_debug.png"), full_page=True)
            except Exception:
                pass
        print(f"Found {len(links)} posts to visit")
        if opts.debug:
            preview = "\n  - ".join(links[:10])
            if preview:
                print(f"Preview links (up to 10):\n  - {preview}")

        all_comments: List[dict] = []
        if len(links) == 0:
            print("No post links collected — falling back to clicking grid thumbnails…")

            async def open_first_grid_post() -> bool:
                # Try direct anchor patterns first
                direct_anchor = page.locator('a[href*="/p/"], a[href*="/reel/"], a[href*="/tv/"]')
                try:
                    da_count = await direct_anchor.count()
                    print(f"  grid-fallback: direct anchors count={da_count}")
                    if da_count > 0:
                        await direct_anchor.first.click(timeout=4000)
                        # Either navigates or opens dialog; wait briefly for either
                        try:
                            await page.wait_for_selector('div[role="dialog"] article', timeout=6000)
                        except Exception:
                            pass
                        return True
                except Exception:
                    pass

                # Then try grid-based anchors without :has()
                grid_anchor = page.locator('div[role="grid"] a, article a')
                try:
                    ga_count = await grid_anchor.count()
                    print(f"  grid-fallback: grid anchors count={ga_count}")
                    if ga_count > 0:
                        first = grid_anchor.first
                        try:
                            await first.scroll_into_view_if_needed()
                        except Exception:
                            pass
                        await first.click(timeout=4000, force=True)
                        try:
                            await page.wait_for_selector('div[role="dialog"] article', timeout=6000)
                        except Exception:
                            pass
                        return True
                except Exception:
                    pass

                # As a last resort, click via JS (some overlays intercept Playwright click)
                try:
                    clicked_href = await page.evaluate(
                        (
                            "(() => {\n"
                            "  const a = document.querySelector(\"a[href*='/p/'], a[href*='/reel/'], a[href*='/tv/']\");\n"
                            "  if (a) { a.click(); return a.getAttribute('href'); }\n"
                            "  const g = document.querySelector(\"div[role='grid'] a, article a\");\n"
                            "  if (g) { g.click(); return g.getAttribute('href'); }\n"
                            "  return null;\n"
                            "})()"
                        )
                    )
                    if clicked_href:
                        print(f"  grid-fallback: clicked via JS href={clicked_href}")
                        try:
                            await page.wait_for_selector('div[role="dialog"] article', timeout=6000)
                        except Exception:
                            pass
                        return True
                except Exception:
                    pass

                # Small nudge scroll and retry once
                try:
                    await page.evaluate("window.scrollBy(0, 800)")
                except Exception:
                    pass
                try:
                    if await direct_anchor.count() > 0:
                        await direct_anchor.first.click(timeout=3000)
                        return True
                except Exception:
                    pass

                return False

            async def current_post_permalink() -> Optional[str]:
                try:
                    # The time element links to the canonical permalink
                    link = page.locator('div[role="dialog"] a:has(time)')
                    if await link.count() > 0:
                        href = await link.first.get_attribute('href')
                        if href:
                            return 'https://www.instagram.com' + href if href.startswith('/') else href
                except Exception:
                    pass
                # As a fallback, look for any detail-like link within dialog
                try:
                    for sel in [
                        'div[role="dialog"] a[href*="/p/"]',
                        'div[role="dialog"] a[href*="/reel/"]',
                        'div[role="dialog"] a[href*="/tv/"]',
                    ]:
                        loc = page.locator(sel)
                        if await loc.count() > 0:
                            href = await loc.first.get_attribute('href')
                            if href:
                                return 'https://www.instagram.com' + href if href.startswith('/') else href
                except Exception:
                    pass
                return None

            async def click_next_post() -> bool:
                for sel in [
                    'button[aria-label="Next"]',
                    'svg[aria-label="Next"]',
                    'a[aria-label="Next"]',
                ]:
                    try:
                        if await page.locator(sel).count() > 0:
                            await page.locator(sel).first.click(timeout=2000)
                            await page.wait_for_timeout(800)
                            return True
                    except Exception:
                        continue
                return False

            opened = await open_first_grid_post()
            if not opened:
                print("Could not open first grid post. Exiting fallback path.")
            else:
                max_iter = opts.max_posts or 20
                for i in range(max_iter):
                    link = await current_post_permalink() or f"dialog_post_{i+1}"
                    print(f"[dialog {i+1}/{max_iter}] Extracting from: {link}")
                    try:
                        await load_all_comments(page, opts.max_comment_loads)
                        post_comments = await extract_comments(page, link)
                        print(f"  + extracted {len(post_comments)} comments")
                        all_comments.extend(post_comments)
                    except Exception as e:
                        print(f"  ! error extracting dialog post: {e}")

                    moved = await click_next_post()
                    if not moved:
                        print("No next arrow; ending dialog crawl.")
                        break
        else:
            for idx, link in enumerate(links, start=1):
                print(f"[{idx}/{len(links)}] Visiting: {link}")
                post_page: Page = await context.new_page()
                try:
                    await post_page.goto(link, wait_until="domcontentloaded")
                    await post_page.wait_for_selector("article, main", timeout=25000)
                    if opts.debug:
                        try:
                            data_dir = ensure_data_dir()
                            await post_page.screenshot(path=os.path.join(data_dir, f"post_{idx}.png"), full_page=True)
                        except Exception:
                            pass
                    await load_all_comments(post_page, opts.max_comment_loads)
                    post_comments = await extract_comments(post_page, link)
                    print(f"  + extracted {len(post_comments)} comments")
                    all_comments.extend(post_comments)
                except Exception as e:
                    print(f"  ! error on {link}: {e}")
                finally:
                    try:
                        await post_page.close()
                    except Exception:
                        pass

        await context.close()
        await browser.close()
        return all_comments


def write_csv(rows: List[dict], path: str) -> None:
    if not rows:
        return
    fieldnames = ["post", "username", "comment"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})


async def _amain():
    import argparse

    load_dotenv()

    parser = argparse.ArgumentParser(description="Scrape Instagram comments from a profile")
    parser.add_argument("--page-url", default=os.getenv("IG_PAGE_URL"), help="Profile URL to scrape")
    parser.add_argument("--max-posts", type=int, default=None, help="Limit number of posts to visit")
    parser.add_argument("--max-comment-loads", type=int, default=15, help="Max times to click 'view more comments'")
    parser.add_argument("--headless", dest="headless", action="store_true")
    parser.add_argument("--no-headless", dest="headless", action="store_false")
    parser.set_defaults(headless=True)
    parser.add_argument("--debug", action="store_true", help="Save screenshots to data/ for debugging")
    parser.add_argument("--browser-channel", default="chrome", help="Browser channel to use (e.g., chrome). Fallbacks to bundled Chromium if unavailable.")

    args = parser.parse_args()
    if not args.page_url:
        raise SystemExit("--page-url is required (or set IG_PAGE_URL)")

    opts = ScrapeOptions(
        page_url=args.page_url,
        max_posts=args.max_posts,
        max_comment_loads=args.max_comment_loads,
        headless=args.headless,
        debug=args.debug,
        browser_channel=args.browser_channel,
    )

    comments = await scrape_comments(opts)
    data_dir = ensure_data_dir()
    out_path = os.path.join(data_dir, "comments.csv")
    write_csv(comments, out_path)
    print(f"Saved {len(comments)} comments to {out_path}")


if __name__ == "__main__":
    asyncio.run(_amain())
