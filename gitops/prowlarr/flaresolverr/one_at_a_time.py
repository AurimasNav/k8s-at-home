"""Start FlareSolverr so that it solves one Cloudflare challenge at a time and keeps login form data
and cookies out of its log.

One at a time: FlareSolverr starts a headless Chrome for every /v1 request and solves up to four at
once; it has no setting to limit that (FlareSolverr/FlareSolverr#1735 adds MAX_CONCURRENT_SOLVES,
not merged yet). Two Chromes don't fit in its 1 GiB limit together: when Prowlarr retries RuTracker
and Kinozal in the same second, both thrash at the limit, both time out after 60 s, Prowlarr
disables both trackers for another 24 h, and the node stalls for minutes.

This wraps flaresolverr_service._resolve_challenge (browser start, solve, browser quit) in a
semaphore and then runs /app/flaresolverr.py unchanged. A queued request waits out of its own
maxTimeout (Prowlarr's FlareSolverr "Request Timeout"; Prowlarr gives up 5 s after it), and its
solve gets what is left, capped at SOLVE_TIMEOUT_SECONDS, so it normally finishes before Prowlarr
gives up. Browser start and quit run outside FlareSolverr's own solve timeout; RESERVE_MS covers
them, but a Chrome that takes longer than that to quit can still run past the caller.
Waitress gets 16 threads instead of 4, and at most WAITRESS_THREADS - MAX_SOLVES - 3 requests may
queue (more are refused at once), so /health and new requests always find a free thread.

Log: FlareSolverr logs every /v1 request body at info ("Incoming request => POST /v1 body: ...")
and the whole answer at debug ("Response => ..."). Prowlarr's RuTracker login is a request.post
whose postData holds login_username and login_password, so the password reached the pod log in
plain text; at debug the session cookie the login gets back follows. FlareSolverr/FlareSolverr#1753
reports this (open); the open PR FlareSolverr/FlareSolverr#1783 would hide only keys named "password".

What is hidden: every value of a /v1 request except the fields in SHOWN (cmd, url, maxTimeout, ...).
That covers form values (field names stay: login_username=<hidden>&login_password=<hidden>), cookie
values (names stay), proxy credentials and any field a later FlareSolverr adds; plus the cookie
values a solve returns. The answer Prowlarr gets is unchanged.
How: a log record factory replaces these values in every record of the process, whatever logger or
handler (FlareSolverr sets up its logging after this file has run), also URL-encoded or escaped,
since debug logs the page HTML and errors can echo them. A value stays hidden until HIDE_AFTER_S
after its request's maxTimeout. Values shorter than SHORT characters are hidden only where they
stand alone (next to = & quotes and the like), so remember=1 doesn't blank every 1 in the line.
Fail-safe: at start a made-up login is posted to flaresolverr.py's own /v1 route at debug level
(browser part stubbed). If a made-up value reaches a log line, stdout or stderr, or a FlareSolverr
bump moved what this hooks, the wrapper exits instead of starting.

Remove this file, and the command and mount in flaresolverr.yaml, once a FlareSolverr release has
its own concurrency limit (tracked in AurimasNav/k8s-at-home#1187) and no longer logs form data
and cookies; if only the limit has arrived, keep the log part (here or in a smaller wrapper).
"""

import contextlib
import html
import io
import json
import logging
import os
import re
import runpy
import sys
import threading
import time
import urllib.parse
import uuid
import wsgiref.util

APP = os.environ.get("FLARESOLVERR_APP", "/app")  # the image's source dir
sys.path.insert(0, APP)

import dtos  # noqa: E402
import flaresolverr_service  # noqa: E402
import waitress  # noqa: E402

MAX_SOLVES = int(os.environ.get("MAX_CONCURRENT_SOLVES", "1"))
SOLVE_TIMEOUT_MS = int(os.environ.get("SOLVE_TIMEOUT_SECONDS", "60")) * 1000
WAITRESS_THREADS = int(os.environ.get("WAITRESS_THREADS", "16"))
# kept free after a wait: browser start and quit run outside FlareSolverr's own solve timeout
RESERVE_MS = 15_000
# don't start a browser with less than this left to solve in
MIN_SOLVE_MS = 20_000

_slots = threading.BoundedSemaphore(MAX_SOLVES)
# a queued request holds a waitress thread; refuse beyond this so /health and new requests always get one
MAX_QUEUED = max(WAITRESS_THREADS - MAX_SOLVES - 3, 1)
_queued = threading.BoundedSemaphore(MAX_QUEUED)
_resolve_challenge = flaresolverr_service._resolve_challenge


