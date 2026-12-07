# connector

Command-line tool to deploy your own bitDS participant on your own server, without copying configuration files by hand.

The participant uses **DCP** (Decentralized Claims Protocol): its identity is a `did:web` DID published by its own IdentityHub, and other connectors check its verifiable credentials before they share data with it. One deployment runs the whole stack:

| Service | What it is |
|---|---|
| `provider` | the EDC connector |
| `identityhub` | DID document, Credential Service, STS and Identity API of the participant |
| `vault` + `vault-init` | HashiCorp Vault with the IdentityHub keys, kept unsealed by `vault-init` (also after a reboot) |
| `db` | PostgreSQL for the connector and the IdentityHub |
| `key-init` | creates the Ed25519 key pair for the connector's EDR tokens |
| `caddy` | only with `--https`: HTTPS with a Let's Encrypt certificate |

The tool is a single **zipapp** with no dependencies: no `pip`, virtualenv or root needed.

## Requirements

- Docker with the Compose plugin (`docker compose`)
- Python 3.10 or newer
- From the dataspace authority: the **issuer DID** and the **IP of the dataspace portal**

## Quick start

The DCP version is a **pre-release**, so download it by its tag (`releases/latest` is still the version without DCP):

```bash
curl -LO https://github.com/bitds/connector/releases/download/v0.2.0-dcp.6/connector.pyz
curl -LO https://github.com/bitds/connector/releases/download/v0.2.0-dcp.6/connector.pyz.sha256
sha256sum -c connector.pyz.sha256
sudo install -m 755 connector.pyz /usr/local/bin/connector

mkdir ~/connector && cd ~/connector
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --portal-ip 198.51.100.7 \
  --url https://connector.inferia.com
# configure your reverse proxy with the routes generate prints (nginx: nginx-locations.conf)
connector up
```

