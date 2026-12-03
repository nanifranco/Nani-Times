#!/usr/bin/env python3
"""Junta las noticias y guarda una "foto" (edición) en ediciones/AAAAMMDDHH.json.

GitHub lo corre cada hora. La página (pagina/index.html) usa la hora del celular
para mostrar la edición de las 6:00 de donde estés, y arma lo demás (fecha,
efeméride, dato curioso, peso, un día como hoy) con tu fecha local.

    python3 build.py                  # descarga las noticias
    python3 build.py --local carpeta  # usa archivos de prueba (mundo.xml, mexico.xml, ...)
"""
import argparse
import email.utils
import html
import json
import re
import shutil
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
SALIDA = RAIZ / "_site"
GUARDADAS = RAIZ / "ediciones"          # GitHub las conserva entre corridas (caché)
HORAS_GUARDADAS = 50
AGENTE = "Mozilla/5.0 (compatible; ElDiarioDeNani/3.0)"
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
VACIAS = set("""desde entre sobre hasta donde cuando porque tiene tienen segun durante
contra despues antes tras mientras puede pueden sera seran estan esta este estos estas
otros otras ademas mismo misma tambien nuevo nueva nuevos nuevas their there which about
would could after before""".split())


# ---------------------------------------------------------------- utilidades

def descargar(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENTE})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def limpiar(texto):
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    return re.sub(r"\s+", " ", html.unescape(texto)).strip()


def recortar(texto, n=240):
    if len(texto) <= n:
        return texto
    return texto[:n].rsplit(" ", 1)[0].rstrip(",;:.") + "…"


