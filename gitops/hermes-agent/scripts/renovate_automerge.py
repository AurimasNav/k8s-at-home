#!/usr/bin/env python3
"""Daily Renovate auto-merge for the k8s-at-home GitOps repo.

Merges open Renovate PRs one at a time, waits for ArgoCD to roll each one out,
and prints a plain-text report. A Hermes cron job turns the report into a
Telegram summary.

A PR is merged only when:
- it was opened by Renovate, is not a draft, and has no merge conflict
- the PR checks (Lint, Render, Security) all passed on its head commit
- it is not a major update (those need a human)
- it changes more than comments (Renovate only bumps the URL comment of vendored
  HA integrations; the code must be updated by hand first)

A PR that would roll the Hermes pod is not merged inside the loop (the restart
would cut this job off mid-run). After the other merges, every such PR is handed
to /opt/data/coordination/merge_batch_when_idle.py in a detached process: it
merges them as one change to main (one restart) once no other Hermes task, chat
or cron turn (this job's own summary included), is running and the coordination
board has no HOLD line, and schedules a post-merge check (+12 min). Before a
Hermes image bump it backs up state.db and config.yaml. Majors are still held.

After each merge, every ArgoCD app whose path the PR touches must be synced to
the new commit and be no worse than it was right before the merge: what was
already broken then (an app that was Degraded, a failed Job, a pod that wasn't
Ready) is named in the report but not blamed on the update. Only something newly
broken is a failed rollout. It stops the run; nothing is reverted automatically.

An open batch/hermes-* PR is what an interrupted merge_batch_when_idle.py run
leaves behind; the report names it, also on days without Renovate PRs.

Conflicting PRs and PRs without checks get Renovate's rebase box ticked.

Each merge triggers a Renovate run, which can close or update PRs that are
still waiting in this run (a failed registry lookup makes Renovate close an
update as "autoclosed"; it reopens it once a lookup works). Such a PR is
skipped, not reported as an error, and the run goes on with the next one.
A PR closed by hand during the run is skipped too, with a reason that says
Renovate won't reopen it; one merged by someone else is reported as such.

Usage:
  renovate_automerge.py                       merge eligible PRs (cron)
  renovate_automerge.py --dry-run             only evaluate open PRs
  renovate_automerge.py --dry-run --pr 817    evaluate given PRs (open or merged);
                                              for merged ones, also check their rollout
Secrets come from the environment only: GH_TOKEN or HERMES_GITHUB_TOKEN, HA_URL, HA_TOKEN.
"""
import argparse
import calendar
import datetime
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zoneinfo

REPO = "AurimasNav/k8s-at-home"
API = "https://api.github.com"
RENOVATE_LOGINS = {"renovate[bot]"}
REQUIRED_CHECKS = ("Lint", "Render", "Security")
BAD_CONCLUSIONS = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}
HERMES_NS, HERMES_DEPLOY, HERMES_APP_PATH = "hermes-agent", "hermes-agent", "gitops/hermes-agent/"
ROLLOUT_TIMEOUT = 15 * 60
BASELINE_TRIES = 9            # x POLL: how long a workload may take to come back before the merge
DEGRADED_GRACE = 5 * 60       # s an app may be Degraded during its rollout before that counts as failed
RUN_BUDGET = 30 * 60
POLL = 15
REBASE_UNCHECKED = "- [ ] <!-- rebase-check -->"
KUBECTL = shutil.which("kubectl") or "/usr/local/sbin/kubectl"
COORD = "/opt/data/coordination"
BATCH_PREFIX = "batch/hermes-"  # branches of merge_batch_when_idle.py
QUEUE_THREAD = "501"          # home-server topic: heads-up, give-up notice and the check report
QUEUE_DELAY = 90              # s; lets this job's own summary turn start before the first idle check
QUEUE_MAX_WAIT = 180          # min the batch waits for every Hermes task to be idle
HERMES_IMAGE = "nousresearch/hermes-agent"
STATE_DB, CONFIG = "/opt/data/state.db", "/opt/data/config.yaml"
BACKUPS, BACKUPS_KEEP = "/opt/data/backups", 4
START = time.monotonic()


# ---------- GitHub ----------

def gh(method, path, body=None):
    token = os.environ.get("GH_TOKEN") or os.environ.get("HERMES_GITHUB_TOKEN")
    if not token:
        raise RuntimeError("no GitHub token in env (GH_TOKEN / HERMES_GITHUB_TOKEN)")
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hermes-renovate-automerge"})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def gh_pages(path):
    out, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        chunk = gh("GET", f"{path}{sep}per_page=100&page={page}")
        items = chunk.get("check_runs", chunk) if isinstance(chunk, dict) else chunk
        out.extend(items)
        if len(items) < 100:
            return out
        page += 1


