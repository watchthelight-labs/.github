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


class Claims(unittest.TestCase):
    """what the texts say about the other repos has to be true for them: 14 of the public repos have a form of their
    own, and only some READMEs give the ioreg and log show commands"""
    def text(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_default_forms_are_said_to_be_for_repos_without_a_form_of_their_own(self):
        self.assertRegex(self.text("SUPPORT.md"), r"(?i)no form of its own|without a form of its own")
        self.assertRegex(self.text("CONTRIBUTING.md"), r"(?i)no form of its own|without a form of its own")

    def test_no_text_says_that_every_readme_names_the_commands(self):
        for name in ("SUPPORT.md", "CONTRIBUTING.md"):
            text = self.text(name)
            self.assertNotRegex(text, r"(?i)each repo's README names")
            self.assertNotRegex(text, r"(?i)most repos list the exact")

    def test_support_does_not_promise_a_hardware_report_form_in_every_repo(self):
        self.assertNotIn("open an issue in that repo with the hardware report form", self.text("SUPPORT.md"))

    def test_the_log_commands_name_a_repo_only_in_its_docs_and_have_no_loose_placeholder(self):
        text = self.text("ISSUE_TEMPLATE/bug-report.yml")
        self.assertNotIn("which the repo's README gives", text)      # XeGfxResident is in WTLIntelGfx's docs, not its README
        prose = re.sub(r"```.*?```", "", text, flags=re.S)
        self.assertNotRegex(prose.replace("`<Name>`", ""), r"<\w+>", "a bare <Name> is read as a tag")

    def test_the_bug_form_does_not_send_one_repo_to_a_script_of_another(self):
        # WTLWireless has its own form and its own report script
        self.assertNotIn("mtk-report.sh", self.text("ISSUE_TEMPLATE/bug-report.yml"))


if __name__ == "__main__":
    unittest.main()
