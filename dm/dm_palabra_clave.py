"""DM automatico por palabra clave, con la app propia de Meta (sin ManyChat).

Busca en todas las publicaciones los comentarios de los ultimos 7 dias que contienen
alguna palabra clave activa y responde a cada uno con una respuesta privada (Private
Reply de Meta): un solo DM por comentario, dentro de los 7 dias.

Las palabras viven en 05_funnel/leadmagnets/dm-palabras.csv (palabra, texto, activa).
Para un carrusel o reel nuevo basta una linea mas: varias palabras pueden apuntar al
mismo texto, y entonces una persona recibe ese lead magnet una sola vez.

POR DEFECTO SOLO SIMULA. No envia nada sin --enviar.
DESDE EL 16/12/2026 EL ENVIO CORRE EN GITHUB ACTIONS (soulmotion-hosting, cada 30 min).
En este PC --enviar se niega salvo --forzar-local: dos registros = DM doble.
Cambios aqui se llevan alla con _scripts/sincronizar_dm_hosting.py.

  python _scripts/dm_palabra_clave.py              # simula: lista a quien le escribiria
  python _scripts/dm_palabra_clave.py --enviar     # solo en Actions (DM_HUELLAS=1)
  python _scripts/dm_palabra_clave.py --palabra HONGO   # solo esa palabra

Mientras la primera linea de un texto diga BORRADOR, esa palabra no se envia.
Lo ya respondido se apunta en registro/dm-enviados.csv y nunca se repite.
Credenciales: variables de entorno o ~/.config/soulmotion/.env (META_SYSTEM_TOKEN, IG_BUSINESS_ID).

MODO PUBLICO (DM_HUELLAS=1, el que usa GitHub Actions en el repo publico soulmotion-hosting):
el registro guarda una huella (sha256 con sal) del comentario y de la persona, nunca su
usuario, y la pantalla no muestra usuarios ni textos: los logs de un repo publico se ven.
La sal es DM_SAL o, si no esta, una derivada del token de Meta.
DM_CARPETA cambia donde estan dm-palabras.csv, los textos y dm-enviados.csv.
Contexto y decision: 05_funnel/leadmagnets/DM-AUTOMATICO-MANYCHAT-VS-PROPIO.md
"""
import argparse
import csv
import hashlib
import json
import os
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ENV = Path.home() / ".config" / "soulmotion" / ".env"
CARPETA_DM = Path(os.environ["DM_CARPETA"]) if os.environ.get("DM_CARPETA") else RAIZ / "05_funnel" / "leadmagnets"
REGISTRO = CARPETA_DM / "dm-enviados.csv" if os.environ.get("DM_CARPETA") else RAIZ / "registro" / "dm-enviados.csv"
PUBLICO = os.environ.get("DM_HUELLAS") == "1"
SAL = ""
PALABRAS = CARPETA_DM / "dm-palabras.csv"
API = "https://graph.facebook.com/v21.0"
VENTANA = timedelta(days=7)          # limite de Meta para la respuesta privada
CUENTA_PROPIA = "soulmotion.travel"  # sus propios comentarios no disparan
CAMPOS = ["fecha_envio", "palabra", "texto", "persona_id", "usuario", "comment_id", "media_id", "fecha_comentario", "estado", "detalle"]


def cargar_env():
    datos = {k: os.environ[k] for k in ("META_SYSTEM_TOKEN", "IG_BUSINESS_ID", "DM_SAL") if os.environ.get(k)}
    if not ENV.exists():
        if not datos.get("META_SYSTEM_TOKEN"):
            sys.exit(f"ERROR: no esta {ENV} ni las variables de entorno.")
        lineas = []
    else:
        lineas = ENV.read_text(encoding="utf-8").splitlines()
    for linea in lineas:
        linea = linea.strip()
        if linea and not linea.startswith("#") and "=" in linea:
            k, v = linea.split("=", 1)
            datos.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    for clave in ("META_SYSTEM_TOKEN", "IG_BUSINESS_ID"):
        if not datos.get(clave):
            sys.exit(f"ERROR: falta {clave} en {ENV}")
    return datos


