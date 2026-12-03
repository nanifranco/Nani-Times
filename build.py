#!/usr/bin/env python3
"""Junta las noticias y guarda una "foto" (edición) en ediciones/AAAAMMDDHH.json.

GitHub lo corre cada hora. La página (pagina/index.html) usa la hora del celular
para mostrar la edición de las 6:00 de donde estés, y arma lo demás (fecha,
efeméride, dato curioso, peso, un día como hoy) con tu fecha local.

    python3 build.py                  # descarga las noticias
    python3 build.py --local carpeta  # usa archivos de prueba (mundo.xml, mexico.xml, ...)
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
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


# ---------------------------------------------------------------- texto de las notas

BASURA = ["suscrib", "newsletter", "boletin", "lee tambien", "te puede interesar", "haz clic", "cookies",
          "todos los derechos", "derechos reservados", "siguenos", "descarga la app", "publicidad",
          "whatsapp", "telegram", "recibe las noticias", "click here", "sign up", "subscribe",
          "relacionad", "mas informacion", "foto:", "imagen:", "getty images", "este articulo fue"]
MAX_CARACTERES = 1800
MAX_PARRAFOS = 7


class _Parrafos(HTMLParser):
    """Junta el texto de los <p> del artículo, saltando menús, pies y anuncios."""
    SALTAR = {"script", "style", "nav", "header", "footer", "aside", "figure", "figcaption", "form", "button", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.saltar = 0
        self.en_article = 0
        self.en_p = False
        self.actual = []
        self.todos, self.del_articulo = [], []
        self.ld = []
        self.en_ld = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and "ld+json" in (a.get("type") or ""):
            self.en_ld = True
            self.ld.append("")
            return
        if tag in self.SALTAR:
            self.saltar += 1
        elif tag == "article":
            self.en_article += 1
        elif tag == "p" and not self.saltar:
            self.en_p, self.actual = True, []
        elif tag == "br" and self.en_p:
            self.actual.append(" ")

    def handle_endtag(self, tag):
        if tag == "script" and self.en_ld:
            self.en_ld = False
            return
        if tag in self.SALTAR and self.saltar:
            self.saltar -= 1
        elif tag == "article" and self.en_article:
            self.en_article -= 1
        elif tag == "p" and self.en_p:
            self.en_p = False
            texto = re.sub(r"\s+", " ", "".join(self.actual)).strip()
            if texto:
                self.todos.append(texto)
                if self.en_article:
                    self.del_articulo.append(texto)

    def handle_data(self, data):
        if self.en_ld:
            self.ld[-1] += data
        elif self.en_p and not self.saltar:
            self.actual.append(data)


def _sirve(p):
    t = normal(p)
    return len(p) >= 70 and not any(b in t for b in BASURA)


def _recortar_parrafos(parrafos):
    salida, total = [], 0
    for p in parrafos:
        if not _sirve(p):
            continue
        salida.append(p)
        total += len(p)
        if total >= MAX_CARACTERES or len(salida) >= MAX_PARRAFOS:
            break
    return salida


def _cuerpo_ld(bloques):
    """Muchos periódicos traen el texto completo en un bloque JSON-LD (articleBody)."""
    def buscar(x):
        if isinstance(x, dict):
            if isinstance(x.get("articleBody"), str) and len(x["articleBody"]) > 200:
                return x["articleBody"]
            for v in x.values():
                r = buscar(v)
                if r:
                    return r
        elif isinstance(x, list):
            for v in x:
                r = buscar(v)
                if r:
                    return r
        return None
    for bloque in bloques:
        try:
            texto = buscar(json.loads(bloque))
        except (ValueError, RecursionError):
            continue
        if texto:
            texto = limpiar(texto)
            partes = re.split(r"(?<=[.!?»])\s+(?=[A-ZÁÉÍÓÚÑ¿¡«\"])", texto)
            # agrupar oraciones en párrafos de ~3
            return [" ".join(partes[i:i + 3]) for i in range(0, len(partes), 3)]
    return []


def parrafos_de_html(documento):
    p = _Parrafos()
    try:
        p.feed(documento)
    except Exception:
        return []
    for candidato in (_cuerpo_ld(p.ld),
                      p.del_articulo if len(p.del_articulo) >= 2 else [],
                      p.todos):
        limpio = _recortar_parrafos(candidato)
        if len(limpio) >= 2 or (limpio and len(limpio[0]) > 300):
            return limpio
    return []


def es_google(n):
    return "news.google." in n["enlace"]


def completar_textos(notas, obtener_articulo):
    """Baja cada artículo elegido y saca sus primeros párrafos."""
    def una(n):
        if n.get("cuerpo") or es_google(n):
            return
        try:
            n["cuerpo"] = parrafos_de_html(obtener_articulo(n["enlace"]).decode("utf-8", "replace"))
        except Exception:
            n["cuerpo"] = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(una, notas))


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
        completo = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
        notas.append({
            "titulo": titulo, "enlace": enlace, "resumen": limpiar(cruda),
            "cuerpo": parrafos_de_html(completo) if completo else [],
            "fecha": leer_fecha(item.findtext("pubDate")
                                or item.findtext("{http://purl.org/dc/elements/1.1/}date")),
            "fuente": fuente, "imagen": buscar_imagen(item, cruda),
        })
    for en in raiz.iter(f"{ATOM}entry"):
        enlace = next((l.get("href", "") for l in en.findall(f"{ATOM}link")
                       if l.get("rel", "alternate") == "alternate"), "")
        cruda = en.findtext(f"{ATOM}summary") or en.findtext(f"{ATOM}content") or ""
        completo = en.findtext(f"{ATOM}content") or ""
        notas.append({
            "titulo": limpiar(en.findtext(f"{ATOM}title")), "enlace": enlace,
            "resumen": limpiar(cruda),
            "cuerpo": parrafos_de_html(completo) if completo else [],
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

    # 3. Candidatas por sección, sin repetir historias, ordenadas por importancia
    vistas, usadas, candidatas = set(), [], {}
    for sec in config["secciones"]:
        lista = [n for l in por_seccion[sec["id"]] for n in l]
        if sec.get("solo_si_es_grande"):
            lista = [n for n in lista if cuenta(n["texto"], sec.get("grande", [])) or n["cobertura"] >= 2]
        for n in lista:
            n["puntos"] = importancia(n, config) + cuenta(n["texto"], sec.get("grande", []))
        # a igual importancia, mejor un medio directo (de ahí se puede sacar el texto)
        lista.sort(key=lambda n: (n["puntos"], not es_google(n), n["fecha"] or limite), reverse=True)
        elegidas = []
        for n in lista:
            if len(elegidas) >= 15:
                break
            if clave(n["titulo"]) in vistas or any(len(n["palabras"] & ya) >= 3 for ya in usadas):
                continue                        # la misma historia contada por otro medio
            if es_google(n):
                alterna = next((m for m in todas if not es_google(m) and len(n["palabras"] & m["palabras"]) >= 3
                                and clave(m["titulo"]) not in vistas), None)
                if alterna:
                    alterna["cobertura"] = max(alterna["cobertura"], n["cobertura"])
                    alterna["puntos"] = max(alterna.get("puntos", 0), n["puntos"])
                    n = alterna
            vistas.add(clave(n["titulo"]))
            usadas.append(n["palabras"])
            elegidas.append(n)
        candidatas[sec["id"]] = elegidas

    # 4. El editor decide qué entra (y qué secciones salen vacías)
    secciones = editor_ia(candidatas, config) or editor_reglas(candidatas, config)
    return secciones, fallidas


def importancia(n, config):
    """Puntaje de un editor por reglas: cuántos medios la cubren + temas de alto impacto - relleno."""
    return (2 * n["cobertura"] + cuenta(n["texto"], config.get("alto_impacto", []))
            - 3 * cuenta(n["texto"], config.get("relleno", [])))


def editor_reglas(candidatas, config):
    secciones = {}
    for sec in config["secciones"]:
        umbral, maximo = sec.get("umbral", 2), sec.get("maximo", 5)
        secciones[sec["id"]] = [n for n in candidatas.get(sec["id"], []) if n["puntos"] >= umbral][:maximo]
    secciones["_editor"] = "reglas"
    return secciones


EDITOR = """Eres el editor en jefe de un periódico personal. La lectora es una universitaria mexicana \
que vive fuera de México y quiere estar bien informada de lo importante del mundo y de México, sin relleno. \
Te paso las notas candidatas de hoy, agrupadas por sección. "medios" es cuántos medios distintos cubren la historia.

