"""Which country does this machine's internet connection come out in?

The portals only answer from their own country, so a route with `country: PK` in its config does not
log in unless the connection is seen in Pakistan. The answer comes from Cloudflare's public trace page
(ipinfo.io when that fails); only the connection itself is looked at, nothing is sent.

Try a server before you rely on it:   python location.py
"""
from __future__ import annotations

import time

import requests

KEEP_S = 300                                   # an answer is reused this long
_last: tuple[float, str] = (0.0, "")


def _cloudflare() -> str:
    r = requests.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=10)
    r.raise_for_status()
    return dict(line.split("=", 1) for line in r.text.splitlines() if "=" in line).get("loc", "")


def _ipinfo() -> str:
    r = requests.get("https://ipinfo.io/country", timeout=10)
    r.raise_for_status()
    return r.text.strip()


def country() -> str | None:
    """Two-letter country code such as "PK" or "AE", or None when it cannot be found out."""
    global _last
    if _last[1] and time.time() - _last[0] < KEEP_S:
        return _last[1]
    for ask in (_cloudflare, _ipinfo):
        try:
            code = ask().upper()
        except (requests.RequestException, ValueError):
            continue
        if len(code) == 2 and code.isalpha() and code not in ("XX", "T1"):  # XX = unknown, T1 = Tor
            _last = (time.time(), code)
            return code
    return None


def last_known() -> str | None:
    return _last[1] or None


if __name__ == "__main__":
    print(f"Country this connection is seen in: {country() or 'could not be found out'}")
    try:
        d = requests.get("https://ipinfo.io/json", timeout=10).json()
        print(f"City: {d.get('city', '?')}   Network owner: {d.get('org', '?')}")
        print("A hosting company as network owner means a data-centre address: open the portal by hand on this "
              "machine before relying on it.")
    except (requests.RequestException, ValueError):
        pass
