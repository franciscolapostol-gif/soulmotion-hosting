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

RESPUESTA PUBLICA (22/12/2026): si la columna 'publica' de dm-palabras.csv nombra un texto
(dm-publica-*.txt, una variante por linea), antes del DM se responde en publico al comentario
(POST /<comment_id>/replies, permiso instagram_manage_comments). Solo a comentarios cuyo DM va a
salir en esta pasada: lo ya respondido antes no recibe respuesta publica. Una sola por comentario,
apuntada en dm-publicas.csv (huellas en modo publico). Si la publica falla o esta en BORRADOR, el
DM sale igual. La variante se elige por el id del comentario: no repite la misma frase a todos.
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
REGISTRO_PUB = REGISTRO.with_name("dm-publicas.csv")
PUBLICO = os.environ.get("DM_HUELLAS") == "1"
SAL = ""
PALABRAS = CARPETA_DM / "dm-palabras.csv"
API = "https://graph.facebook.com/v21.0"
VENTANA = timedelta(days=7)          # limite de Meta para la respuesta privada
CUENTA_PROPIA = "soulmotion.travel"  # sus propios comentarios no disparan
CAMPOS = ["fecha_envio", "palabra", "texto", "persona_id", "usuario", "comment_id", "media_id", "fecha_comentario", "estado", "detalle"]
CAMPOS_PUB = ["fecha", "palabra", "texto", "variante", "comment_id", "media_id", "estado", "detalle"]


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


def motivo(error):
    """Lo que se guarda de un error. En modo publico solo el codigo de Meta: su mensaje puede
    traer ids de Instagram, y el registro vive en un repo publico."""
    texto = str(error)
    if not PUBLICO:
        return texto[:300]
    try:
        e = json.loads(texto).get("error", {})
        return f"meta code {e.get('code', '?')}/{e.get('error_subcode', '-')}"
    except (ValueError, AttributeError):
        return "fallo de red" if texto.startswith("fallo de red") else "error"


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


def apuntar(fila, registro=None, campos=CAMPOS):
    registro = registro or REGISTRO
    nuevo = not registro.exists()
    with registro.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=campos)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def publicas_hechas():
    """Comentarios con una respuesta publica ya intentada, salga como salga ('ok', 'error' o
    'intentando' sin cierre). Nunca se reintenta: un 'error' puede haber salido igual (p. ej. un
    timeout con la respuesta ya publicada). Mejor perder una publica que mandar dos."""
    ultima = {}
    try:
        if REGISTRO_PUB.exists():
            with REGISTRO_PUB.open(encoding="utf-8-sig", newline="") as f:
                for fila in csv.DictReader(f):
                    ultima[fila.get("comment_id", "")] = fila.get("estado", "")
    except (OSError, csv.Error) as e:  # sin registro legible no se responde en publico; el DM sigue
        print(f"Aviso: no puedo leer {REGISTRO_PUB.name} ({e}); esta pasada no responde en publico.")
        return None
    return {cid for cid, estado in ultima.items() if estado in ("ok", "error", "intentando")}


def leer_palabras(solo=None):
    """Palabras activas de dm-palabras.csv -> ({palabra: texto del DM}, {palabra: texto publico o ''})."""
    if not PALABRAS.exists():
        sys.exit(f"ERROR: falta {PALABRAS}")
    activas, publicas = {}, {}
    with PALABRAS.open(encoding="utf-8-sig", newline="") as f:
        for fila in csv.DictReader(f):
            palabra, texto = (fila.get("palabra") or "").strip(), (fila.get("texto") or "").strip()
            if palabra and texto and normalizar(fila.get("activa") or "") in ("si", "s", "yes", "1"):
                activas[palabra] = texto
                publicas[palabra] = (fila.get("publica") or "").strip()
    if solo:
        activas = {p: t for p, t in activas.items() if normalizar(p) == normalizar(solo)}
        if not activas:
            sys.exit(f"ERROR: {solo} no esta activa en {PALABRAS}")
    return activas, {p: publicas[p] for p in activas}


def leer_variantes(archivo):
    """Texto publico: una variante por linea. -> (ruta, [variantes] o None si falta, aprobado)."""
    ruta, texto, aprobado = leer_mensaje(archivo)
    if texto is None:
        return ruta, None, False
    variantes = [l.strip() for l in texto.splitlines() if l.strip()]
    return ruta, variantes, aprobado and bool(variantes)


def elegir_variante(comment_id, variantes):
    """Siempre la misma para un comentario, repartida entre comentarios distintos."""
    n = int(hashlib.sha256(str(comment_id).encode("utf-8")).hexdigest(), 16) % len(variantes)
    return n, variantes[n]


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


def responder_publico(env, comment_id, texto):
    """Respuesta publica documentada por Meta: POST /<comment_id>/replies con message.
    Si el comentario es a su vez una respuesta, Meta la cuelga del comentario de arriba."""
    url = f"{API}/{urllib.parse.quote(str(comment_id), safe='')}/replies"
    return pedir(url, {"message": texto}, env["META_SYSTEM_TOKEN"])


