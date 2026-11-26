"""Orchestration workflows for search and recommended job applications."""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Page

from core import (
    ROOT, AutomationError, Job, JobUnavailable, Journal, QAMaster, SiteAccessError,
    company_decision, decide, load_config, parse_tabs, read_json,
)
from browser import Site, launch


def build_parser(mode: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Naukri Automation v2 - {mode.capitalize()} Workflow"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--apply", action="store_true", default=False,
        help="Enable live application submissions"
    )
    group.add_argument(
        "--dry-run", action="store_true", default=False,
        help="Simulate matching and navigation without applying or modifying state"
    )
    group.add_argument(
        "--inspect", action="store_true", default=False,
        help="Inspect DOM structure and exit without applying"
    )

    parser.add_argument(
        "--max-jobs", type=int, default=None,
        help="Maximum number of jobs to process"
    )

    if mode == "recommended":
        parser.add_argument(
            "--tabs", type=str, default=None,
            help="Comma-separated tab numbers to process, e.g. 1,2"
        )
    elif mode == "search":
        parser.add_argument(
            "--single-job-url", type=str, default=None,
            help="Process a single job URL"
        )

    return parser


class Runner:
    def __init__(self, site: Site, page: Page, live: bool = False):
        self.site = site
        self.page = page
        self.live = live
        self.pending: list[Job] = []
        self.seen: set[str] = set()
        self.processed_count = 0

    def add_batch(self, job: Job) -> None:
        """Add an eligible job to the pending batch (up to 5)."""
        blocked = company_decision(job, self.site.config)
        if blocked is not None:
            return

        if self.live:
            card = self.site.card_for(self.page, job)
            if card is not None:
                self.site.set_selected(card, True)
                self.site.journal.event(job, "selected", "Selected for batch application")
        else:
            self.site.journal.event(job, "would_select", "Dry run: would select job")

        self.pending.append(job)
        if len(self.pending) >= 5:
            self.flush()

    def flush(self) -> None:
        """Submit the pending batch of jobs and verify outcomes individually."""
        if not self.pending:
            return

        if self.live:
            for job in self.pending:
                blocked = company_decision(job, self.site.config)
                if blocked is not None:
                    raise AutomationError(f"Blacklisted job cannot be submitted in batch: {job.company}")

            selected_keys = self.site.selected_keys(self.page)
            pending_keys = {job.key for job in self.pending}
            if selected_keys != pending_keys:
                raise AutomationError(
                    f"Selected job keys {selected_keys} do not match pending batch {pending_keys}"
                )

            batch_button = self.site.first(self.page, "batch_apply")
            if batch_button is None:
                raise AutomationError("Batch apply button not found")

            button_text = batch_button.inner_text().strip()
            match = re.search(r"\d+", button_text)
            if match and int(match.group()) != len(self.pending):
                raise AutomationError(
                    f"Batch button count {match.group()} does not match pending count {len(self.pending)}"
                )

            for job in self.pending:
                self.site.journal.mark(job, "attempting", "Batch submission pending")

            batch_button.click()

            failed_jobs = []
            for job in self.pending:
                if self.site.verify_application(job):
                    self.site.journal.mark(job, "applied", "Batch application verified on job detail page")
                else:
                    self.site.journal.mark(job, "unverified", "Batch application could not be verified")
                    failed_jobs.append(job)

            if failed_jobs:
                self.pending = []
                raise AutomationError(
                    f"Batch application failed verification for {len(failed_jobs)} job(s)"
                )
        else:
            for job in self.pending:
                self.site.journal.event(
                    job, "would_apply_batch",
                    f"Dry run: would submit batch of {len(self.pending)} jobs"
                )

        self.pending = []

    def end_page_batch(self) -> None:
        """Handle a partial batch at a page or tab feed boundary."""
        if not self.pending:
            return

        if self.site.config.get("submit_partial_batch", True):
            self.flush()
        else:
            for job in self.pending:
                self.site.journal.event(job, "deferred", "Partial batch deferred")
                if self.live:
                    card = self.site.card_for(self.page, job)
                    if card is not None and self.site.selected(card):
                        self.site.set_selected(card, False)
            self.pending = []

    def evaluate(self, job: Job, recommended: bool = False) -> bool:
        """Evaluate a single job and apply, select, hide, or skip."""
        # 1. Check if job has an existing record in journal from earlier runs
        if self.site.journal.held(job):
            record = self.site.journal.state.get(job.key, {})
            status = record.get("status")
            if self.live and status in {"unverified", "attempting"}:
                if self.site.verify_application(job):
                    self.site.journal.mark(
                        job, "already_applied",
                        "Previously attempted application verified on site"
                    )
                    return False
                return False
            else:
                event_status = "already_applied" if status == "applied" else "held"
                self.site.journal.event(job, event_status, "Skipped: existing record held")
                return False

        # 2. Check card company blacklist prior to opening detail
        if job.company:
            card_blocked = company_decision(job, self.site.config)
            if card_blocked is not None:
                self.site.journal.event(job, card_blocked.action, card_blocked.reason)
                if (self.site.config.get("matching_policy") == "apply_or_hide"
                        and recommended and self.live and self.site.config.get("hide_mismatches")):
                    try:
                        self.site.hide(self.page, job, card_blocked.reason, card_blocked.mismatch)
                        self.site.journal.event(job, "hidden", "Hidden due to company blacklist / unavailable")
                    except AutomationError as e:
                        self.site.journal.event(job, "hide_failed", str(e))
                return False

        # 4. Open and read detail in a dedicated tab
        detail_page = self.site.context.new_page()
        try:
            try:
                self.site.detail(detail_page, job)
            except SiteAccessError as e:
                self.site.journal.event(job, "read_failed", str(e))
                raise
            except JobUnavailable as e:
                if self.site.config.get("matching_policy") == "apply_or_hide":
                    self.site.journal.event(job, "skip", str(e))
                    if recommended and self.live and self.site.config.get("hide_mismatches"):
                        try:
                            self.site.hide(self.page, job, str(e), "unavailable")
                            self.site.journal.event(job, "hidden", "Hidden: job unavailable")
                        except AutomationError as err:
                            self.site.journal.event(job, "hide_failed", str(err))
                else:
                    self.site.journal.event(job, "review", str(e))
                return False
            except AutomationError as e:
                self.site.journal.event(job, "read_failed", str(e))
                return False

            # 5. Check detail matching decision
            check_exp = self.site.config.get("check_experience_in_search", True) if not recommended else True
            decision = decide(job, self.site.config, check_experience=check_exp)

            if decision.action == "blacklisted":
                self.site.journal.event(job, "blacklisted", decision.reason)
                if (self.site.config.get("matching_policy") == "apply_or_hide"
                        and recommended and self.live and self.site.config.get("hide_mismatches")):
                    try:
                        self.site.hide(self.page, job, decision.reason, decision.mismatch)
                        self.site.journal.event(job, "hidden", "Hidden due to blacklisted company")
                    except AutomationError as e:
                        self.site.journal.event(job, "hide_failed", str(e))
                return False

            if decision.action == "skip":
                self.site.journal.event(job, "skip", decision.reason)
                if recommended and self.live and self.site.config.get("hide_mismatches"):
                    try:
                        self.site.hide(self.page, job, decision.reason, decision.mismatch)
                        self.site.journal.event(job, "hidden", f"Hidden due to mismatch: {decision.mismatch}")
                    except AutomationError as e:
                        self.site.journal.event(job, "hide_failed", str(e))
                return False

            if decision.action == "review":
                self.site.journal.event(job, "review", decision.reason)
                return False

            # 6. Action is apply
            self.site.journal.event(job, "matched", decision.reason)

            # Check if batch mode for recommended jobs
            if recommended and self.site.config.get("recommended_apply_mode") == "batch":
                if self.site.can_select(self.page, job):
                    self.add_batch(job)
                    return True

            # Individual Apply flow (Search or Recommended individual mode)
            if not self.live:
                if self.site.external(detail_page, job, live=False):
                    return True
                self.site.journal.event(job, "would_apply", f"Dry run: would apply ({decision.reason})")
                return True

            # Live Individual Apply
            if self.site.external(detail_page, job, live=True):
                return True

            try:
                apply_button = self.site.action(detail_page, re.compile(r"^apply$", re.I))
            except AutomationError as e:
                self.site.journal.event(job, "review", f"Ambiguous Apply control: {e}")
                return False

            if apply_button is None:
                if self.site.applied(detail_page, job):
                    self.site.journal.event(job, "already_applied", "Job already applied")
                    return False
                self.site.journal.event(job, "review", "Apply control missing")
                return False

            self.site.journal.mark(job, "attempting", "Applying for job")
            self.site.journal.event(job, "apply_clicked", "Clicked Apply button")
            apply_button.click()

            # Check application result / Q&A flow
            success = False

            def check_applied_or_modal() -> bool:
                if self.site.applied(detail_page, job):
                    return True
                if self.site.first(detail_page, "application_root") is not None:
                    return True
                return False

            # Wait up to 3 seconds for either applied status or modal/questionnaire root to appear
            if not check_applied_or_modal():
                self.site.wait(detail_page, check_applied_or_modal, timeout_ms=3000)

            if self.site.applied(detail_page, job):
                success = True
            elif self.site.first(detail_page, "application_root") is not None:
                success = self.site.application_flow(detail_page, job)
            else:
                success = self.site.wait(detail_page, lambda: self.site.applied(detail_page, job))

            # Second-chance verification: if still unconfirmed and live, check read-only via verify_application
            if not success and self.live:
                try:
                    success = self.site.verify_application(job)
                except Exception:
                    pass

            if success:
                self.site.journal.mark(job, "applied", "Successfully applied")
                return True
            else:
                self.site.journal.mark(job, "unverified", "Application clicked but success unconfirmed")
                raise AutomationError(f"Application for {job.url} could not be confirmed")

        finally:
            if not detail_page.is_closed():
                detail_page.close()

    def walk(self, recommended: bool = False, tab_name: str = "") -> None:
        """Walk all pages/scrolls for the current feed."""
        scope = tab_name or ("Recommended" if recommended else "Search")
        self.site.journal.start_scope(scope)

        max_jobs = self.site.config.get("max_jobs", 500)
        max_pages = self.site.config.get("max_pages", 100)
        max_rounds = self.site.config.get("max_scroll_rounds", 30) if recommended else max_pages

        round_count = 0
        while round_count < max_rounds:
            round_count += 1
            self.site.wait_for_jobs(self.page)
            jobs = self.site.jobs(self.page, tab=scope)
            if not jobs:
                break

            for job in jobs:
                if self.processed_count >= max_jobs:
                    for remaining in jobs:
                        if remaining.key not in self.seen:
                            self.site.journal.discover(remaining, processed=False)
                    return

                if self.site.journal.processed_in_scope(job):
                    continue

                run_jobs = getattr(self.site.journal, "run_jobs", None)
                if isinstance(run_jobs, dict) and run_jobs.get(job.key, {}).get("processed"):
                    self.site.journal.discover(job)
                    self.site.journal.event(job, "duplicate", "Processed in earlier tab")
                    continue

                self.seen.add(job.key)
                self.processed_count += 1
                try:
                    self.evaluate(job, recommended=recommended)
                except SiteAccessError:
                    # Login / access failure — fatal, stop the entire run
                    raise
                except AutomationError as e:
                    # Only swallow the error if THIS specific job was marked "unverified"
                    # (meaning evaluate() completed its apply flow but couldn't confirm).
                    # Batch flush failures and other structural errors leave the job in
                    # a different state and must propagate to stop the run.
                    job_state = getattr(self.site.journal, "state", {})
                    if job_state.get(job.key, {}).get("status") == "unverified":
                        self.site.journal.event(
                            job, "read_failed",
                            f"Application could not be confirmed, moving to next job: {e}"
                        )
                    else:
                        raise

            if self.processed_count >= max_jobs:
                break

            if recommended and self.site.config.get("recommended_apply_mode") == "batch":
                self.end_page_batch()

            advanced = self.site.advance(self.page, allow_scroll=recommended)
            if not advanced:
                break

        if recommended and self.site.config.get("recommended_apply_mode") == "batch":
            self.end_page_batch()

    def recommended_tabs(self, catalog: list[dict], tab_numbers: list[int]) -> None:
        """Iterate recommended tabs in order, finishing each before moving to the next."""
        for number in tab_numbers:
            tab_entry = next((t for t in catalog if t["number"] == number), None)
            if tab_entry is None:
                continue

            match = re.search(r"\((\d+)\)", tab_entry["label"])
            advertised = int(match.group(1)) if match else None
            scope_name = f"Tab {number}: {tab_entry['label']}"

            self.site.journal.start_scope(scope_name, advertised)
            self.site.select_tab(self.page, catalog, number)
            self.walk(recommended=True, tab_name=scope_name)

            if self.site.config.get("recommended_apply_mode") == "batch":
                self.end_page_batch()


