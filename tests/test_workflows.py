# <wtl> project: watchthelight-labs | file: tests/test_workflows.py | author: watchthelight </wtl>
import os
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:   # the workflow checks need PyYAML
    if os.environ.get("CI"):
        raise
    yaml = None

WF = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def load(name):
    d = yaml.safe_load((WF / name).read_text(encoding="utf-8"))
    d["on"] = d.pop(True, d.get("on"))      # YAML reads the key "on" as True
    return d


def steps(name):
    return [s for j in load(name)["jobs"].values() for s in j["steps"]]


@unittest.skipUnless(yaml, "PyYAML not installed")
class Schedules(unittest.TestCase):
    def test_a_scheduled_repo_keeps_itself_active(self):
        # GitHub disables scheduled workflows after 60 days without repository activity; one job with write access
        # adds a commit when the repo has been quiet. Any scheduled workflow's run counts: they share the repo.
        scheduled = [f.name for f in WF.glob("*.yml") if "schedule" in load(f.name)["on"]]
        self.assertTrue(scheduled)
        keep = [j for n in scheduled for j in load(n)["jobs"].values()
                if any("tools/keepalive.py" in str(s.get("run", "")) for s in j["steps"])]
        self.assertTrue(keep, "no scheduled job runs tools/keepalive.py")
        self.assertEqual(load("profile.yml")["permissions"].get("contents"), "write")

    def test_foreign_code_is_pinned(self):
        """a tag can be moved to other code later; a commit can't, and neither can a wheel with its hash"""
        installs = [s["run"] for f in WF.glob("*.yml") for s in steps(f.name) if "pip install" in str(s.get("run", ""))]
        self.assertTrue(installs, "the tests need PyYAML")
        self.assertTrue(all("--require-hashes" in run for run in installs), installs)
        for f in WF.glob("*.yml"):
            for s in steps(f.name):
                if "uses" in s:
                    self.assertRegex(s["uses"], r"^[\w./-]+@[0-9a-f]{40}$", f.name)

    def test_the_watcher_window_is_bounded_by_its_own_run(self):
        text = "\n".join(str(s.get("run", "")) + str(s.get("env", "")) for s in steps("upstream-watch.yml"))
        self.assertIn("UNTIL", text)
        self.assertIn("GITHUB_RUN_ID", text)


    def test_the_keepalive_step_runs_even_when_the_profile_step_fails(self):
        step = [s for s in steps("profile.yml") if "tools/keepalive.py" in str(s.get("run", ""))]
        self.assertEqual(len(step), 1)
        self.assertIn("always()", str(step[0].get("if", "")))


@unittest.skipUnless(yaml, "PyYAML not installed")
class Watcher(unittest.TestCase):
    """what the watcher's window and its state depend on"""
    def setUp(self):
        self.wf = load("upstream-watch.yml")
        self.steps = steps("upstream-watch.yml")

    def test_it_runs_on_a_schedule_with_read_only_rights_and_one_run_at_a_time(self):
        self.assertTrue(self.wf["on"]["schedule"][0]["cron"])
        self.assertIn("workflow_dispatch", self.wf["on"])
        self.assertEqual(self.wf["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(self.wf["concurrency"], "upstream-watch")

    def test_the_fallback_start_is_the_last_successful_run(self):
        text = "\n".join(str(s.get("run", "")) for s in self.steps)
        self.assertIn("-s success", text)
        self.assertIn("-w upstream-watch", text)

    def test_the_state_is_restored_before_the_run_and_saved_whatever_happens(self):
        names = [s.get("uses", "").split("@")[0] for s in self.steps]
        restore, run, save = (names.index("actions/cache/restore"), next(i for i, s in enumerate(self.steps) if "upstream_watch.py" in str(s.get("run", ""))),
                              names.index("actions/cache/save"))
        self.assertLess(restore, run)
        self.assertLess(run, save)
        self.assertEqual(self.steps[save].get("if"), "always()")
        self.assertEqual(self.steps[restore]["with"]["path"], self.steps[save]["with"]["path"])
        self.assertTrue(self.steps[restore]["with"]["restore-keys"])
        self.assertTrue(self.steps[save]["with"]["key"].startswith(self.steps[restore]["with"]["restore-keys"]))
        self.assertIn("run_attempt", self.steps[save]["with"]["key"])      # a saved key can't be written again

    def test_the_script_is_given_the_state_file_inside_the_cached_folder(self):
        env = next(s for s in self.steps if "upstream_watch.py" in str(s.get("run", "")))["env"]
        self.assertTrue(env["STATE_FILE"].startswith(self.steps[[s.get("uses", "").split("@")[0] for s in self.steps].index("actions/cache/save")]["with"]["path"] + "/"))
        for name in ("LAST_RUN", "HOURS", "UNTIL"):
            self.assertIn(name, env)
        self.assertNotIn("SINCE", env)

    def test_the_hours_input_reaches_the_script(self):
        self.assertIn("hours", self.wf["on"]["workflow_dispatch"]["inputs"])

    def test_the_tests_run_on_every_pull_request_and_push_to_main(self):
        wf = load("tests.yml")
        self.assertIn("pull_request", wf["on"])
        self.assertEqual(wf["on"]["push"]["branches"], ["main"])
        self.assertTrue(any("unittest discover" in str(s.get("run", "")) for s in steps("tests.yml")))
        self.assertEqual(wf["permissions"], {"contents": "read"})

    def test_the_state_folder_is_not_committed(self):
        root = Path(__file__).resolve().parents[1]
        self.assertIn(".watch-state/", (root / ".gitignore").read_text(encoding="utf-8").split())


if __name__ == "__main__":
    unittest.main()
