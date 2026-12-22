# <wtl> project: watchthelight-labs | file: tests/test_workflows.py | author: watchthelight </wtl>
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:   # the workflow checks need PyYAML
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
    def test_the_watcher_window_is_bounded_by_its_own_run(self):
        text = "\n".join(str(s.get("run", "")) + str(s.get("env", "")) for s in steps("upstream-watch.yml"))
        self.assertIn("UNTIL", text)
        self.assertIn("GITHUB_RUN_ID", text)


if __name__ == "__main__":
    unittest.main()
