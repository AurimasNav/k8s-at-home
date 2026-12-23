"""Refresh the data that GitHub's runners can't download, in AurimasNav/atlieku-surinkimo-grafikas.

Šiukšliavežė builds its schedule data on GitHub Actions, but some sources refuse GitHub's
runners: the Address Register (get.data.gov.lt answers them 500/403) and the municipal sites
listed in the app's `snapshot.site_copies()` (403, at the network level). The build reads
committed copies of them in pipeline/data instead. This cluster is in Lithuania, so it can take
those copies. The same steps also drop the app's acknowledged warnings that no build has given
for 30 days (the `known` job, `schedule_pipeline.known --prune`: pipeline/known-warnings.json):

1. Shallow-clone main (a public repo: no token), `uv sync --locked`, and run the job's command
   in pipeline/ (`python -m schedule_pipeline.snapshot --copies`, `--register`, or
   `schedule_pipeline.known --prune`). A run that fails is retried (--attempts, --retry-wait).
2. If `git status --porcelain -- <the job's path>` is empty, stop (and close the job's PR if one
   is still open: main already has that data). `copies` closes the PR of each site that no longer
   differs, also when others do.
3. Otherwise commit the job's path to its bot branch, recreated from main on every run,
   force-push it, and open a PR unless one is open for that branch. `copies` does so for each
   site that changed, on a branch of its own (data/site-copies-kedainiu-r): the build tests
   every copy, so in one PR a site whose new files can't be read yet would hold back the others'.
4. Wait up to --wait-minutes for the head commits' `check` and `build` check runs (main's
   required checks). As soon as both succeed for a PR, merge it with a merge commit. If either
   fails for one, or they time out, leave that PR open, still merge the others, and exit 1 at the
   end naming it, so the Job fails (KubeJobFailed).

If the last attempt fails, what it did save is still committed (each copy and each
municipality's snapshot is saved whole; `known --prune` writes its file only when it succeeds),
and the script exits 1 at the end.

The `daily` job (CronJob daily-data) clones nothing: it starts the app's daily data run (the
Schedule data workflow, schedule-data.yml) with a repository_dispatch of type `daily-data`, as
GitHub starts the workflow's own schedule hours late. It then waits until GitHub lists the run
the dispatch made (the dispatch itself answers only 204). While GitHub doesn't answer (no
answer, 5xx) it asks again, the dispatch every 5 minutes for an hour, so an outage of GitHub's
that passes needs nobody. It exits 1 if GitHub refuses the dispatch (4xx), never answers it, or
lists no run within --wait-minutes of taking it, so the Job fails (KubeJobFailed). It doesn't
wait for the run to finish: the app's own alerts (ScheduleData*) watch what it publishes.

Without --push it is a dry run: it clones, runs the command and lists what changed, but pushes
nothing and opens, closes or merges no PR (`daily`: sends nothing). The token (GITHUB_TOKEN, a
fine-grained PAT for that one repository) reaches git through the environment of `git push`
only, never a command line or a file, is removed from the environment of every other command,
and is never printed.
"""

import argparse
import base64
import http.client
import json
import os
import subprocess  # noqa: S404 - runs git and uv with fixed arguments
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import NamedTuple

REPO = "AurimasNav/atlieku-surinkimo-grafikas"
BASE = "main"
DATA = "pipeline/data"
REQUIRED_CHECKS = ("check", "build")  # the required status checks of main's ruleset
FAILED = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}
# No person's name or address: .invalid is reserved and belongs to no one (RFC 2606).
BOT_NAME, BOT_EMAIL = "siuksliaveze-snapshot", "siuksliaveze-snapshot@noreply.invalid"
POLL_SECONDS = 30
# The `daily` job: the repository_dispatch type the app's Schedule data workflow listens to.
DAILY_EVENT, DAILY_WORKFLOW = "daily-data", "schedule-data.yml"


class Job(NamedTuple):
    cronjob: str
    option: str
    branch: str
    title: str
    why: str
    module: str = "schedule_pipeline.snapshot"
    path: str = DATA  # what the job may change and commit
    # A PR for each folder of the path with this prefix (a site copy each), not one for all.
    folders: str = ""


TITLE_OF_A_FOLDER = "Refresh the site copy {}"

