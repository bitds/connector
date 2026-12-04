"""Paso 1: escribe la configuracion del participante en el directorio actual.

No toca Docker. El alta en el IdentityHub la hace `up`, porque necesita el
IdentityHub arrancado.
"""

import argparse
import base64
import ipaddress
import os
import re
import secrets
import socket
import sys
import urllib.parse
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from bitds_connector import info, propiedades, stack, ui

PLANTILLAS = files("bitds_connector") / "templates"

# Fijadas al mismo commit de base-bit-ds: conector e IdentityHub tienen que ir a la par.
IMAGE = "ghcr.io/bitds/provider-base:dcp-ffdfe0c"
IH_IMAGE = "ghcr.io/bitds/identity-hub:dcp-ffdfe0c"
VAULT_IMAGE = "hashicorp/vault:latest"
CADDY_IMAGE = "caddy:2"

# Con --https y una IP en --host, el dominio sale de aqui: 203-0-113-10.sslip.io
# resuelve a 203.0.113.10 sin registrar nada, y Caddy le saca certificado.
SSLIP = "sslip.io"
PUERTOS_HTTPS = (80, 443)

# Quien termina el TLS delante del participante (bitds.public.proxy).
CADDY = "caddy"        # --https: el Caddy de este stack
EXTERNO = "external"   # --url: un proxy del usuario, que la herramienta no toca

PROG = "connector"
SUPER_USER = "super-user"
IH_DB = "identityhub"

OFFSETS = {"http": 1, "management": 3, "protocol": 4, "control": 5, "version": 6,
           "signaling": 7, "ih_http": 11, "ih_identity": 12, "ih_credentials": 13,
           "ih_did": 14, "ih_sts": 15, "public": 101}

# Los que se abren en el host. Todos deben estar libres.
PUBLICADOS = ("http", "management", "protocol", "public",
              "ih_credentials", "ih_did", "ih_identity")

# Valido a la vez en el DID, en compose, en postgres y en el YAML generado, sin escapar nada.
PARTICIPANT_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")

# Cada tramo de la ruta de --url (https://dominio/tramo/...): va tal cual al DID,
# separado por ':', y a las rutas de los servicios, asi que nada que haya que escapar.
TRAMO = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")


@dataclass
class Participante:
    nombre: str
    host: str
    issuer_did: str
    puertos: dict
    secretos: dict
    # Con HTTPS, el host[:puerto][/ruta] publico por el que se sirve todo, y quien pone
    # el proxy (CADDY o EXTERNO). Sin HTTPS, None: todo va por http://host:puerto.
    # Solo --url lleva ruta.
    publico: str | None = None
    proxy: str | None = None

    @property
    def https(self) -> bool:
        return self.publico is not None

    @property
    def prefijo(self) -> str:
        """La ruta de --url ('/algo'), o '' si no hay. Los servicios escuchan ya con ella."""
        return info.prefijo_de(self.publico or "")

    @property
    def hostname(self) -> str:
        if self.publico:
            return urllib.parse.urlsplit(f"//{self.publico}").hostname
        return self.host

    @property
    def url_publica(self) -> str:
        return f"https://{self.publico}" if self.publico else ""

    @property
    def did(self) -> str:
        if self.publico:
            return did_https(self.publico, self.nombre)
        return did_de(self.host, self.puertos["ih_did"], self.nombre)

    @property
    def db_user(self) -> str:
        return f"participant-{self.nombre}"

    @property
    def db_name(self) -> str:
        return f"participant-{self.nombre}-db"

    def url(self, puerto: str, ruta: str) -> str:
        """URL publica: con HTTPS va por el proxy, que enruta por la ruta."""
        if self.publico:
            return f"{self.url_publica}/{ruta}"
        return f"http://{self.host}:{self.puertos[puerto]}/{ruta}"


def participant_id(valor: str) -> str:
    if not PARTICIPANT_ID.fullmatch(valor):
        raise argparse.ArgumentTypeError(
            f"'{valor}' is not valid: use 1-32 lowercase letters, digits or hyphens, "
            "not starting or ending with a hyphen (e.g. inferia, acme-labs).")
    return valor


