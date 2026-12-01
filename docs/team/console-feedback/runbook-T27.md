# Runbook T27: console access (NPM, LAN + Tailscale) and docs

Task: T27 in `tasks.md` ([OPS, owner]), including the note from T24 (check `/graph` in a real browser for CSP violations). Sources: plan §5 (Exposure, Freeze), O5, O6, D3 (b), R17; `owner-answers.md` (answer 6, D3); `spec.md` M1.1, M1.3, M1.10; `runbook-T9.md` and `runbook-T17.md` (conventions, console service, `allowed_hosts`); `src/recommender/console/{web.py,graph.py,views_identity.py,static/graph.js}`, `templates/{base,identity,graph}.html`, `config.example.yaml`; smarthomeserver `AGENTS.md`, `tier1.yaml`, `docs/{networking,services,media,monitoring,operations,gotchas,backups,open-items}.md`, `tailscale/README.md`, `ops-log.md` (latest entry 2026-11-29; the 2026-10-26 SEV1 entry for the direct-path guard).

The main session runs these steps one at a time. A step marked **[OWNER OK]** changes something live and needs the owner's explicit OK when it's executed. Every other step is read-only, or writes only backup/scratch files outside any repo.

**What's live at the end:** NPM proxy host `recommender.swarm.localdomain` → `http://media_plex-recommender-console:8080`, access list 1 (LAN), no basic auth, no SSL. Tailscale split DNS for `swarm.localdomain` (if it wasn't already set). Nothing else changes: no DNS rewrite (the AdGuard wildcard already covers the name), no Cloudflare hostname, no published port, no console or engine restart (unless step 2 is needed), no Kuma change.

**Order.** T27 needs the console service running an image that has the T23–T26 pages, i.e. `plex-recommender:3418a24` (runbook-T17 §3.4 on path A, or T9 built at `3418a24`). Never run T27 at the same time as an engine or console deploy (T9 step 6, T17 §3.3/§3.4/§4, T22, any `service update` of either service). If the console still runs T9's `923d3f4` (no T23–T26 pages), steps 1–7 can run, but step 8 (the browser checks) and the ops-log entry wait until the console moves to `3418a24`, and T27 isn't ticked before then.

**Conventions**
- `<ID>` = the NPM proxy host id that step 3 creates (not secret; earlier log entries record host ids). `<D>` = `YYYYMMDD` of the day, typed. `<CSHA>` = the console's image tag (expected `3418a24`, P1).
- nuc8-1's login shell is fish: run multi-line blocks as `ssh nuc8-1 bash -s <<'EOF' … EOF`. nuc8-2 is bash.
- nuc8-1 shell setup (inside each `bash -s` block): `NPM=$(docker ps -q -f label=com.docker.swarm.service.name=tier1_nginx-proxy-manager)`.
- nuc8-2 shell setup: `CCID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender-console)` (never `-f name=`: it prefix-matches the engine too).
- **NPM API helper.** Save this on the workstation as `/tmp/t27/npm_t27.py` (scratch, not in any repo). It reads `NPM_ADMIN_EMAIL`/`NPM_ADMIN_PASSWORD` from nuc8-1's `.env` on nuc8-1 itself and never prints them or the token. Run it as `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - <action> [id]'" < /tmp/t27/npm_t27.py`.
  ```python
  # npm_t27.py: NPM API helper for runbook T27. Runs on nuc8-1 in ~/smarthomeserver. Prints no secrets.
  import json, sys, urllib.request, urllib.error
  NAME, BASE = "recommender.swarm.localdomain", "http://127.0.0.1:81/api"
  def creds():
      out = {}
      with open(".env") as f:
          for line in f:
              k, sep, v = line.rstrip("\n").partition("=")
              if sep and k in ("NPM_ADMIN_EMAIL", "NPM_ADMIN_PASSWORD"):
                  out[k] = v.strip().strip('"').strip("'")
      return out
  def call(method, path, body=None, tok=None):
      h = {"Content-Type": "application/json"}
      if tok:
          h["Authorization"] = "Bearer " + tok
      req = urllib.request.Request(BASE + path, method=method, headers=h,
                                   data=None if body is None else json.dumps(body).encode())
      try:
          with urllib.request.urlopen(req, timeout=20) as r:
              raw = r.read()
              return json.loads(raw) if raw else None
      except urllib.error.HTTPError as e:   # NPM's error bodies carry no secrets
          sys.exit(f"{method} {path}: HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}")
  c = creds()
  tok = call("POST", "/tokens", {"identity": c["NPM_ADMIN_EMAIL"], "secret": c["NPM_ADMIN_PASSWORD"]})["token"]
  del c
  KEYS = ("id", "enabled", "domain_names", "forward_scheme", "forward_host", "forward_port", "access_list_id",
          "certificate_id", "ssl_forced", "caching_enabled", "block_exploits", "allow_websocket_upgrade", "advanced_config")
  summary = lambda h: {**{k: h.get(k) for k in KEYS}, "locations": len(h.get("locations") or [])}
  act = sys.argv[1]
  if act == "export":          # backup of every proxy host and access list (redirect to a mode-600 file)
      print(json.dumps({"proxy_hosts": call("GET", "/nginx/proxy-hosts", tok=tok),
                        "access_lists": call("GET", "/nginx/access-lists?expand=clients", tok=tok)}, indent=1))
  elif act == "find":          # host count, and any host already using the name
      hosts = call("GET", "/nginx/proxy-hosts", tok=tok)
      print("hosts:", len(hosts))
      for h in hosts:
          if any(d.startswith("recommender.") for d in h["domain_names"]):
              print(json.dumps(summary(h)))
  elif act == "acl":           # access list 1: name, users (count only), client rules
      a = call("GET", "/nginx/access-lists/1?expand=clients,items", tok=tok)
      print(json.dumps({"id": a["id"], "name": a["name"], "satisfy_any": a.get("satisfy_any"),
                        "pass_auth": a.get("pass_auth"), "users": len(a.get("items") or []),
                        "clients": [[x["directive"], x["address"]] for x in a.get("clients") or []]}))
  elif act == "default-site":
      print(call("GET", "/settings/default-site", tok=tok).get("value"))
  elif act == "create":
      body = {"domain_names": [NAME], "forward_scheme": "http", "forward_host": "media_plex-recommender-console",
              "forward_port": 8080, "access_list_id": 1, "certificate_id": 0, "ssl_forced": False,
              "caching_enabled": False, "block_exploits": True, "allow_websocket_upgrade": False,
              "http2_support": False, "hsts_enabled": False, "hsts_subdomains": False,
              "advanced_config": "", "locations": [], "meta": {}}
      print(json.dumps(summary(call("POST", "/nginx/proxy-hosts", body, tok=tok))))
  elif act in ("disable", "enable"):
      call("POST", f"/nginx/proxy-hosts/{int(sys.argv[2])}/{act}", tok=tok); print(act, "ok")
  elif act == "delete":
      call("DELETE", f"/nginx/proxy-hosts/{int(sys.argv[2])}", tok=tok); print("deleted")
  else:
      sys.exit("unknown action")
  ```
