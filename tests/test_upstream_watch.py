# <wtl> project: watchthelight-labs | file: tests/test_upstream_watch.py | author: watchthelight </wtl>
"""Runs tools/upstream_watch.py against a fake GitHub and a fake Discord webhook.

  python -m unittest discover -s tests
"""
import contextlib
import email.message
import io
import json
import os
import runpy
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPT = str(Path(__file__).resolve().parents[1] / "tools" / "upstream_watch.py")
HOOK = "https://discord.test/hook"
REPO = "up/stream"
ME = "watchthelight"


def http_error(code, **headers):
    h = email.message.Message()
    for k, v in headers.items():
        h[k.replace("_", "-")] = str(v)
    return urllib.error.HTTPError(HOOK, code, "x", h, io.BytesIO(b"{}"))


def comment(n, body, user="alice", at="2026-12-01T10:05:00Z", issue=1):
    return {"created_at": at, "user": {"login": user}, "issue_url": f"https://api.github.com/repos/{REPO}/issues/{issue}",
            "html_url": f"https://github.com/{REPO}/issues/{issue}#issuecomment-{n}", "body": body}


class Resp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self


class Net:
    """urlopen for both services. comments: GitHub's answer to the issue-comments request."""
    def __init__(self, comments, issues=None, hook_errors=()):
        self.comments, self.sent, self.hook_errors = comments, [], list(hook_errors)
        self.issues = issues or {1: {"number": 1, "user": {"login": ME}, "pull_request": {}},
                                 2: {"number": 2, "user": {"login": "bob"}}}

    def __call__(self, req, timeout=None):
        url = req.full_url
        if url == HOOK:
            if self.hook_errors:
                err = self.hook_errors.pop(0)
                if err:
                    raise err
            self.sent.append(json.loads(req.data))
            return Resp(b"")
        path = url.split("api.github.com")[1].split("?")[0]
        if path.endswith("/issues/comments"):
            data = self.comments
        elif path.startswith(f"/repos/{REPO}/issues/"):
            data = self.issues[int(path.rsplit("/", 1)[1])]
        elif path == "/search/issues":
            data = {"items": []}
        else:
            data = []
        return Resp(json.dumps(data).encode())


def run(net, since="2026-12-01T10:00:00Z", until="2026-12-01T10:10:00Z", **env):
    e = {"DISCORD_WEBHOOK": HOOK, "WATCH_REPOS": REPO, "SINCE": since, "UNTIL": until, "GITHUB_TOKEN": "t", "TEST": "0"}
    e.update(env)
    with mock.patch.dict(os.environ, e), mock.patch("urllib.request.urlopen", net), mock.patch.object(time, "sleep"), \
            contextlib.redirect_stdout(io.StringIO()):
        runpy.run_path(SCRIPT, run_name="__main__")


def embeds(net):
    return [e for msg in net.sent for e in msg["embeds"]]


def chars(msg):
    return sum(len(e["title"]) + len(e.get("description") or "") + len(e["author"]["name"]) for e in msg["embeds"])


class Mentions(unittest.TestCase):
    def posted(self, body):
        net = Net([comment(1, body, issue=2)])
        run(net)
        return len(embeds(net))

    def test_the_handle_is_a_mention(self):
        for body in ("@watchthelight please look", "thanks @WatchTheLight.", "(@watchthelight)", "hi\n@watchthelight"):
            self.assertEqual(self.posted(body), 1, body)

    def test_longer_handles_and_addresses_are_not(self):
        for body in ("@watchthelight-labs thanks", "@watchthelightfoo", "mail admin@watchthelight.org", "see @watchthelight.org", "no mention"):
            self.assertEqual(self.posted(body), 0, body)


if __name__ == "__main__":
    unittest.main()
