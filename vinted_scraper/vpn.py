"""Asks the Mullvad app for another relay when a site refuses the current one.

Vinted refuses some Mullvad exits completely: on 2026-11-10 one relay got nothing for nine hours
while the next one worked at once. `client.mullvad_changes_per_hour` turns this on.
"""

from __future__ import annotations

import logging
import re
import subprocess
import time
from collections import deque

log = logging.getLogger(__name__)

# Goes up with every relay change. Connections opened before it are dead and cookies were handed out
# to the old address, so the clients drop sessions from an older generation.
generation = 0
_changes: deque[float] = deque()
_RELAY = re.compile(r"\b[a-z]{2}-[a-z]{3}-[a-z0-9-]*\d\b")  # de-fra-wg-203


def _mullvad(*args: str, timeout: float = 60.0) -> str | None:
    try:
        done = subprocess.run(["mullvad", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("mullvad %s failed: %s", " ".join(args), exc)
        return None
    if done.returncode:
        log.warning("mullvad %s failed: %s", " ".join(args), (done.stderr or done.stdout).strip()[:200])
        return None
    return done.stdout


def relay() -> str | None:
    """The connected relay ("de-fra-wg-203", "" when the status doesn't name it). None when Mullvad
    is disconnected, still connecting or not installed."""
    status = _mullvad("status", timeout=10)
    if status is None or not status.lstrip().startswith("Connected"):
        return None
    found = _RELAY.search(status)
    return found.group(0) if found else ""


def change_relay(reason: str, per_hour: int) -> bool:
    """True when Mullvad now runs through another relay.

    Does nothing while Mullvad isn't connected (a VPN the user switched off stays off) and after
    `per_hour` changes within an hour: each one cuts every connection of the machine for a moment,
    and a block that survives several relays isn't about the relay.
    """
    global generation
    now = time.monotonic()
    while _changes and now - _changes[0] > 3600:
        _changes.popleft()
    if len(_changes) >= per_hour:
        log.info("not changing the Mullvad relay: %d changes in the last hour already", len(_changes))
        return False
    before = relay()
    if before is None:
        log.warning("can't change the relay: Mullvad isn't connected (or the mullvad command is missing)")
        return False
    _changes.append(now)
    after = before
    for _ in range(2):  # the random pick can land on the same relay again
        reconnected = _mullvad("reconnect", "--wait")
        generation += 1
        after = relay() if reconnected is not None else None
        if after is None:
            log.warning("Mullvad didn't come back connected after the relay change")
            return False
        if not after or after != before:
            log.warning("Mullvad relay changed from %s to %s (%s)", before or "?", after or "?", reason)
            return True
    log.warning("Mullvad stays on %s: is a single relay selected in the app? (%s)", after, reason)
    return False
