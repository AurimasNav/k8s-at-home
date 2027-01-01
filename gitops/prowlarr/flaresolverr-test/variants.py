# ruff: noqa: S101, S108, S602, S603, S607 - a throwaway test with fixed commands in its own container
"""Which change gets FlareSolverr past the Cloudflare check of Kinozal and RuTracker again?

Temporary (see flaresolverr-test.yaml). Opens one public page of each site, without a login, once per
variant; variants that pass both are repeated. Prints results and timings, never cookies or pages.
"""
import hashlib
import json
import logging
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.request

SITES = {"kinozal": "https://kinozal.me/browse.php?c=0&g=0&v=0&d=0&w=0&t=0&f=0", "rutracker": "https://rutracker.org/forum/tracker.php?nm="}
TURNSTILE = ("https://raw.githubusercontent.com/amauricioa/FlareSolverr/8f499e69dd219e3547c2000afd2957dd0f5e7330/src/turnstile.py",
             "83b34bd61c39b4cf11fbec59757ff5c209a14d0ada4abff1808a601f2690a596")
# click: FlareSolverr/FlareSolverr#1841. window: FlareSolverr/FlareSolverr#1844.
# mesa: the software renderer from FlareSolverr/FlareSolverr#1835 (issuecomment-8265322696).
VARIANTS = ["stock", "click", "window", "click+window", "mesa", "mesa+window", "mesa+click+window"]
WORK = pathlib.Path("/tmp/work")
MESA = WORK / "mesa"
FLAGS = ["--use-gl=angle", "--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist"]
WEBGL = """const r = {}; for (const k of ['webgl', 'webgl2']) { const g = document.createElement('canvas').getContext(k);
const e = g && g.getExtension('WEBGL_debug_renderer_info'); r[k] = g ? (e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'yes') : 'none'; } return r;"""


def replace(path, old, new):
    text = path.read_text().replace("\r\n", "\n")
    assert text.count(old) == 1, f"{path.name}: {text.count(old)} x {old[:60]!r}"
    path.write_text(text.replace(old, new))


def build(variant):
    app = WORK / variant.replace("+", "_")
    shutil.rmtree(app, ignore_errors=True)
    shutil.copytree("/app", app, ignore=shutil.ignore_patterns("chromedriver", ".config", "__pycache__"))
    shutil.copy("/package.json", WORK / "package.json")  # FlareSolverr reads ../package.json
    shutil.copy("/package.json", app / "package.json")
    parts = variant.split("+")
    if "window" in parts:
        replace(app / "utils.py", "            start_xvfb_display()\n    # For", "            start_xvfb_display()\n            options.add_argument('--ozone-platform=x11')\n    # For")
        replace(app / "utils.py", "headless=get_config_headless())", "headless=False)")
    if "click" in parts:
        body = urllib.request.urlopen(TURNSTILE[0], timeout=30).read()
        assert hashlib.sha256(body).hexdigest() == TURNSTILE[1], "turnstile.py changed"
        (app / "turnstile.py").write_bytes(body)
        replace(app / "flaresolverr_service.py", "def click_verify(driver: WebDriver, num_tabs: int = 1):\n",
                "def click_verify(driver: WebDriver, num_tabs: int = 1):\n    from turnstile import click_checkbox\n    if click_checkbox(driver):\n        return\n")
    if "mesa" in parts:
        replace(app / "utils.py", "    options.add_argument('--no-sandbox')\n    options.add_argument('--window-size=1920,1080')\n    options.add_argument('--disable-search",
                f"    for flag in {FLAGS!r}:\n        options.add_argument(flag)\n    options.add_argument('--no-sandbox')\n    options.add_argument('--window-size=1920,1080')\n    options.add_argument('--disable-search")
    return app


