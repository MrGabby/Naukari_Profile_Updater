# Naukri Profile Auto-Updater 🚀

Automatically uploads your resume to **Naukri.com** at a configurable interval. Each run uploads first in Playwright Chromium and then in Brave, which is opened normally and controlled through macOS AppleScript.

---

## Files

| File | Purpose |
|---|---|
| `naukri_updater.py` | Main automation script |
| `config.properties` | All configurable settings (paths, interval, URL) |
| `requirements.txt` | Python dependencies |

---

## Setup

### 1. Create a virtual environment (already done)

```bash
python3 -m venv venv
source venv/bin/activate
pip install playwright
playwright install chromium
```

### 2. Edit `config.properties`

```properties
resume_path=/Users/aman/Downloads/Aman_Resume.pdf
interval_minutes=60
profile_url=https://www.naukri.com/mnjuser/profile?id=
browser_user_data_dir=/Users/aman/Library/Application Support/Google/Chrome
brave_executable_path=/Applications/Brave Browser.app/Contents/MacOS/Brave Browser
```

> ⚠️ **Important**: Brave is opened normally by macOS, so it uses your regular Brave profile and saved login session. Enable **View → Developer → Allow JavaScript from Apple Events** in Brave and grant the app running this script permission to control Brave under **System Settings → Privacy & Security → Automation**. This mode transfers the resume into Naukri's `#attachCV` input through the page, so it does not use the native file picker. Brave stays visible and the Mac must remain awake.

---

## Usage

### Run continuously (uploads every N minutes)

```bash
source venv/bin/activate
python3 naukri_updater.py
```

### Run once and exit

```bash
source venv/bin/activate
python3 naukri_updater.py --once
```

### Use a custom config file

```bash
python3 naukri_updater.py --config /path/to/my_config.properties
```

---

## How It Works

1. Reads settings from `config.properties`
2. Launches Playwright Chromium with `browser_user_data_dir`
3. Navigates to your Naukri profile page and uploads the resume
4. Opens Brave normally via macOS Launch Services, then navigates to your Naukri profile page
5. Uses Brave's AppleScript interface to attach the resume to Naukri's `#attachCV` input, then clicks **Update resume**
6. Saves Chromium screenshots and logs Brave's upload status
7. Waits for the configured interval, then repeats

---

## Troubleshooting

- **"Browser user-data directory not found"** → Update `browser_user_data_dir` in config
- **"Brave executable not found"** → Update `brave_executable_path` to your Brave application executable
- **Brave AppleScript reports JavaScript is disabled** → Enable **View → Developer → Allow JavaScript from Apple Events** in Brave
- **Brave upload cannot control the browser** → Grant Automation permission to the app running the script
- **Brave opens without your Naukri session** → Open Brave normally and confirm that the same profile is signed in to Naukri
- **Upload button not found** → Check `debug_screenshot.png` for what the page looks like
- **Session expired** → Open the relevant browser manually, log into Naukri, close it, then re-run
- **"Target page, context, or browser has been closed"** → Make sure Chromium/Chrome is fully closed before running