Elige como un editor muy exigente. La regla de oro: si dudas, déjala fuera.
- Pregúntate de cada nota: ¿una persona bien informada tiene que saber esto hoy? Si no, fuera.
- Entra solo lo que tiene impacto real y amplio: decisiones de gobiernos, guerras y conflictos, elecciones, \
grandes desastres, economía que mueve mercados o el bolsillo de la gente, avances científicos de consecuencias amplias.
- Descarta: deportes, espectáculos, notas de servicio (tipo de cambio de hoy, clima, trámites), opinión, \
listas y consejos, crímenes aislados, declaraciones sin consecuencias, curiosidades, notas promocionales, \
seguimientos menores de una historia que ya elegiste y cualquier cosa repetida.
- mexico: lo más importante que pasó en México, máximo {max_mexico}. Lo normal son 2 o 3; \
la lectora siempre quiere saber qué pasa en su país, así que solo déjala vacía si de verdad no hubo nada relevante.
- finanzas: solo si de verdad importa (bancos centrales, inflación, aranceles, caídas o subidas fuertes \
de mercados, crisis), máximo {max_finanzas}. Lo normal es que esté vacía o con una.
- buenas: máximo 2, solo si son buenas noticias con sustancia. Si no, lista vacía.
- mundo: lo esencial del mundo, máximo {max_mundo}. Un día normal son 2 o 3.
- Es correcto, y preferible, dejar secciones vacías. Mejor poco y bueno.
- principal: el id de la nota más importante de todas, sea de México o del mundo.

