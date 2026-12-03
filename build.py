#!/usr/bin/env python3
"""Arma la edición del día de El Diario de Nani y la guarda en _site/index.html.

Solo usa la biblioteca estándar de Python.
    python3 build.py                  # descarga las noticias
    python3 build.py --local carpeta  # usa archivos de prueba (mundo.xml, mexico.xml, ...)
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
AGENTE = "Mozilla/5.0 (compatible; ElDiarioDeNani/2.0)"
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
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


# ---------------------------------------------------------------- edición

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

    # 3. Elegir notas por sección (las más cubiertas primero, por turnos entre medios)
    vistas, usadas, secciones = set(), [], {}
    for sec in config["secciones"]:
        listas = por_seccion[sec["id"]]
        for l in listas:
            if sec.get("solo_si_es_grande"):
                l[:] = [n for n in l if cuenta(n["texto"], sec.get("grande", [])) or n["cobertura"] >= 2]
            l.sort(key=lambda n: (n["cobertura"], n["fecha"] or limite), reverse=True)
        elegidas = []
        while len(elegidas) < sec["notas"] and any(listas):
            for l in listas:
                while l:
                    n = l.pop(0)
                    repetida = clave(n["titulo"]) in vistas or \
                        any(len(n["palabras"] & ya) >= 3 for ya in usadas)
                    if not repetida:            # la misma historia contada por otro medio
                        vistas.add(clave(n["titulo"]))
                        usadas.append(n["palabras"])
                        elegidas.append(n)
                        break
                if len(elegidas) >= sec["notas"]:
                    break
        elegidas.sort(key=lambda n: n["cobertura"], reverse=True)
        secciones[sec["id"]] = {"titulo": sec["titulo"], "notas": elegidas}
    return secciones, fallidas


def dia_como_hoy(hoy, obtener):
    """Un hecho de Wikipedia de un día como hoy; si hay uno de México, va primero."""
    url = f"https://es.wikipedia.org/api/rest_v1/feed/onthisday/all/{hoy.month:02d}/{hoy.day:02d}"
    try:
        datos = json.loads(obtener(url, "dia"))
    except Exception:
        return None
    candidatos = []
    for grupo, peso in (("selected", 3), ("events", 2), ("births", 1), ("deaths", 1)):
        for ev in datos.get(grupo, []):
            if not ev.get("text") or not ev.get("year"):
                continue
            mexicano = "mexic" in normal(ev["text"])
            prefijo = {"births": "Nace ", "deaths": "Muere "}.get(grupo, "")
            texto = ev["text"]
            if prefijo:                      # "Laura Esquivel, escritora" -> "Nace Laura Esquivel, escritora"
                texto = prefijo + texto
            candidatos.append(((10 if mexicano else 0) + peso, ev, texto))
    if not candidatos:
        return None
    candidatos.sort(key=lambda c: c[0], reverse=True)
    mejores = [c for c in candidatos if c[0] == candidatos[0][0]][:3]
    _, ev, texto = mejores[hoy.year % len(mejores)]
    enlace = next((pg.get("content_urls", {}).get("desktop", {}).get("page", "")
                   for pg in ev.get("pages", []) if pg.get("content_urls")), "")
    return {"anio": ev.get("year"), "texto": texto, "enlace": enlace}


def efemeride(hoy):
    """La fecha importante de hoy (México o cultura general), si la hay."""
    fechas = json.loads((RAIZ / "efemerides.json").read_text(encoding="utf-8"))
    ef = fechas.get(f"{hoy.month:02d}-{hoy.day:02d}")
    if ef and ef.get("anio"):
        ef = dict(ef, cumple=hoy.year - ef["anio"])
    return ef


def tipo_de_cambio(hoy, obtener):
    """Peso frente al dólar, con aviso si hubo un movimiento importante."""
    inicio = (hoy - timedelta(days=10)).strftime("%Y-%m-%d")
    url = f"https://api.frankfurter.app/{inicio}..?from=USD&to=MXN"
    try:
        tasas = json.loads(obtener(url, "cambio"))["rates"]
        serie = [tasas[f]["MXN"] for f in sorted(tasas)]
        hoy_v, ayer_v, semana_v = serie[-1], serie[-2], serie[max(0, len(serie) - 6)]
    except Exception:
        return None
    dia = (hoy_v - ayer_v) / ayer_v * 100
    semana = (hoy_v - semana_v) / semana_v * 100
    aviso = ""
    # Si el dólar cuesta más pesos, el peso se debilitó
    if abs(dia) >= 1:
        aviso = f"Movimiento importante: el peso se {'debilitó' if dia > 0 else 'fortaleció'} {abs(dia):.1f} % en un día."
    elif abs(semana) >= 2.5:
        aviso = f"Movimiento importante: el peso se {'debilitó' if semana > 0 else 'fortaleció'} {abs(semana):.1f} % en la semana."
    return {"valor": f"{hoy_v:.2f}", "dia": dia, "aviso": aviso}


def historia_de_pais(hoy):
    paises = json.loads((RAIZ / "paises.json").read_text(encoding="utf-8"))
    return paises[hoy.toordinal() % len(paises)]


def cultura_del_dia(hoy):
    """Una palabra, una obra, un concepto y un personaje; rotan cada día."""
    datos = json.loads((RAIZ / "cultura.json").read_text(encoding="utf-8"))
    n = hoy.toordinal()
    return {k: v[n % len(v)] for k, v in datos.items()}


# ---------------------------------------------------------------- HTML

e = html.escape


def fecha_larga(d):
    return f"{DIAS[d.weekday()]} {d.day} de {MESES[d.month - 1]} de {d.year}"


def enlace(n, texto):
    return f'<a href="{e(n["enlace"])}" target="_blank" rel="noopener">{texto}</a>'


def foto(n, clase=""):
    if not n.get("imagen"):
        return ""
    return (f'<figure class="{clase}"><img src="{e(n["imagen"])}" alt="" loading="lazy" '
            f'onerror="this.parentNode.remove()"><figcaption>Foto: {e(n["fuente"])}</figcaption></figure>')


def nota_html(n, con_imagen=False):
    resumen = f'<p class="resumen">{e(n["resumen"])}</p>' if n["resumen"] else ""
    fuente = f'<p class="fuente">{e(n["fuente"])}</p>' if n["fuente"] else ""
    return (f'<article class="nota"><h3>{enlace(n, e(n["titulo"]))}</h3>'
            f'{foto(n) if con_imagen else ""}{resumen}{fuente}</article>')


def seccion_html(titulo, notas, clase="", con_imagen=True):
    if not notas:
        return ""
    cuerpo = "".join(nota_html(n, con_imagen and i == 0) for i, n in enumerate(notas))
    return f'<section class="{clase}"><h2>{e(titulo)}</h2>{cuerpo}</section>'


def render(config, secciones, hoy, dia, cambio, pais, ef=None, cultura=None):
    notas = lambda sid: secciones.get(sid, {"notas": []})["notas"]
    mundo, mexico, finanzas, buenas = notas("mundo"), notas("mexico"), notas("finanzas"), notas("buenas")

    # Si en México pasó algo grande, abre el periódico; si no, abre lo más cubierto del mundo
    if mexico:
        principal, etiqueta, mexico_resto, mundo_resto = mexico[0], "Última hora · México", mexico[1:], mundo
    elif mundo:
        principal, etiqueta, mexico_resto, mundo_resto = mundo[0], "Primera plana", [], mundo[1:]
    else:
        principal, etiqueta, mexico_resto, mundo_resto = None, "", [], []

    total = len(mundo) + len(mexico) + len(finanzas) + len(buenas) + (2 if pais else 0)
    minutos = max(2, round(total * 0.6))

    if principal:
        resumen = e(principal["resumen"]) or "Abre la nota para leerla completa."
        portada = (f'<article class="principal"><p class="antetitulo">{e(etiqueta)}</p>'
                   f'<h2 class="titular">{enlace(principal, e(principal["titulo"]))}</h2>'
                   f'{foto(principal, "foto-principal")}'
                   f'<p class="entrada capitular">{resumen}</p><p class="fuente">{e(principal["fuente"])}</p></article>')
    else:
        portada = '<p class="vacio">Hoy no llegaron noticias. Vuelve mañana.</p>'

    lateral = ""
    if cambio:
        flecha = "▲" if cambio["dia"] > 0 else "▼"
        aviso = f'<p class="aviso">{e(cambio["aviso"])}</p>' if cambio["aviso"] else ""
        lateral += (f'<section class="caja"><h2>Peso frente al dólar</h2>'
                    f'<p class="dolar"><span class="valor">${e(cambio["valor"])}</span> '
                    f'<span class="{"baja" if cambio["dia"] > 0 else "sube"}">{flecha} {abs(cambio["dia"]):.2f} %</span></p>'
                    f'{aviso}<p class="nota-pie">Pesos por dólar · tipo de cambio de referencia.</p></section>')
    if mexico_resto:
        lateral += seccion_html("También en México", mexico_resto, "caja", False)
    if dia:
        texto_dia = e(dia["texto"])
        if dia["enlace"]:
            texto_dia = f'<a href="{e(dia["enlace"])}" target="_blank" rel="noopener">{texto_dia}</a>'
        lateral += (f'<section class="caja efemeride"><h2>Un día como hoy</h2>'
                    f'<p class="anio">{e(str(dia["anio"]))}</p><p>{texto_dia}</p></section>')

    pais_html = ""
    if pais:
        pais_html = (f'<section class="pais"><h2>Historia de un país</h2>'
                     f'<p class="antetitulo">{e(pais["pais"])}</p><h3>{e(pais["titulo"])}</h3>'
                     f'<p class="capitular">{e(pais["texto"])}</p></section>')

    abajo = buenas_html = seccion_html("Buenas noticias", buenas, "buenas")
    abajo = f'<div class="abajo{" una" if not (buenas_html and pais_html) else ""}">{buenas_html}{pais_html}</div>' \
        if (buenas_html or pais_html) else ""

    cultura_html = ""
    if cultura:
        piezas = [("Palabra del día", "palabras"), ("Una obra para conocer", "obras"),
                  ("Un concepto", "conceptos"), ("Un personaje", "personajes")]
        cultura_html = '<section class="cultura"><h2>Cultura general</h2><div class="rejilla">' + "".join(
            f'<article><p class="antetitulo">{e(et)}</p><h3>{e(cultura[k]["titulo"])}</h3>'
            f'<p class="resumen">{e(cultura[k]["texto"])}</p></article>'
            for et, k in piezas if k in cultura) + "</div></section>"

    hoy_es = ""
    if ef:
        cumple = f" · Hoy se cumplen {ef['cumple']} años" if ef.get("cumple") else ""
        hoy_es = (f'<section class="hoyes"><p class="antetitulo">Hoy es · {e(ef["tipo"])}{e(cumple)}</p>'
                  f'<h2 class="titular-hoy">{e(ef["titulo"])}</h2>'
                  f'<p class="capitular">{e(ef["texto"])}</p></section>')

    return PLANTILLA.format(
        hoy_es=hoy_es, cultura=cultura_html,
        nombre=e(config["nombre"]), lema=e(config.get("lema", "")),
        ciudad=e(config.get("ciudad", "")), fecha=e(fecha_larga(hoy)),
        numero=hoy.timetuple().tm_yday, minutos=minutos, hora=e(config.get("hora_edicion", "")),
        portada=portada, lateral=lateral,
        mundo=seccion_html("Mundo", mundo_resto, "mundo"),
        finanzas=seccion_html("Finanzas", finanzas, "finanzas"),
        abajo=abajo,
    )


PLANTILLA = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Diario">
<meta name="theme-color" content="#f3eee2">
<title>{nombre} · {fecha}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=UnifrakturMaguntia&family=Playfair+Display:ital,wght@0,700;0,900;1,700&family=Libre+Caslon+Text:ital,wght@0,400;0,700;1,400&display=swap" rel="stylesheet">
<style>
  :root {{ --papel:#f3eee2; --tinta:#16140f; --gris:#5f5a50; --suave:#c9c0ad; --rojo:#9b1c12; --verde:#1f6b2a; }}
  * {{ box-sizing:border-box; }}
  html {{ background:#d9d2c2; }}
  body {{ margin:0; color:var(--tinta); font-family:"Libre Caslon Text", Georgia, serif; font-size:15.5px; line-height:1.5; }}
  .hoja {{ max-width:1100px; margin:0 auto; padding:22px 28px 50px; background:var(--papel); min-height:100vh;
          background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2'/%3E%3CfeColorMatrix values='0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 .06 0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)'/%3E%3C/svg%3E");
          box-shadow:0 0 30px rgba(0,0,0,.18); }}
  a {{ color:inherit; text-decoration:none; }}
  a:hover {{ text-decoration:underline; text-decoration-thickness:1px; }}

  .orejas {{ display:flex; justify-content:space-between; font-size:11px; font-style:italic; color:var(--gris); }}
  .orejas div {{ border:1px solid var(--tinta); padding:4px 8px; max-width:170px; text-align:center; line-height:1.3; }}
  .cabecera {{ font-family:"UnifrakturMaguntia", "Old English Text MT", serif; font-weight:400;
              font-size:clamp(40px, 9vw, 94px); text-align:center; margin:2px 0; line-height:1.05; }}
  .fecha {{ display:flex; justify-content:space-between; border-top:3px double var(--tinta);
           border-bottom:3px double var(--tinta); padding:5px 2px; font-size:11px; text-transform:uppercase; letter-spacing:.09em; }}

  .portada {{ display:grid; grid-template-columns:2fr 1fr; margin-top:18px; border-bottom:2px solid var(--tinta); padding-bottom:16px; }}
  .portada > .principal {{ padding-right:22px; border-right:1px solid var(--tinta); }}
  .portada > aside {{ padding-left:22px; }}
  .cuerpo {{ display:grid; grid-template-columns:2fr 1fr; margin-top:16px; }}
  .cuerpo > .mundo {{ padding-right:22px; column-count:2; column-gap:30px; column-rule:1px solid var(--suave); }}
  .cuerpo > .finanzas {{ padding-left:22px; border-left:1px solid var(--tinta); }}
  .cuerpo > .finanzas:first-child {{ border:0; padding:0; grid-column:1 / -1; }}
  .mundo h2 {{ column-span:all; }}
  .mundo .nota {{ break-inside:avoid; }}
  .abajo {{ display:grid; grid-template-columns:1fr 1fr; margin-top:18px; border-top:2px solid var(--tinta); padding-top:14px; }}
  .abajo > *:first-child {{ padding-right:22px; border-right:1px solid var(--tinta); }}
  .abajo > *:last-child {{ padding-left:22px; }}
  .abajo.una {{ grid-template-columns:1fr; }}
  .abajo.una > * {{ padding:0; border:0; }}

  h2 {{ font-family:"Playfair Display", Georgia, serif; font-size:13px; letter-spacing:.22em; text-transform:uppercase;
       text-align:center; margin:0 0 12px; border-top:1px solid var(--tinta); border-bottom:1px solid var(--tinta); padding:4px 0; }}
  .antetitulo {{ font-size:11px; letter-spacing:.16em; text-transform:uppercase; color:var(--rojo); font-weight:700; margin:0 0 6px; }}
  .titular {{ font-family:"Playfair Display", Georgia, serif; font-weight:900; font-size:clamp(30px, 4.6vw, 50px);
             line-height:1.04; letter-spacing:-.01em; text-transform:none; text-align:left; border:0; padding:0; margin:0 0 14px; }}
  .entrada {{ font-size:18px; margin:0 0 8px; text-align:left; }}
  .capitular {{ text-align:justify; hyphens:auto; }}
  .capitular::first-letter {{ float:left; font-family:"Playfair Display", serif; font-weight:900;
                              font-size:60px; line-height:.82; padding:6px 8px 0 0; }}
  .nota {{ border-bottom:1px solid var(--suave); padding-bottom:12px; margin-bottom:12px; }}
  .nota:last-child {{ border-bottom:0; margin-bottom:0; }}
  h3 {{ font-family:"Playfair Display", Georgia, serif; font-weight:700; font-size:20px; line-height:1.18; margin:0 0 6px; }}
  .resumen {{ margin:0 0 4px; text-align:justify; hyphens:auto; }}
  .fuente {{ font-size:10.5px; letter-spacing:.1em; text-transform:uppercase; color:var(--gris); margin:0; }}
  figure {{ margin:8px 0 10px; }}
  figure img {{ width:100%; display:block; aspect-ratio:3/2; object-fit:cover; border:1px solid var(--tinta);
               filter:grayscale(1) contrast(1.15) sepia(.12); }}
  .foto-principal img {{ aspect-ratio:16/9; }}
  figcaption {{ font-size:11px; font-style:italic; color:var(--gris); margin-top:3px; }}

  .hoyes {{ margin-top:16px; padding:16px 0 18px; border-bottom:2px solid var(--tinta); }}
  .titular-hoy {{ font-family:"Playfair Display", Georgia, serif; font-weight:900; font-style:italic;
                 font-size:clamp(26px, 3.6vw, 38px); line-height:1.1; text-transform:none; letter-spacing:0;
                 text-align:left; border:0; padding:0; margin:0 0 12px; }}
  .hoyes .capitular {{ column-count:3; column-gap:30px; column-rule:1px solid var(--suave); margin:0; font-size:16px; }}
  .cultura {{ margin-top:16px; padding-bottom:16px; border-bottom:2px solid var(--tinta); }}
  .cultura .rejilla {{ display:grid; grid-template-columns:repeat(4, 1fr); }}
  .cultura article {{ padding:0 16px; border-left:1px solid var(--suave); }}
  .cultura article:first-child {{ padding-left:0; border-left:0; }}
  .cultura article:last-child {{ padding-right:0; }}
  .cultura h3 {{ font-style:italic; }}
  .dolar {{ margin:2px 0; font-size:15px; }}
  .dolar .valor {{ font-family:"Playfair Display", serif; font-weight:900; font-size:34px; margin-right:6px; }}
  .aviso {{ margin:6px 0 0; padding:6px 8px; border:1px solid var(--rojo); color:var(--rojo); font-weight:700; font-size:13px; }}
  .caja {{ margin-bottom:18px; }}
  .cambio {{ width:100%; border-collapse:collapse; font-size:14px; }}
  .cambio td {{ padding:5px 0; border-bottom:1px dotted var(--suave); }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; padding-left:8px !important; }}
  .sube {{ color:var(--verde); }} .baja {{ color:var(--rojo); }}
  .nota-pie {{ font-size:11px; font-style:italic; color:var(--gris); margin:6px 0 0; }}
  .efemeride .anio {{ font-family:"Playfair Display", serif; font-weight:900; font-size:36px; margin:0; line-height:1; }}
  .efemeride p {{ margin:4px 0 0; }}
  .buenas h2 {{ color:var(--verde); }}
  .buenas h3::before {{ content:"☀ "; color:var(--verde); }}
  .pais h3 {{ font-size:25px; font-style:italic; }}

  footer {{ margin-top:30px; text-align:center; border-top:3px double var(--tinta); padding-top:18px; }}
  .fin {{ font-family:"UnifrakturMaguntia", serif; font-size:36px; margin:0; }}
  footer p {{ margin:4px 0; color:var(--gris); font-style:italic; }}
  .vacio {{ text-align:center; color:var(--gris); }}

  @media (max-width:1000px) {{ .cultura .rejilla {{ grid-template-columns:1fr 1fr; row-gap:16px; }} .cultura article {{ padding:0 14px 0 0; border:0; }} }}
  @media (max-width:820px) {{
    .hoja {{ padding:14px 16px 40px; }}
    .orejas, .fecha span:nth-child(2) {{ display:none; }}
    .portada, .cuerpo, .abajo {{ grid-template-columns:1fr; }}
    .portada > *, .cuerpo > *, .abajo > * {{ padding:0 !important; border:0 !important; }}
    .portada > aside, .cuerpo > * + *, .abajo > * + * {{ margin-top:16px; border-top:2px solid var(--tinta) !important; padding-top:14px !important; }}
    .cuerpo > .mundo, .hoyes .capitular {{ column-count:1; }}
    .cultura .rejilla {{ grid-template-columns:1fr; }}
    .cultura article {{ padding:0 !important; border:0; }}
    .cultura article + article {{ margin-top:14px; padding-top:12px !important; border-top:1px solid var(--suave); }}
  }}
</style>
</head>
<body>
<div class="hoja">
  <div class="orejas"><div>«{lema}»</div><div>Edición diaria · Noticias, historia y cultura general</div></div>
  <h1 class="cabecera">{nombre}</h1>
  <div class="fecha"><span>{ciudad} · {fecha}</span><span>Edición n.º {numero}</span><span>Lectura: {minutos} min</span></div>

  {hoy_es}
  <div class="portada">{portada}<aside>{lateral}</aside></div>
  {cultura}
  <div class="cuerpo">{mundo}{finanzas}</div>
  {abajo}

  <footer>
    <p class="fin">{nombre}</p>
    <p>La siguiente edición sale mañana a las {hora}.</p>
  </footer>
</div>
</body>
</html>
"""


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--local", help="carpeta con archivos de prueba")
    args = p.parse_args()

    config = json.loads((RAIZ / "feeds.json").read_text(encoding="utf-8"))
    hoy = datetime.now(ZoneInfo(config.get("zona_horaria", "UTC")))

    if args.local:
        carpeta = Path(args.local)

        def obtener(url, que):
            return (carpeta / f"{que}.{'json' if que in ('dia', 'cambio') else 'xml'}").read_bytes()
    else:
        def obtener(url, que):
            return descargar(url)

    secciones, fallidas = armar(config, obtener)
    dia = dia_como_hoy(hoy, obtener)
    cambio = tipo_de_cambio(hoy, obtener)
    pais = historia_de_pais(hoy)
    cultura = cultura_del_dia(hoy)
    ef = efemeride(hoy)

    SALIDA.mkdir(exist_ok=True)
    (SALIDA / "index.html").write_text(render(config, secciones, hoy, dia, cambio, pais, ef, cultura), encoding="utf-8")

    for s in secciones.values():
        print(f"{s['titulo']}: {len(s['notas'])} notas")
    print(f"Un día como hoy: {'sí' if dia else 'no'} · Tipo de cambio: {'sí' if cambio else 'no'} · "
          f"Historia de un país: {pais['pais'] if pais else 'hoy no'} · "
          f"Fecha importante: {ef['titulo'] if ef else 'hoy no'}")
    for f in fallidas:
        print(f"  Fuente sin respuesta: {f}", file=sys.stderr)
    if not args.local and not any(s["notas"] for s in secciones.values()):
        sys.exit("No se obtuvo ninguna noticia.")


if __name__ == "__main__":
    main()
