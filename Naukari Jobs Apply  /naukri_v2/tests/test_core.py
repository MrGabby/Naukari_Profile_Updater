import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout


from core import (
    ROOT, AutomationError, Experience, Job, Journal, QAMaster, answer_kind, choose_options,
    decide, job_key, load_config, naukri_url, parse_experience, parse_tabs,
    read_json, write_json,
)



class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.json")
        self.config["matching_policy"] = "strict"
        self.config["skills"] = ["java", "spring boot", "springboot"]
        self.job = Job("https://www.naukri.com/job-listings-test-123456789012",
                       company="Example Software", experience="3-5 Yrs",
                       description="Build Java and Spring Boot services.")


    def test_company_blacklist_matches_whole_phrases_and_suffixes(self):
        for company in ("Infosys", "  INFOSYS Limited ", "Infosys-BPM", "Tata Consultancy Services Ltd.",
                        "tata-consultancy services", "TCS", "TCS (India)"):
            with self.subTest(company=company):
                self.job.company = company
                self.assertEqual(decide(self.job, self.config).action, "blacklisted")
                self.assertEqual(decide(self.job, self.config, check_experience=False).action, "blacklisted")


    def test_blacklist_does_not_match_title_description_or_partial_word(self):
        self.job.description = "Java developer; work with Infosys and Tata Consultancy Services clients"
        self.job.title = "Java developer - TCS experience"
        for company in ("Example Software", "NotInfosys", "TCSolutions", "Tata Motors"):
            with self.subTest(company=company):
                self.job.company = company
                self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_blacklist_precedes_skill_and_experience_decisions(self):
        self.job.company = "Infosys"
        self.job.description = ""
        self.job.experience = "5+ years"
        self.assertEqual(decide(self.job, self.config).action, "blacklisted")


    def test_unknown_company_is_review_when_blacklist_is_active(self):
        self.job.company = ""
        self.assertEqual(decide(self.job, self.config).action, "review")
        self.config["company_blacklist"] = []
        self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_legacy_config_without_blacklist_remains_valid(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "config.json"
            self.config.pop("company_blacklist")
            write_json(path, self.config)
            self.assertEqual(load_config(path)["company_blacklist"], [])


    def test_java_is_not_javascript(self):
        self.job.description = "JavaScript, React and Node.js development"
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_resume_keywords_match_independently(self):
        config = load_config(ROOT / "config.json")
        for skill in config["skills"]:
            with self.subTest(skill=skill):
                self.job.description = f"We require {skill} knowledge."
                decision = decide(self.job, config)
                self.assertEqual(decision.action, "apply")
                self.assertIn(skill, decision.skills)
        self.assertIn("chunking", config["skills"])
        self.assertIn("python", config["skills"])
        self.assertIn("github copilot", config["skills"])
        self.assertEqual(parse_tabs(config["recommended_tabs"]), config["recommended_tabs"])


    def test_other_skills_do_not_veto_java(self):
        self.job.description = "Java, React, Python, DevOps and Spring Boot."
        self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_spring_boot_spellings(self):
        for description in ("Spring Boot APIs", "Springboot APIs", "SPRING-BOOT APIs"):
            with self.subTest(description=description):
                self.job.description = description
                self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_missing_description_is_review(self):
        self.job.description = ""
        self.assertEqual(decide(self.job, self.config).action, "review")


    def test_fractional_experience(self):
        for text, expected in {
            "2-5 years": "apply", "3-5 yrs": "apply", "3+ yrs": "apply",
            "4-5 years": "skip", "5+ years": "skip", "3 years": "apply",
            "2-3 years": "skip", "3.5-5 years": "skip", "0-2 years": "skip",
            "not disclosed": "review",
        }.items():
            with self.subTest(text=text):
                self.job.experience = text
                self.assertEqual(decide(self.job, self.config).action, expected)


    def test_months_are_not_decimal_digits(self):
        self.job.experience = "3.3-5 years"
        self.assertEqual(decide(self.job, self.config).action, "skip")
        self.config["experience"]["months"] = 4
        self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_respect_upper_bound_can_be_disabled(self):
        self.job.experience = "2-3 years"
        self.config["experience"]["respect_maximum"] = False
        self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_conflicting_card_and_detail_not_hidden(self):
        self.job.card_experience = "4-6 years"
        self.assertEqual(decide(self.job, self.config).action, "review")


    def test_conflicting_description_not_applied_or_hidden(self):
        self.job.description = "Java developer\nMinimum 5 years of experience required"
        self.assertEqual(decide(self.job, self.config).action, "review")


    def test_optional_experience_is_not_required(self):
        self.job.description = "Java developer\n5 years of experience preferred"
        self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_no_any_overlap_shortcut(self):
        self.job.description = "Java developer\n3 years of Java experience and 5 years total experience required"
        self.assertEqual(decide(self.job, self.config).action, "review")


    def test_search_can_use_skill_only(self):
        self.job.experience = ""
        self.assertEqual(decide(self.job, self.config, check_experience=False).action, "apply")


    def test_parser(self):
        cases = {
            "3\u20135 yrs": Experience(3, 5),
            "3\u20145 years": Experience(3, 5),
            "2 to 5 years": Experience(2, 5),
            "Minimum 4 years": Experience(4),
            "at least 3.5 years": Experience(3.5),
            "3 years & above": Experience(3),
            "36-48 months": Experience(3, 4),
            "up to 4 years": Experience(0, 4),
            "5-3 years": None,
            "3 years or 5 years": None,
            "Salary 3-5 LPA": None,
            "": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_experience(text), expected)


    def test_experience_boundaries(self):
        self.assertTrue(Experience(2, 3.25).contains(3.25))
        self.assertFalse(Experience(2, 3.25).contains(3.26))
        self.assertFalse(Experience(4).contains(3.99))


    def test_config_validation(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "config.json"
            for change in ({"skills": []}, {"max_jobs": 0}, {"recommended_tabs": [0]},
                           {"matching_policy": "guess"},
                           {"company_blacklist": "Infosys"}, {"company_blacklist": [""]},
                           {"company_blacklist": ["   "]}, {"company_blacklist": ["---"]},
                           {"company_blacklist": [42]}, {"company_blacklist": None},
                           {"search_url": "https://naukri.com.evil.example/jobs"},
                           {"experience": {"years": 3.3, "months": 3, "respect_maximum": True}}):
                with self.subTest(change=change):
                    data = copy.deepcopy(self.config)
                    data.update(change)
                    write_json(path, data)
                    with self.assertRaises(ValueError):
                        load_config(path)



class ApplyOrHideTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.json")
        self.config.update(matching_policy="apply_or_hide", skills=["java", "spring boot"])
        self.job = Job("https://www.naukri.com/jd/?jobId=1", company="Example",
                       experience="3-5 years", description="Java backend development")


    def test_keyskills_cross_overrides_keyword_match(self):
        self.job.keyskills = "mismatched"
        decision = decide(self.job, self.config)
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.mismatch, "skills")
        self.assertIn("cross", decision.reason)


    def test_keyskills_check_can_qualify_without_description_keywords(self):
        self.job.keyskills = "matched"
        for description in ("Specialized platform development", ""):
            with self.subTest(description=description):
                self.job.description = description
                self.assertEqual(decide(self.job, self.config).action, "apply")


    def test_missing_badge_uses_keywords_and_never_queues_review(self):
        for description, action in (("Java development", "apply"), ("JavaScript only", "skip"), ("", "skip")):
            with self.subTest(description=description):
                self.job.description = description
                self.assertEqual(decide(self.job, self.config).action, action)


    def test_conflicting_badges_are_hidden_not_guessed(self):
        self.job.keyskills = "conflicting"
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_unknown_experience_proceeds_only_on_positive_skills(self):
        self.job.experience = "Not disclosed"
        decision = decide(self.job, self.config)
        self.assertEqual(decision.action, "apply")
        self.assertIn("experience field unavailable", decision.reason)
        self.job.description = ""
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_detail_experience_takes_priority_over_card(self):
        self.job.card_experience = "5-8 years"
        self.assertEqual(decide(self.job, self.config).action, "apply")
        self.job.experience, self.job.card_experience = "5-8 years", "3-5 years"
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_experience_and_blacklist_still_exclude_positive_badges(self):
        self.job.keyskills = "matched"
        self.job.experience = "5+ years"
        self.assertEqual(decide(self.job, self.config).action, "skip")
        self.job.experience = "3-5 years"
        self.job.description = "Java developer; minimum 5 years experience"
        self.assertEqual(decide(self.job, self.config).action, "skip")
        self.job.company = "Infosys"
        self.assertEqual(decide(self.job, self.config).action, "blacklisted")
        self.job.company = ""
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_ambiguous_description_is_hidden_not_queued(self):
        self.job.description = "Java, 3 years relevant experience or 5 years total experience"
        self.assertEqual(decide(self.job, self.config).action, "skip")


    def test_legacy_config_defaults_to_strict(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "config.json"
            self.config.pop("matching_policy")
            write_json(path, self.config)
            self.assertEqual(load_config(path)["matching_policy"], "strict")



class MasterTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "master.json"
        self.data = {
            "legacy_imported": True,
            "answers": {"experience in java": "3", "current salary": "100", "expected salary": "200"},
            "aliases": {}, "defaults": {"text": "NA", "number": None, "radio": None},
            "default_rules": [], "pending": {},
        }
        write_json(self.path, self.data)
        self.master = QAMaster(self.path)


    def resolve(self, text, kind="text"):
        return self.master.resolve(text, kind, [], "https://www.naukri.com/job-listings-test-123456789012")


    def test_known_variation_is_not_shadowed_by_empty_key(self):
        self.data["answers"]["How many years of experience do you have in Java?"] = ""
        write_json(self.path, self.data)
        self.assertEqual(self.resolve("How many years of experience do you have in Java?"), ("3", "master"))


    def test_no_fuzzy_java_to_javascript(self):
        answer, source = self.resolve("How many years of experience do you have in JavaScript?", "number")
        self.assertIsNone(answer)
        self.assertIn("no configured", source)
        self.assertIn("How many years of experience do you have in JavaScript?", read_json(self.path)["pending"])


    def test_yes_no_question_not_given_numeric_experience(self):
        self.assertIsNone(self.resolve("Do you have experience in Java?", "radio")[0])


    def test_numeric_chatbot_question_does_not_get_text_default(self):
        question = "How many years of experience do you have in Scala?"
        self.assertEqual(answer_kind(question, "text"), "number")
        self.assertIsNone(self.resolve(question, answer_kind(question, "text"))[0])
        self.assertEqual(answer_kind("Do you have experience in Scala?", "radio"), "radio")


    def test_current_and_expected_salary_are_distinct(self):
        self.assertEqual(self.resolve("What is your current salary?")[0], "100")
        self.assertEqual(self.resolve("What is your expected salary?")[0], "200")


    def test_unknown_text_saved_and_configured_default_used(self):
        self.assertEqual(self.resolve("Your comments?"), ("NA", "configured default"))
        stored = read_json(self.path)
        self.assertEqual(stored["answers"]["Your comments?"], "")
        self.assertIn("Your comments?", stored["pending"])


    def test_manual_edit_is_used_without_restart(self):
        self.resolve("Your comments?")
        stored = read_json(self.path)
        stored["answers"]["Your comments?"] = "Updated manually"
        write_json(self.path, stored)
        self.assertEqual(self.resolve("Your comments?"), ("Updated manually", "master"))


    def test_default_rule(self):
        self.data["default_rules"] = [{"pattern": r"^Your comments\?$", "kind": "text", "answer": "Ready"}]
        write_json(self.path, self.data)
        self.assertEqual(self.resolve("Your comments?"), ("Ready", "configured default rule"))


    def test_conflicts_do_not_pick_first(self):
        self.data["answers"]["Experience in Java?"] = "5"
        write_json(self.path, self.data)
        self.assertIsNone(self.resolve("experience in java")[0])


    def test_legacy_import_preserves_original(self):
        old = Path(self.folder.name) / "legacy.json"
        write_json(old, {"notice period": "30 days", "_default_yes_no": "Yes (for anything)", "total experience": "3"})
        original = old.read_bytes()
        self.data["legacy_imported"] = False
        self.data["answers"]["total experience"] = "3.25"
        write_json(self.path, self.data)
        master = QAMaster(self.path, old)
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(master.data["answers"]["total experience"], "3.25")
        self.assertNotIn("_default_yes_no", master.data["answers"])


    def test_options_exact_and_numeric_ranges(self):
        self.assertEqual(choose_options("No", ["Yes", "No"]), [1])
        self.assertEqual(choose_options("3.25", ["1-3", "3-5", "5-10"]), [1])
        self.assertEqual(choose_options(["Pune", "Mumbai"], ["Mumbai", "Pune"], True), [1, 0])
        self.assertEqual(choose_options(["Pune", "Mumbai"], ["Mumbai", "Delhi"]), [0])
        for answer, options in (("3", ["1-3", "3-5"]), ("Yes", ["Yesterday", "No"]), ("NA", ["Yes", "No"])):
            with self.assertRaises(AutomationError):
                choose_options(answer, options)


    def test_multi_select_missing_option_is_not_silently_dropped(self):
        with self.assertRaises(AutomationError):
            choose_options(["Pune", "Mumbai"], ["Mumbai", "Delhi"], True)



class PersistenceTests(unittest.TestCase):
    def test_summary_counts_unique_outcomes_not_progress_events(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, redirect_stdout(io.StringIO()):
            journal = Journal(Path(folder))
            scope = "Tab 2: Applies (100)"
            journal.start_scope(scope, 100)
            for number in range(100):
                job = Job(f"https://www.naukri.com/jd/?jobId={number}", company="Example", tab=scope)
                journal.discover(job)
                journal.event(job, "matched", "matched")
                if number < 20:
                    journal.mark(job, "attempting", "click pending")
                    journal.event(job, "apply_clicked", "clicked")
                    journal.mark(job, "applied", "confirmed")
                else:
                    journal.event(job, "skip", "mismatch")
                    journal.event(job, "hidden", "hidden")
                self.assertEqual(job.number, number + 1)
            counts = journal.summary(scope)
            self.assertEqual(counts["found"], 100)
            self.assertEqual(counts["processed"], 100)
            self.assertEqual(counts["applied"], 20)
            self.assertEqual(counts["skipped"], 80)
            self.assertEqual(counts["hidden"], 80)
            self.assertEqual(counts["pending"], 0)
            journal.finish()
            report = journal.summary_path.read_text(encoding="utf-8")
            self.assertIn("Site tab count: 100", report)
            self.assertIn("Total jobs found: 100", report)
            self.assertIn("Applied successfully: 20", report)
            self.assertIn("Skipped: 80", report)


    def test_summary_keeps_review_external_dry_run_and_unprocessed_separate(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, redirect_stdout(io.StringIO()):
            journal = Journal(Path(folder))
            statuses = ["applied", "skip", "review", "unverified", "external", "would_apply",
                        "attempting", None]
            for number, status in enumerate(statuses):
                job = Job(f"https://www.naukri.com/jd/?jobId={number}", tab="Search")
                journal.discover(job)
                if status:
                    journal.event(job, status, "test")
            counts = journal.summary()
            self.assertEqual(counts, {"found": 8, "processed": 7, "not_processed": 1,
                                     "pending": 1, "hidden": 0, "applied": 1, "skipped": 1,
                                     "review": 1, "failed": 1, "external": 1, "dry_run": 1})
            self.assertEqual(sum(counts[key] for key in ("applied", "skipped", "review", "failed",
                             "external", "dry_run", "pending", "not_processed")), counts["found"])


    def test_duplicate_tab_counts_do_not_overwrite_global_success_or_number(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, redirect_stdout(io.StringIO()):
            journal = Journal(Path(folder))
            first = Job("https://www.naukri.com/jd/?jobId=1", tab="Tab 1")
            journal.event(first, "applied", "confirmed")
            second = Job(first.url, tab="Tab 2")
            journal.discover(second)
            journal.event(second, "duplicate", "processed in tab 1")
            self.assertEqual(second.number, first.number)
            self.assertEqual(journal.summary("Tab 2")["skipped"], 1)
            self.assertEqual(journal.summary("Tab 1")["applied"], 1)
            self.assertEqual(journal.summary()["applied"], 1)
            self.assertEqual(journal.summary()["found"], 1)
            self.assertEqual(journal.summary()["skipped"], 0)


    def test_console_labels_separate_match_click_success_and_review(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            journal = Journal(Path(folder))
            job = Job("https://www.naukri.com/jd/?jobId=1", "Developer", "Example")
            output = io.StringIO()
            with redirect_stdout(output):
                for status in ("matched", "attempting", "apply_clicked", "review", "skip",
                               "blacklisted", "unverified", "already_applied", "applied"):
                    journal.event(job, status, "test")
            lines = output.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("MATCHED (NOT APPLIED) |"))
            self.assertTrue(lines[1].startswith("APPLYING (NOT CONFIRMED) |"))
            self.assertTrue(lines[2].startswith("APPLY CLICKED - AWAITING CONFIRMATION |"))
            self.assertTrue(lines[3].startswith("SKIPPED - KEPT FOR REVIEW (NOT APPLIED) |"))
            self.assertTrue(lines[4].startswith("SKIPPED (NOT APPLIED) |"))
            self.assertTrue(lines[5].startswith("SKIPPED - BLACKLISTED COMPANY |"))
            self.assertTrue(lines[6].startswith("APPLICATION FAILED / UNCONFIRMED |"))
            self.assertNotIn("NOT APPLIED", lines[6])
            self.assertTrue(lines[7].startswith("SKIPPED - ALREADY APPLIED |"))
            self.assertEqual(sum("APPLIED SUCCESSFULLY" in line for line in lines), 1)
            events = [json.loads(line) for line in journal.events.read_text().splitlines()]
            self.assertEqual(events[0]["status"], "matched")
            self.assertEqual(events[-1]["status"], "applied")


    def test_urls_and_job_identity(self):
        self.assertFalse(naukri_url("https://naukri.com.evil.example/"))
        self.assertFalse(naukri_url("https://example.com/naukri.com"))
        self.assertTrue(naukri_url("https://www.naukri.com/job-listings-test-123456789012"))
        self.assertEqual(job_key("https://www.naukri.com/job-listings-one-123456789012?src=a"),
                         job_key("https://www.naukri.com/job-listings-two-123456789012?src=b"))
        self.assertEqual(job_key("https://www.naukri.com/jd/?jobId=123"), "job:123")


    def test_tab_order_preserved_and_validated(self):
        self.assertEqual(parse_tabs("2,1,2"), [2, 1])
        for invalid in ("0", "", "1,,2", "abc", [True], []):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_tabs(invalid)


    def test_only_confirmed_jobs_in_applied_report(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            journal = Journal(Path(folder))
            first = Job("https://www.naukri.com/job-listings-first-123456789012", "Developer", "A|B", "3-5", "Pune")
            second = Job("https://www.naukri.com/job-listings-second-123456789013", "Unverified", "Other")
            journal.mark(first, "applied", "explicit job confirmation")
            journal.mark(second, "unverified", "modal disappeared")
            journal.external(second, "https://careers.example.com/123", "not submitted")
            journal.finish()
            report = (Path(folder) / f"{journal.day}_applied_jobs.md").read_text(encoding="utf-8")
            self.assertIn("Developer", report)
            self.assertIn("A\\|B", report)
            self.assertNotIn("Unverified", report)
            self.assertIn("careers.example.com", (Path(folder) / f"{journal.day}_job_Links.md").read_text())
            resumed = Journal(Path(folder))
            self.assertTrue(resumed.held(second))


    def test_corrupt_state_not_silently_reset(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            (Path(folder) / "applications.json").write_text("broken")
            with self.assertRaises(json.JSONDecodeError):
                Journal(Path(folder))



if __name__ == "__main__":
    unittest.main()