def publicar_respuesta(env, c, m, palabra, archivo_pub, variantes, hechas_pub, ahora):
    """Una respuesta publica, como mucho, por comentario. Nunca lanza: si algo falla, el DM sigue."""
    cid = huella(c["id"])
    if cid in hechas_pub:
        print("     publica: ya estaba")
        return
    n, frase = elegir_variante(c["id"], variantes)
    fila = {"fecha": ahora.isoformat(timespec="seconds"), "palabra": palabra, "texto": archivo_pub,
            "variante": n + 1, "comment_id": cid, "media_id": m["id"]}
    try:
        apuntar({**fila, "estado": "intentando", "detalle": ""}, REGISTRO_PUB, CAMPOS_PUB)
    except OSError as e:  # sin registro no se responde: podria repetirse
        print(f"     publica: NO (no puedo escribir {REGISTRO_PUB.name}: {e})")
        return
    hechas_pub.add(cid)
    try:
        r = responder_publico(env, c["id"], frase)
        estado, detalle = "ok", "" if PUBLICO else r.get("id", "")
        print(f"     publica OK (variante {n + 1})")
    except Exception as e:  # noqa: BLE001 - la publica nunca para el DM
        estado, detalle = "error", motivo(e)
        print(f"     publica ERROR: {'(detalle en el registro)' if PUBLICO else e}")
    try:
        apuntar({**fila, "estado": estado, "detalle": detalle}, REGISTRO_PUB, CAMPOS_PUB)
    except OSError as e:
        print(f"     publica: quedo 'intentando' en {REGISTRO_PUB.name} ({e}); no se repetira")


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
    palabras, publicas = leer_palabras(args.palabra)
    textos_de = {normalizar(p): t for p, t in palabras.items()}
    hechos, personas = ya_respondidos(textos_de)
    mensajes = {t: leer_mensaje(t) for t in set(palabras.values())}  # archivo -> (ruta, texto, aprobado)
    variantes = {t: leer_variantes(t) for t in set(publicas.values()) if t}  # archivo -> (ruta, [frases], aprobado)
    hechas_pub = publicas_hechas()

    modo = "ENVIO REAL" if args.enviar else "SIMULACION (no se envia nada)"
    print(f"{modo} - palabras {', '.join(palabras)} - comentarios de los ultimos 7 dias")
    pendientes = publicas_n = 0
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
        archivo_pub = publicas.get(palabra, "")
        _, frases, pub_ok = variantes.get(archivo_pub, (None, None, False))
        if not archivo_pub:
            nota_pub = "sin respuesta publica (columna 'publica' vacia)"
        elif hechas_pub is None:
            nota_pub = "publica: no (registro publico ilegible)"
        elif huella(c["id"]) in hechas_pub:
            nota_pub = "publica: ya estaba"
        elif not pub_ok:
            nota_pub = f"publica en espera ({archivo_pub} en BORRADOR o sin texto)"
        else:
            nota_pub = None
            publicas_n += 1
        if not args.enviar:
            if nota_pub and frases and not pub_ok and huella(c["id"]) not in (hechas_pub or set()):
                n, _ = elegir_variante(c["id"], frases)  # se ve lo que haria, aunque aun no salga
                print(f"     responderia en publico (variante {n + 1} de {archivo_pub}) "
                      f"- en BORRADOR: con --enviar todavia no sale")
            elif nota_pub:
                print(f"     {nota_pub}")
            else:
                n, _ = elegir_variante(c["id"], frases)
                print(f"     responderia en publico (variante {n + 1} de {archivo_pub})")
            ya.add(persona)  # en simulacion, como si hubiera salido
            continue
        try:
            apuntar({**fila, "estado": "intentando", "detalle": ""})
        except OSError as e:  # p. ej. el CSV abierto en Excel: sin registro no se envia
            sys.exit(f"PARO SIN ENVIAR: no puedo escribir {REGISTRO} ({e}). Cierralo y repite.")
        if nota_pub:  # primero la publica; pase lo que pase, despues el DM
            print(f"     {nota_pub}")
        else:
            publicar_respuesta(env, c, m, palabra, archivo_pub, frases, hechas_pub, ahora)
        try:
            r = enviar(env, c["id"], texto)
            estado, detalle = "enviado", "" if PUBLICO else r.get("message_id", "")
            ya.add(persona)
            print("     OK")
        except RuntimeError as e:
            estado, detalle = "error", motivo(e)
            print(f"     ERROR: {'(detalle en el registro)' if PUBLICO else e}")
        try:
            apuntar({**fila, "estado": estado, "detalle": detalle})
        except OSError as e:
            sys.exit(f"PARO: el envio quedo como 'intentando' en {REGISTRO} ({e}). No se repetira.")
    print(f"Total pendientes: {pendientes} DM y {publicas_n} respuestas publicas - "
          f"llamadas a Meta en esta pasada: {LLAMADAS}")
    for archivo, (ruta, texto, aprobado) in sorted(mensajes.items()):
        if texto is None:
            print(f"Aviso: falta el texto {ruta}")
        elif not aprobado:
            print(f"Aviso: {archivo} sigue en BORRADOR; sus palabras no se envian.")
    for archivo, (ruta, frases, aprobado) in sorted(variantes.items()):
        if frases is None:
            print(f"Aviso: falta el texto publico {ruta}")
        elif not aprobado:
            print(f"Aviso: {archivo} sigue en BORRADOR; no se responde en publico.")


if __name__ == "__main__":
    main()