Responde SOLO con JSON: {{"principal": "id", "mexico": ["id"], "mundo": ["id"], "finanzas": ["id"], "buenas": ["id"]}} \
con las notas de cada sección en orden de importancia.

Candidatas:
{candidatas}"""


def editor_ia(candidatas, config):
    """Usa un modelo de GitHub Models como editor. Si no se puede, devuelve None."""
    import os
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        return None
    por_id, lineas = {}, []
    for sid, lista in candidatas.items():
        lineas.append(f"\n[{sid}]")
        for i, n in enumerate(lista):
            nid = f"{sid[:2]}{i}"
            por_id[nid] = n
            lineas.append(f"{nid} | medios: {n['cobertura'] + 1} | {n['fuente']} | {n['titulo']}"
                          + (f" — {n['resumen'][:160]}" if n["resumen"] else ""))
    maximos = {s["id"]: s.get("maximo", 5) for s in config["secciones"]}
    cuerpo = json.dumps({
        "model": config.get("modelo_editor", "openai/gpt-4.1-mini"),
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": EDITOR.format(
            max_mundo=maximos.get("mundo", 5), max_mexico=maximos.get("mexico", 4),
            max_finanzas=maximos.get("finanzas", 2), candidatas="\n".join(lineas))}],
    }).encode()
    req = urllib.request.Request(
        "https://models.github.ai/inference/chat/completions", data=cuerpo,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            respuesta = json.loads(r.read())
        decision = json.loads(respuesta["choices"][0]["message"]["content"])
    except Exception as err:
        print(f"  Editor IA no disponible ({type(err).__name__}); uso el editor por reglas.", file=sys.stderr)
        return None

    secciones, usados = {}, set()
    for sid, lista in candidatas.items():
        ids = [i for i in decision.get(sid, []) if i in por_id and i not in usados and i.startswith(sid[:2])]
        usados.update(ids)
        secciones[sid] = [por_id[i] for i in ids][:maximos.get(sid, 5)]
    p = decision.get("principal")
    if p in por_id:
        nota = por_id[p]
        for sid in ("mexico", "mundo"):
            if nota in secciones.get(sid, []):
                secciones[sid].remove(nota)
                secciones[sid].insert(0, nota)
    if p in por_id:
        secciones["_principal"] = por_id[p]
    secciones["_editor"] = "ia"
    return secciones


def edicion(secciones):
    """Arma la portada. La principal es la que eligió el editor (o lo más grande de México);
    la segunda, lo más importante que quede, sea de México o del mundo."""
    mexico, mundo = secciones.get("mexico", []), secciones.get("mundo", [])
    principal = secundaria = None
    elegida = secciones.get("_principal")
    if elegida is not None and (elegida in mexico or elegida in mundo):
        principal = elegida
        (mexico if elegida in mexico else mundo).remove(elegida)
    else:
        primeras = [l[0] for l in (mexico, mundo) if l]
        if primeras:
            principal = max(primeras, key=lambda n: n.get("puntos", 0))
            (mexico if principal in mexico else mundo).remove(principal)
    opciones = [l[0] for l in (mexico, mundo) if l]
    if opciones:
        secundaria = max(opciones, key=lambda n: n.get("puntos", 0))
        (mexico if secundaria in mexico else mundo).remove(secundaria)

    def limpia(n):
        if n is None:
            return None
        d = {k: n[k] for k in ("titulo", "enlace", "resumen", "fuente", "imagen")}
        d["cuerpo"] = n.get("cuerpo") or []
        if d["cuerpo"] and normal(d["cuerpo"][0]).startswith(normal(d["resumen"])[:60]):
            d["resumen"] = ""                    # no repetir la entrada
        return d

    return {
        "generada": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "principal": limpia(principal),
        "secundaria": limpia(secundaria),
        "mexico": [limpia(n) for n in mexico],
        "mundo": [limpia(n) for n in mundo],
        "finanzas": [limpia(n) for n in secciones.get("finanzas", [])],
        "buenas": [limpia(n) for n in secciones.get("buenas", [])],
        "editor": secciones.get("_editor"),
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

        def obtener_articulo(url):
            return (carpeta / "articulo.html").read_bytes()
    else:
        def obtener(url, que):
            return descargar(url)
        obtener_articulo = descargar

    secciones, fallidas = armar(config, obtener)
    listas = [l for k, l in secciones.items() if not k.startswith("_")]
    completar_textos([n for l in listas for n in l], obtener_articulo)
    con_texto = sum(1 for l in listas for n in l if n.get("cuerpo"))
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

    print(f"Edición {ahora:%Y-%m-%d %H}:00 UTC: {total} notas ({con_texto} con texto, editor: {secciones.get('_editor')}) · {len(indice)} ediciones guardadas")
    for f in fallidas:
        print(f"  Fuente sin respuesta: {f}", file=sys.stderr)
    if not args.local and not total:
        sys.exit("No se obtuvo ninguna noticia.")


if __name__ == "__main__":
    main()
