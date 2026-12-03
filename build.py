#!/usr/bin/env python3
"""Arma la edición del día a partir de feeds.json y la guarda en _site/index.html.

Solo usa la biblioteca estándar de Python. Uso:
    python3 build.py                 # descarga los feeds de internet
    python3 build.py --local carpeta # usa archivos .xml locales (para probar)
"""
import argparse
import email.utils
import html
import json
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent
SALIDA = RAIZ / "_site"
AGENTE = "Mozilla/5.0 (compatible; ElDiarioDeNani/1.0)"
ATOM = "{http://www.w3.org/2005/Atom}"

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


# ---------- Descarga y lectura de feeds ----------

def descargar(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": AGENTE})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def limpiar(texto: str) -> str:
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    texto = html.unescape(texto)
    return re.sub(r"\s+", " ", texto).strip()


def recortar(texto: str, n: int = 230) -> str:
    if len(texto) <= n:
        return texto
    corte = texto[:n].rsplit(" ", 1)[0].rstrip(",;:.")
    return corte + "…"


def leer_fecha(texto: str):
    if not texto:
        return None
    texto = texto.strip()
    try:
        f = email.utils.parsedate_to_datetime(texto)
    except (TypeError, ValueError):
        try:
            f = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            return None
    if f.tzinfo is None:
        f = f.replace(tzinfo=timezone.utc)
    return f


def nombre_fuente(raiz) -> str:
    canal = raiz.find("channel")
    t = canal.findtext("title") if canal is not None else raiz.findtext(f"{ATOM}title")
    return limpiar(t or "")


def leer_feed(datos: bytes):
    """Devuelve una lista de dicts: titulo, enlace, resumen, fecha, fuente."""
    raiz = ET.fromstring(datos)
    fuente_feed = nombre_fuente(raiz)
    notas = []

    # RSS 2.0
    for item in raiz.iter("item"):
        titulo = limpiar(item.findtext("title"))
        fuente = limpiar(item.findtext("source")) or fuente_feed
        # Google Noticias pone " - Medio" al final del título
        if "news.google" in (item.findtext("link") or "") and " - " in titulo:
            titulo, _, fuente = titulo.rpartition(" - ")
        notas.append({
            "titulo": titulo,
            "enlace": (item.findtext("link") or "").strip(),
            "resumen": limpiar(item.findtext("description")),
            "fecha": leer_fecha(item.findtext("pubDate")
                                or item.findtext("{http://purl.org/dc/elements/1.1/}date")),
            "fuente": fuente,
        })

    # Atom
    for entry in raiz.iter(f"{ATOM}entry"):
        enlace = ""
        for l in entry.findall(f"{ATOM}link"):
            if l.get("rel", "alternate") == "alternate":
                enlace = l.get("href", "")
                break
        notas.append({
            "titulo": limpiar(entry.findtext(f"{ATOM}title")),
            "enlace": enlace,
            "resumen": limpiar(entry.findtext(f"{ATOM}summary")
                               or entry.findtext(f"{ATOM}content")),
            "fecha": leer_fecha(entry.findtext(f"{ATOM}updated")
                                or entry.findtext(f"{ATOM}published")),
            "fuente": fuente_feed,
        })

    for n in notas:
        # Si el resumen solo repite el título (pasa en Google Noticias), se quita
        if n["resumen"].lower().startswith(n["titulo"].lower()[:40]):
            n["resumen"] = ""
        n["resumen"] = recortar(n["resumen"])
    return [n for n in notas if n["titulo"] and n["enlace"].startswith("http")]


def clave(titulo: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normal(titulo))[:60]


def normal(texto: str) -> str:
    """minúsculas y sin acentos, para comparar palabras clave."""
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def cuenta(texto: str, palabras) -> int:
    # \b al inicio: "arte" cuenta en "artes" pero no en "parte"
    return sum(1 for p in palabras if re.search(r"\b" + re.escape(normal(p)), texto))


# ---------- Armado de la edición ----------

def armar_secciones(config, obtener, historia, hoy):
    ahora = datetime.now(timezone.utc)
    limite = ahora - timedelta(hours=config.get("horas_maximas", 48))
    por_seccion = config.get("notas_por_seccion", 3)
    intereses = config.get("intereses", [])
    evitar = config.get("evitar", [])
    vistas = set()
    secciones, fallidas = [], []

    for sec in config["secciones"]:
        palabras = sec.get("palabras")
        listas = []
        for url in sec["fuentes"]:
            try:
                notas = leer_feed(obtener(url))
            except Exception as e:  # una fuente caída no tumba la edición
                fallidas.append(f"{url} ({type(e).__name__})")
                continue
            buenas = []
            for n in notas:
                if n["fecha"] is not None and n["fecha"] < limite:
                    continue
                texto = " " + normal(n["titulo"] + " " + n["resumen"]) + " "
                if cuenta(texto, evitar):
                    continue                      # deportes, farándula, en vivo...
                if palabras and not cuenta(texto, palabras):
                    continue                      # no es del tema: no interesa
                n["puntos"] = cuenta(texto, intereses)
                buenas.append(n)
            # Primero lo que más toca tus intereses; a igual interés, lo más reciente
            buenas.sort(key=lambda n: (n["puntos"], n["fecha"] or limite), reverse=True)
            listas.append(buenas)

        # Toma por turnos de cada fuente para no depender de un solo medio
        elegidas = []
        while len(elegidas) < por_seccion and any(listas):
            for lista in listas:
                while lista:
                    n = lista.pop(0)
                    k = clave(n["titulo"])
                    if k not in vistas:
                        vistas.add(k)
                        elegidas.append(n)
                        break
                if len(elegidas) >= por_seccion:
                    break

        # Si no hubo suficiente noticia que valga la pena, un tramo de historia
        tramo = None
        if len(elegidas) < por_seccion:
            tramo = elegir_tramo(historia, sec.get("tema", "general"), hoy)
        if elegidas or tramo:
            secciones.append({"titulo": sec["titulo"], "notas": elegidas, "tramo": tramo})
    return secciones, fallidas


def elegir_tramo(historia, tema, hoy):
    """Un tramo por tema, que va rotando día con día sin repetirse hasta agotar la lista."""
    del_tema = [h for h in historia if h["tema"] == tema] or \
               [h for h in historia if h["tema"] == "general"]
    if not del_tema:
        return None
    return del_tema[hoy.toordinal() % len(del_tema)]


def dia_como_hoy(hoy, obtener, intereses):
    """Un hecho de Wikipedia de un día como hoy (si falla, la edición sale igual)."""
    url = ("https://es.wikipedia.org/api/rest_v1/feed/onthisday/selected/"
           f"{hoy.month:02d}/{hoy.day:02d}")
    try:
        datos = json.loads(obtener(url))
        eventos = datos.get("selected") or datos.get("events") or []
    except Exception:
        return None
    if not eventos:
        return None
    eventos.sort(key=lambda ev: cuenta(" " + normal(ev.get("text", "")) + " ", intereses),
                 reverse=True)
    mejores = eventos[:3]
    ev = mejores[hoy.year % len(mejores)]
    enlace = ""
    for pag in ev.get("pages", []):
        enlace = pag.get("content_urls", {}).get("desktop", {}).get("page", "")
        if enlace:
            break
    return {"anio": ev.get("year"), "texto": ev.get("text", ""), "enlace": enlace}


def fecha_larga(d: datetime) -> str:
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]} de {d.year}"