`--url` is the public HTTPS address of your reverse proxy, and `--host` is where the proxy forwards to (see [Your own proxy](#your-own-proxy---url)). Without a proxy, use `--https` instead of `--url`: the tool deploys Caddy with a Let's Encrypt certificate (see [HTTPS with Caddy](#https-with-caddy---https)).

`up` starts vault and the IdentityHub, registers the participant in it, starts the connector and prints the participant's **DID**. Then register the participant in the dataspace portal with the values from `connector info` (see [Dataspace portal](#dataspace-portal)).

> **The current directory is the deployment.** Every command reads and writes the directory it is run from. If you call the `.pyz` by its path, do it from inside the deployment directory.

## Commands

| Command | What it does |
|---|---|
| `generate` | Writes the configuration into the current directory |
| `up` | Pulls the images, starts the stack, registers the participant and waits until the connector is really running |
| `info` | Prints the DID, URLs, ports, keys and the state of the services |

`generate` options (`connector generate --help` for all):

| Option | Description |
|---|---|
| `--participant-id` | Short name, e.g. `inferia`: 1-32 lowercase letters, digits or hyphens |
| `--host` | Public IP or domain of this server |
| `--issuer-did` | DID of the trusted issuer of `MembershipCredential` |
| `--portal-ip` | IP of the dataspace portal, the only one allowed to reach the Identity API. Repeatable or comma-separated, ranges allowed |
| `--https` | HTTPS with a Caddy container (see [HTTPS with Caddy](#https-with-caddy---https)) |
| `--url` | HTTPS through your own reverse proxy (see [Your own proxy](#your-own-proxy---url)) |
| `--no-https` | Plain HTTP, only for local tests: it cannot join the dataspace |
| `--port-base` | Port block base. Default: the one already deployed here, or the first free block |
| `--image`, `--ih-image` | Connector and IdentityHub images. Default: `ghcr.io/bitds/provider-base:20261127` and `ghcr.io/bitds/identity-hub:20261127` |
| `--force` | Regenerate without asking |

A new deployment needs one of `--https`, `--url` or `--no-https`. When you regenerate, the mode and `--portal-ip` are kept unless you pass others.

## HTTPS

The dataspace resolves DIDs over HTTPS, so the participant needs a valid certificate in front. Its DID is `did:web:<domain>:<participant-id>`, served at `https://<domain>/<participant-id>/did.json`. The domain is part of the DID: **changing the domain or the mode changes the identity of the participant.**

### HTTPS with Caddy (`--https`)

For a server with nothing on ports 80 and 443. A Caddy container gets and renews a Let's Encrypt certificate and routes each path to the IdentityHub or the connector.

- **Domain:** a domain in `--host` is used as is (point it to this server first). With an IP, the tool uses `<ip-with-dashes>.sslip.io` (`203-0-113-10.sslip.io`), which resolves to that IP. The IP has to be public.
- **Ports 80 and 443** must be free and open to the internet. Only one `--https` deployment per server.
- Certificates live in `caddy/data/` and survive `docker compose down -v`.

### Your own proxy (`--url`)

If a reverse proxy with TLS is already in front of this server, pass its public URL `--host` is where the proxy forwards to:

```bash
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --portal-ip 198.51.100.7 \
  --url https://connector.inferia.com
```

`generate` prints the routes your proxy needs:

| Path | Forward to |
|---|---|
| `/<participant-id>/did.json` | `<host>:18014` (IdentityHub DID) |
| `/api/credentials/*` | `<host>:18013` (Credential Service) |
| `/protocol/*` | `<host>:18004` (DSP) |
| `/public/*` | `<host>:18101` (data plane) |
| `/api/identity/*` | `<host>:18012` (Identity API), **only from the portal's IP** |

- Forward the paths **unchanged** and **keep the original `Host` header** (with its port): the IdentityHub uses it to know which DID to serve.
- At the end, `up` tries the DID document once. If your proxy is not configured yet, it tells you so and gives the `curl` to check it later; it only warns if the proxy answers with the wrong DID (a rewritten path or a lost `Host`).

**With nginx**, use the `nginx-locations.conf` that `generate` writes: the routes above with your real ports, already restricted to the portal. Include it in your HTTPS `server` block and reload:

```nginx
server {
    listen 443 ssl;
    server_name connector.inferia.com;
    # ssl_certificate ... / ssl_certificate_key ...
    include /home/user/connector/nginx-locations.conf;
}
```

It is rewritten by every `generate`: do not edit it.

**Under a path.** To share a domain among several participants, give the URL a path: `--url https://example.org/inferia`. The path goes into the DID (`did:web:example.org:inferia:inferia`) and in front of every route (`/inferia/protocol/*`...). The services already listen with it, so the proxy must **not strip the prefix**. `nginx-locations.conf` already includes it.

## Dataspace portal

The dataspace portal manages the participant's credentials through its **Identity API**. That is the administration API of the IdentityHub, so it is published over HTTPS **only for `--portal-ip`**: Caddy answers 404 to any other IP, and `nginx-locations.conf` has `allow <portal-ip>; deny all;`. Give the portal's IPv4 address: Docker may hide the client's IPv6 address from Caddy.

In the portal, use from `connector info`:

- **Identity API**: `https://<domain>[/<path>]/api/identity`
- **Participant API key**: the key for this participant only. `up` saves it when it registers the participant.
- **Participant name**: the `--participant-id`.

Keep the **Identity Hub API key** (super-user) for yourself: it administers every participant in the IdentityHub.

## Ports

All ports come from one block. For base 18000:

| Port | Use |
|---|---|
| 18001 | connector HTTP (health) |
| 18003 | connector Management API |
| 18004 | connector DSP |
| 18101 | connector data plane |
| 18012 | IdentityHub Identity API |
| 18013 | IdentityHub Credential Service |
| 18014 | IdentityHub DID document |

If one is taken, the next base (+200) is tried. Vault, PostgreSQL and the STS are not published.


## `info`

```txt
Participant
  Connector             running
  IdentityHub           running
  Connector URL         https://connector.inferia.com
  Internal URL          http://203.0.113.10
  DID (ID de conexión)  did:web:connector.inferia.com:inferia
  DID document          https://connector.inferia.com/inferia/did.json
  HTTPS                 yes, your own proxy
  DSP callback          https://connector.inferia.com/protocol
  Trusted issuer        did:web:issuer.example.org:issuer
  STS registered        yes

Ports
  ...

Credentials
  Management API key    e38feddb...
  Identity Hub API key  c3VwZXItdXNlcg==.30zp...
  Participant API key   aW5mZXJpYQ==.Xk2p...
  Credential service    https://connector.inferia.com/api/credentials
  Identity API          https://connector.inferia.com/api/identity (only from 198.51.100.7, if your proxy routes it)
  Identity API direct   http://203.0.113.10:18012/api/identity
```

`Connector URL` is the address other participants use. `Internal URL` is this server without the proxy, for the Management API and health checks.

## Stopping, restarting and logs

The deployment is a regular Compose project: any `docker compose` command works from its directory.

- `docker compose down` keeps data, configuration and keys. Start again with `connector up`, which waits and diagnoses.
- `docker compose down -v` **also deletes the database and the vault**: assets, contracts, negotiations, and the participant's keys and credentials in the IdentityHub. The next `up` registers it again, with new keys.
- Running `generate` again issues a new Management API key and keeps every other secret, so the existing data keeps working.

After a reboot everything comes back by itself if Docker starts on boot (`sudo systemctl enable docker`).

## Files in the deployment directory

```
provider_config_secret.properties     connector configuration (600)
identityhub_config_secret.properties  IdentityHub configuration (600)
docker-compose.yml                    the stack
db-init.sql, vault/                   database and vault setup
caddy/                                Caddyfile and certificates (only with --https)
nginx-locations.conf                  routes for your nginx (only with --url)
vault/keys/init.txt                   vault unseal key and root token (600)
keys/                                 EDR token key pair
```

**Back up `vault/keys/init.txt`.** Vault starts sealed and this file is the only way to unseal it without it, the participant's keys in the IdentityHub are lost.
