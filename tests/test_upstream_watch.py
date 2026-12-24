# <wtl> project: watchthelight-labs | file: tests/test_upstream_watch.py | author: watchthelight </wtl>
"""Runs tools/upstream_watch.py against a fake GitHub and a fake Discord webhook.

  python -m unittest discover -s tests
"""
import contextlib
import email.message
import io
import json
import os
import calendar
import runpy
import time
import tempfile
import unittest
import urllib.error
import urllib.parse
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
    def __init__(self, data=b"", headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self


class Net:
    """urlopen for both services. comments: GitHub's answer to the issue-comments request. The others are optional:
    routes (a path, without the query, to its answer), searches ((words of the query, answer) in order, the answer
    is a list of items or a dict with incomplete_results), pages (the comments in pages that follow each other)."""
    def __init__(self, comments=(), issues=None, hook_errors=(), routes=None, searches=(), pages=None):
        self.comments, self.sent, self.hook_errors = list(comments), [], list(hook_errors)
        self.routes, self.searches, self.pages = routes or {}, list(searches), pages
        self.timeouts, self.queries = [], []
        self.issues = issues or {1: {"number": 1, "user": {"login": ME}, "pull_request": {}},
                                 2: {"number": 2, "user": {"login": "bob"}}}

    def __call__(self, req, timeout=None):
        self.timeouts.append(timeout)
        url = req.full_url
        if url == HOOK:
            if self.hook_errors:
                err = self.hook_errors.pop(0)
                if err:
                    raise err
            self.sent.append(json.loads(req.data))
            return Resp(b"")
        path, _, query = url.split("api.github.com")[1].partition("?")
        params = urllib.parse.parse_qs(query)
        headers = {}
        if path in self.routes:
            data = self.routes[path]
            if isinstance(data, urllib.error.HTTPError):
                raise data
        elif path.endswith("/issues/comments"):
            data = self.comments
            if self.pages:
                page = int(params.get("page", ["1"])[0])
                data = self.pages[page - 1]
                if page < len(self.pages):
                    headers["Link"] = f'<https://api.github.com{path}?page={page + 1}>; rel="next"'
        elif path.startswith(f"/repos/{REPO}/issues/"):
            data = self.issues[int(path.rsplit("/", 1)[1])]
        elif path == "/search/issues":
            q = params["q"][0]
            self.queries.append(q)
            data = {"items": []}
            for words, answer in self.searches:
                if words in q:
                    data = answer if isinstance(answer, dict) else {"items": answer}
                    break
        else:
            data = []
        return Resp(json.dumps(data).encode(), headers)


def run(net, since="2026-12-01T10:00:00Z", until="2026-12-01T10:10:00Z", now=None, **env):
    """the tool against net; returns what it printed. since=None leaves SINCE out, now fixes the clock"""
    e = {"DISCORD_WEBHOOK": HOOK, "WATCH_REPOS": REPO, "SINCE": since, "UNTIL": until, "GITHUB_TOKEN": "t", "TEST": "0",
         "STATE_FILE": "", "LAST_RUN": "", "HOURS": "", "GITHUB_STEP_SUMMARY": ""}
    e.update(env)
    if since is None:
        e.pop("SINCE")
    out = io.StringIO()
    with mock.patch.dict(os.environ, e), mock.patch("urllib.request.urlopen", net), mock.patch.object(time, "sleep"), \
            mock.patch.object(time, "time", **({"return_value": now} if now else {"side_effect": time.time})), \
            contextlib.redirect_stdout(out):
        runpy.run_path(SCRIPT, run_name="__main__")
    return out.getvalue()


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


NOW = calendar.timegm((2026, 12, 1, 12, 0, 0))


def pr_item(n=7, title="fix", created="2026-12-01T10:02:00Z", closed=None, body="b"):
    return {"number": n, "title": title, "html_url": f"https://github.com/{REPO}/pull/{n}", "created_at": created,
            "closed_at": closed, "body": body, "user": {"login": ME}, "pull_request": {}}


def review(n, state="APPROVED", user="rev", at="2026-12-01T10:05:00Z", body="ok"):
    return {"submitted_at": at, "user": {"login": user} if user else None, "state": state, "body": body,
            "html_url": f"https://github.com/{REPO}/pull/7#pullrequestreview-{n}"}


def titles(net):
    return [e["title"] for e in embeds(net)]


def state_file():
    return os.path.join(tempfile.mkdtemp(), "sub", "state.json")


def read_state(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Repeat(unittest.TestCase):
    """a run that fails halfway and is run again"""
    def eight(self):
        return [comment(i, "x" * 2000) for i in range(1, 9)]

    def test_a_rerun_does_not_post_again_what_went_out(self):
        path = state_file()
        first = Net(self.eight(), hook_errors=[None] + [http_error(500)] * 4)
        with self.assertRaises(urllib.error.HTTPError):
            run(first, STATE_FILE=path)
        gone = {e["url"] for e in embeds(first)}
        self.assertGreater(len(gone), 0)
        second = Net(self.eight())
        run(second, STATE_FILE=path)
        again = {e["url"] for e in embeds(second)}
        self.assertEqual(gone & again, set())
        self.assertEqual(len(gone | again), 8)

    def test_a_run_that_posted_everything_posts_nothing_the_second_time(self):
        path = state_file()
        run(Net([comment(1, "a")]), STATE_FILE=path)
        again = Net([comment(1, "a")])
        run(again, STATE_FILE=path)
        self.assertEqual(again.sent, [])

    def test_a_state_file_that_is_not_an_object_is_a_warning_too(self):
        for text in ("[]", "null", '"x"', "5"):
            path = state_file()
            os.makedirs(os.path.dirname(path))
            with open(path, "w") as f:
                f.write(text)
            net = Net([comment(1, "a")])
            out = run(net, STATE_FILE=path, LAST_RUN="2026-12-01T09:00:00Z", since=None)
            self.assertIn("::warning::", out, text)
            self.assertEqual(len(embeds(net)), 1, text)
            # the run writes a good file over the bad one, so the next run is not stuck
            self.assertEqual(len(read_state(path)["posted"]), 1, text)

    def test_a_good_state_file_gives_no_warning(self):
        path = state_file()
        run(Net([comment(1, "a")]), STATE_FILE=path)
        out = run(Net([]), STATE_FILE=path)
        self.assertNotIn("::warning::", out)

    def test_a_pr_closed_again_after_a_reopen_is_posted_again(self):
        path = state_file()
        def close(at):
            pr = pr_item(created="2026-12-01T09:00:00Z", closed=at)
            return Net(searches=[("updated:", [pr]), ("created:", [])], routes={f"/repos/{REPO}/pulls/7": {"merged_at": None}})
        first = close("2026-12-01T10:03:00Z")
        run(first, STATE_FILE=path)
        self.assertEqual(len(embeds(first)), 1)
        second = close("2026-12-01T10:13:00Z")
        run(second, STATE_FILE=path, since="2026-12-01T10:10:00Z", until="2026-12-01T10:20:00Z")
        self.assertEqual(len(embeds(second)), 1)
        rerun = close("2026-12-01T10:13:00Z")
        run(rerun, STATE_FILE=path, since="2026-12-01T10:10:00Z", until="2026-12-01T10:20:00Z")
        self.assertEqual(rerun.sent, [])

    def test_without_a_state_file_a_rerun_posts_again(self):
        # the old way: the window decides, nothing is remembered
        for _ in range(2):
            net = Net([comment(1, "a")])
            run(net)
            self.assertEqual(len(embeds(net)), 1)

    def test_an_unreadable_state_file_is_a_warning_not_a_failure(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("{not json")
        net = Net([comment(1, "a")])
        out = run(net, STATE_FILE=path, LAST_RUN="2026-12-01T09:00:00Z", since=None)
        self.assertIn("::warning::", out)
        self.assertIn("since 2026-12-01T09:00:00Z", out)
        self.assertEqual(len(embeds(net)), 1)

    def test_only_the_newest_thousand_keys_are_kept(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        old = {f"comment https://x/{i}": "2026-11-%02dT00:00:%02dZ" % (1 + i // 60 % 28, i % 60) for i in range(1005)}
        with open(path, "w") as f:
            json.dump({"posted": old, "until": "2026-12-01T10:00:00Z"}, f)
        run(Net([comment(1, "a")]), STATE_FILE=path)
        kept = read_state(path)["posted"]
        self.assertEqual(len(kept), 1000)
        self.assertIn(f"mention https://github.com/{REPO}/issues/1#issuecomment-1".replace("mention", "comment on your PR"), kept)
        oldest = min(old, key=old.get)
        self.assertNotIn(oldest, kept)

    def test_the_running_message_is_not_remembered(self):
        path = state_file()
        for _ in range(2):
            net = Net()
            run(net, STATE_FILE=path, TEST="1")
            self.assertEqual(titles(net), ["upstream watch is running"])

    def test_a_complete_window_is_recorded(self):
        path = state_file()
        run(Net([comment(1, "a")]), STATE_FILE=path)
        self.assertEqual(read_state(path)["until"], "2026-12-01T10:10:00Z")

    def test_a_failed_run_does_not_move_the_end(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"posted": {}, "until": "2026-12-01T10:00:00Z"}, f)
        with self.assertRaises(urllib.error.HTTPError):
            run(Net([comment(1, "a")], hook_errors=[http_error(500)] * 4), STATE_FILE=path, until="2026-12-01T11:00:00Z")
        self.assertEqual(read_state(path)["until"], "2026-12-01T10:00:00Z")


class Start(unittest.TestCase):
    """where the window begins when SINCE is not given"""
    def since(self, **env):
        out = run(Net(), since=None, until="2026-12-01T12:00:00Z", now=NOW, **env)
        return out.split("since ")[1].split(" until")[0]

    def test_the_last_successful_run_without_a_state_file(self):
        self.assertEqual(self.since(LAST_RUN="2026-12-01T03:00:00Z"), "2026-12-01T03:00:00Z")

    def test_one_hour_when_there_is_nothing_else(self):
        self.assertEqual(self.since(), "2026-12-01T11:00:00Z")

    def test_a_short_test_run_does_not_leave_a_gap(self):
        # the last window ended at 03:00; hours=1 would start at 11:00 and skip the eight hours between
        self.assertEqual(self.since(LAST_RUN="2026-12-01T03:00:00Z", HOURS="1"), "2026-12-01T03:00:00Z")

    def test_a_long_look_back_goes_further(self):
        self.assertEqual(self.since(LAST_RUN="2026-12-01T11:00:00Z", HOURS="5"), "2026-12-01T07:00:00Z")
        self.assertEqual(self.since(HOURS="2.5"), "2026-12-01T09:30:00Z")

    def test_the_end_of_the_last_complete_window_wins_over_the_last_run(self):
        for hours in ("", "1"):          # a run writes the state, so each one gets a file of its own
            path = state_file()
            os.makedirs(os.path.dirname(path))
            with open(path, "w") as f:
                json.dump({"posted": {}, "until": "2026-12-01T02:00:00Z"}, f)
            self.assertEqual(self.since(STATE_FILE=path, LAST_RUN="2026-12-01T08:00:00Z", HOURS=hours), "2026-12-01T02:00:00Z")

    def test_an_end_in_the_future_is_a_warning_and_the_last_run_is_used(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"posted": {}, "until": "2099-01-01T00:00:00Z"}, f)
        out = run(Net(), since=None, until="2026-12-01T12:00:00Z", now=NOW, STATE_FILE=path, LAST_RUN="2026-12-01T08:00:00Z")
        self.assertIn("since 2026-12-01T08:00:00Z", out)
        self.assertIn("::warning::", out)
        self.assertEqual(read_state(path)["until"], "2026-12-01T12:00:00Z")      # repaired by the run

    def test_an_end_that_is_not_in_the_future_gives_no_warning(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"posted": {}, "until": "2026-12-01T12:00:00Z"}, f)      # exactly now
        out = run(Net(), since=None, until="2026-12-01T12:00:00Z", now=NOW, STATE_FILE=path)
        self.assertNotIn("::warning::", out)

    def test_a_state_file_without_an_end_falls_back_to_the_last_run(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"posted": {}}, f)
        self.assertEqual(self.since(STATE_FILE=path, LAST_RUN="2026-12-01T08:00:00Z"), "2026-12-01T08:00:00Z")


class Keys(unittest.TestCase):
    def test_a_pr_opened_and_merged_in_one_window_gives_both_posts(self):
        pr = pr_item(created="2026-12-01T10:02:00Z", closed="2026-12-01T10:08:00Z")
        net = Net(searches=[("updated:", [pr]), ("created:", [pr])], routes={f"/repos/{REPO}/pulls/7": {"merged_at": "x", "merged_by": {"login": "m"}}})
        run(net)
        self.assertEqual(sorted(titles(net)), [f"{REPO} #7 MERGED: fix", f"{REPO} #7: your PR opened: fix"])

    def test_the_same_event_twice_is_one_post(self):
        net = Net([comment(1, "a"), comment(1, "a")])
        run(net)
        self.assertEqual(len(embeds(net)), 1)

    def test_two_events_at_one_address_that_differ_in_kind_are_kept_apart_in_the_state(self):
        path = state_file()
        pr = pr_item(created="2026-12-01T10:02:00Z", closed="2026-12-01T10:08:00Z")
        run(Net(searches=[("updated:", [pr]), ("created:", [pr])], routes={f"/repos/{REPO}/pulls/7": {"merged_at": None}}), STATE_FILE=path)
        kinds = sorted(k.split(" ")[0] for k in read_state(path)["posted"])
        self.assertEqual(kinds, ["closed", "opened"])


class Broken(unittest.TestCase):
    def test_a_comment_from_a_deleted_user_is_posted(self):
        c = comment(1, "hi")
        c["user"] = None
        net = Net([c])
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #1: comment on your PR by ghost"])

    def test_a_review_and_an_issue_from_a_deleted_user(self):
        it = {"number": 3, "created_at": "2026-12-01T10:05:00Z", "user": None, "body": "@watchthelight look", "html_url": "https://github.com/up/stream/issues/3"}
        net = Net(searches=[("updated:", [pr_item()]), ("mentions:", [it])],
                  routes={f"/repos/{REPO}/pulls/7/reviews": [review(1, user=None)]})
        run(net)
        self.assertEqual(sorted(titles(net)), [f"{REPO} #3: mentioned in a new issue by ghost", f"{REPO} #7: review approved by ghost"])

    def test_one_broken_event_does_not_stop_the_others(self):
        bad = comment(1, "x")
        del bad["issue_url"]
        net = Net([bad, comment(2, "fine")])
        out = run(net, GITHUB_STEP_SUMMARY=os.path.join(tempfile.mkdtemp(), "s.md"))
        self.assertEqual(len(embeds(net)), 1)
        self.assertIn("::warning::could not read a comment", out)

    def test_an_issue_that_is_gone_is_skipped_but_a_server_error_fails_the_run(self):
        gone = {"/repos/up/stream/issues/1": http_error(404)}
        net = Net([comment(1, "x"), comment(2, "y", issue=2)], routes=gone)
        run(net)
        self.assertEqual(len(embeds(net)), 0)           # comment 2 is on a foreign issue without a mention
        with self.assertRaises(urllib.error.HTTPError):
            run(Net([comment(1, "x")], routes={"/repos/up/stream/issues/1": http_error(500)}))

    def test_the_summary_lists_what_could_not_be_read(self):
        bad = comment(1, "x")
        del bad["issue_url"]
        path = os.path.join(tempfile.mkdtemp(), "s.md")
        run(Net([bad]), GITHUB_STEP_SUMMARY=path)
        with open(path, encoding="utf-8") as f:
            self.assertIn("could not read a comment", f.read())


class Delivery(unittest.TestCase):
    def test_every_request_has_a_timeout(self):
        net = Net([comment(1, "a")], searches=[("updated:", [pr_item()])])
        run(net)
        self.assertGreater(len(net.timeouts), 3)
        self.assertEqual(set(net.timeouts), {30})

    def test_a_refused_post_is_in_the_summary_and_does_not_fail_the_run(self):
        path = os.path.join(tempfile.mkdtemp(), "s.md")
        net = Net([comment(1, "bad")], hook_errors=[http_error(400)])
        out = run(net, GITHUB_STEP_SUMMARY=path)
        self.assertEqual(net.sent, [])
        self.assertIn("::warning::Discord refused", out)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Discord refused: ", text)
        self.assertIn("issuecomment-1", text)

    def test_a_clean_run_writes_no_summary(self):
        path = os.path.join(tempfile.mkdtemp(), "s.md")
        run(Net([comment(1, "a")]), GITHUB_STEP_SUMMARY=path)
        self.assertFalse(os.path.exists(path))

    def test_a_cut_short_search_is_a_warning_and_the_window_is_not_complete(self):
        path, md = state_file(), os.path.join(tempfile.mkdtemp(), "s.md")
        net = Net(searches=[("created:", {"items": [pr_item()], "incomplete_results": True})])
        out = run(net, STATE_FILE=path, GITHUB_STEP_SUMMARY=md)
        self.assertIn("::warning::GitHub said the search result is incomplete", out)
        with open(md, encoding="utf-8") as f:
            self.assertIn("incomplete", f.read())
        self.assertEqual(read_state(path)["until"], "2026-12-01T10:00:00Z")      # the start, not the end
        self.assertEqual(len(embeds(net)), 1)                                      # what was found still goes out

    def test_an_incomplete_window_keeps_an_older_end(self):
        path = state_file()
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            json.dump({"posted": {}, "until": "2026-12-01T09:00:00Z"}, f)
        run(Net(searches=[("created:", {"items": [], "incomplete_results": True})]), STATE_FILE=path)
        self.assertEqual(read_state(path)["until"], "2026-12-01T09:00:00Z")

    def test_no_message_can_ping(self):
        net = Net([comment(i, "@watchthelight @everyone", issue=2) for i in range(1, 4)])
        run(net)
        self.assertTrue(net.sent)
        for msg in net.sent:
            self.assertEqual(msg["allowed_mentions"], {"parse": []})


class CodeIsNotAMention(unittest.TestCase):
    def posted(self, body):
        net = Net([comment(1, body, issue=2)])
        run(net)
        return len(embeds(net))

    def test_code_and_quotes_do_not_count(self):
        for body in ("```\n@watchthelight\n```", "`@watchthelight`", "> @watchthelight said", "  > @watchthelight said",
                     "~~~\n@watchthelight\n~~~", "```py\nx = 1\n@watchthelight\n```\nthanks", "``a @watchthelight b``",
                     "```\n@watchthelight\nnever closed"):
            self.assertEqual(self.posted(body), 0, body)

    def test_a_mention_next_to_code_still_counts(self):
        for body in ("`code` @watchthelight", "```\ncode\n```\n@watchthelight please", "> quoted\n@watchthelight please",
                     "@watchthelight `x`", "a ` b @watchthelight", "text > @watchthelight"):
            self.assertEqual(self.posted(body), 1, body)

    def test_inline_code_does_not_reach_over_a_blank_line(self):
        # two stray backticks in different paragraphs are not a code span
        for body in ("a stray ` here\n\n@watchthelight please look\n\nand another ` there",
                     "a stray ` here\n \t\n@watchthelight please look\n\nand another ` there",
                     "``x\n\n@watchthelight\n\ny``"):
            self.assertEqual(self.posted(body), 1, body)

    def test_inline_code_over_a_line_break_is_still_code(self):
        self.assertEqual(self.posted("`one\n@watchthelight` two"), 0)


class Paths(unittest.TestCase):
    """every place an event can come from"""
    def test_comments_on_his_pr_are_posted_and_his_own_are_not(self):
        net = Net([comment(1, "from alice"), comment(2, "from me", user=ME), comment(3, "other issue", issue=2)])
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #1: comment on your PR by alice"])

    def test_a_plain_issue_of_his_needs_a_mention(self):
        issues = {1: {"number": 1, "user": {"login": ME}}, 2: {"number": 2, "user": {"login": "bob"}}}   # no pull_request
        net = Net([comment(1, "no mention"), comment(2, "@watchthelight hi")], issues=issues)
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #1: mention by alice"])

    def test_a_mention_is_yellow_and_a_pr_comment_blue(self):
        net = Net([comment(1, "a"), comment(2, "@watchthelight", issue=2)])
        run(net)
        self.assertEqual([e["color"] for e in embeds(net)], [0x3498DB, 0xF1C40F])

    def test_review_comments_on_code(self):
        def rc(n, user="alice", pr=5, body="here", at="2026-12-01T10:05:00Z"):
            return {"created_at": at, "user": {"login": user}, "pull_request_url": f"https://api.github.com/repos/{REPO}/pulls/{pr}",
                    "html_url": f"https://github.com/{REPO}/pull/{pr}#discussion_r{n}", "body": body, "path": "src/a.c"}
        net = Net(routes={f"/repos/{REPO}/pulls/comments": [rc(1), rc(2, user=ME), rc(3, pr=6), rc(4, pr=6, body="@watchthelight?"),
                                                            rc(5, at="2026-12-01T09:00:00Z")],
                          f"/repos/{REPO}/pulls/5": {"number": 5, "user": {"login": ME}},
                          f"/repos/{REPO}/pulls/6": {"number": 6, "user": {"login": "bob"}}})
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #5: review comment by alice on src/a.c", f"{REPO} #6: review comment by alice on src/a.c"])

    def test_reviews_on_his_prs(self):
        revs = [review(1, "CHANGES_REQUESTED"), review(2, user=ME), review(3, at="2026-12-01T10:10:00Z"), review(4, at="2026-12-01T09:59:59Z"),
                review(5, "COMMENTED", body=None)]
        net = Net(searches=[("updated:", [pr_item()])], routes={f"/repos/{REPO}/pulls/7/reviews": revs})
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #7: review changes requested by rev", f"{REPO} #7: review commented by rev"])
        self.assertIsNone(embeds(net)[1]["description"])

    def test_merged_and_closed(self):
        merged, closed = pr_item(7, "m", created="2026-11-01T00:00:00Z", closed="2026-12-01T10:05:00Z"), pr_item(8, "c", created="2026-11-01T00:00:00Z", closed="2026-12-01T10:06:00Z")
        old = pr_item(9, "old", created="2026-11-01T00:00:00Z", closed="2026-12-01T09:00:00Z")
        net = Net(searches=[("updated:", [merged, closed, old, pr_item(10, "open", created="2026-11-01T00:00:00Z")])],
                  routes={f"/repos/{REPO}/pulls/7": {"merged_at": "x", "merged_by": {"login": "maint"}}, f"/repos/{REPO}/pulls/8": {"merged_at": None}})
        run(net)
        got = {e["title"]: (e["color"], e["description"]) for e in embeds(net)}
        self.assertEqual(got, {f"{REPO} #7 MERGED: m": (0x2ECC71, "by maint"), f"{REPO} #8 closed: c": (0xE74C3C, "by the maintainer")})

    def test_a_merge_without_a_merger_still_posts(self):
        net = Net(searches=[("updated:", [pr_item(closed="2026-12-01T10:05:00Z")])], routes={f"/repos/{REPO}/pulls/7": {"merged_at": "x", "merged_by": None}})
        run(net)
        self.assertEqual(embeds(net)[0]["description"], "by ?")

    def test_a_pr_he_opened(self):
        net = Net(searches=[("created:", [pr_item(7, "new", created="2026-12-01T10:02:00Z"), pr_item(8, "early", created="2026-12-01T09:00:00Z")])])
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #7: your PR opened: new"])

    def test_mentions_in_new_issues_and_prs(self):
        def it(n, body, user="carol", at="2026-12-01T10:05:00Z", **kw):
            return {"number": n, "created_at": at, "user": {"login": user}, "body": body, "html_url": f"https://github.com/{REPO}/issues/{n}", **kw}
        found = [it(3, "@watchthelight hello"), it(4, "@watchthelight", pull_request={}), it(5, "@watchthelight", user=ME), it(6, "@watchthelight-labs"),
                 it(7, "@watchthelight", at="2026-12-01T10:10:00Z"), it(8, "```\n@watchthelight\n```")]
        net = Net(searches=[("mentions:", found)])
        run(net)
        self.assertEqual(titles(net), [f"{REPO} #3: mentioned in a new issue by carol", f"{REPO} #4: mentioned in a new PR by carol"])

    def test_the_search_starts_at_the_window_start(self):
        net = Net()
        run(net, since="2026-12-01T10:00:00.123Z")
        self.assertTrue(net.queries)
        for q in net.queries:
            self.assertIn(">=2026-12-01T10:00:00Z", q)


class Edges(unittest.TestCase):
    def test_the_end_of_the_window_is_not_in_it(self):
        net = Net([comment(1, "a", at="2026-12-01T10:10:00Z"), comment(2, "b", at="2026-12-01T10:09:59Z")])
        run(net)
        self.assertEqual(len(embeds(net)), 1)
        self.assertIn("issuecomment-2", embeds(net)[0]["url"])

    def test_the_end_applies_to_search_results_too(self):
        net = Net(searches=[("created:", [pr_item(7, "x", created="2026-12-01T10:10:00Z")])])
        run(net)
        self.assertEqual(embeds(net), [])

    def test_more_than_a_hundred_results_come_in_pages(self):
        pages = [[comment(i, "a") for i in range(1, 101)], [comment(i, "a") for i in range(101, 151)]]
        net = Net(pages=pages)
        run(net)
        self.assertEqual(len(embeds(net)), 150)
        self.assertEqual(sum(len(m["embeds"]) for m in net.sent), 150)

    def test_three_pages(self):
        pages = [[comment(i, "a") for i in range(j, j + 2)] for j in (1, 3, 5)]
        net = Net(pages=pages)
        run(net)
        self.assertEqual(len(embeds(net)), 6)


class Caps(unittest.TestCase):
    def test_a_message_has_at_most_ten_embeds_and_5500_characters(self):
        net = Net([comment(i, "x" * 400) for i in range(1, 40)])
        run(net)
        self.assertEqual(len(embeds(net)), 39)
        for msg in net.sent:
            self.assertLessEqual(len(msg["embeds"]), 10)
            self.assertLessEqual(chars(msg), 5500)
        self.assertEqual(max(len(m["embeds"]) for m in net.sent), 10)       # short posts do fill a message

    def test_a_message_fills_up_to_the_limit(self):
        # one post counts 900 + 4 (" ...") + the title and the name; five of them are about 5000
        net = Net([comment(i, "y" * 1500) for i in range(1, 7)])
        run(net)
        self.assertEqual(sorted(len(m["embeds"]) for m in net.sent), [1, 5])
        self.assertTrue(all(chars(m) <= 5500 for m in net.sent))

    def test_long_text_is_cut(self):
        net = Net([comment(1, "z" * 2000)])
        run(net)
        self.assertEqual(embeds(net)[0]["description"], "z" * 900 + " ...")
        self.assertEqual(len(embeds(net)[0]["description"]), 904)

    def test_a_text_of_900_characters_is_not_cut(self):
        net = Net([comment(1, "z" * 900)])
        run(net)
        self.assertEqual(embeds(net)[0]["description"], "z" * 900)

    def test_a_long_title_is_cut_to_250(self):
        net = Net([comment(1, "a", user="u" * 400)])
        run(net)
        self.assertEqual(len(embeds(net)[0]["title"]), 250)

    def test_the_retry_wait_is_capped_at_thirty_seconds(self):
        net = Net([comment(1, "a")], hook_errors=[http_error(429, retry_after=900)])
        with mock.patch.object(time, "sleep") as sleep:
            with mock.patch.dict(os.environ, {"DISCORD_WEBHOOK": HOOK, "WATCH_REPOS": REPO, "SINCE": "2026-12-01T10:00:00Z", "UNTIL": "2026-12-01T10:10:00Z",
                                              "GITHUB_TOKEN": "t", "TEST": "0", "STATE_FILE": ""}), \
                    mock.patch("urllib.request.urlopen", net), contextlib.redirect_stdout(io.StringIO()):
                runpy.run_path(SCRIPT, run_name="__main__")
        sleep.assert_called_once_with(30)


class Partial(unittest.TestCase):
    def test_the_second_message_failing_leaves_the_first_posted_and_fails_the_run(self):
        net = Net([comment(i, "x" * 2000) for i in range(1, 9)], hook_errors=[None] + [http_error(503)] * 4)
        with self.assertRaises(urllib.error.HTTPError):
            run(net)
        self.assertEqual(len(net.sent), 1)


if __name__ == "__main__":
    unittest.main()
