
"""Naukri UI adapter. Selectors are explicit and replaceable after inspection."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal
from urllib.parse import urljoin, urlsplit

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Locator, Page, Playwright

from core import (
    ROOT, AutomationError, Job, JobUnavailable, Journal, QAMaster, SiteAccessError, answer_kind, choose_options,
    job_key, naukri_url, normalize, now, read_json, write_json,
)


SUCCESS = re.compile(
    r"^\s*(?:you have (?:successfully )?applied(?: successfully)?(?: (?:for|to) (?:this|the) job)?|"
    r"successfully applied(?: to .+)?|"
    r"(?:your )?application (?:has been |is )?(?:successfully submitted|submitted(?: successfully)?|sent(?:\s+successfully)?)|"
    r"application\s+(?:has\s+been\s+)?(?:sent|submitted)|"
    r"thank you for applying(?: to .+)?)\s*[.!]?$", re.I | re.DOTALL
)
APPLIED = re.compile(
    r"^\s*(?:already\s+applied|applied(?:\b|\s*✓|\s+(?:on|recently|successfully).*)|"
    r"application\s+(?:sent|submitted(?:\s+successfully)?))\s*[.!]?$",
    re.I | re.DOTALL
)
EXTERNAL = re.compile(r"^apply (?:on|at) (?:company|employer|external)(?:'s)? (?:site|website)$", re.I)
FIELDS = (
    "input:not([type='hidden']), "
    "textarea, "
    "select, "
    "[role='radio'], "
    "[role='checkbox'], "
    "[role='combobox'], "
    "[contenteditable='true'], "
    ".chatbot_InputContainer .textArea"
)


def is_navigation_error(error: Exception) -> bool:
    message = str(error).casefold()
    return any(fragment in message for fragment in (
        "execution context was destroyed",
        "cannot find context with specified id",
        "cannot find context with id",
    ))


def launch(playwright: Playwright, config: dict) -> BrowserContext:
    from playwright.sync_api import Error

    options = dict(user_data_dir=str(ROOT / ".browser-profile"), headless=False,
                   slow_mo=config["action_delay_ms"])
    explicit = config["browser_executable"]
    if explicit:
        if not Path(explicit).is_file():
            raise AutomationError(f"Configured browser executable does not exist: {explicit}")
        return playwright.chromium.launch_persistent_context(**options, executable_path=explicit)
    try:
        return playwright.chromium.launch_persistent_context(**options)
    except Error as error:
        print(f"Playwright Chromium launch failed: {error}")
        fallback = Path(config["fallback_executable"])
        if not fallback.is_file():
            raise AutomationError(f"Fallback Chromium not found: {fallback}") from error
        print(f"Trying configured fallback: {fallback}")
        return playwright.chromium.launch_persistent_context(**options, executable_path=str(fallback))


class Site:
    def __init__(self, context: BrowserContext, config: dict, journal: Journal, qa: QAMaster):
        self.context, self.config, self.journal, self.qa = context, config, journal, qa
        self.resolved_card_urls: dict[str, str] = {}
        self.selectors = read_json(ROOT / "selectors.json")
        if not isinstance(self.selectors, dict) or any(
            not isinstance(value, list) or not value or any(not isinstance(s, str) or not s for s in value)
            for value in self.selectors.values()
        ):
            raise ValueError("selectors.json must map names to nonempty CSS selector lists")
        context.set_default_timeout(config["action_timeout_ms"])
        context.set_default_navigation_timeout(config["navigation_timeout_ms"])

    def visible(self, scope: Page | Locator, name: str) -> list[Locator]:
        for selector in self.selectors[name]:
            items = [item for item in scope.locator(selector).all() if item.is_visible()]
            if items:
                return items
        return []

    def first(self, scope: Page | Locator, name: str) -> Locator | None:
        items = self.visible(scope, name)
        return items[0] if items else None

    def text(self, scope: Page | Locator, name: str) -> str:
        item = self.first(scope, name)
        return item.inner_text().strip() if item is not None else ""

    def wait(self, page: Page, predicate: Callable[[], bool], timeout_ms: int | None = None) -> bool:
        from playwright.sync_api import Error

        deadline = time.monotonic() + (timeout_ms or self.config["result_timeout_ms"]) / 1000
        navigation_seen = False
        while time.monotonic() < deadline:
            try:
                self.guard(page)
                if predicate():
                    return True
            except Error as error:
                if not is_navigation_error(error) or page.is_closed():
                    raise
                if not navigation_seen:
                    print("NAVIGATION: page changed during inspection; waiting for the new document.")
                    deadline = max(deadline, time.monotonic() + self.config["navigation_timeout_ms"] / 1000)
                    navigation_seen = True
                remaining = max(1, int((deadline - time.monotonic()) * 1000))
                page.wait_for_load_state("domcontentloaded", timeout=remaining)
                continue
            page.wait_for_timeout(250)
        return False

    def click_application_control(self, page: Page, job: Job, control: Locator) -> None:
        from playwright.sync_api import Error

        try:
            control.click()
        except Error as error:
            if not is_navigation_error(error) or page.is_closed():
                raise
            self.journal.event(job, "application_navigation",
                               "Page changed during the click; checking the result without clicking again")
            page.wait_for_load_state("domcontentloaded", timeout=self.config["navigation_timeout_ms"])

    def verify_application(self, job: Job) -> bool:
        verification = self.context.new_page()
        try:
            self.goto(verification, job.url)
            return self.wait(verification, lambda: self.applied(verification, job))
        finally:
            verification.close()

    def guard(self, page: Page) -> None:
        if page.is_closed():
            raise AutomationError("Browser tab was closed")
        if not naukri_url(page.url):
            raise SiteAccessError(f"Unexpected navigation outside Naukri: {page.url}")
        if "/nlogin/" in page.url or page.locator("input[type=password]:visible").count():
            raise SiteAccessError("Login expired. Rerun and complete manual login.")
        blocking = page.get_by_text(
            re.compile(r"^(?:verify you are human|access denied|unusual traffic detected|"
                       r"please complete the captcha|you have exceeded.*application.*limit).*$", re.I)
        )
        if any(item.is_visible() for item in blocking.all()):
            raise SiteAccessError("Site security/rate-limit challenge detected. Complete it manually; no bypass is attempted.")

    def goto(self, page: Page, url: str, allow_login: bool = False) -> None:
        if not naukri_url(url):
            raise AutomationError(f"Refusing non-Naukri navigation: {url}")
        page.goto(url, wait_until="domcontentloaded")
        if allow_login:
            deadline = time.monotonic() + self.config["login_timeout_seconds"]
            announced = False
            while "/nlogin/" in page.url or page.locator("input[type=password]:visible").count():
                if not announced:
                    print("Complete login manually in Chromium. Passwords/OTPs are not read or saved by the scripts.")
                    announced = True
                if time.monotonic() >= deadline:
                    raise AutomationError("Manual login timed out")
                page.wait_for_timeout(500)
            if announced:
                page.goto(url, wait_until="domcontentloaded")
        self.guard(page)

    def cards(self, page: Page) -> list[Locator]:
        for selector in self.selectors["cards"]:
            cards = [card for card in page.locator(selector).all()
                     if card.is_visible() and not card.locator(".animated-background").count()
                     and (self.first(card, "job_link") is not None or self.first(card, "card_title") is not None)]
            if cards:
                return cards
        return []

    def card_identity(self, card: Locator, page: Page) -> str:
        link = self.first(card, "job_link")
        if link is not None:
            return job_key(urljoin(page.url, link.get_attribute("href") or ""))
        identifier = card.get_attribute("data-job-id") or card.get_attribute("data-jobid")
        if identifier:
            return "card:" + identifier
        return "card-text:" + "|".join(normalize(self.text(card, name)) for name in (
            "card_title", "card_company", "card_experience", "card_location"))

    def listing_rows(self, page: Page) -> list[dict[str, str]]:
        # A single DOM evaluation keeps each card's URL and metadata together
        # even when React replaces/reorders cards between Playwright calls.
        for selector in self.selectors["cards"]:
            rows = page.locator(selector).evaluate_all("""(elements, selectors) => {
                const visible = e => !!e && e.getClientRects().length > 0 &&
                    getComputedStyle(e).visibility !== 'hidden';
                const first = (card, name) => {
                    for (const selector of selectors[name]) {
                        const found = [...card.querySelectorAll(selector)].find(visible);
                        if (found) return found;
                    }
                    return null;
                };
                const text = (card, name) => (first(card, name)?.innerText || '').trim();
                return elements.filter(card => visible(card) &&
                    !card.querySelector('.animated-background') &&
                    (first(card, 'job_link') || first(card, 'card_title')))
                    .map(card => {
                        const link = first(card, 'job_link');
                        return {
                            url: link ? new URL(link.getAttribute('href'), location.href).href : '',
                            identifier: card.getAttribute('data-job-id') || card.getAttribute('data-jobid') || '',
                            title: link ? (link.getAttribute('title') || link.innerText).trim() : text(card, 'card_title'),
                            company: text(card, 'card_company'),
                            experience: text(card, 'card_experience'),
                            location: text(card, 'card_location')
                        };
                    });
            }""", self.selectors)
            if rows:
                return rows
        return []

    @staticmethod
    def row_identity(row: dict[str, str]) -> str:
        if row["url"]:
            return job_key(row["url"])
        if row["identifier"]:
            return "card:" + row["identifier"]
        return "card-text:" + "|".join(normalize(row[key]) for key in (
            "title", "company", "experience", "location"))

    def resolve_card_url(self, page: Page, identity: str) -> str:
        if identity in self.resolved_card_urls:
            return self.resolved_card_urls[identity]
        matches = [card for card in self.cards(page) if self.card_identity(card, page) == identity]
        if len(matches) != 1:
            raise AutomationError("Title-only cards are ambiguous; cannot safely associate a job URL")
        title = self.first(matches[0], "card_title")
        if title is None:
            raise AutomationError("Job title is not actionable")
        original_url, original_signature = page.url, self.signature(page)
        original_pages = set(self.context.pages)
        destination = ""
        try:
            title.click()
            deadline = time.monotonic() + self.config["result_timeout_ms"] / 1000
            while time.monotonic() < deadline:
                opened = [item for item in self.context.pages if item not in original_pages]
                candidates = opened + ([page] if page.url != original_url else [])
                for candidate in candidates:
                    url = candidate.url
                    if naukri_url(url) and ("/job-listings-" in url or "/jd/" in url or "jobId=" in url):
                        destination = url
                        break
                if destination:
                    break
                page.wait_for_timeout(250)
        finally:
            for opened in self.context.pages:
                if opened not in original_pages:
                    opened.close()
            if not page.is_closed() and page.url != original_url:
                page.go_back(wait_until="domcontentloaded")
                self.wait_for_jobs(page)
                if self.signature(page) != original_signature:
                    raise AutomationError(
                        "Returning from a title-only job changed the listing; "
                        "rerun inspection"
                    )

        if not destination:
            raise AutomationError(
                "Clicking the job title did not reveal a Naukri job URL"
            )

        self.resolved_card_urls[identity] = destination
        return destination

    def jobs(self, page: Page, tab: str = "") -> list[Job]:
        result: dict[str, Job] = {}

        self.resolved_card_urls = {
            key: value
            for key, value in self.resolved_card_urls.items()
            if not key.startswith("card-text:")
        }

        rows = self.listing_rows(page)
        identities = [self.row_identity(row) for row in rows]

        if len(set(identities)) != len(identities):
            raise AutomationError(
                "Duplicate card identities; cannot safely distinguish the jobs"
            )

        for row, identity in zip(rows, identities):
            url = row["url"] or self.resolve_card_url(page, identity)

            if not naukri_url(url):
                raise AutomationError(f"Unexpected job link host: {url}")

            if identity.startswith("card-text:"):
                current = [
                    item for item in self.cards(page)
                    if self.card_identity(item, page) == identity
                ]

                if len(current) != 1:
                    raise AutomationError(
                        "Title-only job changed during URL discovery"
                    )

                current[0].evaluate(
                    "(element, key) => element.dataset.naukriV2Job = key",
                    job_key(url)
                )

            job = Job(
                url=url,
                title=row["title"],
                company=row["company"],
                card_experience=row["experience"],
                location=row["location"],
                tab=tab,
                card_identity=identity
            )

            result.setdefault(job.key, job)

        return list(result.values())

    def signature(self, page: Page) -> tuple[str, ...]:
        return tuple(
            self.row_identity(row)
            for row in self.listing_rows(page)
        )

    def wait_for_jobs(self, page: Page) -> None:
        loaded = self.wait(
            page,
            lambda: bool(self.cards(page))
            or self.first(page, "empty") is not None
        )

        if not loaded:
            self.snapshot(page, "unrecognized-list")
            raise AutomationError(
                "No loaded job cards or recognized empty state. "
                "Inspect selectors; nothing will be applied/hidden."
            )

    def card_for(self, page: Page, job: Job) -> Locator | None:
        for card in self.cards(page):
            identity = self.card_identity(card, page)

            if job.card_identity and identity == job.card_identity:
                if (
                    identity.startswith("card-text:")
                    and card.get_attribute("data-naukri-v2-job") != job.key
                ):
                    raise AutomationError(
                        "Title-only card re-rendered without a stable ID; "
                        "inspect before taking action"
                    )
                return card

            link = self.first(card, "job_link")

            if link is not None:
                href = link.get_attribute("href") or ""
                resolved = job_key(urljoin(page.url, href))

                if resolved == job.key:
                    return card

            if identity in self.resolved_card_urls:
                resolved = job_key(self.resolved_card_urls[identity])

                if resolved == job.key:
                    if (
                        identity.startswith("card-text:")
                        and card.get_attribute("data-naukri-v2-job") != job.key
                    ):
                        raise AutomationError(
                            "Title-only card identity can no longer be verified"
                        )
                    return card

        return None

    def detail(self, page: Page, job: Job) -> None:
        self.goto(page, job.url)

        if job_key(page.url) != job.key:
            raise JobUnavailable(
                f"Job is no longer available at its URL; redirected to {page.url}"
            )

        loaded = self.wait(
            page,
            lambda: (
                self.first(page, "description") is not None
                or (
                    self.config.get("matching_policy") == "apply_or_hide"
                    and self.first(page, "detail_header") is not None
                    and self.keyskills_status(page) != "unknown"
                )
            )
        )

        if job_key(page.url) != job.key:
            raise JobUnavailable(
                f"Job is no longer available at its URL; redirected to {page.url}"
            )

        if (
            not loaded
            and self.config.get("matching_policy") != "apply_or_hide"
        ):
            raise JobUnavailable(
                "Actual job-description container not found"
            )

        job.description = self.text(page, "description")
        job.keyskills = self.keyskills_status(page)

        job.title = self.text(page, "detail_title") or job.title
        job.company = self.text(page, "detail_company") or job.company

        header = self.first(page, "detail_header")

        job.experience = (
            self.text(header, "detail_experience")
            if header is not None else ""
        )

        if header is not None:
            job.location = (
                self.text(header, "detail_location") or job.location
            )

    def keyskills_status(
        self,
        page: Page
    ) -> Literal["matched", "mismatched", "unknown", "conflicting"]:

        states = page.locator(
            ", ".join(self.selectors["keyskills_rows"])
        ).evaluate_all("""rows => {
            const states = [];

            for (const row of rows) {
                if (
                    !row.getClientRects().length ||
                    getComputedStyle(row).visibility === 'hidden'
                ) {
                    continue;
                }

                const label = [
                    ...row.querySelectorAll(':scope > span')
                ].find(span =>
                    span.textContent
                        .replace(/\\s+/g, '')
                        .toLowerCase() === 'keyskills'
                );

                if (!label) continue;

                const icons = [...row.querySelectorAll('i')];

                const check = icons.some(icon =>
                    icon.classList.contains('ni-icon-check_circle')
                );

                const cross = icons.some(icon =>
                    icon.classList.contains('ni-icon-crossMatchscore') ||
                    icon.classList.contains('ni-icon-corssMatchscore')
                );

                if (check && cross) {
                    states.push('conflicting');
                } else if (cross) {
                    states.push('mismatched');
                } else if (check) {
                    states.push('matched');
                }
            }

            return states;
        }""")

        unique = set(states)

        if len(unique) > 1 or "conflicting" in unique:
            return "conflicting"

        if "matched" in unique:
            return "matched"

        if "mismatched" in unique:
            return "mismatched"

        return "unknown"

    def applied(self, page: Page, job: Job | None = None) -> bool:
        header = (
            self.first(page, "detail_header")
            if job is None or job_key(page.url) == job.key
            else None
        )

        if header is not None:
            matches = header.get_by_text(APPLIED).all()

            if any(item.is_visible() for item in matches):
                return True

            for btn in header.locator("button, a, [role=button], [class*='applied']").all():
                if btn.is_visible() and APPLIED.match(btn.inner_text().strip()):
                    return True

        return any(
            item.is_visible()
            for item in page.get_by_text(SUCCESS).all()
        )

    def action(
        self,
        page: Page,
        pattern: re.Pattern
    ) -> Locator | None:

        header = self.first(page, "detail_header")

        if header is None:
            raise AutomationError(
                "Current job header missing; "
                "refusing a page-wide Apply search"
            )

        matches = [
            item
            for item in header.locator(
                "button, a, [role=button]"
            ).all()
            if item.is_visible()
            and pattern.fullmatch(item.inner_text().strip())
        ]

        if len(matches) > 1:
            if all(
                item.get_attribute("id") == "apply-button"
                for item in matches
            ):
                return matches[0]

            raise AutomationError(
                f"Ambiguous application controls: {pattern.pattern}"
            )

        return matches[0] if matches else None

    def external(
        self,
        page: Page,
        job: Job,
        live: bool
    ) -> bool:

        button = self.action(page, EXTERNAL)

        if button is None:
            return False

        href = button.get_attribute("href")
        target = urljoin(page.url, href) if href else ""

        if (
            urlsplit(target).scheme in {"http", "https"}
            and not naukri_url(target)
        ):
            self.journal.external(
                job,
                target,
                "Company URL extracted without submitting"
            )
            return True

        if not live:
            self.journal.external(
                job,
                None,
                "Dry run: company URL requires clicking; "
                "Naukri source retained"
            )
            return True

        original_pages = set(self.context.pages)

        button.click()

        deadline = (
            time.monotonic()
            + self.config["result_timeout_ms"] / 1000
        )

        destination = None

        try:
            while time.monotonic() < deadline:
                candidates = [page] + [
                    item
                    for item in self.context.pages
                    if item not in original_pages
                ]

                for candidate in candidates:
                    if candidate.is_closed():
                        continue

                    if (
                        urlsplit(candidate.url).scheme
                        in {"http", "https"}
                        and not naukri_url(candidate.url)
                    ):
                        destination = candidate.url
                        break

                if destination:
                    break

                page.wait_for_timeout(250)

            self.journal.external(
                job,
                destination,
                (
                    "Company URL captured; no external form submitted"
                    if destination
                    else "Company redirect unresolved; "
                         "source URL retained for manual opening"
                )
            )

        finally:
            for opened in self.context.pages:
                if opened not in original_pages:
                    opened.close()

        return True

    def tabs(self, page: Page) -> list[dict]:
        tabs = self.visible(page, "tabs")
        result = []

        for index, tab in enumerate(tabs, 1):
            label = " ".join(tab.inner_text().split())

            identity = re.sub(
                r"\s*\(?\d+\)?\s*$",
                "",
                label
            ).strip()

            if not identity:
                raise AutomationError(
                    "A recommended tab has no readable label"
                )

            result.append({
                "number": index,
                "label": label,
                "identity": normalize(identity),
                "href": tab.get_attribute("href") or ""
            })

        if (
            not result
            or len({
                tab["identity"]
                for tab in result
            }) != len(result)
        ):
            raise AutomationError(
                "Could not identify unique recommended tabs. "
                "Run inspection and update tabs selectors."
            )

        return result

    def select_tab(
        self,
        page: Page,
        catalog: list[dict],
        number: int
    ) -> None:

        current = self.tabs(page)

        if (
            [tab["identity"] for tab in current]
            != [tab["identity"] for tab in catalog]
        ):
            raise AutomationError(
                "Recommended tabs changed/reordered. "
                "Run --inspect again before choosing tab numbers."
            )

        if number < 1 or number > len(current):
            raise AutomationError(
                f"Tab {number} is not available; "
                f"discovered {len(current)} tabs"
            )

        tab = self.visible(page, "tabs")[number - 1]

        selected = (
            tab.get_attribute("aria-selected") == "true"
            or re.search(
                r"(?:^|[\s_-])(?:active|selected)(?:$|[\s_-])",
                tab.get_attribute("class") or "",
                re.I
            )
        )

        before = self.signature(page)

        if not selected:
            tab.click()

            if not self.wait(
                page,
                lambda: (
                    self.signature(page) != before
                    and (
                        bool(self.cards(page))
                        or self.first(page, "empty") is not None
                    )
                )
            ):
                raise AutomationError(
                    f"Could not verify activation of tab {number}"
                )

        self.wait_for_jobs(page)

    def snapshot(self, page: Page, name: str) -> None:
        folder = self.journal.folder / "inspection"
        folder.mkdir(parents=True, exist_ok=True)

        name = re.sub(
            r"[^a-zA-Z0-9_-]",
            "_",
            name
        )

        stamp = str(time.time_ns())

        data = page.evaluate("""() => ({
            url: location.href,
            text: document.body.innerText,
            elements: [
                ...document.body.querySelectorAll('*')
            ]
            .filter(e =>
                !['SCRIPT', 'STYLE', 'NOSCRIPT']
                    .includes(e.tagName)
            )
            .map(e => ({
                tag: e.tagName,
                id: e.id,
                class: e.getAttribute('class') || '',
                role: e.getAttribute('role'),
                type: e.getAttribute('type'),
                visible: !!(e.getClientRects().length),
                parentTag: e.parentElement?.tagName,
                parentClass:
                    e.parentElement?.getAttribute('class')
            }))
        })""")

        data["captured_at"] = now()

        data["selector_counts"] = {
            key: {
                selector: page.locator(selector).count()
                for selector in selectors
            }
            for key, selectors in self.selectors.items()
        }

        write_json(
            folder / f"{name}_{stamp}.json",
            data
        )

        page.screenshot(
            path=str(folder / f"{name}_{stamp}.png"),
            full_page=True
        )

        print(
            f"Saved read-only DOM inspection: {folder}"
        )

    def inspect_tabs(self, page: Page) -> list[dict]:
        self.snapshot(page, "recommended-overview")

        catalog = self.tabs(page)

        for tab in catalog:
            self.select_tab(
                page,
                catalog,
                tab["number"]
            )

            self.snapshot(
                page,
                f"tab-{tab['number']}"
            )

            print(
                f"{tab['number']}: {tab['label']}"
            )

        write_json(
            self.journal.folder / "discovered_tabs.json",
            {
                "captured_at": now(),
                "url": self.config["recommended_url"],
                "tabs": catalog
            }
        )

        return catalog

    def advance(
        self,
        page: Page,
        allow_scroll: bool
    ) -> bool:

        before = self.signature(page)
        pagination = self.first(page, "pagination")

        if pagination is not None:
            next_button = self.first(
                pagination,
                "next"
            )

            if (
                next_button is not None
                and next_button.is_enabled()
                and next_button.get_attribute("disabled") is None
                and next_button.get_attribute("aria-disabled") != "true"
            ):
                next_button.click()

                if not self.wait(
                    page,
                    lambda: (
                        bool(self.cards(page))
                        and self.signature(page) != before
                    )
                ):
                    raise AutomationError(
                        "Pagination did not produce different loaded job IDs"
                    )

                return True

        if not allow_scroll:
            return False

        load_more = self.first(page, "load_more")

        if load_more is not None:
            load_more.click()
        else:
            page.evaluate(
                "() => window.scrollTo(0, document.body.scrollHeight)"
            )

        return self.wait(
            page,
            lambda: (
                bool(self.cards(page))
                and self.signature(page) != before
            )
        )

    def checkbox(self, card: Locator) -> Locator | None:
        controls = card.locator(
            "input[type=checkbox], [role=checkbox]"
        ).all()

        if len(controls) > 1:
            raise AutomationError(
                "Multiple checkboxes in one job card"
            )

        return controls[0] if controls else None

    def can_select(self, page: Page, job: Job) -> bool:
        card = self.card_for(page, job)

        if card is None:
            return False

        checkbox = self.checkbox(card)

        if checkbox is not None:
            return checkbox.is_enabled()

        return (
            self.first(card, "unchecked_icon") is not None
            or self.first(card, "checked_icon") is not None
        )

    def selected(self, card: Locator) -> bool:
        checkbox = self.checkbox(card)

        if checkbox is not None:
            if checkbox.get_attribute("role") == "checkbox":
                state = checkbox.get_attribute("aria-checked")

                if state not in {"true", "false"}:
                    raise AutomationError(
                        "Checkbox has no trustworthy checked state"
                    )

                return state == "true"

            return checkbox.is_checked()

        if self.first(card, "checked_icon") is not None:
            return True

        if self.first(card, "unchecked_icon") is not None:
            return False

        raise AutomationError(
            "Job checkbox/checked-state selector missing; "
            "inspect this card"
        )

    def set_selected(
        self,
        card: Locator,
        checked: bool
    ) -> None:

        if self.selected(card) == checked:
            return

        control = self.checkbox(card)

        if control is not None:
            if control.is_visible():
                control.set_checked(checked)
            else:
                label = control.evaluate(
                    "e => e.labels?.[0]?.getAttribute('for') || ''"
                )

                if label:
                    labels = card.locator("label").all()

                    match = [
                        item
                        for item in labels
                        if item.get_attribute("for") == label
                    ]

                    if len(match) != 1:
                        raise AutomationError(
                            "Hidden checkbox has no unique visible label"
                        )

                    match[0].click()

                else:
                    parent = control.locator(
                        "xpath=ancestor::label[1]"
                    )

                    if not parent.count():
                        raise AutomationError(
                            "Hidden checkbox has no associated label"
                        )

                    parent.click()

        else:
            icon = self.first(
                card,
                "unchecked_icon" if checked else "checked_icon"
            )

            if icon is None:
                raise AutomationError(
                    "Missing checkbox icon"
                )

            icon.click()

        if self.selected(card) != checked:
            raise AutomationError(
                "Checkbox state did not change as expected"
            )

    def selected_keys(self, page: Page) -> set[str]:
        result = set()

        for card in self.cards(page):
            has_checkbox = (
                self.checkbox(card) is not None
                or self.first(card, "checked_icon") is not None
                or self.first(card, "unchecked_icon") is not None
            )

            if not has_checkbox or not self.selected(card):
                continue

            link = self.first(card, "job_link")

            if link is not None:
                result.add(
                    job_key(
                        urljoin(
                            page.url,
                            link.get_attribute("href") or ""
                        )
                    )
                )
                continue

            identity = self.card_identity(card, page)
            url = self.resolved_card_urls.get(identity)

            if not url:
                raise AutomationError(
                    "Selected title-only job has no verified URL; "
                    "clear existing selections"
                )

            if (
                identity.startswith("card-text:")
                and card.get_attribute("data-naukri-v2-job")
                != job_key(url)
            ):
                raise AutomationError(
                    "Selected title-only card lost its verified identity"
                )

            result.add(job_key(url))

        return result

    def hide(
        self,
        page: Page,
        job: Job,
        reason: str = "",
        mismatch: str = ""
    ) -> None:
        from playwright.sync_api import Error

        page.bring_to_front()

        card = self.card_for(page, job)

        if card is None:
            raise AutomationError(
                "Job disappeared before Hide; refusing to hide another card"
            )

        marker = str(time.time_ns())

        card.evaluate(
            "(element, marker) => "
            "element.dataset.naukriV2Hide = marker",
            marker
        )

        hidden_card = page.locator(
            f'[data-naukri-v2-hide="{marker}"]'
        )

        button = self.first(hidden_card, "hide")

        if button is None:
            raise AutomationError(
                "Hide control missing on this specific card"
            )

        button.click()

        confirmed = self.wait(
            page,
            lambda: (
                not hidden_card.is_visible()
                or any(
                    item.is_visible()
                    for item in hidden_card.get_by_text(
                        re.compile(
                            r"^(?:undo|tell us why|job hidden|hidden)$",
                            re.I
                        )
                    ).all()
                )
            )
        )

        if not confirmed:
            raise AutomationError(
                "Hide click was not confirmed"
            )

        if not reason or mismatch not in {"skills", "experience"}:
            return

        try:
            # The Hide action may replace the card in the DOM.
            # Do not reuse a stale feedback element.

            def feedback_available() -> bool:
                if not hidden_card.is_visible():
                    return False

                return (
                    self.first(
                        hidden_card,
                        "hide_feedback_link"
                    ) is not None
                )

            if not self.wait(
                page,
                feedback_available,
                min(
                    self.config["action_timeout_ms"],
                    5000
                )
            ):
                return

            # Reacquire the feedback link after the Hide animation.
            feedback = self.first(
                hidden_card,
                "hide_feedback_link"
            )

            if feedback is None:
                return

            feedback.scroll_into_view_if_needed()

            # Trial action verifies clickability without clicking.
            feedback.click(
                trial=True,
                timeout=self.config["action_timeout_ms"]
            )

            # Reacquire once more after the trial.
            feedback = self.first(
                hidden_card,
                "hide_feedback_link"
            )

            if feedback is None:
                return

            feedback.click(
                timeout=self.config["action_timeout_ms"]
            )

            label = (
                "Experience"
                if mismatch == "experience"
                else "Job role"
            )

            options = hidden_card.get_by_text(
                re.compile(
                    rf"^{re.escape(label)}$",
                    re.I
                )
            )

            if not self.wait(
                page,
                lambda: any(
                    item.is_visible()
                    for item in options.all()
                )
            ):
                raise AutomationError(
                    f"Hide feedback option missing: {label}"
                )

            visible_options = [
                option
                for option in options.all()
                if option.is_visible()
            ]

            if len(visible_options) != 1:
                raise AutomationError(
                    f"Hide feedback option is ambiguous: {label}"
                )

            visible_options[0].click()

            text = self.first(
                hidden_card,
                "hide_feedback_text"
            )

            if text is not None:
                text.fill(reason)

            submit = self.first(
                hidden_card,
                "hide_feedback_submit"
            )

            if submit is None:
                raise AutomationError(
                    "Hide feedback Submit button missing"
                )

            submit.click()

            if not self.wait(
                page,
                lambda: not submit.is_visible()
            ):
                raise AutomationError(
                    "Hide feedback submission was not confirmed"
                )

        except (Error, AutomationError) as error:
            self.journal.event(
                job,
                "hide_feedback_failed",
                "Job hidden, but optional feedback failed: "
                f"{error}"
            )

    # ---------------------------------------------------------
    # APPLICATION QUESTION FIELD DETECTION
    # ---------------------------------------------------------

    def field_kind(self, field: Locator) -> str:
        """Return the logical control type, including ARIA controls."""

        role = (
            field.get_attribute("role") or ""
        ).lower()

        if role in {"radio", "checkbox"}:
            return role

        field_type = (
            field.get_attribute("type") or ""
        ).lower()

        if field_type in {"radio", "checkbox", "number", "file"}:
            return field_type

        tag = field.evaluate(
            "element => element.tagName.toLowerCase()"
        )

        if tag == "select" or role == "combobox":
            return "select"

        return "text"

    def active_fields(self, root: Locator) -> list[Locator]:
        """
        Detect native inputs and custom ARIA controls.

        Ignore controls belonging to hidden or disabled
        question containers.
        """

        result = []

        for field in root.locator(FIELDS).all():
            if not field.is_enabled():
                continue

            if field.get_attribute("readonly") is not None:
                continue

            kind = self.field_kind(field)

            visible = field.is_visible()

            if not visible and kind in {"radio", "checkbox"}:
                visible = field.evaluate("""element => {
                    const labels = [
                        ...(element.labels || [])
                    ];

                    if (labels.some(label =>
                        label.getClientRects().length > 0
                    )) {
                        return true;
                    }

                    const parentLabel =
                        element.closest('label');

                    return !!(
                        parentLabel &&
                        parentLabel.getClientRects().length > 0
                    );
                }""")

            if not visible:
                continue

            disabled_container = field.evaluate("""element =>
                !!element.closest(
                    '[disabled], [aria-disabled="true"], ' +
                    '.disabled, .is-disabled'
                )
            """)

            if disabled_container:
                continue

            result.append(field)

        return result

    def question_container(
        self,
        field: Locator
    ) -> Locator | None:
        """
        Locate the nearest meaningful question group.

        This prevents different checkbox questions from
        being grouped only because they share a name.
        """

        container = field.locator(
            "xpath=ancestor::*["
            "self::fieldset or "
            "@role='group' or "
            "@role='radiogroup' or "
            "contains(concat(' ', normalize-space(@class), ' '), "
            "' question-container ') or "
            "contains(concat(' ', normalize-space(@class), ' '), "
            "' form-group ')"
            "][1]"
        )

        return container if container.count() else None

    def field_question(
        self,
        field: Locator,
        choice: bool = False
    ) -> str:

        return field.evaluate("""(element, choice) => {
            const text = node =>
                (node?.innerText || '').trim();

            const labelled = node =>
                (node.getAttribute('aria-labelledby') || '')
                    .split(/\\s+/)
                    .map(id =>
                        text(document.getElementById(id))
                    )
                    .filter(Boolean)
                    .join(' ');

            if (!choice) {
                const label =
                    labelled(element) ||
                    element.getAttribute('aria-label') ||
                    [...(element.labels || [])]
                        .map(text)
                        .join(' ');

                if (label) return label;
            }

            const group = element.closest(
                'fieldset, [role=group], ' +
                '[role=radiogroup], ' +
                '.question-container, .form-group'
            );

            if (group) {
                const label =
                    labelled(group) ||
                    group.getAttribute('aria-label') ||
                    text(
                        group.querySelector(
                            'legend, .question, .question-label'
                        )
                    );

                if (label) return label;
            }

            return choice
                ? ''
                : (element.getAttribute('placeholder') || '');
        }""", choice).strip()

    def option_label(self, field: Locator) -> str:
        """
        Resolve the displayed option label.

        Supports:
        - Native label elements
        - aria-label
        - aria-labelledby
        - Custom ARIA radio/checkbox elements
        - Simple styled option wrappers
        """

        return field.evaluate("""element => {
            const text = node =>
                (node?.innerText || '').trim();

            const labelledBy =
                (element.getAttribute('aria-labelledby') || '')
                    .split(/\\s+/)
                    .map(id =>
                        text(document.getElementById(id))
                    )
                    .filter(Boolean)
                    .join(' ');

            if (labelledBy) return labelledBy;

            const labels = [
                ...(element.labels || [])
            ]
                .map(text)
                .filter(Boolean);

            if (labels.length) {
                return labels.join(' ');
            }

            const ariaLabel =
                element.getAttribute('aria-label');

            if (ariaLabel) return ariaLabel.trim();

            const ownText = text(element);

            if (ownText) return ownText;

            const parentLabel =
                element.closest('label');

            if (parentLabel) {
                const value = text(parentLabel);
                if (value) return value;
            }

            const parent = element.parentElement;

            if (parent) {
                const siblings = [
                    ...parent.children
                ].filter(node =>
                    node !== element &&
                    !node.matches(
                        'input, [role=radio], [role=checkbox]'
                    )
                );

                const values = siblings
                    .map(text)
                    .filter(Boolean);

                if (values.length === 1) {
                    return values[0];
                }
            }

            return element.value || '';
        }""").strip()
    
    def check_option(
        self,
        field: Locator,
        checked: bool,
        root: Locator | None = None
    ) -> None:
        """Select and verify a native or custom radio/checkbox."""

        if self.choice_checked(field) == checked:
            return

        if not field.is_enabled():
            raise AutomationError("Answer choice is disabled")

        field.page.bring_to_front()

        label = None

        wrapping = field.locator("xpath=ancestor::label[1]")

        if wrapping.count() and wrapping.is_visible():
            label = wrapping

        else:
            identifier = field.get_attribute("id")

            scopes = [field.locator("xpath=..")]

            if root is not None:
                scopes.append(root)

            for scope in scopes:
                matches = [
                    item
                    for item in scope.locator("label").all()
                    if identifier
                    and item.get_attribute("for") == identifier
                    and item.is_visible()
                ]

                if len(matches) == 1:
                    label = matches[0]
                    break

        if label is not None:
            label.scroll_into_view_if_needed()
            label.click()

        elif field.is_visible():
            role = (field.get_attribute("role") or "").lower()

            if role in {"radio", "checkbox"}:
                field.scroll_into_view_if_needed()
                field.click()

            else:
                field.focus()

                focused = field.evaluate(
                    "element => document.activeElement === element"
                )

                if not focused:
                    raise AutomationError(
                        "Answer choice could not receive focus"
                    )

                field.press("Space")

        else:
            raise AutomationError(
                "Hidden answer choice has no visible associated label"
            )

        verified = self.wait(
            field.page,
            lambda: self.choice_checked(field) == checked,
            self.config["action_timeout_ms"]
        )

        if not verified:
            raise AutomationError(
                "Radio/checkbox state failed verification"
            )

    def choice_checked(self, field: Locator) -> bool:
        """Read checked state without modifying the DOM."""

        role = (
            field.get_attribute("role") or ""
        ).lower()

        if role in {"radio", "checkbox"}:
            state = field.get_attribute("aria-checked")

            if state in {"true", "false"}:
                return state == "true"

            tag = field.evaluate(
                "element => element.tagName.toLowerCase()"
            )

            if tag != "input":
                raise AutomationError(
                    "Custom answer choice has no trustworthy "
                    "aria-checked state"
                )

        return field.is_checked()

    # def choice_group(
    #     self,
    #     field: Locator,
    #     fields: list[Locator]
    # ) -> list[Locator]:
    #     """
    #     Identify choices belonging to one question.

    #     Prefer a shared question container. Fall back
    #     to a native input name only when unambiguous.
    #     """

    #     kind = self.field_kind(field)
    #     container = self.question_container(field)

    #     if container is not None:
    #         group = [
    #             item
    #             for item in fields
    #             if self.field_kind(item) == kind
    #             and item.evaluate(
    #                 """(element, selector) => {
    #                     const parent = element.closest(
    #                         'fieldset, [role=group], ' +
    #                         '[role=radiogroup], ' +
    #                         '.question-container, .form-group'
    #                     );
    #                     return parent === document.querySelector(
    #                         selector
    #                     );
    #                 }""",
    #                 ".__unused_selector__"
    #             ) is True
    #         ]

    #         # Use DOM identity rather than matching CSS classes.
    #         group = [
    #             item
    #             for item in fields
    #             if self.field_kind(item) == kind
    #             and item.evaluate(
    #                 """element => element.closest(
    #                     'fieldset, [role=group], ' +
    #                     '[role=radiogroup], ' +
    #                     '.question-container, .form-group'
    #                 )"""
    #             ) == container.evaluate(
    #                 "element => element"
    #             )
    #         ]

    #         if group:
    #             return group

    #     name = field.get_attribute("name") or ""

    #     if name:
    #         group = [
    #             item
    #             for item in fields
    #             if self.field_kind(item) == kind
    #             and item.get_attribute("name") == name
    #         ]

    #         if group:
    #             return group

    #     # A single unnamed group is acceptable only if
    #     # no other same-type question is present.
    #     same_kind = [
    #         item
    #         for item in fields
    #         if self.field_kind(item) == kind
    #     ]

    #     if same_kind:
    #         return same_kind

    #     return [field]

   
    def choice_group(
        self,
        field: Locator,
        fields: list[Locator]
    ) -> list[Locator]:
        """Group choices by their actual question container."""

        kind = self.field_kind(field)

        group_selector = (
            "fieldset, [role='group'], [role='radiogroup'], "
            ".question-container, .form-group"
        )

        # Compare DOM nodes inside one browser evaluation.
        # Never compare serialized DOM elements in Python.
        members = []

        for item in fields:
            if self.field_kind(item) != kind:
                continue

            same_group = field.evaluate(
                """(element, other) => {
                    const selector =
                        "fieldset, [role='group'], [role='radiogroup'], " +
                        ".question-container, .form-group";
                    const parent = element.closest(selector);
                    return !!parent && parent.contains(other);
                }""",
                item.element_handle()
            )

            if same_group:
                members.append(item)

        if members:
            return members

        name = field.get_attribute("name") or ""

        if name:
            return [
                item for item in fields
                if self.field_kind(item) == kind
                and item.get_attribute("name") == name
            ]

        same_kind = [
            item for item in fields
            if self.field_kind(item) == kind
        ]

        if len(same_kind) == 1:
            return same_kind

        raise AutomationError(
            "Unnamed choices cannot be associated with "
            "a unique question group"
        )

    # ---------------------------------------------------------
    # SAVE / SUBMIT CONTROL READINESS
    # ---------------------------------------------------------

    def control_ready(self, control: Locator) -> bool:
        if not control.is_visible() or not control.is_enabled():
            return False

        return control.evaluate("""element => {
            if (element.closest(
                '[disabled], [aria-disabled="true"], ' +
                '.disabled, .is-disabled'
            )) {
                return false;
            }

            const style = getComputedStyle(element);

            return (
                style.pointerEvents !== 'none'
                && style.visibility !== 'hidden'
            );
        }""")

    def available_options(
        self,
        elements: list[Locator]
    ) -> tuple[list[str], list[int]]:

        labels = []
        indices = []

        placeholders = {
            "select",
            "choose",
            "select option",
            "select an option",
            "choose an option",
            "please select",
            "select answer"
        }

        for index, option in enumerate(elements):
            label = option.inner_text().strip()

            if (
                option.is_enabled()
                and option.get_attribute("value") != ""
                and label
                and normalize(label) not in placeholders
            ):
                labels.append(label)
                indices.append(index)

        return labels, indices

    # ---------------------------------------------------------
    # APPLICATION ANSWER HANDLING
    # ---------------------------------------------------------

    def answer(
        self,
        page: Page,
        root: Locator,
        job: Job,
        chat_question: str = ""
    ) -> None:

        page.bring_to_front()

        fields = self.active_fields(root)

        if not fields:
            raise AutomationError(
                "No actionable question fields found"
            )

        # A chatbot can retain controls from earlier messages.
        # Prefer controls associated with the current question.
        if chat_question:
            current_fields = [
                field
                for field in fields
                if (
                    normalize(
                        self.field_question(
                            field,
                            self.field_kind(field)
                            in {"radio", "checkbox"}
                        )
                    ) == normalize(chat_question)
                )
            ]

            if current_fields:
                fields = current_fields

            else:
                # When the current question is presented separately
                # from its controls, use the last active group.
                last_field = fields[-1]
                kind = self.field_kind(last_field)

                if kind in {"radio", "checkbox"}:
                    fields = self.choice_group(
                        last_field,
                        fields
                    )
                else:
                    fields = [last_field]

        handled = set()

        for field in fields:
            kind = self.field_kind(field)

            tag = field.evaluate(
                "element => element.tagName.toLowerCase()"
            )

            if kind == "file":
                raise AutomationError(
                    "File upload requires manual handling"
                )

            group = [field]
            options: list[str] = []
            option_indices: list[int] = []
            listbox: Locator | None = None

            if kind in {"radio", "checkbox"}:
                group = self.choice_group(
                    field,
                    fields
                )

                # Avoid processing the same group twice.
                group_ids = tuple(
                    item.get_attribute("id")
                    or item.get_attribute("name")
                    or self.option_label(item)
                    for item in group
                )

                group_key = (kind, group_ids)

                if group_key in handled:
                    continue

                handled.add(group_key)

                options = [
                    self.option_label(item)
                    for item in group
                ]

                if any(not option for option in options):
                    raise AutomationError(
                        "One or more answer choices have "
                        "no readable label"
                    )

            elif tag == "select":
                kind = "select"

                options, option_indices = (
                    self.available_options(
                        field.locator("option").all()
                    )
                )

            elif field.get_attribute("role") == "combobox":
                kind = "select"

                field.click()

                listbox_id = field.get_attribute(
                    "aria-controls"
                )

                if not listbox_id:
                    raise AutomationError(
                        "Custom combobox has no associated listbox"
                    )

                associated = [
                    item
                    for item in page.get_by_role("listbox").all()
                    if (
                        item.get_attribute("id") == listbox_id
                        and item.is_visible()
                    )
                ]

                if len(associated) != 1:
                    raise AutomationError(
                        "Custom combobox listbox "
                        "is missing or ambiguous"
                    )

                listbox = associated[0]

                options, option_indices = (
                    self.available_options(
                        listbox.get_by_role("option").all()
                    )
                )

           
            question = chat_question.strip()

            if not question:
                messages = root.locator(
                    ", ".join(self.selectors["chat_question"])
                )

                ignored_messages = (
                    "thank you for showing interest",
                    "kindly answer all the recruiter's questions",
                    "successfully apply for the job",
                    "welcome to"
                )

                valid_messages = [
                    message.inner_text().strip()
                    for message in messages.all()
                    if message.is_visible()
                    and message.inner_text().strip()
                    and not any(
                        ignored in message.inner_text().casefold()
                        for ignored in ignored_messages
                    )
                ]

                if valid_messages:
                    question = valid_messages[-1]


            if not question:
                question = self.field_question(
                    field,
                    kind in {"radio", "checkbox"}
                )

            if (
                not question
                or normalize(question) in {
                    "type message here",
                    "type here",
                    "enter answer"
                }
            ):
                raise AutomationError(
                    "Question label missing; "
                    "refusing to guess from unrelated text"
                )

            kind = answer_kind(question, kind)

            answer, source = self.qa.resolve(
                question,
                kind,
                options,
                job.url
            )

            origin = (
                "UNRESOLVED (question saved)"
                if answer is None
                else (
                    "MASTER"
                    if source == "master"
                    else "DEFAULT (question saved)"
                )
            )

            self.journal.event(
                job,
                "question",
                (
                    f"{origin}: {source}; "
                    f"Question: {question}; "
                    f"Answer: {answer}"
                ),
                question=question,
                answer=answer,
                answer_source=source,
                options=options
            )

            
            if answer is None:
                self.journal.event(
                    job,
                    "question_unanswered",
                    f"No configured answer for: {question}",
                    question=question,
                    answer_source=source,
                    options=options
                )

                raise AutomationError(
                    "UNANSWERED_QUESTION: "
                    f"{question!r} ({source})"
                )


            # -------------------------------------------------
            # RADIO / MULTIPLE CHECKBOXES
            # -------------------------------------------------

            if kind in {"radio", "checkbox"}:
                selected = choose_options(
                    answer,
                    options,
                    multiple=(kind == "checkbox")
                )

                for option_index, option in enumerate(group):
                    should_check = option_index in selected

                    if kind == "checkbox":
                        self.check_option(
                            option,
                            should_check,
                            root
                        )

                    elif should_check:
                        self.check_option(
                            option,
                            True,
                            root
                        )

                # Verify all selected choices after interaction.
                for option_index, option in enumerate(group):
                    actual = self.choice_checked(option)
                    expected = option_index in selected

                    if kind == "checkbox" and actual != expected:
                        raise AutomationError(
                            "Multiple checkbox verification failed "
                            f"for option: {options[option_index]}"
                        )

                    if kind == "radio" and expected and not actual:
                        raise AutomationError(
                            "Radio verification failed "
                            f"for option: {options[option_index]}"
                        )

            # -------------------------------------------------
            # NATIVE SELECT
            # -------------------------------------------------

            elif kind == "select" and tag == "select":
                multiple = (
                    field.get_attribute("multiple")
                    is not None
                )

                selected = choose_options(
                    answer,
                    options,
                    multiple
                )

                field.select_option(
                    index=[
                        option_indices[index]
                        for index in selected
                    ]
                )

            # -------------------------------------------------
            # CUSTOM SELECT
            # -------------------------------------------------

            elif kind == "select":
                if listbox is None:
                    raise AutomationError(
                        "Custom select has no associated listbox"
                    )

                multiple = (
                    listbox.get_attribute(
                        "aria-multiselectable"
                    ) == "true"
                )

                selected = choose_options(
                    answer,
                    options,
                    multiple
                )

                for option_index in selected:
                    listbox.get_by_role("option").nth(
                        option_indices[option_index]
                    ).click()

                if multiple:
                    field.press("Escape")

            # -------------------------------------------------
            # TEXT / NUMBER / CONTENTEDITABLE
            # -------------------------------------------------

            else:
                value = (
                    ", ".join(answer)
                    if isinstance(answer, list)
                    else str(answer)
                )

                if (
                    kind == "number"
                    and not re.fullmatch(
                        r"\d+(?:\.\d+)?",
                        value.strip()
                    )
                ):
                    raise AutomationError(
                        "Configured numeric answer is invalid "
                        f"for {question!r}"
                    )

                field.scroll_into_view_if_needed()
                field.fill(value)

                if tag == "input":
                    valid = field.evaluate(
                        "element => element.checkValidity()"
                    )

                    if not valid:
                        raise AutomationError(
                            "Configured answer fails field "
                            f"validation: {question!r}"
                        )

                # Verify text entry.
                if tag in {"input", "textarea"}:
                    actual = field.input_value()
                else:
                    actual = field.inner_text()

                if actual.strip() != value.strip():
                    raise AutomationError(
                        "Text entry verification failed "
                        f"for question: {question}"
                    )

            self.journal.event(
                job,
                "answer_filled",
                f"Answer selected/entered for: {question}",
                question=question,
                answer=answer
            )

            if chat_question:
                # One current chatbot question per iteration.
                break


    # ---------------------------------------------------------
    # QUESTION STATE
    # ---------------------------------------------------------

    def question_state(self, root: Locator) -> tuple:
        """Read the current Naukri chatbot question and controls."""

        messages = root.locator(
            ", ".join(self.selectors["chat_question"])
        )

        ignored_messages = (
            "thank you for showing interest",
            "kindly answer all the recruiter's questions",
            "successfully apply for the job",
            "welcome to"
        )

        visible_messages = [
            message.inner_text().strip()
            for message in messages.all()
            if message.is_visible()
            and message.inner_text().strip()
        ]

        questions = [
            message
            for message in visible_messages
            if not any(
                ignored in message.casefold()
                for ignored in ignored_messages
            )
        ]

        question = questions[-1] if questions else ""

        fields = self.active_fields(root)

        identity = tuple(
            (
                field.get_attribute("name"),
                field.get_attribute("id"),
                self.field_kind(field),
                (
                    ""
                    if question
                    else self.field_question(
                        field,
                        self.field_kind(field)
                        in {"radio", "checkbox"}
                    )
                )
            )
            for field in fields
        )

        submit = (
            self.first(root, "form_submit")
            if not fields
            else None
        )

        return (
            question,
            len(visible_messages),
            identity,
            (
                submit.inner_text().strip()
                if submit is not None
                else ""
            )
        )


    # ---------------------------------------------------------
    # APPLICATION FLOW
    # ---------------------------------------------------------

    def application_flow(
        self,
        page: Page,
        job: Job,
        allow_global_success: bool = True
    ) -> bool:

        from playwright.sync_api import (
            Error,
            TimeoutError as PlaywrightTimeoutError
        )

        previous = None

        for _ in range(self.config["max_questions"]):

            def ready() -> bool:
                if (
                    allow_global_success
                    and self.applied(page, job)
                ):
                    return True

                root = self.first(
                    page,
                    "application_root"
                )

                try:
                    if root is None:
                        return False

                    fields = self.active_fields(root)

                    submit = (
                        self.first(root, "form_submit")
                        if not fields
                        else None
                    )

                    actionable = (
                        bool(fields)
                        or (
                            submit is not None
                            and self.control_ready(submit)
                        )
                    )

                    return (
                        actionable
                        and self.question_state(root) != previous
                    )

                except PlaywrightTimeoutError:
                    if (
                        allow_global_success
                        and self.applied(page, job)
                    ):
                        return True

                    raise

            try:
                if not self.wait(page, ready):
                    root = self.first(
                        page,
                        "application_root"
                    )

                    if root is not None:
                        errors = [
                            item.inner_text()
                            for item in self.visible(
                                root,
                                "application_error"
                            )
                        ]

                        self.journal.event(
                            job,
                            "application_blocked",
                            "No new question or verified completion",
                            validation_messages=errors
                        )

                    return False

                if (
                    allow_global_success
                    and self.applied(page, job)
                ):
                    return True

                root = self.first(
                    page,
                    "application_root"
                )

                if root is None:
                    continue

                
                fingerprint = self.question_state(root)
                question = fingerprint[0]
                fields = self.active_fields(root)

                chatbot_count = root.locator(
                    "._chatBotContainer, .chatbot_Drawer, .chatbot_MessageContainer"
                ).count()
                chatbot = (chatbot_count > 0) if isinstance(chatbot_count, int) else False

                if chatbot and fields and not question:
                    self.journal.event(
                        job,
                        "question_waiting",
                        "Waiting for the actual recruiter question"
                    )

                    appeared = self.wait(
                        page,
                        lambda: bool(
                            self.question_state(
                                self.first(page, "application_root")
                            )[0]
                        ),
                        self.config["result_timeout_ms"]
                    )

                    if not appeared:
                        raise AutomationError(
                            "Recruiter question did not appear "
                            "before timeout"
                        )

                    continue

                if fields:
                    self.answer(
                        page,
                        root,
                        job,
                        question
                    )


                control_name = (
                    "chat_send"
                    if fields and question
                    else "form_submit"
                )

                def question_advanced(
                    current_root: Locator
                ) -> bool:

                    state = self.question_state(
                        current_root
                    )

                    if question:
                        return (
                            state[:2] != fingerprint[:2]
                        )

                    return state != fingerprint

                def answer_ready() -> bool:
                    if (
                        allow_global_success
                        and self.applied(page, job)
                    ):
                        return True

                    current_root = self.first(
                        page,
                        "application_root"
                    )

                    if current_root is None:
                        return False

                    if question_advanced(current_root):
                        return True

                    current_control = self.first(
                        current_root,
                        control_name
                    )

                    return (
                        current_control is not None
                        and self.control_ready(
                            current_control
                        )
                    )

                if not self.wait(
                    page,
                    answer_ready
                ):
                    current_root = self.first(
                        page,
                        "application_root"
                    )

                    errors = (
                        [
                            item.inner_text()
                            for item in self.visible(
                                current_root,
                                "application_error"
                            )
                        ]
                        if current_root is not None
                        else []
                    )

                    raise AutomationError(
                        "Answer entered, but Save/Submit "
                        "did not become enabled. "
                        f"Validation: {errors}"
                    )

                if (
                    allow_global_success
                    and self.applied(page, job)
                ):
                    return True

                root = self.first(
                    page,
                    "application_root"
                )

                if root is None:
                    previous = fingerprint
                    continue

                if question_advanced(root):
                    previous = fingerprint

                    self.journal.event(
                        job,
                        "question_advanced",
                        "The site advanced after entering "
                        "the answer; reading the next question"
                    )

                    continue

                control = self.first(
                    root,
                    control_name
                )

                if (
                    control is None
                    or not self.control_ready(control)
                ):
                    raise AutomationError(
                        "Save/Submit became unavailable "
                        "before it could be clicked"
                    )

                status = (
                    "answer_submitting"
                    if fields
                    else "form_submitting"
                )

                self.journal.event(
                    job,
                    status,
                    (
                        f"{control.inner_text().strip()} "
                        "is enabled; submitting "
                        "the current answer/form"
                    )
                )

                # Prevent accidental duplicate submissions.
                previous = fingerprint

                self.click_application_control(
                    page,
                    job,
                    control
                )

            except Error as error:
                if (
                    not is_navigation_error(error)
                    or page.is_closed()
                ):
                    raise

                self.journal.event(
                    job,
                    "application_navigation",
                    "Page changed while reading application "
                    "state; reacquiring the new document"
                )

                page.wait_for_load_state(
                    "domcontentloaded",
                    timeout=self.config[
                        "navigation_timeout_ms"
                    ]
                )

        if (
            allow_global_success
            and self.wait(
                page,
                lambda: self.applied(page, job)
            )
        ):
            return True

        raise AutomationError(
            "Question limit reached; "
            "application is not marked successful"
        )
