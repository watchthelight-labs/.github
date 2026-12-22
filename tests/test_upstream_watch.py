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


class Batches(unittest.TestCase):
    def test_a_burst_of_long_comments_fits_discords_limit(self):
        net = Net([comment(i, "x" * 2000, user="a-user-with-a-long-name-here") for i in range(1, 9)])
        run(net)
        self.assertEqual(len(embeds(net)), 8)
        self.assertGreater(len(net.sent), 1)
        for msg in net.sent:
            self.assertLessEqual(chars(msg), 6000)
            self.assertLessEqual(len(msg["embeds"]), 10)

    def test_short_posts_still_go_together(self):
        net = Net([comment(i, "short") for i in range(1, 8)])
        run(net)
        self.assertEqual(len(net.sent), 1)
        self.assertEqual(len(embeds(net)), 7)

    def test_no_url_is_posted_twice(self):
        net = Net([comment(1, "a"), comment(1, "a")])
        run(net)
        self.assertEqual(len(embeds(net)), 1)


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


class Window(unittest.TestCase):
    def test_consecutive_runs_post_an_event_once(self):
        # created 5 s after run 2 was queued; both runs can already see it when they query
        late = comment(1, "late", at="2026-12-01T10:10:05Z")
        first, second = Net([late]), Net([late])
        run(first, since="2026-12-01T10:00:00Z", until="2026-12-01T10:10:00Z")
        run(second, since="2026-12-01T10:10:00Z", until="2026-12-01T10:20:00Z")
        self.assertEqual(len(embeds(first)) + len(embeds(second)), 1)
        self.assertEqual(len(embeds(second)), 1)

    def test_the_window_includes_its_start(self):
        net = Net([comment(1, "edge", at="2026-12-01T10:00:00Z")])
        run(net)
        self.assertEqual(len(embeds(net)), 1)

    def test_older_events_are_not_posted(self):
        net = Net([comment(1, "old", at="2026-12-01T09:59:59Z")])
        run(net)
        self.assertEqual(len(embeds(net)), 0)


class Failures(unittest.TestCase):
    def test_a_rate_limited_batch_is_sent_again_once(self):
        net = Net([comment(1, "a"), comment(2, "b")], hook_errors=[http_error(429, retry_after=1)])
        run(net)
        self.assertEqual(len(embeds(net)), 2)

    def test_a_refused_batch_is_split_and_the_bad_post_dropped(self):
        net = Net([comment(1, "good"), comment(2, "bad"), comment(3, "good too")],
                  hook_errors=[http_error(400), None, http_error(400), None])
        run(net)                       # no exception: the run is a success and its window moves on
        self.assertEqual(len(embeds(net)), 2)

    def test_a_bad_webhook_fails_the_run(self):
        for code in (401, 403, 404):
            net = Net([comment(1, "a"), comment(2, "b")], hook_errors=[http_error(code)] * 5)
            with self.assertRaises(urllib.error.HTTPError, msg=str(code)):
                run(net)

    def test_a_too_large_request_is_split(self):
        net = Net([comment(1, "a"), comment(2, "b")], hook_errors=[http_error(413), None, None])
        run(net)
        self.assertEqual(len(embeds(net)), 2)

    def test_discord_down_fails_the_run(self):
        net = Net([comment(1, "a")], hook_errors=[http_error(500)] * 6)
        with self.assertRaises(urllib.error.HTTPError):
            run(net)


if __name__ == "__main__":
    unittest.main()