def _resolve_one_at_a_time(req, method):
    budget_ms = int(req.maxTimeout)  # FlareSolverr sets 60000 when the caller sent none
    start = time.monotonic()
    waited_ms = 0
    if not _slots.acquire(blocking=False):
        max_wait_ms = budget_ms - RESERVE_MS - MIN_SOLVE_MS
        logging.info("Another challenge is being solved, queued (waits up to %.0f s)", max(max_wait_ms, 0) / 1000)
        if max_wait_ms <= 0:
            raise Exception("Another challenge is being solved, and maxTimeout leaves no time to wait for it.")
        if not _queued.acquire(blocking=False):
            raise Exception(f"Another challenge is being solved, and {MAX_QUEUED} requests are already waiting.")
        try:
            got_slot = _slots.acquire(timeout=max_wait_ms / 1000)
        finally:
            _queued.release()
        if not got_slot:
            raise Exception(f"Another challenge was still being solved after {max_wait_ms / 1000:.0f} s in the queue.")
        waited_ms = int((time.monotonic() - start) * 1000)
        logging.info("Waited %.1f s in the queue", waited_ms / 1000)
    try:
        left_ms = budget_ms - waited_ms - (RESERVE_MS if waited_ms else 0)
        req.maxTimeout = min(SOLVE_TIMEOUT_MS, left_ms)
        res = _resolve_challenge(req, method)
    finally:
        _slots.release()
    # the cookies the solve got back (after a login, the session): the debug "Response =>" line lists them
    _hide([c.get("value") for c in getattr(res.result, "cookies", None) or [] if isinstance(c, dict)], budget_ms)
    return res


# fail at start rather than silently run unlimited if a FlareSolverr bump stops calling it by this name
for _cmd in (flaresolverr_service._cmd_request_get, flaresolverr_service._cmd_request_post):
    if "_resolve_challenge" not in _cmd.__code__.co_names:
        raise SystemExit(f"one_at_a_time.py: {_cmd.__name__} no longer calls _resolve_challenge, the limit would not apply")
flaresolverr_service._resolve_challenge = _resolve_one_at_a_time

# --- keep login form data and cookies out of the log ---
HIDDEN = "<hidden>"
# request fields logged as they are (FlareSolverr v3.5.2's V1RequestBase); every other value is hidden
SHOWN = {"cmd", "url", "maxTimeout", "session", "session_ttl_minutes", "returnOnlyCookies", "returnScreenshot",
         "waitInSeconds", "disableMedia", "tabs_till_verify", "download", "returnRawHtml", "userAgent"}
# a solve thread that outlives its request can still log (debug page HTML)
HIDE_AFTER_S = 600
SHORT = 4
# a character that can't stand right next to a hidden short value (not around values in form data, cookie lists, reprs)
_INNER = r"""[^\s=&'",:;(){}\[\]<>]"""
_hidden = {}  # text to hide -> time.monotonic() until which it is hidden
_hidden_lock = threading.Lock()