JOBS = {
    "copies": Job(
        "site-copies",
        "--copies",
        "data/site-copies",
        "Refresh the copies of the sites that refuse GitHub's runners",
        "the sites listed in `snapshot.site_copies()` refuse GitHub's runners, so their data is "
        "taken from there",
        folders="schedules-",
    ),
    "register": Job(
        "address-register",
        "--register",
        "data/address-register",
        "Refresh the Address Register snapshots",
        "get.data.gov.lt and registrucentras.lt refuse GitHub's runners, so their data is taken "
        "from there",
    ),
    # Deletion only: it never adds an entry, so it can only make ScheduleDataNewWarnings more
    # sensitive. It drops nothing (exit 1) if the record the daily job publishes is missing or
    # more than 3 days old.
    "known": Job(
        "known-warnings",
        "--prune",
        "data/known-warnings",
        "Drop acknowledged warnings no build has given for 30 days",
        "it drops the entries of `pipeline/known-warnings.json` that no build of their source has "
        "given for 30 days of its builds, from the record the daily job publishes "
        "(`known-warnings-seen.json`)",
        "schedule_pipeline.known",
        "pipeline/known-warnings.json",
    ),
}


class Failure(Exception):
    """A step that failed: the message goes to the log and the script exits 1."""

    status: int | None = None  # a GitHub API call's HTTP status (0: no answer)


def secret() -> str:
    return os.environ.get("GITHUB_TOKEN", "").strip()


def redact(text: str) -> str:
    value = secret()
    return text.replace(value, "***") if value else text


def clean_env() -> dict[str, str]:
    """The environment for git and uv: everything but the token."""
    return {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}


# No user config is read or written (HOME is an emptyDir): the identity comes with each git
# command, and paths with ą, č, ... are printed as they are.
GIT = ["git", "-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}", "-c", "core.quotePath=false"]


def git(*args: str) -> list[str]:
    return [*GIT, *args]


def shown(args: list[str]) -> str:
    """A command as the log shows it, without the options every git command gets."""
    return " ".join(["git", *args[len(GIT):]] if args[: len(GIT)] == GIT else args)


def run(
    args: list[str], cwd: Path, env: dict[str, str] | None = None, check: bool = True
) -> subprocess.CompletedProcess:
    print(f"+ {shown(args)}", flush=True)
    result = subprocess.run(args, cwd=cwd, env=env or clean_env(), check=False)  # noqa: S603
    if check and result.returncode:
        raise Failure(f"{shown(args)} exited {result.returncode}")
    return result


def output(args: list[str], cwd: Path) -> str:
    result = subprocess.run(  # noqa: S603
        args, cwd=cwd, env=clean_env(), check=True, capture_output=True, text=True
    )
    return result.stdout


# --- GitHub's REST API ---------------------------------------------------------------


class Api:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token
        self.public_checks = False

    def call(self, method: str, path: str, body: dict | None = None, ok=(200, 201), auth: bool = True):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "siuksliaveze-snapshot",
        }
        if self.token and auth:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        # A GET is tried again after a network error or a 5xx; a write is not (it may have
        # happened).
        for attempt in range(3 if method == "GET" else 1):
            if attempt:
                time.sleep(10)
            request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    status, raw = response.status, response.read()
            except urllib.error.HTTPError as error:
                status, raw = error.code, error.read()
            # An OSError covers urllib's URLError and timeouts; an answer cut short is an
            # http.client.HTTPException.
            except (OSError, http.client.HTTPException) as error:
                status, raw = 0, str(getattr(error, "reason", error)).encode()
            if status in ok or (status and status < 500):
                break
        if status not in ok:
            detail = redact(raw[:300].decode(errors="replace"))
            error = Failure(f"GitHub API {method} {path}: HTTP {status} {detail}")
            error.status = status
            raise error
        return status, (json.loads(raw) if raw.strip() else None)

    def open_prs(self, prefix: str) -> list[dict]:
        """The open PRs of the repository's own branches that start with `prefix`."""
        query = urllib.parse.urlencode({"state": "open", "base": BASE, "per_page": 100})
        _, pulls = self.call("GET", f"/repos/{REPO}/pulls?{query}")
        return [
            pr for pr in pulls
            if pr["head"]["ref"].startswith(prefix) and (pr["head"]["repo"] or {}).get("full_name") == REPO
        ]

    def open_pr(self, branch: str) -> dict | None:
        owner = REPO.split("/")[0]
        query = urllib.parse.urlencode({"state": "open", "head": f"{owner}:{branch}", "base": BASE})
        _, pulls = self.call("GET", f"/repos/{REPO}/pulls?{query}")
        return pulls[0] if pulls else None

    def check_runs(self, sha: str) -> dict[str, dict]:
        """The latest check run of each required check on the commit, by name. No fine-grained
        token permission covers check runs; the repository is public, so they are public data.
        Should GitHub refuse the token here, they are read without it."""
        path = f"/repos/{REPO}/commits/{sha}/check-runs?filter=latest&per_page=100"
        try:
            _, data = self.call("GET", path, auth=not self.public_checks)
        except Failure as error:
            if self.public_checks or not any(f"HTTP {code}" in str(error) for code in (401, 403, 404)):
                raise
            print(f"Reading the checks without the token ({error}).", flush=True)
            self.public_checks = True
            _, data = self.call("GET", path, auth=False)
        latest: dict[str, dict] = {}
        for check_run in data["check_runs"]:
            name = check_run["name"]
            if name in REQUIRED_CHECKS and (name not in latest or check_run["id"] > latest[name]["id"]):
                latest[name] = check_run
        return latest