- Pages show viewer names (friendly names), masked Discord IDs and titles. Read them on screen. Don't save screenshots into a repo, the ops log or a commit; if the owner shares one to debug, it stays out of files. No Discord ID, Plex user ID, WAN or tailnet IP goes into any file.
- In table cells, `\|` is Markdown escaping for a plain `|`.

---

## 0. Timing

All times America/Chicago.

| When | What |
|---|---|
| Any day, **09:00–21:00**, outside **Sun 18:00 – Mon 14:00** (the freeze covers NPM changes too, plan §5), at least 30 min after the last console or engine deploy and not while any T9/T17/T22 step is running | Steps 1–9. The owner needs to be available with the phone (home Wi-Fi, then cellular) for steps 5–7, and at a desktop browser for step 8 |
| Expected: after runbook-T17 §3.4 and §4 are verified (path A, Thu 3 or Fri 4 Dec), so the same afternoon after a pause, or Sat 5 / Sun 6 Dec before 18:00, or from Mon 7 Dec 14:00 | |
| Sun 18:00 – Mon 14:00 | Nothing from this runbook except RB-1 (disable the host) if step 7 or later finds exposure; that's an emergency rollback, still with the owner's OK |

Kometa (03:15/15:15) and the Monday run are unaffected by an NPM change; the only shared component is NPM itself, which also fronts remote Plex/Jellyfin streams (P12).

---

## 1. Preconditions

Each check is read-only. If one fails, stop.

| # | Must be true | Check (host) | Expected |
|---|---|---|---|
| P1 | The console runs the image with the T23–T26 pages (`3418a24`) | nuc8-1: `docker service inspect media_plex-recommender-console --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'` | `plex-recommender:3418a24`. If `plex-recommender:923d3f4`: steps 1–7 only, see "Order" above |
| P2 | No deploy of either service is in progress or planned for this window, and no T17 throwaway container is running | nuc8-1: `docker service inspect --format '{{.Spec.Name}} {{if .UpdateStatus}}{{.UpdateStatus.State}}{{else}}none{{end}}' media_plex-recommender media_plex-recommender-console`; nuc8-2: `docker ps --format '{{.Image}} {{.Names}}' \| grep plex-recommender`; owner/main session confirm | both `completed` or `none`; exactly two containers (the two services); confirmed |
| P3 | Outside the freeze, inside §0's window | any: `TZ=America/Chicago date '+%a %d %b %H:%M'` | not Sun ≥ 18:00, not Mon < 14:00; 09:00–21:00 |
| P4 | The console is healthy on the overlay | nuc8-1: `docker run --rm --network smarthomeserver busybox wget -qO- http://media_plex-recommender-console:8080/healthz \| head -c 300; echo` and Kuma "Plex recommender console" | a JSON body with `"status": "ok"`; Kuma green. A 503 is a data condition (read the body), not a blocker for T27, but note it |
| P5 | The live config allows the NPM name | nuc8-2: `docker exec "$CCID" python -c 'from recommender.config import load_config; print(load_config("/data/config.yaml").console.allowed_hosts)'` | the list contains `recommender.swarm.localdomain` and `media_plex-recommender-console` (it was set in T9 step 4). If the NPM name is missing, step 2 applies. Prints host names only |
| P6 | Both AdGuards already resolve the name to NPM (the wildcard), so no DNS change is needed | workstation (on the LAN): `for v in 192.168.0.253 192.168.0.254; do dig +short @$v recommender.swarm.localdomain; done; getent hosts recommender.swarm.localdomain` | three times nuc8-1's LAN address (`*.swarm.localdomain` rewrite, networking.md). This is a local rewrite, not an upstream lookup, so the DNS-probing gotcha doesn't apply |
| P7 | No proxy host (or leftover config) already uses the name | workstation: `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - find'" < /tmp/t27/npm_t27.py`; nuc8-1: `docker exec $NPM grep -rl 'recommender' /data/nginx/proxy_host/` (in a `bash -s` block with the NPM setup) | `hosts: <n>` and no host line; grep prints nothing (gotcha: soft-deleted hosts can leave a live `.conf`) |
| P8 | Access list 1 is what the docs say: LAN + local Docker bridge, no users, ends in deny | workstation: `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - acl'" < /tmp/t27/npm_t27.py` | `"name": "LAN"`, `"users": 0`, `allow` for the LAN /24 and the Docker bridge range, nothing broader. **It must not allow `10.0.1.0/24`** (the overlay: tunnel traffic arrives from cloudflared there, and `real_ip` is trusted from it) or `all`/`0.0.0.0/0`. Private ranges only, fine to read on screen |
| P9 | The direct-path guard is in place (it closes the WAN 80/443 forward for every host except plex/jellyfin) | nuc8-1: `docker exec $NPM grep -n 'npm_block_direct' /data/nginx/custom/server_proxy.conf /data/nginx/custom/http_top.conf` | the `map`/`geo` in `http_top.conf` and `if ($npm_block_direct) { return 444; }` in `server_proxy.conf` (ops-log 2026-10-26) |
| P10 | NPM is healthy | nuc8-1: `docker exec $NPM nginx -t 2>&1 \| tail -1`; Kuma "NGINX Proxy Manager" | `test is successful`; green |
| P11 | The smarthomeserver checkout on the workstation is clean and current (step 9 commits to it) | workstation: `git -C ../smarthomeserver fetch -q && git -C ../smarthomeserver status -sb` | up to date, no local changes |
| P12 | Nobody is streaming remotely through NPM, or the owner accepts a graceful nginx reload during a stream | Tautulli activity (UI), or HA `sensor.tautulli_watching` (AGENTS.md cheat sheet; token read inline, never printed) | `0`, or the owner's OK. NPM reloads gracefully (old workers finish their connections), so a stream shouldn't drop; this is caution, per AGENTS rule 5 |
| P13 | NPM's default site for unknown Hosts is known (it's the expected answer in 1.3 and 5.4) | workstation: `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - default-site'" < /tmp/t27/npm_t27.py` | `congratulations`, `404`, `444`, `html` or `redirect`. Write it down |