def did_valido(valor: str) -> str:
    if not valor.startswith("did:") or any(c.isspace() for c in valor):
        raise argparse.ArgumentTypeError(
            f"'{valor}' is not a DID (e.g. did:web:issuer.example.org%3A7183:issuer).")
    return valor


def did_de(host: str, puerto_did: int, nombre: str) -> str:
    """did:web:h%3A18014:x se resuelve en http://h:18014/x/did.json, que es lo que publica el IdentityHub."""
    return f"did:web:{host}%3A{puerto_did}:{nombre}"


def did_https(publico: str, nombre: str) -> str:
    """did:web:d:x se resuelve en https://d/x/did.json. Un puerto que no sea el 443 va como %3A.

    Con ruta, cada tramo es un segmento mas: did:web:d:a:x se resuelve en https://d/a/x/did.json.
    """
    host, _, ruta = publico.partition("/")
    tramos = [host.replace(":", "%3A"), *filter(None, ruta.split("/")), nombre]
    return "did:web:" + ":".join(tramos)


def url_conector(valor: str) -> str:
    """--url: https://dominio[:puerto][/ruta]. Devuelve el host[:puerto][/ruta] normalizado.

    La ruta entra en el DID (did:web:dominio:ruta:nombre) y en las rutas de los
    servicios, que escuchan ya con ella: el proxy reenvia sin reescribir nada.
    No puede quitarla, porque el IdentityHub saca el DID de la ruta que recibe.
    """
    partes = urllib.parse.urlsplit(valor.strip())
    error = None
    try:
        puerto = partes.port
    except ValueError:
        puerto, error = None, "the port is not valid"
    if partes.scheme != "https":
        error = "it has to start with https://"
    elif not partes.hostname or partes.username or partes.password:
        error = "it needs a domain, e.g. https://connector.example.org"
    elif partes.query or partes.fragment:
        error = "it cannot have a query (?) or a fragment (#)"
    elif ":" in partes.hostname:
        error = "IPv6 addresses are not supported: use a domain"
    tramos = [t for t in partes.path.split("/") if t]
    if not error and "//" in partes.path.rstrip("/"):
        error = "the path has an empty segment (//)"
    elif not error and not all(TRAMO.fullmatch(t) for t in tramos):
        error = ("each part of the path has to be lowercase letters, digits or hyphens, "
                 "not starting or ending with a hyphen (https://example.org/connector)")
    if error:
        raise argparse.ArgumentTypeError(f"'{valor}' is not a valid URL: {error}.")
    host = partes.hostname.rstrip(".")
    host = host if puerto in (None, 443) else f"{host}:{puerto}"
    return "/".join([host, *tramos])


def resuelve(host: str) -> bool:
    try:
        return bool(socket.getaddrinfo(host, None))
    except (socket.gaierror, UnicodeError):
        return False


def dominio_https(host: str) -> str:
    """El dominio para el certificado: el propio --host si es un nombre, o <ip>.sslip.io si es una IP."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.lower().rstrip(".")
    if ip.version != 4:
        ui.fail(f"--https with an IPv6 --host is not supported: pass a domain that points to '{host}'.")
    if not ip.is_global:
        ui.fail(f"--https needs a public IP or domain in --host, and '{host}' is not public:\n"
                "Let's Encrypt has to reach this server on ports 80 and 443.")
    return f"{host.replace('.', '-')}.{SSLIP}"


def clave_super_user() -> str:
    """Formato del IdentityHub: base64(id) + "." + secreto."""
    usuario = base64.b64encode(SUPER_USER.encode()).decode()
    secreto = base64.b64encode(secrets.token_bytes(32)).decode()
    return f"{usuario}.{secreto}"


def generar_secretos(previos: dict, ih_previos: dict) -> dict:
    """Solo cambia la API key. El resto esta atado a lo que ya hay guardado (volumen
    de postgres, vault, alta en el IdentityHub) y uno nuevo dejaria el stack roto."""
    return {
        "api_key": secrets.token_hex(32),
        "db_password": previos.get("edc.datasource.default.password") or secrets.token_hex(16),
        "sts_secret": previos.get("bitds.sts.client.secret", ""),
        "super_user_key": ih_previos.get("edc.ih.api.superuser.key") or clave_super_user(),
        "vault_token": ih_previos.get("edc.vault.hashicorp.token") or secrets.token_hex(24),
    }


# --- Puertos ---

def derivar_puertos(base: int) -> dict:
    return {nombre: base + offset for nombre, offset in OFFSETS.items()}


def puerto_en_uso(puerto: int) -> bool:
    """Si alguien escucha ya en el puerto. Para 80/443, que sin root no se pueden probar con bind."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", puerto)) == 0