# --- the steps -----------------------------------------------------------------------


def clone(source: str, workdir: Path) -> Path:
    repo = workdir / "repo"
    if repo.exists():
        raise Failure(f"{repo} exists: the work directory should be empty")
    workdir.mkdir(parents=True, exist_ok=True)
    run(git("clone", "--depth", "1", "--single-branch", "--branch", BASE, source, str(repo)), cwd=workdir)
    return repo


def snapshot(repo: Path, job: Job, attempts: int, retry_wait: int) -> int:
    """Runs the job's command until it succeeds, at most `attempts` times; its last exit code."""
    pipeline = repo / "pipeline"
    run(["uv", "sync", "--locked", "--no-dev"], cwd=pipeline)
    command = ["uv", "run", "--no-sync", "python", "-m", job.module, job.option]
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        code = run(command, cwd=pipeline, check=False).returncode
        if code == 0:
            return 0
        print(f"{job.module} failed (exit {code}), attempt {attempt} of {attempts}.", flush=True)
        if attempt < attempts:
            print(f"Trying again in {retry_wait // 60} minutes.", flush=True)
            time.sleep(retry_wait)
    return code


def changes(repo: Path, job: Job) -> list[str]:
    """The changed paths under the job's path, as `git status --porcelain` lists them."""
    status = output(git("status", "--porcelain", "--untracked-files=all", "--", job.path), cwd=repo)
    return [line for line in status.splitlines() if line.strip()]


def folder_of(job: Job, line: str) -> str | None:
    """The folder of the job's (Job.folders) a changed file is in, from its `git status` line."""
    parts = PurePosixPath(line[3:].strip('"')).parts
    depth = len(PurePosixPath(job.path).parts)
    return parts[depth] if len(parts) > depth + 1 and parts[depth].startswith(job.folders) else None


def split(job: Job, changed: list[str]) -> list[Job]:
    """The job once for each folder of its path that changed (Job.folders), each with a branch and
    a PR of its own. Without folders, the job."""
    if not job.folders:
        return [job] if changed else []
    folders = {folder_of(job, line) for line in changed} - {None}
    return [
        job._replace(
            branch=f"{job.branch}-{folder.removeprefix(job.folders)}",
            title=TITLE_OF_A_FOLDER.format(folder),
            path=f"{job.path}/{folder}",
            folders="",
        )
        for folder in sorted(folders)
    ]


def commit(repo: Path, job: Job, base_sha: str, snapshot_code: int) -> tuple[str, list[str]]:
    """Commits the job's path on its branch, made from main; (commit SHA, "M path" lines). The
    other changes stay in the work tree for the next branch."""
    run(git("switch", "--force-create", job.branch, base_sha), cwd=repo)
    run(git("add", "--all", "--", job.path), cwd=repo)
    files = output(git("diff", "--cached", "--name-status", "--", job.path), cwd=repo).splitlines()
    body = f"Made by the {job.cronjob} CronJob in k8s-at-home (gitops/siuksliaveze-snapshot)."
    if snapshot_code:
        body += f" The command failed (exit {snapshot_code}); these are the parts it saved."
    run(git("commit", "--quiet", "--message", job.title, "--message", body), cwd=repo)
    return output(git("rev-parse", "HEAD"), cwd=repo).strip(), files


