#!/usr/bin/env bash
# One-time move of Immich's database from PostgreSQL 17 to 19, run as an init container of
# immich-postgres in Immich's own "-upgrade" image.
#
# The old volume (PVC immich-postgres, mounted read-only at /old) is only copied, never changed,
# so going back is one revert. Immich's major-upgrade.sh then works on that copy: it drops
# VectorChord (Immich creates it again, with its two indexes, at its next start), runs pg_upgrade
# from $PGDATAOLD into $PGDATA and renames the copy to <copy>.bak.
#
# Safe to run again: with a finished 19 cluster it does nothing, and a run that stopped half-way
# starts over from the old volume.
set -euo pipefail

old=/old/pgdata
copy=${PGDATAOLD:?}
new=${PGDATA:?}

if [[ -s $new/PG_VERSION ]]; then
  echo "PostgreSQL $(cat "$new/PG_VERSION") is already in $new"
elif [[ ! -s $copy/PG_VERSION ]]; then
  state=$(LC_ALL=C /usr/lib/postgresql/17/bin/pg_controldata "$old" | sed -n 's/^Database cluster state: *//p')
  if [[ $state != "shut down" ]]; then
    echo "The old database is '$state', not 'shut down': start the old version once so it can close it cleanly" >&2
    exit 1
  fi
  # The volume is on the system disk that every app shares: two more copies must fit, with 5 GB to spare.
  need=$(($(du -sm "$old" | cut -f1) * 2 + 5120))
  free=$(df -m --output=avail "$(dirname "$copy")" | tail -1)
  if ((free < need)); then
    echo "Only $free MB free, $need MB needed" >&2
    exit 1
  fi
  echo "Copying $old ($(du -sh "$old" | cut -f1)) to $copy"
  rm -rf "$copy.tmp"
  cp -a "$old" "$copy.tmp"
  sync -f "$copy.tmp"
  mv -T "$copy.tmp" "$copy"
fi

exec /usr/local/bin/major-upgrade.sh
