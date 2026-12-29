"""Rotativa: lee los RSS de los periódicos y prepara la web en _site/. Solo usa Python estándar."""
import html, json, re, shutil, sys, unicodedata, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

# Para añadir un periódico: (nombre, dominio, idioma, dirección del RSS o "" para que lo busque solo)
MEDIOS = [
    ("elDiario.es", "eldiario.es", "es", "https://www.eldiario.es/rss/"),
    ("Público", "publico.es", "es", ""),
    ("infoLibre", "infolibre.es", "es", "https://www.infolibre.es/rss/"),
    ("El Salto", "elsaltodiario.com", "es", "https://www.elsaltodiario.com/general/feed"),
    ("La Marea", "lamarea.com", "es", "https://www.lamarea.com/feed/"),
    ("Página 12", "pagina12.com.ar", "es", ""),
    ("The Guardian", "theguardian.com", "en", "https://www.theguardian.com/world/rss"),
    ("Democracy Now!", "democracynow.org", "en", "https://www.democracynow.org/democracynow.rss"),
    ("Common Dreams", "commondreams.org", "en", "https://www.commondreams.org/feeds/feed.rss"),
    ("Jacobin", "jacobin.com", "en", "https://jacobin.com/feed/"),
    ("il manifesto", "ilmanifesto.it", "it", "https://cms.ilmanifesto.it/feed"),
    ("Mediapart", "mediapart.fr", "fr", "https://www.mediapart.fr/articles/feed"),
    ("taz", "taz.de", "de", "https://taz.de/!p4608;rss/"),
]
ESPANA = {"eldiario.es", "publico.es", "infolibre.es", "elsaltodiario.com", "lamarea.com"}
HORAS, POR_MEDIO = 48, 10

# Palabras que deciden la sección. Se comparan con el titular, la dirección y las etiquetas, sin tildes.
ECONOMIA = r"econom|laboral|salari|sueldo|empleo|desempleo|paro\b|huelga|sindica|inflacion|pension|jubila|alquiler|hipoteca|banco central|bce\b|ibex|bolsa\b|arancel|fiscal|impuesto|pib\b|deuda|tipos de interes|strike\b|wage|worker|inflation|tariff|federal reserve|tax|jobs\b|lavoro|sciopero|inflazione|greve|salaire|streik|wirtschaft"
POLITICA = r"politic|gobierno|congreso|senado|investidura|eleccion|parlament|ministr|moncloa|psoe|pp\b|vox\b|sumar\b|podemos\b|erc\b|junts|bildu|pnv\b|bng\b|feijoo|sanchez|abascal|ayuso|moreno bonilla|supremo|constitucional|cgpj|fiscalia|audiencia nacional|rey\b|felipe vi"
FUERA = r"internacional|/world/|/mundo/|global|eeuu|ee\.? ?uu|estados unidos|trump|cuba|gaza|israel|palestin|ucrania|rusia|putin|china|iran|venezuela|argentin|milei|mexico|onu\b|otan\b|union europea|bruselas|francia|alemania|italia|reino unido"

VACIAS = set("""para como pero este esta estos estas desde hasta entre sobre tras contra cuando donde porque quien
todo todos toda mas menos muy sin con por los las del una uno que sus son han hay ser fue asi ante cada dice segun
the and for with from that this have has are was were will after over into about their they what who how why
della dello delle degli alla sono che non per dans pour avec les des une sur est der die das und mit von den
ultima hora directo noticias nuevo nueva anos dia dias gobierno""".split())
AGENTE = "Mozilla/5.0 (compatible; Rotativa/1.0; lector RSS personal)"


