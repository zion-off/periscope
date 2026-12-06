"""Run a Playwright job in the shared Chrome for days, through tab crashes and Chrome restarts.

Two things can interrupt a long-running script:

- Chrome reaches its memory cap, and the kernel kills one tab's renderer. If
  that tab is the script's page, every call on the page fails from then on.
- Chrome itself exits and systemd starts it again a few seconds later, with the
  same profile and logins. The script's connection to DevTools is gone.

This script handles both: when a step fails, it opens a fresh page, reconnecting
first if Chrome went away, and runs the step again. Write your steps so that
running one again from the start is safe.

Use a recent Playwright, which needs Python 3.10 or newer. Playwright 1.48, the
newest release that installs on Python 3.8, can't attach to a Chrome that has a
crashed tab (one showing "Aw, Snap!") until that tab is reloaded or closed;
1.65 attaches fine.

Run on the host, or on your machine while `periscope tunnel start` is running:

    pip install playwright        # no `playwright install` needed
    python3 examples/playwright_long_running.py https://example.com

Set PERISCOPE_CDP_URL if DevTools isn't at http://127.0.0.1:9222, and
INTERVAL to the number of seconds between steps (default 60). Stop it with Ctrl-C.
"""

import os
import sys
import time
import urllib.request

from playwright.sync_api import Browser, Error, Page, Playwright, sync_playwright

CDP_URL = os.environ.get("PERISCOPE_CDP_URL", "http://127.0.0.1:9222")
INTERVAL = float(os.environ.get("INTERVAL", "60"))
RETRY_DELAY = 5.0  # seconds between attempts while Chrome restarts


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), message, file=sys.stderr, flush=True)


def devtools_answers() -> bool:
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=5):
            return True
    except OSError:
        return False


def connect(p: Playwright) -> Browser:
    """Attach to the shared Chrome, waiting for as long as it takes to come back."""
    while True:
        try:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=30_000)
            log("connected to Chrome at {}".format(CDP_URL))
            return browser
        except Error as exc:
            if devtools_answers():
                log("Chrome answers at {} but Playwright couldn't attach: {}. If a tab shows "
                    "\"Aw, Snap!\", reload or close it, or upgrade Playwright".format(
                        CDP_URL, exc.message.splitlines()[0].rstrip(".")))
            else:
                log("waiting for Chrome at {}: {}".format(CDP_URL, exc.message.splitlines()[0]))
            time.sleep(RETRY_DELAY)


def step(page: Page, url: str) -> None:
    """One unit of work. Replace this with your own; it runs again after a failure."""
    page.goto(url)
    print(page.title(), flush=True)


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    with sync_playwright() as p:
        browser = None
        page = None
        try:
            while True:
                try:
                    if browser is None or not browser.is_connected():
                        browser, page = connect(p), None
                    if page is None or page.is_closed():
                        # contexts[0] is the shared profile, with its logins and cookies.
                        page = browser.contexts[0].new_page()
                        page.on("crash", lambda _: log("the page crashed; opening a new one"))
                    step(page, url)
                except Error as exc:
                    log("step failed, retrying: {}".format(exc.message.splitlines()[0]))
                    if page is not None and browser is not None and browser.is_connected():
                        try:
                            page.close()  # a crashed or stuck page is no use; start fresh
                        except Error:
                            pass
                    page = None
                    time.sleep(RETRY_DELAY)
                    continue
                time.sleep(INTERVAL)
        except KeyboardInterrupt:
            pass
        finally:
            # Close only our tab. Never browser.close(): leave the shared Chrome running.
            if page is not None and not page.is_closed() and browser is not None \
                    and browser.is_connected():
                page.close()


if __name__ == "__main__":
    main()