def normal(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def cuenta(texto, palabras):
    """Cuántas palabras clave aparecen al inicio de alguna palabra del texto."""
    return sum(1 for p in palabras if re.search(r"\b" + re.escape(normal(p)), texto))


def leer_fecha(texto):
    if not texto:
        return None
    try:
        f = email.utils.parsedate_to_datetime(texto.strip())
    except (TypeError, ValueError):
        try:
            f = datetime.fromisoformat(texto.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return f if f.tzinfo else f.replace(tzinfo=timezone.utc)


def buscar_imagen(nodo, descripcion_cruda):
    for tag in (f"{MEDIA}content", f"{MEDIA}thumbnail"):
        for m in nodo.iter(tag):
            url = m.get("url", "")
            if url and m.get("medium", "image") == "image":
                return url
    enc = nodo.find("enclosure")
    if enc is not None and enc.get("type", "").startswith("image"):
        return enc.get("url", "")
    m = re.search(r'<img[^>]+src="([^"]+)"', descripcion_cruda or "")
    return html.unescape(m.group(1)) if m else ""


# ---------------------------------------------------------------- feeds

def leer_feed(datos):
    raiz = ET.fromstring(datos)
    canal = raiz.find("channel")
    fuente_feed = limpiar((canal.findtext("title") if canal is not None
                           else raiz.findtext(f"{ATOM}title")) or "")
    notas = []
    for item in raiz.iter("item"):
        enlace = (item.findtext("link") or "").strip()
        titulo = limpiar(item.findtext("title"))
        fuente = limpiar(item.findtext("source")) or fuente_feed
        if "news.google" in enlace and " - " in titulo:   # "Titular - Medio"
            titulo, _, fuente = titulo.rpartition(" - ")
        cruda = item.findtext("description") or ""
        notas.append({
            "titulo": titulo, "enlace": enlace, "resumen": limpiar(cruda),
            "fecha": leer_fecha(item.findtext("pubDate")
                                or item.findtext("{http://purl.org/dc/elements/1.1/}date")),
            "fuente": fuente, "imagen": buscar_imagen(item, cruda),
        })
    for en in raiz.iter(f"{ATOM}entry"):
        enlace = next((l.get("href", "") for l in en.findall(f"{ATOM}link")
                       if l.get("rel", "alternate") == "alternate"), "")
        cruda = en.findtext(f"{ATOM}summary") or en.findtext(f"{ATOM}content") or ""
        notas.append({
            "titulo": limpiar(en.findtext(f"{ATOM}title")), "enlace": enlace,
            "resumen": limpiar(cruda),
            "fecha": leer_fecha(en.findtext(f"{ATOM}updated") or en.findtext(f"{ATOM}published")),
            "fuente": fuente_feed, "imagen": buscar_imagen(en, cruda),
        })
    for n in notas:
        if normal(n["resumen"]).startswith(normal(n["titulo"])[:40]):
            n["resumen"] = ""            # Google Noticias solo repite el titular
        n["resumen"] = recortar(n["resumen"])
    return [n for n in notas if n["titulo"] and n["enlace"].startswith("http")]


def palabras_fuertes(titulo):
    return {w for w in re.findall(r"[a-z0-9]{5,}", normal(titulo)) if w not in VACIAS}


def clave(titulo):
    return re.sub(r"[^a-z0-9]", "", normal(titulo))[:60]


# ---------------------------------------------------------------- selección

def armar(config, obtener):
    ahora = datetime.now(timezone.utc)
    limite = ahora - timedelta(hours=config.get("horas_maximas", 36))
    evitar = config.get("evitar", [])
    fallidas = []

    # 1. Descargar todo
    por_seccion = {}
    for sec in config["secciones"]:
        listas = []
        for i, url in enumerate(sec["fuentes"]):
            try:
                notas = leer_feed(obtener(url, sec["id"]))
            except Exception as err:
                fallidas.append(f"{url} ({type(err).__name__})")
                continue
            buenas = []
            for n in notas:
                if n["fecha"] and n["fecha"] < limite:
                    continue
                texto = " " + normal(n["titulo"] + " " + n["resumen"]) + " "
                if cuenta(texto, evitar):
                    continue
                n["texto"], n["origen"] = texto, f"{sec['id']}:{i}"
                n["palabras"] = palabras_fuertes(n["titulo"])
                buenas.append(n)
            listas.append(buenas)
        por_seccion[sec["id"]] = listas

    # 2. Qué tan grande es cada historia: cuántos otros medios la están cubriendo
    todas = [n for listas in por_seccion.values() for l in listas for n in l]
    for n in todas:
        otros = {m["origen"] for m in todas
                 if m["origen"] != n["origen"] and len(n["palabras"] & m["palabras"]) >= 3}
        n["cobertura"] = len(otros)

    # 3. Elegir notas por sección. El largo depende del día: entra todo lo que
    #    estén cubriendo al menos `cobertura_minima` medios más, sin pasar de `maximo`,
    #    y siempre al menos `minimo` (lo más importante que haya).
    vistas, usadas, secciones = set(), [], {}
    for sec in config["secciones"]:
        candidatas = [n for l in por_seccion[sec["id"]] for n in l]
        if sec.get("solo_si_es_grande"):
            candidatas = [n for n in candidatas
                          if cuenta(n["texto"], sec.get("grande", [])) or n["cobertura"] >= 2]
        candidatas.sort(key=lambda n: (n["cobertura"], n["fecha"] or limite), reverse=True)
        minimo, maximo = sec.get("minimo", 0), sec.get("maximo", 5)
        corte = sec.get("cobertura_minima", 1)
        elegidas = []
        for n in candidatas:
            if len(elegidas) >= maximo or (len(elegidas) >= minimo and n["cobertura"] < corte):
                break
            if clave(n["titulo"]) in vistas or any(len(n["palabras"] & ya) >= 3 for ya in usadas):
                continue                        # la misma historia contada por otro medio
            vistas.add(clave(n["titulo"]))
            usadas.append(n["palabras"])
            elegidas.append(n)
        secciones[sec["id"]] = elegidas
    return secciones, fallidas


def edicion(secciones):
    """Arma la portada: si en México pasó algo grande, abre con eso.
    La segunda noticia es la más cubierta que quede, sea de México o del mundo."""
    mexico, mundo = secciones.get("mexico", []), secciones.get("mundo", [])
    principal = secundaria = None
    if mexico:
        principal = mexico.pop(0)
    elif mundo:
        principal = mundo.pop(0)
    resto = sorted(mexico + mundo, key=lambda n: n["cobertura"], reverse=True)
    if resto:
        secundaria = resto[0]
        (mexico if secundaria in mexico else mundo).remove(secundaria)

    def limpia(n):
        return None if n is None else {k: n[k] for k in ("titulo", "enlace", "resumen", "fuente", "imagen")}

    return {
        "generada": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "principal": limpia(principal),
        "secundaria": limpia(secundaria),
        "mexico": [limpia(n) for n in mexico],
        "mundo": [limpia(n) for n in mundo],
        "finanzas": [limpia(n) for n in secciones.get("finanzas", [])],
        "buenas": [limpia(n) for n in secciones.get("buenas", [])],
    }


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--local", help="carpeta con archivos de prueba")
    args = p.parse_args()

    config = json.loads((RAIZ / "feeds.json").read_text(encoding="utf-8"))
    if args.local:
        carpeta = Path(args.local)

        def obtener(url, que):
            return (carpeta / f"{que}.xml").read_bytes()
    else:
        def obtener(url, que):
            return descargar(url)

    secciones, fallidas = armar(config, obtener)
    ed = edicion(secciones)
    total = sum(len(v) for k, v in ed.items() if isinstance(v, list)) + bool(ed["principal"]) + bool(ed["secundaria"])

    # Guardar esta edición y borrar las de hace más de ~2 días
    GUARDADAS.mkdir(exist_ok=True)
    ahora = datetime.now(timezone.utc)
    if total:
        (GUARDADAS / f"{ahora:%Y%m%d%H}.json").write_text(json.dumps(ed, ensure_ascii=False), encoding="utf-8")
    for f in GUARDADAS.glob("*.json"):
        try:
            hora = datetime.strptime(f.stem, "%Y%m%d%H").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if ahora - hora > timedelta(hours=HORAS_GUARDADAS):
            f.unlink()
    indice = sorted(
        ({"id": f.stem, "utc": datetime.strptime(f.stem, "%Y%m%d%H").strftime("%Y-%m-%dT%H:00:00Z")}
         for f in GUARDADAS.glob("*.json") if re.fullmatch(r"\d{10}", f.stem)),
        key=lambda x: x["id"])

    # Armar el sitio
    if SALIDA.exists():
        shutil.rmtree(SALIDA)
    SALIDA.mkdir()
    shutil.copytree(GUARDADAS, SALIDA / "ediciones")
    (SALIDA / "ediciones" / "indice.json").write_text(json.dumps(indice), encoding="utf-8")
    for nombre in ("efemerides.json", "cultura.json"):
        shutil.copy(RAIZ / nombre, SALIDA / nombre)
    for archivo in (RAIZ / "pagina").iterdir():      # index.html e íconos
        shutil.copy(archivo, SALIDA / archivo.name)

    print(f"Edición {ahora:%Y-%m-%d %H}:00 UTC: {total} notas · {len(indice)} ediciones guardadas")
    for f in fallidas:
        print(f"  Fuente sin respuesta: {f}", file=sys.stderr)
    if not args.local and not total:
        sys.exit("No se obtuvo ninguna noticia.")


if __name__ == "__main__":
    main()