def push(repo: Path, branch: str) -> None:
    """Force-pushes HEAD to the bot branch. The token goes in an HTTP header that git reads from
    its environment (GIT_CONFIG_*), as actions/checkout does: no command line, no file."""
    basic = base64.b64encode(f"x-access-token:{secret()}".encode()).decode()
    env = {
        **clean_env(),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }
    print(f"+ git push --force origin HEAD:refs/heads/{branch}", flush=True)
    result = subprocess.run(  # noqa: S603
        git("push", "--force", "origin", f"HEAD:refs/heads/{branch}"),
        cwd=repo, env=env, check=False, capture_output=True, text=True,
    )
    print(redact(result.stdout + result.stderr), end="", flush=True)
    if result.returncode:
        raise Failure(f"git push exited {result.returncode}")


def pr_body(job: Job, base_sha: str, files: list[str], snapshot_code: int) -> str:
    listed = [f"- `{status}` `{path}`" for status, _, path in (f.partition("\t") for f in files)]
    if len(listed) > 100:
        listed = [*listed[:100], f"- and {len(listed) - 100} more"]
    lines = [
        f"From the `{job.cronjob}` CronJob in the maintainer's k3s cluster in Lithuania "
        "([k8s-at-home](https://github.com/AurimasNav/k8s-at-home), "
        f"`gitops/siuksliaveze-snapshot`): {job.why}.",
        "",
        f"It ran `uv run python -m {job.module} {job.option}` on `{BASE}` at "
        f"{base_sha[:7]}. Changed files:",
        "",
        *listed,
        "",
    ]
    if snapshot_code:
        lines += [
            f"The command failed (exit {snapshot_code}) after saving these; the rest is "
            "unchanged. See the job's log.",
            "",
        ]
    lines.append(
        "The job merges this PR once `check` and `build` pass on its head commit. If they fail, "
        "it leaves the PR open and the job fails; the next run replaces the branch."
    )
    return "\n".join(lines)


def ensure_pr(api: Api, job: Job, body: str) -> int:
    pr = api.open_pr(job.branch)
    if pr:
        api.call("PATCH", f"/repos/{REPO}/pulls/{pr['number']}", {"title": job.title, "body": body})
        print(f"Updated PR #{pr['number']}: {pr['html_url']}", flush=True)
        return pr["number"]
    _, pr = api.call(
        "POST", f"/repos/{REPO}/pulls",
        {"title": job.title, "head": job.branch, "base": BASE, "body": body},
    )
    print(f"Opened PR #{pr['number']}: {pr['html_url']}", flush=True)
    return pr["number"]


def checks(api: Api, sha: str) -> tuple[bool, str]:
    """Whether every required check succeeded on `sha`, and their states; Failure if one failed."""
    runs = api.check_runs(sha)
    states = {name: runs[name]["conclusion"] or runs[name]["status"] if name in runs else "not started"
              for name in REQUIRED_CHECKS}
    failed = [name for name in REQUIRED_CHECKS if name in runs and runs[name]["conclusion"] in FAILED]
    if failed:
        urls = ", ".join(runs[name]["html_url"] for name in failed)
        raise Failure(f"{', '.join(failed)} failed on {sha[:7]} ({urls}); the PR stays open")
    summary = ", ".join(f"{name}: {state}" for name, state in states.items())
    return all(states[name] == "success" for name in REQUIRED_CHECKS), summary


def merge_as_they_pass(
    api: Api, opened: dict[int, str], timeout: float, poll: float = POLL_SECONDS
) -> dict[int, Failure]:
    """Merges each PR of `opened` (number: head commit) once its required checks succeed; the
    failures of those whose checks failed or didn't finish in time, or that GitHub didn't merge.
    One PR's failure doesn't stop the others. Checks GitHub doesn't answer for are asked for again
    until the time runs out."""
    deadline = time.monotonic() + timeout
    waiting, last = dict(opened), dict.fromkeys(opened, "")
    failures: dict[int, Failure] = {}
    while waiting:
        for number, sha in list(waiting.items()):
            try:
                try:
                    passed, summary = checks(api, sha)
                except Failure as error:
                    if not unanswered(error) or time.monotonic() > deadline:
                        raise
                    print(f"PR #{number}: {error}; asking again", flush=True)
                    continue
                if summary != last[number]:
                    print(f"Checks of PR #{number} on {sha[:7]}: {summary}", flush=True)
                    last[number] = summary
                if passed:
                    merge(api, number, sha, min(15, poll))
                elif time.monotonic() > deadline:
                    raise Failure(f"the checks didn't finish in time ({summary}); the PR stays open")
                else:
                    continue
            except Failure as error:
                print(f"PR #{number}: {error}", flush=True)
                failures[number] = error
            del waiting[number]
        if waiting:
            # Without the token GitHub allows 60 requests an hour.
            time.sleep(max(poll, 60 * len(waiting)) if api.public_checks else poll)
    return failures


