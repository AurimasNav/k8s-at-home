# Cache rules (http_request_cache_settings phase). The tunnel hosts are behind a login: the Google
# login, which the gateway checks on every request, or the app's own (ha, seerr, hair). A response
# cached at Cloudflare's edge would be served to the next visitor without that check, so nothing is
# cached. (The rule's description is left as is: changing it only rewrites the ruleset.)
resource "cloudflare_ruleset" "cache" {
  zone_id = local.zone_id
  name    = "default"
  kind    = "zone"
  phase   = "http_request_cache_settings"

  rules = [
    {
      description = "No edge cache: every response depends on the Google login"
      expression  = "true"
      action      = "set_cache_settings"
      action_parameters = {
        cache = false
      }
      enabled = true
    },
  ]
}

# Custom firewall rules (http_request_firewall_custom phase; the Free plan allows 5).
#
# Home Assistant's sign-in works only from Lithuania. Everyone else gets Cloudflare's block page
# before the request reaches the cluster. An unknown country counts as "not Lithuania".
#
# Travelling and need to sign in on a new device: set enabled = false below, and back afterwards.
#
# Blocked: the sign-in page (/auth/authorize) and the steps that check the password
# (/auth/login_flow, /auth/login_flow/<id>). These are all the sign-in paths of Home Assistant
# 2026.11 and 2026.12. Not blocked, so signed-in phones and linked services keep working abroad:
# /auth/token (renews a session), /api/websocket, /api/webhook and everything else.
#
# starts_with on the host: http.host keeps the port the client sent, and Cloudflare also serves the
# host on 8443, 2053, 2083, 2087 and 2096. With eq "ha.sync.lt" those ports would skip the rule.
#
# ends_with and the raw path: rules see a cleaned-up path, Home Assistant gets the original one.
# /auth//../login_flow is /login_flow for the rule but /auth/login_flow for Home Assistant, so
# comparing with the full path would let it through.
resource "cloudflare_ruleset" "firewall_custom" {
  zone_id = local.zone_id
  name    = "default"
  kind    = "zone"
  phase   = "http_request_firewall_custom"

  rules = [
    {
      description = "Home Assistant sign-in only from Lithuania"
      expression = join(" and ", [
        "starts_with(lower(http.host), \"ha.${var.zone_name}\")",
        "(ends_with(http.request.uri.path, \"/authorize\") or url_decode(raw.http.request.uri.path) contains \"/login_flow\")",
        "not (ip.src.country eq \"LT\")",
      ])
      action  = "block"
      enabled = true
    },
  ]
}
