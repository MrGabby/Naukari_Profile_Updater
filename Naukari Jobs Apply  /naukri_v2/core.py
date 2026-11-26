"""Pure matching, Q&A and durable local records. No browser dependency."""
from __future__ import annotations


import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit, urlunsplit



ROOT = Path(__file__).resolve().parent



class AutomationError(RuntimeError):
    pass



class JobUnavailable(AutomationError):
    pass



class SiteAccessError(AutomationError):
    pass



def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")



def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))



def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)



def local_path(value: str) -> Path:
    path = (ROOT / value).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(f"Writes/configuration must stay inside {ROOT}: {value}")
    return path



def naukri_url(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (host == "naukri.com" or host.endswith(".naukri.com"))



def job_key(url: str) -> str:
    parsed = urlsplit(url)
    for key, values in parse_qs(parsed.query).items():
        if key.lower() == "jobid" and len(values) == 1:
            return "job:" + values[0]
    match = re.search(r"-(\d{10,})/?$", parsed.path)
    if match:
        return "job:" + match.group(1)
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"), "", ""))



def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^\w+#.]+", " ", unicodedata.normalize("NFKC", text).casefold()).split()).strip(". ")



def question_key(text: str) -> str:
    text = normalize(text).replace("springboot", "spring boot")
    text = re.sub(r"^exp in ", "experience in ", text)
    text = re.sub(r"^how many years (?:of )?experience (?:do you have )?(?:in|with) ", "experience in ", text)
    text = re.sub(r"^what is your ", "", text)
    return text



def answer_kind(question: str, field_kind: str) -> str:
    if field_kind == "text" and re.search(
        r"^(?:how many (?:years|months)|(?:total|relevant) (?:years of )?(?:experience|exp)\b|"
        r"(?:exp|experience) in )", normalize(question)
    ):
        return "number"
    return field_kind



@dataclass(frozen=True)
class Experience:
    minimum: float
    maximum: float | None = None


    def contains(self, years: float, respect_maximum: bool = True) -> bool:
        return years >= self.minimum and (
            not respect_maximum or self.maximum is None or years <= self.maximum
        )



NUMBER = r"\d+(?:\.\d+)?"
UNIT = r"(?:years?|yrs?|months?|mos?)"
RANGE = re.compile(rf"({NUMBER})\s*(?:-|to)\s*({NUMBER})\s*({UNIT})\b", re.I)
LOWER = re.compile(
    rf"(?:(?:minimum|min|at least)\s*:?\s*({NUMBER})\s*({UNIT})"
    rf"|({NUMBER})\s*\+\s*({UNIT})"
    rf"|({NUMBER})\s*({UNIT})\s*(?:and|&)\s*(?:above|more))\b", re.I
)
UPPER = re.compile(rf"(?:up to|upto|maximum|max)\s*:?\s*({NUMBER})\s*({UNIT})\b", re.I)
SINGLE = re.compile(rf"({NUMBER})\s*({UNIT})\b", re.I)



def parse_experience(text: str) -> Experience | None:
    """Parse one dedicated experience field, never an entire page."""
    text = text.casefold().replace("\u2013", "-").replace("\u2014", "-")
    ranges = list(RANGE.finditer(text))
    if len(ranges) > 1:
        return None
    if ranges:
        match = ranges[0]
        low, high = float(match[1]), float(match[2])
        divisor = 12 if match[3].startswith(("mo",)) else 1
        if low > high:
            return None
        rest = text[:match.start()] + text[match.end():]
        if SINGLE.search(rest):
            return None
        return Experience(low / divisor, high / divisor)
    lower = list(LOWER.finditer(text))
    if len(lower) == 1:
        match = lower[0]
        values = [value for value in match.groups() if value is not None]
        rest = text[:match.start()] + text[match.end():]
        if SINGLE.search(rest):
            return None
        return Experience(float(values[0]) / (12 if values[1].startswith("mo") else 1))
    upper = UPPER.search(text)
    if upper and len(list(SINGLE.finditer(text))) == 1:
        return Experience(0, float(upper[1]) / (12 if upper[2].startswith("mo") else 1))
    matches = list(SINGLE.finditer(text))
    if len(matches) == 1 and not re.search(r"\bor\b|less than|more than|below|under", text):
        match = matches[0]
        return Experience(float(match[1]) / (12 if match[2].startswith("mo") else 1))
    return None



def jd_experience(description: str) -> list[Experience]:
    constraints = []
    for line in re.split(r"[\n;]", description):
        if not re.search(r"\b(?:experience|exp)\b", line, re.I):
            continue
        if re.search(r"\b(?:preferred|optional|a plus|company|founded|industry presence)\b", line, re.I):
            continue
        constraint = parse_experience(line)
        if constraint is not None:
            constraints.append(constraint)
    return constraints



@dataclass
class Job:
    url: str
    title: str = ""
    company: str = ""
    experience: str = ""
    location: str = ""
    description: str = ""
    card_experience: str = ""
    tab: str = ""
    card_identity: str = ""
    number: int = 0
    keyskills: Literal["matched", "mismatched", "unknown", "conflicting"] = "unknown"


    @property
    def key(self) -> str:
        return job_key(self.url)



@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    skills: tuple[str, ...] = ()
    mismatch: str = ""



def company_words(name: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", name).casefold()).split())



def company_decision(job: Job, config: dict) -> Decision | None:
    blacklist = config.get("company_blacklist", [])
    if not blacklist:
        return None
    company = company_words(job.company)
    if not company:
        if config.get("matching_policy") == "apply_or_hide":
            return Decision("skip", "Company name unavailable; blacklist cannot be checked. Not applied.", mismatch="unavailable")
        return Decision("review", "Company name missing; cannot verify company blacklist. Not applied.")
    for entry in blacklist:
        if f" {company_words(entry)} " in f" {company} ":
            return Decision("blacklisted", f"Company blacklist matched '{entry}'. Not applied.", mismatch="company")
    return None



def decide(job: Job, config: dict, check_experience: bool = True) -> Decision:
    blocked = company_decision(job, config)
    if blocked is not None:
        return blocked
    apply_or_hide = config.get("matching_policy") == "apply_or_hide"
    unresolved = "skip" if apply_or_hide else "review"
    hits = tuple(
        skill for skill in config["skills"]
        if re.search(r"(?<!\w)" + r"[\s-]*".join(re.escape(part) for part in skill.split()) + r"(?!\w)",
                     job.description, re.I)
    )
    if apply_or_hide and job.keyskills in {"mismatched", "conflicting"}:
        reason = "Keyskills cross icon indicates mismatch" if job.keyskills == "mismatched" else "Keyskills icons conflict"
        return Decision("skip", reason, hits, "skills")
    if apply_or_hide and job.keyskills == "matched":
        match_reason = "Keyskills are matched"
    else:
        if not job.description.strip():
            return Decision(unresolved, "No readable description or positive Keyskills badge", mismatch="unavailable")
        if not hits:
            return Decision("skip", "No configured skill in the actual description", mismatch="skills")
        match_reason = "Configured skill keyword matches"
    if not check_experience:
        return Decision("apply", match_reason, hits)
    own = config["experience"]["years"] + config["experience"]["months"] / 12
    respect_maximum = config["experience"]["respect_maximum"]
    detail = parse_experience(job.experience)
    card = parse_experience(job.card_experience)
    if not apply_or_hide and detail and card and detail != card:
        return Decision("review", "Card/detail experience disagree", hits)
    requirement = detail or card
    if requirement is None and not apply_or_hide:
        return Decision("review", "Experience field missing or ambiguous", hits)
    if requirement is not None and not requirement.contains(own, respect_maximum):
        return Decision("skip", f"Experience {job.experience or job.card_experience}; profile {own:g} years", hits, "experience")
    for line in re.split(r"[\n;]", job.description):
        if (re.search(r"\b(?:experience|exp)\b", line, re.I) and SINGLE.search(line)
                and not re.search(r"\b(?:preferred|optional|a plus|company|founded|industry presence)\b", line, re.I)
                and parse_experience(line) is None):
            return Decision(unresolved, "Ambiguous experience requirements in the description", hits, "experience")
    if any(not item.contains(own, respect_maximum) for item in jd_experience(job.description)):
        return Decision(unresolved, "Description requires experience outside your profile", hits, "experience")
    experience_reason = (f"{own:g} years meets the experience requirement" if requirement is not None
                         else "experience field unavailable; proceeding on the positive skills match")
    return Decision("apply", f"{match_reason}; {experience_reason}", hits)



def load_config(path: Path) -> dict:
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("config must be a JSON object")
    policy = data.get("matching_policy", "strict")
    if policy not in ("strict", "apply_or_hide"):
        raise ValueError("matching_policy must be 'strict' or 'apply_or_hide'")
    data["matching_policy"] = policy
    apply_mode = data.get("recommended_apply_mode", "batch")
    if apply_mode not in ("individual", "batch"):
        raise ValueError("recommended_apply_mode must be 'individual' or 'batch'")
    data["recommended_apply_mode"] = apply_mode
    skills = data.get("skills")
    if not isinstance(skills, list) or not skills or any(not isinstance(s, str) or not s.strip() for s in skills):
        raise ValueError("skills must be a non-empty list of keywords")
    data["skills"] = [s.strip() for s in skills]
    blacklist = data.get("company_blacklist", [])
    if not isinstance(blacklist, list) or any(
        not isinstance(name, str) or not company_words(name) for name in blacklist
    ):
        raise ValueError("company_blacklist must be a list of non-empty company names")
    data["company_blacklist"] = [name.strip() for name in blacklist]
    exp = data.get("experience", {})
    if type(exp.get("years")) is not int or exp["years"] < 0:
        raise ValueError("experience.years must be a nonnegative integer")
    if type(exp.get("months")) is not int or not 0 <= exp["months"] <= 11:
        raise ValueError("experience.months must be an integer from 0 to 11")
    for name in ("search_url", "recommended_url"):
        if not naukri_url(data.get(name, "")):
            raise ValueError(f"{name} must be an HTTPS Naukri URL")
    for name in ("max_jobs", "max_pages", "max_scroll_rounds", "max_questions",
                 "navigation_timeout_ms", "action_timeout_ms", "result_timeout_ms", "login_timeout_seconds"):
        if type(data.get(name)) is not int or data[name] < 1:
            raise ValueError(f"{name} must be a positive integer")
    if type(data.get("action_delay_ms")) is not int or data["action_delay_ms"] < 0:
        raise ValueError("action_delay_ms must be nonnegative")
    for name in ("check_experience_in_search", "hide_mismatches", "submit_partial_batch"):
        if type(data.get(name)) is not bool:
            raise ValueError(f"{name} must be true or false")
    if type(exp.get("respect_maximum")) is not bool:
        raise ValueError("experience.respect_maximum must be true or false")
    parse_tabs(data.get("recommended_tabs"))
    for name in ("browser_executable", "fallback_executable"):
        if not isinstance(data.get(name), str):
            raise ValueError(f"{name} must be a path string")
    return data



def parse_tabs(value: str | list[int]) -> list[int]:
    if isinstance(value, str):
        if not re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", value):
            raise ValueError("Tabs must be comma-separated positive numbers, for example 1,2")
        value = [int(item.strip()) for item in value.split(",")]
    if not isinstance(value, list) or not value or any(type(i) is not int or i < 1 for i in value):
        raise ValueError("At least one positive tab number is required")
    return list(dict.fromkeys(value))



Answer = str | list[str]



def usable_answer(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip())) or (
        isinstance(value, list) and bool(value) and all(isinstance(s, str) and s.strip() for s in value)
    )



class QAMaster:
    def __init__(self, path: Path, legacy: Path | None = None,
                 agent=None, save_ollama_answers: bool = True):
        self._agent = agent
        self._save_ollama_answers = save_ollama_answers
        self.path = path
        self.data = read_json(path)
        if not isinstance(self.data, dict):
            raise ValueError("Q&A master must be a JSON object")
        for key in ("answers", "aliases", "defaults", "pending"):
            if not isinstance(self.data.get(key), dict):
                raise ValueError(f"Q&A {key} must be an object")
        if not isinstance(self.data.get("default_rules"), list):
            raise ValueError("Q&A default_rules must be a list")
        if self.data.get("unknown_choice_fallback", "stop") not in ("stop", "first_available"):
            raise ValueError("Q&A unknown_choice_fallback must be 'stop' or 'first_available'")
        if not self.data.get("legacy_imported") and legacy is not None:
            if legacy.exists():
                old = read_json(legacy)
                if not isinstance(old, dict):
                    raise ValueError("Legacy Q&A must be a JSON object")
                for key, value in old.items():
                    if not key.startswith("_") and isinstance(value, (str, list)):
                        self.data["answers"].setdefault(key, value)
                print("Imported legacy Q&A read-only. Review salary, notice-period and skill answers.")
            else:
                print(f"No legacy Q&A at {legacy}; using the new master only.")
            self.data["legacy_imported"] = True
            write_json(self.path, self.data)
        for rule in self.data["default_rules"]:
            re.compile(rule["pattern"], re.I)
            if "answer_key" in rule and rule["answer_key"] not in self.data["answers"]:
                raise ValueError(f"Unknown default-rule answer_key: {rule['answer_key']}")
            if "answer_key" not in rule and "answer" not in rule:
                raise ValueError("Each default rule needs answer or answer_key")


    def resolve(self, question: str, kind: str, options: list[str], job_url: str) -> tuple[Answer | None, str]:
        # Reload so manual edits made while the browser is open are respected.
        self.data = read_json(self.path)
        answers = self.data["answers"]
        exact = [v for k, v in answers.items() if normalize(k) == normalize(question) and usable_answer(v)]
        alias = self.data["aliases"].get(question)
        if alias is not None:
            if alias not in answers:
                raise ValueError(f"Unknown Q&A alias target: {alias}")
            exact = [answers[alias]] if usable_answer(answers[alias]) else []
        candidates = exact or [v for k, v in answers.items()
                               if question_key(k) == question_key(question) and usable_answer(v)]
        unique = {json.dumps(value, sort_keys=True): value for value in candidates}
        if len(unique) == 1:
            return next(iter(unique.values())), "master"
        answers.setdefault(question, "")
        self.data["pending"][question] = {
            "last_seen": now(), "job_url": job_url, "kind": kind, "options": options,
            "reason": "conflicting master answers" if unique else "answer missing"
        }
        write_json(self.path, self.data)
        if unique:
            return None, "conflicting master answers"
        rules = [answers[rule["answer_key"]] if "answer_key" in rule else rule["answer"]
                 for rule in self.data["default_rules"]
                 if rule.get("kind", kind) == kind and re.search(rule["pattern"], question, re.I)]
        unique_rules = {json.dumps(value, sort_keys=True): value for value in rules if usable_answer(value)}
        if len(unique_rules) > 1:
            return None, "conflicting default rules"
        if unique_rules:
            answer, source = next(iter(unique_rules.values())), "configured default rule"
        else:
            answer = self.data["defaults"].get(kind)
            source = "configured default"
        if not usable_answer(answer):
            answer, source = None, "no configured default"
        if kind in {"radio", "select", "checkbox"}:
            if answer is not None:
                try:
                    choose_options(answer, options, multiple=kind == "checkbox")
                except AutomationError as error:
                    answer, source = None, f"Configured default does not match available choices: {error}"
            fallback = self.data.get("unknown_choice_fallback", "stop")
            if fallback not in ("stop", "first_available"):
                raise ValueError("Q&A unknown_choice_fallback must be 'stop' or 'first_available'")
            if answer is None and fallback == "first_available" and options:
                answer, source = options[0], "configured first_available choice fallback"
        # ── Ollama fallback ───────────────────────────────────────────────
        if answer is None and self._agent is not None:
            ollama_answer = self._agent.ask(question, kind, options)
            if ollama_answer is not None:
                answer = ollama_answer
                source = "ollama-agent"
                if self._save_ollama_answers:
                    self.data["answers"][question] = answer
                    print(f"[Ollama] Answered and saved: {question!r} → {answer!r}")
        # ─────────────────────────────────────────────────────────────────

        self.data["pending"][question].update(default_answer=answer, answer_source=source)
        write_json(self.path, self.data)
        return answer, source



def choose_options(answer: Answer, options: list[str], multiple: bool = False) -> list[int]:
    values = answer if isinstance(answer, list) else [answer]
    selected = []
    for value in values:
        matches = [i for i, option in enumerate(options) if normalize(value) == normalize(option)]
        if not matches and re.fullmatch(NUMBER, value.strip()):
            numeric = float(value)
            matches = [i for i, option in enumerate(options)
                       if ("-" in option or "+" in option or re.search(r"\bto\b", option))
                       and (parsed := parse_experience(option if re.search(UNIT, option, re.I) else option + " years"))
                       and parsed.contains(numeric)]
        if len(matches) == 1:
            selected.append(matches[0])
            if not multiple:
                return selected
        elif multiple:
            raise AutomationError(f"Missing/ambiguous configured option {value!r} among {options!r}")
    if not selected:
        raise AutomationError(f"No unambiguous option for configured answer {answer!r} among {options!r}")
    return list(dict.fromkeys(selected))



def cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")



EVENT_LABELS = {
    "matched": "MATCHED (NOT APPLIED)",
    "skip": "SKIPPED (NOT APPLIED)",
    "blacklisted": "SKIPPED - BLACKLISTED COMPANY",
    "review": "SKIPPED - KEPT FOR REVIEW (NOT APPLIED)",
    "attempting": "APPLYING (NOT CONFIRMED)",
    "apply_clicked": "APPLY CLICKED - AWAITING CONFIRMATION",
    "question": "ANSWER RESOLVED",
    "answer_filled": "ANSWER SELECTED / ENTERED",
    "answer_submitting": "SAVING ANSWER",
    "question_advanced": "NEXT QUESTION",
    "form_submitting": "SUBMITTING FINAL FORM",
    "application_navigation": "NAVIGATION - WAITING FOR APPLICATION RESULT",
    "confirmation_check": "CHECKING APPLICATION STATUS (NO RESUBMISSION)",
    "applied": "APPLIED SUCCESSFULLY",
    "already_applied": "SKIPPED - ALREADY APPLIED",
    "held": "SKIPPED - EXISTING RECORD",
    "unverified": "APPLICATION FAILED / UNCONFIRMED",
    "read_failed": "FAILED - COULD NOT READ JOB",
    "external": "COMPANY LINK SAVED (NOT APPLIED)",
    "selected": "SELECTED FOR BATCH (NOT APPLIED)",
    "would_apply": "DRY RUN - WOULD APPLY (NOT APPLIED)",
    "would_select": "DRY RUN - WOULD SELECT (NOT APPLIED)",
    "would_apply_batch": "DRY RUN - WOULD APPLY BATCH (NOT APPLIED)",
    "hidden": "HIDDEN (NOT APPLIED)",
    "hide_failed": "SKIPPED - HIDE NOT CONFIRMED",
    "hide_feedback_failed": "HIDDEN - FEEDBACK FAILED",
    "duplicate": "SKIPPED - PROCESSED IN EARLIER TAB",
    "deferred": "SKIPPED - DEFERRED (NOT APPLIED)",
}



OUTCOMES = {
    **dict.fromkeys(("skip", "blacklisted", "hidden", "hide_failed", "already_applied",
                     "held", "deferred", "duplicate"), "skipped"),
    "review": "review",
    **dict.fromkeys(("unverified", "read_failed"), "failed"),
    **dict.fromkeys(("would_apply", "would_select"), "dry_run"),
    "external": "external",
    "applied": "applied",
}



class Journal:
    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.day = datetime.now().strftime("%Y-%m-%d")
        self.state_path = folder / "applications.json"
        self.state = read_json(self.state_path) if self.state_path.exists() else {}
        self.events = folder / f"{self.day}_events.jsonl"
        self.links_path = folder / "external_links.json"
        self.links = read_json(self.links_path) if self.links_path.exists() else {}
        if not isinstance(self.state, dict) or not isinstance(self.links, dict):
            raise ValueError("Invalid persisted application/link records; refusing to discard them")
        self.run_jobs: dict[str, dict] = {}
        self.scopes: dict[str, dict[str, dict]] = {}
        self.advertised: dict[str, int | None] = {}
        self.summary_path = folder / f"{datetime.now():%Y-%m-%d_%H-%M-%S-%f}_summary.md"


    def start_scope(self, scope: str, advertised: int | None = None) -> None:
        self.scopes.setdefault(scope, {})
        if scope not in self.advertised or advertised is not None:
            self.advertised[scope] = advertised


    def discover(self, job: Job, processed: bool = False) -> dict:
        scope = job.tab or "Search"
        self.start_scope(scope)
        if job.key not in self.run_jobs:
            job.number = len(self.run_jobs) + 1
            self.run_jobs[job.key] = {"number": job.number, "processed": False,
                                     "outcome": None, "hidden": False}
        job.number = self.run_jobs[job.key]["number"]
        row = self.scopes[scope].setdefault(job.key, {
            "number": job.number, "processed": False, "outcome": None, "hidden": False})
        if processed:
            row["processed"] = True
            self.run_jobs[job.key]["processed"] = True
        return row


    def processed_in_scope(self, job: Job) -> bool:
        return self.scopes.get(job.tab or "Search", {}).get(job.key, {}).get("processed", False)


    def summary(self, scope: str | None = None) -> dict[str, int]:
        rows = list((self.run_jobs if scope is None else self.scopes.get(scope, {})).values())
        counts = {
            "found": len(rows),
            "processed": sum(row["processed"] for row in rows),
            "not_processed": sum(not row["processed"] for row in rows),
            "pending": sum(row["processed"] and row["outcome"] is None for row in rows),
            "hidden": sum(row["hidden"] for row in rows),
        }
        for outcome in ("applied", "skipped", "review", "failed", "external", "dry_run"):
            counts[outcome] = sum(row["outcome"] == outcome for row in rows)
        return counts


    def summary_line(self, scope: str | None = None) -> str:
        counts = self.summary(scope)
        title = scope or "ALL TABS / SEARCH (unique jobs this run)"
        advertised = self.advertised.get(scope) if scope is not None else None
        site_count = f" | Site tab count: {advertised}" if advertised is not None else ""
        review_count = f" | Kept for review: {counts['review']}" if counts["review"] else ""
        return (
            f"SUMMARY | {title}{site_count} | Total jobs found: {counts['found']}"
            f" | Processed: {counts['processed']} | Skipped: {counts['skipped']}"
            f" | Applied successfully: {counts['applied']}{review_count} | Failed/unconfirmed: {counts['failed']}"
            f" | External links: {counts['external']} | Dry-run matches: {counts['dry_run']}"
            f" | Pending/unconfirmed: {counts['pending']} | Not processed: {counts['not_processed']}"
            f" | Hidden (included in skipped): {counts['hidden']}"
        )


    def event(self, job: Job, status: str, reason: str, **extra: Any) -> None:
        tracked = self.discover(job, processed=True)
        outcome = OUTCOMES.get(status)
        if outcome is not None:
            tracked["outcome"] = outcome
            if status != "duplicate":
                self.run_jobs[job.key]["outcome"] = outcome
        if status == "hidden":
            tracked["hidden"] = self.run_jobs[job.key]["hidden"] = True
        row = {"time": now(), "status": status, "reason": reason, "job": asdict(job), **extra}
        row["job"].pop("description")
        with self.events.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
        label = EVENT_LABELS.get(status, status.upper())
        print(f"{label} | Job #{job.number} | {cell(job.tab or 'Search')} | "
              f"{cell(job.company or '(company unknown)')} | {cell(job.title)} | {cell(reason)}")


    def held(self, job: Job) -> bool:
        return job.key in self.state


    def mark(self, job: Job, status: str, reason: str) -> None:
        self.discover(job)
        self.state[job.key] = {"time": now(), "status": status, "reason": reason, "job": asdict(job)}
        self.state[job.key]["job"].pop("description")
        write_json(self.state_path, self.state)
        self.event(job, status, reason)


    def external(self, job: Job, url: str | None, reason: str) -> None:
        self.discover(job)
        self.links[job.key] = {"time": now(), "job": asdict(job), "external_url": url, "reason": reason}
        self.links[job.key]["job"].pop("description")
        write_json(self.links_path, self.links)
        self.event(job, "external", reason, external_url=url)


    def finish(self) -> None:
        header = "| Company | Role | Experience | Location | Date | Job URL |\n|---|---|---|---|---|---|\n"
        applied = []
        links = ["| Company | Role | Date | Company URL | Naukri URL | Note |\n|---|---|---|---|---|---|\n"]
        for row in self.state.values():
            if row["status"] != "applied" or not row["time"].startswith(self.day):
                continue
            job = row["job"]
            applied.append("| " + " | ".join(cell(v) for v in (
                job["company"], job["title"], job["experience"] or job["card_experience"],
                job["location"], row["time"], job["url"])) + " |\n")
        for row in self.links.values():
            if not row["time"].startswith(self.day):
                continue
            job = row["job"]
            links.append("| " + " | ".join(cell(v) for v in (
                job["company"], job["title"], row["time"], row["external_url"] or "Unresolved",
                job["url"], row["reason"])) + " |\n")
        (self.folder / f"{self.day}_applied_jobs.md").write_text(
            "# Confirmed applications\n\n" + header + "".join(applied), encoding="utf-8")
        (self.folder / f"{self.day}_job_Links.md").write_text(
            "# Company-site applications (not submitted by this tool)\n\n" + "".join(links), encoding="utf-8")
        summaries = [self.summary_line(scope) for scope in self.scopes]
        summaries.append(self.summary_line())
        self.summary_path.write_text("# Run summary\n\n" + "\n\n".join(summaries) + "\n", encoding="utf-8")
        print(self.summary_line())
        print(f"Run summary: {self.summary_path}")
        print(f"Reports: {self.folder}")