def pr_details(num):
    """PR JSON with `mergeable` resolved (GitHub computes it lazily)."""
    pr = gh("GET", f"/repos/{REPO}/pulls/{num}")
    for _ in range(6):
        if pr.get("state") == "closed" or pr.get("mergeable") is not None:
            break
        time.sleep(3)
        pr = gh("GET", f"/repos/{REPO}/pulls/{num}")
    return pr


CLOSED_BY_RENOVATE = ("Renovate closed it during this run (usually a failed registry lookup); "
                      "it reopens it on a later run, nothing to do")


def closed_reason(pr):
    """Renovate's autoclose renames the PR to '<title> - autoclosed' when it closes it."""
    if (pr.get("title") or "").endswith(" - autoclosed"):
        return CLOSED_BY_RENOVATE
    return "closed during this run, not by Renovate's autoclose; Renovate does not reopen it"


def moved_under_us(num, head_sha):
    """Why the PR can no longer be merged as read (closed or new head), or None."""
    cur = gh("GET", f"/repos/{REPO}/pulls/{num}")
    if cur.get("merged"):
        return "merged by someone else during this run"
    if cur.get("state") == "closed":
        return closed_reason(cur)
    if cur["head"]["sha"] != head_sha:
        return "Renovate pushed a new commit during this run; the next run checks it"
    return None


def check_state(sha):
    """('pass'|'pending'|'fail'|'none', detail) for the PR checks on a commit."""
    runs = gh_pages(f"/repos/{REPO}/commits/{sha}/check-runs")
    latest = {}
    for r in runs:
        if r["name"] not in latest or r["id"] > latest[r["name"]]["id"]:
            latest[r["name"]] = r
    if not latest:
        return "none", "no checks ran"
    bad = [n for n, r in latest.items() if r.get("conclusion") in BAD_CONCLUSIONS]
    if bad:
        return "fail", "failed: " + ", ".join(sorted(bad))
    pending = [n for n, r in latest.items() if r["status"] != "completed"]
    if pending:
        return "pending", "still running: " + ", ".join(sorted(pending))
    missing = [c for c in REQUIRED_CHECKS if not any(n.startswith(c) for n in latest)]
    if missing:
        return "none", "missing checks: " + ", ".join(missing)
    return "pass", f"{len(latest)} checks passed"


def update_type(pr):
    m = re.search(r"\|\s*(major|minor|patch|digest|pin|pinDigest|lockFileMaintenance)\s*\|", pr.get("body") or "")
    return m.group(1) if m else "unknown"


def change_summary(pr):
    m = re.search(r"`([^`]+)`\s*(?:->|→)\s*`([^`]+)`", pr.get("body") or "")
    return f"{m.group(1)} → {m.group(2)}" if m else ""


def changed_lines(patch):
    return [ln[1:] for ln in (patch or "").splitlines()
            if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]


def comment_only(files):
    lines = [ln.strip() for f in files for ln in changed_lines(f.get("patch"))]
    return bool(lines) and all(ln == "" or ln.startswith("#") for ln in lines)


# ---------- Kubernetes / ArgoCD ----------

