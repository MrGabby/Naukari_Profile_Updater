# Naukri Automation v2 (`naukri_v2`)

A fully-tested, resilient end-to-end automation engine for applying to jobs on Naukri.com via Playwright.

---

## 🌟 Key Features

1. **Dual Workflows**:
   - **Search & Apply** (`search_jobs.py` / `./run_search.sh`): Iterates through paginated search results, evaluates job listings against skills, experience range, and company blacklists, handles recruiter screening questions / chatbots, and submits applications with verification.
   - **Recommended Jobs** (`recommended_jobs.py` / `./run_recommended.sh`): Iterates through configured recommendation tabs (e.g. Tabs 1–5), evaluates each card using either `apply_or_hide` (hiding non-matches with reason prompts) or `strict` matching, and supports both `individual` and `batch` (5 jobs at a time) apply modes.

2. **Smart Screening Q&A Engine**:
   - Auto-answers single-choice, multiple-choice, text, numeric, and date questions.
   - Learns and persists unknown questions to `qa.json` with sensible defaults.
   - Handles both dialog popups and chatbot question flows.

3. **Robust Browser Driver**:
   - Uses Playwright Chromium with persistent user profiles (`output/naukri_profile/`).
   - Handles auth expiration, dynamic DOM changes, sticky banners, and overlay popups.
   - Built-in `--inspect` mode for one-time manual login.

4. **100% Tested Offline**:
   - 120 automated test cases across unit, workflow, controller, and browser layers.
   - Fast execution using offline Playwright HTTP interception (no live credentials or network required for testing).

---

## 📁 Project Structure

```
naukri_v2/
├── .venv/                   # Python virtual environment (Playwright, greenlet)
├── browser.py               # Playwright browser automation driver & Q&A handler
├── core.py                  # Matching engine, Experience parser, QA engine, Journal
├── workflows.py             # Orchestration runner for Search and Recommended jobs
├── search_jobs.py           # Entry point for Search & Apply workflow
├── recommended_jobs.py      # Entry point for Recommended Tabs workflow
├── config.json              # User settings (skills, experience, URLs, timeouts)
├── selectors.json           # Resilient UI selector registry with fallbacks
├── qa.json                  # Working Q&A knowledge base
├── qa_master.json           # Master Q&A seed data
├── requirements.txt         # Project dependencies
├── run_search.sh            # Shell launch script for search workflow
├── run_recommended.sh       # Shell launch script for recommended workflow
├── inspect_recommended.sh   # One-time login / inspection helper
├── run_search.bat           # Windows batch script for search workflow
├── run_recommended.bat      # Windows batch script for recommended workflow
├── tests/                   # 120 comprehensive test cases
│   ├── test_core.py
│   ├── test_controller.py
│   ├── test_workflows.py
│   └── test_browser.py
└── output/                  # Runtime logs, browser profiles, and JSON reports
```

---

## 🚀 Getting Started

### 1. Prerequisites & Environment Setup
The project already includes a configured virtual environment in `.venv/`. If setting up on a new machine:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. First-Time Authentication (Login)
Naukri requires your session credentials. Run the inspect script to open a visible browser window, log in manually once, and let the session save into `output/naukri_profile/`:

```bash
./inspect_recommended.sh
```
*(Or run `source .venv/bin/activate && python recommended_jobs.py --inspect`)*

Once you have logged in and see your dashboard, close the browser window. The profile is saved persistently.

---

## 🛠️ Usage

### Workflow 1: Search & Apply
Search for jobs matching your configured search URL and apply automatically:

- **Dry Run (Audit without clicking Apply)**:
  ```bash
  ./run_search.sh --dry-run
  ```
- **Live Apply**:
  ```bash
  ./run_search.sh --apply
  ```
- **Custom Max Pages & Limit**:
  ```bash
  ./run_search.sh --apply --max-pages 5 --max-jobs 20
  ```

### Workflow 2: Recommended Jobs
Process jobs in your recommendation tabs:

- **Dry Run**:
  ```bash
  ./run_recommended.sh --dry-run
  ```
- **Live Apply (Individual mode)**:
  ```bash
  ./run_recommended.sh --apply
  ```
- **Batch Apply Mode (Applies up to 5 jobs at once)**:
  ```bash
  ./run_recommended.sh --apply --batch
  ```
- **Specific Tabs Only**:
  ```bash
  ./run_recommended.sh --apply --tabs 1 2 3
  ```

---

## ⚙️ Configuration (`config.json`)

Key settings you can customize:
- `experience.years` & `experience.months`: Your total work experience.
- `skills`: Lowercase list of keywords you want to match against job descriptions.
- `company_blacklist`: Array of company names to skip immediately.
- `matching_policy`: `"apply_or_hide"` (default) or `"strict"`.
- `search_url`: The Naukri search URL with your pre-selected filters (role, location, salary).
- `recommended_tabs`: List of tab indices to process (e.g. `[1, 2, 3, 4, 5]`).

---

## 🧪 Running the Test Suite

Run all 120 offline unit and integration tests:
```bash
source .venv/bin/activate
python -m unittest discover -s tests -v
```
All tests use mock routes and local HTML fixtures; no network or live Naukri credentials are used.