def render(config, secciones, hoy, dia) -> str:
    total = sum(len(s["notas"]) + (1 if s["tramo"] else 0) for s in secciones)
    minutos = max(1, round(total * 0.5))
    e = html.escape

    bloques = []
    for i, s in enumerate(secciones):
        notas_html = []
        for j, n in enumerate(s["notas"]):
            principal = " principal" if i == 0 and j == 0 and len(s["notas"]) > 1 else ""
            resumen = f'<p class="resumen">{e(n["resumen"])}</p>' if n["resumen"] else ""
            fuente = f'<span class="fuente">{e(n["fuente"])}</span>' if n["fuente"] else ""
            notas_html.append(
                f'<article class="nota{principal}">'
                f'<h3><a href="{e(n["enlace"])}" target="_blank" rel="noopener">{e(n["titulo"])}</a></h3>'
                f'{resumen}{fuente}</article>'
            )
        if s["tramo"]:
            t = s["tramo"]
            notas_html.append(
                f'<article class="nota tramo"><span class="etiqueta">Tramo de historia</span>'
                f'<h3>{e(t["titulo"])}</h3><p class="resumen">{e(t["texto"])}</p></article>'
            )
        bloques.append(
            f'<section><h2>{e(s["titulo"])}</h2><div class="notas">{"".join(notas_html)}</div></section>'
        )

    if dia:
        texto_dia = e(dia["texto"])
        if dia["enlace"]:
            texto_dia = f'<a href="{e(dia["enlace"])}" target="_blank" rel="noopener">{texto_dia}</a>'
        bloques.insert(0, f'<aside class="dia"><span class="etiqueta">Un día como hoy, en {e(str(dia["anio"]))}</span>'
                          f'<p>{texto_dia}</p></aside>')

    cuerpo = "".join(bloques) or '<p class="vacio">Hoy no llegaron noticias. Vuelve mañana.</p>'
    return PLANTILLA.format(
        nombre=e(config["nombre"]),
        lema=e(config.get("lema", "")),
        fecha=e(fecha_larga(hoy)),
        numero=hoy.timetuple().tm_yday,
        total=total,
        minutos=minutos,
        hora=e(config.get("hora_edicion", "")),
        cuerpo=cuerpo,
    )


