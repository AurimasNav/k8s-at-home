# Rebuild after a dead SSD

For the day the server's system disk (the SSD) dies and the three media disks are fine. You install Ubuntu on a new SSD,
bring back last night's data, and only then start the apps. Do the steps in this order. Everything is pasted on the server.
The backups are on one of the media disks (hdd2): without that disk only the photos, films and series are left.

**What comes back:** all apps with their data from last night's backup (made between 03:00 and 05:00), the photos, films and series.
**What is lost:** what was changed after that backup; metrics, logs and Grafana logins; Hermes' chats since its last update.
Cleanuparr sets itself up again, only its Google login has to be linked again in its settings. The game PC needs a new Grafana token
([README, "Game telemetry"](../README.md#game-telemetry-game-project)).

Each step says whether it was tried: ✅ tried, ⚠️ not tried yet. How and when is [at the bottom](#what-was-tried).

## Before anything happens: the checklist

Only you have these. Check them now, while the server works.

- [ ] The login to **Doppler**, with its second factor. All other passwords are in there.
- [ ] **`RESTIC_PASSWORD`** from Doppler, also saved in your password manager. Without it nobody can open the backups.
- [ ] The login to **GitHub** (this repository) and to the **router**.
- [ ] The server's own settings. They are saved nowhere else. Run this on the server and keep the output in your password manager,
      **not in this public repository**:

  ```text
  cat /etc/fstab; sudo cat /etc/netplan/*.yaml; cat /etc/sysctl.d/*.conf; systemctl cat k3s; sudo k3s kubectl get nodes
  ```

- [ ] A spare SSD (250 GB or more) and a USB stick for the Ubuntu installer.

## 1. New SSD and Ubuntu ⚠️

1. The home's DNS server (the ad blocker) runs on this server, so without it nothing on the home network can open a web page.
   In the router's DHCP settings, write down the DNS server and clear the field, then reconnect your computer. Put it back after step 9.
2. Switch the server off and swap the SSD. **Unplug the three media disks** until Ubuntu is installed, so the installer can't erase them.
3. Install Ubuntu Server 24.04 LTS (the old server had 22.04) on the new SSD. Turn on "Install OpenSSH server".
4. Name the server exactly as `kubernetes.io/hostname` says in [`gitops/otbr/deployment.yaml`](../gitops/otbr/deployment.yaml).
   With another name the smart-home radio (Thread) and Matter never start.
5. The server needs its old address: `k8sServiceHost` in [`gitops/cilium/kustomization.yaml`](../gitops/cilium/kustomization.yaml).
   The router gives it to the same mainboard by itself. With a new mainboard, change the address reservation in the router.
   The server itself must always ask the router for names (DNS), never the ad blocker.
6. Switch off, plug the media disks back in, switch on.
7. From your computer: `ssh <user>@<address>`. If it refuses because "remote host identification has changed" (it's a new installation),
   run `ssh-keygen -R <address>` and try again.

Become the administrator. Stay in this window until the end. If it closes, paste these two blocks again, and from step 5 on
also `cd /root/k8s-at-home`, the token (step 5) and the key to the backups (step 6).

```sh
sudo -i
```

```sh
cd /root
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
R=/mnt/hdd2/.backups/restic
```

**Check:** `hostname` and `ip -4 addr` show the right name and address, `resolvectl dns` shows only the router, and `df -h /` shows
nearly the whole SSD. If it shows only about 100 GB, run `lvextend -r -l +100%FREE "$(findmnt -no SOURCE /)"`.

## 2. Media disks ✅

```sh
apt-get update
apt-get install -y curl git jq sqlite3 mergerfs
```

If it says `Could not get lock`, Ubuntu is updating itself: wait 5 minutes and paste again.

This shows which disk is which. It only looks:

```sh
mkdir -p /mnt/look
for p in $(lsblk -rnpo NAME,FSTYPE | awk '$2=="ext4"{print $1}' | sort -u); do
  findmnt -n "$p" > /dev/null && continue
  mount -o ro "$p" /mnt/look 2> /dev/null || continue
  what="empty or unknown"
  [ -d /mnt/look/media ] && what=hdd1
  [ -d /mnt/look/media/immich/library ] && what="hdd0 (photos)"
  [ -d /mnt/look/.backups/restic ] && what="hdd2 (backups)"
  echo "UUID=$(blkid -s UUID -o value "$p")  $what"
  umount /mnt/look
done
```

**With the old `/etc/fstab`:** open the new one with `nano /etc/fstab` and add the old lines for `/mnt/hdd0`, `/mnt/hdd1`, `/mnt/hdd2`
and `/data`. **Without it:** fill in the three UUIDs from above and paste both blocks:

```sh
HDD0=paste-the-uuid-of-hdd0
HDD1=paste-the-uuid-of-hdd1
HDD2=paste-the-uuid-of-hdd2
```

```sh
sed -i -E '\,^[^#]\S*\s+(/mnt/hdd[0-2]|/data)\s,d' /etc/fstab   # removes these lines if you paste this twice
cat >> /etc/fstab <<EOF
UUID=$HDD0 /mnt/hdd0 ext4 defaults,nofail 0 2
UUID=$HDD1 /mnt/hdd1 ext4 defaults,nofail 0 2
UUID=$HDD2 /mnt/hdd2 ext4 defaults,nofail 0 2
/mnt/hdd0:/mnt/hdd1:/mnt/hdd2 /data fuse.mergerfs defaults,nofail,allow_other,cache.files=partial,dropcacheonclose=true,category.create=mfs,minfreespace=100G,fsname=mergerfs,x-systemd.requires-mounts-for=/mnt/hdd0,x-systemd.requires-mounts-for=/mnt/hdd1,x-systemd.requires-mounts-for=/mnt/hdd2 0 0
EOF
```

**Both ways,** mount the disks and join them into `/data`:

```sh
for d in /data /mnt/hdd0 /mnt/hdd1 /mnt/hdd2; do
  mkdir -p "$d"
  mountpoint -q "$d" && umount "$d"
  mountpoint -q "$d" || chattr +i "$d"   # nothing can land on the SSD while a disk is missing
done
systemctl daemon-reload
mount -a
```

**Check:** the first line lists the apps, the second shows `backups`, `library` and more, and `/data` is about as big as the three disks together.

```sh
ls "$R"
ls /mnt/hdd0/media/immich
df -h /data
```

## 3. Settings for the smart home ⚠️

Thread and Matter need these. `eno1` is the network card; if `ip -br link` shows another name, see
[matter-thread-setup.md](matter-thread-setup.md), which also explains the lines.

```sh
cat > /etc/sysctl.d/99-matter-thread.conf <<'EOF'
net.ipv6.conf.all.forwarding = 1
net.ipv6.conf.all.accept_ra = 2
net.ipv6.conf.eno1.accept_ra = 2
net.ipv6.conf.eno1.accept_ra_rt_info_max_plen = 64
EOF
echo ip6table_filter > /etc/modules-load.d/matter-thread.conf
modprobe ip6table_filter
sysctl --system > /dev/null
```

**Check:** `sysctl net.ipv6.conf.all.forwarding net.ipv6.conf.eno1.accept_ra` says 1 and 2, and `ls /dev/serial/by-id/` shows the radio.

## 4. Kubernetes and its network ✅

```sh
git clone https://github.com/AurimasNav/k8s-at-home.git
cd /root/k8s-at-home
curl -fsSL https://get.helm.sh/helm-v3.22.2-linux-amd64.tar.gz | tar -xz -C /usr/local/bin --strip-components=1 linux-amd64/helm
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.36.8+k3s1 sh -s - server \
  --disable servicelb --disable traefik --disable local-storage --write-kubeconfig-mode 644 \
  --flannel-backend none --disable-network-policy --disable-kube-proxy
```

(Keep `--disable local-storage`: k3s's own storage helper crashes next to the one from this repo.
`v1.36.8` is the version of December 2026. If your saved `kubectl get nodes` shows a newer one, use that.)
The server is "NotReady" until the network is in:

```sh
kubectl apply --server-side -k gitops/gateway-api-crds
kubectl kustomize --enable-helm gitops/cilium | kubectl apply --server-side -f -
kubectl -n kube-system rollout status daemonset/cilium --timeout=15m
kubectl wait --for=condition=Ready node --all --timeout=5m
```

**Check:** the last line says `condition met`.

## 5. Passwords (Doppler) and Argo CD ✅

Open Doppler → project `k8s-at-home` → Production, and copy the value of `DOPPLER_SERVICE_TOKEN`. Paste it when asked (it stays invisible):

```sh
read -rsp "Doppler token: " T; echo
```

```sh
kubectl create namespace external-secrets
kubectl -n external-secrets create secret generic doppler-token-auth-api --from-literal=dopplerToken="$T"
kubectl create namespace argocd
kubectl apply --server-side --force-conflicts -k gitops/argocd
kubectl -n argocd rollout status deployment/argocd-repo-server --timeout=10m
kubectl -n argocd rollout status statefulset/argocd-application-controller --timeout=10m
```

One error is normal here: `no matches for kind "ExternalSecret"`. Now only the parts the restore needs, **not all apps yet**:

```sh
for a in external-secrets local-path-provisioner; do kubectl apply -k "argocd-apps/base/apps/$a"; done
until kubectl wait --for=condition=Ready clustersecretstore/doppler-secret-store --timeout=10s 2> /dev/null; do sleep 5; done
until kubectl -n local-path-storage rollout status deployment/local-path-provisioner --timeout=1m 2> /dev/null; do sleep 5; done
kubectl annotate storageclass local-path storageclass.kubernetes.io/is-default-class=true --overwrite
```

**Check:** it says `clustersecretstore.../doppler-secret-store condition met`. If nothing happens for 10 minutes, the token is probably wrong:
press Ctrl+C, run `kubectl -n external-secrets delete secret doppler-token-auth-api`, then paste all three blocks of this step again
("already exists" messages are normal).

## 6. Bring back the apps' data ✅

First the tool and the key to the backups:

```sh
curl -fsSL https://github.com/restic/restic/releases/download/v0.18.1/restic_0.18.1_linux_amd64.bz2 | python3 -c 'import bz2,sys; sys.stdout.buffer.write(bz2.decompress(sys.stdin.buffer.read()))' > /usr/local/bin/restic
chmod +x /usr/local/bin/restic
```

```sh
export RESTIC_PASSWORD="$(curl -fsS -H "Authorization: Bearer $T" 'https://api.doppler.com/v3/configs/config/secret?name=RESTIC_PASSWORD' | jq -r .value.raw)"
```

If Doppler doesn't answer, take it from your password manager: `read -rsp "Restic password: " RESTIC_PASSWORD; export RESTIC_PASSWORD`.

**Check:** this lists backups, the newest from last night.

```sh
restic --no-lock -r "$R/home-assistant" snapshots
```

Make an empty volume for every app and fill it from its newest backup. The apps aren't there yet, so nothing can write in between.
It only reads the backups.

```sh
cat > /root/volumes.txt <<'EOF'
otbr otbr-data 64Mi
matter-server matter-server-data 1Gi
home-assistant home-assistant-home-assistant-0 5Gi
homebox homebox-data 5Gi
plex plex-config 10Gi
seerr seerr-config 128Mi
prowlarr prowlarr-config 128Mi
qbittorrent qbittorrent-config 128Mi
sonarr sonarr-config 128Mi
sonarr-ru sonarr-ru-config 256Mi
sonarr-lt sonarr-lt-config 256Mi
radarr radarr-config 128Mi
radarr-ru radarr-ru-config 256Mi
radarr-lt radarr-lt-config 256Mi
hermes-agent hermes-agent-data 5Gi
EOF
while read -r ns claim size; do
  kubectl create namespace "$ns"
  kubectl create -f - <<EOT
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: $claim, namespace: $ns}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: local-path
  resources: {requests: {storage: $size}}
---
apiVersion: v1
kind: Pod
metadata: {name: restore, namespace: $ns}
spec:
  terminationGracePeriodSeconds: 1
  containers:
  - {name: hold, image: "busybox:1.38.0", command: [sleep, "86400"], volumeMounts: [{name: v, mountPath: /v}]}
  volumes: [{name: v, persistentVolumeClaim: {claimName: $claim}}]
EOT
done < /root/volumes.txt
```

```sh
while read -r ns claim size; do
  kubectl -n "$ns" wait --for=condition=Ready pod/restore --timeout=10m < /dev/null > /dev/null
  dir=$(ls -d /opt/local-path-provisioner/*"_${ns}_${claim}")
  if [ "$ns" = hermes-agent ]; then
    restic --no-lock -r "$R/$ns" dump latest /hermes-agent-tar.tar | tar -x -C "$dir" && chown -R 1000:1000 "$dir"
  else
    restic --no-lock -r "$R/$ns" restore "latest:/data/$claim" --target "$dir"
  fi && echo "OK      $ns" || echo "FAILED  $ns"
  kubectl -n "$ns" delete pod restore < /dev/null > /dev/null
done < /root/volumes.txt 2>&1 | tee /root/restore.log
grep -cE '^OK' /root/restore.log; grep -E '^FAILED' /root/restore.log
```

**Check:** it ends with `15` and no `FAILED` line. Don't go on with a failed one: its app would start empty. Paste both blocks again
("already exists" messages are normal).

### Home Assistant's history: use the clean copy ⚠️

The history file that came back with the volume was copied while Home Assistant was writing to it, so it can be damaged. Every backup from
25 December 2026 on also holds a clean copy, checked before it was saved. Put that one in its place:

```sh
H=$(ls -d /opt/local-path-provisioner/*_home-assistant_home-assistant-home-assistant-0)
restic --no-lock -r "$R/home-assistant" dump --path /home-assistant-history.db latest /home-assistant-history.db > /root/history.db
sqlite3 /root/history.db 'pragma quick_check(5)'
```

If it says `ok`:

```sh
rm -f "$H"/home-assistant_v2.db*
mv /root/history.db "$H/home-assistant_v2.db"
```

If it says anything else, keep the file that is already there and check it the same way (`sqlite3 "$H/home-assistant_v2.db" ...`). The
settings are not affected either way.

## 7. Bring back the databases ✅

The shared database (Homebox, Questlog, Umami, Hairsera):

```sh
kubectl apply -k argocd-apps/base/apps/postgresql
until kubectl -n postgresql wait --for=condition=complete job/databases --timeout=10s 2> /dev/null; do sleep 5; done
restic --no-lock -r "$R/postgresql" dump latest /postgresql-postgresql.sql \
  | kubectl -n postgresql exec -i postgresql-0 -- psql -q -U hairsera -d postgres > /root/postgresql.log 2>&1
kubectl -n postgresql annotate pvc data-postgresql-0 k8up.io/backup=false
grep ERROR /root/postgresql.log | grep -v 'already exists'
```

**Check:** the last line prints nothing. If it does print something, or the window closed halfway, empty the databases with this and then paste
the block above again:

```sh
for d in $(kubectl -n postgresql exec postgresql-0 -- psql -U hairsera -d postgres -XAtc "select datname from pg_database where not datistemplate and datname <> 'postgres'"); do
  kubectl -n postgresql exec postgresql-0 -- psql -U hairsera -d postgres -c "drop database \"$d\" with (force)"
done
```

The photo app's database. The photos themselves are still on their disk.
First open the pull requests on GitHub: if **#1317** (Immich, "remove the PostgreSQL 17 volume") is still open, merge it and run `git pull`,
also before the date in its title: a new server has no old volume to keep. Without that change the database can't start here.

```sh
kubectl create namespace immich
kubectl -n immich apply -f gitops/immich/externalsecret.yaml -f gitops/immich/postgres.yaml
until kubectl -n immich exec deploy/immich-postgres -- pg_isready -q -h 127.0.0.1 -U postgres -d immich 2> /dev/null; do sleep 5; done
D=$(ls /mnt/hdd0/media/immich/backups/immich-db-backup-*.sql.gz | tail -n 1); echo "$D"
gunzip -c "$D" \
  | sed "s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/" \
  | kubectl -n immich exec -i deploy/immich-postgres -- psql -q -U postgres -d immich > /root/immich.log 2>&1
grep ERROR /root/immich.log
kubectl -n immich exec deploy/immich-postgres -- psql -U postgres -d immich -c 'select count(*) from asset'
```

**Check:** the file name has last night's date, no `ERROR` line, and a number close to your number of photos and videos (live photos count twice).
Something wrong? This block can simply be pasted again.

## 8. Start everything ✅

```sh
kubectl apply -f argocd-apps/base/root-app.yaml
```

Argo CD now installs all apps from this repository. Some fail at first, because they need a part that isn't there yet.
Wait 10 minutes, then paste this to start those again. Repeat it every few minutes until the list is empty:

```sh
for a in $(kubectl -n argocd get applications -o json | jq -r '.items[] | select(.status.sync.status != "Synced" or (.status.operationState.phase | IN("Failed", "Error"))) | .metadata.name'); do
  echo "$a"
  kubectl -n argocd get application "$a" -o json \
    | jq '{operation: {sync: {prune: true, syncOptions: (.spec.syncPolicy.syncOptions // [])}}}' > /root/sync.json
  kubectl -n argocd patch application "$a" --type merge --patch-file /root/sync.json > /dev/null
done
```

## 9. Check ⚠️

- [ ] `kubectl -n argocd get applications`: everything `Synced` and `Healthy`.
- [ ] `kubectl get pods -A | grep -vE 'Running|Completed'`: only the heading line.
- [ ] Open the apps from your phone, away from the home Wi-Fi: Home Assistant (lamps, heating, history), the photos (newest photo, albums),
      Plex (watch history), Homebox, Seerr. The outside addresses come back by themselves through the Cloudflare tunnel.
- [ ] The smart home: a Thread device answers in Home Assistant.
- [ ] The next morning `kubectl get backups.k8up.io -A`: every line `Succeeded`.
- [ ] Put the DNS server back in the router's DHCP settings (step 1). Web pages still open, without ads.
- [ ] Save the server's settings again (the command in the checklist at the top).

## If the photo disk (hdd0) died too ⚠️

Do this after step 1. Formatting erases a disk, so the two good ones stay unplugged until it is done.

1. Switch off, put in the new disk, **unplug the other two media disks**, switch on, log in, `sudo -i`.
2. `lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT` lists the disks. The new one is the big one with nothing under FSTYPE. Fill in its name, like `sdb`:

```sh
N=/dev/paste-the-name
```

This makes one partition and formats it. It refuses a disk that already has something on it:

```sh
if [ -n "$(lsblk -nro FSTYPE "$N" | tr -d '[:space:]')" ] || [ "$(lsblk -nro NAME "$N" | wc -l)" != 1 ]; then
  echo "STOP: $N is not an empty disk"
else
  echo ',,L' | sfdisk -q --label gpt "$N"
  udevadm settle; sleep 2
  P=$(lsblk -nrpo NAME "$N" | tail -n 1)
  mkfs.ext4 -q "$P" && echo "HDD0=$(blkid -s UUID -o value "$P")"
fi
```

3. Write down the `HDD0=` line. Switch off, plug the other two disks in, switch on, and go on with step 2. It lists the new disk as "empty or unknown".
4. After step 6, bring back the photos:

```sh
mkdir -p /mnt/hdd0/media/immich /mnt/hdd0/torrents
restic --no-lock -r "$R/immich" restore latest:/data/immich-library --target /mnt/hdd0/media/immich
chown -R 3001:3001 /mnt/hdd0/media/immich && chmod 750 /mnt/hdd0/media/immich
chown 1000:1000 /mnt/hdd0/media /mnt/hdd0/torrents
```

The films and series on that disk are gone; Radarr and Sonarr can download them again.

## What was tried

All on 24 December 2026. "Test machine" is an empty Ubuntu 24.04 in GitHub's cloud: a script ran the commands above in this order, with
stand-ins for the disks, the backups and Doppler, and with 15 of the 41 apps (Homebox, the photos, Prowlarr, Seerr, the backups and what they
need) plus the Thread radio's volume. The monitoring that the backup app needs was installed separately there.

| Step | Tried | Not tried |
|---|---|---|
| 1 New SSD, Ubuntu | | everything |
| 2 Media disks | test machine; the pool's options are the ones the server uses | the real disks |
| 3 Smart home settings | the settings are accepted on the test machine | the radio and the Thread network |
| 4 Kubernetes, network | test machine, with v1.36.1 | v1.36.8 on a new server (the real one was updated to it) |
| 5 Doppler, Argo CD | test machine, with a stand-in for Doppler; the real token and the real `RESTIC_PASSWORD` request work | all real passwords on a new server |
| 6 Apps' data | test machine; **and the real backups** were restored to a scratch folder and checked | starting the real apps on them |
| 7 Databases | test machine; **and the real dumps** loaded into the same database versions, equal to the live ones | |
| 8 Start everything | test machine, 15 apps, the "start again" command and the first new backup too | the other 26 apps |
| 9 Check | | everything |
| Photo disk | test machine; **and the real photo backup** restored completely, every photo's checksum right | formatting a real disk |

Results of the real backups: [decision 0002](decisions/0002-backups-k8up-restic-local.md#restore-test-2026-12-24).
