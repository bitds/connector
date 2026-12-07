# Contexto: herramienta `connector` (bitDS)

> **Rama `dcp`**: el conector usa DCP en vez del registry + claims de bitDS.
> La seccion "Los tres comandos" esta al dia con esta rama. El resto del
> documento describe la version anterior; donde choque, manda esta seccion.
>
> - Modulos: `generate.py` (escribe la config), `up.py` (la secuencia de
>   arranque), `identityhub.py` (alta del participante en el IH), `stack.py`
>   (Docker Compose: arrancar, vigilar, logs), `propiedades.py` (leer y
>   actualizar `.properties`), `info.py` (resumen), `ui.py` y `cli.py`.
> - Un directorio = un participante con su propio stack: `db` (postgres con
>   dos BDs: la del conector y `identityhub`, creada por `db-init.sql`),
>   `vault` + `vault-init`, `identityhub`, `key-init` y `provider`.
> - Imagenes fijadas a `20261127` (antes `dcp-ffdfe0c`, commit de `base-bit-ds`, rama
>   `identity-hub`) para conector e IdentityHub: tienen que ir a la par.
> - `generate` ya no pide `--registry-url`, `--country`, `--entity-type` ni
>   `--location`, y no escribe `claims.json` ni `vptoken.txt`.
> - DID: `did:web:<host>%3A<ih_did>:<name>`. El puerto va dentro del DID, por
>   eso se reusa la base de puertos al regenerar.
> - Puertos del IH en el mismo bloque: +11 health, +12 identity
>   (publicado), +13 credentials, +14 did, +15 sts (interno).
> - `up` levanta primero `identityhub`, da de alta al participante por la
>   Identity API (super-user) y guarda el `clientSecret` del STS en
>   `bitds.sts.client.secret`; el conector lo mete en su vault en memoria
>   (`StsSecretSeedExtension`). El IH solo devuelve ese secret en el alta.
> - Al regenerar se conservan password de BD, token del vault, clave del
>   super-user y secret STS (estan atados a estado persistente). Solo cambia
>   la API key de management. Ya no hace falta `down -v`.
> - Gotcha: compose NO recrea un contenedor si solo cambia el contenido de un
>   fichero secret. `up` compara `StartedAt` con el mtime del `.properties` y
>   recrea con `--force-recreate --no-deps` si hace falta.
> - Gotcha: Jetty contesta 404/405 a todo antes de que Jersey registre las
>   rutas. `up` espera a que `GET /participants` de 200 antes de fiarse de un
>   404 del participante.
> - `vault-init` lee el token del IH del propio secret del IH (una sola fuente),
>   y corre con el uid/gid del host para que `vault/keys/init.txt` sea suyo.
> - El conector solo monta `keys/` (claves EDR), no el directorio entero: ahi
>   estan tambien la clave de desellado y el root token del vault.
> - `--https` (se recuerda al regenerar, como la base de puertos): DID
>   `did:web:<dominio>:<name>` sin puerto, `use.https=true` en conector e IH,
>   y un servicio `caddy` (plantillas `Caddyfile` y `caddy-service.yml.tmpl`,
>   que se anade al final del compose) que termina TLS con Let's Encrypt en
>   80/443 y enruta por ruta: `/<name>/did.json`, `/api/credentials/*` -> IH;
>   `/protocol/*`, `/public/*` -> conector. Caddy conserva el Host, que es lo
>   que usa el IH para saber que DID servir. Con una IP en `--host` el dominio
>   es `<ip-con-guiones>.sslip.io`. Hace falta porque `use.https` es global:
>   un dataspace en https (staging.bitds.eu) no puede resolver DIDs http.
> - `--url https://dominio[:puerto]` (excluyente con `--https`): HTTPS con un
>   proxy del usuario. Mismo DID y endpoints que con Caddy, pero sin Caddy;
>   `generate` comprueba el DNS e imprime las rutas, y `up` comprueba que el
>   did.json sirve nuestro DID (si no, el proxy pierde el Host). El modo se
>   guarda en el properties del conector (EDC ignora estas claves):
>   `bitds.public.url`, `bitds.public.proxy` (caddy | external) y
>   `bitds.proxy.target` (el `--host`, adonde reenvia el proxy).
> - `--url` admite ruta (`https://dominio/algo`) para compartir dominio. La
>   ruta entra en el DID (`did:web:dominio:algo:<name>`) y los servicios ya
>   escuchan con ella (`web.http.protocol.path`, `web.http.public.path`, y
>   `web.http.credentials.path` del IH), asi que el proxy reenvia sin
>   reescribir. No puede quitarla: el DID service del IH (path `/`) saca el DID
>   del Host y de la ruta que recibe. Con `--https` no hay ruta.
> - HTTP ya no es el modo por defecto: un despliegue nuevo exige `--https`,
>   `--url` o `--no-https` (este solo para pruebas en local), porque el
>   dataspace va por HTTPS y un conector HTTP arranca bien pero recibe 401.
>   Al regenerar se mantiene el modo que haya, para no cambiar el DID.
> - `--url` escribe `nginx-locations.conf` (plantilla con marcadores `__X__`, no
>   `str.format`: nginx usa llaves): solo los `location`, para un `include` en el
>   `server` del usuario. `$http_host` y no `$host`, que quita el puerto del Host.
>   Se borra al pasar a otro modo.
> - `--portal-ip` (por defecto `PORTAL_IP` = 213.96.80.190, el portal; se recuerda
>   en `bitds.portal.ip`): la Identity API se publica SIEMPRE por el proxy, solo para
>   esas IPs, porque el portal la necesita siempre. Caddy: `@portal` con `remote_ip`;
>   nginx: la location con `allow`. Con `--no-https` no hay proxy: se ignora (pasarla
>   a mano da error).
> - Pendiente: credenciales (MembershipCredential del issuer y
>   `edc.iam.trustedissuer.*`). Sin ellas el conector arranca y DCP funciona
>   hasta el final, pero las peticiones DSP se rechazan con 401
>   ("Number of requested credentials does not match").

