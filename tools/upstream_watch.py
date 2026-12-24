#!/usr/bin/env python3
# <wtl> project: watchthelight-labs | file: tools/upstream_watch.py | author: watchthelight </wtl>
"""Posts upstream activity to Discord for each repo of WATCH_REPOS: watchthelight's PRs opened, comments and reviews
on his PRs, his PRs being closed or merged, and @mentions. Run on a schedule by .github/workflows/upstream-watch.yml.
It posts what happened from SINCE up to, not including, UNTIL (ISO times). UNTIL is the creation time of this run
(default: now). SINCE is, in this order: the variable SINCE if it is set; else the end of the last complete window,
which STATE_FILE keeps, or the creation time of the last successful run (LAST_RUN) when there is no state file; else
one hour ago. With HOURS the window starts at the earlier of HOURS ago and that time, so a short test run cannot
leave a gap.

STATE_FILE (JSON, optional) holds the keys of the last 1000 events that went out, with their time, and the end of the
last complete window. A key is the kind of the event and its address (for a close or merge also its time). The file is written after every message that
Discord accepted, so a run that fails halfway and is run again posts only what is still missing. A window is complete
when no search result was cut short (incomplete_results) and every message was delivered or refused for good.
Events that cannot be read (missing field, null, 404 or 410 on a lookup) are skipped with a warning and do not keep the
window open: an item that stays unreadable would otherwise block every later run. They are listed in the job summary, so
they can be posted by hand. A message that arrived at Discord but whose reply was lost (timeout) is posted again by a
rerun: delivery is at least once. Posts that Discord refuses and warnings go to the job summary (GITHUB_STEP_SUMMARY). Mentions in code, in quotes and in inline code
are not mentions (quotes by decision, see QUOTED), and no message pings anybody (allowed_mentions)."""
import contextlib, json, os, re, sys, time, urllib.error, urllib.request, urllib.parse

GH = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "")
HOOK = os.environ["DISCORD_WEBHOOK"]
ME = os.environ.get("WATCH_USER", "watchthelight")
REPOS = os.environ.get("WATCH_REPOS", "nullmoth/nvidia-macos-driver").split()
FMT = "%Y-%m-%dT%H:%M:%SZ"
STATE_FILE = os.environ.get("STATE_FILE", "")
KEEP = 1000
TIMEOUT = 30
# Discord: at most 10 embeds per message and 6000 characters of title, description and author name in all of them
MAX_EMBEDS, MAX_CHARS = 10, 5500
MENTION = re.compile(r"(?<!\w)@%s(?![\w-]|\.\w)" % re.escape(ME), re.I)   # the whole handle, not @watchthelight-labs or @watchthelight.org
# Code is not a mention for GitHub. Quotes are skipped on the maintainer's decision, not on a proof that GitHub sends nothing for them
FENCED = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)", re.M | re.S)
INLINE = re.compile(r"(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)", re.S)      # a code span does not cross a blank line
QUOTED = re.compile(r"^ {0,3}>.*$", re.M)


def now():
    return time.strftime(FMT, time.gmtime(time.time()))


