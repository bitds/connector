"""Datos del participante desplegado en este directorio, este el stack arrancado o no.

Lo usan tambien generate y up para su resumen final.
"""

from pathlib import Path

from bitds_connector import propiedades, stack, ui

PROPS_FILE = "provider_config_secret.properties"
IH_PROPS_FILE = "identityhub_config_secret.properties"


def url_did(did: str, https: bool = False) -> str | None:
    """URL del did.json de un did:web. El puerto va codificado como %3A."""
    if not did.startswith("did:web:"):
        return None
    host, *ruta = did.removeprefix("did:web:").split(":")
    esquema = "https" if https else "http"
    return f"{esquema}://{host.replace('%3A', ':')}/{'/'.join(ruta)}/did.json"


def usa_https(props: dict) -> bool:
    return props.get("edc.iam.did.web.use.https") == "true"


def url_publica(props: dict) -> str | None:
    """https://dominio[:puerto] por el que se sirve el participante, o None si va por HTTP."""
    if not usa_https(props):
        return None
    # Despliegues con --https anteriores a bitds.public.url: el dominio es edc.hostname.
    return props.get("bitds.public.url") or f"https://{props.get('edc.hostname', '?')}"


def url_interna(props: dict) -> str:
    """http://<este servidor>, sin puerto: por donde se llega a los puertos del bloque
    (health, management, Identity API...) sin pasar por el proxy. Es el internal_url
    del front. Con --url el dominio es del proxy, no de este servidor: se usa --host."""
    servidor = props.get("bitds.proxy.target") or props.get("edc.hostname", "?")
    return f"http://{servidor}"


def proxy(props: dict) -> str | None:
    """'caddy' (--https), 'external' (--url) o None (HTTP)."""
    if not usa_https(props):
        return None
    return props.get("bitds.public.proxy") or "caddy"


def prefijo_de(publico: str) -> str:
    """'dominio/a/b' -> '/a/b'; 'dominio' -> ''."""
    _, barra, ruta = publico.partition("/")
    return barra + ruta


def prefijo(props: dict) -> str:
    """La ruta de --url https://dominio/ruta ('/ruta'), o '' si no lleva."""
    return prefijo_de((url_publica(props) or "").removeprefix("https://"))


def rutas_proxy(nombre: str, host: str, puertos: dict, prefijo: str = "") -> list[tuple[str, str]]:
    """Lo que el proxy tiene que enrutar a cada servicio. El Caddyfile hace lo mismo.

    El prefijo de --url va delante y se reenvia tal cual: los servicios ya escuchan con el.
    """
    return [
        (f"{prefijo}/{nombre}/did.json", f"{host}:{puertos['ih_did']}"),
        (f"{prefijo}/api/credentials/*", f"{host}:{puertos['ih_credentials']}"),
        (f"{prefijo}/protocol/*", f"{host}:{puertos['protocol']}"),
        (f"{prefijo}/public/*", f"{host}:{puertos['public']}"),
    ]


def puertos_de(props: dict, ih: dict) -> dict:
    """Los puertos que necesita rutas_proxy, leidos de las properties."""
    return {"ih_did": ih.get("web.http.did.port", "?"),
            "ih_credentials": ih.get("web.http.credentials.port", "?"),
            "protocol": props.get("web.http.protocol.port", "?"),
            "public": props.get("web.http.public.port", "?")}


def url_credential_service(props: dict, ih: dict) -> str:
    """Con HTTPS va por el proxy; sin HTTPS, directo al puerto del IdentityHub."""
    publica = url_publica(props)
    if publica:
        return f"{publica}/api/credentials"
    return (f"http://{props.get('edc.hostname', '?')}:"
            f"{ih.get('web.http.credentials.port', '?')}/api/credentials")


def estados() -> dict:
    return {servicio: stack.estado(servicio) for servicio in ("provider", "identityhub")}


def _pintar_estado(estado: str | None) -> str:
    if not estado:
        return ui.dim("not started")
    return ui.green(estado) if estado == "running" else ui.yellow(estado)


def resumen(estados: dict | None = None) -> None:
    props = propiedades.leer(PROPS_FILE)
    ih = propiedades.leer(IH_PROPS_FILE)
    did = props.get("edc.participant.id", "?")
    https = usa_https(props)
    registrado = props.get("bitds.sts.client.secret")

    ui.title("Participant")
    if estados is not None:
        ui.field("Connector", _pintar_estado(estados.get("provider")))
        ui.field("IdentityHub", _pintar_estado(estados.get("identityhub")))
    ui.field("Connector URL", url_publica(props) or f"http://{props.get('edc.hostname', '?')}")
    ui.field("Internal URL", url_interna(props))
    ui.field("DID (ID de conexión)", did)
    ui.field("DID document", url_did(did, https) or "?")
    ui.field("HTTPS", {"caddy": ui.green("yes, Caddy (Let's Encrypt)"),
                       "external": ui.green("yes, your own proxy")}.get(proxy(props), "no"))
    ui.field("DSP callback", props.get("edc.dsp.callback.address", "?"))
    ui.field("Trusted issuer", props.get("edc.iam.trustedissuer.issuerservice.id", "?"))
    ui.field("STS registered", ui.green("yes") if registrado else ui.yellow("no, run `connector up`"))

    ui.title("Ports")
    ui.field("HTTP port", props.get("web.http.port", "?"))
    ui.field("Management port", props.get("web.http.management.port", "?"))
    ui.field("Protocol port", props.get("web.http.protocol.port", "?"))
    ui.field("Public port", props.get("web.http.public.port", "?"))
    ui.field("IH credentials port", ih.get("web.http.credentials.port", "?"))
    ui.field("IH DID port", ih.get("web.http.did.port", "?"))
    ui.field("IH identity port", ih.get("web.http.identity.port", "?"))

    ui.title("Credentials")
    ui.field("Management API key", props.get("web.http.management.auth.key", "?"))
    ui.field("Identity Hub API key", ih.get("edc.ih.api.superuser.key", "?"))
    ui.field("Participant API key", props.get("bitds.ih.participant.api.key")
             or ui.yellow("not saved yet, run `connector up`"))
    ui.field("Credential service", url_credential_service(props, ih))
    ruta_identity = ih.get("web.http.identity.path") or "/api/identity"
    directa = f"{url_interna(props)}:{ih.get('web.http.identity.port', '?')}{ruta_identity}"
    portal = props.get("bitds.portal.ip", "").replace(",", ", ")
    if proxy(props) == "caddy" and portal:
        # Caddy la publica solo para el portal (--portal-ip): es el ih_url del portal.
        ui.field("Identity API", f"{url_publica(props)}/api/identity " + ui.dim(f"(only from {portal})"))
        ui.field("Identity API direct", directa)
    elif proxy(props) == "external":
        # Lo que va en el ih_url del portal, si el proxy publica esta ruta (ver generate).
        nota = f"(only from {portal}, if your proxy routes it)" if portal else "(if your proxy routes it)"
        ui.field("Identity API", f"{url_publica(props)}/api/identity " + ui.dim(nota))
        ui.field("Identity API direct", directa)
    else:
        ui.field("Identity API", directa)


def run(args=None) -> None:
    if not Path(PROPS_FILE).exists():
        ui.fail(f"No {PROPS_FILE} in this directory.\n"
                "Run this first: connector generate --participant-id ... --host ...")
    resumen(estados())
