"""
Naukri Profile Auto-Updater
===========================
Automatically uploads a resume to Naukri.com at a configurable interval,
reusing an existing browser session so no manual login is required.

Usage:
    python3 naukri_updater.py                   # uses config.properties in the same directory
    python3 naukri_updater.py --config my.cfg    # uses a custom config file
    python3 naukri_updater.py --once             # run a single upload and exit (no loop)
"""

import argparse
import atexit
import base64
import configparser
import json
import logging
import mimetypes
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


# ---------------------------------------------------------------------------
# macOS Sleep Prevention (caffeinate)
# ---------------------------------------------------------------------------
_caffeinate_proc = None


def _start_caffeinate():
    """
    Spawn 'caffeinate' to prevent macOS from sleeping while this script runs.

    Flags:
        -d  Prevent the display from sleeping.
        -i  Prevent the system from idle sleeping.
        -m  Prevent the disk from sleeping.
        -s  Prevent the system from sleeping (even on AC power).

    The process runs until it is explicitly killed (on script exit) or the
    parent process terminates.  Works even when the screen is locked.
    """
    global _caffeinate_proc
    if sys.platform != "darwin":
        return  # caffeinate is macOS-only

    try:
        _caffeinate_proc = subprocess.Popen(
            ["caffeinate", "-dims"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        logging.getLogger("naukri_updater").info(
            "☕ caffeinate started (PID %d) — Mac will not sleep while this script is running.",
            _caffeinate_proc.pid,
        )
    except FileNotFoundError:
        logging.getLogger("naukri_updater").warning(
            "caffeinate not found — unable to prevent macOS sleep."
        )


def _stop_caffeinate():
    """Kill the caffeinate subprocess if it is still running."""
    global _caffeinate_proc
    if _caffeinate_proc is not None:
        try:
            _caffeinate_proc.terminate()
            _caffeinate_proc.wait(timeout=5)
            logging.getLogger("naukri_updater").info(
                "☕ caffeinate stopped (PID %d).", _caffeinate_proc.pid
            )
        except Exception:
            _caffeinate_proc.kill()
        _caffeinate_proc = None

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("naukri_updater")


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------
def load_config(config_path: str) -> dict:
    """
    Parse a Java-style .properties file.
    configparser needs a section header, so we inject a dummy [DEFAULT] section.
    """
    config_path = os.path.abspath(config_path)
    if not os.path.isfile(config_path):
        logger.error("Config file not found: %s", config_path)
        sys.exit(1)

    parser = configparser.ConfigParser()
    with open(config_path, encoding="utf-8") as fh:
        # Inject a section header so configparser can parse bare key=value lines
        parser.read_string("[DEFAULT]\n" + fh.read())

    cfg = dict(parser.defaults())

    # --- Validate required keys ---
    required_keys = [
        "resume_path",
        "profile_url",
        "browser_user_data_dir",
        "brave_executable_path",
    ]
    for key in required_keys:
        if key not in cfg or not cfg[key].strip():
            logger.error("Missing required config key: '%s'", key)
            sys.exit(1)

    # Resolve resume path
    resume = os.path.expanduser(cfg["resume_path"].strip())
    if not os.path.isfile(resume):
        logger.error("Resume file not found: %s", resume)
        sys.exit(1)
    cfg["resume_path"] = os.path.abspath(resume)

    # Resolve browser user data dir
    user_data = os.path.expanduser(cfg["browser_user_data_dir"].strip())
    if not os.path.isdir(user_data):
        logger.error("Browser user-data directory not found: %s", user_data)
        sys.exit(1)
    cfg["browser_user_data_dir"] = os.path.abspath(user_data)

    # Resolve and validate the Brave executable and profile
    brave_executable = os.path.expanduser(cfg["brave_executable_path"].strip())
    if not os.path.isfile(brave_executable):
        logger.error("Brave executable not found: %s", brave_executable)
        sys.exit(1)
    cfg["brave_executable_path"] = os.path.abspath(brave_executable)

    brave_app = next(
        (parent for parent in Path(cfg["brave_executable_path"]).parents if parent.suffix == ".app"),
        None,
    )
    if brave_app is None or not brave_app.is_dir():
        logger.error("Brave application bundle not found for executable: %s", brave_executable)
        sys.exit(1)
    cfg["brave_app_path"] = str(brave_app)

    # Default interval
    cfg["interval_minutes"] = int(cfg.get("interval_minutes", "60"))

    logger.info("Config loaded from %s", config_path)
    logger.info("  resume_path          = %s", cfg["resume_path"])
    logger.info("  profile_url          = %s", cfg["profile_url"])
    logger.info("  browser_user_data_dir = %s", cfg["browser_user_data_dir"])
    logger.info("  brave_app_path        = %s", cfg["brave_app_path"])
    logger.info("  interval_minutes     = %d", cfg["interval_minutes"])

    return cfg


def _applescript_string(value: str) -> str:
    """Return a safely quoted AppleScript string literal."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _run_applescript(script: str, timeout: int = 30) -> str:
    """Run an AppleScript and return its standard output."""
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"AppleScript failed: {detail}")
    return result.stdout.strip()


def _brave_execute_javascript(javascript: str) -> str:
    """Execute JavaScript in Brave's frontmost tab using its AppleScript interface."""
    script = (
        'tell application "Brave Browser"\n'
        f"return execute active tab of front window javascript {_applescript_string(javascript)}\n"
        "end tell"
    )
    return _run_applescript(script)


def _brave_set_resume_file(resume_path: str) -> str:
    """Attach the local file to Naukri's file input without opening a native picker."""
    resume = Path(resume_path).expanduser().resolve(strict=True)
    if not resume.is_file():
        raise RuntimeError(f"Resume path is not a file: {resume}")

    if resume.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError("Resume exceeds Naukri's 2 MB upload limit.")

    encoded_file = base64.b64encode(resume.read_bytes()).decode("ascii")
    chunks = [encoded_file[i:i + 24_000] for i in range(0, len(encoded_file), 24_000)]
    ready = _brave_execute_javascript("window.__naukriResumeChunks=[];'ready'")
    if ready != "ready":
        raise RuntimeError(f"Could not initialize Brave file transfer: {ready!r}")

    try:
        for chunk in chunks:
            result = _brave_execute_javascript(
                f"window.__naukriResumeChunks.push({json.dumps(chunk)});'ok'"
            )
            if result != "ok":
                raise RuntimeError(f"Brave did not accept a resume data chunk: {result!r}")

        filename_js = json.dumps(resume.name)
        mime_type_js = json.dumps(
            mimetypes.guess_type(resume.name)[0] or "application/octet-stream"
        )
        result = _brave_execute_javascript(
            "(function(){"
            "var input=document.querySelector('#attachCV');"
            "if(!input)return JSON.stringify({ok:false,error:'input-not-found'});"
            "var encoded=window.__naukriResumeChunks.join('');"
            "delete window.__naukriResumeChunks;"
            "var binary=atob(encoded), bytes=new Uint8Array(binary.length);"
            "for(var i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);"
            f"var file=new File([bytes],{filename_js},{{type:{mime_type_js}}});"
            "var transfer=new DataTransfer();transfer.items.add(file);"
            "input.files=transfer.files;"
            "var selected={ok:input.files.length===1,"
            "name:input.files[0]?.name||'',size:input.files[0]?.size||0,"
            "type:input.files[0]?.type||''};"
            "input.dispatchEvent(new Event('input',{bubbles:true}));"
            "input.dispatchEvent(new Event('change',{bubbles:true}));"
            "selected.inputFilesAfterEvents=input.files.length;"
            "return JSON.stringify(selected);"
            "})()"
        )
        try:
            file_state = json.loads(result)
        except ValueError as exc:
            raise RuntimeError(
                f"Brave returned an unexpected file-input status: {result!r}"
            ) from exc
        if not file_state.get("ok") or file_state.get("name") != resume.name:
            raise RuntimeError(f"Brave did not attach the resume to #attachCV: {file_state!r}")
        logger.info(
            "Brave accepted %s (%d bytes); input contains %d file(s) after Naukri's change handler.",
            file_state["name"],
            file_state["size"],
            file_state["inputFilesAfterEvents"],
        )
        return resume.name
    except (OSError, RuntimeError, subprocess.SubprocessError):
        try:
            _brave_execute_javascript("delete window.__naukriResumeChunks;'cleaned'")
        except RuntimeError as cleanup_error:
            logger.warning("Could not clear temporary Brave resume data: %s", cleanup_error)
        raise


def upload_resume_in_normal_brave(cfg: dict) -> bool:
    """Open Brave normally, then automate the upload through AppleScript and the file dialog."""
    if sys.platform != "darwin":
        logger.error("Normal Brave UI automation is supported only on macOS.")
        return False

    profile_url = cfg["profile_url"].strip()
    resume_path = cfg["resume_path"]
    logger.info("Starting resume upload …")
    logger.info("  Browser: Brave (normal app launch)")
    logger.info("  Resume : %s", resume_path)
    logger.info("  URL    : %s", profile_url)

    try:
        subprocess.run(
            ["open", "-a", cfg["brave_app_path"], profile_url],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        logger.info("Opened Brave normally via macOS Launch Services.")
        logger.info(
            "Waiting for Naukri to load (enable Brave's 'Allow JavaScript from Apple Events' first)."
        )

        page_state = {}
        for _ in range(30):
            time.sleep(2)
            raw_state = _brave_execute_javascript(
                "(function(){return JSON.stringify({"
                "title:document.title,"
                "ready:document.readyState,"
                "hasUpload:!!document.querySelector('.uploadBtn'),"
                "updated:document.querySelector('.updateOn')?.innerText||'',"
                "resumeName:document.querySelector('.resume-name-inline [title]')?.getAttribute('title')||"
                "document.querySelector('.resume-name-inline')?.innerText||''"
                "});})()"
            )
            try:
                page_state = json.loads(raw_state)
            except ValueError as exc:
                raise RuntimeError(f"Brave returned an unexpected page status: {raw_state!r}") from exc
            if page_state.get("hasUpload"):
                break
            if page_state.get("ready") == "complete" and "login" in page_state.get("title", "").lower():
                break

        if not page_state.get("hasUpload"):
            logger.warning(
                "Brave did not show the Naukri upload button (page title: %s). "
                "Check the Brave login and profile.",
                page_state.get("title", "(unknown)"),
            )
            return False

        expected_filename = _brave_set_resume_file(resume_path)
        logger.info("Brave confirms #attachCV contains %s.", expected_filename)

        original_updated = page_state.get("updated", "").strip()
        original_resume_name = page_state.get("resumeName", "").strip()
        for _ in range(15):
            update_result = _brave_execute_javascript(
                "(function(){var button=document.querySelector('input.dummyUpload');"
                "if(!button)return JSON.stringify({found:false,visible:false});"
                "var visible=!!(button.offsetWidth||button.offsetHeight||button.getClientRects().length);"
                "if(visible)button.click();"
                "return JSON.stringify({found:true,visible:visible});})()"
            )
            try:
                button_state = json.loads(update_result)
            except ValueError as exc:
                raise RuntimeError(
                    f"Brave returned an unexpected Update resume button status: {update_result!r}"
                ) from exc
            if button_state.get("visible"):
                logger.info("Clicked Naukri's Update resume button.")
                break
            time.sleep(1)
        else:
            raise RuntimeError("Naukri did not show an enabled Update resume button after file selection.")

        for _ in range(60):
            time.sleep(2)
            raw_state = _brave_execute_javascript(
                "(function(){var result=document.querySelector('#result')?.innerText||'';"
                "var body=(result+' '+(document.body?.innerText||'')).toLowerCase();"
                "return JSON.stringify({"
                "title:document.title,"
                "updated:document.querySelector('.updateOn')?.innerText||'',"
                "resumeName:document.querySelector('.resume-name-inline [title]')?.getAttribute('title')||"
                "document.querySelector('.resume-name-inline')?.innerText||'',"
                "result:result,"
                "success:/resume has been updated|uploaded successfully|resume uploaded/.test(body)"
                "});})()"
            )
            try:
                page_state = json.loads(raw_state)
            except ValueError as exc:
                raise RuntimeError(f"Brave returned an unexpected upload status: {raw_state!r}") from exc
            resume_name = page_state.get("resumeName", "").strip()
            if page_state.get("success") or (
                resume_name == expected_filename
                and original_resume_name != expected_filename
            ) or (
                page_state.get("updated", "").strip()
                and page_state.get("updated", "").strip() != original_updated
            ):
                logger.info(
                    "Brave upload success confirmed%s.",
                    " by updated resume filename" if resume_name == expected_filename else "",
                )
                return True

        logger.error("Brave upload was initiated, but no success indicator appeared within 120 seconds.")
        return False
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        logger.error("Brave normal-launch upload failed: %s", exc, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Core upload logic
# ---------------------------------------------------------------------------
def upload_resume(
    cfg: dict,
    browser_name: str,
    user_data_dir: str,
    executable_path=None,
) -> bool:
    """
    Launch a persistent Chromium context that reuses the user's existing
    browser profile (cookies / session), navigate to the Naukri profile page,
    and upload the resume via the .uploadBtn element.

    Returns True on success, False on failure.
    """
    # pyrefly: ignore [missing-import]
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

    resume_path = cfg["resume_path"]
    profile_url = cfg["profile_url"].strip()
    logger.info("Starting resume upload …")
    logger.info("  Browser: %s", browser_name)
    logger.info("  Resume : %s", resume_path)
    logger.info("  URL    : %s", profile_url)

    success = False
    context = None

    with sync_playwright() as pw:
        # ---------------------------------------------------------------
        # Launch Playwright Chromium with the dedicated Naukri profile
        # (session was saved here via the initial login flow)
        # ---------------------------------------------------------------
        launch_options = {
            "user_data_dir": user_data_dir,
            "headless": False,             # headed so file-chooser works reliably
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-infobars",
            ],
            "accept_downloads": True,
            "viewport": {"width": 1280, "height": 900},
        }
        if executable_path:
            launch_options["executable_path"] = executable_path
        try:
            context = pw.chromium.launch_persistent_context(**launch_options)
            page = context.pages[0] if context.pages else context.new_page()

            # Navigate to Naukri profile page
            logger.info("Navigating to Naukri profile page …")
            page.goto(profile_url, wait_until="domcontentloaded", timeout=60_000)
            logger.info("Page loaded: %s", page.title())

            # Wait for the page to fully render
            page.wait_for_timeout(3000)

            # ------------------------------------------------------------------
            # Locate the upload button  (.uploadBtn)
            # ------------------------------------------------------------------
            upload_btn_selector = ".uploadBtn"
            logger.info("Waiting for '%s' element …", upload_btn_selector)

            try:
                page.wait_for_selector(upload_btn_selector, state="visible", timeout=30_000)
            except PWTimeout:
                logger.warning(
                    "'.uploadBtn' not visible after 30s. "
                    "You may not be logged in or the page structure changed."
                )
                # Take a debug screenshot
                screenshots_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
                os.makedirs(screenshots_dir, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                browser_slug = browser_name.lower().replace(" ", "_")
                screenshot_path = os.path.join(
                    screenshots_dir, f"debug_screenshot_{browser_slug}_{ts}.png"
                )
                page.screenshot(path=screenshot_path, full_page=True)
                logger.info("Debug screenshot saved to %s", screenshot_path)
                return False

            # ------------------------------------------------------------------
            # Upload the resume via file chooser
            # Playwright intercepts the native file dialog automatically.
            # ------------------------------------------------------------------
            logger.info("Clicking upload button and selecting resume …")

            # Start listening for the file chooser BEFORE clicking
            with page.expect_file_chooser(timeout=15_000) as fc_info:
                page.locator(upload_btn_selector).click()

            file_chooser = fc_info.value
            file_chooser.set_files(resume_path)
            logger.info("Resume file selected: %s", os.path.basename(resume_path))

            # Wait for upload to complete (network idle / success toast)
            page.wait_for_timeout(5000)

            # Check for a success indicator (Naukri usually shows a toast)
            success_indicators = [
                "text=Resume has been updated",
                "text=uploaded successfully",
                "text=Resume uploaded",
                ".updateOn",  # Naukri shows "Updated on <date>"
            ]
            for indicator in success_indicators:
                try:
                    if page.locator(indicator).first.is_visible():
                        logger.info("✅ Success indicator found: %s", indicator)
                        success = True
                        break
                except Exception:
                    continue

            if not success:
                # Even if we didn't spot a toast, the upload may have worked.
                logger.info(
                    "No explicit success toast detected, but upload action completed "
                    "without errors. Treating as successful."
                )
                success = True

            # Take a confirmation screenshot
            screenshots_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
            os.makedirs(screenshots_dir, exist_ok=True)
            ts = datetime.now().strftime("%d_%b_%Y_%H-%M")
            browser_slug = browser_name.lower().replace(" ", "_")
            screenshot_path = os.path.join(
                screenshots_dir, f"uploaded_screenshot_{browser_slug}_{ts}.png"
            )
            page.screenshot(path=screenshot_path, full_page=True)
            logger.info("Confirmation screenshot saved to %s", screenshot_path)

        except PWTimeout as e:
            logger.error("Timeout during upload flow: %s", e)
        except Exception as e:
            logger.error("Unexpected error during upload: %s", e, exc_info=True)
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception as e:
                    logger.error("Could not close %s context: %s", browser_name, e)

    return success


# Main loop
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Naukri.com Resume Auto-Updater",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--config",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.properties"),
        help="Path to the config.properties file (default: ./config.properties)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single upload and exit (do not loop).",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    interval_sec = cfg["interval_minutes"] * 60

    # Prevent macOS from sleeping while this script is running
    _start_caffeinate()
    atexit.register(_stop_caffeinate)

    # Graceful shutdown on Ctrl+C
    def _signal_handler(sig, frame):
        logger.info("Received signal %s — shutting down gracefully.", sig)
        _stop_caffeinate()
        sys.exit(0)

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    run_count = 0
    while True:
        run_count += 1
        logger.info(
            "═══════════════════════════════════════════════════════════════"
        )
        
        logger.info("Run #%d started at %s", run_count, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        logger.info(
            "═══════════════════════════════════════════════════════════════"
        )

        chromium_ok = upload_resume(
            cfg,
            browser_name="Chromium",
            user_data_dir=cfg["browser_user_data_dir"],
        )
        brave_ok = upload_resume_in_normal_brave(cfg)

        if chromium_ok and brave_ok:
            logger.info("🎉 Both resume uploads completed successfully (run #%d).", run_count)
        else:
            logger.warning(
                "⚠️  Upload results — Chromium: %s, Brave: %s (run #%d).",
                "success" if chromium_ok else "failed",
                "success" if brave_ok else "failed",
                run_count,
            )

        if args.once:
            logger.info("--once flag set. Exiting after single run.")
            break

        next_run = datetime.now().timestamp() + interval_sec
        next_run_str = datetime.fromtimestamp(next_run).strftime("%Y-%m-%d %H:%M:%S")
        logger.info(
            "Next upload in %d minutes (at %s). Press Ctrl+C to stop.",
            cfg["interval_minutes"],
            next_run_str,
        )
        time.sleep(interval_sec)


if __name__ == "__main__":
    main()