def load_state():
    """(posted, until, found): the event keys with their time, the end of the last complete window, and whether the
    file was there and readable. Without it the old way is used: the last successful run."""
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return {}, "", False
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        posted = {str(k): str(v) for k, v in d["posted"].items()}
        until = d.get("until")
        if not (isinstance(until, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", until)):
            until = ""
        elif until > now():
            print(f"::warning::state file {STATE_FILE} ends its last window in the future ({until}), going by the last successful run")
            until = ""
        return posted, until, True
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:
        print(f"::warning::state file {STATE_FILE} is not usable ({type(e).__name__}), going by the last successful run")
        return {}, "", False


def save_state():
    if not STATE_FILE:
        return
    newest = dict(sorted(posted.items(), key=lambda kv: kv[1])[-KEEP:])
    posted.clear()
    posted.update(newest)
    os.makedirs(os.path.dirname(os.path.abspath(STATE_FILE)), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"posted": posted, "until": state_until}, f, indent=0, sort_keys=True)
    os.replace(tmp, STATE_FILE)


def summary(*lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


posted, state_until, have_state = load_state()


def window_start():
    if os.environ.get("SINCE"):
        return os.environ["SINCE"]
    last = state_until or os.environ.get("LAST_RUN", "")
    hours = os.environ.get("HOURS", "").strip()
    if hours:
        ago = time.strftime(FMT, time.gmtime(time.time() - float(hours) * 3600))
        return min(ago, last) if last else ago
    return last or time.strftime(FMT, time.gmtime(time.time() - 3600))


SINCE = window_start()
UNTIL = os.environ.get("UNTIL") or now()


def inside(t):
    return SINCE <= (t or "") < UNTIL


def mentioned(text):
    text = INLINE.sub(" ", FENCED.sub(" ", text or ""))
    return bool(MENTION.search(QUOTED.sub(" ", text)))


def login(x):
    """who wrote it; GitHub gives null for a deleted account"""
    return ((x or {}).get("user") or {}).get("login") or "ghost"


broken = []
@contextlib.contextmanager
def guard(repo, kind, item):
    """one event that cannot be read is a warning, not the end of the run"""
    try:
        yield
    except (KeyError, TypeError, AttributeError) as e:
        broken.append((repo, kind, item.get("html_url") if isinstance(item, dict) else None, type(e).__name__))
    except urllib.error.HTTPError as e:
        if e.code not in (404, 410):
            raise
        broken.append((repo, kind, item.get("html_url") if isinstance(item, dict) else None, f"HTTP {e.code}"))


incomplete = []
def gh(path, params=None):
    url = path if path.startswith("http") else GH + path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    out = []
    while url:
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}",
                                                   "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.load(r)
            link = r.headers.get("Link", "")
        if isinstance(data, dict) and "items" in data:
            if data.get("incomplete_results"):
                incomplete.append(url)
            data = data["items"]
        if not isinstance(data, list):
            return data
        out += data
        url = next((p.split(";")[0].strip("<> ") for p in link.split(",") if 'rel="next"' in p), None)
    return out


_issue = {}
def issue(url):
    if url not in _issue:
        _issue[url] = gh(url)
    return _issue[url]


posts, queued = [], set()
def post(kind, title, url, body, color, who, at=""):
    """kind and address are the key of an event: a PR that was opened and then merged is two events. A close or merge
    also has its time (at), so a PR closed again after a reopen is a new event."""
    key = f"{kind} {url} {at}".strip() if kind else None      # the test message has none and always goes out
    if key and (key in posted or key in queued):
        return
    queued.add(key)
    body = (body or "").strip()
    posts.append((key, {"title": title[:250], "url": url, "description": (body[:900] + (" ..." if len(body) > 900 else "")) or None,
                        "color": color, "author": {"name": who}}))


for repo in REPOS:
    # issue and PR conversation comments
    for c in gh(f"/repos/{repo}/issues/comments", {"since": SINCE, "per_page": 100}):
        with guard(repo, "comment", c):
            if not inside(c.get("created_at")) or login(c) == ME:
                continue
            it = issue(c["issue_url"])
            mine = login(it) == ME and "pull_request" in it
            if mine or mentioned(c.get("body")):
                kind = "comment on your PR" if mine else "mention"
                post(kind, f"{repo} #{it['number']}: {kind} by {login(c)}", c["html_url"], c.get("body"), 0x3498DB if mine else 0xF1C40F, login(c))
    # review comments on code
    for c in gh(f"/repos/{repo}/pulls/comments", {"since": SINCE, "per_page": 100}):
        with guard(repo, "review comment", c):
            if not inside(c.get("created_at")) or login(c) == ME:
                continue
            pr = issue(c["pull_request_url"])
            if login(pr) == ME or mentioned(c.get("body")):
                post("review comment", f"{repo} #{pr['number']}: review comment by {login(c)} on {c.get('path', '')}", c["html_url"],
                     c.get("body"), 0x9B59B6, login(c))
    # reviews and state changes on his PRs
    for pr in gh("/search/issues", {"q": f"repo:{repo} is:pr author:{ME} updated:>={SINCE[:19]}Z", "per_page": 100}):
        n = pr.get("number")
        with guard(repo, "PR", pr):
            for rv in gh(f"/repos/{repo}/pulls/{n}/reviews", {"per_page": 100}):
                with guard(repo, "review", rv):
                    if inside(rv.get("submitted_at")) and login(rv) != ME:
                        post("review", f"{repo} #{n}: review {rv['state'].lower().replace('_', ' ')} by {login(rv)}", rv["html_url"],
                             rv.get("body"), 0x9B59B6, login(rv))
        with guard(repo, "closed PR", pr):
            if inside(pr.get("closed_at")):
                full = gh(f"/repos/{repo}/pulls/{n}")
                merged = bool(full.get("merged_at"))
                post("merged" if merged else "closed", f"{repo} #{n} {'MERGED' if merged else 'closed'}: {pr['title']}", pr["html_url"],
                     f"by {(full.get('merged_by') or {}).get('login', '?') if merged else 'the maintainer'}", 0x2ECC71 if merged else 0xE74C3C, ME, pr["closed_at"])
    # PRs he opened
    for it in gh("/search/issues", {"q": f"repo:{repo} is:pr author:{ME} created:>={SINCE[:19]}Z", "per_page": 100}):
        with guard(repo, "opened PR", it):
            if inside(it.get("created_at")):
                post("opened", f"{repo} #{it['number']}: your PR opened: {it['title']}", it["html_url"], it.get("body"), 0x2ECC71, ME)
    # mentions in new issue / PR bodies
    for it in gh("/search/issues", {"q": f"repo:{repo} mentions:{ME} created:>={SINCE[:19]}Z", "per_page": 100}):
        with guard(repo, "mention in a new issue", it):
            if inside(it.get("created_at")) and login(it) != ME and mentioned(it.get("body")):
                post("new mention", f"{repo} #{it['number']}: mentioned in a new {'PR' if 'pull_request' in it else 'issue'} by {login(it)}",
                     it["html_url"], it.get("body"), 0xF1C40F, login(it))

if os.environ.get("TEST") == "1":
    post(None, "upstream watch is running", "https://github.com/watchthelight-labs/.github/actions",
         f"Watching {', '.join(REPOS)} for comments on PRs by {ME}, closes and merges, and mentions.", 0x95A5A6, "upstream-watch")

def size(p):
    return len(p["title"]) + len(p["description"] or "") + len(p["author"]["name"])


def batches(items):
    cur, n = [], 0
    for p in items:
        if cur and (len(cur) == MAX_EMBEDS or n + size(p[1]) > MAX_CHARS):
            yield cur
            cur, n = [], 0
        cur.append(p)
        n += size(p[1])
    if cur:
        yield cur


def send(embeds):
    """One message. True when Discord took it, False when it refused the content (400 or 413). A 429 or 5xx is tried
    again a few times, then raised. Any other error (401, 403, 404: a wrong or deleted webhook) is raised at once, so
    the run fails and the same window is tried again by the next one."""
    req = urllib.request.Request(HOOK, data=json.dumps({"username": "NullMoth watch", "embeds": embeds, "allowed_mentions": {"parse": []}}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "upstream-watch"})
    for attempt in range(4):
        try:
            urllib.request.urlopen(req, timeout=TIMEOUT).read()
            return True
        except urllib.error.HTTPError as e:
            if e.code in (400, 413):
                print(f"::warning::Discord refused a message of {len(embeds)} embed(s): HTTP {e.code}")
                return False
            if attempt == 3 or not (e.code == 429 or e.code >= 500):
                raise
            try:
                wait = min(float((e.headers or {}).get("Retry-After") or 0), 30)
            except ValueError:
                wait = 0
            time.sleep(max(wait, 2 * (attempt + 1)))


refused = []
def deliver(batch):
    if send([e for _, e in batch]):
        for key, _ in batch:      # written now, so a run that fails later does not post these again
            if key:
                posted[key] = now()
        save_state()
    elif len(batch) > 1:          # one refused post must not take the others with it
        for one in batch:
            deliver([one])
    else:
        refused.append(batch[0][1])


for batch in batches(posts):
    deliver(batch)
if STATE_FILE:
    if incomplete:
        state_until = state_until or SINCE      # everything before SINCE was done by an earlier window
    else:
        state_until = max(state_until, UNTIL)
    save_state()
lines = []
for e in refused:
    lines.append(f"- Discord refused: {e['title']} {e['url']}")
for repo, kind, url, why in broken:
    lines.append(f"- could not read a {kind} in {repo} ({why}): {url or 'no address'}")
for url in incomplete:
    lines.append(f"- GitHub said the search result is incomplete, so this window is not marked complete: {url}")
for line in lines:
    print("::warning::" + line[2:])
if lines:
    summary("### upstream-watch", *lines)
print(f"since {SINCE} until {UNTIL}: {len(posts)} post(s)")
