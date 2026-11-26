import unittest
from types import SimpleNamespace
from unittest.mock import Mock


from core import Job
from workflows import Runner, build_parser



class RecordingRunner(Runner):
    def __init__(self):
        site = SimpleNamespace(journal=Mock(), config={})
        super().__init__(site, Mock(), live=False)
        self.batches = []


    def flush(self):
        self.batches.append([job.key for job in self.pending])
        self.pending = []



class WorkflowTests(unittest.TestCase):
    def test_held_attempt_is_verified_without_submitting_again(self):
        job = Job("https://www.naukri.com/jd/?jobId=1", company="Example")
        site = Mock()
        site.config = {}
        site.journal.state = {job.key: {"status": "unverified"}}
        site.journal.held.return_value = True
        site.verify_application.return_value = True
        runner = Runner(site, Mock(), live=True)
        self.assertFalse(runner.evaluate(job, recommended=False))
        site.verify_application.assert_called_once_with(job)
        self.assertEqual(site.journal.mark.call_args.args[1], "already_applied")
        site.click_application_control.assert_not_called()
        site.context.new_page.assert_not_called()


    def test_unconfirmed_held_attempt_is_not_reapplied(self):
        job = Job("https://www.naukri.com/jd/?jobId=1", company="Example")
        site = Mock()
        site.config = {}
        site.journal.state = {job.key: {"status": "unverified"}}
        site.journal.held.return_value = True
        site.verify_application.return_value = False
        runner = Runner(site, Mock(), live=True)
        self.assertFalse(runner.evaluate(job, recommended=False))
        site.journal.mark.assert_not_called()
        site.click_application_control.assert_not_called()


    def test_batches_continue_after_five(self):
        runner = RecordingRunner()
        for index in range(12):
            runner.add_batch(Job(f"https://www.naukri.com/jd/?jobId={index}"))
        self.assertEqual([len(batch) for batch in runner.batches], [5, 5])
        self.assertEqual(len(runner.pending), 2)
        runner.flush()
        self.assertEqual([len(batch) for batch in runner.batches], [5, 5, 2])
        self.assertEqual(len({key for batch in runner.batches for key in batch}), 12)


    def test_dry_run_never_selects_card(self):
        runner = RecordingRunner()
        runner.add_batch(Job("https://www.naukri.com/jd/?jobId=1"))
        self.assertEqual(len(runner.pending), 1)
        # A browser selection would fail: the fake adapter has no selection methods.


    def test_partial_batch_can_be_deferred(self):
        runner = RecordingRunner()
        runner.site.config = {"submit_partial_batch": False}
        runner.add_batch(Job("https://www.naukri.com/jd/?jobId=1"))
        runner.end_page_batch()
        self.assertEqual(runner.batches, [])
        self.assertEqual(runner.pending, [])


    def test_read_only_default_and_mutually_exclusive_flags(self):
        for mode in ("search", "recommended"):
            parser = build_parser(mode)
            self.assertFalse(parser.parse_args([]).apply)
            with self.assertRaises(SystemExit):
                parser.parse_args(["--apply", "--dry-run"])
            with self.assertRaises(SystemExit):
                parser.parse_args(["--apply", "--inspect"])



if __name__ == "__main__":
    unittest.main()

