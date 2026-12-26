"""Publica en Instagram los reels programados en programados/*.json cuando llega su hora.

Lo lanza .github/workflows/publicar-programado.yml cada vez que termina «DM por palabra clave»
(cada 30 min). El reel ya está subido a Meta como contenedor FINISHED: lo dejó así
_scripts/programar_reel.py (repo soulmotion-viraler), con el «publica» de Francisco.
Aquí solo se llama a media_publish, una vez, y se guarda el enlace en el json.

    python programados/publicar_programado.py            # simula: dice qué publicaría
    python programados/publicar_programado.py --publicar # publica lo que ya toca

Sin dependencias. El token va en la cabecera, nunca en la URL ni en la salida.
Sale con código 1 si algo que tocaba publicar no se pudo: GitHub avisa por correo.
"""
import datetime
import glob
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://graph.facebook.com/v21.0/"
AQUI = os.path.dirname(os.path.abspath(__file__))


def llamar(metodo, ruta, token, datos=None):
    cuerpo = urllib.parse.urlencode(datos).encode() if datos else None
    pet = urllib.request.Request(API + ruta, data=cuerpo, method=metodo,
                                 headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(pet, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", {})
        except Exception:
            err = {}
        return {"error": {"http": e.code, "message": err.get("message", "sin mensaje")}}


def utc(txt):
    return datetime.datetime.strptime(txt, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def marcar_fallido(ruta, p, motivo, ahora):
    """Deja escrito por qué se dejó de intentar: así no falla (ni manda un correo) cada 30 min."""
    p["fallido"] = "%s (%s UTC)" % (motivo, ahora.strftime("%Y-%m-%dT%H:%M:%SZ"))
    with io.open(ruta, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)


def main(argv):
    publicar = "--publicar" in argv
    comprobar = "--comprobar" in argv  # solo lee el contenedor con el secreto; nunca publica
    token = os.environ.get("META_SYSTEM_TOKEN", "")
    ahora = datetime.datetime.now(datetime.timezone.utc)
    fallos = 0
    archivos = sorted(glob.glob(os.path.join(AQUI, "*.json")))
    if not archivos:
        print("No hay reels programados.")
    for ruta in archivos:
        with io.open(ruta, encoding="utf-8") as f:
            p = json.load(f)
        nombre = os.path.basename(ruta)
        if comprobar:
            estado = llamar("GET", "%s?fields=status_code" % p["creation_id"], token) if token else {"error": "sin token"}
            print("%s: COMPROBACIÓN · el secreto lee el contenedor: %s" % (nombre, estado.get("error") or estado.get("status_code")))
            fallos += 1 if "error" in estado else 0
            continue
        if p.get("id_publicacion"):
            print("%s: ya publicado (%s)" % (nombre, p.get("url_publicada") or p["id_publicacion"]))
            continue
        if p.get("fallido"):
            print("%s: se dejó de intentar: %s" % (nombre, p["fallido"]))
            continue
        desde, caduca = utc(p["publicar_desde_utc"]), utc(p["caduca_utc"])
        if ahora < desde:
            print("%s: aún no toca (faltan %d min)" % (nombre, (desde - ahora).total_seconds() // 60))
            continue
        if ahora >= caduca:
            print("%s: ERROR el contenedor caducó a las %s UTC y ya no se puede publicar"
                  % (nombre, p["caduca_utc"]))
            fallos += 1
            if publicar:
                marcar_fallido(ruta, p, "contenedor caducado", ahora)
            continue
        if not token:
            print("%s: ERROR falta el secreto META_SYSTEM_TOKEN" % nombre)
            fallos += 1
            continue
        estado = llamar("GET", "%s?fields=status_code" % p["creation_id"], token)
        if "error" in estado:
            print("%s: ERROR al leer el contenedor: %s" % (nombre, estado["error"]))
            fallos += 1
            continue
        cod = estado.get("status_code")
        if cod == "PUBLISHED":
            print("%s: Meta dice que el contenedor ya está publicado; no se repite" % nombre)
            if not publicar:
                continue
            p["id_publicacion"] = "ya-publicado-segun-meta"
        elif cod in ("ERROR", "EXPIRED"):
            print("%s: ERROR el contenedor está en %s y no se puede publicar" % (nombre, cod))
            fallos += 1
            if publicar:
                marcar_fallido(ruta, p, "contenedor en %s" % cod, ahora)
            continue
        elif cod != "FINISHED":
            print("%s: ERROR el contenedor está en %s, no FINISHED (se reintenta en la próxima pasada)"
                  % (nombre, cod))
            fallos += 1
            continue
        elif not publicar:
            print("%s: SIMULACIÓN · toca y el contenedor está FINISHED: publicaría ahora" % nombre)
            continue
        else:
            resp = llamar("POST", "%s/media_publish" % p["ig_user_id"], token,
                          {"creation_id": p["creation_id"]})
            if "error" in resp:
                print("%s: ERROR al publicar: %s" % (nombre, resp["error"]))
                fallos += 1
                continue
            p["id_publicacion"] = resp["id"]
            enlace = llamar("GET", "%s?fields=permalink" % resp["id"], token)
            p["url_publicada"] = enlace.get("permalink")
            print("%s: PUBLICADO %s" % (nombre, p["url_publicada"] or resp["id"]))
        p["publicado_utc"] = ahora.strftime("%Y-%m-%dT%H:%M:%SZ")
        with io.open(ruta, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