def bajar(url):
    r = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/html;q=0.8, */*;q=0.5"})
    with urllib.request.urlopen(r, timeout=25) as f:
        return f.read(12_000_000), f.geturl()

def limpio(t, n):
    t = re.sub(r"<[^>]+>", " ", html.unescape(t or ""))
    t = re.sub(r"\s+", " ", html.unescape(t)).strip()
    t = re.sub(r"\s*(The post|The first appeared|first appeared on|L'articolo|Continue reading).*$", "", t)
    t = re.sub(r"\s*La entrada .{1,300}?(se public[oó]|aparece|apareció) (primero|antes|por primera vez)\b.*$", "", t)
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0].rstrip(",;:. ") + "…"

def plano(t):
    return unicodedata.normalize("NFD", t.lower()).encode("ascii", "ignore").decode()

def fecha(t):
    t = (t or "").strip()
    for f in (parsedate_to_datetime, lambda x: datetime.fromisoformat(x.replace("Z", "+00:00"))):
        try:
            d = f(t)
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        except (ValueError, TypeError, IndexError):
            pass

def leer(datos):
    raiz, salida = ET.fromstring(datos.strip()), []
    for n in raiz.iter():
        if n.tag.split("}")[-1] not in ("item", "entry"):
            continue
        c, enlace, temas = {}, "", []
        for h in n:
            k = h.tag.split("}")[-1]
            if k == "link":
                if h.get("rel", "alternate") == "alternate":
                    enlace = enlace or h.get("href") or (h.text or "").strip()
            elif k == "category":
                temas.append(h.get("term") or h.text or "")
            elif k == "keywords":
                temas.append(h.text or "")
            elif h.text:
                c.setdefault(k, h.text)
        f = fecha(c.get("pubDate") or c.get("published") or c.get("updated") or c.get("date"))
        titulo = limpio(c.get("title"), 200)
        if titulo and f and enlace.startswith(("https://", "http://")):
            salida.append({"t": titulo, "s": limpio(c.get("description") or c.get("summary"), 220),
                           "url": enlace.replace("http://", "https://", 1), "f": f, "k": " ".join(temas)})
    return salida

def descubrir(dominio):
    datos, base = bajar(f"https://www.{dominio}/")
    for e in re.findall(r"<link\b[^>]*>", datos.decode("utf-8", "ignore"), re.I):
        if re.search(r"application/(rss|atom)\+xml", e, re.I):
            m = re.search(r"""href=["']?([^"'\s>]+)""", e)
            if m:
                yield urllib.parse.urljoin(base, html.unescape(m[1]))

def seccion(x, dominio):
    ruta = plano(urllib.parse.urlparse(x["url"]).path)
    texto = plano(f"{x['t']} {x['k']}") + " " + ruta
    hay = lambda patron, t=texto: re.search(r"(?<![a-z])(?:" + patron.replace("/world/", "world/").replace("/mundo/", "mundo/") + ")", t)
    fuera = dominio not in ESPANA or hay(FUERA)
    if re.match(r"/politica/", ruta):
        return "Política"
    if re.match(r"/internacional/", ruta):
        return "Internacional"
    if hay(ECONOMIA):
        return "Economía internacional" if fuera else "Economía nacional"
    if fuera:
        return "Internacional"
    return "Política" if hay(POLITICA) else "España"

def medio(m):
    nombre, dominio, idioma, rss = m
    ahora = datetime.now(timezone.utc)
    def fuentes():
        if rss:
            yield rss
        try:
            yield from descubrir(dominio)
        except Exception as e:
            print(f"   {nombre}: portada no accesible ({e})")
        q = urllib.parse.quote(f"site:{dominio} when:1d")
        yield f"https://news.google.com/rss/search?q={q}&hl=es&gl=ES&ceid=ES:es"
    for url in fuentes():
        try:
            todo = leer(bajar(url)[0])
        except Exception as e:
            print(f"   {nombre}: falla {url} ({e})")
            continue
        vistos, bien = set(), []
        for x in sorted(todo, key=lambda x: x["f"], reverse=True):
            if not ahora - timedelta(hours=HORAS) < x["f"] < ahora + timedelta(hours=1) or x["url"] in vistos:
                continue
            vistos.add(x["url"])
            if "news.google.com" in url:
                x["t"], x["s"] = re.sub(r"\s+[-|]\s+[^-|]{2,40}$", "", x["t"]), ""
            if x["s"].startswith(x["t"]):
                x["s"] = ""
            bien.append({**x, "src": nombre, "lang": idioma, "sec": seccion(x, dominio)})
        if bien:
            print(f"OK {nombre}: {len(bien)} noticias")
            return bien[:POR_MEDIO]
    print(f"-- {nombre}: sin noticias recientes")
    return []

def ordenar(items):
    """Puntúa más lo reciente y los temas que repiten varios periódicos."""
    ahora, medios = datetime.now(timezone.utc), {}
    for x in items:
        x["p"] = {w for w in re.findall(r"[a-z]{4,}", plano(x["t"])) if w not in VACIAS}
        for w in x["p"]:
            medios.setdefault(w, set()).add(x["src"])
    for x in items:
        eco = sum(sorted((len(medios[w]) - 1 for w in x["p"]), reverse=True)[:3])
        horas = max(0, (ahora - x["f"]).total_seconds() / 3600)
        x["n"] = eco * 2 - horas / 3
    items.sort(key=lambda x: x["n"], reverse=True)
    i = next((i for i, x in enumerate(items) if x["lang"] == "es"), 0)
    items.insert(0, items.pop(i))
    return items

def main():
    with ThreadPoolExecutor(8) as ex:
        items = [x for r in ex.map(medio, MEDIOS) for x in r]
    if len(items) < 5:
        sys.exit("Muy pocas noticias: se mantiene la edición anterior.")
    hoy = datetime.now(timezone.utc)
    salida = [{"sec": x["sec"], "t": x["t"], "s": x["s"], "url": x["url"], "src": x["src"], "lang": x["lang"],
               "f": x["f"].isoformat()} for x in ordenar(items)]
    sitio = Path("_site"); sitio.mkdir(exist_ok=True)
    (sitio / "noticias.json").write_text(json.dumps({"at": hoy.isoformat(), "medios": [m[0] for m in MEDIOS], "items": salida}, ensure_ascii=False), "utf-8")
    for f in ("index.html", "icono.png"):
        shutil.copy(f, sitio / f)
    print(f"Edición lista: {len(salida)} noticias")

if __name__ == "__main__":
    main()
