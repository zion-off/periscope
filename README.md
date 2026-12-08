# periscope

Periscope keeps one Google Chrome running on a remote Linux host, such as an EC2 instance. You see and use that Chrome from your own machine over VNC, through an SSH tunnel. Scripts drive the same Chrome over the Chrome DevTools Protocol (DevTools for short), with Playwright, Puppeteer or Selenium. Its traffic leaves from the host's network, and its profile keeps logins and cookies between restarts. So you can log in to a site by hand once, and your automation on the host can use that session.

Periscope is a single Python file with no dependencies. The same file is the CLI on your machine and on the host. On your machine, host commands such as `periscope status` run on the host over SSH.

## Requirements

Your machine needs macOS or Linux, Python 3.8 or newer, and OpenSSH.

The host needs:

- an x86_64 CPU, because Google Chrome has no Linux build for ARM (so Graviton instance types won't work)
- Ubuntu 20.04 or newer, Debian, or Amazon Linux 2023, with systemd
- Python 3.8 or newer and sudo
- SSH access from your machine

The host needs no inbound ports other than SSH. The setup has been tested on Ubuntu 20.04. The code path for Amazon Linux 2023 and other dnf-based distributions hasn't been tested yet.

## Install on your machine

```sh
git clone git@github.com:zion-off/periscope.git
cd periscope
make install
```

`make install` links `periscope` into `~/.local/bin` and its man page into `~/.local/share/man`. If `~/.local/bin` isn't on your `PATH`, add it, or run `make install PREFIX=/usr/local`.

## Set up a host

First make sure `ssh HOST` works, where HOST is an alias from `~/.ssh/config` or `user@address`. Then run:

```sh
periscope init HOST
```

If you leave out HOST, `init` asks for it and lists the hosts in your SSH config. It then does the following, and stops with an explanation if any step fails:

1. It checks that the host meets the requirements above.
2. It copies itself to `~/.local/bin/periscope` on the host.
3. It runs `periscope install` on the host. That installs Google Chrome, TigerVNC, the Openbox window manager and fonts for non-Latin scripts and emoji, sets a VNC password, and installs, enables and starts the systemd services.
4. It saves HOST as your default host in `~/.config/periscope/config`.
5. It opens an SSH tunnel and checks that VNC and Chrome answer through it.

`init` asks you to choose a VNC password of 6 to 8 characters, or generates one if you press Enter. VNC itself uses only the first 8 characters of a password. If `init` generates the password, it prints it once at the end, so save it somewhere. If the host already has a password, `init` keeps it. You can run `init` again at any time. It changes only what is missing or outdated, and it updates the host to your version of periscope. If periscope on the host is a link into a git checkout there (`make install`), `init` leaves it alone, and you update it with `git pull` instead.

If your SSH host entry has `LocalForward` lines, the tunnel opens those forwards too, and they fail if another SSH session already holds the same ports. Periscope warns about this. A second `Host` entry for the same machine without the forwards avoids the problem.

## Use the browser

```sh
periscope view
```

`view` starts the tunnel if needed and opens `vnc://127.0.0.1:5901` in your VNC viewer, which is Screen Sharing on macOS. When the viewer asks for a password, enter the VNC password and leave any username field empty. Screen Sharing offers to save the password in your keychain, so it asks only once. You then see Chrome on the host's virtual display. If you close Chrome's last window, systemd starts Chrome again with the same profile.

New Chrome windows open full-screen on top of the others. Switch between windows with Option+Tab, because Screen Sharing sends Option as Alt and the window manager switches windows on Alt+Tab. You can also drag a window by the empty part of its tab strip. Chrome on the host runs on Linux, so its keyboard shortcuts use Control, not Command. For example, Control+T opens a tab and Control+Shift+W closes a window.

The tunnel runs in the background until you stop it with `periscope tunnel stop`. While it runs, it forwards two ports from the host to your machine: VNC on local port 5901 and DevTools on local port 9222.

## Drive it from scripts

Scripts attach to the running Chrome. They must not launch their own Chrome with the profile, because Chrome allows only one process per profile. On the host the DevTools address is `http://127.0.0.1:9222`. On your machine it is the same address while the tunnel runs.

Playwright (Python):

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    context = browser.contexts[0]  # the shared profile, with its logins
    page = context.new_page()
    page.goto("https://example.com")
    print(page.title())
    page.close()
```

Puppeteer:

```js
import puppeteer from "puppeteer-core";

const browser = await puppeteer.connect({ browserURL: "http://127.0.0.1:9222" });
const page = await browser.newPage();
await page.goto("https://example.com");
console.log(await page.title());
await page.close();
await browser.disconnect();
```

Selenium (Python) needs a chromedriver whose major version matches the host's Chrome:

```python
from selenium import webdriver

options = webdriver.ChromeOptions()
options.debugger_address = "127.0.0.1:9222"
driver = webdriver.Chrome(options=options)
```

You can use the browser while a script runs. Work in your own tab or window, and leave the script's tab alone. The script sends its clicks and keystrokes to its own page over DevTools, so your typing doesn't reach its page and its typing doesn't reach yours. If you click or navigate in the script's tab, its next step can fail. Logins are shared, so if you sign out of a site, the script is signed out too. The script keeps full speed while its tab is behind yours, because periscope starts Chrome with background throttling turned off.

Close only the pages your script opened. In Puppeteer, end with `browser.disconnect()` and never `browser.close()`, because `close()` shuts down the shared Chrome for everyone. Install `puppeteer-core` rather than `puppeteer`, and with Playwright skip `playwright install`, because neither needs its own copy of Chromium. The `examples/` directory has runnable versions of these scripts.

### Scripts that run for days

Two things can interrupt a script that runs for a long time. If Chrome reaches its memory cap (see [Memory](#memory)), the kernel kills one tab's renderer, and if that tab is the script's page, every call on the page fails from then on. If Chrome itself exits, systemd starts it again within a few seconds with the same profile and logins, but the script's connection is gone. `examples/playwright_long_running.py` recovers from both: when a step fails, it opens a new page, reconnecting first if Chrome went away, and runs the step again. Write your steps so that running one again from the start is safe.

Use a recent Playwright, which needs Python 3.10 or newer. Playwright 1.48, the newest release that installs on Python 3.8, can't attach to a Chrome that has a crashed tab (one showing "Aw, Snap!") until someone reloads or closes that tab. Playwright 1.65 attaches without trouble.

Other programs on the host can run their own Chrome, headless or not, alongside the shared one. Give it its own profile, which Playwright's `launch()` does by default, and a DevTools port other than 9222. Don't stop it with `pkill chrome` or `killall chrome`, because those kill the shared Chrome too.

### Let an AI agent drive it

An AI agent such as Claude Code can use the shared Chrome, and you can watch it work in `periscope view`. Periscope itself has no agent support. The agent attaches over DevTools like any script, through Google's [Chrome DevTools MCP server](https://github.com/ChromeDevTools/chrome-devtools-mcp). MCP (Model Context Protocol) is how an agent gets tools from another program. With `--browserUrl`, the server attaches to the running Chrome instead of launching its own, and when the agent's session ends it disconnects and leaves Chrome running.

To add the server to Claude Code, run this on the machine where Claude Code runs:

```sh
claude mcp add -s user chrome -- npx -y chrome-devtools-mcp@latest --browserUrl http://127.0.0.1:9222 --backgroundNewPages
```

`chrome` is only the name Claude Code shows for the server, and `-s user` makes it available in every directory. The server needs Node.js. On the host it reaches Chrome directly. On your machine it reaches Chrome through the tunnel, so run `periscope tunnel start` first. `@latest` fetches the newest release each time the server starts, so replace `latest` with a version number if you want it to stay the same. Claude Code sessions that start after this get tools to list, open, select and close tabs, navigate, click, type, read pages, take screenshots and run JavaScript.

The agent shares the browser with you the same way a script does, with these differences:

- The agent sees every tab, including yours, and can close any of them except the last one. Tell it which tabs it may use, for example in your `CLAUDE.md`: open its own tabs, and never close or navigate a tab it didn't open.
- Without `--backgroundNewPages`, each tab the agent opens comes to the front, and if you're typing at that moment, your keystrokes go to its tab. With the option, its new tabs open behind yours, and you click one to watch it. The agent can still bring a tab to the front when it selects one.
- The agent is signed in to every site the profile is signed in to. A page can contain text written to make an agent do something you didn't ask for, so watch what it does on sites where a mistake would be costly.

## Get notified when something needs you

`periscope notify --set COMMAND` saves a command that `periscope notify MESSAGE` runs on the host, with the message on stdin and in `$PERISCOPE_MESSAGE` (and `$PERISCOPE_TITLE`). For example, with ntfy: `periscope notify --set 'curl -fsS -H "Title: $PERISCOPE_TITLE" -d "$PERISCOPE_MESSAGE" https://ntfy.sh/YOUR_TOPIC'`, then `periscope notify --test`. Scripts can call `periscope notify` to reach you.

`periscope monitor --enable` runs a service that checks the health every minute and runs that command when a health check fails or a script stops running. Each problem is announced once while it lasts, even if the monitor restarts, and followed by a message when everything recovers. A problem that clears and comes back is announced again. The monitor restarts itself when its script file changes, so an update takes effect within a minute. `periscope monitor --disable` removes it, and so does `uninstall`.

## Run scripts as services

A script that should keep running, such as a watcher that uses the shared Chrome, needs to start at boot, restart if it crashes, and restart when Chrome does. `periscope script` does that without systemd units. On the host, or from your machine over SSH:

```sh
periscope script add watcher --cwd ~/watcher -- .venv/bin/python -u watch.py
periscope script list
periscope script logs watcher -f
```

Everything after `--` is the command. It runs on the host as you, in `--cwd` (default: the directory you're in when you run it on the host; over SSH you must pass `--cwd`, and should quote `~` so your local shell doesn't expand it). A relative program path is resolved against `--cwd`, and a virtualenv's `python` is used as it is. The script gets your `PATH` plus `~/.local/bin`, because systemd's own `PATH` leaves out where tools such as the Copilot CLI are usually installed. Use `--env KEY=VALUE` for anything else.

The script starts at boot, restarts 10 seconds after it exits, and restarts with Chrome when you run `periscope restart`. If Chrome restarts by itself after a crash the script keeps running, so it should reconnect on its own. `periscope status` lists scripts and warns about ones that aren't running, and `periscope uninstall` removes them. Run `periscope script add` again with the same name to change a script. `start`, `stop`, `restart` and `remove` take script names, and `--memory SIZE` caps a script's memory.

## Commands

Run `periscope --help` for the full list and `periscope COMMAND --help` for each command's options. `man periscope` covers the same ground.

| Command | Runs on | What it does |
| --- | --- | --- |
| `init [HOST]` | your machine | Sets up a host and makes it the default. |
| `view` | your machine | Opens the shared Chrome in your VNC viewer. |
| `tunnel [start\|stop\|status]` | your machine | Starts, stops or checks the SSH tunnel. |
| `config` | your machine | Shows each setting and where its value comes from. |
| `status` | host | Checks the services, Chrome, VNC, the profile and the tunnel. |
| `tabs` | host | Lists the open tabs. |
| `start`, `stop`, `restart [SERVICE]` | host | Controls the services. |
| `logs [SERVICE] [-f]` | host | Shows service logs from the systemd journal. `install` and `script add` cap the whole journal at 100 MB (`/etc/systemd/journald.conf.d/periscope.conf`); `uninstall` removes the cap. |
| `update [--check]` | host | Upgrades Chrome and restarts it. |
| `memory [SIZE]` | host | Shows Chrome's memory use, or changes its cap. |
| `script [add\|list\|start\|stop\|restart\|logs\|remove]` | host | Runs your own programs next to Chrome as services. |
| `vnc-password` | host | Changes the VNC password. |
| `install` | host | Installs the packages and services. `init` runs it for you. |
| `uninstall [--purge]` | host | Stops and removes the services. |

Every command accepts `--host HOST`, `-q` (print only errors and requested data), `-v` (print each command it runs), `--dry-run` (show changes without making them) and `--color auto|always|never`. Commands that report state accept `--json`. Exit status 0 means success, 1 means failure, and 2 means a usage error. For `status` and `tunnel status`, 0 also means healthy or running, so `periscope status -q || periscope restart` works in scripts.

## Configuration

`periscope init` writes the config file `~/.config/periscope/config`. You can also edit it by hand:

```ini
[periscope]
host = my-ec2
local_vnc_port = 5901
local_cdp_port = 9222
remote_command = ~/.local/bin/periscope
```

Only `host` is required. Host commands go to the host given by `--host`. Without `--host`, they go to `$PERISCOPE_HOST`, and without that, to `host` in the config file. If none of these is set, or if you pass `--host=''`, host commands run on the machine you're on. That is how they run on the host itself. Change `local_vnc_port` or `local_cdp_port` if those ports are taken on your machine.

## What runs on the host

Periscope installs three systemd services, and one more for each script you add. They run as the user who ran `install`, start at boot, and restart if they exit.

- `periscope-vnc.service` runs TigerVNC's `Xvnc` server, which provides the virtual display `:99` and serves it over VNC on `127.0.0.1:5900`.
- `periscope-wm.service` runs the Openbox window manager on that display. It is optional. If the host's package manager has no `openbox` package, `install` warns and leaves this service out. Chrome then still fills the display, but its windows can't be switched.
- `periscope-chrome.service` runs Chrome on that display, with DevTools on `127.0.0.1:9222`. Chrome starts with flags that stop it from slowing down tabs and windows that aren't in front, so scripts keep full speed while you use another tab.
- `periscope-script-NAME.service` runs one of your scripts. It is added with `periscope script add` and follows `periscope-chrome.service`.

The window manager and Chrome both depend on `periscope-vnc`, so stopping or restarting `vnc` also stops or restarts them. Chrome doesn't depend on the window manager, so restarting `wm` leaves Chrome and its tabs alone.

Periscope keeps its files on the host in three places:

- The Chrome profile is in `~/.local/share/periscope/chrome-profile`.
- The VNC password is in `~/.config/periscope/vnc-passwd`. `Xvnc` reads that file for every new connection, so a password change needs no restart.
- The unit files are in `/etc/systemd/system/`. `install` generates them from templates in `bin/periscope`, so edit the templates and run `periscope install` instead of editing the unit files.

## Memory

Chrome's memory is capped, so a tab that leaks memory can't use up the host's memory and slow down or kill other programs. The default cap is 4 GiB, or half the memory on hosts with less than 8 GiB. That holds a handful of heavy tabs with room to spare. Chrome and all its processes count toward the cap, and other programs on the host don't.

When Chrome reaches the cap, the kernel kills the Chrome process it scores highest, which is almost always the renderer of a busy tab. That tab shows "Aw, Snap!" until you reload it, and the browser and the other tabs keep running. If the kernel kills the browser process itself, systemd starts Chrome again within a few seconds, with the same profile and its logins, but the open tabs close.

`periscope memory` shows how much memory Chrome uses, its cap, how many times it has reached the cap since it last started, and how much memory the host has available. `periscope status` shows the same line, and warns when Chrome uses more than 90% of its cap, has reached it, or the host is low on memory. To change the cap, pass a size:

```sh
periscope memory 6G     # or 25% of the host's memory, or infinity for no cap
```

The new cap applies at once, and Chrome keeps running. If Chrome already uses more than the new cap, the kernel frees memory and may crash tabs to get under it. `periscope install --chrome-memory SIZE` sets the cap too, and without that option `install` keeps the current one.

The cap is systemd's `MemoryMax=` setting on `periscope-chrome.service`. It works with cgroup v1, which Ubuntu 20.04 uses, and with cgroup v2.

## Security

Both ports listen only on the host's loopback interface, so they are reachable only through SSH or by processes on the host. DevTools has no authentication. Any process on the host, or on your machine while the tunnel runs, can control the browser and read the cookies of every site the profile is logged in to. Keep that in mind on a host that other people share.

Chrome on Linux normally encrypts saved passwords and cookies with a desktop keyring. The host has no keyring, so periscope starts Chrome with `--password-store=basic`, which stores them under a fixed key in the profile. Anyone who can read the profile directory can read them.

The VNC password protects the screen as a second layer behind SSH. VNC authentication is weak, which is one reason periscope never exposes the VNC port to the network.

## Troubleshooting

Start with `periscope status`. It names each problem and the command that fixes it or shows more detail. `periscope logs chrome` and `periscope logs vnc` show what the services printed.

If pages show boxes in place of characters, the host has no font for that script. `periscope install` adds Google's Noto fonts, which cover most scripts, emoji, and Chinese, Japanese and Korean. On Ubuntu and Debian these are the `fonts-noto-core`, `fonts-noto-color-emoji` and `fonts-noto-cjk` packages. Chrome reads the list of fonts only when it starts, so run `periscope restart chrome` afterwards. That closes open tabs. `periscope status` warns when no font covers Bangla, Korean or emoji.

If you've forgotten the VNC password, set a new one with `periscope vnc-password`. The new password applies to the next connection, and Chrome keeps running. If your viewer saved the old password, it is rejected on the next connection, so enter the new one and save it again.

If `periscope view` reports that a local port is in use, another program holds port 5901 or 9222 on your machine. Set `local_vnc_port` or `local_cdp_port` in the config file to a free port.

If `status` reports that Chrome was upgraded but the old version is still running, run `periscope restart chrome`. `periscope update` does this for you after an upgrade.

If `status` on your machine warns that the host runs a different version of periscope, run `periscope init` again to copy your version to the host.

## Uninstall

`periscope uninstall` stops and removes the services and keeps the Chrome profile and VNC password. Add `--purge` to delete those too. Neither removes the packages. Remove `google-chrome-stable` and TigerVNC with your package manager if you no longer need them. On your machine, run `make uninstall` and delete `~/.config/periscope`.

## Development

`make test` runs the unit tests, and `make lint` checks that the script compiles and that the man page has no errors. Both use only the Python standard library. The tests don't touch systemd, SSH or the network.