def comprobar_puertos_https() -> None:
    """80 y 443 tienen que ser de Caddy. Si ya los tiene el Caddy de este despliegue, bien."""
    ocupados = [p for p in PUERTOS_HTTPS if puerto_en_uso(p)]
    if not ocupados or stack.estado("caddy") == "running":
        return
    ui.fail(f"--https needs ports 80 and 443, and {', '.join(map(str, ocupados))} already in use "
            "on this server.\nStop whatever is listening there (another web server?), or "
            "deploy without --https.")


def puerto_libre(puerto: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", puerto))
            return True
        except OSError:
            return False


def primera_base_libre(desde: int = 18000, hasta: int = 19999, paso: int = 200) -> int | None:
    for base in range(desde, hasta, paso):
        if all(puerto_libre(base + OFFSETS[n]) for n in PUBLICADOS):
            return base
    return None


def comprobar_puertos(puertos: dict) -> None:
    """Falla aqui, diciendo cual, en vez de en el `docker compose up`."""
    ocupados = [(n, puertos[n]) for n in PUBLICADOS if not puerto_libre(puertos[n])]
    if not ocupados:
        return
    detalle = ", ".join(f"{n} ({p})" for n, p in ocupados)
    alternativa = primera_base_libre()
    sugerencia = (f"Drop --port-base to pick one automatically, or use --port-base {alternativa}."
                  if alternativa else "No free port block left between 18000 and 19999.")
    ui.fail(f"port base {puertos['http'] - OFFSETS['http']} is not usable: "
            f"{detalle} already in use.\n{sugerencia}")


def elegir_base(pedida: int | None, previa: int | None) -> int:
    """La pedida a mano, si no la del despliegue de aqui, y si no la primera libre.

    Reusar la previa importa: el puerto del DID va dentro del propio DID.
    """
    if pedida is not None:
        if pedida != previa:  # si es la previa, los puertos "ocupados" son los suyos
            comprobar_puertos(derivar_puertos(pedida))
        return pedida
    if previa is not None:
        return previa
    libre = primera_base_libre()
    if libre is None:
        ui.fail("No free port block left between 18000 and 19999.")
    return libre


def base_configurada(props: Path) -> int | None:
    puerto = propiedades.leer(props).get("web.http.port", "")
    return int(puerto) - OFFSETS["http"] if puerto.isdigit() else None


def modo_configurado(props: Path) -> tuple[str | None, str | None]:
    """(proxy, host[:puerto] publico) del despliegue de aqui: (None, None) si va por HTTP."""
    previas = propiedades.leer(props)
    if previas.get("edc.iam.did.web.use.https") != "true":
        return None, None
    proxy = previas.get("bitds.public.proxy") or CADDY
    publico = previas.get("bitds.public.url", "").removeprefix("https://") or None
    return proxy, publico


def elegir_modo(args: argparse.Namespace, props: Path) -> tuple[str | None, str | None]:
    """--url, --https o --no-https si se pasan; si no, lo que ya esta desplegado aqui.

    Recordarlo importa: el modo cambia el DID. En un despliegue nuevo hay que elegir:
    el dataspace va por HTTPS, y HTTP solo vale para pruebas, pidiendolo a proposito.
    """
    if args.url:
        return EXTERNO, args.url
    if args.https is False:
        return None, None
    if args.https:
        return CADDY, dominio_https(args.host)
    if not props.exists():
        ui.fail("Choose how the connector is published:\n"
                "  --https       HTTPS with a Let's Encrypt certificate (deploys Caddy on 80/443)\n"
                "  --url URL     HTTPS through your own reverse proxy, e.g. https://connector.example.org\n"
                "  --no-https    plain HTTP, only for local tests: it cannot join an HTTPS dataspace")
    proxy, publico = modo_configurado(props)
    if proxy == EXTERNO and publico:
        return EXTERNO, publico
    if proxy == CADDY:
        return CADDY, dominio_https(args.host)
    return None, None


# --- Ficheros ---

def _desde_plantilla(destino: Path, plantilla: str, cambios: dict) -> None:
    destino.write_text((PLANTILLAS / plantilla).read_text())
    destino.chmod(0o600)
    propiedades.actualizar(destino, cambios)


def escribir_conector(p: Participante, destino: Path) -> None:
    _desde_plantilla(destino, "provider-base-configuration.properties", {
        "edc.participant.id": p.did,
        "edc.participant.context.id": p.nombre,
        "edc.hostname": p.hostname,
        "web.http.port": p.puertos["http"],
        "web.http.management.port": p.puertos["management"],
        "web.http.protocol.port": p.puertos["protocol"],
        "web.http.public.port": p.puertos["public"],
        "web.http.control.port": p.puertos["control"],
        "web.http.version.port": p.puertos["version"],
        "web.http.signaling.port": p.puertos["signaling"],
        # Con ruta en --url, los servicios publicos ya la llevan: el proxy no reescribe.
        "web.http.protocol.path": f"{p.prefijo}/protocol",
        "web.http.public.path": f"{p.prefijo}/public",
        "web.http.management.auth.key": p.secretos["api_key"],
        "edc.dsp.callback.address": p.url("protocol", "protocol"),
        "edc.dataplane.api.public.baseurl": p.url("public", "public"),
        "edc.dataplane.proxy.public.endpoint": p.url("public", "public"),
        "edc.datasource.default.user": p.db_user,
        "edc.datasource.default.password": p.secretos["db_password"],
        "edc.datasource.default.url": f"jdbc:postgresql://db:5432/{p.db_name}",
        "edc.iam.sts.oauth.token.url": f"http://identityhub:{p.puertos['ih_sts']}/api/sts/token",
        "edc.iam.sts.oauth.client.id": p.did,
        "edc.iam.sts.oauth.client.secret.alias": f"{p.nombre}-sts-client-secret",
        "bitds.sts.client.secret": p.secretos["sts_secret"],
        "edc.iam.trustedissuer.issuerservice.id": p.issuer_did,
        # Vale para todos los did:web que resuelve: tiene que coincidir con el resto del dataspace.
        "edc.iam.did.web.use.https": str(p.https).lower(),
        "bitds.public.url": p.url_publica,
        "bitds.public.proxy": p.proxy or "",
        # Adonde reenvia el proxy del usuario (--url): `up` lo usa al explicar un fallo.
        "bitds.proxy.target": p.host if p.proxy == EXTERNO else "",
    })


def escribir_identityhub(p: Participante, destino: Path) -> None:
    _desde_plantilla(destino, "identity-hub-configuration.properties", {
        "web.http.port": p.puertos["ih_http"],
        "web.http.identity.port": p.puertos["ih_identity"],
        "web.http.credentials.port": p.puertos["ih_credentials"],
        "web.http.credentials.path": f"{p.prefijo}/api/credentials",
        "web.http.did.port": p.puertos["ih_did"],
        "web.http.sts.port": p.puertos["ih_sts"],
        "edc.ih.api.superuser.key": p.secretos["super_user_key"],
        "edc.datasource.default.user": p.db_user,
        "edc.datasource.default.password": p.secretos["db_password"],
        "edc.datasource.default.url": f"jdbc:postgresql://db:5432/{IH_DB}",
        "edc.vault.hashicorp.token": p.secretos["vault_token"],
        "edc.iam.did.web.use.https": str(p.https).lower(),
    })


def escribir_stack(p: Participante, out: Path, image: str, ih_image: str) -> None:
    # Se crean aqui para que sean del usuario: si los crea Docker al montarlos, son de root.
    for carpeta in ("keys", "vault/config", "vault/keys"):
        (out / carpeta).mkdir(parents=True, exist_ok=True)
    (out / "vault" / "keys").chmod(0o700)

    (out / "db-init.sql").write_text(f'CREATE DATABASE "{IH_DB}";\n')
    (out / "vault" / "config" / "vault.hcl").write_text((PLANTILLAS / "vault.hcl").read_text())
    (out / "vault" / "vault-init.sh").write_text((PLANTILLAS / "vault-init.sh").read_text())

    plantilla = (PLANTILLAS / "docker-compose.yml.tmpl").read_text()
    compose = plantilla.format(
        name=p.nombre, image=image, ih_image=ih_image, vault_image=VAULT_IMAGE,
        db_name=p.db_name, db_user=p.db_user, db_password=p.secretos["db_password"],
        uid=os.getuid(), gid=os.getgid(), **p.puertos,
    )
    if p.proxy == CADDY:
        # `services` es lo ultimo del compose: el servicio de Caddy se anade al final.
        compose += (PLANTILLAS / "caddy-service.yml.tmpl").read_text().format(
            domain=p.publico, caddy_image=CADDY_IMAGE)
        escribir_caddy(p, out)
    (out / "docker-compose.yml").write_text(compose)


def escribir_caddy(p: Participante, out: Path) -> None:
    # data/ y config/ se crean aqui para que el directorio sea del usuario, no de root.
    for carpeta in ("data", "config"):
        (out / "caddy" / carpeta).mkdir(parents=True, exist_ok=True)
    texto = (PLANTILLAS / "Caddyfile").read_text()
    for marcador, valor in {"__DOMAIN__": p.publico, "__NAME__": p.nombre,
                            "__IH_DID__": p.puertos["ih_did"],
                            "__IH_CREDENTIALS__": p.puertos["ih_credentials"],
                            "__PROTOCOL__": p.puertos["protocol"],
                            "__PUBLIC__": p.puertos["public"]}.items():
        texto = texto.replace(marcador, str(valor))
    (out / "caddy" / "Caddyfile").write_text(texto)


# --- Comando ---

def confirmar_sobrescritura(force: bool) -> None:
    print(
        ui.yellow("WARNING: a connector is already configured in this directory.\n")
        + "\n"
        "If you continue:\n"
        "  - A NEW management API key is generated. The one you saved will stop working.\n"
        "  - The database password, the vault token, the IdentityHub super-user key\n"
        "    and the STS client secret are kept, so the existing data still works.\n"
        "  - Changing --host, --port-base, --https or --url changes the participant DID: the\n"
        "    participant would have to be registered again (`docker compose down -v`).\n",
        file=sys.stderr,
    )
    if force:
        print("Continuing because of --force.\n", file=sys.stderr)
        return
    if not sys.stdin.isatty():
        ui.fail("Cancelled: no terminal to confirm on. Use --force if you are sure.")
    if input("Type 'yes' to continue: ").strip().lower() not in {"yes", "y"}:
        raise SystemExit("Cancelled. Nothing was modified.")


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--participant-id", required=True, type=participant_id,
                   help="Short name: lowercase letters, digits and hyphens (inferia, acme-labs...).")
    p.add_argument("--host", required=True, help="Public IP or domain of THIS server.")
    p.add_argument("--issuer-did", required=True, type=did_valido,
                   help="DID of the trusted credential issuer (ask the dataspace authority).")
    p.add_argument("--image", default=IMAGE,
                   help=f"Connector image to deploy (default: {IMAGE}).")
    p.add_argument("--ih-image", default=IH_IMAGE,
                   help=f"IdentityHub image to deploy (default: {IH_IMAGE}).")
    p.add_argument("--force", action="store_true",
                   help="Regenerate without asking (for non-interactive use).")
    modo = p.add_mutually_exclusive_group()
    modo.add_argument("--https", action=argparse.BooleanOptionalAction, default=None,
                      help="Serve the DID, DSP and data plane over HTTPS on ports 80/443, with a "
                           "Let's Encrypt certificate (Caddy). With an IP in --host the domain is "
                           f"<ip-with-dashes>.{SSLIP}. Needed when the dataspace resolves did:web "
                           "over HTTPS. --no-https: plain HTTP, only for local tests. One of "
                           "--https, --url or --no-https is required in a new deployment; when "
                           "regenerating, the current one is kept.")
    modo.add_argument("--url", type=url_conector, default=None,
                      help="Public HTTPS URL of the connector when you already have your own "
                           "reverse proxy in front of it (e.g. https://connector.example.org, "
                           "or https://example.org/connector to share a domain). "
                           "No Caddy is deployed: generate prints the routes your proxy needs.")
    p.add_argument("--port-base", type=int, default=None,
                   help="Port block base. Defaults to the one already deployed here, "
                        "or the first free block on the server.")