def kubectl_json(*args):
    out = subprocess.run([KUBECTL, *args, "-o", "json"], capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
    if out.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def argo_apps():
    return {a["metadata"]["name"]: a for a in kubectl_json("-n", "argocd", "get", "applications")["items"]}


def image_repo(image):
    image = image.split("@", 1)[0]
    head, _, tail = image.rpartition(":")
    return head if head and "/" not in tail else image


def hermes_images():
    d = kubectl_json("-n", HERMES_NS, "get", "deploy", HERMES_DEPLOY)["spec"]["template"]["spec"]
    return {image_repo(c["image"]) for c in d.get("containers", []) + d.get("initContainers", [])}


def restarts_hermes(files):
    """True if merging these files would roll the Hermes pod."""
    mine = [f for f in files if f["filename"].startswith(HERMES_APP_PATH)]
    if not mine:
        return False
    try:
        used = hermes_images()
    except Exception:  # noqa: BLE001 - unknown means assume the worst
        return True
    for f in mine:
        if f["filename"] != HERMES_APP_PATH + "kustomization.yaml":
            return True
        name = None
        for ln in (f.get("patch") or "").splitlines():
            m = re.match(r"^[ +-]\s*- name:\s*(\S+)", ln)
            if m:
                name = m.group(1)
            if ln[:1] in "+-" and not ln.startswith(("+++", "---")):
                if not re.match(r"^[+-]\s*newTag:", ln) or name is None or name in used:
                    return True
    return False


def new_tags(files):
    """{image name: new tag} for the newTag lines a PR changes in any kustomization.yaml."""
    out = {}
    for f in files:
        if not f["filename"].endswith("kustomization.yaml"):
            continue
        name = None
        for ln in (f.get("patch") or "").splitlines():
            m = re.match(r"^[ +-]\s*- name:\s*(\S+)", ln)
            if m:
                name = m.group(1)
            m = re.match(r"^\+\s*newTag:\s*(\S+)", ln)
            if m and name:
                out[name] = m.group(1).strip("\"'")
    return out


def apps_for(files, apps):
    hit = {}
    for f in files:
        for name, a in apps.items():
            p = (a["spec"].get("source") or {}).get("path", "").rstrip("/")
            if p and (f["filename"] == p or f["filename"].startswith(p + "/")):
                hit[name] = a
    return hit


def workload_images(ns):
    try:
        items = kubectl_json("-n", ns, "get", "deploy,sts,ds")["items"]
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for w in items:
        spec = w["spec"]["template"]["spec"]
        for c in spec.get("containers", []):
            out[f"{w['kind']}/{w['metadata']['name']}/{c['name']}"] = c["image"].split("@", 1)[0]
    return out


def owner_of(obj):
    """'Kind/name' of the controller that made this object, or None."""
    for o in obj["metadata"].get("ownerReferences") or []:
        if o.get("controller"):
            return f"{o['kind']}/{o['name']}"
    return None


def job_failed(job):
    return any(c.get("type") == "Failed" and c.get("status") == "True" for c in job.get("status", {}).get("conditions") or [])


def problems(ns):
    """What is broken in a namespace now: {key: {"text", "owner", "created", "owner_broken"}}.

    owner is the workload behind it (Deployment/x, CronJob/x, ...). owner_broken: the workload itself
    is in trouble (not fully up, or its newest finished Job failed), not just one leftover pod or Job
    of it. That tells a new pod of a workload that was broken before from one that broke now."""
    items = kubectl_json("-n", ns, "get", "deploy,sts,ds,rs,jobs,pods")["items"]
    parent = {f"{o['kind']}/{o['metadata']['name']}": owner_of(o) for o in items if o["kind"] in ("ReplicaSet", "Job")}
    newest = {}  # workload -> creation time of its newest finished Job
    for o in items:
        if o["kind"] == "Job" and (job_failed(o) or (o.get("status") or {}).get("completionTime")):
            owner = owner_of(o) or f"Job/{o['metadata']['name']}"
            newest[owner] = max(newest.get(owner, ""), o["metadata"].get("creationTimestamp") or "")
    out = {}

    def add(key, text, owner, obj, owner_broken=False):
        out[key] = {"text": text, "owner": owner, "created": obj["metadata"].get("creationTimestamp") or "",
                    "owner_broken": owner_broken}

    for o in items:
        kind, name, uid = o["kind"], o["metadata"]["name"], o["metadata"].get("uid") or o["metadata"]["name"]
        st, me = o.get("status") or {}, f"{o['kind']}/{o['metadata']['name']}"
        if kind in ("Deployment", "StatefulSet", "DaemonSet"):
            if kind == "DaemonSet":
                want, updated, ready = (st.get(k) or 0 for k in ("desiredNumberScheduled", "updatedNumberScheduled", "numberAvailable"))
            else:
                want = o["spec"].get("replicas", 1)
                updated, ready = st.get("updatedReplicas") or 0, st.get("availableReplicas") or 0
            if (o["spec"].get("updateStrategy") or {}).get("type") == "OnDelete":
                updated = want  # new pods only when the old ones are deleted by hand
            if (st.get("observedGeneration") or 0) < (o["metadata"].get("generation") or 0) or updated < want or ready < want:
                add(me, f"{me} ({ready}/{want} ready, {updated} updated)", me, o, owner_broken=True)
        elif kind == "Job" and job_failed(o):
            owner = parent.get(me) or me
            add(f"Job/{uid}", f"{me} (Failed)", owner, o, owner_broken=(o["metadata"].get("creationTimestamp") or "") >= newest[owner])
        elif kind == "Pod" and st.get("phase") != "Succeeded":
            cs = st.get("containerStatuses") or []
            if st.get("phase") != "Running" or not cs or not all(c.get("ready") for c in cs):
                owner = owner_of(o)
                add(f"Pod/{uid}", f"{name} ({st.get('phase')})", parent.get(owner) or owner, o)
    return out


def app_state(app):
    """What to compare a rollout with, taken right before the merge."""
    ns = app["spec"]["destination"].get("namespace") or "default"
    h = app.get("status", {}).get("health", {})
    return {"health": h.get("status"), "cause": h.get("message") or "", "problems": problems(ns)}


def baseline(name):
    """app_state() of an app, or None when the cluster doesn't answer (then the merge time decides)."""
    state = None
    for i in range(BASELINE_TRIES):
        if i:
            time.sleep(POLL)
        try:
            state = app_state(kubectl_json("-n", "argocd", "get", "application", name))
        except Exception:  # noqa: BLE001
            if i >= 2:
                break
            continue
        # A workload that restarts at this very moment isn't "already broken": give it 2 min to come back
        if state["health"] != "Progressing" and not any(k == p["owner"] for k, p in state["problems"].items()):
            break
    return state


def other_cause(cause, base):
    """An app that was Degraded before is Degraded by something else now ("Caused by <group>/<Kind>:<ns>/<name>")."""
    was = (base or {}).get("cause")
    if not cause or not was or cause == was:
        return False
    m = re.search(r"(\w+):\S*/(\S+)$", cause)
    return not m or f"{m.group(1)}/{m.group(2)}" not in {p["owner"] for p in base["problems"].values()}


def split_problems(now, base, merged_at):
    """(new, old) descriptions of the problems in `now`.

    Old: the same object was broken before the merge, or it belongs to a workload that itself was
    broken then (a CronJob whose Job had failed, a Deployment that wasn't fully up). Without a
    baseline (a PR merged before this run looked at it) anything created before the merge is old."""
    new, old = [], []
    if base is None:
        for p in now.values():
            (old if p["created"] and p["created"] < merged_at else new).append(p["text"])
        return new, old
    before = base["problems"]
    broken = {p["owner"] for p in before.values() if p["owner_broken"]}
    for key, p in now.items():
        (old if key in before or p["owner"] in broken else new).append(p["text"])
    return new, old


def restarted_pods(ns, since_epoch):
    out = []
    for p in kubectl_json("-n", ns, "get", "pods")["items"]:
        for c in p["status"].get("containerStatuses") or []:
            fin = ((c.get("lastState") or {}).get("terminated") or {}).get("finishedAt")
            if fin and calendar.timegm(time.strptime(fin, "%Y-%m-%dT%H:%M:%SZ")) >= since_epoch:
                out.append(f"{p['metadata']['name']}/{c['name']} restarted ({c.get('restartCount')})")
    return out


def contains_commit(rev, sha):
    if rev == sha:
        return True
    try:
        return gh("GET", f"/repos/{REPO}/compare/{sha}...{rev}")["status"] in ("ahead", "identical")
    except Exception:  # noqa: BLE001
        return False


def wait_rollout(name, sha, deadline, base=None, merged_at=""):
    """Wait until app `name` runs commit `sha` (or later) and nothing got worse than in `base`
    (app_state() before the merge). Returns (ok, detail)."""
    ok_streak, last, degraded_since = 0, "", None
    was = (base or {}).get("health")
    while time.monotonic() < deadline:
        try:
            a = kubectl_json("-n", "argocd", "get", "application", name)
        except Exception as e:  # noqa: BLE001
            last = str(e)
            time.sleep(POLL)
            continue
        st = a.get("status", {})
        rev = st.get("sync", {}).get("revision", "")
        sync, health = st.get("sync", {}).get("status"), st.get("health", {}).get("status")
        op = st.get("operationState", {}) or {}
        phase = op.get("phase")
        last = f"rev {rev[:7]} {sync}/{health} op={phase}"
        if rev and contains_commit(rev, sha):
            if phase in ("Failed", "Error") and (op.get("syncResult") or {}).get("revision") == rev:
                return False, f"sync failed: {(op.get('message') or '')[:200]}"
            ns = a["spec"]["destination"].get("namespace") or "default"
            new, old = [], []
            if sync == "Synced" and phase == "Succeeded":
                try:
                    new, old = split_problems(problems(ns), base, merged_at)
                except Exception as e:  # noqa: BLE001
                    new = [str(e)]
            known = f"; already broken before the merge: {', '.join(old[:4])}" if old else ""
            # An app that was Degraded before may stay so, for the same reason: its workloads are checked one
            # by one above, other parts (an ExternalSecret, a Certificate) only show up as Argo's cause
            cause = st.get("health", {}).get("message") or ""
            healthy = health == "Healthy" or (health == "Degraded" and was == health and not other_cause(cause, base))
            settled = sync == "Synced" and phase == "Succeeded" and not new
            if health == "Degraded" and not healthy:
                degraded_since = degraded_since or time.monotonic()
                if time.monotonic() - degraded_since >= DEGRADED_GRACE:
                    return False, (f"app Degraded on {rev[:7]} ({cause or 'no cause given'}) for {DEGRADED_GRACE // 60} min, it was {was or 'not checked'} "
                                   f"before the merge" + (f" | not ready: {', '.join(new[:4])}" if new else "") + known)
            else:
                degraded_since = None
            ok_streak = ok_streak + 1 if settled and healthy else 0
            # still Progressing at the end, as it was before the merge: not better, but not worse either
            same = settled and health == was and time.monotonic() + POLL >= deadline
            if ok_streak >= 2 or same:
                state = "Synced/Healthy" if health == "Healthy" else f"Synced, still {health} as before the merge"
                return True, f"{state} on {rev[:7]}, " + (f"nothing new broken in {ns}" if old else f"pods ready in {ns}") + known
            if new:
                last += " | not ready: " + ", ".join(new[:4])
            last += known
        time.sleep(POLL)
    return False, f"timed out after {ROLLOUT_TIMEOUT // 60} min ({last})"


def ha_status():
    url, tok = os.environ.get("HA_URL"), os.environ.get("HA_TOKEN")
    if not url or not tok:
        return "HA check skipped (no HA_URL/HA_TOKEN)"
    try:
        req = urllib.request.Request(url.rstrip("/") + "/api/config", headers={"Authorization": f"Bearer {tok}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            c = json.loads(r.read())
        return f"HA {c.get('version')} {c.get('state')}"
    except Exception as e:  # noqa: BLE001
        return f"HA API error: {e}"


def recovered_jobs(items):
    """{(namespace, "Job/x")} of failed Jobs whose CronJob has had a successful run since they started.

    A CronJob keeps its last failed Jobs and their pods for days, and nobody has to act on those.
    Same rule as the KubeJobFailed alert (victoria-metrics-k8s-stack/failed-jobs.yaml)."""
    last_ok = {(o["metadata"]["namespace"], f"CronJob/{o['metadata']['name']}"): (o.get("status") or {}).get("lastSuccessfulTime") or ""
               for o in items if o["kind"] == "CronJob"}
    out = set()
    for o in items:
        if o["kind"] == "Job" and job_failed(o):
            ns, started = o["metadata"]["namespace"], (o.get("status") or {}).get("startTime")
            if started and last_ok.get((ns, owner_of(o)), "") > started:
                out.add((ns, f"Job/{o['metadata']['name']}"))
    return out


def cluster_health():
    lines = []
    try:
        bad = [f"{n} {a['status'].get('sync', {}).get('status')}/{a['status'].get('health', {}).get('status')}"
               for n, a in argo_apps().items()
               if (a["status"].get("sync", {}).get("status"), a["status"].get("health", {}).get("status")) != ("Synced", "Healthy")]
        lines.append("ArgoCD apps not Synced/Healthy: " + (", ".join(bad) if bad else "none"))
    except Exception as e:  # noqa: BLE001
        lines.append(f"ArgoCD apps: KLAIDA {e}")
    try:
        items = kubectl_json("get", "pods,jobs,cronjobs", "-A")["items"]
        old = recovered_jobs(items)
        bad = [f"{p['metadata']['namespace']}/{p['metadata']['name']} ({p['status'].get('phase')})"
               for p in items if p["kind"] == "Pod" and p["status"].get("phase") not in ("Running", "Succeeded")
               and (p["metadata"]["namespace"], owner_of(p)) not in old]
        lines.append("Pods not Running/Completed: " + (", ".join(bad[:10]) if bad else "none"))
    except Exception as e:  # noqa: BLE001
        lines.append(f"Pods: KLAIDA {e}")
    return lines


# ---------- Hermes-restarting PRs ----------

def backup_state(tag):
    """Online copy of state.db + config.yaml before a Hermes image bump. Returns (ok, detail)."""
    import sqlite3
    dst = os.path.join(BACKUPS, f"pre-{tag}-{time.strftime('%Y%m%d')}")
    try:
        os.makedirs(dst, exist_ok=True)
        src = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
        out = sqlite3.connect(os.path.join(dst, "state.db"))
        src.backup(out)
        out.close()
        src.close()
        shutil.copy2(CONFIG, os.path.join(dst, "config.yaml"))
        chk = sqlite3.connect(f"file:{os.path.join(dst, 'state.db')}?mode=ro", uri=True)
        qc = chk.execute("pragma quick_check").fetchone()[0]
        chk.close()
        if qc != "ok":
            return False, f"backup quick_check: {qc}"
        old = sorted((d for d in os.listdir(BACKUPS) if d.startswith("pre-")),
                     key=lambda d: os.path.getmtime(os.path.join(BACKUPS, d)))
        for d in old[:-BACKUPS_KEEP]:
            shutil.rmtree(os.path.join(BACKUPS, d), ignore_errors=True)
        size = os.path.getsize(os.path.join(dst, "state.db")) / 1e6
        return True, f"backup {dst} ({size:.0f} MB, quick_check ok)"
    except Exception as e:  # noqa: BLE001
        return False, f"backup failed: {e}"


def session_count():
    import sqlite3
    c = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
    try:
        return c.execute("select count(*) from sessions").fetchone()[0]
    finally:
        c.close()


def check_prompt(prs, tags, sessions):
    nums = ", ".join(f"#{p['number']}" for p, _ in prs)
    titles = "; ".join(f"#{p['number']} {p['title']}" for p, _ in prs)
    images = ", ".join(f"{n}:{t}" for n, t in sorted(tags.items())) or "(no image tag change)"
    try:
        pods = kubectl_json("-n", HERMES_NS, "get", "pods", "-l", "app=hermes-agent")["items"]
        old_pod = ", ".join(f"{p['metadata']['name']} (started {p['status'].get('startTime')} UTC)" for p in pods)
    except Exception as e:  # noqa: BLE001
        old_pod = f"unknown (kubectl: {str(e)[:80]})"
    hermes_bump = HERMES_IMAGE in tags
    return f"""Read-only post-merge check. The daily Renovate auto-merge queued these Hermes-restarting PRs in AurimasNav/k8s-at-home: {titles}. /opt/data/coordination/merge_batch_when_idle.py merged them once every Hermes task was idle (a single PR directly, several as one batch PR), so the Hermes pod should have restarted exactly ONCE. Reply in English, Vilnius time (convert API UTC values), max 12 short lines. Change nothing: no GitHub writes, no kubectl writes, no cron changes. kubectl and gh are in /usr/local/sbin (export PATH=$PATH:/usr/local/sbin). Pipes into python are blocked in cron: write output to a file under /opt/data/cache/scratch first, then read it.

Check:
1. Merge: {nums} MERGED (`gh pr view <n> -R {REPO} --json state,mergedAt,mergeCommit`), and the tail of /opt/data/coordination/merge-batch.log for them. Argo app hermes-agent Synced/Healthy/Succeeded on that commit or newer (`kubectl -n argocd get application hermes-agent -o jsonpath='{{.status.sync.revision}} {{.status.sync.status}} {{.status.health.status}} {{.status.operationState.phase}}'`). If its sync Failed, quote the message first. Also list any other Argo app not Synced/Succeeded.
2. One restart: the pod before was {old_pod or 'unknown'}. Since the merge, expect exactly one new ReplicaSet in namespace hermes-agent and exactly one `Received SIGTERM` line in /opt/data/logs/agent.log. New pod Running, restart count 0, every init container exited 0. Its images include: {images}.
3. Init logs (`kubectl -n hermes-agent logs <pod> -c <name>` for each init container): no error. `hermes-patches` reports each diff as `applied` or `already in this image`; a "does not apply" WARNING means Hermes runs without that fix (say so first). `cad-venv` ends `ready in Ns`. `cron-sync` has no Traceback. `kubectl version` and `gh --version` run in the pod{"; `/opt/hermes/.venv/bin/hermes --version` shows " + tags[HERMES_IMAGE] if hermes_bump else ""}.
4. Sessions: `python3 /opt/data/coordination/checks/sessions_count.py "<new pod start, YYYY-MM-DD HH:MM Vilnius>" {sessions}` says OK{" (if they dropped, say so first; the pre-merge copy is in /opt/data/backups/pre-" + tags[HERMES_IMAGE] + "-*)" if hermes_bump else ""}.
5. Gateway and cron: the newest `Connected to Telegram` line in /opt/data/logs/agent.log is after the pod start, the home_assistant MCP connected, nothing new in /opt/data/logs/errors.log beyond old noise, and /opt/data/cron/jobs.json (read it with a scratch script) still has every recurring job enabled with a future next run.

First line: ✅ or ⚠️ verdict. Then one line per step, and say what failed. Rollback: a PR reverting the merged commit, merged through /opt/data/coordination/merge_when_idle.py from an attended turn. Last two lines: **Next step:** ... and **Depends on:** ...
"""


def merge_tool_running():
    """True while a merge tool holds its lock; a killed one has released it."""
    try:
        with open(os.path.join(COORD, ".merge.lock")) as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def batch_leftovers(open_prs):
    """Report lines for open PRs of merge_batch_when_idle.py."""
    out = []
    for p in open_prs:
        if p["head"]["ref"].startswith(BATCH_PREFIX):
            opened = calendar.timegm(time.strptime(p["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
            age = int(time.time() - opened) // 60
            when = datetime.datetime.fromtimestamp(opened, zoneinfo.ZoneInfo("Europe/Vilnius")).strftime("%d %b %H:%M")
            out.append(f"#{p['number']} {p['title']} — opened {when} ({age} min ago): "
                       + ("a Hermes merge is running right now" if merge_tool_running() else
                          "OPEN BATCH PR, left by an interrupted Hermes merge; nothing of it is in main. The PRs it lists are "
                          "still open; the next batch run (merge_batch_when_idle.py) removes it"))
    return out


def queue_hermes(deferred, stopped):
    """Hand the Hermes-restarting PRs to merge_batch_when_idle.py (detached). Returns report lines."""
    nums = ", ".join(f"#{p['number']}" for p, _ in deferred)
    if stopped:
        return [f"{nums}: RESULT: NOT MERGED — run stopped after {stopped}"]
    script = os.path.join(COORD, "merge_batch_when_idle.py")
    if not os.path.exists(script):
        return [f"{nums}: RESULT: HELD FOR HUMAN — would restart the Hermes pod and {script} is missing"]
    lines, ready, tags = [], [], {}
    for pr, files in deferred:
        t = new_tags(files)
        if HERMES_IMAGE in t:
            ok, detail = backup_state(t[HERMES_IMAGE])
            lines.append(detail)
            if not ok:
                lines.append(f"#{pr['number']}: RESULT: HELD FOR HUMAN — Hermes image bump, but the state backup failed")
                continue
        tags.update(t)
        ready.append((pr, files))
    if not ready:
        return lines
    stamp = time.strftime("%Y%m%d-%H%M")
    prompt_rel = f"checks/auto-renovate-{stamp}.prompt"
    with open(os.path.join(COORD, prompt_rel), "w") as f:
        f.write(check_prompt(ready, tags, session_count()))
    args = []
    for i, (pr, _) in enumerate(ready):
        args += ["--pr", f"{pr['number']}:{QUEUE_THREAD}" + (f":{prompt_rel}" if i == 0 else "")]
    # No real session id to exclude: the batch also waits for this job's own summary turn.
    cmd = ["sh", "-c", f'sleep {QUEUE_DELAY}; exec "$0" "$@"', sys.executable, script,
           "--session", "renovate-automerge", "--max-wait", str(QUEUE_MAX_WAIT)] + args
    with open(os.path.join(COORD, f"merge-renovate-{stamp}.out"), "a") as out:
        subprocess.Popen(cmd, cwd=COORD, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,  # noqa: S603
                         start_new_session=True)
    nums = ", ".join(f"#{p['number']}" for p, _ in ready)
    lines.append(f"{nums}: RESULT: QUEUED — restarts Hermes; merged as one change once no other Hermes task "
                 f"(chat or cron, this summary included) is running and the board has no HOLD, max {QUEUE_MAX_WAIT} min; "
                 f"a post-merge check reports here ~12 min after the merge (log: {COORD}/merge-batch.log)")
    return lines


# ---------- main ----------

def evaluate(pr, files, apps):
    """Return (action, reason). action: merge | wait | rebase | hold."""
    if pr.get("draft"):
        return "hold", "draft"
    if not pr.get("merged"):
        if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
            return "rebase", "merge conflict"
    state, detail = check_state(pr["head"]["sha"])
    if state == "fail":
        return "hold", f"checks {detail}"
    if state == "pending":
        return "wait", f"checks {detail}"
    if state == "none":
        return "rebase", f"{detail} (branch predates CI)"
    if update_type(pr) == "major":
        return "hold", "major update, needs a human review"
    if comment_only(files):
        return "hold", "only a comment changed (vendored component: code must be updated by hand)"
    if restarts_hermes(files):
        return "defer", "restarts the Hermes pod"
    return "merge", detail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pr", type=int, action="append", help="evaluate these PRs (dry-run only)")
    args = ap.parse_args()
    if args.pr and not args.dry_run:
        sys.exit("--pr is only allowed with --dry-run")

    leftovers = []
    try:
        if args.pr:
            prs = [gh("GET", f"/repos/{REPO}/pulls/{n}") for n in args.pr]
        else:
            open_prs = gh_pages(f"/repos/{REPO}/pulls?state=open")
            prs = [p for p in open_prs if p["user"]["login"] in RENOVATE_LOGINS]
            leftovers = batch_leftovers(open_prs)
    except Exception as e:  # noqa: BLE001
        print(f"KLAIDA: GitHub API: {e}")
        return
    if not prs and not leftovers:
        print("NO_RENOVATE_PRS")
        return
    prs.sort(key=lambda p: p["number"])

    try:
        apps = argo_apps()
    except Exception as e:  # noqa: BLE001
        print(f"KLAIDA: cannot read ArgoCD applications, nothing merged: {e}")
        return

    print(f"# Renovate auto-merge {'(DRY RUN) ' if args.dry_run else ''}— {REPO}")
    print(f"Open Renovate PRs: {len(prs)}")
    if leftovers:
        print("\n## Open Hermes batch PRs")
        for ln in leftovers:
            print(f"- {ln}")
    stopped = None
    merged_any = False
    deferred = []
    for p in prs:
        num, title = p["number"], p["title"]
        print(f"\n## #{num} {title}")
        try:
            pr = pr_details(num)
            if pr.get("state") == "closed" and not pr.get("merged"):
                print(f"- RESULT: SKIPPED — {closed_reason(pr)}")
                continue
            files = gh_pages(f"/repos/{REPO}/pulls/{num}/files")
            hit = apps_for(files, apps)
            chg = change_summary(pr)
            print(f"- type: {update_type(pr)}{' | ' + chg if chg else ''}")
            print(f"- files: {', '.join(f['filename'] for f in files)}")
            print(f"- ArgoCD apps: {', '.join(hit) if hit else 'none (CI/repo-only or app not deployed)'}")
            if stopped:
                print(f"- RESULT: NOT MERGED — run stopped after {stopped}")
                continue
            if time.monotonic() - START > RUN_BUDGET:
                print("- RESULT: NOT MERGED — run time budget used up, left for tomorrow")
                continue
            action, reason = evaluate(pr, files, apps)
            before, base, t0 = {}, {}, time.time()
            if action == "defer" and not pr.get("merged"):
                if args.dry_run:
                    print("- RESULT: WOULD QUEUE — restarts Hermes; merged after this run once no other Hermes task is running")
                else:
                    deferred.append((pr, files))
                    print("- restarts Hermes: queued for after this run (see the last section)")
                continue
            if action != "merge":
                if action == "rebase" and not args.dry_run and REBASE_UNCHECKED in (pr.get("body") or ""):
                    gh("PATCH", f"/repos/{REPO}/pulls/{num}", {"body": pr["body"].replace(REBASE_UNCHECKED, "- [x] <!-- rebase-check -->", 1)})
                    reason += "; asked Renovate to rebase"
                label = {"wait": "WAITING", "rebase": "NOT MERGED", "hold": "HELD FOR HUMAN"}[action]
                print(f"- RESULT: {label} — {reason}")
                continue

            if pr.get("merged"):
                sha = pr["merge_commit_sha"]
                who = "dry run" if args.dry_run else "merged by someone else during this run"
                print(f"- already merged as {sha[:7]}; checking its rollout ({who})")
            elif args.dry_run:
                print(f"- RESULT: WOULD MERGE — {reason}")
                continue
            else:
                before = {n: workload_images(a["spec"]["destination"].get("namespace") or "default") for n, a in hit.items()}
                base = {n: baseline(n) for n in hit}
                t0 = time.time()
                try:
                    res = gh("PUT", f"/repos/{REPO}/pulls/{num}/merge", {"merge_method": "squash", "sha": pr["head"]["sha"]})
                except urllib.error.HTTPError as e:
                    # 405 not mergeable / 409 head moved / 422: did Renovate close or update it meanwhile?
                    why = moved_under_us(num, pr["head"]["sha"]) if e.code in (405, 409, 422) else None
                    if not why:
                        raise
                    print(f"- RESULT: SKIPPED — {why}")
                    continue
                sha = res.get("sha")
                if not res.get("merged") or not sha:
                    print(f"- RESULT: MERGE FAILED — {res.get('message')}")
                    stopped = f"merge failure of #{num}"
                    continue
                merged_any = True
                print(f"- merged as {sha[:7]} ({reason})")

            if not hit:
                print("- RESULT: MERGED — nothing for ArgoCD to roll out")
                continue
            deadline = time.monotonic() + ROLLOUT_TIMEOUT
            all_ok = True
            for name, a in hit.items():
                ns = a["spec"]["destination"].get("namespace") or "default"
                ok, detail = wait_rollout(name, sha, deadline, base.get(name),
                                          pr.get("merged_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)))
                print(f"- rollout {name}: {'OK' if ok else 'FAILED'} — {detail}")
                if not pr.get("merged"):
                    after = workload_images(ns)
                    for k, img in sorted(after.items()):
                        old = before.get(name, {}).get(k)
                        if old and old != img:
                            print(f"  - image {k}: {old.rsplit(':', 1)[-1]} → {img.rsplit(':', 1)[-1]}")
                    rs = restarted_pods(ns, t0)
                    if rs:
                        print("  - container restarts since merge: " + ", ".join(rs[:5]))
                if name == "home-assistant":
                    print(f"  - {ha_status()}")
                all_ok = all_ok and ok
            print(f"- RESULT: {'MERGED + ROLLED OUT' if all_ok else 'MERGED, ROLLOUT FAILED'}")
            if not all_ok:
                stopped = f"failed rollout of #{num}"
        except urllib.error.HTTPError as e:
            print(f"- RESULT: ERROR — GitHub {e.code}: {e.read()[:200]!r}")
            stopped = stopped or f"error on #{num}"
        except Exception as e:  # noqa: BLE001
            print(f"- RESULT: ERROR — {e}")
            stopped = stopped or f"error on #{num}"

    if deferred:
        print("\n## Hermes-restarting PRs (merged after this run)")
        for ln in queue_hermes(deferred, stopped):
            print(f"- {ln}")

    print("\n## Cluster after run")
    for ln in cluster_health():
        print(f"- {ln}")
    print(f"- merged anything: {'yes' if merged_any else 'no'}")
    print(f"- run time: {int(time.monotonic() - START)} s")


if __name__ == "__main__":
    main()