PLANTILLA = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{nombre} · {fecha}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Source+Serif+4:opsz,wght@8..60,400;8..60,600&display=swap" rel="stylesheet">
<style>
  :root {{ --papel:#f6f1e7; --tinta:#1b1a17; --gris:#6b665c; --linea:#cfc6b4; --acento:#8c2f1b; --caja:#ede5d4; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --papel:#16150f; --tinta:#ece6d8; --gris:#a39d8f; --linea:#3a372f; --acento:#e08a6d; --caja:#201e17; }}
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--papel); color:var(--tinta);
         font-family:"Source Serif 4", Georgia, serif; font-size:17px; line-height:1.5; }}
  .hoja {{ max-width:860px; margin:0 auto; padding:28px 20px 60px; }}
  header {{ text-align:center; border-bottom:3px double var(--tinta); padding-bottom:14px; }}
  .datos {{ display:flex; justify-content:space-between; font-size:12px; letter-spacing:.08em;
           text-transform:uppercase; color:var(--gris); border-bottom:1px solid var(--tinta);
           padding-bottom:6px; margin-bottom:14px; }}
  h1 {{ font-family:"Playfair Display", Georgia, serif; font-weight:900; font-size:clamp(38px,9vw,68px);
       line-height:1; margin:6px 0 8px; letter-spacing:-.01em; }}
  .lema {{ font-style:italic; color:var(--gris); margin:0; }}
  section {{ margin-top:30px; }}
  h2 {{ font-family:"Playfair Display", Georgia, serif; font-size:13px; letter-spacing:.18em;
       text-transform:uppercase; border-top:2px solid var(--tinta); border-bottom:1px solid var(--linea);
       padding:6px 0; margin:0 0 14px; color:var(--acento); }}
  .notas {{ display:grid; grid-template-columns:repeat(2, 1fr); gap:18px 28px; }}
  .nota {{ border-bottom:1px solid var(--linea); padding-bottom:14px; }}
  .nota.principal {{ grid-column:1 / -1; }}
  .nota.principal h3 {{ font-size:30px; }}
  h3 {{ font-family:"Playfair Display", Georgia, serif; font-weight:700; font-size:20px;
       line-height:1.2; margin:0 0 6px; }}
  h3 a {{ color:inherit; text-decoration:none; }}
  h3 a:hover {{ text-decoration:underline; text-decoration-thickness:1px; }}
  .resumen {{ margin:0 0 6px; }}
  .fuente {{ font-size:12px; letter-spacing:.06em; text-transform:uppercase; color:var(--gris); }}
  footer {{ margin-top:44px; text-align:center; border-top:3px double var(--tinta); padding-top:22px; }}
  .fin {{ font-family:"Playfair Display", Georgia, serif; font-size:26px; margin:0 0 6px; }}
  footer p {{ color:var(--gris); margin:4px 0; }}
  .etiqueta {{ display:block; font-size:11px; letter-spacing:.14em; text-transform:uppercase;
              color:var(--acento); margin-bottom:6px; }}
  .tramo {{ background:var(--caja); padding:14px 16px; border:1px solid var(--linea); }}
  .tramo h3 {{ font-style:italic; }}
  .dia {{ margin-top:22px; padding:12px 0; border-bottom:1px solid var(--linea); text-align:center; }}
  .dia p {{ margin:0; font-style:italic; }}
  .dia a {{ color:inherit; text-decoration:none; }}
  .vacio {{ text-align:center; color:var(--gris); margin-top:40px; }}
  @media (max-width:640px) {{
    .notas {{ grid-template-columns:1fr; }}
    .nota.principal h3 {{ font-size:25px; }}
    .datos span:nth-child(2) {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="hoja">
  <header>
    <div class="datos"><span>Edición n.º {numero}</span><span>{total} notas · {minutos} min de lectura</span><span>{fecha}</span></div>
    <h1>{nombre}</h1>
    <p class="lema">{lema}</p>
  </header>
  {cuerpo}
  <footer>
    <p class="fin">Fin de la edición.</p>
    <p>Ya estás al día. No hay nada más que ver aquí.</p>
    <p>La siguiente edición sale mañana a las {hora}.</p>
  </footer>
</div>
</body>
</html>
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--local", help="carpeta con archivos .xml para probar sin internet")
    args = p.parse_args()

    config = json.loads((RAIZ / "feeds.json").read_text(encoding="utf-8"))

    if args.local:
        archivos = sorted(Path(args.local).glob("*.xml"))
        mapa, i = {}, 0
        for sec in config["secciones"]:
            for url in sec["fuentes"]:
                mapa[url] = archivos[i % len(archivos)]
                i += 1
        def obtener(url):
            if "wikipedia" in url:
                return (Path(args.local) / "dia.json").read_bytes()
            return mapa[url].read_bytes()
    else:
        obtener = descargar

    historia = json.loads((RAIZ / "historia.json").read_text(encoding="utf-8"))
    hoy = datetime.now(ZoneInfo(config.get("zona_horaria", "UTC")))

    secciones, fallidas = armar_secciones(config, obtener, historia, hoy)
    dia = dia_como_hoy(hoy, obtener, config.get("intereses", []))
    SALIDA.mkdir(exist_ok=True)
    (SALIDA / "index.html").write_text(render(config, secciones, hoy, dia), encoding="utf-8")

    total = sum(len(s["notas"]) for s in secciones)
    tramos = sum(1 for s in secciones if s["tramo"])
    print(f"Edición lista: {total} notas y {tramos} tramos de historia en {len(secciones)} secciones.")
    for f in fallidas:
        print(f"  Fuente sin respuesta: {f}", file=sys.stderr)
    if total == 0 and not args.local:
        sys.exit("No se obtuvo ninguna noticia.")


if __name__ == "__main__":
    main()