def mostrar(p: Participante, args: argparse.Namespace, out: Path) -> None:
    ui.title(f"Connector '{p.nombre}' configured in {out}")
    ui.field("Participant DID", p.did)
    if p.proxy == CADDY:
        ui.field("HTTPS", f"{p.url_publica} (ports 80 and 443 must be open)")
    elif p.proxy == EXTERNO:
        ui.field("HTTPS", f"{p.url_publica} (your own proxy)")
    ui.field("Trusted issuer", p.issuer_did)
    ui.field("Connector image", args.image)
    ui.field("IdentityHub image", args.ih_image)
    ui.field("Ports", f"http={p.puertos['http']} management={p.puertos['management']} "
                      f"protocol={p.puertos['protocol']} public={p.puertos['public']}")
    ui.field("IdentityHub ports", f"credentials={p.puertos['ih_credentials']} "
                                  f"did={p.puertos['ih_did']} "
                                  f"identity={p.puertos['ih_identity']}")
    ui.field("API key", p.secretos["api_key"])
    if p.proxy == EXTERNO:
        ui.title(f"Configure your proxy for {p.url_publica}")
        rutas = info.rutas_proxy(p.nombre, p.host, p.puertos, p.prefijo)
        ancho = max(22, *(len(ruta) + 2 for ruta, _ in rutas))  # con prefijo no caben en 22
        for ruta, destino in rutas:
            ui.field(ruta, destino, ancho)
        print("  Keep the original Host header: the IdentityHub uses it to know which DID to serve.\n"
              "  `connector up` checks it at the end.")
        if p.prefijo:
            print(f"  Forward the paths as they are, with {p.prefijo} in front: do not strip it.")
    print(f"\nNext step: {ui.cyan(PROG + ' up')}")


