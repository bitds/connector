# connector

Command-line tool to deploy your own bitDS participant on your own server, without copying configuration files by hand.

The participant uses **DCP** (Decentralized Claims Protocol): its identity is a `did:web` DID published by its own IdentityHub, and other connectors check its verifiable credentials before they share data with it. One deployment runs the whole stack:

| Service | What it is |
|---|---|
| `provider` | the EDC connector |
| `identityhub` | DID document, Credential Service and STS of the participant |
| `vault` + `vault-init` | HashiCorp Vault holding the IdentityHub keys and secrets, kept unsealed by `vault-init` (also after a reboot) |
| `db` | PostgreSQL for the connector and the IdentityHub |
| `key-init` | creates the Ed25519 key pair the connector signs its EDR tokens with |
| `caddy` | only with `--https`: HTTPS with a Let's Encrypt certificate |

The tool ships as a single **zipapp** with no third-party dependencies. No `pip`, virtualenv or root needed to run it.

## Requirements

- Docker with the Compose plugin (`docker compose`)
- Python 3.10 or newer

## Quick start

The DCP version is published as a **pre-release**, so it is downloaded by its tag: `releases/latest` still points to the previous version, without DCP.

```bash
# Download and verify
curl -LO https://github.com/bitds/connector/releases/download/v0.2.0-dcp.2/connector.pyz
curl -LO https://github.com/bitds/connector/releases/download/v0.2.0-dcp.2/connector.pyz.sha256
sha256sum -c connector.pyz.sha256

# Install
chmod +x connector.pyz
sudo install -m 755 connector.pyz /usr/local/bin/connector
connector --version   # connector 0.2.0-dcp.2

# Create the deployment directory and deploy
mkdir ~/connector && cd ~/connector
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --https
connector up
```

`--https` publishes the connector over HTTPS with a Let's Encrypt certificate, which is what the dataspace expects: it needs ports 80 and 443 free (see [HTTPS](#https)). If you already have a reverse proxy, use `--url` instead (see [Your own proxy](#your-own-proxy---url)). One of the two is required; plain HTTP (`--no-https`) is only for local tests.

`up` starts vault and the IdentityHub, **registers the participant in its IdentityHub**, and only then starts the connector, because the connector needs the STS client secret the IdentityHub returns at registration. It finishes by printing the participant **DID**.

> **The current directory is the deployment.** Every command reads and writes the directory it is run from: the tool takes no path argument. If you don't install it system-wide, call it by its path from inside the deployment directory (`~/downloads/connector.pyz generate ...`), never from the directory holding the `.pyz`.

## Commands

| Command | What it does |
|---|---|
| `generate` | Writes the configuration files into the current directory |
| `up` | Pulls the images, starts the stack, registers the participant and waits until the connector is actually running |
| `info` | Prints DID, ports, keys, the Credential Service and Identity API URLs, and the state of the connector and the IdentityHub |

Run `connector <command> --help` for all options.

### `generate` options