def pedir(url, datos=None, token=None):
    """GET (datos=None) o POST JSON a la Graph API. Devuelve el JSON o lanza RuntimeError."""
    global LLAMADAS
    LLAMADAS += 1
    cabeceras = {"Authorization": f"Bearer {token}"}
    cuerpo = None
    if datos is not None:
        cuerpo = json.dumps(datos).encode("utf-8")
        cabeceras["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=cuerpo, headers=cabeceras)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(e.read().decode("utf-8", "replace")[:400]) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise RuntimeError(f"fallo de red o respuesta: {e}") from None


def huella(valor):
    """En modo publico, el id se guarda como huella; en local, tal cual."""
    if not PUBLICO or not valor:
        return valor
    return "h:" + hashlib.sha256(f"{SAL}|{valor}".encode("utf-8")).hexdigest()[:24]


def quien(usuario):
    return "@(oculto)" if PUBLICO else f"@{usuario}"


def normalizar(texto):
    sin_tildes = unicodedata.normalize("NFKD", texto)
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return sin_tildes.casefold()


def contiene_palabra(texto, palabra):
    limpio = "".join(c if c.isalnum() else " " for c in normalizar(texto))
    return normalizar(palabra) in limpio.split()


def fecha(iso):
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S%z")


def ya_respondidos(textos_de):
    """Comentarios ya tratados y, por cada texto (lead magnet), las personas que ya lo
    recibieron (o pudieron recibirlo). textos_de: palabra normalizada -> archivo de texto.

    'intentando' sin fila posterior = el script se corto a mitad: el DM pudo salir,
    asi que se trata como enviado. Mejor perder un DM que mandar dos."""
    ultima = {}  # la ultima fila de cada comentario manda (un 'error' libera un 'intentando')
    if REGISTRO.exists():
        with REGISTRO.open(encoding="utf-8-sig", newline="") as f:
            for fila in csv.DictReader(f):
                ultima[fila["comment_id"]] = fila
    comentarios, personas = set(), {}
    for cid, fila in ultima.items():
        estado = fila.get("estado", "")
        if estado in ("enviado", "omitido", "intentando"):
            comentarios.add(cid)
        if estado in ("enviado", "intentando"):
            texto = fila.get("texto") or textos_de.get(normalizar(fila.get("palabra", "")), "")
            personas.setdefault(texto, set()).add(fila.get("persona_id") or fila.get("usuario", ""))
    return comentarios, personas


def apuntar(fila):
    nuevo = not REGISTRO.exists()
    with REGISTRO.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def leer_palabras(solo=None):
    """Palabras activas de dm-palabras.csv -> {palabra: archivo de texto}."""
    if not PALABRAS.exists():
        sys.exit(f"ERROR: falta {PALABRAS}")
    activas = {}
    with PALABRAS.open(encoding="utf-8-sig", newline="") as f:
        for fila in csv.DictReader(f):
            palabra, texto = (fila.get("palabra") or "").strip(), (fila.get("texto") or "").strip()
            if palabra and texto and normalizar(fila.get("activa") or "") in ("si", "s", "yes", "1"):
                activas[palabra] = texto
    if solo:
        activas = {p: t for p, t in activas.items() if normalizar(p) == normalizar(solo)}
        if not activas:
            sys.exit(f"ERROR: {solo} no esta activa en {PALABRAS}")
    return activas


def leer_mensaje(archivo):
    ruta = CARPETA_DM / archivo
    if not ruta.exists():
        return ruta, None, False
    texto = ruta.read_text(encoding="utf-8-sig").strip()
    lineas = texto.splitlines()
    borrador = bool(lineas) and lineas[0].strip().upper().startswith("BORRADOR")
    if borrador:
        texto = "\n".join(lineas[1:]).strip()
    return ruta, texto, (not borrador and bool(texto))


LLAMADAS = 0  # llamadas a Meta en esta pasada (el limite #4 es por app y por hora)


def candidatos(env, palabras, ahora):
    """Los comentarios vienen anidados en la lista de publicaciones: una llamada por cada 50
    publicaciones, no una por publicacion. Solo se pide mas a una publicacion si sus
    comentarios no caben en la primera pagina anidada."""
    token, ig = env["META_SYSTEM_TOKEN"], env["IG_BUSINESS_ID"]
    campos = "id,text,timestamp,username,from,replies{id,text,timestamp,username,from}"
    url = f"{API}/{ig}/media?fields=id,timestamp,permalink,comments.limit(50){{{campos}}}&limit=50"
    medios = []
    while url:  # todas: un viral viejo puede seguir recibiendo comentarios
        pagina = pedir(url, token=token)
        medios += pagina.get("data", [])
        url = pagina.get("paging", {}).get("next")
    for m in medios:
        primera = m.get("comments") or {}
        paginas = [primera]
        url = (primera.get("paging") or {}).get("next")
        while paginas:
            pagina = paginas.pop()
            for c in pagina.get("data", []):
                for x in [c] + c.get("replies", {}).get("data", []):
                    if (x.get("username") or "").lower() == CUENTA_PROPIA:
                        continue
                    if ahora - fecha(x["timestamp"]) > VENTANA:
                        continue
                    for palabra in palabras:
                        if contiene_palabra(x.get("text", ""), palabra):
                            yield m, x, palabra
                            break
            if url:  # la publicacion tiene mas comentarios de los que vinieron anidados
                siguiente = pedir(url, token=token)
                url = (siguiente.get("paging") or {}).get("next")
                paginas.append(siguiente)


def enviar(env, comment_id, texto):
    """Respuesta privada documentada por Meta: POST /<IG_ID>/messages con recipient.comment_id."""
    cuerpo = {"recipient": {"comment_id": comment_id}, "message": {"text": texto}}
    return pedir(f"{API}/{env['IG_BUSINESS_ID']}/messages", cuerpo, env["META_SYSTEM_TOKEN"])


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--palabra", help="solo esta palabra (por defecto, todas las activas)")
    ap.add_argument("--enviar", action="store_true", help="envia de verdad; sin esto solo simula")
    ap.add_argument("--forzar-local", action="store_true",
                    help="enviar desde este PC aunque el envio corra en GitHub Actions (riesgo de DM doble)")
    args = ap.parse_args()
    en_actions = os.environ.get("GITHUB_ACTIONS") == "true" and PUBLICO
    if args.enviar and not en_actions and not args.forzar_local:
        sys.exit("PARO SIN ENVIAR: desde el 16/12/2026 el envio corre solo en GitHub Actions "
                 "(repo soulmotion-hosting), con su propio registro. Enviar desde aqui puede mandar "
                 "un DM doble. Aqui solo se simula. Si Actions esta apagado: --enviar --forzar-local "
                 "y despues _scripts/sincronizar_dm_hosting.py.")

    env = cargar_env()
    global SAL
    SAL = env.get("DM_SAL") or hashlib.sha256(("dm-sal|" + env["META_SYSTEM_TOKEN"]).encode()).hexdigest()
    ahora = datetime.now(timezone.utc)
    palabras = leer_palabras(args.palabra)
    textos_de = {normalizar(p): t for p, t in palabras.items()}
    hechos, personas = ya_respondidos(textos_de)
    mensajes = {t: leer_mensaje(t) for t in set(palabras.values())}  # archivo -> (ruta, texto, aprobado)

    modo = "ENVIO REAL" if args.enviar else "SIMULACION (no se envia nada)"
    print(f"{modo} - palabras {', '.join(palabras)} - comentarios de los ultimos 7 dias")
    pendientes = 0
    for m, c, palabra in candidatos(env, list(palabras), ahora):
        archivo = palabras[palabra]
        _, texto, aprobado = mensajes[archivo]
        ya = personas.setdefault(archivo, set())
        if huella(c["id"]) in hechos:
            print(f"  ya respondido   {c['timestamp'][:16]}  {quien(c.get('username'))}")
            continue
        usuario = c.get("username") or ""
        persona = huella((c.get("from") or {}).get("id") or usuario or c["id"])
        fila = {"fecha_envio": ahora.isoformat(timespec="seconds"), "palabra": palabra,
                "texto": archivo, "persona_id": persona, "usuario": "" if PUBLICO else usuario,
                "comment_id": huella(c["id"]),
                "media_id": m["id"], "fecha_comentario": c["timestamp"]}
        if persona in ya:  # una persona, un DM por lead magnet, aunque comente en varios posts
            print(f"  misma persona  {c['timestamp'][:16]}  {quien(usuario)}  {palabra}  (ya tiene {archivo})")
            if args.enviar:
                apuntar({**fila, "estado": "omitido", "detalle": "misma persona, ya recibio este texto"})
            continue
        if args.enviar and not aprobado:  # se salta sin apuntar: saldra cuando se apruebe el texto
            print(f"  en espera      {c['timestamp'][:16]}  {quien(usuario)}  {palabra}  ({archivo} en BORRADOR)")
            continue
        pendientes += 1
        detalle_c = "" if PUBLICO else f"  «{c.get('text', '')[:40]}»"
        print(f"  {'enviando' if args.enviar else 'enviaria'} a    {c['timestamp'][:16]}  "
              f"{quien(usuario)}  {palabra} -> {archivo}{detalle_c}  {m.get('permalink', '')}")
        if not args.enviar:
            ya.add(persona)  # en simulacion, como si hubiera salido
            continue
        try:
            apuntar({**fila, "estado": "intentando", "detalle": ""})
        except OSError as e:  # p. ej. el CSV abierto en Excel: sin registro no se envia
            sys.exit(f"PARO SIN ENVIAR: no puedo escribir {REGISTRO} ({e}). Cierralo y repite.")
        try:
            r = enviar(env, c["id"], texto)
            estado, detalle = "enviado", "" if PUBLICO else r.get("message_id", "")
            ya.add(persona)
            print("     OK")
        except RuntimeError as e:
            estado, detalle = "error", str(e)[:300]
            print(f"     ERROR: {'(detalle en el registro)' if PUBLICO else e}")
        try:
            apuntar({**fila, "estado": estado, "detalle": detalle})
        except OSError as e:
            sys.exit(f"PARO: el envio quedo como 'intentando' en {REGISTRO} ({e}). No se repetira.")
    print(f"Total pendientes: {pendientes} - llamadas a Meta en esta pasada: {LLAMADAS}")
    for archivo, (ruta, texto, aprobado) in sorted(mensajes.items()):
        if texto is None:
            print(f"Aviso: falta el texto {ruta}")
        elif not aprobado:
            print(f"Aviso: {archivo} sigue en BORRADOR; sus palabras no se envian.")


if __name__ == "__main__":
    main()