---

## 2. Backups (before any change)

| What | Command (host) | Verify |
|---|---|---|
| B1 Every NPM proxy host and access list, as JSON (the precedent is `~/npm-backup/npm-deleted-hosts-2026-11-28.json`) | workstation: `ssh nuc8-1 "bash -c 'umask 077; mkdir -p ~/npm-backup; cd ~/smarthomeserver && python3 - export > ~/npm-backup/npm-<D>-pre-recommender.json'" < /tmp/t27/npm_t27.py` | nuc8-1: `stat -c '%a %s' ~/npm-backup/npm-<D>-pre-recommender.json` gives `600` and a non-zero size; `python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(len(d["proxy_hosts"]), len(d["access_lists"]))' ~/npm-backup/npm-<D>-pre-recommender.json` equals P7's host count. Don't `cat` it (advanced configs could hold anything) |
| B2 The rendered config list (the "before" for step 4's diff) | nuc8-1: `docker exec $NPM ls /data/nginx/proxy_host/ > ~/t27-npm-confs-before.txt` | file written, one line per host conf |
| B3 NPM's DB: the nightly dump covers it (backups.md: `/servarrData` chain), and this change is additive through the API, so no hand DB edit and no extra copy | nuc8-1: `ls -l /servarrData/_dbdump/ \| grep -iE 'npm\|nginx'` (name: To confirm C3) | a dump from last night |
| B4 nuc8-2 `config.yaml`, **only if step 2 runs** | nuc8-2: `cp -p /servarrData/plex-recommender/config.yaml ~/backups/plex-recommender-config-<D>-pre-t27.yaml` | `cmp` with the live file: identical |

No Kuma, `.env` or `media.yaml` change in this task, so nothing else to back up.

---

## 3. Steps

### Step 1: The NPM → console hop works before NPM is touched (read-only)

The console's `TrustedHostMiddleware` answers only to Host names in `console.allowed_hosts`. Check that hop now, over the same overlay NPM will use (busybox `wget`: musl, so Swarm DNS works; T9 step 7.2 used the same path).

nuc8-1:
```bash
ssh nuc8-1 bash -s <<'EOF'
echo "--- 1.1 NPM name as Host (expect the JSON body)"
docker run --rm --network smarthomeserver busybox wget -qO- --header 'Host: recommender.swarm.localdomain' \
  http://media_plex-recommender-console:8080/healthz | head -c 200; echo
echo "--- 1.2 made-up Host (expect: server returned error: HTTP/1.1 400 Bad Request)"
docker run --rm --network smarthomeserver busybox wget -qO- --header 'Host: evil.example' \
  http://media_plex-recommender-console:8080/healthz 2>&1 | tail -1
EOF
```
1.3 Baseline from the LAN before the host exists (workstation): `curl -sS -o /dev/null -w '%{http_code}\n' http://recommender.swarm.localdomain/` gives NPM's default-site answer from P13 (for example `404`, or `000` for `444`), and `curl -sS http://recommender.swarm.localdomain/ | grep -c 'Recommender console'` gives `0`.

**Expected:** 1.1 the JSON body (`"status"` …); 1.2 `HTTP/1.1 400`; 1.3 default site, not the console. If 1.1 gives 400, the NPM name is missing from `allowed_hosts`: do step 2. If 1.1 can't connect, stop (the console isn't reachable on the overlay; P4).

### Step 2 (only if P5 or 1.1 shows the NPM name missing): add it to `console.allowed_hosts` **[OWNER OK]**

Skip this step if 1.1 returned the JSON body. Not in the freeze, and not while a deploy runs (P2). It restarts the console (about 20 s; CSRF tokens reset, so open pages need a reload; DMs and pollers resume on their own).

1. B4 first.
2. nuc8-2: in `/servarrData/plex-recommender/config.yaml`, under `console: allowed_hosts:`, add `- recommender.swarm.localdomain` (keep `media_plex-recommender-console`, `localhost`, `127.0.0.1`). Edit an existing `console:` block; never add a second one (duplicate YAML keys keep only the last).
3. Validate with the image both services run (after T17 they share `<CSHA>`; the engine also reads this file at its next start, so a YAML error would cost a Monday run). nuc8-2:
   ```bash
   CSHA=<console tag>
   docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data:ro --entrypoint python \
     "plex-recommender:$CSHA" -c 'from recommender.config import load_config; c = load_config("/data/config.yaml"); print("OK", c.console.allowed_hosts, "dry_run=%s" % c.dry_run)'; echo "exit=$?"
   ```
   If the engine runs a different tag (`docker service inspect media_plex-recommender --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'` on nuc8-1), run the same check with that tag too. Expected: `exit=0`, the four host names, `dry_run=False`. A pydantic error can echo a config value (possibly an ID): read it on screen only.
4. `diff ~/backups/plex-recommender-config-<D>-pre-t27.yaml /servarrData/plex-recommender/config.yaml` shows only the one added line. Don't paste it anywhere.
5. nuc8-1: `docker service update --force media_plex-recommender-console`.

**Verify:** `docker service ps media_plex-recommender-console` shows a new task Running and the old one `Shutdown` (not `Failed`); step 1.1 now returns the JSON body and 1.2 still `400`; P4 again (`/healthz` 200); Kuma stays green (a 20 s restart fits in one 60 s heartbeat). The engine isn't touched (`--force` targets the console only).

**Rollback of this step:** `cp -p ~/backups/plex-recommender-config-<D>-pre-t27.yaml /servarrData/plex-recommender/config.yaml`, validate as in 3, force-update the console.

### Step 3: Create the NPM proxy host **[OWNER OK]** (O5: the owner approves the host settings)

Settings (D3 (b): LAN access list only, no basic auth):

