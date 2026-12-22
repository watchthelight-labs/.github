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


if __name__ == "__main__":
    unittest.main()