Vengo de la sesion en `~/Documents/DSP_Identity_SPACE/deploy-infrastructure`,
donde esto vivia en el subdirectorio `connector/`. Ahora esta en su propia
carpeta. Esto es todo lo que hay que saber.

## Que es

CLI que permite a un participante externo desplegar su propio conector EDC de
bitDS en su servidor, sin copiar ficheros de configuracion a mano.

Se distribuye como **zipapp**: un unico ejecutable de ~16 KB (`connector.pyz`).
No lleva interprete dentro, asi que el servidor necesita **Python 3.10+**, pero
no necesita pip, ni venv, ni root. **Cero dependencias de terceros** — todo es
libreria estandar, y eso es justo lo que hace posible el binario de 16 KB. No
introducir dependencias sin motivo muy fuerte: rompe la premisa del diseno.

Requisitos en el servidor destino: Docker con el plugin Compose, y Python 3.10+.

## Estructura

```
build.sh                 empaqueta el zipapp + su SHA-256
README.md                documentacion para el participante
src/__main__.py          arranque del zipapp
src/bitds_connector/
    __init__.py          solo __version__ (build.sh sella aqui el tag)
    cli.py               parser unico: generate | up | info
    generate.py          ~315 lineas, el nucleo
    up.py                187 lineas, arranque y verificacion
    info.py              99 lineas, lectura de estado
    ui.py                56 lineas, colores ANSI a pelo
    templates/
        provider-base-configuration.properties   base de 53 lineas
        docker-compose.yml.tmpl                  stack conector + postgres
        claims.default.json                      3 claims por defecto
tests/test_generate.py   unittest de generate.py (no entra en el zipapp)
```

Tests con `python3 -m unittest discover -s tests` (solo libreria estandar,
sin pytest). Cubren las funciones puras de generate.py y un `generate`
completo en un directorio temporal, con los puertos simulados. El CI los
corre antes del build, y despues sigue el smoke test sobre el .pyz (ver mas
abajo). up.py e info.py no tienen tests: dependen de Docker.

## Convenciones del proyecto (importante respetarlas)

- **Comentarios y docstrings en espanol, sin acentos** (ASCII puro).
- **Toda la salida al usuario en ingles** (mensajes, ayuda de argparse, campos).
- **Identificadores internos en espanol** (`derivar_puertos`, `esperar_a_running`,
  `comprobar_puertos`, `confirmar_sobrescritura`), pero la API publica de
  argparse en ingles (`--participant-id`, `--port-base`).
- Los comentarios explican **por que**, no que. Casi todos justifican una
  decision de diseno. Mantener ese registro al tocar codigo.

## Los tres comandos

### `generate`
Escribe en el **directorio actual** y no toca Docker:
`provider_config_secret.properties` e `identityhub_config_secret.properties`
(modo 600, llevan API keys, passwords y token del vault), `docker-compose.yml`,
`db-init.sql`, `vault/config/vault.hcl`, `vault/vault-init.sh` y las carpetas
`keys/` y `vault/keys/` (700). Las carpetas se crean aqui para que sean del
usuario: si las crea Docker al montarlas, son de root.