def run(args: argparse.Namespace) -> None:
    if args.host.lower() in {"localhost", "127.0.0.1", "0.0.0.0"}:
        ui.fail(f"'{args.host}' is not a valid --host: use the public IP or domain of the server.")

    out = Path.cwd()
    props = out / info.PROPS_FILE
    ih_props = out / info.IH_PROPS_FILE

    if props.exists():
        confirmar_sobrescritura(args.force)

    proxy, publico = elegir_modo(args, props)
    if proxy == CADDY:
        comprobar_puertos_https()
    elif proxy == EXTERNO and not resuelve(urllib.parse.urlsplit(f"//{publico}").hostname):
        ui.fail(f"The domain of --url https://{publico} does not resolve in DNS.\n"
                "Create its DNS record first, pointing to your proxy.")

    participante = Participante(
        nombre=args.participant_id,
        host=args.host,
        issuer_did=args.issuer_did,
        puertos=derivar_puertos(elegir_base(args.port_base, base_configurada(props))),
        secretos=generar_secretos(propiedades.leer(props), propiedades.leer(ih_props)),
        publico=publico,
        proxy=proxy,
    )

    escribir_conector(participante, props)
    escribir_identityhub(participante, ih_props)
    escribir_stack(participante, out, args.image, args.ih_image)
    mostrar(participante, args, out)
