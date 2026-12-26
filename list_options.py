"""List what a VFS booking form offers: every centre, and for one centre its categories and sub-categories.

Run once per portal, with the login in .env, to fill in `inpage` in the config with the real names:
  python list_options.py "austria"
  python list_options.py "austria" --centre Karachi

Attaches to the Chrome started for the monitor and signs in once if the tab is not signed in. It only
opens the dropdowns and picks entries to see the next list; it never presses Continue. Stop the route
in the dashboard first. The list is also saved in debug/options_<portal>.txt.
"""
from __future__ import annotations

import argparse
import sys

from playwright.sync_api import Page, sync_playwright

import autologin
import location
import monitor

# (code, text) of every entry in the open dropdown
OPTIONS_JS = "() => [...document.querySelectorAll('mat-option')].map(o => [o.id, o.innerText.trim()])"


def options(page: Page, select_sel: str) -> list[list[str]]:
    monitor._open_panel(page, select_sel)
    found = page.evaluate(OPTIONS_JS)
    monitor._close_panel(page)
    return found


def survey(page: Page, centre: str | None, say=print) -> None:
    """Expects a signed-in tab."""
    if "application-detail" not in page.url:
        monitor.clear_extension_panels(page)
        page.get_by_role("button", name="Start New Booking").locator("visible=true").first.click(timeout=20_000)
        page.wait_for_url("**/*application-detail*", timeout=30_000)
        monitor._settle(page)
    centres = options(page, monitor.CENTRE_SEL)
    say("Centres:")
    for code, text in centres:
        say(f"  {text}   (code {code})")
    monitor._pick(page, monitor.CENTRE_SEL, centre or centres[0][0])
    say(f"Categories of {centre or centres[0][1]}:")
    for code, text in options(page, monitor.CATEGORY_SEL):
        why = monitor.block_reason(page)
        if why:
            say(f"stopped, the portal says: {why}")
            return
        say(f"  {text}   (code {code})")
        monitor._pick(page, monitor.CATEGORY_SEL, code)
        for sub_code, sub_text in options(page, monitor.SUBCAT_SEL):
            say(f"      sub-category: {sub_text}   (code {sub_code})")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("route", help="words that pick one route of the config, e.g. austria")
    ap.add_argument("--centre", help="list the categories of this centre (default: the first one)")
    args = ap.parse_args()
    words = args.route.lower().split()
    routes = [m for m in monitor.load_config(monitor.config_path())["monitors"]
              if m.get("inpage") and all(w in m["name"].lower() for w in words)]
    if len(routes) != 1:
        raise SystemExit(f"{args.route!r} matches {len(routes)} VFS routes in {monitor.config_path().name}")
    mon = routes[0]
    want, seen = mon.get("country"), location.country()
    if want and seen != want:
        raise SystemExit(f"This machine is seen in {seen or 'an unknown country'}; the route needs {want}. Nothing was opened.")
    lines: list[str] = []

    def say(msg: str) -> None:
        lines.append(msg)
        print(msg, flush=True)

    with sync_playwright() as pw:
        try:
            ctx = monitor.attach_context(pw)
        except RuntimeError as e:
            raise SystemExit(str(e))
        page = monitor.find_route_page(ctx, mon) or ctx.new_page()
        page.bring_to_front()
        if monitor.is_login_page(page):
            ok, how = autologin.full_login(page, mon)
            if not ok:
                raise SystemExit(f"Login failed: {how}")
        say(mon["name"])
        survey(page, args.centre, say)
    monitor.DEBUG.mkdir(exist_ok=True)
    out = monitor.DEBUG / f"options_{mon['login_url'].split('/')[-2]}.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nSaved in {out}")


if __name__ == "__main__":
    main()