def merge(api: Api, number: int, sha: str, pause: float = 15) -> None:
    """Merges the PR with a merge commit, only at `sha` (the commit whose checks passed).
    GitHub may need a moment after the checks to see the PR as mergeable (HTTP 405)."""
    for attempt in range(8):
        try:
            api.call("PUT", f"/repos/{REPO}/pulls/{number}/merge", {"merge_method": "merge", "sha": sha})
            print(f"Merged PR #{number}.", flush=True)
            return
        except Failure as error:
            if "HTTP 405" not in str(error) or attempt == 7:
                raise
            time.sleep(pause)


def close_stale_prs(api: Api, job: Job, changed: list[Job], push_enabled: bool) -> None:
    """A PR still open for a branch of the job when main already has its data (none of `changed`
    is for that branch) is out of date. A site copy's PR is known by its branch and its title."""
    current = {part.branch for part in changed}
    if job.folders:
        title = TITLE_OF_A_FOLDER.format(job.folders)
        found = [pr for pr in api.open_prs(f"{job.branch}-") if pr["title"].startswith(title)]
    else:
        found = [api.open_pr(job.branch)]
    for pr in found:
        if not pr or pr["head"]["ref"] in current:
            continue
        number, branch = pr["number"], pr["head"]["ref"]
        if not push_enabled:
            print(f"Dry run: would close PR #{number}, main already has this data.", flush=True)
            continue
        api.call(
            "POST", f"/repos/{REPO}/issues/{number}/comments",
            {"body": f"The `{job.cronjob}` CronJob found no change against `{BASE}`: closing."},
        )
        api.call("PATCH", f"/repos/{REPO}/pulls/{number}", {"state": "closed"})
        api.call("DELETE", f"/repos/{REPO}/git/refs/heads/{branch}", ok=(204, 422))
        print(f"Closed PR #{number}: main already has this data.", flush=True)


def daily_runs(api: Api, since: datetime) -> list[dict]:
    """The app's Schedule data runs a repository_dispatch made on main since `since`, newest first."""
    query = urllib.parse.urlencode({
        "event": "repository_dispatch", "branch": BASE, "per_page": 10,
        "created": f">={since:%Y-%m-%dT%H:%M:%SZ}",
    })
    _, data = api.call("GET", f"/repos/{REPO}/actions/workflows/{DAILY_WORKFLOW}/runs?{query}")
    return data["workflow_runs"]


def unanswered(error: Failure) -> bool:
    """GitHub didn't answer, or failed on its side (5xx): asking again later may work."""
    return error.status is not None and (error.status == 0 or error.status >= 500)


def listed_runs(api: Api, since: datetime) -> list[dict]:
    """daily_runs(), with a listing GitHub didn't answer counted as no run yet: the dispatch may
    well have made one. A 4xx still fails."""
    try:
        return daily_runs(api, since)
    except Failure as error:
        if not unanswered(error):
            raise
        print(f"{error}; counted as no run yet.", flush=True)
        return []