| Field | Value | Why |
|---|---|---|
| Domain names | `recommender.swarm.localdomain` | the AdGuard wildcard already points it at NPM |
| Scheme / Forward host / Port | `http` / `media_plex-recommender-console` / `8080` | Swarm service name: a stable service VIP across task restarts |
| Access list | **1 "LAN"** | LAN + local Docker bridge; tailnet clients arrive SNATed to nuc8-2's LAN address |
| Basic auth | none (the access list has no users, P8) | D3 (b) |
| Cache Assets | **off** | NPM renders asset caching as a separate regex `location` for `*.css`/`*.js`/images that takes precedence over `location /`, where the access rules live; with it on, static files may be served without the access list (C5). Nothing needs caching here |
| Block Common Exploits | on | the house default; the console's query strings are numbers and a `widen=week` flag |
| Websockets | off | the console uses none |
| SSL | none (no certificate, no Force SSL, no HSTS, no HTTP/2) | `.localdomain` can't get a public cert; same as the other `*.swarm.localdomain` hosts. The CSRF Origin check compares `http://recommender.swarm.localdomain` with the Host, so plain HTTP is consistent |
| Advanced / custom locations | empty | `server_proxy.conf` (real IP + direct-path guard) is included in every host automatically; never add `real_ip` per host (gotcha) |

**Either** (a) the owner creates it in the NPM UI (admin on nuc8-1 port 81, LAN only: Hosts → Proxy Hosts → Add Proxy Host, the values above; SSL tab untouched), **or** (b) the main session creates it through the API:

```bash
ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - create'" < /tmp/t27/npm_t27.py
```
Expected (b): one JSON line with an `id` (that's `<ID>`), `"enabled": 1` (or `true`), `forward_host` `media_plex-recommender-console`, `forward_port` 8080, `access_list_id` 1, `certificate_id` 0, `caching_enabled` false/0, `block_exploits` true/1, `advanced_config` "", `locations` 0. If the API answers 400 with a schema error, use (a) instead; don't retry with guessed fields. After (a), run the helper's `find` to get `<ID>` and the same summary.

NPM writes `/data/nginx/proxy_host/<ID>.conf`, runs `nginx -t`, and reloads. If its test fails, NPM marks the host offline and nginx keeps the old config.

### Step 4: Verify the NPM side (read-only)

nuc8-1 (fill `<ID>`):
```bash
ssh nuc8-1 bash -s <<'EOF'
ID=<ID>
NPM=$(docker ps -q -f label=com.docker.swarm.service.name=tier1_nginx-proxy-manager)
f=/data/nginx/proxy_host/$ID.conf
echo "--- rendered host"; docker exec $NPM grep -nE 'server_name|listen|location|allow|deny|auth_basic|satisfy|include|proxy_pass|set \$server|set \$port' $f
echo "--- Host forwarding in the shared proxy include"; docker exec $NPM grep -n 'proxy_set_header Host' /etc/nginx/conf.d/include/proxy.conf
echo "--- nginx -t"; docker exec $NPM nginx -t 2>&1 | tail -1
echo "--- conf files added"; docker exec $NPM ls /data/nginx/proxy_host/ | diff ~/t27-npm-confs-before.txt - ; true
EOF
```
**Expected:**
- `server_name recommender.swarm.localdomain;`, `listen 80;` only (no `listen 443`, no certificate lines).
- Exactly **one** `location` line, `location / {`. A `location ~* ^.*\.(css|js|…)` line means Cache Assets is on: turn it off (UI, or RB-1/recreate) before continuing.
- Inside `location /`: the access list's `allow` lines followed by `deny all;`, no `auth_basic`, and `satisfy all` (or no `satisfy` line). The exact rendering varies by NPM version (C6): what matters is allow-LAN, deny-all, no auth.
- `set $server "media_plex-recommender-console";`, `set $port 8080;`, and `include /data/nginx/custom/server_proxy[.]conf;`.
- `proxy_set_header Host $host;` in `proxy.conf` (NPM's stock include: the original Host is forwarded, which the console's allowlist and CSRF check rely on).
- `test is successful`; the diff adds exactly one line, `> <ID>.conf`.

### Step 5: From the LAN (read-only)

Workstation (on the home LAN, using AdGuard, P6):
```bash
H=recommender.swarm.localdomain
echo "5.1 page";      curl -sS -o /dev/null -w '%{http_code} %{time_total}s\n' http://$H/
echo "5.1b console";  curl -sS http://$H/ | grep -c 'Recommender console'
echo "5.2 healthz";   curl -sS -o /dev/null -w '%{http_code}\n' http://$H/healthz
echo "5.3 headers";   curl -sSI http://$H/static/graph.css | grep -iE '^(HTTP|content-type|content-security-policy|x-frame-options|x-content-type-options|referrer-policy)'
echo "5.4 Host forwarded as-is (CSRF probe; refused by middleware before any route, changes nothing)"
curl -sS -X POST -H "Origin: http://$H" -H 'Content-Type: application/json' -d '{}' -w '  [%{http_code}]\n' http://$H/t27-host-probe
echo "5.5 unknown name via NPM"; curl -sS -o /dev/null -w '%{http_code}\n' -H 'Host: t27-made-up.swarm.localdomain' http://$H/
curl -sS -H 'Host: t27-made-up.swarm.localdomain' http://$H/ | grep -c 'Recommender console'
```
**Expected:**
- 5.1 `200` in well under 2 s (M1.3); 5.1b `1` or more.
- 5.2 `200` (a `503` is a data condition from `/healthz`; read the body with `curl -sS http://$H/healthz`; it doesn't block T27).
- 5.3 `200`, `content-type: text/css`, and the console's headers: `content-security-policy: default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`, `x-frame-options: DENY`, `x-content-type-options: nosniff`, `referrer-policy: same-origin`. This also shows static files go through the same `location /` (with the access list).
- 5.4 `forbidden: missing CSRF token  [403]`. That proves the console saw Host = `recommender.swarm.localdomain` (it compares the Origin with the Host it received). `forbidden: cross-origin request` would mean NPM rewrote the Host (for example to the service name, which the allowlist also accepts, so 5.1's 200 alone doesn't prove the Host is forwarded). The middleware refuses before routing, so nothing is written.
- 5.5 NPM's default-site answer from P13 and `0`: a name NPM doesn't know never reaches the console.
- **Why there's no "made-up Host → 400" through NPM:** NPM routes by Host, so a made-up Host never reaches this proxy host (5.5). The console's own 400 is checked on the NPM → console hop, which is where a rebinding Host would arrive: step 1.2 (`HTTP/1.1 400`). Re-run 1.2 now to record it after the change.

5.6 NPM saw the LAN client (nuc8-1): `docker exec $NPM tail -n 8 /data/logs/proxy-host-<ID>_access.log` (in a `bash -s` block with the setup). Expected: the requests above with status 200/403 and `[Client <workstation LAN address>]`. Read on screen.

5.7 Owner: the phone **on home Wi-Fi** opens `http://recommender.swarm.localdomain/`: the home page loads, styled.

### Step 6: Over Tailscale on the owner's phone

6a. Split DNS check (owner, read-only): Tailscale admin console → DNS → Nameservers. Is there a split DNS entry for `swarm.localdomain` → the two AdGuard VIPs (tailscale/README step 5)? On the phone: Tailscale app → settings → "Use Tailscale DNS settings" is on.

6b. **Only if the split DNS entry is missing: add it [OWNER OK]** (owner, admin console → DNS → Add nameserver → Custom: first VIP, "Restrict to domain" `swarm.localdomain`; then the second VIP for the same domain). Tailnet-wide, but only for `swarm.localdomain`: no other name changes. Rollback: delete the two entries (RB-3).

6c. Phone test (owner): Wi-Fi **off**, cellular, Tailscale **on**. Open `http://recommender.swarm.localdomain/`. Expected: the home page loads, styled. Then open `/picks` and one why page.
- If the name doesn't resolve: re-check 6a, toggle Tailscale off/on, and check Android Private DNS (a fixed provider there can bypass the tailnet's DNS; "Automatic" or "Off" lets Tailscale's DNS work). gotchas "Tailscale: can't reach home" covers the routing side.
- If it resolves but gets `403 Forbidden` from NPM: the request didn't arrive from a LAN address, i.e. the subnet router isn't SNATing. Stop and look (don't widen the access list to the tailnet range without the owner deciding; that would be a change to access list 1 for every LAN-only host).

6d. NPM saw the phone through the subnet router (nuc8-1): `docker exec $NPM tail -n 5 /data/logs/proxy-host-<ID>_access.log`. Expected: the phone's requests with status 200 and `[Client 192.168.0.26]` (nuc8-2's LAN address, AGENTS.md): the SNAT documented in `tailscale/README.md`, now verified for NPM's access list. Read on screen; record only "via nuc8-2 SNAT" in the log.

### Step 7: O6, outside check (read-only)

LAN tests prove nothing about WAN exposure (networking.md, gotchas: hairpin NAT). The outside vantage point is the Fly Kuma machine, whose real IP shows in NPM's logs.

7a. **From Fly, the direct WAN path with the console's Host.** The WAN forwards 80/443 to NPM (for Plex/Jellyfin), so this is the path that matters. The probe resolves `plex.whatasave.space` (a DNS-only record, i.e. the house's WAN address) inside the Fly machine and prints status codes only, never the address. Save as `/tmp/t27/outside_probe.js` on the workstation (scratch):
```js
// T27 O6 probe, run on the Fly Kuma machine. Prints status codes only, never addresses.
const dns = require("dns"), http = require("http"), https = require("https");
const NAME = "recommender.swarm.localdomain";
const exposed = (b) => /Recommender console|"schema"/.test(b);
function probe(mod, label, opts) {
  const req = mod.get({ timeout: 10000, ...opts }, (res) => {
    let body = "";
    res.on("data", (c) => { if (body.length < 8192) body += c; });
    res.on("end", () => console.log(label, "HTTP", res.statusCode, exposed(body) ? "CONSOLE CONTENT: EXPOSED" : "not the console"));
  });
  req.on("timeout", () => req.destroy(Object.assign(new Error("timeout"), { code: "TIMEOUT" })));
  req.on("error", (e) => console.log(label, "no HTTP response:", e.code || "error"));
}
dns.lookup("plex.whatasave.space", { family: 4 }, (err, addr) => {
  if (err) return console.log("lookup failed:", err.code);
  probe(https, "control  https plex /identity", { host: addr, port: 443, path: "/identity", servername: "plex.whatasave.space", headers: { Host: "plex.whatasave.space" }, rejectUnauthorized: false });
  probe(http,  "console  http  :80  /       ", { host: addr, port: 80, path: "/", headers: { Host: NAME } });
  probe(http,  "console  http  :80  /healthz", { host: addr, port: 80, path: "/healthz", headers: { Host: NAME } });
  probe(https, "console  https :443 /       ", { host: addr, port: 443, path: "/", servername: NAME, headers: { Host: NAME }, rejectUnauthorized: false });
});
```
Run it (workstation):
```bash
B64=$(base64 -w0 /tmp/t27/outside_probe.js)
flyctl ssh console --app dlin-uptime-kuma -C "sh -c 'echo $B64 | base64 -d > /tmp/t27probe.js && node /tmp/t27probe.js; rm -f /tmp/t27probe.js'"
```
**Expected:**
- `control … HTTP 200 not the console` (the path from Fly works; Kuma's Plex monitor uses it every minute). If the control fails, the result below proves nothing: stop and find out why.
- Both `:80` lines: `no HTTP response: ECONNRESET` (nginx `444` from the direct-path guard, which closes without a reply) or `HTTP 403 not the console` (the LAN access list). Either means unreachable; `444` is the expected one (P9). A `403` means the guard didn't fire: still safe, but note it and check the guard's `map` (open item).
- `https :443`: a TLS failure, or the default site's answer with `not the console` (no 443 server exists for this name).
- **Any `CONSOLE CONTENT: EXPOSED` or a `200` on a `console` line: do RB-1 at once (with the owner's OK), then investigate (P8, P9, step 4).**

7b. NPM saw Fly and refused it (nuc8-1): `docker exec $NPM tail -n 5 /data/logs/proxy-host-<ID>_access.log`. Expected: the two `:80` requests with status `444` (or `403`) from a non-LAN client. Read on screen only (Fly's public address is in the line; don't paste it).

7c. The phone on cellular with Tailscale **off** (owner): `http://recommender.swarm.localdomain/` doesn't resolve ("site can't be reached"). This only shows the name isn't public; 7a is the real check.

7d. Cloudflare (owner, read-only): Zero Trust → Networks → Tunnels → Public Hostnames has no entry pointing at the console or at `recommender.*` (none is added by this task; the tunnel only serves its listed hostnames).

### Step 8: Browser checks of the new pages (owner, desktop and phone; read-only)

Desktop: a current Chrome or Firefox on the LAN, DevTools open on the **Console** tab (filter "Content Security Policy" / "Refused") and the **Network** tab (with "Disable cache"). Phone: over Tailscale (as 6c) or home Wi-Fi. On the phone, CSP violations are only visible with remote debugging (Android: USB debugging on, desktop Chrome → `chrome://inspect#devices` → inspect the tab); that's optional, because the CSP header is the same for both, but the visual checks below are not.

**Don't press Link, Unlink, "Keep unlinked" or "Let Seerr manage it again" on `/identity`** (each writes the identity map and sets a manual lock; M1.10). If the owner wants to fix a real link while there, that's a live change of its own, done knowingly; record it in the ops log as a count. "Find" (member search) is a read.

For every page: it loads in under 2 s (Network → Load, M1.3); no 4xx/5xx in Network (especially `/static/…`); no CSP message in Console; gaps show as text, never blank; on the phone it's readable without zooming and the nav fits (wide tables may scroll sideways).

| Page | Desktop | Phone | Look for |
|---|---|---|---|
| `/` | ☐ | ☐ | last 5 runs; nav to every page below |
| `/picks` | ☐ | ☐ | filters work; dry/preview runs marked "not live"; take a pick's id (`<rec>`) from a link for `/graph`, ideally one from run 1 or 3 (backfilled) and one native (7 Dec run, if it has happened) |
| `/picks/<rec>` (why page) | ☐ | ☐ | reasons with friendly names; gaps as messages; responders listed |
| `/feedback` | ☐ | ☐ | weekly numbers (S2–S6): prompts, answers, "No DM" count; DM drop reasons are logs-only (open owner decision from T26) |
| `/identity` | ☐ | ☐ | coverage line ("linked X of Y"), last Seerr sync, "Needs your attention" list (Not me flags); Discord IDs **masked**; one Find with the first letters of the owner's own Discord name returns results (proves the bot's member search works through the console); no full Discord ID anywhere on the page |
| `/scoreboard` | ☐ | ☐ | rates by overall/library/source/new-release with counts; "too few to read" under 10; pending dates; disk use by tag against 2.5 TB |
| `/taste` | ☐ | ☐ | top seeds and genres; exclusions explained |
| `/graph?rec=<rec>` | ☐ | ☐ | **the T24 check:** the graph draws (nodes and edges, not "The graph library didn't load." or "couldn't be loaded"); DevTools Console shows **no** "Refused to apply inline style" / "Refused to execute inline script" / "Refused to load" messages; Network shows `cytoscape.min.js`, `dagre.min.js`, `cytoscape-dagre.js`, `graph.js`, `graph.css` and `/api/graph?rec=…` all 200 from this host (nothing from a CDN); tapping a pick node opens its why page; on the phone, pinch-zoom and pan work |
| `/graph?rec=<rec>&widen=week` | ☐ | ☐ | the week view draws; a "Trimmed to stay readable" note if capped; `feeds` edges (dashed) where a pick fed a later seed |
| `/graph?run=<run>` | ☐ | | the run view draws, or "Nothing to show" for a run with no picks |
| `/graph` (no parameters) | ☐ | | `400 pass rec or run` (expected, not a bug) |

If the graph doesn't draw or a CSP message appears: note the exact message (no screenshots with names into files), leave the host up (it's not an exposure problem), and open a code fix (`static/graph.css`/`graph.js`), which goes through the normal done gate and a console deploy later.

### Step 9: Docs and ops log (smarthomeserver; repo files only, no live change)

One commit on `main` (AGENTS rules 4 and §"After any change": the current-state docs change in the same commit as the log entry). See §6.

---

## 4. Verification summary (the T27 "done when")

| Criterion | Evidence |
|---|---|
| NPM host `recommender.swarm.localdomain` → `media_plex-recommender-console:8080` | step 3 output, step 4 rendered conf |
| Access list LAN only, no basic auth | P8 (list contents), step 4 (allow…/deny all, no `auth_basic`), Cache Assets off (one `location`) |
| Loads from the LAN | 5.1–5.3, 5.7 |
| Loads over Tailscale on the owner's phone, split DNS checked | 6a/6b, 6c, 6d (`[Client` nuc8-2) |
| O6: unreachable from outside | 7a (control 200; console lines 444/403/TLS failure, never console content), 7b log, 7c, 7d |
| NPM forwards the original Host | 4 (`proxy_set_header Host $host`), 5.4 (`missing CSRF token`, not `cross-origin`) |
| Through NPM 200; a made-up Host 400 | 5.1 (200); 1.2 re-run after the change (400 on the NPM → console hop); 5.5 (a made-up name via NPM never reaches the console) |
| `console.allowed_hosts` includes the NPM name | P5, 1.1 (and step 2 if it was needed) |
| Accepted risk R17 recorded in the docs | §6: `open-items.md` "Accepted risks", `services.md` row, `media.md` |
| Docs updated in the same commit | §6, one smarthomeserver commit with the ops-log entry |
| T24 note: `/graph` in a real browser, no CSP violations | step 8, desktop (DevTools) and phone |

---

## 5. Rollback

**RB-1: disable the host (fast, reversible).** Use it at once if 7a finds console content or a 200 from outside, or if something in steps 4–6 is wrong and not quickly fixable. **[OWNER OK]** (in an exposure case, ask and recommend doing it immediately; it's allowed in the freeze as an emergency rollback).
- `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - disable <ID>'" < /tmp/t27/npm_t27.py` (or the UI toggle).
- Verify: 5.1 gives the default-site answer and 5.1b `0`; 7a's console lines show `not the console`. `enable <ID>` brings it back after the fix.

**RB-2: delete the host** (the owner calls it off, or it must be recreated with different settings). **[OWNER OK]**
1. `ssh nuc8-1 "bash -c 'cd ~/smarthomeserver && python3 - delete <ID>'" < /tmp/t27/npm_t27.py` (or the UI).
2. Gotcha "soft-deleted NPM hosts can leave live configs": nuc8-1 `docker exec $NPM ls /data/nginx/proxy_host/ | diff ~/t27-npm-confs-before.txt -` must show no difference. If `<ID>.conf` is still there: `docker exec $NPM mv /data/nginx/proxy_host/<ID>.conf /data/nginx/proxy_host/<ID>.conf.removed-<D>` (nginx only includes `*.conf`), then `docker exec $NPM nginx -t && docker exec $NPM nginx -s reload`.
3. Verify: 5.1 gives the default-site answer, 5.1b `0`; `find` shows no `recommender.` host; Kuma "NGINX Proxy Manager" green.
4. B1 (`~/npm-backup/npm-<D>-pre-recommender.json`) is the reference for "what NPM looked like before"; nothing else was changed, so there's nothing to restore.

**RB-3: remove the split DNS entry** (only if 6b added it and the owner doesn't want it): admin console → DNS → delete the two `swarm.localdomain` nameserver entries. Effect: tailnet devices can no longer resolve `*.swarm.localdomain` (as before T27). No other name is affected.

**RB-4: undo step 2** (if it ran and must be undone): see step 2's rollback. Removing the NPM name from `allowed_hosts` makes the console answer 400 through NPM, which is itself a way to shut the console off behind NPM without touching NPM.

The kill switch from T9 (`docker service scale media_plex-recommender-console=0`) also takes the console off NPM (NPM then returns 502), but it stops DMs and the pollers too; prefer RB-1 for an access problem.

---

## 6. Docs and log

**smarthomeserver**, one commit after step 8 (or after step 7, with step 8's line filled in later, if the console isn't on `3418a24` yet; then T27 stays open):

| File | Change |
|---|---|
| `docs/services.md` | `media_plex-recommender-console` row (added by T9): URL `recommender.swarm.localdomain` (LAN ACL, no login; accepted risk, see open-items) instead of "none until T27". Bump `last_verified` |
| `docs/media.md` | twosclub section, console paragraph (from T9): "Console: `http://recommender.swarm.localdomain` (LAN and Tailscale only; NPM host `<ID>`, access list 1, no login by decision; anyone on the LAN or tailnet can open it). Pages: picks and why, graph, scoreboard, taste, feedback, identity. Only the identity map (and later rules and the feedback switch) can be changed there; changes are timestamped. The console answers only to the Host names in `console.allowed_hosts` (nuc8-2 `config.yaml`): a new name for it must be added there, or it answers 400." Bump `last_verified` |
| `docs/open-items.md` | **Accepted risks:** add "plex-recommender console has no login (2026-11-30, owner decision D3 (b)): any LAN or tailnet device can open `recommender.swarm.localdomain`, see viewer names, and change the identity map (later also rules). Guarded by the LAN access list (verified unreachable from outside, `<date>`), CSRF and a Host allowlist against other web pages, and timestamps on every change." **Remove** the T9 item "plex-recommender console: NPM host and LAN check (T27)" if it's there. If 7a showed `403` instead of `444`, add a P2 item "direct-path guard didn't fire for recommender.swarm.localdomain". Bump `last_verified` |
| `docs/networking.md` | Only what changed (no new access list): in "Remote access: Tailscale", one line: "Split DNS `swarm.localdomain` → the two AdGuard VIPs is set (`<since/added date>`), so `*.swarm.localdomain` names work over Tailscale; tailnet clients pass access list 1 because the subnet router SNATs them to nuc8-2's LAN address (verified `<date>` with the recommender console)." The plan noted this as untested, so it's a new verified fact worth keeping in the current-state doc. Bump `last_verified`. Optionally `tailscale/README.md` step 5: "set (`<date>`)" |
| `ops-log.md` | the entry below, at the top |

`docs/monitoring.md` doesn't change: Kuma keeps checking the console on the overlay (`media_plex-recommender-console:8080/healthz`). An NPM-path monitor isn't worth it: heartbeat-pusher can't set a Host header, and NPM has its own monitor.

**Draft ops-log entry** (fill the `<…>`; no IPs, Discord or Plex IDs, or viewer names):
```markdown
## 2026-12-<dd> — media: plex-recommender console on recommender.swarm.localdomain (LAN + Tailscale only)

- NPM proxy host id <ID>: `recommender.swarm.localdomain` → `http://media_plex-recommender-console:8080`, access list 1 (LAN), no basic auth (owner decision D3 (b); accepted risk recorded in open-items), no SSL, Cache Assets off (NPM's asset location would sit outside the access rules), Block Common Exploits on, no websockets. Created via <NPM UI | API> at <HH:MM> CST, owner OK. No DNS change (AdGuard wildcard), no Cloudflare hostname. Backup: `~/npm-backup/npm-<D>-pre-recommender.json` (nuc8-1).
- Verified from the LAN: 200 in <t> s; CSP/frame/nosniff/referrer headers present; NPM forwards the original Host (a POST with the console's Origin was refused for "missing CSRF token", not "cross-origin"); a made-up Host gets 400 on the NPM → console hop; an unknown name via NPM gets NPM's default site. Rendered conf: one `location /`, access rules end in `deny all`, `server_proxy.conf` included, `nginx -t` OK.
- Console config: `console.allowed_hosts` already had the NPM name <| was missing: added, validated with both images, console force-updated at <HH:MM> CST (backup `~/backups/plex-recommender-config-<D>-pre-t27.yaml`)>. Engine untouched.
- Tailscale: split DNS `swarm.localdomain` → the AdGuard VIPs <was already set | added (owner OK)>. The owner's phone on cellular over Tailscale loads the console; NPM saw it from nuc8-2's LAN address (subnet router SNAT), so tailnet clients pass access list 1 (first verified here).
- Outside (O6), from Fly Kuma: control `plex.whatasave.space/identity` 200; the WAN path with Host `recommender.swarm.localdomain` on :80 <closed without a reply (444, direct-path guard) | 403 (access list; guard didn't fire, see open-items)>, :443 <TLS failure | NPM default site>; never console content. Phone on cellular without Tailscale: name doesn't resolve. No tunnel hostname for it.
- Browser check (desktop <browser>, phone <browser>): /, /picks, a why page, /feedback, /identity, /scoreboard, /taste, /graph (rec, widen=week, run) render; no CSP violations; the graph draws; <issues | none>.
- Rollback: disable or delete NPM host <ID> (check `proxy_host/<ID>.conf` is gone afterwards; gotcha).
- Open: <none | …>.
```

**This repo** (main session, a docs commit; no code): tick T27 in `tasks.md` once step 8 is done; update `docs/team/HANDOFF.md` (console reachable at `recommender.swarm.localdomain`, LAN/Tailscale). T40 later writes D3 into smarthomeserver `docs/decisions.md`.

---

## 7. Risks

| # | Risk on this homelab | Guard |
|---|---|---|
| R1 | **Internet exposure through the WAN 80/443 forward** (it exists for Plex/Jellyfin and lands on NPM's host ports; the 2026-10-26 SEV1 was exactly a LAN-only host reached from the WAN) | NPM in `mode: host` (real client IPs); access list 1 without the overlay range (P8); the direct-path guard (`444`, P9); no 443 server for the name; 7a from a real outside vantage point with a control request; RB-1 at once on any exposure |
| R2 | **Static files served outside the access list** (NPM's Cache Assets adds a regex `location` that takes precedence over `location /`, where the access rules are) | Cache Assets off (step 3); step 4 requires exactly one `location`; 5.3 fetches a static file through the same rules |
| R3 | **NPM rewrites the Host** and the console's allowlist and CSRF quietly stop meaning anything (the service name is allowlisted too, so a 200 alone hides it) | step 4 reads `proxy_set_header Host $host`; 5.4's CSRF probe proves the Host the console saw |
| R4 | **`allowed_hosts` lacks the NPM name**, so every page through NPM is 400 | P5 and 1.1 before NPM is touched; step 2 (validated with both images) only if needed |
| R5 | **A config edit (step 2) breaks the engine's next start** (shared `config.yaml`, strict validation; a YAML error costs a Monday run) | step 2 validates with the console's and the engine's tags before the restart; only the console restarts; B4 for rollback |
| R6 | **Leftover NPM configs** (soft-deleted hosts keep serving: tracearr, HA) | P7 grep before; RB-2 step 2 checks the conf directory after a delete |
| R7 | **NPM reload during streams** (NPM fronts remote Plex/Jellyfin) | the reload is graceful; P12 checks streams; NPM tests the config before reloading and marks a failing host offline instead |
| R8 | **Access list 1 widened by mistake** to make Tailscale work (it's shared by every LAN-only admin UI) | 6c says stop on 403 over Tailscale; no access list change is in this runbook; 6d verifies the SNAT path |
| R9 | **Split DNS sends tailnet DNS for `swarm.localdomain` to the VIPs**: when the house is down, those names fail over the tailnet (they'd fail anyway); a remote network that also uses 192.168.0.0/24 makes home unreachable (tailscale/README caveat) | scoped to `swarm.localdomain` only; RB-3; the caveat is already documented |
| R10 | **Accepted risk R17**: any LAN or tailnet device can open the console (viewer names; identity map changes) | owner decision D3 (b), recorded in open-items; CSRF on every POST, Host allowlist, `frame-ancestors 'none'`; no internet exposure (7a); changes are timestamped (identity `updated_at`/`source`) |
| R11 | **The browser check changes live data** (Link/Unlink/Release on `/identity` write the identity map and set a manual lock, which affects who gets DMs) | step 8 forbids pressing them; only GET pages and Find (a read) |
| R12 | **Viewer names or IDs leak** into the log, a commit or a screenshot | pages show masked Discord IDs; the runbook prints counts, statuses and host names only; screenshots stay out of files; the ops log has counts |
| R13 | **Secret leakage** (NPM admin credentials, `.env`) | the helper reads `.env` on nuc8-1 and prints neither credentials nor the token; B1 is mode 600 and never `cat`; no `docker-compose config` here |
| R14 | **Running alongside a deploy** (T9/T17/T22) muddies verification and could hit a console mid-restart | P2; §0 (30 min after a deploy, not during one) |
| R15 | **The freeze** (NPM changes are frozen Sun 18:00 – Mon 14:00 too) | P3; only RB-1 inside it, as an emergency rollback with the owner's OK |
| R16 | **NPM loses the upstream** after the console service is removed and recreated (new service VIP; nginx may keep the old address) | the service name resolves to a stable Swarm VIP across task restarts and image updates; only a `service rm` + recreate (T9 R-C) changes it: then `nginx -s reload` in NPM (operations.md post-deploy note). Worth one line in `media.md` if it happens |
| R17 | **nuc8-1 memory stalls** (gotcha) | nothing heavy runs on nuc8-1: an API call and one throwaway busybox container |

---

## To confirm

| # | Fact | Read-only command (host) |
|---|---|---|
| C1 | The console's image tag at run time (`3418a24` expected; `923d3f4` means step 8 waits) | nuc8-1: `docker service inspect media_plex-recommender-console --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'` |
| C2 | The NPM API helper works with this NPM (2.16.0): `.env` holds `NPM_ADMIN_EMAIL`/`NPM_ADMIN_PASSWORD` (possibly quoted; the helper strips quotes) and the token call succeeds | nuc8-1: `grep -cE '^NPM_ADMIN_(EMAIL\|PASSWORD)=.' ~/smarthomeserver/.env` gives `2`; then the helper's `find` (prints a host count, no secrets) |
| C3 | The name of NPM's nightly DB dump in `_dbdump` (B3) | nuc8-1: `ls -l /servarrData/_dbdump/ \| grep -iE 'npm\|nginx'` |
| C4 | NPM's default site setting (expected answer for 1.3 and 5.5) | P13 (`default-site`) |
| C5 | That NPM 2.16's Cache Assets location sits outside the access rules (the reason it's off; moot as long as it's off) | after step 3, only if curious: the template in the image, nuc8-1: `docker exec $NPM sh -c 'grep -rn "assets.conf\|_access.conf" /app/templates/proxy_host.conf'` (path may differ) |
| C6 | How NPM 2.16 renders an access list without users (`allow`/`deny` lines inline, or `satisfy` lines), for step 4's expected output | step 4 itself; compare with an existing LAN-ACL host, nuc8-1: `docker exec $NPM grep -nE 'allow\|deny\|satisfy\|auth_basic' /data/nginx/proxy_host/<id of sonarr.swarm.localdomain>.conf` |
| C7 | Access list 1's clients (LAN /24 + Docker bridge, no overlay, no `all`) | P8 (`acl`) |
| C8 | The Fly Kuma machine has `node`, `sh` and `base64` (7a) | workstation: `flyctl ssh console --app dlin-uptime-kuma -C "sh -c 'command -v node sh base64'"` |
| C9 | `plex.whatasave.space` is still DNS-only (resolves to the house's WAN address, not Cloudflare), so 7a probes the direct path | the control line in 7a (`HTTP 200` from Plex's `/identity` over the direct path); networking.md says DNS-only |
| C10 | Whether Tailscale split DNS for `swarm.localdomain` is already set, and the phone uses Tailscale DNS | owner: admin console → DNS; phone: Tailscale app settings |
| C11 | The workstation is on the home LAN and uses AdGuard (step 5 runs from it) | workstation: P6 (`getent hosts recommender.swarm.localdomain` gives nuc8-1's LAN address) |
| C12 | NPM's access-log line format includes `[Client <addr>]` (5.6, 6d, 7b) | nuc8-1: `docker exec $NPM sh -c 'tail -n 1 /data/logs/proxy-host-*_access.log \| head -c 300'` (read on screen) |
| C13 | Whether the owner wants the T27 docs commit before step 8 when the console is still on `923d3f4`, or one commit at the end | owner decision |
