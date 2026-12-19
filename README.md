# self-hosted

Reusable self-hosted services, deployment files, infrastructure configuration examples and maintenance scripts.

This repository contains Docker Compose setups, system configuration examples and helper scripts for self-hosted environments.

## Contents

### Services

| Path | Purpose |
| --- | --- |
| `filebrowser/` | File Browser deployment |
| `firefly/` | Firefly III deployment |
| `grocy/` | Grocy deployment |
| `immich/` | Immich deployment |
| `jellyfin/` | Jellyfin deployment |
| `navidrome/` | Navidrome deployment |
| `paperless-ngx/` | Paperless-ngx deployment |
| `qBittorrent-nox/` | qBittorrent-nox deployment |
| `vikunja/` | Vikunja deployment and helper scripts |
| `wikijs/` | Wiki.js deployment |
| `wordpress/` | WordPress and MariaDB deployment |

### Infrastructure

| Path | Purpose |
| --- | --- |
| `haproxy/` | Standard HAProxy configuration, host map and HTTP-01 integration |
| `acme_haproxy/` | ACME certificate issuance, renewal and deployment for HAProxy |
| [`nginx-proxy-manager/`](nginx-proxy-manager/README.md) | Nginx Proxy Manager deployment and per-host GeoIP2 filtering |

`haproxy/` and `acme_haproxy/` are designed to work together. The HAProxy host map is the source of truth for published domains and ACME certificate management. For a new Debian/Ubuntu installation starting with no certificates, follow the [HAProxy bootstrap guide](haproxy/README.md).

### Utilities

| Path | Purpose |
| --- | --- |
| `checker/` | Unified daily security/reboot and disk/inode checks |
| `http-endpoint-monitor/` | HTTP endpoint monitoring and alerts |
| `mail-notifier/` | Shared email notification helper |
| `mikrotik-report/` | Docker Compose deployment for MikroTik blocking reports |
| `pbc/` | Proxmox Backup Client scripts |
| `pbc-restore-check/` | Monthly PBS sentinel restore verification |
| [`pre-update-backup/`](pre-update-backup/README.md) | Manual PostgreSQL backup before a Compose update |
| `proxmox-restore-check/` | Sequential offline VM/LXC restore and boot drills |
| `security-update-check/` | Daily security update and reboot notifications |
| `ssh-client-setup/` | SSH client key provisioning and host configuration |
| `shutdown-delayed/` | Delayed graphical shutdown helper |
| `spaceship-ddns/` | Spaceship dynamic DNS updater |

## Repository conventions

Runtime data, local databases, generated files, credentials and secrets should not be committed.

Most services are configured through local environment files or service-specific configuration files. When a sample file is provided, copy it and adapt it locally.

Example:

```bash
cp .env.example .env
```

### Docker image versions

Docker images should use explicit versions where practical instead of `latest`, implicit tags or other unnecessarily floating tags.

Image updates are managed with Renovate. Renovate detects newer versions and proposes them through pull requests, but updates are reviewed manually before being merged.

Merging an image update does not automatically deploy, restart or replace containers on the server.

Major version changes for databases or other stateful services should be treated as migrations rather than routine image updates.

### Docker Compose conventions

Compose definitions should remain simple and service-specific rather than following a rigid common template.

General conventions are:

- use `restart: unless-stopped` unless a service has a reason to behave differently;
- expose services intended to be reached only through HAProxy on `127.0.0.1`;
- expose services to the LAN only when direct LAN access is intentional;
- use environment variables for host-specific paths, ports and bind addresses where useful;
- use read-only mounts when the container does not need write access;
- avoid stale commented debugging options;
- document unusual timeouts, compatibility settings or operational helper containers close to the relevant configuration;
- preserve application-specific requirements instead of normalizing configuration only for consistency.

Intentional exceptions should be understandable from the Compose file itself or its service documentation.

## Security notes

Do not commit:

- `.env` files
- credentials
- API tokens
- private keys
- generated certificates
- database files
- service runtime data
- logs

This repository is intended to store deployment definitions and reusable scripts, not live private data.

## Usage

Run local repository checks with `./check.sh`. It validates every Docker Compose definition with its committed `.env.example`, checks Git diffs, Bash and Python syntax, runs Python tests, Ruff lint and formatting, Pyright, and verifies systemd examples.

Docker Compose, Bash, Git, Python, Ruff, and Pyright are required. Install the Python check dependencies with:

```bash
python3 -m pip install -r requirements-check.txt
```

or install them in `.venv`.

It also runs `shellcheck` when installed. GitHub Actions runs the same command on pushes and pull requests, with `shellcheck` installed, and checks whitespace in the commits being built.

The Compose check copies each definition and its `.env.example` files to a temporary directory, so it does not read private service `.env` files. It validates the repository examples and Compose model, not host-specific settings.

HAProxy's complete configuration depends on live certificate and map paths, so validate the installed configuration separately before reloading it, as described in `haproxy/README.md`. The repository check does not contact production hosts.

Enter the directory of the service or tool you want to manage and review its files before running anything.

For Docker Compose based services:

```bash
cd service-name
docker compose up -d
```

For scripts:

```bash
cd script-directory
chmod +x script-name.sh
./script-name.sh
```

Some scripts may require root permissions, systemd, local credentials or extra configuration.

## Backups

Backup-related scripts live under `pbc/`.

Each backup profile uses its own environment file. Review `pbc/.env.example` and copy it to `pbc/.env.<profile>`, for example:

```bash
cp pbc/.env.example pbc/.env.example-profile
```

Adapt the values for the profile and keep `.env.*` files untracked.

## Notes

Deployment-specific hostnames, addresses, credentials and topology belong in local configuration, not in the repository.

The examples favor maintainability, explicit configuration and recovery over production-framework complexity.