def start_daily_run(
    api: Api, wait: float, poll: float = POLL_SECONDS, pause: float = 300, sends: int = 12
) -> dict:
    """Starts the app's daily data run and returns it, once GitHub lists it. A dispatch that got
    no answer (network error, 5xx) is sent again every `pause` seconds, up to `sends` times (an
    hour), unless its run shows up after all: an outage of GitHub's that needs nobody doesn't
    fail the Job. Failure if GitHub refuses it (4xx), never answers, or lists no run within
    `wait` seconds of taking it."""
    # A minute back: the run's `created_at` comes from GitHub's clock, not this one.
    since = datetime.now(UTC) - timedelta(minutes=1)
    for attempt in range(1, sends + 1):
        try:
            api.call("POST", f"/repos/{REPO}/dispatches", {"event_type": DAILY_EVENT}, ok=(204,))
            print(f"Sent repository_dispatch {DAILY_EVENT} to {REPO}.", flush=True)
            break
        except Failure as error:
            if attempt == sends or not unanswered(error):
                raise
            print(f"{error}; asking again in {pause / 60:.0f} minutes.", flush=True)
            time.sleep(pause)
            if listed_runs(api, since):
                print("GitHub took the dispatch after all.", flush=True)
                break
    deadline = time.monotonic() + wait
    while True:
        runs = listed_runs(api, since)
        if runs:
            run = runs[0]
            print(f"{DAILY_WORKFLOW} run {run['id']} started ({run['status']}): {run['html_url']}", flush=True)
            return run
        if time.monotonic() > deadline:
            raise Failure(
                f"GitHub took the dispatch, but listed no {DAILY_WORKFLOW} run for it in {wait / 60:.0f} minutes"
                f" (does the workflow on {BASE} still listen to repository_dispatch {DAILY_EVENT}?)"
            )
        time.sleep(poll)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "job", choices=[*JOBS, "daily"],
        help="copies (daily), register (weekly), known (monthly) or daily (start the app's daily data run)",
    )
    parser.add_argument("--push", action="store_true", help="push, open and merge the PR (without it: dry run)")
    parser.add_argument("--attempts", type=int, default=1, help="runs of the command before giving up")
    parser.add_argument("--retry-wait", type=int, default=600, help="seconds between runs of the command")
    parser.add_argument(
        "--wait-minutes", type=float, default=25, help="how long to wait for the checks (daily: for the run to show up)"
    )
    parser.add_argument("--workdir", type=Path, default=Path("/work"), help="an empty directory")
    parser.add_argument("--source", default=f"https://github.com/{REPO}.git", help="the repository to clone and push to")
    # For a test against a fake API.
    parser.add_argument("--api", default="https://api.github.com", help=argparse.SUPPRESS)
    parser.add_argument("--poll-seconds", type=float, default=POLL_SECONDS, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.push and not secret():
        raise Failure("--push needs GITHUB_TOKEN")
    api = Api(args.api, secret())
    if args.job == "daily":
        if not args.push:
            print(f"Dry run: would send repository_dispatch {DAILY_EVENT} to {REPO}.", flush=True)
            return 0
        start_daily_run(api, args.wait_minutes * 60, args.poll_seconds, pause=10 * args.poll_seconds)
        return 0
    job = JOBS[args.job]

    repo = clone(args.source, args.workdir)
    base_sha = output(git("rev-parse", "HEAD"), cwd=repo).strip()
    code = snapshot(repo, job, args.attempts, args.retry_wait)
    changed = changes(repo, job)
    if changed:
        print(f"Changed in {job.path}:", *changed, sep="\n  ", flush=True)
    else:
        print(f"No change in {job.path}.", flush=True)
    parts = split(job, changed)
    failures = [f"{job.module} {job.option} exited {code}"] if code else []
    if job.folders:  # no PR takes these
        failures += [
            f"a change outside {job.path}/{job.folders}*: {line}" for line in changed if not folder_of(job, line)
        ]
    # With a failed run, an open PR may hold what this run couldn't take.
    if code == 0 and (job.folders or not parts):
        try:
            close_stale_prs(api, job, parts, args.push)
        except Failure as error:  # the new PRs are still opened
            print(f"Closing stale PRs: {error}", flush=True)
            failures.append(f"closing stale PRs: {error}")

    opened: dict[int, str] = {}
    paths: dict[int, str] = {}
    for part in parts:
        sha, files = commit(repo, part, base_sha, code)
        body = pr_body(part, base_sha, files, code)
        if not args.push:
            print(f"Dry run: would push {sha[:7]} to {part.branch} and open or update a PR:\n\n{body}", flush=True)
            continue
        try:
            push(repo, part.branch)
            number = ensure_pr(api, part, body)
        except Failure as error:  # the other sites' PRs are still opened
            print(f"{part.path}: {error}", flush=True)
            failures.append(f"{part.path}: {error}")
            continue
        opened[number], paths[number] = sha, part.path
    failed = merge_as_they_pass(api, opened, args.wait_minutes * 60, args.poll_seconds)
    failures += [f"PR #{number} ({paths[number]}): {error}" for number, error in failed.items()]
    if failures:
        raise Failure("; ".join(failures))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Failure, subprocess.CalledProcessError, OSError) as error:
        print(f"Failed: {redact(str(error))}", file=sys.stderr, flush=True)
        sys.exit(1)
