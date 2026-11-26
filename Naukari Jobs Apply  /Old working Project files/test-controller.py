"""Application state-machine tests with mocked UI; no browser is launched."""
import unittest
from unittest.mock import Mock


from playwright.sync_api import Error, TimeoutError as PlaywrightTimeoutError


from browser import SUCCESS, Site, is_navigation_error
from core import ROOT, AutomationError, Job, load_config



class ControllerTests(unittest.TestCase):
    def setUp(self):
        config = load_config(ROOT / "config.json")
        self.site = Site(Mock(), config, Mock(), Mock())
        self.page = Mock()
        self.root = Mock()
        self.control = Mock()
        self.control.is_enabled.return_value = True
        self.site.first = Mock(side_effect=lambda scope, key: (
            self.root if key == "application_root" else self.control))
        self.site.active_fields = Mock(return_value=[Mock()])
        self.site.question_state = Mock(return_value=("Experience in Java?", 1, (("java",),)))
        self.site.answer = Mock()
        self.site.applied = Mock(return_value=False)
        self.site.visible = Mock(return_value=[])
        self.job = Job("https://www.naukri.com/job-listings-test-123456789012")
        self.site.wait = lambda page, condition: any(condition() for _ in range(3))


    def test_nonadvancing_question_submitted_once(self):
        self.assertFalse(self.site.application_flow(self.page, self.job))
        self.assertEqual(self.control.click.call_count, 1)
        self.assertEqual(self.site.answer.call_count, 1)


    def test_explicit_success_returns_true(self):
        self.control.click.side_effect = lambda: setattr(self.site.applied, "return_value", True)
        self.assertTrue(self.site.application_flow(self.page, self.job))
        self.assertEqual(self.control.click.call_count, 1)


    def test_no_popup_does_not_claim_success(self):
        self.site.first = Mock(return_value=None)
        self.assertFalse(self.site.application_flow(self.page, self.job))
        self.site.answer.assert_not_called()


    def test_batch_does_not_use_global_success(self):
        self.site.applied.return_value = True
        self.site.first = Mock(return_value=None)
        self.assertFalse(self.site.application_flow(self.page, self.job, allow_global_success=False))
        self.site.applied.assert_not_called()


    def test_unanswered_question_is_not_submitted(self):
        self.site.answer.side_effect = AutomationError("No configured default")
        with self.assertRaises(AutomationError):
            self.site.application_flow(self.page, self.job)
        self.control.click.assert_not_called()


    def test_repeated_wording_with_new_message_is_a_new_question(self):
        def clicked():
            if self.control.click.call_count == 1:
                self.site.question_state.return_value = ("Experience in Java?", 2, (("java",),))
            else:
                self.site.applied.return_value = True
        self.control.click.side_effect = clicked
        self.assertTrue(self.site.application_flow(self.page, self.job))
        self.assertEqual(self.site.answer.call_count, 2)


    def test_success_wording_does_not_accept_greetings_or_failures(self):
        for text in ("You have successfully applied to this job", "Application submitted",
                     "Your application has been submitted successfully"):
            self.assertIsNotNone(SUCCESS.fullmatch(text))
        for text in ("Thank you for showing interest", "Application not submitted",
                     "Submit your application", "Application submission failed"):
            self.assertIsNone(SUCCESS.fullmatch(text))


    def test_popup_disappearing_during_inspection_requires_positive_confirmation(self):
        def finish_during_field_read(_root):
            self.site.applied.return_value = True
            raise PlaywrightTimeoutError("Popup input disappeared")


        self.control.click.side_effect = lambda: setattr(self.site.active_fields, "side_effect", finish_during_field_read)
        self.assertTrue(self.site.application_flow(self.page, self.job))
        self.assertEqual(self.control.click.call_count, 1)


    def test_popup_timeout_without_confirmation_is_not_success(self):
        self.site.active_fields.side_effect = PlaywrightTimeoutError("Popup input disappeared")
        with self.assertRaises(PlaywrightTimeoutError):
            self.site.application_flow(self.page, self.job)
        self.control.click.assert_not_called()


    def test_only_context_loss_is_classified_as_retryable_navigation(self):
        self.assertTrue(is_navigation_error(Error(
            "Locator.all: Execution context was destroyed, most likely because of a navigation")))
        self.assertTrue(is_navigation_error(Error("Cannot find context with specified id")))
        self.assertFalse(is_navigation_error(Error("Target page, context or browser has been closed")))
        self.assertFalse(is_navigation_error(Error("Invalid selector")))
        self.assertFalse(is_navigation_error(PlaywrightTimeoutError("Timeout 1000ms exceeded")))


    def test_wait_reacquires_document_after_context_loss(self):
        self.page.is_closed.return_value = False
        self.site.guard = Mock()
        predicate = Mock(side_effect=[Error("Execution context was destroyed"), True])
        self.assertTrue(Site.wait(self.site, self.page, predicate))
        self.assertEqual(predicate.call_count, 2)
        self.page.wait_for_load_state.assert_called_once()


    def test_non_navigation_read_errors_are_not_swallowed(self):
        self.site.guard = Mock()
        predicate = Mock(side_effect=Error("Invalid selector"))
        with self.assertRaises(Error):
            Site.wait(self.site, self.page, predicate)
        self.page.wait_for_load_state.assert_not_called()


    def test_navigation_during_submit_never_clicks_twice(self):
        self.page.is_closed.return_value = False


        def navigate_after_click():
            self.site.applied.return_value = True
            raise Error("Execution context was destroyed, most likely because of a navigation")


        self.control.click.side_effect = navigate_after_click
        self.assertTrue(self.site.application_flow(self.page, self.job))
        self.assertEqual(self.control.click.call_count, 1)
        self.page.wait_for_load_state.assert_called_once()


    def test_verification_opens_original_job_read_only(self):
        self.site.goto = Mock()
        self.site.applied.return_value = True
        verification = self.site.context.new_page.return_value
        self.assertTrue(self.site.verify_application(self.job))
        self.site.goto.assert_called_once_with(verification, self.job.url)
        verification.close.assert_called_once()
        self.control.click.assert_not_called()



if __name__ == "__main__":
    unittest.main()

