# <wtl> project: watchthelight-labs | file: tests/test_profile.py | author: watchthelight </wtl>
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "profile.py"
spec = importlib.util.spec_from_file_location("wtl_profile", TOOL)
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

SITE = {"intro": "Hello.", "groups": [{"title": "Wireless", "repos": ["A", "B"]}, {"title": "Tools", "repos": ["C", "D"]}]}


def repo(name, **kw):
    return {"name": name, "description": f"about {name}", "release": None, **kw}


def run(repos, before="old text\n"):
    """the tool on made-up data, in a folder of its own: exit code, output, the README afterwards"""
    tmp = Path(tempfile.mkdtemp())
    (tmp / "tools").mkdir()
    (tmp / "profile").mkdir()
    (tmp / "tools" / "profile.py").write_text(TOOL.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp / "profile" / "README.md").write_text(before, encoding="utf-8")
    (tmp / "site.json").write_text(json.dumps(SITE), encoding="utf-8")
    (tmp / "repos.json").write_text(json.dumps(repos), encoding="utf-8")
    r = subprocess.run([sys.executable, str(tmp / "tools" / "profile.py")], capture_output=True, text=True,
                       env=dict(os.environ, PROFILE_SITE=str(tmp / "site.json"), PROFILE_REPOS=str(tmp / "repos.json")))
    return r.returncode, r.stdout + r.stderr, (tmp / "profile" / "README.md").read_text(encoding="utf-8")


class Row(unittest.TestCase):
    def test_the_badge_also_finds_pre_releases(self):
        # shields.io says "no releases or repo not found" for a repo that only has pre-releases
        self.assertIn("&include_prereleases", P.row(repo("A", release="0.1")))
        self.assertNotIn("img.shields.io", P.row(repo("A")))

    def test_a_long_description_is_cut_at_a_word(self):
        cell = P.row(repo("A", description="word " * 60)).split(" | ")[1]
        self.assertLessEqual(len(cell), 140)
        self.assertTrue(cell.endswith("word..."), cell)

    def test_the_licence_sentence_is_not_cut_off(self):
        d = "Fork of a driver, " + "with many changes, " * 8 + "and a tool. PolyForm Noncommercial 1.0.0, credit Somebody."
        self.assertTrue(P.row(repo("A", description=d)).split(" | ")[1].endswith("... PolyForm Noncommercial 1.0.0, credit Somebody."))

    def test_a_description_is_text(self):
        cell = P.row(repo("A", description="a](https://example.org) <img src=x> | *b* `c`")).split(" | ")[1]
        self.assertEqual(cell, r"a\](https://example.org) &lt;img src=x> / \*b\* \`c\`")


class Whole(unittest.TestCase):
    def test_groups_and_the_rest(self):
        code, out, text = run([repo("A"), repo("B"), repo("C"), repo("New")])
        self.assertEqual(code, 0, out)
        self.assertLess(text.index("### Wireless"), text.index("**A**"))
        self.assertLess(text.index("### Tools"), text.index("**C**"))
        self.assertLess(text.index("### More"), text.index("**New**"))
        self.assertIn("repos-4-", text)

    def test_the_same_data_changes_nothing(self):
        repos = [repo("A"), repo("B"), repo("C"), repo("D")]
        text = run(repos)[2]
        code, out, again = run(repos, before=text)
        self.assertEqual((code, out.strip(), again), (0, "no change", text))

    def test_an_empty_or_short_list_leaves_the_page_alone(self):
        for repos in ([], [repo("New")], [repo("A")]):
            code, out, text = run(repos)
            self.assertNotEqual(code, 0, out)
            self.assertEqual(text, "old text\n")

    def test_no_promise_about_the_hour(self):
        self.assertNotIn("6 hours", run([repo("A"), repo("B"), repo("C")])[2])


if __name__ == "__main__":
    unittest.main()