def main(mode: str) -> int:
    parser = build_parser(mode)
    args = parser.parse_args()

    config = load_config(ROOT / "config.json")
    if args.max_jobs is not None:
        config["max_jobs"] = args.max_jobs

    live = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False)
    inspect = getattr(args, "inspect", False)

    lock_path = ROOT / ".run.lock"
    if lock_path.exists():
        print(f"ERROR: Lock file {lock_path} exists. Another run is active or terminated abnormally.")
        print("Close Chromium and remove .run.lock if no other process is running.")
        return 1

    lock_path.write_text(str(os.getpid()), encoding="utf-8")

    from playwright.sync_api import sync_playwright
    from ollama_agent import OllamaQAAgent

    journal = Journal(ROOT / "output")

    ollama_cfg = config.get("ollama", {})
    agent = None
    if ollama_cfg.get("enabled", False):
        qa_data = read_json(ROOT / "qa.json")
        agent = OllamaQAAgent.from_config(ollama_cfg, qa_data)
        if agent.is_available():
            print(f"[Ollama] Connected -> model: {ollama_cfg.get('model', '?')}")
        else:
            print(f"[Ollama] WARNING: not reachable at {ollama_cfg.get('url')} - running without AI fallback")
            agent = None

    qa = QAMaster(
        ROOT / "qa.json",
        agent=agent,
        save_ollama_answers=ollama_cfg.get("save_answers", True),
    )

    print(f"\n{'=' * 50}")
    print(f"NAUKRI AUTOMATION v2 - {mode.upper()} MODE")
    print(f"Mode: {'LIVE' if live else 'INSPECT' if inspect else 'DRY RUN'}")
    print(f"{'=' * 50}\n")

    try:
        with sync_playwright() as playwright:
            context = launch(playwright, config)
            page = context.new_page()
            site = Site(context, config, journal, qa)

            try:
                target_url = config["recommended_url"] if mode == "recommended" else config["search_url"]

                if inspect:
                    site.goto(page, target_url, allow_login=True)
                    if mode == "recommended":
                        catalog = site.inspect_tabs(page)
                        print(f"Inspected {len(catalog)} recommended tabs successfully.")
                    else:
                        site.snapshot(page, "search-inspection")
                        print("Inspected search results page successfully.")
                    return 0

                runner = Runner(site, page, live=live)

                if mode == "search":
                    single_url = getattr(args, "single_job_url", None)
                    if single_url:
                        job = Job(single_url)
                        runner.evaluate(job, recommended=False)
                    else:
                        site.goto(page, target_url, allow_login=True)
                        runner.walk(recommended=False)
                else:
                    site.goto(page, target_url, allow_login=True)
                    catalog = site.tabs(page)
                    tabs = parse_tabs(args.tabs) if args.tabs else config["recommended_tabs"]
                    runner.recommended_tabs(catalog, tabs)

            finally:
                journal.finish()
                context.close()

    finally:
        if lock_path.exists():
            lock_path.unlink()

    return 0

