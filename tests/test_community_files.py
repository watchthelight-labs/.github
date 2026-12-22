# <wtl> project: watchthelight-labs | file: tests/test_community_files.py | author: watchthelight </wtl>
"""The default forms and texts: every repo without files of its own shows these."""
import re
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
TEXTS = [*ROOT.glob("*.md"), *(ROOT / "ISSUE_TEMPLATE").glob("*.yml")]
OLD = re.compile(r"\b(MtkBt|MtkWlan|MtkWlanNative|NvGfx|XeGfx|WTLMtkWireless|LegionI2CArrowLake|LegionCpuPower|LegionBtFix|mt7925-hackintosh-[\w-]+)\b")


class Names(unittest.TestCase):
    def test_no_repo_or_kext_goes_by_a_name_it_no_longer_has(self):
        for f in TEXTS:
            self.assertEqual(OLD.findall(f.read_text(encoding="utf-8")), [], f.name)


@unittest.skipUnless(yaml, "PyYAML not installed")
class Forms(unittest.TestCase):
    def test_github_accepts_the_forms(self):
        for f in (ROOT / "ISSUE_TEMPLATE").glob("*.yml"):
            d = yaml.safe_load(f.read_text(encoding="utf-8"))
            if f.name == "config.yml":
                self.assertTrue(all({"name", "url", "about"} == set(c) for c in d["contact_links"]))
                continue
            self.assertTrue({"name", "description", "body"} <= set(d), f.name)
            ids = [b["id"] for b in d["body"] if b["type"] != "markdown"]
            self.assertEqual(len(ids), len(set(ids)))
            for b in d["body"]:
                self.assertIn(b["type"], ("markdown", "input", "textarea", "dropdown", "checkboxes"))
                self.assertTrue(b["attributes"].get("value" if b["type"] == "markdown" else "label"))
                if b["type"] in ("dropdown", "checkboxes"):
                    self.assertTrue(b["attributes"]["options"])

    def test_a_bug_report_asks_for_what_a_kext_problem_needs(self):
        text = (ROOT / "ISSUE_TEMPLATE" / "bug-report.yml").read_text(encoding="utf-8")
        for need in ("boot-args", "csrutil status", "kmutil showloaded", ".ips"):
            self.assertIn(need, text)


if __name__ == "__main__":
    unittest.main()
