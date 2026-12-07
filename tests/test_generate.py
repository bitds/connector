"""Tests de generate.py. Solo libreria estandar, como el resto del proyecto.

    python3 -m unittest discover -s tests

Cubren las funciones puras y un `generate` completo en un directorio temporal.
Los puertos se simulan: los tests no deben depender de lo que este escuchando
en la maquina donde se ejecutan.
"""

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bitds_connector import cli, generate, identityhub, info, propiedades, up  # noqa: E402


class ParticipantId(unittest.TestCase):

    def test_validos(self):
        for valor in ("inferia", "acme-labs", "a", "x1", "a" * 32):
            with self.subTest(valor=valor):
                self.assertEqual(generate.participant_id(valor), valor)

    def test_invalidos(self):
        # Cada uno rompe en un sitio distinto: mayusculas en compose, ':' en el
        # DID, espacios y comillas en el YAML, longitud en postgres.
        for valor in ("", "Inferia", "acme labs", "foo:bar", "a_b", "-acme", "acme-",
                      'x"y', "{name}", "a" * 33):
            with self.subTest(valor=valor), self.assertRaises(argparse.ArgumentTypeError):
                generate.participant_id(valor)

    def test_parser_lo_rechaza(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args([
                "generate", "--participant-id", "Bad Name", "--host", "203.0.113.10",
            ])


class Propiedades(unittest.TestCase):

    def test_sustituye_anade_y_conserva(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.properties"
            path.write_text("# comentario\na=1\nb=2\n")
            propiedades.actualizar(path, {"b": 20, "c": 3})
            self.assertEqual(path.read_text(), "# comentario\na=1\nb=20\nc=3\n")

    def test_no_confunde_prefijos(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "x.properties"
            path.write_text("web.http.port.extra=1\nweb.http.port=2\n")
            propiedades.actualizar(path, {"web.http.port": 9})
            self.assertEqual(path.read_text(), "web.http.port.extra=1\nweb.http.port=9\n")


class Puertos(unittest.TestCase):

    def test_derivar_puertos(self):
        ports = generate.derivar_puertos(18000)
        self.assertEqual((ports["http"], ports["management"], ports["protocol"], ports["public"]),
                         (18001, 18003, 18004, 18101))

    def test_base_configurada(self):
        with tempfile.TemporaryDirectory() as d:
            props = Path(d) / "p.properties"
            props.write_text("x=1\nweb.http.port=18401\n")
            self.assertEqual(generate.base_configurada(props), 18400)
            props.write_text("web.http.port=nope\n")
            self.assertIsNone(generate.base_configurada(props))
            props.write_text("x=1\n")
            self.assertIsNone(generate.base_configurada(props))

    def test_primera_base_libre_salta_bloques_ocupados(self):
        ocupados = {18001, 18204}  # uno en el bloque 18000 y otro en el 18200
        with mock.patch.object(generate, "puerto_libre", lambda p: p not in ocupados):
            self.assertEqual(generate.primera_base_libre(), 18400)

    def test_primera_base_libre_sin_hueco(self):
        with mock.patch.object(generate, "puerto_libre", lambda p: False):
            self.assertIsNone(generate.primera_base_libre())

    def test_elegir_base(self):
        with mock.patch.object(generate, "puerto_libre", lambda p: True):
            # Pedida a mano: se respeta.
            self.assertEqual(generate.elegir_base(18600, None), 18600)
            # Sin pedir: se reusa la del despliegue existente.
            self.assertEqual(generate.elegir_base(None, 18400), 18400)
            # Ni pedida ni previa: la primera libre.
            self.assertEqual(generate.elegir_base(None, None), 18000)

    def test_elegir_base_pedida_ocupada(self):
        with mock.patch.object(generate, "puerto_libre", lambda p: False), \
                self.assertRaises(SystemExit):
            generate.elegir_base(18600, None)

    def test_elegir_base_pedida_igual_a_la_previa(self):
        # Los puertos "ocupados" son los del propio conector: no es un error.
        with mock.patch.object(generate, "puerto_libre", lambda p: False):
            self.assertEqual(generate.elegir_base(18400, 18400), 18400)


class Identidad(unittest.TestCase):

    def test_issuer_did(self):
        self.assertEqual(generate.did_valido("did:web:x%3A1:issuer"), "did:web:x%3A1:issuer")
        for valor in ("issuer", "http://issuer", "did:web:a b"):
            with self.subTest(valor=valor), self.assertRaises(argparse.ArgumentTypeError):
                generate.did_valido(valor)

    def test_did_y_su_url(self):
        did = generate.did_de("203.0.113.10", 18014, "acme")
        self.assertEqual(did, "did:web:203.0.113.10%3A18014:acme")
        self.assertEqual(info.url_did(did), "http://203.0.113.10:18014/acme/did.json")

    def test_did_https_y_su_url(self):
        did = generate.did_https("1-2-3-4.sslip.io", "acme")
        self.assertEqual(did, "did:web:1-2-3-4.sslip.io:acme")
        self.assertEqual(info.url_did(did, https=True), "https://1-2-3-4.sslip.io/acme/did.json")

    def test_dominio_https(self):
        self.assertEqual(generate.dominio_https("1.2.3.4"), "1-2-3-4.sslip.io")
        self.assertEqual(generate.dominio_https("Conector.Example.org."), "conector.example.org")
        # Ni privadas, ni loopback, ni IPv6: Let's Encrypt no llegaria o sslip no aplica.
        # 203.0.113.0/24 es de documentacion: tampoco es publica.
        for host in ("192.168.1.60", "10.0.0.1", "127.0.0.1", "203.0.113.10", "2001:4860::1"):
            with self.subTest(host=host), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                generate.dominio_https(host)

    def test_url_conector(self):
        validas = {
            "https://Conector.Example.org": "conector.example.org",
            "https://conector.example.org/": "conector.example.org",
            "https://conector.example.org:443": "conector.example.org",
            "https://conector.example.org:8443": "conector.example.org:8443",
            "https://example.org/inferia": "example.org/inferia",
            "https://example.org/inferia/": "example.org/inferia",
            "https://example.org:8443/a/b-2": "example.org:8443/a/b-2",
        }
        for valor, esperado in validas.items():
            with self.subTest(valor=valor):
                self.assertEqual(generate.url_conector(valor), esperado)
        for valor in ("http://conector.example.org", "conector.example.org",
                      "https://conector.example.org?a=1", "https://conector.example.org/#x",
                      "https://user:pw@conector.example.org", "https://[2001:db8::1]",
                      "https://conector.example.org:99999", "https://",
                      "https://example.org/Inferia", "https://example.org/a//b",
                      "https://example.org/a:b", "https://example.org/-a",
                      "https://example.org/a%20b", "https://example.org/a_b"):
            with self.subTest(valor=valor), self.assertRaises(argparse.ArgumentTypeError):
                generate.url_conector(valor)

    def test_did_https_con_puerto(self):
        did = generate.did_https("conector.example.org:8443", "acme")
        self.assertEqual(did, "did:web:conector.example.org%3A8443:acme")
        self.assertEqual(info.url_did(did, https=True),
                         "https://conector.example.org:8443/acme/did.json")

    def test_did_https_con_ruta(self):
        did = generate.did_https("example.org:8443/a/b", "acme")
        self.assertEqual(did, "did:web:example.org%3A8443:a:b:acme")
        self.assertEqual(info.url_did(did, https=True), "https://example.org:8443/a/b/acme/did.json")

    def test_url_interna(self):
        # --url: el servidor es --host, no el dominio del proxy.
        self.assertEqual(info.url_interna({"bitds.proxy.target": "203.0.113.10",
                                           "edc.hostname": "example.org"}), "http://203.0.113.10")
        # --https y --no-https: edc.hostname, que resuelve a este servidor.
        self.assertEqual(info.url_interna({"bitds.proxy.target": "",
                                           "edc.hostname": "1-2-3-4.sslip.io"}),
                         "http://1-2-3-4.sslip.io")
        self.assertEqual(info.url_interna({"edc.hostname": "203.0.113.10"}), "http://203.0.113.10")

    def test_prefijo(self):
        https = {"edc.iam.did.web.use.https": "true"}
        self.assertEqual(info.prefijo({**https, "bitds.public.url": "https://example.org/a/b"}), "/a/b")
        self.assertEqual(info.prefijo({**https, "bitds.public.url": "https://example.org:8443"}), "")
        self.assertEqual(info.prefijo({}), "")

    def test_clave_super_user(self):
        prefijo, _, secreto = generate.clave_super_user().partition(".")
        self.assertEqual(prefijo, "c3VwZXItdXNlcg==")  # base64("super-user")
        self.assertTrue(secreto)


class GenerateCompleto(unittest.TestCase):
    """Un `generate` de verdad: valida tambien las plantillas."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        cwd = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, cwd)
        for nombre, valor in (("puerto_libre", True), ("puerto_en_uso", False),
                              ("resuelve", True)):
            parche = mock.patch.object(generate, nombre, lambda p, v=valor: v)
            parche.start()
            self.addCleanup(parche.stop)

    def generar(self, *extra, host="203.0.113.10"):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["generate", "--participant-id", "acme-labs", "--host", host,
                      "--issuer-did", "did:web:issuer.example.org%3A7183:issuer", *extra])

    def generar_http(self, *extra):
        self.generar("--no-https", *extra)

    def generar_https(self, *extra):
        self.generar("--https", *extra, host="1.2.3.4")

    def test_ficheros(self):
        self.generar_http()
        d = Path(self.dir.name)
        did = "did:web:203.0.113.10%3A18014:acme-labs"

        props = d / "provider_config_secret.properties"
        self.assertEqual(props.stat().st_mode & 0o777, 0o600)
        texto = props.read_text()
        self.assertIn(f"edc.participant.id={did}\n", texto)
        self.assertIn(f"edc.iam.sts.oauth.client.id={did}\n", texto)
        self.assertIn("edc.iam.sts.oauth.token.url=http://identityhub:18015/api/sts/token\n", texto)
        self.assertIn("web.http.port=18001\n", texto)
        self.assertIn("edc.dsp.callback.address=http://203.0.113.10:18004/protocol\n", texto)
        self.assertIn("bitds.sts.client.secret=\n", texto)  # lo rellena `up`
        self.assertIn("edc.iam.trustedissuer.issuerservice.id="
                      "did:web:issuer.example.org%3A7183:issuer\n", texto)
        self.assertIn('edc.iam.trustedissuer.issuerservice.supportedtypes=["MembershipCredential"]\n',
                      texto)

        ih = d / "identityhub_config_secret.properties"
        self.assertEqual(ih.stat().st_mode & 0o777, 0o600)
        ih_texto = ih.read_text()
        self.assertIn("web.http.did.port=18014\n", ih_texto)
        self.assertIn("edc.datasource.default.url=jdbc:postgresql://db:5432/identityhub\n", ih_texto)
        self.assertNotIn("=changeme", ih_texto)  # ningun secreto de relleno

        compose = (d / "docker-compose.yml").read_text()
        self.assertIn('name: "acme-labs"', compose)
        self.assertIn('"18101:18101"', compose)
        self.assertIn('"18012:18012"', compose)
        self.assertIn(f'image: "{generate.IMAGE}"', compose)
        self.assertIn(f'image: "{generate.IH_IMAGE}"', compose)
        self.assertNotIn("{", compose)  # ningun marcador sin sustituir

        self.assertTrue((d / "db-init.sql").exists())
        self.assertTrue((d / "vault" / "vault-init.sh").exists())
        self.assertTrue((d / "vault" / "config" / "vault.hcl").exists())
        self.assertTrue((d / "vault" / "keys").is_dir())
        self.assertTrue((d / "keys").is_dir())

    def test_sin_https_no_hay_caddy(self):
        self.generar_http()
        d = Path(self.dir.name)
        self.assertIn("edc.iam.did.web.use.https=false\n",
                      (d / "provider_config_secret.properties").read_text())
        self.assertIn("edc.iam.did.web.use.https=false\n",
                      (d / "identityhub_config_secret.properties").read_text())
        self.assertNotIn("caddy", (d / "docker-compose.yml").read_text())
        self.assertFalse((d / "caddy").exists())

    def test_https(self):
        self.generar_https()
        d = Path(self.dir.name)
        dominio = "1-2-3-4.sslip.io"
        did = f"did:web:{dominio}:acme-labs"

        texto = (d / "provider_config_secret.properties").read_text()
        self.assertIn(f"edc.participant.id={did}\n", texto)
        self.assertIn(f"edc.iam.sts.oauth.client.id={did}\n", texto)
        self.assertIn(f"edc.hostname={dominio}\n", texto)
        self.assertIn(f"edc.dsp.callback.address=https://{dominio}/protocol\n", texto)
        self.assertIn(f"edc.dataplane.api.public.baseurl=https://{dominio}/public\n", texto)
        self.assertIn("edc.iam.did.web.use.https=true\n", texto)
        self.assertEqual(texto.count("edc.iam.did.web.use.https="), 1)
        self.assertIn("edc.iam.did.web.use.https=true\n",
                      (d / "identityhub_config_secret.properties").read_text())

        compose = (d / "docker-compose.yml").read_text()
        self.assertIn('image: "caddy:2"', compose)
        self.assertIn('"443:443"', compose)
        self.assertNotIn("{", compose)

        caddyfile = (d / "caddy" / "Caddyfile").read_text()
        self.assertIn(f"{dominio} {{", caddyfile)
        self.assertIn("handle /acme-labs/did.json {", caddyfile)
        self.assertIn("reverse_proxy identityhub:18014", caddyfile)
        self.assertIn("reverse_proxy identityhub:18013", caddyfile)
        self.assertIn("reverse_proxy provider:18004", caddyfile)
        self.assertIn("reverse_proxy provider:18101", caddyfile)
        # Ningun marcador sin sustituir (el comentario de cabecera nombra __X__, de una letra).
        self.assertNotRegex(caddyfile, r"__[A-Z][A-Z_]+__")
        self.assertTrue((d / "caddy" / "data").is_dir())

        # El manifiesto del alta publica el Credential Service por HTTPS.
        props = propiedades.leer(d / "provider_config_secret.properties")
        ih = propiedades.leer(d / "identityhub_config_secret.properties")
        servicios = identityhub.manifiesto(props, ih)["serviceEndpoints"]
        self.assertEqual(servicios[0]["serviceEndpoint"],
                         f"https://{dominio}/api/credentials/v1/participants/acme-labs")
        self.assertEqual(servicios[1]["serviceEndpoint"], f"https://{dominio}/protocol")

    def test_https_portal_por_defecto(self):
        # El portal siempre necesita la Identity API: sin --portal-ip, la de PORTAL_IP.
        self.generar_https()
        d = Path(self.dir.name)
        caddyfile = (d / "caddy" / "Caddyfile").read_text()
        self.assertIn(f"remote_ip {generate.PORTAL_IP}\n", caddyfile)
        self.assertIn("reverse_proxy identityhub:18012", caddyfile)
        props = propiedades.leer(d / "provider_config_secret.properties")
        self.assertEqual(props["bitds.portal.ip"], generate.PORTAL_IP)

    def test_https_con_portal(self):
        self.generar_https("--portal-ip", "198.51.100.7,198.51.100.0/24",
                           "--portal-ip", "2001:db8::1")
        d = Path(self.dir.name)
        caddyfile = (d / "caddy" / "Caddyfile").read_text()
        self.assertIn("\t@portal {\n\t\tpath /api/identity/*\n"
                      "\t\tremote_ip 198.51.100.7 198.51.100.0/24 2001:db8::1\n\t}", caddyfile)
        self.assertIn("handle @portal {\n\t\treverse_proxy identityhub:18012\n\t}", caddyfile)
        # Antes del handle final: desde otra IP, /api/identity da 404.
        self.assertLess(caddyfile.index("@portal"), caddyfile.index("respond 404"))
        self.assertNotRegex(caddyfile, r"__[A-Z][A-Z_]+__")
        props = propiedades.leer(d / "provider_config_secret.properties")
        self.assertEqual(props["bitds.portal.ip"], "198.51.100.7,198.51.100.0/24,2001:db8::1")

    def test_portal_se_recuerda_al_regenerar(self):
        d = Path(self.dir.name)
        props = d / "provider_config_secret.properties"
        self.generar_https("--portal-ip", "198.51.100.7")
        self.generar("--force", host="1.2.3.4")
        self.assertEqual(propiedades.leer(props)["bitds.portal.ip"], "198.51.100.7")
        self.assertIn("remote_ip 198.51.100.7", (d / "caddy" / "Caddyfile").read_text())

    def test_sin_portal_ip_guardada_usa_la_de_por_defecto(self):
        # Un despliegue de antes de --portal-ip: al regenerar toma la del portal.
        d = Path(self.dir.name)
        props = d / "provider_config_secret.properties"
        self.generar_https()
        propiedades.actualizar(props, {"bitds.portal.ip": ""})
        self.generar("--force", host="1.2.3.4")
        self.assertEqual(propiedades.leer(props)["bitds.portal.ip"], generate.PORTAL_IP)

    def test_portal_sin_proxy(self):
        with self.assertRaises(SystemExit) as error:
            self.generar_http("--portal-ip", "198.51.100.7")
        self.assertIn("--portal-ip needs --https or --url", str(error.exception))
        # Pasar a --no-https con un portal guardado no falla: ya no hay proxy, se olvida.
        self.generar_https("--portal-ip", "198.51.100.7")
        self.generar("--force", "--no-https", host="1.2.3.4")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["bitds.portal.ip"], "")

    def test_portal_ip_invalida(self):
        for valor in ("no-es-ip", "198.51.100.300", ","):
            with self.subTest(valor=valor), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.generar_https("--portal-ip", valor)

    def test_https_con_dominio(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["generate", "--participant-id", "acme", "--host", "conector.example.org",
                      "--issuer-did", "did:web:issuer.example.org:issuer", "--https"])
        texto = (Path(self.dir.name) / "provider_config_secret.properties").read_text()
        self.assertIn("edc.participant.id=did:web:conector.example.org:acme\n", texto)

    def test_https_se_recuerda_al_regenerar(self):
        # Cambiar de modo cambia el DID: sin decir nada, se queda el que habia.
        self.generar_https()
        self.generar("--force", host="1.2.3.4")
        texto = (Path(self.dir.name) / "provider_config_secret.properties").read_text()
        self.assertIn("edc.iam.did.web.use.https=true\n", texto)
        self.generar("--force", "--no-https", host="1.2.3.4")
        d = Path(self.dir.name)
        self.assertIn("edc.iam.did.web.use.https=false\n",
                      (d / "provider_config_secret.properties").read_text())
        self.assertNotIn("caddy", (d / "docker-compose.yml").read_text())

    def test_https_puertos_ocupados(self):
        with mock.patch.object(generate, "puerto_en_uso", lambda p: p == 443), \
                mock.patch.object(generate.stack, "estado", lambda s: None), \
                self.assertRaises(SystemExit):
            self.generar_https()

    def test_https_puertos_del_propio_caddy(self):
        with mock.patch.object(generate, "puerto_en_uso", lambda p: True), \
                mock.patch.object(generate.stack, "estado", lambda s: "running"):
            self.generar_https()

    def test_url_propia(self):
        self.generar("--url", "https://conector.example.org")
        d = Path(self.dir.name)
        did = "did:web:conector.example.org:acme-labs"
        props = propiedades.leer(d / "provider_config_secret.properties")
        ih = propiedades.leer(d / "identityhub_config_secret.properties")
        self.assertEqual(props["edc.participant.id"], did)
        self.assertEqual(props["edc.hostname"], "conector.example.org")
        self.assertEqual(props["edc.dsp.callback.address"], "https://conector.example.org/protocol")
        self.assertEqual(props["edc.dataplane.api.public.baseurl"],
                         "https://conector.example.org/public")
        self.assertEqual(props["edc.iam.did.web.use.https"], "true")
        self.assertEqual(props["bitds.public.url"], "https://conector.example.org")
        self.assertEqual(props["bitds.public.proxy"], "external")
        self.assertEqual(props["bitds.proxy.target"], "203.0.113.10")
        self.assertEqual(ih["edc.iam.did.web.use.https"], "true")
        # Sin Caddy: el proxy es del usuario.
        self.assertNotIn("caddy", (d / "docker-compose.yml").read_text())
        self.assertFalse((d / "caddy").exists())
        servicios = identityhub.manifiesto(props, ih)["serviceEndpoints"]
        self.assertEqual(servicios[0]["serviceEndpoint"],
                         "https://conector.example.org/api/credentials/v1/participants/acme-labs")

    def test_url_con_puerto(self):
        self.generar("--url", "https://conector.example.org:8443")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["edc.participant.id"], "did:web:conector.example.org%3A8443:acme-labs")
        self.assertEqual(props["edc.dsp.callback.address"],
                         "https://conector.example.org:8443/protocol")

    def test_url_con_ruta(self):
        self.generar("--url", "https://example.org/inferia")
        d = Path(self.dir.name)
        props = propiedades.leer(d / "provider_config_secret.properties")
        ih = propiedades.leer(d / "identityhub_config_secret.properties")
        self.assertEqual(props["edc.participant.id"], "did:web:example.org:inferia:acme-labs")
        self.assertEqual(props["edc.iam.sts.oauth.client.id"], "did:web:example.org:inferia:acme-labs")
        self.assertEqual(props["edc.hostname"], "example.org")
        self.assertEqual(props["bitds.public.url"], "https://example.org/inferia")
        # Los servicios escuchan ya con la ruta: el proxy reenvia sin quitarla.
        self.assertEqual(props["web.http.protocol.path"], "/inferia/protocol")
        self.assertEqual(props["web.http.public.path"], "/inferia/public")
        self.assertEqual(ih["web.http.credentials.path"], "/inferia/api/credentials")
        self.assertEqual(ih["web.http.identity.path"], "/inferia/api/identity")
        self.assertEqual(ih["web.http.did.path"], "/")
        # `up` habla con la Identity API por su puerto, ya con la ruta.
        api = identityhub.IdentityApi(ih["web.http.identity.port"], "k", ih["web.http.identity.path"])
        self.assertEqual(api.base, f"http://127.0.0.1:{ih['web.http.identity.port']}/inferia/api/identity/v1alpha")
        self.assertEqual(props["edc.dsp.callback.address"], "https://example.org/inferia/protocol")
        self.assertEqual(props["edc.dataplane.api.public.baseurl"], "https://example.org/inferia/public")
        self.assertEqual(props["edc.dataplane.proxy.public.endpoint"],
                         "https://example.org/inferia/public")
        servicios = identityhub.manifiesto(props, ih)["serviceEndpoints"]
        self.assertEqual(servicios[0]["serviceEndpoint"],
                         "https://example.org/inferia/api/credentials/v1/participants/acme-labs")
        self.assertEqual(info.url_did(props["edc.participant.id"], https=True),
                         "https://example.org/inferia/acme-labs/did.json")

    def test_url_sin_ruta_deja_las_rutas_de_siempre(self):
        self.generar("--url", "https://example.org/inferia")
        self.generar("--force", "--url", "https://conector.example.org")
        d = Path(self.dir.name)
        props = propiedades.leer(d / "provider_config_secret.properties")
        ih = propiedades.leer(d / "identityhub_config_secret.properties")
        self.assertEqual(props["web.http.protocol.path"], "/protocol")
        self.assertEqual(props["web.http.public.path"], "/public")
        self.assertEqual(ih["web.http.credentials.path"], "/api/credentials")
        self.assertEqual(ih["web.http.identity.path"], "/api/identity")

    def test_url_con_ruta_se_recuerda_al_regenerar(self):
        self.generar("--url", "https://example.org/inferia")
        self.generar("--force")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["edc.participant.id"], "did:web:example.org:inferia:acme-labs")
        self.assertEqual(props["web.http.protocol.path"], "/inferia/protocol")

    def test_url_con_ruta_imprime_las_rutas_del_proxy(self):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["generate", "--participant-id", "acme", "--host", "203.0.113.10",
                      "--issuer-did", "did:web:issuer.example.org:issuer",
                      "--url", "https://example.org/inferia"])
        texto = salida.getvalue()
        for ruta, destino in (("/inferia/acme/did.json", "203.0.113.10:18014"),
                              ("/inferia/api/credentials/\\*", "203.0.113.10:18013"),
                              ("/inferia/protocol/\\*", "203.0.113.10:18004"),
                              ("/inferia/public/\\*", "203.0.113.10:18101")):
            self.assertRegex(texto, rf"{ruta}.*{destino}")
        self.assertIn("do not strip it", texto)

    def test_url_imprime_las_rutas_del_proxy(self):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["generate", "--participant-id", "acme", "--host", "203.0.113.10",
                      "--issuer-did", "did:web:issuer.example.org:issuer",
                      "--url", "https://conector.example.org"])
        texto = salida.getvalue()
        for ruta, destino in (("/acme/did.json", "203.0.113.10:18014"),
                              ("/api/credentials/*", "203.0.113.10:18013"),
                              ("/protocol/*", "203.0.113.10:18004"),
                              ("/public/*", "203.0.113.10:18101")):
            self.assertRegex(texto, rf"{ruta}.*{destino}")
        self.assertIn("Host header", texto)

    def test_url_escribe_el_snippet_de_nginx(self):
        self.generar("--url", "https://conector.example.org")
        d = Path(self.dir.name)
        nginx = (d / "nginx-locations.conf").read_text()
        self.assertIn("location = /acme-labs/did.json {\n"
                      "    proxy_pass http://203.0.113.10:18014;", nginx)
        self.assertIn("location ^~ /api/credentials/ {\n"
                      "    proxy_pass http://203.0.113.10:18013;", nginx)
        self.assertIn("location ^~ /protocol/ {\n"
                      "    proxy_pass http://203.0.113.10:18004;", nginx)
        self.assertIn("location ^~ /public/ {\n"
                      "    proxy_pass http://203.0.113.10:18101;", nginx)
        # $host quita el puerto: con --url dominio:puerto el IH buscaria otro DID.
        self.assertIn("proxy_set_header Host $http_host;", nginx)
        self.assertNotIn("Host $host", nginx)
        # La Identity API, siempre activa y solo para el portal.
        self.assertIn("\nlocation ^~ /api/identity/ {\n"
                      f"    allow {generate.PORTAL_IP};\n    deny  all;\n"
                      "    proxy_pass http://203.0.113.10:18012;", nginx)
        self.assertNotIn("#location", nginx)
        self.assertIn(f"include {d / 'nginx-locations.conf'};", nginx)
        self.assertNotRegex(nginx, r"__[A-Z][A-Z_]+__")

    def test_url_con_ruta_snippet_de_nginx_con_prefijo(self):
        self.generar("--url", "https://example.org/inferia")
        nginx = (Path(self.dir.name) / "nginx-locations.conf").read_text()
        self.assertIn("location = /inferia/acme-labs/did.json {", nginx)
        self.assertIn("location ^~ /inferia/api/credentials/ {", nginx)
        self.assertIn("location ^~ /inferia/protocol/ {", nginx)
        self.assertIn("location ^~ /inferia/public/ {", nginx)
        self.assertIn("\nlocation ^~ /inferia/api/identity/ {", nginx)
        # Sin ruta tras el puerto: nginx reenvia la URI con el prefijo, sin quitarlo.
        self.assertNotRegex(nginx, r"proxy_pass http://[^;]+:\d+/")
        self.assertNotRegex(nginx, r"__[A-Z][A-Z_]+__")

    def test_url_con_portal_ip_propia_en_nginx(self):
        self.generar("--url", "https://example.org/inferia", "--portal-ip", "198.51.100.7,198.51.100.8")
        nginx = (Path(self.dir.name) / "nginx-locations.conf").read_text()
        self.assertIn("\nlocation ^~ /inferia/api/identity/ {\n"
                      "    allow 198.51.100.7;\n    allow 198.51.100.8;\n    deny  all;\n"
                      "    proxy_pass http://203.0.113.10:18012;\n", nginx)
        self.assertNotIn(generate.PORTAL_IP, nginx)

    def test_sin_url_no_hay_snippet_de_nginx(self):
        d = Path(self.dir.name)
        self.generar("--url", "https://conector.example.org")
        self.assertTrue((d / "nginx-locations.conf").exists())
        # Al pasar a otro modo se borra: apuntaria a un DID que ya no es el suyo.
        self.generar("--force", "--no-https")
        self.assertFalse((d / "nginx-locations.conf").exists())

    def test_url_sin_dns(self):
        with mock.patch.object(generate, "resuelve", lambda h: False), \
                self.assertRaises(SystemExit) as error:
            self.generar("--url", "https://no-existe.example.org")
        self.assertIn("does not resolve", str(error.exception))
        self.assertFalse((Path(self.dir.name) / "provider_config_secret.properties").exists())

    def test_url_y_https_no_van_juntos(self):
        for flag in ("--https", "--no-https"):
            with self.subTest(flag=flag), self.assertRaises(SystemExit):
                self.generar("--url", "https://conector.example.org", flag)

    def test_url_se_recuerda_al_regenerar(self):
        self.generar("--url", "https://conector.example.org")
        self.generar("--force")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["edc.participant.id"], "did:web:conector.example.org:acme-labs")
        self.assertEqual(props["bitds.public.proxy"], "external")
        # Y se puede pasar a Caddy o a HTTP.
        self.generar("--force", "--https", host="1.2.3.4")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["bitds.public.proxy"], "caddy")
        self.assertEqual(props["bitds.proxy.target"], "")
        self.generar("--force", "--no-https", host="1.2.3.4")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["bitds.public.url"], "")
        self.assertEqual(props["edc.iam.did.web.use.https"], "false")

    def test_despliegue_nuevo_exige_elegir_modo(self):
        with self.assertRaises(SystemExit) as error:
            self.generar()
        self.assertIn("--no-https", str(error.exception))
        self.assertFalse((Path(self.dir.name) / "provider_config_secret.properties").exists())

    def test_http_se_recuerda_al_regenerar(self):
        # Un despliegue que ya existe no obliga a repetir el modo: se queda el que tiene.
        self.generar_http()
        self.generar("--force")
        props = propiedades.leer(Path(self.dir.name) / "provider_config_secret.properties")
        self.assertEqual(props["edc.iam.did.web.use.https"], "false")

    def test_regenerar_conserva_secretos(self):
        # Van atados al volumen de postgres, al vault y al alta en el IdentityHub.
        self.generar_http()
        d = Path(self.dir.name)
        propiedades.actualizar(d / "provider_config_secret.properties",
                                {"bitds.sts.client.secret": "secreto-sts"})
        antes = propiedades.leer(d / "provider_config_secret.properties")
        ih_antes = propiedades.leer(d / "identityhub_config_secret.properties")
        self.generar("--force")
        despues = propiedades.leer(d / "provider_config_secret.properties")
        ih_despues = propiedades.leer(d / "identityhub_config_secret.properties")
        for clave in ("edc.datasource.default.password", "bitds.sts.client.secret"):
            self.assertEqual(antes[clave], despues[clave])
        for clave in ("edc.ih.api.superuser.key", "edc.vault.hashicorp.token"):
            self.assertEqual(ih_antes[clave], ih_despues[clave])
        self.assertNotEqual(antes["web.http.management.auth.key"],
                            despues["web.http.management.auth.key"])

    def test_regenerar_mantiene_puertos(self):
        self.generar_http("--port-base", "18400")
        self.generar("--force")
        texto = (Path(self.dir.name) / "provider_config_secret.properties").read_text()
        self.assertIn("web.http.port=18401\n", texto)

    def test_host_loopback(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["generate", "--participant-id", "acme", "--host", "localhost",
                          "--issuer-did", "did:web:issuer.example.org%3A7183:issuer"])


if __name__ == "__main__":
    unittest.main()


class ComprobarDid(unittest.TestCase):
    """La comprobacion final de `up`: que en la URL se sirva el documento de nuestro DID."""

    DID = "did:web:conector.example.org:acme"
    URL = "https://conector.example.org/acme/did.json"

    def responder(self, cuerpo: bytes):
        respuesta = mock.MagicMock()
        respuesta.__enter__.return_value.read.return_value = cuerpo
        return mock.patch.object(up.urllib.request, "urlopen", return_value=respuesta)

    def test_did_correcto(self):
        with self.responder(json.dumps({"id": self.DID}).encode()):
            self.assertEqual(up.leer_did(self.URL, self.DID), (None, False))

    def test_otro_did(self):
        # Lo que pasa si el proxy no conserva la cabecera Host.
        with self.responder(json.dumps({"id": "did:web:localhost%3A18014:acme"}).encode()):
            fallo, responde = up.leer_did(self.URL, self.DID)
        self.assertIn("not 'did:web:conector.example.org:acme'", fallo)
        self.assertTrue(responde)

    def test_no_es_json(self):
        with self.responder(b"<html>nginx</html>"):
            self.assertEqual(up.leer_did(self.URL, self.DID),
                             ("the answer is not a DID document", True))

    def test_error_http(self):
        error = up.urllib.error.HTTPError(self.URL, 404, "Not Found", {}, None)
        with mock.patch.object(up.urllib.request, "urlopen", side_effect=error):
            # Lo normal con --url antes de configurar el proxy: no es un error.
            self.assertEqual(up.leer_did(self.URL, self.DID), ("HTTP 404", False))

    def test_proxy_externo_sin_configurar_es_una_nota(self):
        salida, errores = io.StringIO(), io.StringIO()
        with mock.patch.object(up, "leer_did", return_value=("HTTP 404", False)), \
                contextlib.redirect_stdout(salida), contextlib.redirect_stderr(errores):
            up.comprobar_proxy_externo(self.URL, self.DID)
        self.assertIn(f"curl {self.URL}", salida.getvalue())
        self.assertIn(f'"id": "{self.DID}"', salida.getvalue())
        self.assertEqual(errores.getvalue(), "")

    def test_proxy_externo_con_otro_did_avisa(self):
        errores = io.StringIO()
        with mock.patch.object(up, "leer_did", return_value=("it serves the DID 'x'", True)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errores):
            up.comprobar_proxy_externo(self.URL, self.DID)
        self.assertIn("Host", errores.getvalue())


class Registro(unittest.TestCase):
    """`up` registra al participante y guarda su secret del STS y su API key."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        anterior = os.getcwd()
        os.chdir(self.dir.name)
        self.addCleanup(os.chdir, anterior)
        Path(info.PROPS_FILE).write_text(
            "edc.participant.context.id=acme\n"
            "edc.participant.id=did:web:example.org:acme\n"
            "edc.dsp.callback.address=https://example.org/protocol\n"
            "edc.iam.did.web.use.https=true\n"
            "bitds.public.url=https://example.org\n")
        Path(info.IH_PROPS_FILE).write_text(
            "web.http.identity.port=18012\nedc.ih.api.superuser.key=su\n")
        for parche in (mock.patch.object(identityhub, "esperar", lambda api, timeout: None),
                       mock.patch.object(identityhub.ui, "ok", lambda *a: None),
                       mock.patch.object(identityhub.ui, "warn", lambda *a: None)):
            parche.start()
            self.addCleanup(parche.stop)

    def api(self, get, post):
        """get/post: {ruta: (codigo, respuesta)}. Devuelve la lista de llamadas POST."""
        llamadas = []

        def _post(_self, ruta, cuerpo):
            llamadas.append(ruta)
            return post[ruta]
        for nombre, falso in (("get", lambda _self, ruta: get[ruta]), ("post", _post)):
            parche = mock.patch.object(identityhub.IdentityApi, nombre, falso)
            parche.start()
            self.addCleanup(parche.stop)
        return llamadas

    def props(self):
        return propiedades.leer(info.PROPS_FILE)

    def test_alta_guarda_secret_y_clave(self):
        llamadas = self.api({"/participants/acme": (404, None)},
                            {"/participants": (200, {"clientSecret": "s3", "apiKey": "k1"})})
        identityhub.registrar(1)
        self.assertEqual(self.props()["bitds.sts.client.secret"], "s3")
        self.assertEqual(self.props()["bitds.ih.participant.api.key"], "k1")
        self.assertEqual(llamadas, ["/participants"])  # no regenera: ya la tiene

    def test_ya_registrado_sin_clave_la_regenera(self):
        propiedades.actualizar(info.PROPS_FILE, {"bitds.sts.client.secret": "s3"})
        llamadas = self.api({"/participants/acme": (200, {})},
                            {"/participants/acme/token": (200, {"raw": "k2"})})
        identityhub.registrar(1)
        self.assertEqual(self.props()["bitds.ih.participant.api.key"], "k2")
        self.assertEqual(llamadas, ["/participants/acme/token"])

    def test_token_como_cadena_json(self):
        propiedades.actualizar(info.PROPS_FILE, {"bitds.sts.client.secret": "s3"})
        self.api({"/participants/acme": (200, {})}, {"/participants/acme/token": (200, "k3")})
        identityhub.registrar(1)
        self.assertEqual(self.props()["bitds.ih.participant.api.key"], "k3")

    def test_ya_registrado_con_clave_no_la_cambia(self):
        propiedades.actualizar(info.PROPS_FILE, {"bitds.sts.client.secret": "s3",
                                                 "bitds.ih.participant.api.key": "k1"})
        llamadas = self.api({"/participants/acme": (200, {})}, {})
        identityhub.registrar(1)
        self.assertEqual(self.props()["bitds.ih.participant.api.key"], "k1")
        self.assertEqual(llamadas, [])

    def test_si_no_la_da_no_falla(self):
        propiedades.actualizar(info.PROPS_FILE, {"bitds.sts.client.secret": "s3"})
        self.api({"/participants/acme": (200, {})}, {"/participants/acme/token": (403, None)})
        identityhub.registrar(1)  # el conector no la necesita: avisa y sigue
        self.assertFalse(self.props().get("bitds.ih.participant.api.key"))

    def test_regenerar_conserva_la_clave(self):
        # generate no debe perderla: el front la tiene guardada.
        self.assertEqual(generate.generar_secretos(
            {"bitds.ih.participant.api.key": "k1"}, {})["ih_participant_key"], "k1")
