"""The whole VFS flow against a local stand-in: login with a code, several centres per login, spacing,
country-wide stop, holds, wrong location. Needs Playwright's Chromium. Run: python tests/test_vfs_multi.py"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(CONFIRM_DELAY_S="1", BROWSER_CDP_URL="http://127.0.0.1:9377", AUTOSTART="",
                  T_EMAIL="a@example.test", T_PASSWORD="pw")

import logging  # noqa: E402

import requests  # noqa: E402
from flask import Flask, jsonify, request  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

import autologin  # noqa: E402
import engine as engine_mod  # noqa: E402
import list_options  # noqa: E402
import location  # noqa: E402
import monitor  # noqa: E402
import notify  # noqa: E402
import otp_mail  # noqa: E402
import store  # noqa: E402

PORT = 8377
SLOTS = {"ISB": None, "KHI": "20-01-2027", "LHE": "15-01-2027"}
SILENT, LOADS, LOGINS, SENT = set(), [], [], []
DENY = set()

# One page like the live one: the login lives in the tab, a reload is a logout, every centre fires its own check.
PAGE = r"""<!doctype html><meta charset=utf-8><body><div id=app></div><script>
const C=[["ISB","Netherlands Islamabad"],["KHI","Netherlands Karachi"],["LHE","Netherlands Lahore"]];
const LISTS={centre:C,cat:[["SCH","Schengen Visa"],["CAR","Caribbean Visa"]],sub:[["TOU","Tourism"],["FAM","Family Visit"]]};
const ATTR={centre:'formcontrolname=centerCode',cat:'',sub:'formcontrolname=visaCategoryCode'};
let sel={}, code=false; const app=document.getElementById('app'), base=location.pathname.replace(/login$/,'');
window.turnstile={};
function login(){app.innerHTML=(code?'<p>Enter the One Time Password sent to you</p><input type=password name=otp>'
 :'<input type=text name=email><input type=password name=pw>')+'<input type=hidden name=cf-turnstile-response value=tok><button>Sign In</button>';
 app.querySelector('button').onclick=async()=>{const v=[...app.querySelectorAll('input')].map(i=>i.value);
  if(!code){await fetch(base+'signin',{method:'POST'});code=true;login();}
  else if(v[0]==='123456'){history.pushState({},'',base+'dashboard');app.innerHTML='<button>Start New Booking</button>';app.querySelector('button').onclick=form;}};}
function form(){history.pushState({},'',base+'application-detail');
 app.innerHTML=Object.keys(LISTS).map(k=>`<mat-select ${ATTR[k]} data-k=${k} style="display:block;padding:6px">choose</mat-select>`).join('')+'<div id=res></div><div id=panel></div>';
 app.querySelectorAll('mat-select').forEach(m=>m.onclick=()=>open(m));}
function open(m){const k=m.dataset.k,p=document.getElementById('panel');
 p.innerHTML=LISTS[k].map(([i,t])=>`<mat-option id="${i}" style="display:block" aria-selected="${sel[k]===i}">${t}</mat-option>`).join('');
 p.querySelectorAll('mat-option').forEach(o=>o.onclick=()=>{p.innerHTML='';if(sel[k]===o.id)return;sel[k]=o.id;m.textContent=o.innerText;check();});}
document.addEventListener('keydown',e=>{if(e.key==='Escape')document.getElementById('panel').innerHTML='';});
async function check(){if(!(sel.centre&&sel.cat&&sel.sub))return;
 if((await (await fetch(base+'silent/'+sel.centre)).json()).silent)return;
 const r=await (await fetch(base+'appointment/CheckIsSlotAvailable?c='+sel.centre,{method:'POST'})).json();
 await new Promise(f=>setTimeout(f,300));
 document.getElementById('res').innerHTML='<div class="alert form-info">'+(r.d?'Earliest available slot for 1 Applicants is : '+r.d:'No appointment slots are currently available')+'</div>';}
login();</script>"""

app = Flask("fake_vfs")
logging.getLogger("werkzeug").setLevel(logging.ERROR)


@app.get("/pak/en/<c>/login")
def login(c):
    LOADS.append(c)
    return ("Access denied", 403) if c in DENY else PAGE


@app.post("/pak/en/<c>/signin")
def signin(c):
    LOGINS.append((c, time.time()))
    return "ok"


@app.get("/pak/en/<c>/silent/<centre>")
def silent(c, centre):
    return jsonify(silent=centre in SILENT)


@app.post("/pak/en/<c>/appointment/CheckIsSlotAvailable")
def slot(c):
    return jsonify(d=SLOTS[request.args["c"]])


CONFIG = """
login_gap_minutes: {gap}
defaults:
  provider: vfs
  country: PK
  auto_login: true
  credentials: T
  interval_minutes: 180
  inpage: {{centres: [Islamabad, Karachi, Lahore], category: Schengen Visa, subcategory: Tourism}}
