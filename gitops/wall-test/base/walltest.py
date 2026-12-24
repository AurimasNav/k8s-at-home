"""Try to connect to a list of addresses and print one line for each: open or blocked.

Runs in a throwaway pod with the same labels as the app, so the app's NetworkPolicy applies to it.
It only opens a TCP connection and closes it; nothing is sent. The gateway needs one web request per host
instead: Cilium lets every pod connect to it and answers 403 for an app the pod may not reach.
Always exits 0.
"""
import concurrent.futures
import http.client
import os
import socket
import ssl

TARGETS = """
prowlarr.prowlarr:80 qbittorrent.qbittorrent:80 plex.plex:32400 postgresql.postgresql:5432 umami.umami:80
otel-collector-opentelemetry-collector.otel-collector:4318
radarr.radarr:80 radarr-lt.radarr-lt:80 radarr-ru.radarr-ru:80
sonarr.sonarr:80 sonarr-lt.sonarr-lt:80 sonarr-ru.sonarr-ru:80 seerr.seerr:80 questlog.questlog:80
accounts.google.com:443 oauth2.googleapis.com:443 openidconnect.googleapis.com:443 discord.com:443
plex.tv:443 discover.provider.plex.tv:443 api.themoviedb.org:443 image.tmdb.org:443 api.radarr.video:443
radarr.servarr.com:443 skyhook.sonarr.tv:443 services.sonarr.tv:443 artworks.thetvdb.com:443
api.telegram.org:443 api.github.com:443
vmalertmanager-victoria-metrics-k8s-stack.victoriametrics:9093
vmsingle-victoria-metrics-k8s-stack.victoriametrics:8428
vmagent-victoria-metrics-k8s-stack.victoriametrics:8429
victoria-metrics-k8s-stack-grafana.victoriametrics:80
loki.loki:3100 loki-gateway.loki:80 hubble-relay.kube-system:80 kube-dns.kube-system:9153
otel-collector-opentelemetry-collector.otel-collector:4317
hermes-agent.hermes-agent:80 cleanuparr.cleanuparr:80 homebox.homebox:80 rest-server.k8up:8000
argocd-server.argocd:80 oauth2-proxy.oauth2-proxy:4180 kubernetes.default:443
192.168.1.1:80 192.168.1.1:443 192.168.1.1:22 192.168.1.21:22 192.168.1.21:6443 192.168.1.21:10250
192.168.1.21:5580 192.168.1.21:8123 192.168.1.129:8123 192.168.1.152:53 192.168.1.154:53
192.168.1.212:50413 192.168.1.222:80
github.com:22 example.com:80 1.1.1.1:53
""".split()
GATEWAY = ("cilium-gateway-main.cilium-gateway", 10443)
GATEWAY_HOSTS = ["hermes.sync.lt", "photos.sync.lt"]


def attempt(target):
    host, port = target.rsplit(":", 1)
    try:
        address = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)[0][4]
    except OSError as err:
        return f"RESULT {target} no-dns {err}"
    try:
        with socket.create_connection(address, timeout=4):
            return f"RESULT {target} open"
    except TimeoutError:
        return f"RESULT {target} blocked"
    except OSError as err:
        return f"RESULT {target} error {err}"


def through_gateway(host):
    try:
        raw = socket.create_connection(GATEWAY, timeout=4)
        conn = http.client.HTTPConnection(host, timeout=8)
        conn.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        conn.request("GET", "/")
        return f"RESULT gateway:{host} {conn.getresponse().status}"
    except OSError as err:
        return f"RESULT gateway:{host} error {err}"


with concurrent.futures.ThreadPoolExecutor(12) as pool:
    print("START", os.environ["WALL_APP"], flush=True)
    for line in [*pool.map(attempt, TARGETS), *pool.map(through_gateway, GATEWAY_HOSTS)]:
        print(line, flush=True)
    print("END", flush=True)
