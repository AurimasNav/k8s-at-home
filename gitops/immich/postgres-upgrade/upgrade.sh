#!/usr/bin/env bash
# One-time move of Immich's database from PostgreSQL 17 to 19, run as an init container of
# immich-postgres in Immich's own "-upgrade" image.
#
# The old volume (PVC immich-postgres, mounted read-only at /old) is only copied, never changed,
# so going back is one revert. Immich's major-upgrade.sh then works on that copy: it drops
# VectorChord (Immich creates it again, with its two indexes, at its next start), runs pg_upgrade
# from $PGDATAOLD into $PGDATA and renames the copy to <copy>.bak.
#
# Safe to run again: with a finished 19 cluster it does nothing, a run that stopped half-way starts
# over from the old volume, and it refuses if 17 has been used since the copy (after a revert).
set -euo pipefail

old=/old/pgdata
copy=${PGDATAOLD:?}
new=${PGDATA:?}

control() { LC_ALL=C /usr/lib/postgresql/17/bin/pg_controldata "$old" | sed -n "s/^$1: *//p"; }

if [[ -s $new/PG_VERSION ]]; then
  # 17 writes a new checkpoint every time it stops, so this differs once it has run again after a revert.
  if [[ $(control 'Latest checkpoint location') != "$(cat "$copy.source")" ]]; then
    echo "PostgreSQL 17 was used again after this copy was made, so $new misses what was written since." \
      "To upgrade again, delete the claim immich-postgres-19 first" >&2
    exit 1
  fi
  echo "PostgreSQL $(cat "$new/PG_VERSION") is already in $new"
else
  state=$(control 'Database cluster state')
  if [[ $state != "shut down" ]]; then
    echo "The old database is '$state', not 'shut down': start the old version once so it can close it cleanly" >&2
    exit 1
  fi
  # A copy without a finished 19 is from an attempt that stopped half-way; 17 may have run since.
  rm -rf "$copy" "$copy.tmp"
  # The volume is on the system disk that every app shares: two more copies must fit, with 5 GB to spare.
  need=$(($(du -sm "$old" | cut -f1) * 2 + 5120))
  free=$(df -m --output=avail "$(dirname "$copy")" | tail -1)
  if ((free < need)); then
    echo "Only $free MB free, $need MB needed" >&2
    exit 1
  fi
  echo "Copying $old ($(du -sh "$old" | cut -f1)) to $copy"
  cp -a "$old" "$copy.tmp"
  control 'Latest checkpoint location' >"$copy.source"
  sync -f "$copy.tmp"
  mv -T "$copy.tmp" "$copy"
fi

exec /usr/local/bin/major-upgrade.sh
