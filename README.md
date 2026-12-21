# BiDirectional Remote

Relaydesk is a local web dashboard for controlling a Windows desktop from a paired browser and controlling an Android device from Windows with ADB. It uses FastAPI, WebSockets, SQLite, and a responsive HTML/CSS/JavaScript interface.

## What works

- Windows mouse movement, left/right/double click, scrolling, keyboard input, shortcuts, media keys, screenshots, system information, lock, sleep, shutdown, restart, and Wake-on-LAN packets.
- Android device discovery, taps, swipes, safe text input, Back/Home/Recent Apps, allowlisted app launches, file push/pull, battery/device details, and launching scrcpy.
- Password login, one-use device pairing codes, expiring HTTP-only sessions, CSRF checks, WebSocket origin checks and command acknowledgements, basic rate limits, access-revocation controls, and SQLite audit events.
- PC file browsing and transfer, limited to folders configured in `FILE_ROOTS`.

Android screen mirroring starts scrcpy as a native Windows window. The dashboard does not claim to stream or control Android through a regular mobile browser. Android taps and swipes go through ADB. A companion Android app is not included.

## Requirements

- Windows 10 or 11 and Python 3.12 or later.
- An interactive Windows desktop session for mouse, keyboard, screenshots, and scrcpy. The server can run as a console process in that signed-in session; a Windows service in Session 0 cannot control the user desktop.
- Android Platform Tools (ADB) for Android control. Install scrcpy separately if you want its native mirror window.
- Android USB debugging authorization, or Android Wireless debugging / ADB over Wi-Fi.

## Install and run

1. Extract or open this folder on the Windows PC.
2. Run `setup.bat`. It creates `venv`, installs Python dependencies, and asks for an administrator password. The script generates `SECRET_KEY` and writes a private `.env` file. It accepts a password from 12 to 128 characters using letters, numbers, `_ ! @ # % + = -`.
3. Optionally edit `.env` to configure file roots and the paths to ADB/scrcpy.
4. Run `run.bat`. The server listens on port 8000.
5. On the PC, open `http://127.0.0.1:8000`. To connect from a phone on the same Wi-Fi, open `http://PC_LOCAL_IP:8000` and sign in with the administrator password or a one-use pairing code.

Find the PC’s local IP address in PowerShell with:

```powershell
ipconfig
```

Use the IPv4 address listed under the Wi-Fi adapter. Windows Firewall may ask whether Python can accept connections on the private network; allow it only on a trusted private network.

Manual setup is also supported:

```powershell
python -m venv venv
venv\Scripts\activate
python -m pip install -r requirements.txt
python -m backend.bootstrap
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

## Pair another browser

1. Sign in on the first browser.
2. Open **Devices → Pair a device**. The generated six-digit code is valid for five minutes and can be used once.
3. On the other browser, open `/login`, choose **Pair with code**, and enter the code.
4. Review registered devices under **Devices**. Revoke any device that should lose access.

## Connect Android with ADB

### USB

1. Install Android Platform Tools and make sure `adb` is on PATH (or set `ADB_PATH` in `.env`).
2. On Android, enable Developer options and USB debugging.
3. Connect the phone by USB and accept the “Allow USB debugging?” prompt on the phone.
4. Open **Phone remote** and use **Refresh ADB**. The phone should show as an authorized device.

### Wireless ADB

Android versions and vendor menus differ. On Android 11 or later, use Developer options → Wireless debugging and pair the displayed address/port with the pairing code using `adb pair IP:PORT`; then use `adb connect IP:PORT`. For older Android releases, connect over USB first, run `adb tcpip 5555`, and then `adb connect PHONE_IP:5555`. Keep wireless ADB on a trusted network and turn it off when it is not needed.

App launch is restricted to package names in `ALLOWED_ANDROID_PACKAGES`. The default list contains Android Settings and Chrome. Add only packages you intend to open. Text sent by the Android input endpoint is deliberately restricted to a safe character set.

### scrcpy

Install scrcpy separately and ensure it is on PATH (or set `SCRCPY_PATH`). With an authorized ADB device selected, **Launch scrcpy mirror** opens the native mirror/control window on the PC. scrcpy control works through its own window; the Relaydesk browser provides separate ADB touch and swipe controls.

## File access

`FILE_ROOTS` is a semicolon-separated list of existing absolute folders. The setup defaults to the current user’s Downloads, Documents, and Desktop folders when the setting is blank. The service resolves paths and rejects traversal and symlinks that point outside those roots. Uploads are limited by `MAX_UPLOAD_MB` (default 50 MB) and never overwrite an existing file. Android transfers use the phone’s `/sdcard/Download` folder.

Example:

```env
FILE_ROOTS=%USERPROFILE%\Downloads;%USERPROFILE%\Documents
MAX_UPLOAD_MB=50
```

## Wake-on-LAN setup

Wake-on-LAN depends on the target PC and its network adapter. In BIOS/UEFI enable a setting named Wake on LAN, Wake by PCI-E, or similar. In Windows Device Manager, open the Ethernet adapter’s **Power Management** tab and enable wake permission; under **Advanced**, enable **Wake on Magic Packet**. Ethernet is more widely supported than Wi-Fi. Enter the target adapter MAC address in Relaydesk. If broadcast to `255.255.255.255` is blocked, enter the local subnet broadcast address (for example `192.168.1.255`). Routers generally do not forward Wake-on-LAN packets from the internet. Relaydesk can wake another machine while its server PC is awake; it cannot wake its own sleeping host because the sender is asleep too. Use a router or a separate always-on device for that case.

## Security and network access

The app binds to all network interfaces so a phone can reach it on the LAN. It uses password or one-time-code authentication, session cookies, CSRF validation for state-changing HTTP requests, strict same-origin WebSocket checks, bounded input models, a fixed ADB command set, and authorized file roots. It does not accept shell commands from the browser.

LAN access uses HTTP by default, so use a trusted Wi-Fi network. For remote internet access, put both devices on an authenticated VPN such as WireGuard or Tailscale and connect to the PC over the VPN. Do not forward port 8000 directly to the public internet. If you terminate HTTPS at a trusted reverse proxy, set `COOKIE_SECURE=true` in `.env` and ensure the proxy is configured for encrypted access and same-origin routing.

## Deploy to Firebase Hosting

Firebase Hosting serves the dashboard, while a small Cloud Run relay carries authenticated API requests between the website and the Windows PC. A Windows agent keeps an outbound WebSocket open, so you do not need to expose port 8000 on your router. The PC must stay awake, signed in to Windows, and connected to the internet. Android control still requires the phone to be paired with that PC over USB or ADB over Wi-Fi.

1. Install and sign in to the Firebase CLI and Google Cloud CLI (`firebase login` and `gcloud auth login`).
2. Make sure the Firebase project has a Cloud Billing account attached. Cloud Run needs billing enabled even when usage may fit its no-cost quota. [Firebase Cloud Run setup](https://firebase.google.com/docs/hosting/cloud-run)
3. In PowerShell at the repository root, deploy using your Firebase project ID:

   ```powershell
   .\deploy-firebase.ps1 -ProjectId your-firebase-project-id
   ```

4. Start `run.bat` on the Windows PC and leave it running. In a second window, start `run-remote-agent.bat`.
5. Open `https://your-firebase-project-id.web.app` and sign in with the administrator password from the PC's `.env` file.