Argumentos obligatorios: `--participant-id`, `--host` y `--issuer-did` (DID del
issuer de confianza de `MembershipCredential`). Opcionales: `--image`,
`--ih-image`, `--port-base` y `--force`. Ya no existen `--registry-url`,
`--country`, `--entity-type`, `--location` ni `--list-countries`.

Detalles que importan:
- Rechaza `--host` de loopback (localhost/127.0.0.1/0.0.0.0): el conector
  arrancaria pero quedaria inalcanzable, fallo que se manifiesta tarde.
- DID generado: `did:web:<host>%3A<ih_did>:<participant-id>`.
- Secretos: API key de management = `token_hex(32)`, password de BD =
  `token_hex(16)`, token del vault = `token_hex(24)`, clave del super-user del
  IH = `base64("super-user") + "." + base64(32 bytes aleatorios)`.
- **Puertos automaticos**: bloque derivado de una base con OFFSETS
  `{http:+1, management:+3, protocol:+4, control:+5, version:+6, signaling:+7,
  ih_http:+11, ih_identity:+12, ih_credentials:+13, ih_did:+14, ih_sts:+15,
  public:+101}`. Se publican http/management/protocol/public y
  ih_credentials/ih_did/ih_identity; el resto vive dentro de la red de compose.
  Se prueban con `bind()`; si alguno esta ocupado se busca la siguiente base en
  pasos de 200, entre 18000 y 19999.
  Prioridad: `--port-base` explicito > la base ya desplegada aqui > primera libre.
  Reusar la previa es obligado: el puerto del DID va dentro del propio DID.
- Si ya hay un despliegue, avisa y pide confirmacion explicita ('yes'). Solo
  cambia la API key de management; password de BD, token del vault, clave del
  super-user y secret del STS se conservan. Sin TTY aborta salvo `--force`.
- Imagenes por defecto fijadas a `ghcr.io/bitds/provider-base:20261127` y
  `ghcr.io/bitds/identity-hub:20261127`: tienen que ir a la par.

### `up`
La secuencia, en este orden:
1. Comprueba que estan los ficheros de `generate` y que Docker responde.
2. `docker compose pull`. Si el registry de imagenes no responde pero las
   imagenes estan en local, continua con un warning; solo es fatal si ademas
   falta alguna.
3. Levanta `identityhub` (con vault y db) y lo recrea si su `.properties` es
   mas nuevo que el arranque del contenedor.
4. Da de alta al participante en el IH por la Identity API, como super-user y
   via `127.0.0.1`, y guarda el `clientSecret` del STS en
   `bitds.sts.client.secret`. Si el participante ya existe y falta el secret,
   aborta: el IH solo lo devuelve en el alta.
5. Levanta el resto (`provider`) y lo recrea si su configuracion cambio.
6. **Espera a que el conector siga arriba**, no a verlo 'running' una vez. Usa
   `docker inspect` (no `compose ps --status running`) porque con
   `restart: unless-stopped` un contenedor que muere y revive pasa por 'running'
   entre reinicios. `RestartCount > 0` = fallo inmediato. Exige 2 sondeos
   estables seguidos. Timeout por defecto 120s (`--timeout`).
7. Imprime el mismo resumen que `info`.

Si algo falla, imprime las ultimas 10 lineas del log del servicio afectado.

### `info`
Lee los dos `.properties` del directorio y muestra estado de `provider` e
`identityhub`, DID y URL de su did.json, callback DSP, issuer de confianza, si
el STS esta registrado, puertos, API key de management, clave del super-user
del IH y las URLs del Credential Service y de la Identity API. Funciona este el
stack arrancado o no. Es tambien el modulo que usan `generate` y `up` para su
resumen, para no duplicar el formato.

## Modelo mental clave

**El directorio de trabajo ES el despliegue.** La herramienta no acepta ningun
argumento de ruta. Todo se lee y escribe en el cwd. Instalarla en
`/usr/local/bin` es comodo pero no cambia donde vive el despliegue. El error
tipico del usuario es hacer `cd` al directorio del `.pyz` y ejecutarlo alli:
configuraria el conector junto a la herramienta.

## El stack (docker-compose.yml.tmpl)

Tres servicios:
- **db**: `postgres:16`, volumen nombrado `db-data`, healthcheck con
  `pg_isready`. Su puerto NO se publica; el conector la alcanza como `db:5432`.
- **key-init**: `alpine/openssl:latest`, `restart: "no"`. Monta `./:/identity` y
  genera las claves Ed25519 solo si no existen. El conector depende de el con
  `condition: service_completed_successfully`.
- **provider**: la imagen del conector, monta `./:/idenity`, publica los cuatro
  puertos, y recibe la config como **secret de compose** montado en
  `/run/secrets/provider_config_secret`.

