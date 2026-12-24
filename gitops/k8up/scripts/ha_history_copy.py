"""Stream a consistent copy of Home Assistant's live history database to stdout (k8up backupCommand)."""
import shutil
import sqlite3
import sys

COPY = "/copy/home-assistant_v2.db"

with open(COPY, "wb"):
    pass  # start empty if an earlier attempt left a file
src = sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro", uri=True, timeout=60)
dst = sqlite3.connect(COPY)
src.backup(dst)
src.close()
result = dst.execute("pragma quick_check(5)").fetchall()
dst.execute("pragma journal_mode=delete")
dst.close()
if result != [("ok",)]:
    sys.exit(f"copy is damaged, not saved: {result}")
with open(COPY, "rb") as f:
    shutil.copyfileobj(f, sys.stdout.buffer, 1 << 20)
sys.stdout.buffer.flush()
