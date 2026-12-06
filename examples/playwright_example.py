"""Open a page in the shared Chrome with Playwright and print its title.

Run on the host, or on your machine while `periscope tunnel start` is running:

    pip install playwright        # no `playwright install` needed
    python3 examples/playwright_example.py https://example.com

Set PERISCOPE_CDP_URL if DevTools isn't at http://127.0.0.1:9222.
"""

import os
import sys

from playwright.sync_api import sync_playwright

CDP_URL = os.environ.get("PERISCOPE_CDP_URL", "http://127.0.0.1:9222")


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0]  # the shared profile, with its logins and cookies
        page = context.new_page()
        try:
            page.goto(url)
            print(page.title())
        finally:
            page.close()  # close only our tab and leave the shared Chrome running


if __name__ == "__main__":
    main()