def get_mesa():
    """Mesa 25 from Debian bookworm-backports, unpacked without root."""
    apt = WORK / "apt"
    for d in ("lists/partial", "cache/archives/partial", "etc"):
        (apt / d).mkdir(parents=True, exist_ok=True)
    (apt / "etc/sources.list").write_text("".join(f"deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian {s} main\n" for s in ("bookworm", "bookworm-backports")))
    opts = ["-o", f"Dir::State::lists={apt}/lists", "-o", f"Dir::Cache={apt}/cache", "-o", f"Dir::Etc::sourcelist={apt}/etc/sources.list", "-o", "Dir::Etc::sourceparts=-", "-o", "Debug::NoLocking=1", "-o", "APT::Sandbox::User=root"]
    subprocess.run(["apt-get", *opts, "update", "-qq"], check=True)
    subprocess.run(["apt-get", *opts, "install", "-y", "-qq", "--download-only", "--no-install-recommends", "-t", "bookworm-backports",
                    "mesa-vulkan-drivers", "libvulkan1", "libgl1", "libegl1", "libgles2", "libxext6", "libx11-xcb1"], check=True, stdout=subprocess.DEVNULL)
    debs = sorted((apt / "cache/archives").glob("*.deb"))
    for deb in debs:
        subprocess.run(["dpkg-deb", "-x", str(deb), str(MESA)], check=True)
    icd = next(MESA.glob("usr/share/vulkan/icd.d/lvp_icd*.json"))
    conf = json.loads(icd.read_text())
    conf["ICD"]["library_path"] = str(next(MESA.glob("usr/lib/*/libvulkan_lvp.so")))
    icd.write_text(json.dumps(conf))
    print("mesa:", len(debs), "packages,", [d.name for d in debs if "mesa-vulkan" in d.name], flush=True)
    return {"VK_DRIVER_FILES": str(icd), "VK_ICD_FILENAMES": str(icd), "LD_LIBRARY_PATH": str(next(MESA.glob("usr/lib/*/libvulkan_lvp.so")).parent)}


def one(app, site):
    """Runs in its own process: one request through the patched FlareSolverr code."""
    sys.path.insert(0, app)
    logging.basicConfig(level=logging.DEBUG, stream=open("/tmp/work/last.log", "w"))
    import flaresolverr_service as service
    import utils
    from dtos import V1RequestBase
    seen = {}
    evil = service._evil_logic

    def spy(req, driver, method):
        try:
            return evil(req, driver, method)
        finally:
            try:
                seen.update(title=driver.title[:60], gl=driver.execute_script(WEBGL))
            except Exception as e:
                seen.update(gl=repr(e)[:80])

    service._evil_logic = spy
    utils.get_user_agent()
    start = time.time()
    res = service.controller_v1_endpoint(V1RequestBase({"cmd": "request.get", "url": SITES[site], "maxTimeout": 150000}))
    log = pathlib.Path("/tmp/work/last.log").read_text()
    cookies = [c["name"] for c in (res.solution.cookies if getattr(res, "solution", None) else [])]
    print(json.dumps({"ok": res.status == "ok", "seconds": round(time.time() - start), "message": str(res.message)[:110], "clearance": "cf_clearance" in cookies,
                      "challenge": "Challenge detected" in log, "clicks": log.count("Turnstile checkbox clicked") + log.count("checkbox clicked after"), **seen}), flush=True)


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    print("start", time.strftime("%F %T"), flush=True)
    passed, mesa_env = [], None

    def run(variant, app, label):
        good = 0
        for site in SITES:
            env = {**os.environ, **(mesa_env if "mesa" in variant else {})}
            try:
                p = subprocess.run([sys.executable, __file__, str(app), site], env=env, capture_output=True, text=True, timeout=260)
                lines = [x for x in p.stdout.splitlines() if x.startswith("{")]
                out = json.loads(lines[-1]) if lines else {"ok": False, "message": (p.stderr.strip().splitlines() or ["no output"])[-1][:200]}
            except subprocess.TimeoutExpired:
                out = {"ok": False, "message": "the whole run took over 260 s"}
            subprocess.run("for p in /proc/[0-9]*; do case $(cat $p/comm 2>/dev/null) in chrom*|Xvfb) kill -9 ${p#/proc/};; esac; done", shell=True, stderr=subprocess.DEVNULL)
            good += bool(out.get("ok"))
            print("RESULT", label, site, json.dumps(out), flush=True)
            time.sleep(20)
        return good == len(SITES)

    for variant in VARIANTS:
        try:
            if "mesa" in variant and mesa_env is None:
                mesa_env = get_mesa()
            app = build(variant)
        except Exception as e:
            print("SKIP", variant, repr(e)[:300], flush=True)
            continue
        if run(variant, app, variant):
            passed.append((variant, app))
            if len(passed) == 2:
                break
    for n in (2, 3):
        for variant, app in passed:
            run(variant, app, f"{variant} #{n}")
    print("DONE, passed both sites:", [v for v, _ in passed], time.strftime("%F %T"), flush=True)


if __name__ == "__main__":
    one(sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 else main()
