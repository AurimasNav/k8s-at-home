"""Start FlareSolverr so that it keeps login form data and cookies out of its log, and opens Chrome in a window.

FlareSolverr logs every /v1 request body at info ("Incoming request => POST /v1 body: ...")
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

The window: FlareSolverr starts a virtual screen (Xvfb) but still runs Chrome headless, and since
the end of December 2026 Cloudflare keeps challenging a headless Chrome until the time-out
(FlareSolverr/FlareSolverr#1835). Without headless, on that same screen, Kinozal and RuTracker pass
in 14 to 23 s. Same change as the open PR FlareSolverr/FlareSolverr#1844; drop that part when a
release has it.

Remove this file, and the command and mount in flaresolverr.yaml, once a FlareSolverr release has
the window and no longer logs form data and cookies (tracked in AurimasNav/k8s-at-home#1187).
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
import types
import urllib.parse
import uuid
import wsgiref.util

APP = os.environ.get("FLARESOLVERR_APP", "/app")  # the image's source dir
sys.path.insert(0, APP)

import dtos  # noqa: E402
import flaresolverr_service  # noqa: E402
import utils  # noqa: E402

_resolve_challenge = flaresolverr_service._resolve_challenge


def _resolve_and_hide_cookies(req, method):
    max_timeout_ms = req.maxTimeout
    res = _resolve_challenge(req, method)
    # the cookies the solve got back (after a login, the session): the debug "Response =>" line lists them
    _hide([c.get("value") for c in getattr(res.result, "cookies", None) or [] if isinstance(c, dict)], max_timeout_ms)
    return res


# fail at start if a FlareSolverr bump stops calling it by this name
for _cmd in (flaresolverr_service._cmd_request_get, flaresolverr_service._cmd_request_post):
    if "_resolve_challenge" not in _cmd.__code__.co_names:
        raise SystemExit(f"hide_logins.py: {_cmd.__name__} no longer calls _resolve_challenge, cookies would reach the log")
flaresolverr_service._resolve_challenge = _resolve_and_hide_cookies

# --- open Chrome in a window ---
_uc = utils.uc


def _chrome_in_a_window(*args, options, **kwargs):
    # a Wayland session would otherwise win over the virtual screen
    options.add_argument("--ozone-platform=x11")
    return _uc.Chrome(*args, options=options, **{**kwargs, "headless": False})


# fail at start if a FlareSolverr bump starts Chrome in another way: every solve would time out again
if not {"uc", "Chrome", "start_xvfb_display"} <= set(utils.get_webdriver.__code__.co_names):
    raise SystemExit("hide_logins.py: get_webdriver no longer starts uc.Chrome on a virtual screen, can't give it a window")
# only utils' view of the module: undetected_chromedriver itself refers to its class by name
utils.uc = types.SimpleNamespace(**{**vars(_uc), "Chrome": _chrome_in_a_window})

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
            app = runpy.run_path(f"{APP}/flaresolverr.py", run_name="hide_logins_check")["app"]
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
    raise SystemExit(f"hide_logins.py: can't keep login form data out of the log ({e}), not starting") from e

if __name__ == "__main__":
    # flaresolverr.py configures logging itself; the hiding above covers it too
    sys.argv = [f"{APP}/flaresolverr.py"]
    runpy.run_path(f"{APP}/flaresolverr.py", run_name="__main__")
