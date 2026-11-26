"""Offline browser integration tests: every request is fulfilled by a fixture."""
import json
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout


from playwright.sync_api import sync_playwright


from browser import Site
from core import ROOT, AutomationError, Job, Journal, QAMaster, SiteAccessError, load_config, read_json, write_json
from workflows import Runner



BASE = "https://www.naukri.com"



def job_url(number):
    return f"{BASE}/job-listings-developer-{number:012d}"



def card(number, description="Java developer", experience="3-5 Yrs", checkbox=False):
    check = f'<input type="checkbox" data-job="{number}" onchange="updateCount()">' if checkbox else ""
    return f"""
    <article class="jobTuple" data-number="{number}">
      <a href="{job_url(number)}" title="Developer {number}">Developer {number}</a>
      <a class="subTitle">Company {number}</a><span class="expwdth">{experience}</span>
      <span class="locWdth">Pune</span><p>{description}</p>{check}
      <button onclick="this.closest('article').remove()">Hide</button>
    </article>"""



def detail(number, description="Develop Java and Spring Boot services.", applied=False, action=None):
    action = action if action is not None else (
        "<span>Applied</span>" if applied else '<button id="apply-button" onclick="window.clicked=true">Apply</button>')
    return f"""<!doctype html><html><body>
    <div class="styles_job-header-container__test">
    <div class="styles_jhc__top__test">
      <h1>Developer {number}</h1>
      <div class="styles_jd-header-comp-name__test"><a>Company {number}</a></div>
      <div class="styles_jhc__exp__test">3-5 years</div>
      <span class="styles_jhc__location__test">Pune</span>
    </div>
    <div class="styles_jhc__bottom__test">{action}</div>
    </div>
    <div class="styles_JDC__dang-inner-html__test">{description}</div>
    <aside>Related job: JavaScript, 10 years</aside>
    </body></html>"""



def score(label, icon):
    return f'<div class="styles_MS__details__test"><i class="{icon}"></i><span>{label}</span></div>'



