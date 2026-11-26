# Naukri automation v2


Two Python workflows, isolated from the old scripts. Python 3.10+ and Playwright
are required. All browser profiles, configuration changes and generated records
stay in this folder. The old Q&A file is only read once for import; the old
scripts, browser profiles and applied cache are not changed.


## What changed after reviewing the old code


- The old recommended scripts accepted unknown experience and rejected a job
  whenever Python, React, Node.js or DevOps appeared anywhere in its card. The
  replacement reads each actual job description and its Keyskills badge.
- Whole-word matching prevents `JavaScript` from satisfying `Java`. Spring Boot,
  Springboot and Spring-Boot are supported by the supplied keywords.
- No resume similarity score, whole-page text fallback, broad `div[class*=tuple]`
  extraction, arbitrary first radio choice, or "3 years in every technology"
  answer is used.
- Blank newly collected questions do not override existing answered variations.
  Current/expected salary and Java/JavaScript are never fuzzy-matched together.
- A click, missing popup, generic "thank you", or redirect is not proof of an
  application. Bulk submissions are verified separately on each job's page.
- Batches continue after the first five. Job identity is checked again after
  hiding/re-rendering cards; indexes and stale element handles are not reused.
- The old logs include clickable `p.title` cards without anchor links, and the
  checked icon `naukicon-ot-Checked`. Both are handled: title-only cards are opened
  read-only to resolve their job URL, then safely re-identified on the listing.
- Linked job cards are read in one DOM snapshot, keeping URLs and metadata
  together even if the site replaces or reorders the list while it loads.


## Setup


The project uses its own `.venv` (Python 3.12, Windows 64-bit). No global Python
packages need to be changed. From PowerShell:


```powershell
Set-Location 'C:\Users\2529944\Desktop\Chrome Extension\naukri_v2'
py -3.12 -m venv .venv
```


For **offline installation**, put this compatible set of wheel files in
`wheelhouse`:


| Official download page | Exact wheel filename |
|---|---|
| [Playwright 1.51.0](https://pypi.org/project/playwright/1.51.0/#files) | `playwright-1.51.0-py3-none-win_amd64.whl` |
| [pyee 12.1.1](https://pypi.org/project/pyee/12.1.1/#files) | `pyee-12.1.1-py3-none-any.whl` |
| [greenlet 3.1.1](https://pypi.org/project/greenlet/3.1.1/#files) | `greenlet-3.1.1-cp312-cp312-win_amd64.whl` |
| [typing_extensions 4.12.2](https://pypi.org/project/typing-extensions/4.12.2/#files) | `typing_extensions-4.12.2-py3-none-any.whl` |


The Greenlet wheel must say **cp312**, not cp313. Do not rename an incompatible
wheel. The other three wheels are not tied to a specific CPython minor version.


```powershell
.\.venv\Scripts\python.exe -m pip install --no-index --find-links .\wheelhouse -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```


On a network where PyPI certificate validation works, online installation is
also possible:


```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```


Do not disable TLS verification or add `--trusted-host` to work around certificate
errors. Use the offline wheels or your organization's approved CA configuration.


If Playwright Chromium cannot launch, the scripts try
`C:\Temp\chrome-win64\chrome.exe`, which was found on this machine. You can set
`browser_executable` in [config.json](config.json) to explicitly select it instead.
With that existing executable, no additional Chromium download is required.
Alternatively, on a working network:


```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```


The new batch launchers use the active `VIRTUAL_ENV`, or this folder's `.venv`
when no environment is active. They never silently choose the old Python 3.10
installation. Either activate the project environment once in your terminal:


```powershell
.\.venv\Scripts\Activate.ps1
python -c "import sys; print(sys.executable)"
```


Or replace `python` with `.\.venv\Scripts\python.exe` in every command below.
Calling that executable directly needs no PowerShell activation-policy change.
Run these commands in your normal PowerShell or VS Code integrated terminal to
see Chromium on your desktop, or double-click the supplied batch launchers.
The automation launches Chromium with `headless=False`; only the offline browser
tests run headless. A restricted agent shell can hang before Chromium starts
when Python creates its local event-loop sockets; that is not the same as
running from your visible terminal.


A separate `.browser-profile` preserves your login between runs. On the first
authenticated run, complete login manually in Chromium within the configured
timeout. No passwords, OTPs, cookies or credentials are extracted from the old
profiles. CAPTCHA/security controls are not bypassed.


## First configure your profile


Edit [config.json](config.json):


| Setting | Meaning |
|---|---|
| `matching_policy` | `apply_or_hide` uses Keyskills first with no matching review queue; `strict` restores the older keyword-only review policy |
| `skills` | Any one whole keyword/phrase qualifies when the Keyskills badge is unavailable |
| `company_blacklist` | Skip listed companies in both workflows, single-job mode, external links and bulk applications |
| `experience.years`, `experience.months` | Defaults to **3 years, 3 months**, i.e. 3.25 mathematical years |
| `experience.respect_maximum` | Respect the advertised upper bound, default `true` |
| `search_url` | Paste the exact Naukri search URL with your preferred filters |
| `recommended_url` | Your recommended-jobs URL |
| `recommended_tabs` | Default tab numbers, in execution order; discover them first |
| `recommended_apply_mode` | `individual` (current setting) clicks each matching job's Apply immediately; `batch` enables checkbox batches of five |
| `hide_mismatches` | Hide rejected jobs in live recommended runs, including blacklisted/unavailable jobs under `apply_or_hide` |
| `submit_partial_batch` | Submit a final batch smaller than five at each page/feed boundary |
| `check_experience_in_search` | Also validate experience in script 1, default `true` |
| `max_jobs`, `max_pages`, `max_scroll_rounds` | Explicit safety limits; reaching one is reported |


The skill list includes the supplied resume's Java/backend, frontend, database,
cloud/DevOps, tooling, fundamentals and Gen-AI skills, including Python, RAG, LLM,
chunking, vector databases/search, GitHub Copilot, Claude and ChatGPT.
`chuking` in the resume is represented as `chunking`. Common spellings such as
REST API/APIs, PostgreSQL/Postgres, DSA/data structures and LLD/low level design
are included. With no recognized Keyskills badge, **any single keyword is enough
for the skill check**, even a broad keyword like Git or SQL; the company blacklist
and experience checks still apply.
Edit `skills` to narrow matches if that produces too many unrelated roles.
The resume itself is not modified or reread automatically; edit the configuration
when you change skills.


"3.3" is interpreted here as 3 years 3 months, not the decimal number 3.3.
Change the separate year/month values if you meant something else.


For the supplied profile:


- `2-5`, `3-5`, `3+`, or a minimum of `3 years`: eligible.
- `4-6`, `5+`, `3.5-5`: not eligible.
- `2-3`: not eligible while `respect_maximum` is true; 3 years 3 months exceeds
  a strict maximum of 3 years. Set it to false if you want to check minimums only.
- An unbounded single value such as `3 years` is interpreted as a minimum.
- Under `apply_or_hide`, a missing/unparseable experience field does not block a
  positive skill match. Parsed detail-page experience takes priority over the
  card. Explicit incompatible or ambiguous JD experience requirements are
  skipped/hidden, not queued for review.
- Without a positive Keyskills badge, missing description/no keyword match is
  skipped (hidden in live recommended mode).


These are deterministic text rules, not semantic guarantees of role relevance.
Inspect the dry-run decisions before enabling live actions.


### Keyskills and apply-or-hide policy


The supplied configuration uses `"matching_policy": "apply_or_hide"` in both
scripts:


1. Read only the score row with a direct `<span>Keyskills</span>` label.
2. `i.ni-icon-check_circle` in **that same row** is a positive skills match.
3. `i.ni-icon-crossMatchscore` (also accepting the `corssMatchscore` spelling)
   means skip/hide, even if a description keyword matches.
4. If that badge is missing/unrecognized, match any configured description
   keyword. Conflicting check/cross badges are skipped/hidden.
5. Apply the company blacklist and experience exclusions, then apply/select
   eligible jobs. An unavailable listing or job with no usable application
   control is skipped/hidden rather than queued for review.


The Early Applicant, Location and Work Experience icons do not substitute for
the **Keyskills** icon. A cross on Early Applicant does not reject a Keyskills
check. A Keyskills check can qualify even if the description is unavailable.


This removes *matching* review decisions; it does not invent a successful
submission. Network/browser read errors are failures. Login/security challenges
stop the run without hiding jobs. A failed or unconfirmed application remains
held against duplicate submission and is counted under **Failed/unconfirmed**.
Unknown required Q&A still needs a truthful configured answer/default.


Set `matching_policy` to `strict` to restore keyword-only matching and the
previous review behavior for missing/conflicting data. Configuration files
without this setting default to `strict` for backward compatibility.


### Company blacklist (shared by both scripts)


The supplied configuration excludes:


```json
"company_blacklist": ["Infosys", "Tata Consultancy Services", "TCS"]
```


Add/remove names in [config.json](config.json) and restart the script. `[]`
disables the filter. Matching ignores case, spacing and punctuation and uses
whole phrases in the **company name only**: `Infosys` also blocks `Infosys Ltd.`
and `Infosys BPM`, but not `NotInfosys`. `TCS` is listed explicitly as an alias;
abbreviations are not inferred. Mentions in job titles/descriptions alone do not
block other employers.


The company is checked on the card when available and again after reading job
details. The same filter guards checkbox selection and bulk submission.
In `apply_or_hide` mode, blacklisted jobs and jobs with an unavailable company
name are skipped/hidden when live recommended hiding is enabled. In `strict`
mode, blacklisted jobs are skipped without hiding and missing names are kept for
review. Neither mode applies to a known blacklisted company.


### Reading terminal results


Matching is not submission. Both scripts print explicit progress/outcome labels:


| Log label | Meaning |
|---|---|
| `MATCHED (NOT APPLIED)` | Skills/experience passed; no submission yet |
| `APPLYING (NOT CONFIRMED)` | About to click Apply; not a success record |
| `APPLY CLICKED - AWAITING CONFIRMATION` | Click completed; questions/result still being checked |
| `APPLIED SUCCESSFULLY` | The site positively confirmed this specific job's application |
| `SKIPPED (NOT APPLIED)` | Did not match the requirements |
| `SKIPPED - BLACKLISTED COMPANY` | Excluded employer; no application; followed by Hide in live `apply_or_hide` recommended runs |
| `SKIPPED - KEPT FOR REVIEW (NOT APPLIED)` | Only in `strict` mode: missing/ambiguous details or Apply control |
| `APPLICATION FAILED / UNCONFIRMED` | An application was attempted, but success is unconfirmed; verify manually before retrying |
| `FAILED - COULD NOT READ JOB` | Browser/network/access failure, not a matching review decision |
| `NAVIGATION - WAITING FOR APPLICATION RESULT` | Apply/Submit caused navigation; re-reading the new document without clicking again |
| `CHECKING APPLICATION STATUS (NO RESUBMISSION)` | Opening the original job read-only to verify an uncertain result |
| `SKIPPED - ALREADY APPLIED` / `SKIPPED - EXISTING RECORD` | Duplicate attempt avoided; not a new successful application |
| `SELECTED FOR BATCH (NOT APPLIED)` | Checkbox selected, but no confirmed submission yet |
| `ANSWER RESOLVED` | Master/default answer found; not necessarily entered yet |
| `ANSWER SELECTED / ENTERED` | Radio/checkbox state verified or text entered |
| `SAVING ANSWER` | Save is enabled; submitting the current answer before waiting for the next question |
| `COMPANY LINK SAVED (NOT APPLIED)` | External destination/source saved for manual use |
| `DRY RUN - ... (NOT APPLIED)` | Preview only; no application submitted |


A successful click or a matching job never prints `APPLIED SUCCESSFULLY` by
itself. Bulk applications are confirmed separately for each job. Machine-readable
events retain their status codes; matching now uses `matched` rather than the
misleading `apply`. Confirmed applications alone enter the daily applied report.
Each event also prints `Job #N` and the search/tab name. Numbers identify unique
job URLs/IDs within this run, so a duplicate in another tab keeps its original
number.


After Apply/Submit, Naukri may navigate before the popup/result is read.
Playwright's `Execution context was destroyed` error is treated as a transient
document change: wait for `domcontentloaded`, reacquire locators, and continue
checking the result. Only these specific navigation errors are retried; invalid
selectors, closed browsers, authentication failures and other errors are not
silently ignored. Apply and Submit clicks are never automatically repeated.


If the application page still cannot confirm success, the script opens the
original job in another tab **read-only** and waits for its Applied status.
Once confirmed, it records success and advances to the next job. A navigation
or URL change alone is never counted as a successful application. Genuine
unconfirmed outcomes still stop the current live run to avoid duplicates.


## Script 1: search results


```powershell
python search_jobs.py --inspect
python search_jobs.py --dry-run --max-jobs 20
python search_jobs.py --apply
```


Or double-click [run_search.bat](run_search.bat) for a dry run. From a terminal,
`.\run_search.bat --apply` enables live execution.


The script opens Naukri, visits `search_url`, reads jobs one at a time in separate
tabs, and uses the visible Next-page control until exhaustion or a configured
limit. It detects repeated pages.


**Search never waits for five jobs or selects batch checkboxes.** In live mode,
each matching job is applied to immediately, all popup questions are completed,
and submission is verified before moving to the next job. If submission cannot
be verified, the script stops with an explicit failure instead of proceeding as if successful.
Only [recommended_jobs.py](recommended_jobs.py) can optionally batch jobs when
`recommended_apply_mode` is set to `batch`.
The startup banner identifies `SEARCH MODE` or `RECOMMENDED MODE`.


Debug one job with:


```powershell
python search_jobs.py --single-job-url "https://www.naukri.com/job-listings-..." --dry-run
```


For matching company-site jobs, an exposed company URL is saved without
clicking. If the destination is only available after a button click, a dry run
records the Naukri source as **unresolved**. Live mode opens that company link,
records the destination and closes the extra tab; it does not fill or submit any
company-site form.


## Script 2: recommended jobs


First run:


```powershell
python recommended_jobs.py --inspect
```


Or double-click [inspect_recommended.bat](inspect_recommended.bat).


This authenticates manually if necessary, reads the actual tab labels in DOM
order, visits each discovered tab, and saves:


- `output\discovered_tabs.json`: actual number-to-label mapping.
- `output\inspection\*.json`: rendered screen text, DOM tag/class/id/role
  structure and selector match counts.
- `output\inspection\*.png`: local screenshots.


It does **not** click Apply, Hide, job checkboxes or question submission controls.
Inspect the generated tab mapping; do not assume "Preferences" is always tab 4.


Then:


```powershell
python recommended_jobs.py --tabs 1,2 --dry-run --max-jobs 20
python recommended_jobs.py --tabs 1,2 --apply
```


Without `--tabs`, `recommended_tabs` from the configuration is used. Duplicated
numbers are removed without changing order. Invalid numbers or a changed tab
order stop the run and require another inspection. A dry run may discover tabs
automatically; a live run requires an existing inspection catalog.
Your current configuration selects `[1, 2, 3, 4]`; this selection is preserved.
Each tab, including all its applications, finishes before the next. Your saved catalog
maps these to **Handpicked for you**, **Applies**, **Preferences**, then
**You might like**. To run only the first two, use `--tabs 1,2`.


With the current **`recommended_apply_mode: "individual"`**, each tab is
processed as follows:


1. Read the current job and decide whether it matches.
2. Bring its detail tab to the foreground and click the current job's **Apply**
   button immediately. Do not select a checkbox or wait for five jobs.
3. If a popup appears, fill its questions, save each chatbot answer or submit the
   form, and click a final submit-only screen when present.
4. If there is no popup, wait for the job's explicit Applied/submission
   confirmation.
5. Log `APPLIED SUCCESSFULLY` only after that confirmation, then move to the next
   job. Unknown outcomes remain failed/unconfirmed, never fabricated success.


To restore the older recommended checkbox workflow, set
`recommended_apply_mode` to `batch`. In that mode the script:


1. Opens every new job's actual description in a separate tab.
2. Skips already-applied/held jobs; rejects/hides according to the matching policy.
3. Checks eligible jobs, verifying the checkbox changed state. A selectable
   recommended card does **not** require a detail-page Apply button. If there is
   no checkbox but a direct Apply button exists, it applies individually.
4. At **five**, verifies the exact selected job IDs and submits. If the bulk
   button includes a count it must match; a plain `Apply` label is also supported.
   The exact checked-ID set is always verified before clicking.
5. Reopens **each job** to verify its applied status, then continues with the next
   batch. A global batch-success message is insufficient.
6. Handles a partial batch before paging/tab changes, unless disabled.
7. Supports explicit pagination, Load more, or scrolling; a configured timeout
   without new job IDs ends the current feed.


In batch mode, preselected unrelated jobs cause a live run to stop rather than
apply them. Individual mode does not operate on listing checkboxes.
Jobs appearing on multiple tabs/pages are processed once per run.


With `hide_mismatches: true` and `--apply`, rejected jobs
click the **Hide button on that exact job card**. If the card offers **Tell Us
Why**, the script selects **Job role** or **Experience**, adds the reason, and
submits the feedback, following the old preference script's flow. Feedback is
scoped to the hidden card, never a global Submit button. Missing feedback controls
or a failed hide are reported explicitly. A confirmed hide remains counted even
if optional feedback fails. Feedback is sent for skill/experience mismatches;
no incorrect Job role feedback is invented for blacklist/unavailable-job hides.


Dry runs never hide. Search skips rejected jobs but does not hide them.


## Q&A master


[qa_master.json](qa_master.json) is shared by both scripts. On its first run,
the program imports non-metadata entries from `..\qa.json` without writing to that
old file. Existing new-master entries take precedence. Review the imported
salary, notice period, join date and technology-specific answers before live use:
the old master contains conflicting or potentially stale information.


Structure:


```json
{
  "legacy_imported": true,
  "answers": {
    "experience in java": "3",
    "Your exact question?": "Your answer",
    "Preferred location": ["Pune", "Mumbai"]
  },
  "aliases": {
    "Another wording of your exact question?": "Your exact question?"
  },
  "defaults": {
    "text": "NA",
    "number": "0",
    "radio": "Yes",
    "select": "NA",
    "checkbox": "Yes"
  },
  "unknown_choice_fallback": "first_available",
  "default_rules": [
    {
      "pattern": "^Your comments\\?$",
      "kind": "text",
      "answer": "Available to discuss"
    }
  ],
  "pending": {}
}
```


- Match exact normalized questions, explicit aliases, or limited safe wording
  variations such as "exp in Java" / "How many years of experience do you have in
  Java?". No cross-technology fuzzy matching.
- Unknown questions are persisted immediately as blank entries in `answers`,
  with their input type/options in `pending`. Update the **answer in `answers`**.
  The master reloads before every question, so edits are picked up immediately.
- Unknown questions use the configured automatic defaults: text `NA`, generic
  number `0`, and Yes for radio/checkbox choices when offered. Specific rules
  reuse total experience, current/expected salary, location and qualification
  from existing master keys via `answer_key`; numeric notice-period and
  experience-in-months defaults are also configured in the master.
- When a default cannot match an offered choice, `unknown_choice_fallback:
  "first_available"` selects the first enabled, non-placeholder option. This is
  an explicitly enabled fallback, not an inferred fact about you. Set it to
  `stop` to disable it, and set any type default to `null` to disable that default.
- **Check these defaults before using live mode.** They can be inaccurate for a
  particular question (especially unknown technical experience or Yes/No
  questions). Edit the values/rules in the master. The `39` months and `30` notice
  days are editable fallback values, not calculated dates.
- For each unknown question, `answers` stays blank for your later correction.
  `pending` records the question, options, job URL, chosen `default_answer` and
  `answer_source`. The event log/terminal also identifies **MASTER** versus
  **DEFAULT (question saved)** and prints the question and answer.
- Defaults are not automatically saved as permanent answers.
- Radios, checkboxes, native single/multiple selects, associated custom
  listboxes, text/number inputs and chatbot contenteditable inputs are supported.
  Styled radios are selected through their visible associated label within the
  same popup/group, not by clicking the offscreen native input. If no usable
  label exists, a visible focusable input can be activated with the keyboard.
  The checked state is verified; no forced click or JavaScript `checked` mutation
  bypasses the site's input handlers.
  Choice answers must match an offered option exactly, or a unique numeric range.
  Known master answers are never silently replaced. The first-option fallback is
  used only for unknown questions when explicitly enabled as above.
- Unsupported/ambiguous controls, invalid field values, conflicting master
  answers, unavailable choices or
  non-advancing questions leave the application unverified rather than claiming
  success. The same question is not submitted repeatedly while a save is pending.
  A final screen containing only Submit/Apply/Continue/Save/Done is handled too;
  disappearance of a popup alone is still not success.
- Naukri's `.sendMsg` Save control is a `div`. The script waits until the control
  and its ancestors are not disabled (`.send.disabled`, `aria-disabled`, native
  disabled states or blocked pointer events). It fills/selects an answer first,
  waits for Save to enable, clicks once, then waits for a new question or verified
  completion. If input automatically advances the question, it reads the new
  question rather than clicking that question's Save before answering it.
- A chatbot Save can finalize an application; therefore even the first Apply
  and every question submission are disabled unless `--apply` is supplied.


## Records and recovery


At normal exit, interruption or a handled failure, readable reports are written:


- `output\YYYY-MM-DD_applied_jobs.md`: **confirmed** company, role, experience,
  location, local date/time and source URL.
- `output\YYYY-MM-DD_job_Links.md`: company-site destinations, source job URLs and
  unresolved-link notes. These jobs are not labeled applied.
- `output\YYYY-MM-DD_events.jsonl`: matching decisions, skipped/hidden jobs,
  questions, answer sources and errors.
- `output\applications.json`: persistent per-job state, written **before** any
  potentially submitting click and updated after verification.
- `output\YYYY-MM-DD_HH-MM-SS-microseconds_summary.md`: this run's per-tab and
  overall totals, including interrupted or failed runs.


Each completed tab prints its own summary, followed by an overall summary at
exit, for example:


```text
SUMMARY | Tab 2: Applies (100) | Site tab count: 100 | Total jobs found: 100 | Processed: 100 | Skipped: 80 | Applied successfully: 20 | Failed/unconfirmed: 0 | External links: 0 | Dry-run matches: 0 | Pending/unconfirmed: 0 | Not processed: 0 | Hidden (included in skipped): 80
```


`Total jobs found` counts unique jobs actually discovered in that tab, while
`Site tab count` is the count advertised in its label (which can differ).
`Skipped` includes mismatch, blacklist, previously applied/held, duplicate and
deferred jobs; `Hidden` is a subset, not an additional job count. Failure,
external-link, dry-run, pending and unprocessed totals are separate. A nonzero
strict-mode review count is shown separately. A match,
checkbox or Apply click never increments successful applications. Jobs stopped
by `max_jobs` remain unprocessed. Overall counts deduplicate jobs across tabs,
so adding per-tab totals can exceed the overall count.


Only newly confirmed submissions appear in the applied report. A pre-existing
"Applied" badge does not invent an application date for today. Reports for the
same day include earlier confirmed runs. JSON state survives even if the process
is killed before the final Markdown export.


`attempting` and `unverified` records are held to avoid accidental duplicates.
On the next live run, these jobs are rechecked read-only before skipping them.
If the site now shows Applied, the record becomes `already_applied` and the run
continues without another Apply click. Because this verifies an older attempt,
it is not counted as a newly submitted application for the current run.
Otherwise the existing record remains held.
If a run stops at an unknown question, edit the master, inspect that job on Naukri
manually, then remove **only that job's record** from `applications.json` if you
have confirmed it was not submitted and want to retry. Do not clear the whole
ledger. The old applied cache is not imported because it marked attempts and
external links as applied; the site badge is checked instead.


Run only one new script at a time. `.run.lock` prevents concurrent browser/master
and ledger writes. If the process was killed, close its Chromium session and
remove that single stale lock file before rerunning. Do not delete the profile.


Local screenshots and Q&A/event logs can contain personal information. Keep
them private. The new output/profile directories are ignored by Git.


## Verification and site changes


Run the **complete offline simulation** (unit/controller tests plus real Chromium
fixture tests):


```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```


The browser tests intercept every HTTP request and serve local fixture responses.
They do not log into Naukri, send a real application, or hide a real job.


Run non-browser regressions (controller tests use Playwright's exception types
but do not launch a browser):


```powershell
python -m unittest discover -s tests -p test_core.py -v
python -m unittest discover -s tests -p test_workflows.py -v
python -m unittest discover -s tests -p test_controller.py -v
```


Run offline browser integration tests (all requests use fixtures, no real jobs):


```powershell
python -m unittest discover -s tests -p test_browser.py -v
```


The public search cards, Next pagination, job title/company/experience/location,
description container and direct Apply control were inspected live while building
this version. Recommended jobs redirected to login, so its current tab and
checkbox selectors are **not claimed to be live-verified**.


Verified on this machine using Python 3.12.1 in `.venv`, Playwright 1.51.0 and the
existing Chromium executable:


- The earlier **90-test suite passed** before these latest policy/default changes,
  including offline Chromium tests for pagination,
  batches of five plus a remainder, per-job success verification, Q&A controls,
  sequential search submission, blacklist enforcement, hide/feedback, tab 1 then
  tab 2, job numbering and exact per-tab/overall totals, title-only cards,
  re-rendering and dry-run safety.
- Dependency checking reported no broken requirements.
- A prior visible-terminal search dry run read **five real jobs**. The missing
  Apply control was subsequently traced to an incorrect top-only header scope:
  the button lives in the bottom sibling within `job-header-container`. That
  full current-job container was inspected live and is now used for both Apply
  and Applied detection. No real applications or hides were performed in tests.
- The real run exposed a changing-list extraction error, fixed by taking an
  atomic DOM snapshot and covered by an added regression test.
- Follow-up simulations also verified that a disappearing completed popup is
  accepted only with positive submission confirmation, and that Hide feedback
  is handled on the foreground listing tab.


The latest Keyskills, immediate recommended Apply, automatic-default,
navigation-recovery and styled-radio/Save-readiness changes
were reviewed statically. At your request, the test suite was **not run** for the
latest changes; no new live submission success is claimed.


The earlier agent-shell startup/access blockers do not affect the verified
visible-terminal run. Authenticated recommended tabs still need your manual
login and `--inspect`; passing fixture tests does not prove a live application
was submitted.


[selectors.json](selectors.json) holds ordered selector candidates. The search
selectors use inspected stable class fragments rather than deployment hashes.
Recommended and popup selectors start from the old code/evidence and must be
checked against your authenticated UI. If discovery, checkbox state or a
description is unrecognized, the script stops/skips explicitly; it does not guess
a broad page element. Update the relevant selector using the inspection output
and rerun dry mode before enabling live actions.


Current intentional limits: no iframe-based application forms, file-upload
automation, company-site application submission, CAPTCHA bypass, or silent
retries of uncertain applications.

