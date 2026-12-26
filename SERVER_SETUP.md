# Running VFS Pakistan on a cloud server

The same steps work on an office PC in Pakistan; skip step 1 and the Remote Desktop notes there.

**Not yet proven:** nobody has opened VFS from a Pakistan data centre with this tool. Do step 2 before paying
for more than one month. The Windows scripts were written on a Mac and have not been run on Windows yet.

## 1. Rent
Windows Server 2022 or Windows 10/11, 2 CPUs, 4-8 GB memory, 60 GB disk, **physically hosted in Pakistan**
(ask the company in writing: "Is the IP address Pakistani?"). One month only.

## 2. Test the server by hand (10 minutes)
1. Connect with Remote Desktop and install Google Chrome.
2. Open `https://ipinfo.io/json`. It must say `"country": "PK"`.
3. Open `https://visa.vfsglobal.com/pak/en/nld/login`. The login form must appear and the Cloudflare
   check must pass by itself.
4. Log in by hand with the Netherlands-Pakistan account and look at a slot.

If VFS refuses the server, stop: cancel it and use a PC in Pakistan. Do not add a proxy or VPN.

## 3. Install
1. Install Python 3.11 or newer (python.org, tick "Add to PATH") and copy the project to `C:\visa-app`.
2. PowerShell as administrator:
   ```powershell
   cd C:\visa-app
   powershell -ExecutionPolicy Bypass -File windows\setup.ps1
   ```
3. Fill in `.env`:
   ```
   VISA_CONFIG=config.pakistan.yaml
   VFS_PAK_NLD_EMAIL=...        and VFS_PAK_NLD_PASSWORD=...     (the other portals later)
   OTP_IMAP_HOST=...  OTP_IMAP_USER=...  OTP_IMAP_PASSWORD=...    the ONE mailbox that gets all VFS codes
   TELEGRAM_BOT_TOKEN=...  TELEGRAM_CHAT_IDS=...  TELEGRAM_OPERATOR_CHAT_IDS=...
   ```
   Leave `PROXY_SERVER` empty and `HOST` unset.
4. Check: `.venv\Scripts\python otp_mail.py --check` and `.venv\Scripts\python monitor.py --test-alert`.

## 4. First portal
1. `Start-ScheduledTask VisaMonitor` opens Chrome and the dashboard at `http://127.0.0.1:8000`. Every route
   with a login in `.env` starts by itself.
2. The Netherlands card should show a result for each city.

## 5. Each further portal
1. Register the account on that portal, open its activation mail, add its login to `.env`.
2. `.venv\Scripts\python list_options.py "austria"` lists the real centres and visa types.
3. Correct that portal's line in `config.pakistan.yaml` (one line can override the defaults):
   ```yaml
   - {name: "VFS – Pakistan → Austria", portal: pak/en/aut, credentials: VFS_PAK_AUT,
      inpage: {centres: ["Islamabad"], category: "Short Stay", subcategory: "Tourist"}}
   ```
4. Restart the program and press **Start** on the card. Add three portals, wait a few days, then the rest.

## 6. Keep it running with nobody there
- **Windows sign-in:** the monitor needs a signed-in desktop. Turn on automatic sign-in with Microsoft's
  Autologon tool. Anyone who gets the server's console then has the desktop, so use this server for nothing else.
- **Leaving Remote Desktop:** run `windows\disconnect.ps1` as administrator instead of closing the window.
  Closing it locks the desktop and Chrome may stop drawing pages.
- **Seeing the dashboard from elsewhere:** install Tailscale on the server and on your laptop, then on the
  server run `tailscale serve --bg 8000`. **Never use `--host 0.0.0.0` on a cloud server:** the dashboard has
  no password.

## What it does by itself
| Situation | What happens |
|---|---|
| Machine is not seen in Pakistan | Nothing is opened, all Pakistan routes stop, the operator is alerted |
| VFS blocks one route | All Pakistan routes stop, also after a restart, until a person presses Start |
| VFS rejects one login | That route stops, also after a restart, until a person presses Start |
| A city or visa type is not in the list | The log shows the real options; after 3 tries that city is left out |
| Chrome or the program crashes | Both are started again within about a minute |

All nine portals at the configured pace make about 54 logins a day (6 each, 07:00-23:00).
