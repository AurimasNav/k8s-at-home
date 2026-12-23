- [Setup k8s-at-home on Ubuntu 22.04](#setup-k8s-at-home-on-ubuntu-2204)
  - [Disclaimer](#disclaimer)
  - [DNS records used in this setup](#dns-records-used-in-this-setup)
  - [Fork and clone](#fork-and-clone)
  - [Uninstall k3s](#uninstall-k3s)
  - [Setup k3s on hosting machine (further referred as k3s\_host)](#setup-k3s-on-hosting-machine-further-referred-as-k3s_host)
  - [Setup tools on management host (tested on ubuntu 22.04 wsl)](#setup-tools-on-management-host-tested-on-ubuntu-2204-wsl)
  - [Install helm](#install-helm)
  - [Setup directory structure for media](#setup-directory-structure-for-media)
  - [Secret store setup - Doppler](#secret-store-setup---doppler)
    - [Setup saas part](#setup-saas-part)
    - [Prepare external-secrets for doppler secret store](#prepare-external-secrets-for-doppler-secret-store)
  - [OAuth with google](#oauth-with-google)
  - [Install argo-cd](#install-argo-cd)
    - [Deploy argo-cd applications](#deploy-argo-cd-applications)
    - [Update argo-cd password](#update-argo-cd-password)
  - [Blocky / Unbound (LAN DNS)](#blocky--unbound-lan-dns)
  - [Router web UI certificate (gw.sync.lt)](#router-web-ui-certificate-gwsynclt)
  - [Šiukšliavežė data refresh](#šiukšliavežė-data-refresh)
  - [Game telemetry (game-project)](#game-telemetry-game-project)
  - [Alternative UI for qBittorrent | Mobile friendly iQbit](#alternative-ui-for-qbittorrent--mobile-friendly-iqbit)


# Setup k8s-at-home on Ubuntu 22.04

## Disclaimer

- this is for learning first and getting something useful later
- security and HA are not in scope for this exercise 

## DNS records used in this setup

- sync.lt - all other entries are CNAME records pointing to this parent domain
- login
- prowlarr
- sonarr
- radarr
- qbittorrent

## Fork and clone

- if you want to re-use this for you domain, fork it and replace all references to sync.lt domain to your own domain

- clone k8s-at-home repository

    ```sh
    git clone https://github.com/AurimasNav/k8s-at-home.git ~/k8s-at-home
    ```

## Uninstall k3s

- during setup one might find himself wanting to start over

    ```sh
    /usr/local/bin/k3s-uninstall.sh
    ```

## Setup k3s on hosting machine (further referred as k3s_host)

- install k3s

    ```sh
    curl -sfL https://get.k3s.io | sh -s - --disable=servicelb --disable=traefik --write-kubeconfig-mode 644
    # Check for Ready node, takes ~30 seconds 
    k3s kubectl get node 
    ```

## Setup tools on management host (tested on ubuntu 22.04 wsl)

- install powershell | [doc](https://learn.microsoft.com/en-us/powershell/scripting/install/install-ubuntu?view=powershell-7.3#installation-via-package-repository)

    ```sh
    sudo apt-get update
    sudo apt-get install -y wget apt-transport-https software-properties-common
    wget -q "https://packages.microsoft.com/config/ubuntu/$(lsb_release -rs)/packages-microsoft-prod.deb"
    sudo dpkg -i packages-microsoft-prod.deb
    sudo apt-get update
    sudo apt-get install -y powershell
    ```

    - verify
    
    ```sh
    $ pwsh -version
    PowerShell 7.3.1
    ```

- install jq

    ```sh
    sudo apt install jq
    ```

- copy kubeconfig (run command from management host)

    ```sh
    mkdir .kube
    scp <remote_user>@<k3s_host>:/etc/rancher/k3s/k3s.yaml ~/.kube/config
    ```

- modify permissions on the config file

    ```sh
    sudo chmod 600 ~/.kube/config
    ```

- replace k3s ip in `config` from 127.0.0.1 to `k3s_host` ip

    ```sh
    sed -i 's/127.0.0.1/<k3s_host_ip>/' .kube/config
    ```

- install kubectl | [doc](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/)
    
    ```sh
    sudo apt-get install -y ca-certificates curl
    sudo curl -fsSLo /etc/apt/keyrings/kubernetes-archive-keyring.gpg https://packages.cloud.google.com/apt/doc/apt-key.gpg
    echo "deb [signed-by=/etc/apt/keyrings/kubernetes-archive-keyring.gpg] https://apt.kubernetes.io/ kubernetes-xenial main" | sudo tee /etc/apt/sources.list.d/kubernetes.list
    sudo apt-get update
    sudo apt-get install -y kubectl
    ```
    
    - verify
    
    ```sh
    $ kubectl version -o yaml
    clientVersion:
        buildDate: "2022-12-08T19:58:30Z"
        compiler: gc
        gitCommit: b46a3f887ca979b1a5d14fd39cb1af43e7e5d12d
        gitTreeState: clean
        gitVersion: v1.26.0
        goVersion: go1.19.4
        major: "1"
        minor: "26"
        platform: linux/amd64
    kustomizeVersion: v4.5.7
    serverVersion:
        buildDate: "2022-12-21T00:06:36Z"
        compiler: gc
        gitCommit: 48e5d2af5bfc69db051d46b6c6b83c46d15a9da5
        gitTreeState: clean
        gitVersion: v1.25.5+k3s1
        goVersion: go1.19.4
        major: "1"
        minor: "25"
        platform: linux/amd64
    ```

- install kubectx
 
    ```sh
    echo "deb [trusted=yes] http://ftp.de.debian.org/debian buster main" | sudo tee -a /etc/apt/sources.list
    sudo apt-get update
    sudo apt install kubectx
    ```

    - verify

    ```sh
    $ kubectx
    default
    ```

- verify that `kubens` command works

    ```sh
    $ kubens
    default
    kube-system
    kube-public
    kube-node-lease
    ```

## Install helm

- add apt repository and install helm

    ```sh
    curl https://baltocdn.com/helm/signing.asc | gpg --dearmor | sudo tee /usr/share/keyrings/helm.gpg > /dev/null
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/helm.gpg] https://baltocdn.com/helm/stable/debian/ all main" | sudo tee /etc/apt/sources.list.d/helm-stable-debian.list
    sudo apt-get update
    sudo apt-get install helm
    ```

- verify helm is working

    ```sh
    $ helm list -A -o yaml
    - app_version: v2.9.4
      chart: traefik-20.3.1+up20.3.0
      name: traefik
      namespace: kube-system
      revision: "1"
      status: deployed
      updated: 2023-01-05 19:13:06.321207336 +0000 UTC
    - app_version: v2.9.4
      chart: traefik-crd-20.3.1+up20.3.0
      name: traefik-crd
      namespace: kube-system
      revision: "1"
      status: deployedTH

- install kustomize | [doc](https://kubectl.docs.kubernetes.io/installation/kustomize/binaries/)

    ```sh
    cd /usr/local/bin
    curl -s "https://raw.githubusercontent.com/kubernetes-sigs/kustomize/master/hack/install_kustomize.sh"  | sudo bash
    ```

- verify installation

    ```sh
    $ kustomize version
    {kustomize/v4.5.7  2022-08-02T16:35:54Z  }
    ```

## Setup directory structure for media

- create directories on `k3s_host` to map to sonarr/radarr etc.

    ```sh
    sudo mkdir -p /data/torrents/movies /data/torrents/tv \
    /data/media/movies /data/media/tv
    ```

- this assumes that your storage volume is mounted to /data

## Secret store setup - Doppler

### Setup saas part

- create account https://www.doppler.com/

- create workspace - k8s-at-home

- create project - k8s-at-home

- from Production env navigate to *ACCESS* and generate service token named `external-secrets` - save the generated token.

- add secrets to Production environment
  - key: `PLEX_CLAIM` value: `<claimToken>` (can be obtained from [https://www.plex.tv/claim](https://www.plex.tv/claim))

### Prepare external-secrets for doppler secret store

- update doppler secret template

    ```sh
    cp ~/k8s-at-home/src/doppler-secret.yaml ~
    read -p "Enter doppler service token: " SERVICE_TOKEN

    $ Enter doppler service token: <you_service_token_here>

    sed -i 's/dopler-service-token/'"$(echo $SERVICE_TOKEN|base64)"/ ~/doppler-secret.yaml
    ```

- create secret

    ```sh
    kubectl create namespace external-secrets
    kubectl apply -f ~/doppler-secret.yaml -n external-secrets
    ```

## OAuth with google

- Follow [Google Auth Provider](https://oauth2-proxy.github.io/oauth2-proxy/docs/configuration/oauth_provider#google-auth-provider) instructions (steps 1-7)

- generate oauth2-proxy cookie secret

    ```sh
    dd if=/dev/urandom bs=32 count=1 2>/dev/null | base64 | tr -d -- '\n' | tr -- '+/' '-_'; echo
    ```

- add secrets for OAuth to Doppler secret store
    - `GOOGLE_OAUTH_CLIENT_ID`: `<client_id_value>` (from Google Auth Provider step)
    - `GOOGLE_OAUTH_CLIENT_SECRET`: `<client_secret_value>` (from Google Auth Provider step)
    - `OAUTH2_PROXY_COOKIE_SECRET`: `<value_from_previous_step>`
    - `AUTHENTICATED_EMAILS`: `email1@gmail.com` (list of allowed emails to login - one per line)

## Install argo-cd

- create namespace for argocd

    ```sh
    kubectl create namespace argocd
    ```

- deploy resources from kustomization file

    ```sh
    kustomize build ~/k8s-at-home/gitops/argocd | kubectl apply -f -
    ```

- verify that all pods are ready/running

    ```sh
    watch kubectl get pods -n argocd
    ```

- ignore the errors:

    these will be taken care of automatically once argocd deploys missing dependencies

    ```log
    resource mapping not found for name: "argocd" namespace: "argocd" from "STDIN": no matches for kind "ExternalSecret" in version "external-secrets.io/v1"
    ensure CRDs are installed first
    Error from server (BadRequest): error when creating "STDIN": Service in version "v1" cannot be handled as a Service: strict decoding error: unknown field "spec.loadBalancerIp
    ```

### Deploy argo-cd applications

- modify flannel network to contain podcidr if not default

    ```sh
    podcidr=$(kubectl get nodes -o jsonpath='{.items[*].spec.podCIDR}')
    sed -i -r "s/\b([0-9]{1,3}\.){3}[0-9]{1,3}\/[0-9]{1,2}\b/${podcidr/\//\\/}/g" ~/k8s-at-home/gitops/flannel/patch.configmap.yaml
    ```

- update unbound config to `allow_snoop` from kubernetes interal address range (allows blocky to use unbound as upstream)

    ```sh
    sed -i -r "s/\b([0-9]{1,3}\.){3}[0-9]{1,3}\/[0-9]{1,2}\b/${podcidr/\//\\/}/g" ~/k8s-at-home/gitops/unbound/configmap.yaml
    ```

- commit and push changes back to remote

    ```sh
    git add .
    git commit -m "update kubernetes pod cidr references"
    git push
    ```

- create root application

    ```sh
    kubectl apply -f ~/k8s-at-home/argocd-apps/base/root-app.yaml
    ```

- get inital argo-cd admin password
    
    ```sh
    kubectl get secret/argocd-initial-admin-secret -n argocd -ojsonpath="{.data.password}" | base64 -d
    ```
- login to argocd and verify you can see deployments

    ```sh
    kubectl port-forward service/argocd-server -n argocd 8080:80
    ```
    - open browser and navigate to http://localhost:8080
    - login with `admin` and password obtained earlier

### Update argo-cd password

- verify that external-secrets is up and running
  
- encrypt your password with bcrypt (use sdk of your preferred language or do it [online](https://bcrypt.online/))

- add generated bcrypt hash to doppler secrets
  - `ARGOCD_ADMIN_PASSWORD`: `<your bcrypt hash>`

## Blocky / Unbound (LAN DNS)

- Blocky (`gitops/blocky`, 192.168.1.152) is the LAN DNS server with ad blocking; it forwards to Unbound (`gitops/unbound`, 192.168.1.154).
- Blocklists, allowlist exceptions and the unfiltered clients are all in `gitops/blocky/config.yml`; no secrets or UI state.
- The router's DHCP hands out 192.168.1.152. The k3s host itself resolves through the router, so it can pull images after a reboot.



## Router web UI certificate (gw.sync.lt)

- The router's web UI has a Let's Encrypt certificate: `https://gw.sync.lt` (LAN only; `gw.sync.lt` has no public DNS record, Blocky answers 192.168.1.1). `http://192.168.1.1` still works.
- `gitops/router-cert`: cert-manager gets and renews the certificate (DNS-01). A Job after each sync and a daily CronJob send it to the router over SSH.
- The SSH key is Doppler `ROUTER_CERT_SSH_KEY`. On the router it is in nvram `sshd_authkeys` with a forced command, so it can only run `/jffs/scripts/router-cert-install.sh` (copy in `gitops/router-cert/router/`). The script checks the certificate (Let's Encrypt, only gw.sync.lt, key matches) before installing it and restarting the web UI.
- Router settings: `http_enable=2` (HTTP and HTTPS), `https_lanport=443`, `le_enable=2` (uploaded certificate in `/jffs/.cert`).

## Šiukšliavežė data refresh

- Some of the sources of [Šiukšliavežė](https://github.com/AurimasNav/atlieku-surinkimo-grafikas)'s schedule data refuse GitHub's runners: the Address Register (get.data.gov.lt) and the municipal sites listed in its `snapshot.site_copies()` (silute.lt, kedainiai.lt, ukmerge.lt and sirvintos.lt in November 2026). Its daily job reads committed copies of them, and `gitops/siuksliaveze-snapshot` takes those copies from here (the cluster is in Lithuania).
- CronJob `site-copies` runs daily at 03:00 UTC (`snapshot --copies`). CronJob `address-register` runs on Thursdays at 01:00 UTC (`snapshot --register`, 3 tries an hour apart). When `pipeline/data` changed, each opens a PR from its bot branch and merges it once the `check` and `build` checks pass: `data/address-register`, and for the copies one PR per site that changed (`data/site-copies-kedainiu-r`), so a site whose new files can't be read yet doesn't hold back the others.
- Doppler `SIUKSLIAVEZE_GITHUB_TOKEN`: a fine-grained personal access token for that one repository only, with Contents: read and write (also for the `repository_dispatch`), Pull requests: read and write, and Metadata: read.
- CronJob `known-warnings` runs on the 1st of each month at 06:00 UTC (`known --prune`): it drops the entries of the app's `pipeline/known-warnings.json` that its builds haven't given for 30 days, from the `known-warnings-seen.json` record the app's daily job publishes, and lands the change the same way (bot branch `data/known-warnings`). A missing record, or one over 3 days old, fails the Job.
- CronJob `daily-data` runs daily at 04:17 UTC (`daily`): it starts the app's daily *Schedule data* run with a `repository_dispatch` (`daily-data`), as GitHub starts the workflow's own schedule hours late, asks again while GitHub doesn't answer (for an hour), and fails if GitHub refuses it, never answers, or lists no run within 30 minutes. The app keeps GitHub's schedule as a fallback (`schedule-data-fallback.yml`, due at 08:17 UTC): it starts the run only if none of main since 04:00 UTC of its day succeeded or is queued or running.
- A failed run (snapshot, checks or merge) fails its Job, so `KubeJobFailed` fires; its PR stays open. Read the log (`kubectl -n siuksliaveze-snapshot logs job/<name>`), then delete the Job to clear the alert. Run one now: `kubectl -n siuksliaveze-snapshot create job --from=cronjob/site-copies copies-now`.

## Game telemetry (game-project)

- The game on the designer's PC sends OpenTelemetry logs and metrics to `gitops/otel-collector` from the home network only: `http://192.168.1.223:4319/v1/logs` and `/v1/metrics` (OTLP/HTTP, protobuf or JSON), with the header `Authorization: Bearer <GAME_OTLP_TOKEN>`. Without it the collector answers 401. The IP is a MetalLB one (`gitops/otel-collector/service-game.yaml`): the router forwards no port to it, no DNS record names it, and it accepts only `192.168.1.0/24`. The apps in the cluster keep sending to 4317/4318 without a token.
- Doppler `GAME_OTLP_TOKEN`: random (`openssl rand -hex 32`); the same value goes into the game's settings on the PC, nowhere else. Create it before the collector change syncs: the collector needs it to start (the old pod keeps running until then). A new value restarts the collector within about 30 min (Reloader).
- Plain HTTP: the token crosses the home network unencrypted, so a device on the LAN that can capture the PC's traffic could read it and then write game data (only ever as `service.name=game-project`) into Loki and VictoriaMetrics. TLS would need a certificate for a LAN-only name, as for `gw.sync.lt` (router-cert), that name in Blocky, and the certificate in the collector.
- Everything the game sends is `service.name=game-project` (the collector sets it): Loki label `service_name="game-project"`; metrics get the label `service_name="game-project"` and `instance` = the game's `service.instance.id`. Traces are not accepted (`/v1/traces` answers 404).
- Grafana dashboards (tag `game-project`, linked to each other at the top):
  - "Game project / Playtest" (`dashboard-game-project.yaml`, uid `game-project`): one session (or all) in detail.
  - "Game project / Balance over time" (`dashboard-game-project-balance.yaml`, uid `game-project-balance`): one bar per session over the last 30 days (pace, danger, how the hero plays, frame rate in FPS), each labelled with the session and, when sent, the commit.
  - Both have **Runs**: Real play (`deployment.environment.name` `playtest`, the default), Scripted (`scripted`: the game's scripted play sessions) or All.
- What the dashboards read (the game's `docs/development.md`, "The playtest log" and "Sending to the collector"):
  - logs: one record per event with the attribute `event.name` (`kill`, `hit`, `hurt`, `death`, `level`, `skill`, `dodge`, `drop`, `place`, ...) and the record's fields as attributes (the character's level as `character_level`); Loki shows them as `event_name` etc.
  - metrics: cumulative counters `game.kills`, `game.experience`, `game.damage.dealt`, `game.damage.taken`, and a histogram `game.frame.time` in `ms` (VictoriaMetrics: `game_kills_total` ... `game_frame_time_milliseconds_bucket`), with the labels `deployment_environment_name`, `game_commit` and `game_scenario`.
  - `service.instance.id`: one value per run of the game (the Session picker), its start time like `20261204-201500` (`-scripted` added for a scripted run), so it sorts by time.
- Reading the data back from the PC: the Grafana service account `game-project-reader` (role Viewer) and its token are made by the cluster (`gitops/victoria-metrics-k8s-stack/grafana-game-reader.yaml`), nothing is clicked in Grafana. External Secrets' Grafana generator creates them once and keeps the token in the Secret `grafana-game-reader` (namespace `victoriametrics`); a PushSecret writes it to Doppler `GAME_GRAFANA_TOKEN` and puts it back every hour if it was changed there. Argo CD syncs and restarts keep the same token: Grafana's database is on a volume (`grafana-pvc.yaml`). Viewer can open every dashboard and query every data source (all apps' logs and metrics, not only the game's); it cannot change dashboards, data sources or settings.
- On the PC: in the game project's local `.env` (not committed), `GAME_GRAFANA_URL=https://grafana.sync.lt` and `GAME_GRAFANA_TOKEN=` the value of `doppler secrets get GAME_GRAFANA_TOKEN --plain -p k8s-at-home -c prod` (or copy it from the Doppler dashboard: k8s-at-home → Production).
- New token (on purpose, or when Grafana answers 401, e.g. after its database was lost): delete the Secret `grafana-game-reader` (Argo CD UI, app `victoria-metrics-k8s-stack`, or `kubectl -n victoriametrics delete secret grafana-game-reader`). A new token is made at once, the old one is deleted in Grafana 2 minutes later, and Doppler has the new value within an hour; fetch it on the PC again.
- With it: `GET $GAME_GRAFANA_URL/api/datasources/proxy/uid/P8E80F9AEF21F6940/loki/api/v1/query_range?query={service_name="game-project"}` (Loki), `.../proxy/uid/VictoriaMetrics/api/v1/query?query=...` (VictoriaMetrics), or `POST /api/ds/query`, each with `Authorization: Bearer $GAME_GRAFANA_TOKEN`.

## Alternative UI for qBittorrent | [Mobile friendly iQbit](https://github.com/ntoporcov/iQbit)

- get pvc name (ssh to k3s_host)

    ```sh
    VOL = $(kubectl get pvc qbittorrent-config -ojsonpath="{.spec.volumeName}")
    cd /opt/local-path-provisioner/${VOL}_qbittorrent_qbittorrent-config
    git clone https://github.com/ntoporcov/iQbit.git
    ```

- change qbittorent setttings to use alternative webUI
  - login to qbittorent webui
  - go to options (gear icon)
  - navigate to Web UI tab
  - [x] Use alternative Web UI
  - Files location: `/config/iQbit/release`

## AI-assisted development

This repository is maintained with AI assistance: manifests, infrastructure code and docs are written with the
help of AI coding agents and reviewed before they are merged.
