# Nginx Proxy Manager with GeoIP2

Protect selected Nginx Proxy Manager (NPM) Proxy Hosts by allowing public IPs
that DB-IP locates in Spain (`ES`) and explicitly authorized internal
networks. Nginx returns HTTP 403 to other clients before contacting the backend.
Hosts using Let's Encrypt HTTP-01 can serve challenge tokens locally.

The official NPM image includes the HTTP GeoIP2 module. Filtering occurs after
the TCP connection and, for HTTPS, after TLS negotiation. Keep the application's
authentication in place.

## Podman and deployment paths

Run the commands in Bash from the directory containing the deployment's
Compose file. Use the same Compose provider and rootful or rootless Podman
context that created the deployment. Set `npm_service` to the Compose service
name, and `data_dir` to the host directory mounted at `/data`.

```bash
npm=(sudo podman compose)
npm_service=app
data_dir=./data
"${npm[@]}" version
```

For rootless Podman, use `npm=(podman compose)` and run the file operations
below as the deployment user. Adjust host paths to the actual volume sources.
On an existing deployment, keep its Compose file, database, ports and volumes.
Check the Compose definition or use `podman inspect` in the same Podman context
to confirm the mount paths.

For a new deployment, use [docker-compose.yml](docker-compose.yml) and
[.env.example](.env.example). Copy the environment example and review the
values before creating the host directories and starting NPM.

```bash
cp .env.example .env
# Edit .env and adapt these paths if you change the defaults.
mkdir -p data letsencrypt
"${npm[@]}" config >/dev/null &&
    "${npm[@]}" up -d
```

The example publishes HTTP on 80, HTTPS on 8444 and the admin UI on
`127.0.0.1:81`. An unset or empty `NPM_ADMIN_BIND` defaults to loopback.
Set it to a trusted LAN address for direct access or use an SSH tunnel.
If public HTTPS should use port 443, set
`NPM_HTTPS_PORT=443` or map public 443 to host 8444 at the network edge. The
default `data/` and `letsencrypt/` directories contain local runtime files.
Keep those files and `.env` out of Git. On a rootless host that reserves port
80 for privileged users, use a higher host port and forward public port 80 to
it if you need HTTP-01.

Confirm the NPM version, Nginx version and module availability.

```bash
"${npm[@]}" ps
"${npm[@]}" exec -T "$npm_service" node -p "require('/app/package.json').version"
"${npm[@]}" exec -T "$npm_service" nginx -v
"${npm[@]}" exec -T "$npm_service" ls -l /usr/lib/nginx/modules/ngx_http_geoip2_module.so
```