def _leaves(value):
    if isinstance(value, dict):
        return [x for v in value.values() for x in _leaves(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _leaves(v)]
    return [value]


def _request_values(fields):
    """The values of a /v1 request body that must not be logged."""
    values = []
    for key, value in fields.items():
        if key in SHOWN:
            continue
        if key == "postData" and isinstance(value, str):
            # as FlareSolverr splits it; a part without "=", or whose name isn't a plain field name
            # (JSON-like data), is hidden whole, name included
            for pair in value.lstrip("?").split("&"):
                name, sep, val = pair.partition("=")
                values += [val] if sep and re.fullmatch(r"[\w.%\[\]-]+", name) else [pair, name, val]
        elif key == "cookies" and isinstance(value, list):
            values += [c.get("value") if isinstance(c, dict) else c for c in value]
        else:
            values += _leaves(value)
    return values


def _forms(value):
    """A value as it can show up in a log line: as sent, URL-decoded or -encoded, as FlareSolverr writes
    it into the form page it posts from, and escaped inside a Python or JSON string."""
    raw = str(value)
    text = urllib.parse.unquote(raw)
    forms = {raw, text, urllib.parse.unquote_plus(raw), urllib.parse.quote(text), urllib.parse.quote(text, safe=""),
             urllib.parse.quote_plus(text), html.escape(urllib.parse.quote(text.replace('"', "&quot;"))),
             # as a page echoes it (Chrome's page_source escapes & < > and, in attributes, ")
             html.escape(text), html.escape(text, quote=False), html.escape(text, quote=False).replace('"', "&quot;")}
    for _ in range(2):  # escaped once, or twice (an error text inside the logged answer)
        for form in list(forms):
            escaped = form.replace("\\", "\\\\")
            forms |= {escaped.replace("'", "\\'"), escaped.replace('"', '\\"'), repr(form)[1:-1], json.dumps(form)[1:-1]}
    return forms - {""}


def _hide(values, max_timeout_ms):
    try:
        seconds = int(max_timeout_ms) / 1000
    except (TypeError, ValueError):
        seconds = 60
    until = time.monotonic() + max(seconds, 60) + HIDE_AFTER_S
    forms = {form for value in values if value not in (None, "") for form in _forms(value)}
    with _hidden_lock:
        for form in forms:
            _hidden[form] = max(_hidden.get(form, 0), until)


def _scrub(text):
    now = time.monotonic()
    with _hidden_lock:
        for form in [form for form, until in _hidden.items() if until < now]:
            del _hidden[form]
        forms = sorted(_hidden, key=len, reverse=True)
    for form in forms:
        if len(form) >= SHORT:
            text = text.replace(form, HIDDEN)
        else:
            text = re.sub(f"(?<!{_INNER}){re.escape(form)}(?!{_INNER})", HIDDEN, text)
    return text


_make_record = logging.getLogRecordFactory()


def _record_without_secrets(*args, **kwargs):
    record = _make_record(*args, **kwargs)
    if _hidden:
        try:
            text = record.getMessage()
        except Exception:
            text = f"{record.msg} {record.args}"  # a broken format string; logging would print both
        record.msg, record.args = _scrub(text), ()
        if record.exc_info and not record.exc_text:
            record.exc_text = _scrub(logging.Formatter().formatException(record.exc_info))
        if record.stack_info:
            record.stack_info = _scrub(record.stack_info)
    return record


def _request_init_hiding_values(self, *args, **kwargs):
    _request_init(self, *args, **kwargs)
    _hide(_request_values(vars(self)), getattr(self, "maxTimeout", None))


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


def _check_log():
    """Post a made-up login to flaresolverr.py's own /v1 route at debug level, with the browser part
    replaced by a stub (a solve that returns a session cookie and a page echoing the password, and one
    that fails with an error echoing it), and fail if a made-up value reaches a log line, stdout or stderr."""
    global _resolve_challenge
    tag = uuid.uuid4().hex[:12]
    user, password, cookie, session = (f"Check{name}{tag}" for name in ("User", "Pass", "Cookie", "Session"))

    def stub(req, method):
        if req.url.endswith("/fail"):
            raise Exception(f"made-up error echoing {password}")
        return dtos.ChallengeResolutionT({"status": dtos.STATUS_OK, "message": "", "result": {
            "url": req.url, "status": 200, "headers": {}, "userAgent": "check",
            "cookies": [{"name": "bb_session", "value": session}],
            "response": f'<input name="login_password" value="{password}">'}})

    root, capture, out, answers = logging.getLogger(), _Lines(), io.StringIO(), []
    saved = root.handlers[:], root.level, _resolve_challenge
    root.handlers, _resolve_challenge = [capture], stub
    root.setLevel(logging.DEBUG)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            # flaresolverr.py's routes without its __main__ part (no logging set-up, no server)
            app = runpy.run_path(f"{APP}/flaresolverr.py", run_name="one_at_a_time_check")["app"]
            for path in ("/login.php", "/fail"):
                body = json.dumps({
                    "cmd": "request.post", "url": f"https://log-check.invalid{path}", "maxTimeout": 60000,
                    "postData": f"login_username={user}&login_password={password}",
                    "cookies": [{"name": "bb_ssl", "value": cookie}]}).encode()
                environ = {"REQUEST_METHOD": "POST", "PATH_INFO": "/v1", "CONTENT_TYPE": "application/json",
                           "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body), "wsgi.errors": out}
                wsgiref.util.setup_testing_defaults(environ)
                answers.append(b"".join(app(environ, lambda status, headers, exc_info=None: None)).decode())
    finally:
        root.handlers, _resolve_challenge = saved[0], saved[2]
        root.setLevel(saved[1])
        with _hidden_lock:
            _hidden.clear()
    leaked = [text for text in [*capture.lines, out.getvalue()] if any(v in text for v in (user, password, cookie, session))]
    if leaked:
        raise Exception(f"a made-up value reached {len(leaked)} log line(s), first: {leaked[0][:300]!r}")
    if session not in answers[0]:
        raise Exception("the answer to the caller lost the session cookie")


# fail at start rather than log a login in plain text if a FlareSolverr bump moved what this hooks
try:
    _request_init = dtos.V1RequestBase.__init__
    dtos.V1RequestBase.__init__ = _request_init_hiding_values
    logging.setLogRecordFactory(_record_without_secrets)
    _check_log()
except Exception as e:
    raise SystemExit(f"one_at_a_time.py: can't keep login form data out of the log ({e}), not starting") from e

_serve = waitress.serve


def _serve_more_threads(*args, **kwargs):
    kwargs.setdefault("threads", WAITRESS_THREADS)
    return _serve(*args, **kwargs)


waitress.serve = _serve_more_threads

if __name__ == "__main__":
    # flaresolverr.py configures logging itself; the messages above log through it
    sys.argv = [f"{APP}/flaresolverr.py"]
    runpy.run_path(f"{APP}/flaresolverr.py", run_name="__main__")