La plantilla se rellena con `str.format()`, asi que **no puede contener ninguna
llave literal** aparte de los marcadores. Los marcadores van entrecomillados
para que el YAML siga siendo valido tal cual.

Ficheros que aparecen tras `up`: `ed25519_private.pem` (600, propiedad de root
porque lo crea un contenedor) y `ed25519_public.pem` (644). La privada nunca
sale del servidor.

## Gotchas que detecte leyendo el codigo

1. **Rutas relativas en el .properties**: `generate` escribe
   `edc.participant.claims=identity/claims.json` y lo mismo para las dos claves
   (relativas), mientras que la plantilla base deja
   `edc.participant.eidas=/identity/vptoken.txt` (absoluta) y `generate` no la
   toca. Las relativas solo resuelven bien si el WORKDIR de la imagen es `/`.
   Funciona hoy, pero es fragil: si alguien cambia el WORKDIR de
   `provider-base`, se rompe sin aviso claro. Merece unificarse a absolutas.
2. **`docker compose down -v` borra el volumen** y con el todo el estado del
   conector (assets, contract definitions, policies, negociaciones). Las claves
   sobreviven porque son ficheros del directorio, no del volumen. Hace falta
   `-v` justo cuando se regenera la config de un directorio ya usado, porque la
   nueva password de BD no casa con el volumen existente.
3. **No copiar `.venv/` ni `dist/`** al mover la carpeta. En el origen habia un
   `.venv` de 16 MB (Python 3.12, solo pip) que no pinta nada: el proyecto no
   tiene dependencias. `dist/` se reconstruye siempre.

## Build

`./build.sh [version]`. Version por orden de preferencia: argumento >
`$CONNECTOR_VERSION` > `git describe --tags --match 'v[0-9]*' --dirty` >
`0.0.0+dev`. Se le quita el prefijo `v`. Los tags son `vX.Y.Z` (antes eran
`connector-v*`, de cuando esto vivia en el monorepo).

Empaqueta una **copia** del `src/` en un tmpdir (no `src/` directo) para que
sellar la version no ensucie el arbol de trabajo. Usa `python3 -m zipapp` con
shebang `/usr/bin/env python3`. Produce `dist/connector.pyz` +
`dist/connector.pyz.sha256`.

El checksum importa de verdad: el participante se descarga un ejecutable y lo
corre; es lo unico que tiene para comprobar que es el que publicamos.

**Ojo en la carpeta nueva**: si no es un repo git con esos tags, `git describe`
falla en silencio y la version sale `0.0.0+dev`.

## CI (esto se queda en deploy-infrastructure)

El workflow `.github/workflows/connector.yml` vive en el repo original y sus
rutas asumen el subdirectorio `connector/`. Si esta carpeta pasa a ser su propio
repo, hay que reescribir: `paths: connector/**`, `connector/build.sh`,
`connector/dist/...` y la URL de descarga del README
(`github.com/bitds/deploy-infrastructure/releases/...`).

Como funciona hoy:
- **push a dev/main** (con cambios en `connector/**`) o workflow_dispatch:
  job `build` en matriz py3.10 + py3.13 — construye, verifica el SHA-256 y corre
  un smoke test que hace un `generate` real en un directorio temporal y
  comprueba que salen los ficheros, que el `.properties` es 600 y que
  `docker compose config -q` valida. Sube el `.pyz` como **artifact del run**
  (solo py3.13, retencion 14 dias). Eso NO es una release.
- **release published con tag `vX.Y.Z`**: `build` valida el formato del tag
  (si no lo cumple, falla), sella la version con `CONNECTOR_VERSION` = el tag y
  el smoke test comprueba que `--version` la devuelve. Luego `publish`
  (`needs: build`) **no reconstruye**: descarga el artifact que paso el smoke
  test, verifica el SHA-256 y lo adjunta a la release con
  `gh release upload --clobber`.
- El trigger es `release: types: [published]`, **no** un push de tag: `git push
  --tags` por si solo no publica nada. Hay que crear la release de verdad.
- Si el build falla en cualquiera de las dos versiones de Python, `publish` se
  salta y la release queda sin binario.

## Estado en el repo original

Todo (`connector/**` y el workflow) estaba **staged pero sin commitear** en la
rama `dev`. El `.gitignore` del repo tenia reglas especificas:
`connector/dist/`, `connector/*/` con `!connector/src/` (para que ningun
directorio de despliegue con claves privadas y API keys acabe en git) y
`.venv/`. **Esas reglas hay que rehacerlas en la carpeta nueva**, porque los
paths cambian y son las que impiden commitear secretos.