Resolve a missing HTTP GeoIP2 module before continuing. [NPM custom configuration and GeoIP2](https://nginxproxymanager.com/advanced-config/#enabling-the-geoip2-module)

## Install or refresh the DB-IP database

On Debian or Ubuntu, install the host-side lookup tool and download utilities.

```bash
sudo apt update
sudo apt install curl gzip mmdb-bin
```

Choose a published MMDB edition in `YYYY-MM` format. This example starts with
the current month. Set `release` to the latest published edition if the
current month's file is still unavailable. DB-IP Country Lite is distributed
under CC BY 4.0. Follow the provider's attribution requirements, including its
link for web pages that display or use database results. [DB-IP Country Lite downloads and license](https://db-ip.com/db/download/ip-to-country-lite)

```bash
release="$(date +%Y-%m)"
(
    set -e
    tmp_dir="$(mktemp -d)"
    staging=''
    trap 'rm -rf -- "$tmp_dir"; if [[ -n "$staging" ]]; then sudo rm -f -- "$staging"; fi' EXIT

    curl --fail --location --retry 3 \
        "https://download.db-ip.com/free/dbip-country-lite-${release}.mmdb.gz" \
        --output "$tmp_dir/country.mmdb.gz"
    gzip -dc "$tmp_dir/country.mmdb.gz" > "$tmp_dir/country.mmdb"
    mmdblookup --file "$tmp_dir/country.mmdb" --ip 8.8.8.8 country iso_code

    sudo mkdir -p -- "$data_dir/geoip"
    staging="$(sudo mktemp -- "$data_dir/geoip/.dbip-country-lite.mmdb.XXXXXX")"
    sudo install -m 0644 -- "$tmp_dir/country.mmdb" "$staging"
    sudo mv -fT -- "$staging" "$data_dir/geoip/dbip-country-lite.mmdb"
    staging=''
)
```

The sample lookup should return a country code such as `"US"`. The command
sequence aborts on a download, decompression or lookup error. The final rename
replaces the live MMDB atomically inside the same directory.

## Load the module and policy

Create the custom configuration directory and check whether an active
configuration file already loads the module.

```bash
sudo mkdir -p -- "$data_dir/nginx/custom"
sudo ls -la -- "$data_dir/nginx/custom"
"${npm[@]}" exec -T "$npm_service" nginx -T |
    grep -E '^ *load_module .*ngx_http_geoip2_module\.so;'
```

Merge [nginx/root_top.conf](nginx/root_top.conf) into
`$data_dir/nginx/custom/root_top.conf` if `nginx -T` shows that the HTTP module
isn't loaded yet. Merge [nginx/http_top.conf](nginx/http_top.conf) into
`$data_dir/nginx/custom/http_top.conf`. Preserve existing directives and add
each block only once. If a custom file is absent, copy its corresponding
template into the directory.

In the `geo $realip_remote_addr $geoip_local` block, replace the commented
examples with the authorized corporate CIDRs. Keep loopback only where local
clients are intended to bypass geolocation. Leave the Podman bridge and other
shared gateway networks outside the allowlist.

The default policy uses the original TCP peer address
(`$realip_remote_addr`) for both lookups. Confirm it represents the actual
client on each published entry point. If a reverse proxy or rootless port
forwarder hides the source, fix source IP handling before enabling the policy.
For a deployment behind a trusted ingress, restrict access to NPM to that
ingress, configure it to overwrite the client IP header, and verify NPM trusts
the correct peers before switching **both** lookups to `$remote_addr`. [Nginx Real IP module](https://nginx.org/en/docs/http/ngx_http_realip_module.html)

```bash
"${npm[@]}" exec -T "$npm_service" ls -l /data/geoip/dbip-country-lite.mmdb
"${npm[@]}" exec -T "$npm_service" nginx -t &&
    "${npm[@]}" exec -T "$npm_service" nginx -s reload
```

## Enable filtering on a Proxy Host

In the NPM web UI, open **Hosts → Proxy Hosts**, edit the host and add one
snippet in **Advanced**, keeping its existing configuration.

- Use [nginx/proxy-host.conf](nginx/proxy-host.conf) for the standard policy.
- Use [nginx/proxy-host-http01.conf](nginx/proxy-host-http01.conf) when the host
  serves Let's Encrypt HTTP-01. Before saving, confirm the generated server
  includes NPM's local `letsencrypt-acme-challenge.conf` and that the token path
  serves files from `/data/letsencrypt-acme-challenge` without proxying to the
  backend. Bootstrap the certificate first if the local handler is missing.
  Keep the entire snippet in **Advanced** and reserve the challenge path for
  ACME. NPM's local handler takes precedence when present. If a certificate
  change removes it, the snippet returns a local 404 for the token path.
  Public port 80 must reach NPM. [NPM certificate template](https://github.com/NginxProxyManager/nginx-proxy-manager/blob/v2.17.1/backend/templates/_certificates.conf) · [Let's Encrypt HTTP-01](https://letsencrypt.org/docs/challenge-types/#http-01-challenge)

If the host has **Force SSL** enabled, NPM 2.17.1 redirects HTTP in the
server block before evaluating the Advanced rules. For HTTP geoblocking,
turn off **Force SSL** and leave the certificate assigned. To retain an HTTPS
redirect for allowed clients, place the following after the 403 rule. The
example assumes public HTTPS on port 443. [NPM Proxy Host template](https://github.com/NginxProxyManager/nginx-proxy-manager/blob/v2.17.1/backend/templates/proxy_host.conf)

```nginx
# Hosts serving HTTP-01
if ($geoip_redirect_https_http01 = 1) {
    return 301 https://$host$request_uri;
}
```

For a host using the standard policy, use `if ($scheme = http)` as the
condition for that redirect. Review any existing redirects or custom 403 and
404 error handlers so denied requests and ACME fallback responses stay local.

Save and verify the generated configuration. Set `host_id` to the numeric
Proxy Host ID. Make subsequent edits through the UI.

```bash
host_id=1
sudo grep -nE 'geoip_block|letsencrypt-acme-challenge' "$data_dir/nginx/proxy_host/$host_id.conf"
"${npm[@]}" exec -T "$npm_service" nginx -t
```

## Verify access and inspect logs

Test from each source over both published entry points. Use a valid challenge
path with a temporary token file when verifying HTTP-01, then remove the file.
A missing token should return a local 404. Confirm blocked requests have no
backend status in the NPM access log.

| Test | Expected result |
| --- | --- |
| Authorized corporate IP | Normal access or the configured HTTPS redirect |
| Spanish public IP | Normal access or the configured HTTPS redirect |
| Foreign public IP or unknown country outside the allowlist | Local HTTP 403 |
| Foreign public IP requesting an HTTP-01 token on an HTTP-01 host | Local token response, or a local 404 for an absent token |
| Foreign public IP requesting a token path on a standard host | Local HTTP 403 |

```bash
sudo tail -F "$data_dir/logs/proxy-host-${host_id}_access.log"
# Set client_ip to the address observed for the client.
sudo mmdblookup --file "$data_dir/geoip/dbip-country-lite.mmdb" --ip "$client_ip" country iso_code
```

In NPM versions with a **Logs** menu, select the Proxy Host access log and
search for `- - 403 -`. The built-in format does not record the GeoIP
country, and `[Client ...]` records `$remote_addr`, which can differ from the
TCP peer if Nginx rewrites the address. `[Sent-to ...]` can show the
configured backend even for locally rejected requests. [NPM log format](https://github.com/NginxProxyManager/nginx-proxy-manager/blob/v2.17.1/docker/rootfs/etc/nginx/conf.d/include/log-proxy.conf)

| Log fragment | Meaning |
| --- | --- |
| `- - 403 -` | Local 403, including GeoIP blocks and other local denials |
| `- 403 403 -` | The upstream returned 403 |
| `- 200 200 -` | The upstream and proxy returned 200 |
| `- - 499 -` | The client closed the connection before completion |

Count requests per logged client across the active and rotated logs.

```bash
sudo find "$data_dir/logs" -maxdepth 1 -type f -name "proxy-host-${host_id}_access.log*" \
    -exec zcat -f -- {} + |
    grep -oP '(?<=\[Client )[^]]+' | sort | uniq -c | sort -nr
```

## Maintenance and rollback

Repeat the database installation monthly for the latest published release.
`auto_reload 1h` lets the module detect a replacement. Run `nginx -t` and
`nginx -s reload` as shown above to use the new file immediately, then repeat
the access tests.

To roll back the policy, remove the Advanced rules for every affected host
first and restore its previous Force SSL setting if applicable. Then remove
the added GeoIP2 directives from the custom files and validate before
reloading. Keep the HTTP module loaded if another configuration uses it.