class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        config = load_config(ROOT / "config.json")
        # Use the same executable selection as production, but headless for tests.
        executable = config["browser_executable"]
        if not executable and not Path(cls.playwright.chromium.executable_path).exists():
            executable = config["fallback_executable"]
        cls.browser = cls.playwright.chromium.launch(headless=True, **(
            {"executable_path": executable} if executable else {}))


    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()


    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.config = load_config(ROOT / "config.json")
        self.config["skills"] = ["java", "spring boot", "springboot"]
        self.config["matching_policy"] = "strict"
        self.config["recommended_apply_mode"] = "batch"
        self.config["recommended_tabs"] = [1, 2]
        self.config.update(result_timeout_ms=700, action_timeout_ms=1000, action_delay_ms=0)
        self.master_path = Path(self.folder.name) / "qa.json"
        write_json(self.master_path, {
            "legacy_imported": True,
            "answers": {"experience in java": "3.25", "Do you speak Tamil?": "No",
                        "Preferred location": ["Pune", "Mumbai"], "Your name": "Test User",
                        "Technologies": ["Java", "Spring Boot"]},
            "aliases": {}, "defaults": {"text": "NA", "number": None, "radio": None, "select": None},
            "default_rules": [], "pending": {},
        })
        self.journal = Journal(Path(self.folder.name) / "output")
        self.site = Site(self.context, self.config, self.journal, QAMaster(self.master_path))
        self.routes = {}
        self.applied = set()
        self.submissions = []
        self.failed_jobs = set()


        def route(request):
            url = request.request.url
            if url == BASE + "/fixture-apply":
                numbers = request.request.post_data_json
                self.submissions.append(numbers)
                self.applied.update(n for n in numbers if n not in self.failed_jobs)
                request.fulfill(json={"ok": True})
            elif url in self.routes:
                request.fulfill(content_type="text/html", body=self.routes[url])
            elif match := re.search(r"/job-listings-developer-(\d+)$", url):
                number = int(match[1])
                request.fulfill(content_type="text/html", body=detail(number, applied=number in self.applied))
            else:
                request.fulfill(status=404, content_type="text/plain", body="Fixture route missing")


        self.context.route("**/*", route)
        self.page = self.context.new_page()


    def show(self, html, path="/fixture"):
        url = BASE + path
        self.routes[url] = html
        self.site.goto(self.page, url)


    def events(self):
        return [json.loads(line) for line in self.journal.events.read_text(encoding="utf-8").splitlines()]


    def test_apply_and_applied_badge_are_found_in_header_bottom_sibling(self):
        self.show(detail(1, action='<button id="apply-button" onclick="this.textContent=\'Applied\'">Apply</button>')
                  + '<aside><button>Apply</button></aside>')
        self.assertEqual(self.page.locator("[class*='jhc__top__'] button").count(), 0)
        button = self.site.action(self.page, re.compile("^apply$", re.I))
        self.assertIsNotNone(button)
        button.click()
        self.assertTrue(self.site.applied(self.page))
        self.assertEqual(self.page.locator("aside button").inner_text(), "Apply")


    def test_keyskills_check_ignores_neighboring_cross_icons(self):
        self.show(detail(1) + score("Early Applicant", "ni-icon-crossMatchscore")
                  + score("Keyskills", "ni-icon-check_circle")
                  + score("Location", "ni-icon-crossMatchscore"))
        self.assertEqual(self.site.keyskills_status(self.page), "matched")


    def test_keyskills_cross_ignores_neighboring_check_icons_and_supports_typo(self):
        for icon in ("ni-icon-crossMatchscore", "ni-icon-corssMatchscore"):
            with self.subTest(icon=icon):
                self.show(detail(1) + score("Early Applicant", "ni-icon-check_circle")
                          + score("Keyskills", icon) + score("Work Experience", "ni-icon-check_circle"))
                self.assertEqual(self.site.keyskills_status(self.page), "mismatched")


    def test_missing_and_conflicting_keyskills_icons_are_not_positive_matches(self):
        self.show(detail(1) + score("Location", "ni-icon-check_circle"))
        self.assertEqual(self.site.keyskills_status(self.page), "unknown")
        self.show(detail(1) + score("Keyskills", "ni-icon-crossMatchscore ni-icon-check_circle"))
        self.assertEqual(self.site.keyskills_status(self.page), "conflicting")
        self.show(detail(1) + score("Keyskills", "ni-icon-check_circle") +
                  '<div style="display:none">' + score("Keyskills", "ni-icon-crossMatchscore") + "</div>")
        self.assertEqual(self.site.keyskills_status(self.page), "matched")


    def test_positive_keyskills_can_load_without_description(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.routes[job_url(1)] = detail(1).replace('class="styles_JDC__dang-inner-html__test"', 'class="unavailable"') + score(
            "Keyskills", "ni-icon-check_circle")
        job = Job(job_url(1))
        self.site.detail(self.page, job)
        self.assertEqual(job.keyskills, "matched")
        self.assertEqual(job.description, "")
        self.assertEqual(job.company, "Company 1")


    def test_keyskills_policy_applies_checks_hides_crosses_without_review(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.show(self.recommended(3))


        def badge_detail(request):
            number = int(request.request.url.rsplit("-", 1)[1])
            icon = "ni-icon-crossMatchscore" if number == 2 else "ni-icon-check_circle"
            request.fulfill(content_type="text/html", body=detail(
                number, description="Java development" if number == 2 else "Specialized platform",
                applied=number in self.applied) + score("Keyskills", icon))


        self.context.route("**/job-listings-developer-*", badge_detail)
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.submissions, [[1, 3]])
        self.assertEqual(self.page.locator("article").count(), 2)
        self.assertEqual(self.journal.summary()["applied"], 2)
        self.assertEqual(self.journal.summary()["hidden"], 1)
        self.assertEqual(self.journal.summary()["review"], 0)
        self.assertNotIn("review", [event["status"] for event in self.events()])


    def test_recommended_checkbox_does_not_require_detail_apply_and_plain_bulk_label_works(self):
        self.config["matching_policy"] = "apply_or_hide"
        html = self.recommended(1).replace(
            "'Apply ' + document.querySelectorAll('input:checked').length + ' Jobs'", "'Apply'")
        self.show(html)


        def no_direct_apply(request):
            request.fulfill(content_type="text/html", body=detail(
                1, action="<span>Applied</span>" if 1 in self.applied else ""))


        self.context.route(job_url(1), no_direct_apply)
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.submissions, [[1]])
        self.assertEqual(self.journal.summary()["applied"], 1)


    def test_unavailable_job_redirect_is_hidden_not_queued(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.show(self.recommended(1))
        self.routes[BASE + "/search-results"] = card(99)
        self.context.route(job_url(1), lambda request: request.fulfill(
            status=200, content_type="text/html", body=f"<script>location.href='{BASE}/search-results';</script>"))
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 0)
        self.assertEqual(self.journal.summary()["hidden"], 1)
        self.assertEqual(self.journal.summary()["review"], 0)
        self.assertEqual(self.submissions, [])


    def test_login_failure_stops_without_hiding_jobs(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.show(self.recommended(1))
        self.routes[job_url(1)] = '<input type="password">'
        with self.assertRaises(SiteAccessError):
            Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 1)
        self.assertEqual(self.journal.summary()["failed"], 1)
        self.assertEqual(self.journal.summary()["review"], 0)
        self.assertEqual(self.submissions, [])


    def test_apply_or_hide_policy_hides_blacklisted_company(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.show(self.recommended(1).replace("Company 1", "Infosys"))
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 0)
        self.assertEqual(self.journal.summary()["hidden"], 1)
        self.assertEqual(self.submissions, [])


    def test_apply_or_hide_dry_run_never_hides_cross_badge(self):
        self.config["matching_policy"] = "apply_or_hide"
        self.show(self.recommended(1))
        self.routes[job_url(1)] = detail(1) + score("Keyskills", "ni-icon-crossMatchscore")
        Runner(self.site, self.page, False).walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 1)
        self.assertEqual(self.page.locator("input:checked").count(), 0)
        self.assertEqual(self.journal.summary()["skipped"], 1)
        self.assertEqual(self.journal.summary()["hidden"], 0)
        self.assertEqual(self.journal.summary()["review"], 0)
        self.assertEqual(self.submissions, [])


    def test_blacklisted_card_never_opens_applies_or_hides_in_either_workflow(self):
        self.show(self.recommended(1).replace("Company 1", "Infosys Ltd."))
        for recommended in (False, True):
            for live in (False, True):
                with self.subTest(recommended=recommended, live=live):
                    job = self.site.jobs(self.page)[0]
                    with patch.object(self.site, "detail") as open_detail, patch.object(self.site, "hide") as hide:
                        self.assertFalse(Runner(self.site, self.page, live).evaluate(job, recommended))
                    open_detail.assert_not_called()
                    hide.assert_not_called()
        self.assertEqual(self.page.locator("article").count(), 1)
        self.assertEqual(self.page.locator("input:checked").count(), 0)
        self.assertTrue(all(event["status"] == "blacklisted" for event in self.events()))
        self.assertEqual(self.journal.state, {})


    def test_blacklisted_detail_is_skipped_for_single_job_and_recommended(self):
        self.routes[job_url(1)] = detail(1).replace("Company 1", "Tata Consultancy Services Limited")
        self.show(self.recommended(1))
        for recommended in (False, True):
            with self.subTest(recommended=recommended):
                with patch.object(self.site, "action") as action, patch.object(self.site, "hide") as hide:
                    self.assertFalse(Runner(self.site, self.page, True).evaluate(Job(job_url(1)), recommended))
                action.assert_not_called()
                hide.assert_not_called()
        self.assertTrue(all(event["status"] == "blacklisted" for event in self.events()))
        self.assertEqual(self.journal.state, {})


    def test_blacklist_prevents_company_site_link_opening(self):
        self.routes[job_url(1)] = detail(1, action='<a href="https://careers.example.com/1">Apply on company site</a>').replace(
            "Company 1", "Infosys")
        with patch.object(self.site, "external") as external:
            self.assertFalse(Runner(self.site, self.page, True).evaluate(Job(job_url(1)), False))
        external.assert_not_called()
        self.assertEqual(self.journal.links, {})


    def test_blacklisted_job_is_never_added_or_submitted_in_batch(self):
        self.show(self.recommended(1).replace("Company 1", "TCS"))
        runner = Runner(self.site, self.page, True)
        job = self.site.jobs(self.page)[0]
        runner.add_batch(job)
        self.assertEqual(runner.pending, [])
        self.assertEqual(self.page.locator("input:checked").count(), 0)
        runner.pending = [job]
        with self.assertRaises(AutomationError):
            runner.flush()
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.journal.state, {})


    def test_recommended_batch_excludes_blacklisted_company_without_hiding(self):
        self.show(self.recommended(3).replace("Company 2", "Infosys"))
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertEqual(self.submissions, [[1, 3]])
        self.assertEqual(self.page.locator("article").count(), 3)
        self.assertNotIn(Job(job_url(2)).key, self.journal.state)
        self.assertEqual(sum(event["status"] == "applied" for event in self.events()), 2)


    def test_missing_company_with_active_blacklist_is_kept_for_review(self):
        self.routes[job_url(1)] = detail(1).replace("<a>Company 1</a>", "")
        output = io.StringIO()
        with redirect_stdout(output):
            Runner(self.site, self.page, True).evaluate(Job(job_url(1)), False)
        self.assertIn("SKIPPED - KEPT FOR REVIEW (NOT APPLIED)", output.getvalue())
        self.assertNotIn("APPLY CLICKED", output.getvalue())
        self.assertEqual(self.journal.state, {})


    def test_live_direct_success_logs_match_click_then_confirmed_success(self):
        self.routes[job_url(1)] = detail(1, action="""<button id="apply-button"
            onclick="this.textContent='Applied'">Apply</button>""")
        output = io.StringIO()
        with redirect_stdout(output):
            Runner(self.site, self.page, True).evaluate(Job(job_url(1)), False)
        statuses = [event["status"] for event in self.events()]
        self.assertEqual(statuses, ["matched", "attempting", "apply_clicked", "applied"])
        self.assertIn("MATCHED (NOT APPLIED)", output.getvalue())
        self.assertIn("APPLIED SUCCESSFULLY", output.getvalue())
        self.assertLess(output.getvalue().index("APPLY CLICKED"), output.getvalue().index("APPLIED SUCCESSFULLY"))


    def test_search_submits_each_job_and_all_popup_answers_before_next_job(self):
        self.show(card(1) + card(2) + card(3))
        popup = """
          <button id="apply-button" onclick="start()">Apply</button>
          <script>
          let step = 0;
          function start() {
            document.body.insertAdjacentHTML('beforeend', `<div class="_chatBotContainer">
              <ul><li class="botItem chatbot_ListItem"><div class="botMsg msg">Experience in Java?</div></li></ul>
              <div class="textArea" contenteditable="true"></div>
              <div class="sendMsg" onclick="save()">Save</div></div>`);
          }
          async function save() {
            const input = document.querySelector('.textArea');
            if (step === 0) {
              if (input.innerText !== '3.25') throw new Error('Wrong experience answer');
              step++;
              input.innerText = '';
              document.querySelector('._chatBotContainer ul').insertAdjacentHTML('beforeend',
                '<li class="botItem chatbot_ListItem"><div class="botMsg msg">Your name</div></li>');
            } else {
              if (input.innerText !== 'Test User') throw new Error('Wrong name answer');
              await fetch('/fixture-apply', {method:'POST',
                headers:{'Content-Type':'application/json'}, body:JSON.stringify([JOB_NUMBER])});
              document.querySelector('._chatBotContainer').remove();
              document.querySelector('#apply-button').textContent = 'Applied';
            }
          }
          </script>"""
        for number in (1, 2, 3):
            self.routes[job_url(number)] = detail(number, action=popup.replace("JOB_NUMBER", str(number)))
        runner = Runner(self.site, self.page, True)
        read_detail = self.site.detail


        def verify_previous_then_open(page, job):
            number = next(n for n in (1, 2, 3) if job.url == job_url(n))
            self.assertEqual(self.submissions, [[n] for n in range(1, number)])
            for previous in range(1, number):
                self.assertEqual(self.journal.state[Job(job_url(previous)).key]["status"], "applied")
            return read_detail(page, job)


        output = io.StringIO()
        with redirect_stdout(output), patch.object(self.site, "detail", side_effect=verify_previous_then_open), \
                patch.object(runner, "add_batch") as add_batch, patch.object(runner, "end_page_batch") as flush:
            runner.walk(recommended=False)
        add_batch.assert_not_called()
        flush.assert_not_called()
        self.assertEqual(self.submissions, [[1], [2], [3]])
        self.assertEqual(runner.pending, [])
        self.assertNotIn("BATCH", output.getvalue())
        self.assertEqual(output.getvalue().count("APPLIED SUCCESSFULLY"), 3)
        for number in (1, 2, 3):
            events = [event for event in self.events() if event["job"]["url"] == job_url(number)]
            self.assertEqual([event["status"] for event in events], [
                "matched", "attempting", "apply_clicked", "question", "answer_filled", "answer_submitting",
                "question", "answer_filled", "answer_submitting", "applied"])
            self.assertEqual([event["answer"] for event in events if event["status"] == "question"],
                             ["3.25", "Test User"])


    def test_search_continues_to_next_job_when_submission_is_unconfirmed(self):
        # Previously this test asserted that an unconfirmed application STOPPED the run.
        # Now walk() catches AutomationError per-job, logs it, and continues to job 2.
        self.show(card(1) + card(2))
        runner = Runner(self.site, self.page, True)
        with patch.object(self.site, "detail", wraps=self.site.detail) as read_detail:
            runner.walk(recommended=False)  # must NOT raise
        # Both jobs were attempted
        self.assertEqual(read_detail.call_count, 2)
        self.assertEqual(self.journal.state[Job(job_url(1)).key]["status"], "unverified")
        # Job 2 has no Apply button in fixture → review/skipped, but it was opened
        self.assertIn(Job(job_url(2)).key, self.journal.state)


    def test_click_without_confirmation_is_review_not_success(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(AutomationError):
            Runner(self.site, self.page, True).evaluate(Job(job_url(1)), False)
        self.assertEqual(self.journal.state[Job(job_url(1)).key]["status"], "unverified")
        self.assertIn("APPLICATION FAILED / UNCONFIRMED", output.getvalue())
        self.assertNotIn("APPLIED SUCCESSFULLY", output.getvalue())


    def test_missing_or_ambiguous_apply_controls_log_skipped_for_review(self):
        for action in ("", "<button>Apply</button><button>Apply</button>"):
            with self.subTest(action=action):
                self.routes[job_url(1)] = detail(1, action=action)
                output = io.StringIO()
                with redirect_stdout(output):
                    Runner(self.site, self.page, True).evaluate(Job(job_url(1)), False)
                self.assertIn("SKIPPED - KEPT FOR REVIEW (NOT APPLIED)", output.getvalue())
                self.assertNotIn("APPLIED SUCCESSFULLY", output.getvalue())
                self.assertNotIn("APPLY CLICKED", output.getvalue())
        self.assertEqual(self.journal.state, {})


    def recommended(self, count):
        cards = "".join(card(i, checkbox=True) for i in range(1, count + 1))
        return cards + """
        <button class="multi-apply-button" onclick="applyBatch()">Apply 0 Jobs</button>
        <script>
        function updateCount() {
          document.querySelector('.multi-apply-button').textContent =
            'Apply ' + document.querySelectorAll('input:checked').length + ' Jobs';
        }
        async function applyBatch() {
          const ids = [...document.querySelectorAll('input:checked')].map(e => Number(e.dataset.job));
          await fetch('/fixture-apply', {method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify(ids)});
          document.querySelectorAll('input:checked').forEach(e => e.checked = false);
          updateCount();
        }
        </script>"""


    def test_description_excludes_related_jobs_and_skeletons(self):
        self.show('<div class="srp-jobtuple-wrapper"><div class="animated-background"></div></div>' + card(1))
        self.assertEqual(len(self.site.jobs(self.page)), 1)
        job = self.site.jobs(self.page)[0]
        self.site.detail(self.page, job)
        self.assertEqual(job.experience, "3-5 years")
        self.assertNotIn("JavaScript", job.description)
        self.assertEqual(job.company, "Company 1")
        self.assertEqual(job.location, "Pune")


    def test_company_wrapper_matches_captured_recommended_dom(self):
        self.show(card(1).replace('<a class="subTitle">Company 1</a>',
                  '<div class="companyInfo"><span class="companyWrapper">Example Software</span>'
                  '<span>4.5 Reviews</span></div>'))
        self.assertEqual(self.site.jobs(self.page)[0].company, "Example Software")


    def test_default_tabs_finish_first_before_second_and_count_duplicates(self):
        first_cards = card(1, checkbox=True) + card(2, checkbox=True)
        second_cards = card(2, checkbox=True) + card(3, checkbox=True)
        html = """
          <div role="tablist">
            <button role="tab" aria-selected="true" onclick="choose(1)">Handpicked (2)</button>
            <button role="tab" aria-selected="false" onclick="choose(2)">Applies (2)</button>
          </div><div id="jobs">""" + first_cards + "</div>" + self.recommended(0) + """
          <script>
          const tabJobs = {1: FIRST_CARDS, 2: SECOND_CARDS};
          function choose(number) {
            document.querySelectorAll('[role=tab]').forEach((tab, i) =>
              tab.setAttribute('aria-selected', String(i + 1 === number)));
            document.querySelector('#jobs').innerHTML = tabJobs[number];
            updateCount();
          }
          </script>"""
        html = html.replace("FIRST_CARDS", json.dumps(first_cards)).replace("SECOND_CARDS", json.dumps(second_cards))
        self.routes[self.config["recommended_url"]] = html
        self.site.goto(self.page, self.config["recommended_url"])
        catalog = self.site.tabs(self.page)
        runner = Runner(self.site, self.page, True)
        select = self.site.select_tab


        def verify_previous_tab(page, tabs, number):
            self.assertEqual(self.submissions, [] if number == 1 else [[1, 2]])
            return select(page, tabs, number)


        with patch.object(self.site, "select_tab", side_effect=verify_previous_tab):
            runner.recommended_tabs(catalog, self.config["recommended_tabs"])
        self.assertEqual(self.submissions, [[1, 2], [3]])
        self.assertEqual(self.journal.summary()["found"], 3)
        self.assertEqual(self.journal.summary()["applied"], 3)
        second = self.journal.summary("Tab 2: Applies (2)")
        self.assertEqual(second["found"], 2)
        self.assertEqual(second["applied"], 1)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(self.journal.advertised["Tab 2: Applies (2)"], 2)


    def test_recommended_hides_mismatches_and_submits_scoped_feedback(self):
        feedback = """
          <div class="feedback" style="display:none">
            <a onclick="this.nextElementSibling.style.display='block'">Tell Us Why</a>
            <div class="reasons" style="display:none">
              <span class="check-item" onclick="window.hideReason='Experience'">Experience</span>
              <span class="check-item" onclick="window.hideReason='Job role'">Job role</span>
              <textarea class="other-text-area"></textarea>
              <button class="submit-feedback" onclick="
                window.hideNote=this.previousElementSibling.value;
                this.parentElement.remove()">Submit</button>
            </div>
          </div>"""
        first = card(1).replace("this.closest('article').remove()",
                                "this.closest('article').querySelector('.feedback').style.display='block'")
        first = first.replace("</article>", feedback + "</article>")
        for mismatch in ("experience", "skills"):
            with self.subTest(mismatch=mismatch):
                self.show(first + card(2))
                if mismatch == "experience":
                    self.routes[job_url(1)] = detail(1).replace("3-5 years", "5-8 years")
                    self.page.locator("article").first.locator(".expwdth").evaluate("e => e.textContent='5-8 Yrs'")
                else:
                    self.routes[job_url(1)] = detail(1, description="Sales and marketing only")
                job = self.site.jobs(self.page)[0]
                Runner(self.site, self.page, True).evaluate(job, recommended=True)
                self.assertEqual(self.page.evaluate("window.hideReason"), "Experience" if mismatch == "experience" else "Job role")
                self.assertTrue(self.page.evaluate("Boolean(window.hideNote)"))
                self.assertFalse(self.page.locator("article").nth(1).locator(".feedback").count())
                self.assertEqual(self.events()[-1]["status"], "hidden")
        self.assertEqual(self.journal.summary()["hidden"], 1)


    def test_job_limit_summary_includes_found_but_unprocessed_jobs(self):
        self.show(card(1) + card(2) + card(3))
        self.config["max_jobs"] = 1
        Runner(self.site, self.page, False).walk(recommended=False)
        counts = self.journal.summary()
        self.assertEqual(counts["found"], 3)
        self.assertEqual(counts["processed"], 1)
        self.assertEqual(counts["not_processed"], 2)
        self.assertEqual(counts["dry_run"], 1)
        self.assertEqual(counts["applied"], 0)


    def test_failed_hide_is_reported_and_next_recommended_job_is_processed(self):
        self.show(self.recommended(2).replace(">Hide</button>", ">Save</button>", 1))
        self.routes[job_url(1)] = detail(1, description="Sales and marketing only")
        Runner(self.site, self.page, True).walk(recommended=True)
        self.assertIn("hide_failed", [event["status"] for event in self.events()])
        self.assertEqual(self.submissions, [[2]])
        counts = self.journal.summary()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(counts["hidden"], 0)
        self.assertEqual(counts["applied"], 1)


    def test_listing_replacement_after_snapshot_keeps_job_metadata_together(self):
        self.show(card(1) + card(2))
        read_rows = self.site.listing_rows


        def capture_then_replace(page):
            rows = read_rows(page)
            page.locator("body").evaluate("(body, html) => body.innerHTML = html", card(3))
            return rows


        with patch.object(self.site, "listing_rows", side_effect=capture_then_replace):
            jobs = self.site.jobs(self.page)
        self.assertEqual([(job.url, job.company) for job in jobs], [
            (job_url(1), "Company 1"), (job_url(2), "Company 2")])
        self.assertIsNone(self.site.card_for(self.page, jobs[0]))
        self.assertEqual(self.submissions, [])


    def test_title_only_recommended_card_resolves_url_without_applying(self):
        self.show(f"""<article class="jobTuple" data-job-id="1">
          <p class="title" onclick="window.open('{job_url(1)}')">Developer 1</p>
          <a class="subTitle">Company 1</a><span class="expwdth">3-5 Yrs</span>
          <i class="naukicon-ot-checkbox"></i></article>""")
        signature = self.site.signature(self.page)
        job = self.site.jobs(self.page)[0]
        self.assertEqual(job.url, job_url(1))
        self.assertEqual(self.site.signature(self.page), signature)
        self.assertEqual(len(self.context.pages), 1)
        self.assertIsNotNone(self.site.card_for(self.page, job))
        self.assertEqual(self.submissions, [])


    def test_captured_old_checkbox_icon_state(self):
        self.show(card(1) + """<script>
        const icon = document.createElement('i');
        icon.className = 'naukicon naukicon-ot-checkbox';
        icon.textContent = 'checkbox';
        icon.onclick = () => icon.className = icon.className.includes('ot-checkbox') ?
          'naukicon naukicon-ot-Checked' : 'naukicon naukicon-ot-checkbox';
        document.querySelector('article').appendChild(icon);
        </script>""")
        job_card = self.site.cards(self.page)[0]
        self.assertFalse(self.site.selected(job_card))
        self.site.set_selected(job_card, True)
        self.assertTrue(self.site.selected(job_card))
        self.site.set_selected(job_card, False)
        self.assertFalse(self.site.selected(job_card))


    def test_title_only_replacement_is_not_treated_as_same_job(self):
        self.show(f"""<article class="jobTuple">
          <p class="title" onclick="window.open('{job_url(1)}')">Developer</p>
          <a class="subTitle">Company</a><span class="expwdth">3-5 Yrs</span>
          </article>""")
        job = self.site.jobs(self.page)[0]
        self.assertIsNotNone(self.site.card_for(self.page, job))
        self.page.locator("article").evaluate("e => e.removeAttribute('data-naukri-v2-job')")
        with self.assertRaises(AutomationError):
            self.site.card_for(self.page, job)


    def test_search_dry_run_paginates_without_any_submission(self):
        self.routes[BASE + "/page2"] = card(2) + '<div class="pagination"><a disabled>Next</a></div>'
        self.show(card(1) + '<div class="pagination"><a href="/page2">Next</a></div>')
        runner = Runner(self.site, self.page, live=False)
        runner.walk(recommended=False)
        self.assertEqual(len(runner.seen), 2)
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.journal.state, {})
        self.assertEqual(sum(event["status"] == "would_apply" for event in self.events()), 2)


    def test_recommended_dry_run_does_not_hide_or_check(self):
        self.routes[job_url(2)] = detail(2, description="JavaScript only role")
        self.show(self.recommended(3))
        runner = Runner(self.site, self.page, live=False)
        runner.walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 3)
        self.assertEqual(self.page.locator("input:checked").count(), 0)
        self.assertEqual(self.submissions, [])
        self.assertEqual(sum(event["status"] == "would_select" for event in self.events()), 2)


    def test_recommended_seven_jobs_submit_five_then_two(self):
        self.show(self.recommended(7))
        runner = Runner(self.site, self.page, live=True)
        runner.walk(recommended=True)
        self.assertEqual(self.submissions, [[1, 2, 3, 4, 5], [6, 7]])
        self.assertEqual(len(self.journal.state), 7)
        self.assertTrue(all(record["status"] == "applied" for record in self.journal.state.values()))


    def test_batch_failure_does_not_mark_every_job_applied(self):
        self.failed_jobs = {3}
        self.show(self.recommended(5))
        runner = Runner(self.site, self.page, live=True)
        with self.assertRaises(AutomationError):
            runner.walk(recommended=True)
        self.assertEqual(self.journal.state[Job(job_url(3)).key]["status"], "unverified")
        self.assertEqual(sum(row["status"] == "applied" for row in self.journal.state.values()), 4)
        self.assertEqual(len(self.submissions), 1)


    def test_extra_selected_job_prevents_batch_submit(self):
        self.show(self.recommended(2))
        for checkbox in self.page.locator("input[type=checkbox]").all():
            checkbox.check()
        runner = Runner(self.site, self.page, live=True)
        runner.pending = [Job(job_url(1), company="Company 1")]
        with self.assertRaises(AutomationError):
            runner.flush()
        self.assertEqual(self.submissions, [])


    def test_hide_only_targets_specific_job(self):
        self.show(self.recommended(2))
        self.site.hide(self.page, Job(job_url(2)))
        self.assertEqual([job.key for job in self.site.jobs(self.page)], [Job(job_url(1)).key])


    def test_unknown_experience_not_hidden(self):
        self.routes[job_url(1)] = detail(1).replace("3-5 years", "Not disclosed")
        self.show(self.recommended(1).replace("3-5 Yrs", "Not disclosed"))
        Runner(self.site, self.page, live=True).walk(recommended=True)
        self.assertEqual(self.page.locator("article").count(), 1)
        self.assertEqual(self.submissions, [])


    def test_delayed_chatbot_and_strict_success(self):
        html = detail(1, action="""<button id="apply-button" onclick="start()">Apply</button>
        <script>
        function start() {
          setTimeout(() => {
            const root = document.createElement('div');
            root.className = '_chatBotContainer';
            root.innerHTML = `<ul>
              <li class="botItem chatbot_ListItem"><div class="botMsg msg">Thank you for showing interest</div></li>
              <li class="botItem chatbot_ListItem"><div class="botMsg msg">How many years of experience do you have in Java?</div></li>
              </ul><div contenteditable="true" class="textArea"></div>
              <div class="sendMsg" onclick="finish(this)">Save</div>`;
            document.body.appendChild(root);
          }, 100);
        }
        function finish(e) {
          window.answer = document.querySelector('.textArea').innerText;
          e.closest('._chatBotContainer').remove();
          const success = document.createElement('div');
          success.textContent = 'Your application has been submitted successfully';
          document.body.appendChild(success);
        }
        </script>""")
        self.show(html)
        self.assertFalse(self.site.applied(self.page))
        self.site.action(self.page, re.compile("^apply$", re.I)).click()
        self.assertTrue(self.site.application_flow(self.page, Job(job_url(1))))
        self.assertEqual(self.page.evaluate("window.answer"), "3.25")


    def test_thank_you_greeting_does_not_mean_applied(self):
        self.show(detail(1) + '<div class="_chatBotContainer">Thank you for showing interest</div>')
        self.assertFalse(self.site.applied(self.page))
        self.assertFalse(self.site.application_flow(self.page, Job(job_url(1))))


    def test_slow_save_does_not_submit_same_question_twice(self):
        self.show("""<div class="_chatBotContainer">
          <li class="botItem chatbot_ListItem"><div class="botMsg msg">Experience in Java?</div></li>
          <div class="textArea" contenteditable="true"></div>
          <div class="sendMsg" onclick="window.saves=(window.saves||0)+1;
            setTimeout(() => {document.querySelector('._chatBotContainer').remove();
            document.body.insertAdjacentHTML('beforeend', '<p>Your application has been submitted successfully</p>')}, 300)">Save</div>
          </div>""")
        self.assertTrue(self.site.application_flow(self.page, Job(job_url(1))))
        self.assertEqual(self.page.evaluate("window.saves"), 1)


    def test_offscreen_radio_label_then_text_waits_for_enabled_save(self):
        self.show("""
          <style>.ssrc__radio {position:absolute; left:-10000px; width:1px; height:1px;}
          .send.disabled {pointer-events:none; opacity:0.5;}</style>
          <div class="chatbot_Drawer">
            <li class="botItem chatbot_ListItem"><div class="botMsg msg">Do you speak Tamil?</div></li>
            <div class="ssrc__radio-btn-container">
              <input id="Yes" type="radio" name="radio-button" value="Yes" class="ssrc__radio" onchange="enableSave()">
              <label for="Yes" class="ssrc__label">Yes</label>
            </div>
            <div class="ssrc__radio-btn-container">
              <input id="No" type="radio" name="radio-button" value="No" class="ssrc__radio" onchange="enableSave()">
              <label for="No" class="ssrc__label">No</label>
            </div>
            <div class="sendMsgbtn_container"><div class="send disabled">
              <div class="sendMsg" tabindex="0" onclick="save()">Save</div>
            </div></div>
          </div>
          <script>
          window.saves = 0;
          window.prematureSaves = 0;
          function enableSave() {
            setTimeout(() => document.querySelector('.send').classList.remove('disabled'), 150);
          }
          function save() {
            if (document.querySelector('.send').classList.contains('disabled')) {
              window.prematureSaves++;
              return;
            }
            window.saves++;
            const root = document.querySelector('.chatbot_Drawer');
            if (window.saves === 1) {
              window.radioAnswer = document.querySelector('input:checked').value;
              root.innerHTML = `<li class="botItem chatbot_ListItem">
                <div class="botMsg msg">Experience in Java?</div></li>
                <div class="textArea" contenteditable="true" oninput="enableSave()"></div>
                <div class="sendMsgbtn_container"><div class="send disabled">
                  <div class="sendMsg" tabindex="0" onclick="save()">Save</div></div></div>`;
            } else {
              window.textAnswer = document.querySelector('.textArea').innerText;
              root.remove();
              document.body.insertAdjacentHTML('beforeend',
                '<p>Your application has been submitted successfully</p>');
            }
          }
          </script>""")
        self.assertTrue(self.page.locator("#No").is_visible())
        self.assertLess(self.page.locator("#No").bounding_box()["x"], 0)
        self.assertFalse(self.site.control_ready(self.page.locator(".sendMsg")))
        self.assertTrue(self.site.application_flow(self.page, Job(job_url(1))))
        self.assertEqual(self.page.evaluate("window.radioAnswer"), "No")
        self.assertEqual(self.page.evaluate("window.textAnswer"), "3.25")
        self.assertEqual(self.page.evaluate("window.saves"), 2)
        self.assertEqual(self.page.evaluate("window.prematureSaves"), 0)


    def test_custom_save_disabled_ancestor_is_not_treated_as_enabled(self):
        self.show('<div class="send disabled"><div class="sendMsg" tabindex="0">Save</div></div>')
        save = self.page.locator(".sendMsg")
        self.assertTrue(save.is_enabled())
        self.assertFalse(self.site.control_ready(save))
        self.page.locator(".send").evaluate("e => e.classList.remove('disabled')")
        self.assertTrue(self.site.control_ready(save))
        self.page.locator(".send").evaluate("e => e.setAttribute('aria-disabled', 'true')")
        self.assertFalse(self.site.control_ready(save))


    def test_save_remaining_disabled_is_not_clicked(self):
        self.show("""<div class="chatbot_Drawer">
          <li class="botItem chatbot_ListItem"><div class="botMsg msg">Experience in Java?</div></li>
          <div class="textArea" contenteditable="true"></div>
          <div class="send disabled"><div class="sendMsg" onclick="window.clicked=true">Save</div></div>
          </div>""")
        with self.assertRaises(AutomationError):
            self.site.application_flow(self.page, Job(job_url(1)))
        self.assertIsNone(self.page.evaluate("window.clicked"))


    def test_validation_error_does_not_resubmit_same_question(self):
        self.show("""<div class="_chatBotContainer">
          <li class="botItem chatbot_ListItem"><div class="botMsg msg">Experience in Java?</div></li>
          <div class="textArea" contenteditable="true"></div>
          <div class="sendMsg" onclick="window.saves=(window.saves||0)+1;
            this.insertAdjacentHTML('afterend', '<p role=alert>Invalid answer</p>')">Save</div>
          </div>""")
        self.assertFalse(self.site.application_flow(self.page, Job(job_url(1))))
        self.assertEqual(self.page.evaluate("window.saves"), 1)


    def test_form_supports_text_radio_checkbox_and_multiselect(self):
        self.show("""
        <div role="dialog">
          <label for="name">Your name</label><input id="name">
          <fieldset><legend>Do you speak Tamil?</legend>
            <label><input type="radio" name="tamil" value="Yes">Yes</label>
            <label><input type="radio" name="tamil" value="No">No</label>
          </fieldset>
          <label for="location">Preferred location</label>
          <select id="location" multiple><option>Mumbai</option><option>Pune</option><option>Delhi</option></select>
          <fieldset><legend>Technologies</legend>
            <label><input type="checkbox" name="tech" value="Java">Java</label>
            <label><input type="checkbox" name="tech" value="Spring Boot">Spring Boot</label>
            <label><input type="checkbox" name="tech" value="Python">Python</label>
          </fieldset>
        </div>""")
        self.site.answer(self.page, self.page.get_by_role("dialog"), Job(job_url(1)))
        self.assertEqual(self.page.locator("#name").input_value(), "Test User")
        self.assertEqual(self.page.locator("input[name=tamil]:checked").input_value(), "No")
        self.assertEqual(self.page.locator("option:checked").all_text_contents(), ["Mumbai", "Pune"])
        self.assertEqual(self.page.locator("input[name=tech]:checked").count(), 2)


    def test_missing_choice_default_is_saved_not_guessed(self):
        self.show("""<div role="dialog"><fieldset><legend>Do you know Scala?</legend>
          <label><input type="radio" name="scala" value="Yes">Yes</label>
          <label><input type="radio" name="scala" value="No">No</label>
          </fieldset><button onclick="window.sent=true">Submit</button></div>""")
        with self.assertRaises(AutomationError):
            self.site.answer(self.page, self.page.get_by_role("dialog"), Job(job_url(1)))
        self.assertEqual(self.page.locator("input:checked").count(), 0)
        self.assertIn("Do you know Scala?", read_json(self.master_path)["pending"])
        self.assertIsNone(self.page.evaluate("window.sent"))


    def test_external_dry_run_captures_href_without_clicking(self):
        self.show(detail(1, action='<a href="https://careers.example.com/1" onclick="window.clicked=true">Apply on company site</a>'))
        self.assertTrue(self.site.external(self.page, Job(job_url(1)), live=False))
        self.assertEqual(self.journal.links[Job(job_url(1)).key]["external_url"], "https://careers.example.com/1")
        self.assertIsNone(self.page.evaluate("window.clicked"))


    def test_discovered_tabs_keep_dom_order_and_detect_reorder(self):
        self.show("""
          <div role="tablist">
            <button role="tab" aria-selected="true">Recommended (10)</button>
            <button role="tab" aria-selected="false">Handpicked (4)</button>
          </div>""" + card(1))
        tabs = self.site.tabs(self.page)
        self.assertEqual([tab["number"] for tab in tabs], [1, 2])
        self.assertEqual(tabs[0]["identity"], "recommended")
        self.site.select_tab(self.page, tabs, 1)
        self.page.locator("[role=tablist]").evaluate("e => e.prepend(e.lastElementChild)")
        with self.assertRaises(AutomationError):
            self.site.select_tab(self.page, tabs, 1)



if __name__ == "__main__":
    unittest.main()

