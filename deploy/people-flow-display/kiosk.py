#!/usr/bin/env python3
"""Run the kiosk while the configured Linux DRM connector has a display."""

import argparse
import fcntl
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener


POLL_SECONDS = 2
DISPLAY_URL = 'http://127.0.0.1:8771/'
STATUS_URL = DISPLAY_URL + 'api/people-flow/display/status'
LOCAL_HTTP = build_opener(ProxyHandler({}))


def connector_state(path):
    try:
        return path.read_text(encoding='ascii').strip()
    except OSError:
        return 'unavailable'


def page_ready():
    try:
        with LOCAL_HTTP.open(DISPLAY_URL, timeout=1) as response:
            return response.status == 200 and response.headers.get_content_type() == 'text/html'
    except (URLError, TimeoutError):
        return False


def display_enabled():
    """Return None when the upstream status cannot be confirmed."""
    try:
        with LOCAL_HTTP.open(STATUS_URL, timeout=1) as response:
            status = json.load(response)
            enabled = status.get('enabled') if isinstance(status, dict) else None
            return enabled if isinstance(enabled, bool) else None
    except HTTPError as exc:
        with exc:
            return False if exc.code in (401, 403, 404) else None
    except (OSError, HTTPException, ValueError):
        return None


def stop_browser(browser):
    # Chromium starts helper processes in the kiosk process group.
    try:
        os.killpg(browser.pid, signal.SIGTERM)
        browser.wait(timeout=3)
    except ProcessLookupError:
        browser.wait()
    except subprocess.TimeoutExpired:
        pass
    finally:
        try:
            os.killpg(browser.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        browser.wait()


def monitor(status_file, command, shutdown):
    browser = None
    previous_state = None
    try:
        while not shutdown.is_set():
            state = connector_state(status_file)
            if state != previous_state:
                logging.info('%s: %s', status_file, state)
                previous_state = state

            enabled = display_enabled() if state == 'connected' else False
            if browser is not None and (enabled is False or browser.poll() is not None):
                stop_browser(browser)
                browser = None

            if enabled is True and browser is None and page_ready() and not shutdown.is_set():
                try:
                    browser = subprocess.Popen(command, start_new_session=True)
                    logging.info('Kiosk started (PID %s)', browser.pid)
                except OSError as exc:
                    logging.error('Cannot start Chromium: %s', exc)

            shutdown.wait(POLL_SECONDS)
    finally:
        if browser is not None:
            stop_browser(browser)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connector', required=True, help='DRM connector directory name, such as card0-HDMI-A-1')
    parser.add_argument('--chromium', default='chromium', help='Chromium executable name or absolute path')
    parser.add_argument('--profile-dir', type=Path, help='Directory Chromium can write to for its kiosk profile')
    args = parser.parse_args()
    if Path(args.connector).name != args.connector or not args.connector.startswith('card'):
        parser.error('--connector must be a DRM connector name from /sys/class/drm')
    if os.getuid() == 0:
        parser.error('Run this program as the desktop user.')

    status_file = Path('/sys/class/drm') / args.connector / 'status'
    state_dir = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'people-flow-kiosk'
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    profile_dir = args.profile_dir.expanduser().absolute() if args.profile_dir else state_dir / 'chromium'
    profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    command = [
        args.chromium, '--kiosk', '--no-first-run', '--no-default-browser-check',
        '--hide-crash-restore-bubble', '--noerrdialogs', f'--user-data-dir={profile_dir}',
        DISPLAY_URL,
    ]
    shutdown = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: shutdown.set())

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    with (state_dir / 'launcher.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        monitor(status_file, command, shutdown)


if __name__ == '__main__':
    main()