| Option | Description |
|---|---|
| `--participant-id` | Short participant name, e.g. `inferia`: 1-32 lowercase letters, digits or hyphens |
| `--host` | Public IP or domain of this server (loopback addresses are rejected) |
| `--issuer-did` | DID of the trusted issuer of `MembershipCredential` (ask the dataspace authority) |
| `--https` | Serve the DID, DSP and data plane over HTTPS with a Caddy container (see [HTTPS](#https)) |
| `--url` | Public HTTPS URL of the connector, when you already have your own reverse proxy, optionally with a path (see [Your own proxy](#your-own-proxy---url)) |
| `--no-https` | Plain HTTP, only for local tests: such a connector cannot join an HTTPS dataspace |
| `--port-base` | Port block base. Default: the one already deployed here, or the first free block |
| `--image` | Connector image. Default: `ghcr.io/bitds/provider-base:dcp-ffdfe0c` |
| `--ih-image` | IdentityHub image. Default: `ghcr.io/bitds/identity-hub:dcp-ffdfe0c` |
| `--force` | Regenerate without asking |

A new deployment needs exactly one of `--https`, `--url` or `--no-https`. When you regenerate, the current one is kept unless you pass another.

The DID is `did:web:<domain>:<participant-id>`, and its document is served at `https://<domain>/<participant-id>/did.json`. With `--no-https` it is `did:web:<host>%3A<did port>:<participant-id>`, served at `http://<host>:<did port>/<participant-id>/did.json`.

### HTTPS

Every participant of a dataspace resolves `did:web` DIDs the same way, over HTTP or over HTTPS (`edc.iam.did.web.use.https`), so your connector has to match the dataspace. If the dataspace uses HTTPS there are two ways:

- `--https`: the tool deploys a Caddy container that gets the certificate by itself. Simplest when the server has nothing on ports 80 and 443.
- `--url https://...`: you already have a reverse proxy with TLS (nginx, Traefik, a load balancer...), and the tool only configures the connector for that URL. See [Your own proxy](#your-own-proxy---url).

With `--https`:

```bash
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --https
connector up
```

- A [Caddy](https://caddyserver.com) container is added to the stack. It gets a **Let's Encrypt** certificate on its own, renews it, and forwards the DID document, the Credential Service, DSP and the data plane to the IdentityHub and the connector.
- **Domain:** if `--host` is a domain, that is the one used; point it to this server first. If it is an IP, no domain is needed: the tool uses `<ip-with-dashes>.sslip.io` (`203-0-113-10.sslip.io`), a public DNS name that resolves to that IP. The IP has to be public.
- **Ports 80 and 443** must be free on the server and open to the internet: Let's Encrypt checks port 80 before issuing the certificate. The Management and Identity API stay on their own ports, over HTTP.
- **One HTTPS deployment per server.** Ports 80 and 443 belong to the Caddy of that deployment, so a second participant with `--https` on the same server is rejected by `generate`.
- The block ports of DSP, the data plane, the Credential Service and the DID document are still published over plain HTTP. Nobody needs them once Caddy is in front: close them in the firewall.
- Certificates are kept in `caddy/data/`, so `docker compose down -v` does not erase them.
- At the end, `up` fetches the DID document over HTTPS. If that check fails but the URL works from another machine, the server just cannot reach its own public address, which is common behind a router.
- The domain is part of the DID: changing `--host` or switching `--https` on or off changes the identity of the participant.

### Your own proxy (`--url`)

If a reverse proxy with a valid certificate is already in front of this server, pass its public URL:

```bash
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --url https://connector.inferia.com
connector up
```

- The URL is `https://` and the domain. A port other than 443 is allowed (`https://connector.inferia.com:8443`) and becomes part of the DID. It can also have a path, to share a domain (see [Under a path](#under-a-path)).
- `generate` checks that the domain exists in DNS, configures the connector and the IdentityHub with that URL, and prints the routes your proxy needs. `--host` is the address the proxy forwards to:

  | Path | Forward to |
  |---|---|
  | `/<participant-id>/did.json` | `<host>:<IH DID port>` (18014) |
  | `/api/credentials/*` | `<host>:<IH credentials port>` (18013) |
  | `/protocol/*` | `<host>:<protocol port>` (18004) |
  | `/public/*` | `<host>:<public port>` (18101) |

- The proxy must **keep the original `Host` header**: the IdentityHub uses it to know which DID to serve. If it rewrites it, the URL answers but with the wrong DID, or with a 404.
- At the end, `up` fetches the DID document over HTTPS and checks the certificate and that the document is the one of this participant. If it fails, it prints these routes again. As with `--https`, the check can fail from the server itself and still work from outside.
- No Caddy is deployed and ports 80 and 443 are not touched, so several participants can share a server, each one behind its own URL.
- The URL is remembered when you regenerate. Changing it, or switching to `--https` or `--no-https`, changes the identity of the participant.

For example, with nginx:

```nginx
server {
    listen 443 ssl;
    server_name connector.inferia.com;
    # ssl_certificate ... / ssl_certificate_key ...

    proxy_set_header Host $host;   # keep the original Host

    location = /inferia/did.json { proxy_pass http://203.0.113.10:18014; }
    location /api/credentials/   { proxy_pass http://203.0.113.10:18013; }
    location /protocol/          { proxy_pass http://203.0.113.10:18004; }
    location /public/            { proxy_pass http://203.0.113.10:18101; }
}
```

#### Under a path

Without a path, every participant needs its own domain or subdomain, because all of them use `/protocol`, `/public` and `/api/credentials`. With a path, several participants can share one domain:

```bash
connector generate --participant-id inferia --host 203.0.113.10 \
  --issuer-did did:web:issuer.example.org:issuer --url https://example.org/inferia
```

- The path is part of the DID: `did:web:example.org:inferia:inferia`, served at `https://example.org/inferia/inferia/did.json`. Each part of the path is lowercase letters, digits and hyphens.
- The connector and the IdentityHub **already listen with the path** in front (`/inferia/protocol`, `/inferia/public`, `/inferia/api/credentials`), and the DSP, data plane and Credential Service URLs carry it.
- So the proxy **forwards the paths as they are and must not strip the prefix**. The IdentityHub builds the DID from the path it receives, so without the prefix it would look for another DID.

  | Path | Forward to |
  |---|---|
  | `/inferia/inferia/did.json` | `<host>:<IH DID port>` (18014) |
  | `/inferia/api/credentials/*` | `<host>:<IH credentials port>` (18013) |
  | `/inferia/protocol/*` | `<host>:<protocol port>` (18004) |
  | `/inferia/public/*` | `<host>:<public port>` (18101) |

With nginx, `proxy_pass` **without** a trailing path, so the URI is passed unchanged:

```nginx
location = /inferia/inferia/did.json { proxy_pass http://203.0.113.10:18014; }
location /inferia/api/credentials/   { proxy_pass http://203.0.113.10:18013; }
location /inferia/protocol/          { proxy_pass http://203.0.113.10:18004; }
location /inferia/public/            { proxy_pass http://203.0.113.10:18101; }
```

### Ports

All ports come from one block: for base 18000 they are

| Port | Use | Published |
|---|---|---|
| 18001 | connector HTTP | yes |
| 18003 | connector Management API | yes |
| 18004 | connector DSP protocol | yes |
| 18101 | connector data plane (public) | yes |
| 18013 | IdentityHub Credential Service | yes |
| 18014 | IdentityHub DID document | yes |
| 18012 | IdentityHub Identity API (administration) | yes |

If any of them is taken, the next base (+200) is tried. With an explicit `--port-base`, a busy port is an error. Vault, PostgreSQL and the IdentityHub STS are not published: they are only reachable inside the Compose network.

The Identity API accepts the IdentityHub API key shown by `info`, which can administer every participant in the IdentityHub. Restrict its port with a firewall to the machines that need it.

With `--no-https`, the DID port is part of the DID, so changing `--host` or `--port-base` changes the identity of the participant. With `--https` or `--url` the DID has no port, and with `--https` Caddy also publishes ports 80 and 443.

### `info` example

```txt
Participant
  Connector             running
  IdentityHub           running
  Connector URL         https://203-0-113-10.sslip.io
  DID (ID de conexión)  did:web:203-0-113-10.sslip.io:inferia
  DID document          https://203-0-113-10.sslip.io/inferia/did.json
  HTTPS                 yes, Caddy (Let's Encrypt)
  DSP callback          https://203-0-113-10.sslip.io/protocol
  Trusted issuer        did:web:issuer.example.org:issuer
  STS registered        yes

Ports
  HTTP port             18001
  Management port       18003
  Protocol port         18004
  Public port           18101
  IH credentials port   18013
  IH DID port           18014
  IH identity port      18012

Credentials
  Management API key    e38feddb...
  Identity Hub API key  c3VwZXItdXNlcg==.30zp...
  Credential service    https://203-0-113-10.sslip.io/api/credentials
  Identity API          http://203-0-113-10.sslip.io:18012/api/identity
```

## Stopping, restarting and logs

The deployment is a regular Compose project, so any `docker compose` command works from the deployment directory.

- `docker compose down` keeps the volumes, configuration and keys. Bring it back with `connector up` (not `docker compose up -d`) to get the readiness wait and diagnostics.
- `docker compose down -v` **also deletes the database and the vault**: assets, contract definitions, policies, negotiations, and the participant in the IdentityHub with its keys and credentials. The next `connector up` registers the participant again, with new keys.
- Running `generate` again in a used directory issues a new management API key and keeps every other secret (database password, vault token, IdentityHub super-user key, STS client secret), so the existing data keeps working. `up` recreates the containers whose configuration changed.

## Files in the deployment directory

```
provider_config_secret.properties     connector configuration (mode 600)      ← generate (+ STS secret by up)
identityhub_config_secret.properties  IdentityHub configuration (mode 600)    ← generate
docker-compose.yml                    the stack                               ← generate
db-init.sql                           creates the IdentityHub database        ← generate
vault/config/vault.hcl                vault configuration                     ← generate
vault/vault-init.sh                   initializes vault and keeps it unsealed ← generate
caddy/Caddyfile                       HTTPS proxy (only with --https)         ← generate
caddy/data/                           Let's Encrypt certificates (Caddy)      ← generate (filled by up)
vault/keys/init.txt                   vault unseal key and root token (600)   ← up
keys/ed25519_private.pem              EDR token private key (600, root)       ← up
keys/ed25519_public.pem               EDR token public key                    ← up
```

**After a reboot of the server** everything comes back by itself, as long as Docker starts on boot (`sudo systemctl enable docker`). Vault always starts sealed, so `vault-init` does not exit like `key-init`: it stays running and unseals vault every time it comes back sealed. That is why `docker compose ps` shows it as `running (healthy)`.

**Back up `vault/keys/init.txt`.** Vault starts sealed every time and this file is the only way to unseal it: without it, the keys of the participant in the IdentityHub are lost. The connector container only mounts `keys/`, never the vault keys.