monitors:
""" + "".join(f"  - {{{{name: R-{c}, login_url: 'http://127.0.0.1:{PORT}/pak/en/{c}/login', "
              f"start_url: 'http://127.0.0.1:{PORT}/pak/en/{c}/dashboard'}}}}\n" for c in ("nld", "aut", "bel"))


def config(gap=0.0):
    p = Path(tempfile.mkdtemp()) / "c.yaml"
    p.write_text(CONFIG.format(gap=gap), encoding="utf-8")
    return p


def wait(cond, s=90):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return
        time.sleep(0.3)
    raise AssertionError("timed out waiting")


def new_engine(**kw):
    e = engine_mod.Engine(config(**kw))
    old = e.log
    e.log = lambda m, level="info": (print("     ", m[:170]), old(m, level))
    return e


def route(e, i):
    return e.snapshot()["routes"][i]


def done(e, i):
    r = route(e, i)
    return r["result"] and r["status"] == "running"


def stop(e):
    e.command_all("stop")
    wait(lambda: all(r["status"] == "stopped" for r in e.snapshot()["routes"]))


def reset():
    tabs = [t["id"] for t in requests.get("http://127.0.0.1:9377/json/list").json() if "/pak/" in t["url"]]
    for t in tabs:
        requests.get(f"http://127.0.0.1:9377/json/close/{t}")
    SILENT.clear(), DENY.clear(), LOADS.clear(), LOGINS.clear(), SENT.clear()
    store.clear_hold(*store.holds())
    location.country = lambda: "PK"


def test_every_city_is_read_and_alerted_on_one_login():
    reset()
    e = new_engine()
    e.command("start", 0)
    wait(lambda: done(e, 0))
    r = route(e, 0)
    assert [(p["label"], p["earliest"]) for p in r["places"]] == [
        ("Islamabad", None), ("Karachi", "20-01-2027"), ("Lahore", "15-01-2027")], r["places"]
    assert r["earliest"] == "15-01-2027" and len(LOGINS) == 1
    assert [s for s, _ in SENT] == ["✅ Slot available: R-nld – Karachi", "✅ Slot available: R-nld – Lahore"], SENT
    stop(e)


def test_old_city_answer_is_never_taken_for_the_next_city():
    reset()
    SILENT.add("LHE")
    e = new_engine()
    e.command("start", 0)
    wait(lambda: done(e, 0))
    p = route(e, 0)["places"]
    assert p[1]["earliest"] == "20-01-2027" and p[2]["result"] == "unknown" and p[2]["earliest"] is None, p
    stop(e)


def test_logins_are_spaced_and_a_block_stops_the_country():
    reset()
    DENY.add("aut")
    e = new_engine(gap=0.5)
    e.command_all("start")
    wait(lambda: route(e, 1)["halted"], 120)
    wait(lambda: all(route(e, i)["status"] == "stopped" for i in range(3)))
    assert LOADS.index("aut") > LOADS.index("nld") and "bel" not in LOADS, LOADS
    assert "vfs:PK" in store.holds() and sum("blocked" in s.lower() or "stopped" in s.lower() for s, _ in SENT) == 1, SENT
    LOADS.clear()
    os.environ["AUTOSTART"] = "1"   # a reboot must not go back by itself
    try:
        e2 = new_engine()
        time.sleep(4)
        assert not LOADS and all(route(e2, i)["status"] == "stopped" for i in range(3))
    finally:
        os.environ["AUTOSTART"] = ""


def test_wrong_location_opens_nothing():
    reset()
    location.country = lambda: "ID"
    e = new_engine()
    e.command("start", 0)
    wait(lambda: route(e, 0)["halted"])
    assert "seen in ID" in route(e, 0)["halted"] and not LOADS and not LOGINS


def test_unknown_city_lists_the_real_options_and_the_rest_goes_on():
    reset()
    e = new_engine()
    e.routes[0]["inpage"] = {**e.routes[0]["inpage"], "centres": ["Multan", "Karachi"]}
    e.command("start", 0)
    wait(lambda: done(e, 0))
    p = route(e, 0)["places"]
    assert p[0]["result"] == "unknown" and p[1]["earliest"] == "20-01-2027" and len(LOGINS) == 1, p
    assert any("Netherlands Islamabad" in line["msg"] for line in e.snapshot()["logs"])
    stop(e)


def test_list_options():
    reset()
    lines = []
    mon = monitor.load_config(config())["monitors"][0]
    with sync_playwright() as pw:
        page = monitor.attach_context(pw).new_page()
        assert autologin.full_login(page, mon, say=lambda m: None)[0]
        list_options.survey(page, None, lines.append)
        page.close()
    text = "\n".join(lines)
    assert "Netherlands Karachi   (code KHI)" in text and text.count("sub-category: Tourism") == 2, text


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp())
    store.DB, monitor.SHOTS = tmp / "h.db", tmp / "shots"
    notify.send = lambda subject, body, *a, **k: SENT.append((subject, body)) or 1
    otp_mail.settings = lambda prefix=None: {"user": "x"}
    otp_mail.fetch_code = lambda after, prefix=None, say=None, **k: "123456"
    threading.Thread(target=lambda: app.run(port=PORT, threaded=True), daemon=True).start()
    with sync_playwright() as pw0:
        exe = pw0.chromium.executable_path
    import subprocess
    chrome = subprocess.Popen([exe, "--headless=new", "--remote-debugging-port=9377", "--no-first-run",
                               f"--user-data-dir={tmp / 'chrome'}", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failed = 0
    try:
        time.sleep(4)
        only = sys.argv[1:]
        for name, fn in list(globals().items()):
            if name.startswith("test_") and (not only or name in only):
                print("run", name, flush=True)
                try:
                    fn()
                    print("ok ", name, flush=True)
                except Exception as ex:  # noqa: BLE001
                    failed += 1
                    print("FAIL", name, type(ex).__name__, str(ex)[:600], flush=True)
    finally:
        chrome.terminate()
    os._exit(1 if failed else 0)