The script deploys a single Cloud Run relay instance because its WebSocket connections, browser sessions, and short-lived pairing codes are held in memory. If Cloud Run restarts the relay, browsers must sign in again and pending pairing codes expire. Cloud Run disconnects WebSockets at the configured 60-minute request timeout, and the browser and Windows agent reconnect automatically. An open WebSocket keeps Cloud Run active and can incur charges; see [Cloud Run WebSocket behavior and billing](https://docs.cloud.google.com/run/docs/triggering/websockets). The Firebase Hosting rewrite handles HTTP API calls; the browser connects to the Cloud Run `wss://` endpoint for live desktop commands. Remote file transfers are limited to 18 MB.

Keep `.env` private. It contains the login password and session-signing secret. The SQLite database is stored in `state/remote_control.sqlite3` and includes paired devices and audit events. Use **Sign out** and revoke lost devices. Do not run this server under an account that should not control the desktop.

## Project map

```text
backend/        FastAPI app, settings, auth/database, routers, services
frontend/       Responsive dashboard, login, CSS, and JavaScript modules
android/        ADB setup notes
setup.bat       Create venv, install dependencies, bootstrap .env
run.bat         Start the LAN server on port 8000
run-remote-agent.bat  Connect the Windows server to the deployed cloud relay
deploy-firebase.ps1   Deploy the Cloud Run relay and Firebase Hosting site
```

The interactive API reference is available at `/api/docs` after sign-in is not required for documentation, but API calls still require authentication.

## Troubleshooting

- **Server exits with missing password or secret:** rerun `setup.bat`, or set `ADMIN_PASSWORD` and a random `SECRET_KEY` of at least 32 characters in `.env`.
- **Phone cannot open the page:** confirm both devices are on the same network, use the PC’s Wi-Fi IPv4 address, and allow Python on Windows private-network firewall rules.
- **ADB missing:** install Platform Tools, add `adb.exe` to PATH, set `ADB_PATH` to its full path, then restart Relaydesk.
- **Device is unauthorized:** unlock Android and accept the USB debugging prompt; revoke and re-authorize the debugging computer from Android Developer options if needed.
- **PC control reports unavailable:** run Relaydesk from the signed-in interactive desktop, not as a service or remote session without an active desktop.
- **scrcpy not found:** install scrcpy separately and set `SCRCPY_PATH` to its executable.
- **Power request rejected:** Windows policy or user permissions may block the operation. Shutdown and restart use a 30-second delay; use the cancel button to abort a pending request.

## Verification

Run the project checks from the repository root:

```powershell
python -m compileall -q backend
python -m unittest discover -s tests -v
```

`tests/` contains API and service checks. Hardware-dependent mouse, keyboard, screenshot, power, ADB, and scrcpy behavior must be verified on the actual Windows desktop and authorized Android device.
