"""Background engine the dashboard controls.

One worker thread owns Playwright (its sync API is single-threaded). The web app
talks to it through a command queue and reads a thread-safe snapshot.

Per-route states: stopped → starting → waiting_login → running ⇄ checking → stopped
"""
from __future__ import annotations

import os
import queue
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import location
import monitor
import notify
import store
from monitor import (Monitor, attach_context, captcha_state, cdp_url, credentials, fill_login, find_route_page,
                     go_to_login, is_login_page, launch_context, login_error, open_start, submit_login)

ROOT = Path(__file__).parent
REATTACH_S = 300              # Chrome is gone: look for it again this often
HEADLESS = os.getenv("HEADLESS") == "1"  # default visible: login happens in this browser window


class Engine:
    def __init__(self, config_path: Path | None = None):
        cfg = monitor.load_config(config_path or monitor.config_path())
        self.routes: list[dict] = [m for m in cfg["monitors"] if m.get("enabled", True)]
        self.status = {i: "stopped" for i in range(len(self.routes))}
        self.monitors: dict[int, Monitor] = {}
        self.finished: dict[int, Monitor] = {}   # read-once routes that are done: their card keeps the result
        self.logs: deque[dict] = deque(maxlen=400)
        self.lock = threading.Lock()
        self.cmds: queue.Queue = queue.Queue()
        # Routes of one country share an internet connection: their logins are kept this far apart.
        self.login_gap_s = float(cfg.get("login_gap_minutes", 0)) * 60
        self.free_at: dict[str, float] = {}      # group → when its next login may begin
        self.reserved: set[int] = set()          # routes whose next_run already is such a login time
        self.chrome_missing = False
        if os.getenv("AUTOSTART") == "1":
            self._autostart()
        threading.Thread(target=self._run, daemon=True, name="engine").start()

    def _autostart(self) -> None:
        """After a (re)start of the program: start the routes that can run with nobody there. Not the
        ones a person has to look at first (store.holds), nor those without a login in .env."""
        held = store.holds()
        for i, r in enumerate(self.routes):
            why = held.get(r["name"]) or held.get(monitor.group_of(r) or "")
            if why:
                self.log(f"[{r['name']}] not started by itself: it was stopped earlier ({why[:120]}). "
                         f"Look into it, then press Start", "warn")
            elif not monitor.auto_login_on(r) or not credentials({"credentials": r.get("credentials")}):
                self.log(f"[{r['name']}] not started by itself: no automatic login set up for it")
            else:
                self.cmds.put(("autostart", i))

    # ------------------------------------------------------------ public (web thread)
    def command(self, action: str, idx: int) -> None:
        self.cmds.put((action, idx))

    def command_all(self, action: str) -> None:
        """Start: every route with a login in .env. Stop: every route."""
        for i, r in enumerate(self.routes):
            if action == "stop" or credentials({"credentials": r.get("credentials")}):
                self.cmds.put((action, i))

    def log(self, msg: str, level: str = "info") -> None:
        with self.lock:
            self.logs.append({"ts": datetime.now().strftime("%H:%M:%S"), "msg": msg, "level": level})

    def snapshot(self) -> dict:
        now = time.time()
        out = []
        with self.lock:
            for i, r in enumerate(self.routes):
                m = self.monitors.get(i) or self.finished.get(i)  # a read-once route keeps showing its result
                last = m.last if m else None
                places = m.places if m and len(m.places) > 1 else []
                out.append({
                    "id": i, "name": r["name"], "provider": r["provider"].upper(),
                    "category": r.get("category", ""), "booking_url": r.get("booking_url", r["start_url"]),
                    "interval_min": round((m.interval if m else 0) / 60, 1),
                    "status": self.status[i],
                    "result": last.status if last else None,
                    "earliest": last.earliest if last else None,
                    "times": last.times if last else [],
                    "detail": (last.detail[:160] if last else ""),
                    "places": [{"label": p.label, "off": p.off, "result": p.last.status if p.last else None,
                                "earliest": p.last.earliest if p.last else None} for p in places],
                    "halted": m.halt_detail if m and m.halted else "",
                    "country": r.get("country"),
                    "auto_login": monitor.auto_login_on(r),
                    "active_hours": r.get("active_hours"),
                    "last_check": m.last_ts.strftime("%d-%m %H:%M:%S") if m and m.last_ts else None,
                    "next_in": max(0, int(m.next_run - now)) if m and self.status[i] == "running" else None,
                    "screenshot": m.last_shot.name if m and m.last_shot else None,
                    "last_alert": m.last_alert_ts.strftime("%d-%m %H:%M") if m and m.last_alert_ts else None,
                })
            logs = list(self.logs)[-120:]
        return {"routes": out, "logs": logs, "location": location.last_known()}

    # ------------------------------------------------------------ worker thread
    def _set(self, idx: int, status: str) -> None:
        with self.lock:
            self.status[idx] = status

    def _run(self) -> None:
        with sync_playwright() as pw:
            contexts = {}
            self.pw = pw
            while True:
                self._drain(pw, contexts)
                for idx, m in list(self.monitors.items()):
                    st = self.status[idx]
                    try:
                        if st == "waiting_login":
                            self._advance_login(idx, m)
                            # A picture of the window every 5 s makes a visible window flicker and jump while the
                            # person is doing the CAPTCHA in it (seen live 2026-12-17), so it is off unless asked for.
                            if os.getenv("LIVE_LOGIN_SHOTS") and time.time() - getattr(m, "live_ts", 0) > 5:
                                m.live_ts = time.time()
                                monitor.SHOTS.mkdir(exist_ok=True)
                                m.page.screenshot(path=str(monitor.SHOTS / f"live_{idx}.png"))
                                m.live_url = m.page.url
                        elif st == "running" and time.time() >= m.next_run:
                            if m.hold_for_quiet_hours():  # no new login outside the route's active hours
                                self.reserved.discard(idx)
                                continue
                            if self._wait_turn(idx, m) or not self._chrome_ok(contexts, m):
                                continue
                            self._set(idx, "checking")
                            m.tick()
                            m.manual = False
                            m.next_run = time.time() + m.next_delay()
                            if not m.halted and 0 < m.login_checks < m.checks_per_login:
                                self.log(f"[{m.mon['name']}] look {m.login_checks + 1} of {m.checks_per_login} on this "
                                         f"login in {(m.next_run - time.time()) / 60:.0f} min")
                            if m.mon.get("read_open_tab") and not m.halted:  # the page cannot be refreshed without a CAPTCHA
                                self.log(f"[{m.mon['name']}] read once. For a fresh read, pass the CAPTCHA and "
                                         f"submit the form again in that tab, then press Start")
                                self.finished[idx] = self.monitors.pop(idx)
                                self._set(idx, "stopped")
                                continue
                            if m.halted:  # blocked or unreadable: stop this route until a person restarts it
                                self._halted(idx, m)
                                continue
                            if monitor.auto_login_on(m.mon):  # it logs in by itself at the next check
                                self._set(idx, "running")
                            elif m.last and m.last.status == monitor.LOGIN_REQUIRED:
                                self.log(f"[{m.mon['name']}] session expired — opening the login page", "warn")
                                go_to_login(m.page, m.mon)
                                self._reset_login(m)
                                self._set(idx, "waiting_login")
                            elif self.status[idx] == "checking":
                                self._set(idx, "running")
                    except Exception as e:  # noqa: BLE001 — keep the engine alive
                        self.log(f"[{m.mon['name']}] error: {e}", "error")
                        self._set(idx, "running")
                        m.next_run = time.time() + m.interval
                time.sleep(1)

    def _wait_turn(self, idx: int, m: Monitor) -> bool:
        """True = this route's login has to wait for its turn; next_run is moved there. A further look on
        a login already made, and a check a person asked for, do not wait."""
        group = monitor.group_of(m.mon)
        if not group or not self.login_gap_s or m.further_look_due():
            return False
        now = time.time()
        if idx in self.reserved:
            self.reserved.discard(idx)
            return False
        free = self.free_at.get(group, 0.0)
        self.free_at[group] = max(now, free) + self.login_gap_s
        if m.manual or free <= now:
            return False
        m.next_run = free
        self.reserved.add(idx)
        self.log(f"[{m.mon['name']}] its login is planned for {datetime.fromtimestamp(free):%H:%M} "
                 f"(logins are {self.login_gap_s / 60:.0f} min apart)")
        return True

    def _halted(self, idx: int, m: Monitor) -> None:
        """A route stopped itself: remember it across restarts, and on a block stop its whole group."""
        store.set_hold(m.mon["name"], m.halt_detail)
        self.finished[idx] = self.monitors.pop(idx)   # the card keeps saying why
        self._set(idx, "stopped")
        group = monitor.group_of(m.mon)
        if not group or m.halt_reason not in monitor.GROUP_STOPS:
            return
        store.set_hold(group, m.halt_detail)
        self.free_at.pop(group, None)
        for i, other in list(self.monitors.items()):
            if monitor.group_of(other.mon) == group:
                self.monitors.pop(i)
                self.reserved.discard(i)
                self._set(i, "stopped")
                self.log(f"[{other.mon['name']}] stopped too: {m.mon['name']} — {m.halt_detail[:120]}", "error")

    def _chrome_ok(self, contexts: dict, m: Monitor) -> bool:
        """Attached automatic-login routes: if Chrome was restarted or the tab closed, attach again."""
        if not getattr(m, "attached", False) or not monitor.auto_login_on(m.mon):
            return True
        try:
            if not m.page.is_closed() and m.page.context.browser.is_connected():
                m.page.evaluate("1")
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            ctx = contexts.get("__attached__")
            if ctx is None or not ctx.browser.is_connected():
                contexts.pop("__attached__", None)
                ctx = contexts["__attached__"] = attach_context(self.pw)
            m.page = find_route_page(ctx, m.mon) or ctx.new_page()
        except Exception as e:  # noqa: BLE001
            contexts.pop("__attached__", None)
            m.next_run = time.time() + REATTACH_S
            self.log(f"[{m.mon['name']}] Chrome cannot be reached — looking again in {REATTACH_S // 60} min "
                     f"({str(e).splitlines()[0][:100]})", "error")
            if not self.chrome_missing:
                self.chrome_missing = True
                notify.send("⚠️ Chrome is not running", "The monitor cannot reach its Chrome window. It keeps "
                            "looking every few minutes; start Chrome again on that machine.", operator_only=True)
            return False
        self.chrome_missing = False
        m.login_ts, m.login_checks = 0.0, 0
        self.log(f"[{m.mon['name']}] attached to Chrome again")
        return True

    def _drain(self, pw, contexts: dict) -> None:
        while True:
            try:
                action, idx = self.cmds.get_nowait()
            except queue.Empty:
                return
            route = self.routes[idx]
            try:
                if action in ("start", "autostart") and self.status[idx] == "stopped":
                    if action == "start":  # a person looked at it: whatever stopped it is dealt with
                        store.clear_hold(route["name"], monitor.group_of(route) or "")
                    self._start(pw, contexts, idx, route)
                elif action == "stop" and idx in self.monitors:
                    m = self.monitors.pop(idx)
                    self.reserved.discard(idx)
                    if not getattr(m, "attached", False):  # never close the person's own tab
                        m.page.close()
                    self._set(idx, "stopped")
                    self.log(f"[{route['name']}] stopped")
                elif action == "check" and idx in self.monitors and self.status[idx] == "running":
                    self.monitors[idx].next_run, self.monitors[idx].manual = 0, True
                    self.log(f"[{route['name']}] manual check requested")
            except Exception as e:  # noqa: BLE001
                self.log(f"[{route['name']}] {action} failed: {e}", "error")
                if action == "autostart":  # Chrome may still be starting up after a reboot
                    threading.Timer(60, self.cmds.put, [("autostart", idx)]).start()
                if "__attached__" in contexts and not contexts["__attached__"].browser.is_connected():
                    contexts.pop("__attached__")
                self._set(idx, "stopped")
                self.monitors.pop(idx, None)

    def _start(self, pw, contexts: dict, idx: int, route: dict) -> None:
        self._set(idx, "starting")
        self.finished.pop(idx, None)
        if not route.get("read_open_tab"):
            self.log(f"[{route['name']}] starting — opening {route['start_url']}")
        if route.get("read_open_tab"):  # a person did the login, CAPTCHAs and form; only read their open tab
            if not cdp_url():
                self.log(f"[{route['name']}] needs BROWSER_CDP_URL in .env (the Chrome a person works in)", "warn")
                self._set(idx, "stopped")
                return
            if "__attached__" not in contexts:
                contexts["__attached__"] = attach_context(pw)
            page = monitor.find_open_tab(contexts["__attached__"], route)
            if page is None:
                self.log(f"[{route['name']}] no tab on the Appointment Details page in the attached Chrome — log in "
                         f"there, pass the CAPTCHAs, submit the form, then press Start again", "warn")
                self._set(idx, "stopped")
                return
            m = Monitor(route, page, log=lambda msg: self.log(msg, _level(msg)))
            m.attached = True
            with self.lock:
                self.monitors[idx] = m
            self.log(f"[{route['name']}] reading the open tab (nothing is typed, clicked or reloaded)", "ok")
            self._set(idx, "running")
            return
        if route.get("inpage") and cdp_url():  # attach to the person's own Chrome; open and load nothing
            if "__attached__" not in contexts:
                contexts["__attached__"] = attach_context(pw)
            page = find_route_page(contexts["__attached__"], route)
            if page is None and monitor.auto_login_on(route):  # it logs in by itself: give it a tab to do so
                page = contexts["__attached__"].new_page()
                self.log(f"[{route['name']}] no tab for this route in the attached Chrome — opened one")
            if page is None:
                self.log(f"[{route['name']}] no tab for this route in the attached Chrome — open "
                         f"{route['login_url']} there, log in, then press Start again", "warn")
                self._set(idx, "stopped")
                return
            m = Monitor(route, page, log=lambda msg: self.log(msg, _level(msg)))
            m.attached = True
            with self.lock:
                self.monitors[idx] = m
            if monitor.auto_login_on(route):
                self.log(f"[{route['name']}] attached — automatic login is on; first run starts now", "ok")
                self._set(idx, "running")
            elif is_login_page(page):
                self.log(f"[{route['name']}] the tab is on the login page — log in yourself in that window", "warn")
                self._set(idx, "waiting_login")
            else:
                self.log(f"[{route['name']}] attached to the open tab — monitoring started", "ok")
                self._set(idx, "running")
            return
        prof = route.get("profile", route["provider"])
        if prof not in contexts:
            contexts[prof] = launch_context(pw, prof, headless=HEADLESS)
        page = contexts[prof].new_page()
        m = Monitor(route, page, log=lambda msg: self.log(msg, _level(msg)))
        with self.lock:
            self.monitors[idx] = m
        if not open_start(page, route) or is_login_page(page):
            self.log(f"[{route['name']}] not logged in — opening the login page")
            go_to_login(page, route)
            if not credentials(route):
                self.log(f"[{route['name']}] no {route.get('credentials', '<PREFIX>')}_EMAIL/_PASSWORD in .env "
                         f"— type them in the browser window", "warn")
            self._set(idx, "waiting_login")
        else:
            self.log(f"[{route['name']}] session still active (saved profile) — monitoring started", "ok")
            self._set(idx, "running")

    # ------------------------------------------------------------ login (LinkPricer-style)
    @staticmethod
    def _reset_login(m: Monitor) -> None:
        m.login_filled = m.login_submitted = m.captcha_logged = False
        m.submit_ts, m.error_logged = 0.0, False

    def _advance_login(self, idx: int, m: Monitor) -> None:
        """Called every second while waiting for login: type the credentials, wait for the person
        to complete the CAPTCHA (if any), click Sign in, then wait for OTP / the dashboard."""
        page, name = m.page, m.mon["name"]
        if not is_login_page(page):
            self.log(f"[{name}] logged in — monitoring started", "ok")
            self._reset_login(m)
            m.next_run = 0
            self._set(idx, "running")
            return
        if not m.login_filled:
            if fill_login(page, m.mon):
                m.login_filled = True
                self.log(f"[{name}] email + password filled in")
            elif credentials(m.mon) and not getattr(m, "no_form_logged", False):
                m.no_form_logged = True
                self.log(f"[{name}] waiting for the login form to appear ({page.url})")
            return
        if m.login_submitted:
            if not m.error_logged and time.time() - m.submit_ts > 8:
                m.error_logged = True
                err = login_error(page)
                if err:
                    self.log(f"[{name}] portal says: {err}", "warn")
                else:
                    self.log(f"[{name}] enter the OTP in the browser window if the portal asks for it", "warn")
            return
        if captcha_state(page) == "pending":
            if not m.captcha_logged:
                m.captcha_logged = True
                press = "the CAPTCHA is open: complete it" if monitor.open_captcha(page) else "complete the CAPTCHA"
                self.log(f"[{name}] email and password are in — {press} in the browser window; "
                         f"the login is sent as soon as it is done", "warn")
            return
        submit_login(page)
        m.login_submitted, m.submit_ts = True, time.time()
        self.log(f"[{name}] signing in…")


def _level(msg: str) -> str:
    if "ALERT SENT" in msg or " available" in msg:
        return "ok"
    if "HALTED" in msg or "login_failed" in msg:
        return "error"
    if "unknown" in msg or "login_required" in msg or "not confirmed" in msg:
        return "warn"
    return "info"
