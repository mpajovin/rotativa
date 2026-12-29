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
    ("El País", "elpais.com", "es", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada"),
    ("infoLibre", "infolibre.es", "es", "https://www.infolibre.es/rss/"),
    ("El Salto", "elsaltodiario.com", "es", "https://www.elsaltodiario.com/general/feed"),
    ("La Marea", "lamarea.com", "es", "https://www.lamarea.com/feed/"),
    ("Página 12", "pagina12.com.ar", "es", "https://www.pagina12.com.ar/arc/outboundfeeds/rss/?outputType=xml"),
    ("The Guardian", "theguardian.com", "en", "https://www.theguardian.com/world/rss"),
    ("Democracy Now!", "democracynow.org", "en", "https://www.democracynow.org/democracynow.rss"),
    ("Common Dreams", "commondreams.org", "en", "https://www.commondreams.org/feeds/feed.rss"),
    ("Jacobin", "jacobin.com", "en", "https://jacobin.com/feed/"),
]
ESPANA = {"eldiario.es", "elpais.com", "infolibre.es", "elsaltodiario.com", "lamarea.com"}
HORAS, POR_MEDIO = 48, 10

# Palabras que deciden la sección, sin tildes. Economía solo mira el titular y la dirección, no las etiquetas.
ECONOMIA = r"econom|laboral|salari|sueldo|empleo|desempleo|paro\b|huelga|sindicat|sindical|inflacion|pension(es|ista)|jubila|vivienda|alquiler|desahuci|hipoteca|renta basica|banco central|bce\b|ibex|bolsa\b|arancel|fiscal(es)?\b(?! general)|agencia tributaria|impuesto|pib\b|deudas?\b|endeuda|tipos de interes|recesion|consumo\b|dolar\b|wages?\b|workers?\b|labou?r\b|unions?\b|unemploy|job hunting|inflation|tariff|federal reserve|tax(es)?\b|economy|recession|layoffs?"
GUERRA = r"ataque|ataca|bombard|guerra|militar|misil|consejo de seguridad|attack|bomb|strikes?\b|war\b|military|airstrike"
POLITICA = r"politic|gobierno|congreso|senado|investidura|eleccion|parlament|ministr|moncloa|psoe|pp\b|vox\b|sumar\b|podemos\b|erc\b|junts|bildu|pnv\b|bng\b|feijoo|sanchez|abascal|ayuso|almeida|moreno bonilla|supremo|constitucional|cgpj|fiscalia|audiencia nacional|rey\b|felipe vi"
FUERA = r"internacional|eeuu|ee\.? ?uu|estados unidos|trump|cuba|habana|gaza|israel|palestin|ucrania|rusia|putin|china\b|irani|venezuela|argentin|milei|mexico|onu\b|otan\b|union europea|bruselas|francia|alemania|italia|grecia|egipto|reino unido|google|openai|microsoft"
# Se descartan: deportes, loterías, entretenimiento, viñetas y resúmenes de titulares.
FUERA_RUTA = r"/(deportes?|sports?|football|ajedrez|sorteos|loterias?|spin|gente|estilo|television|tv|cine|musica|series|teatro|culturas?|culture|film|music|tv-and-radio|lifeandstyle|games|crosswords|food|travel|gastronomia|recetas|viajes|horoscopo|tintalibre|vinetas|pasatiempos)/"
FUERA_TITULO = r"loteria|euromillones|bonoloto|primitiva\b|horoscopo|futbol|baloncesto|nba\b|formula 1|champions|mundial de|liga\b|goleada|futbolista|cristiano ronaldo|messi\b|agenda cultural|hollywood|clint eastwood|pelicula|estreno|festival|concierto|musica popular|folklor|reality|famos[oa]s|fue internado|headlines for|crossword"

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
    t = re.sub(r"\s*(Temas principal(es)?:.*|Leer art[ií]culo completo\W*)$", "", t)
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
                           "url": enlace.replace("http://", "https://", 1).replace(" ", "%20"), "f": f, "k": " ".join(temas)})
    return salida

def descubrir(dominio):
    datos, base = bajar(f"https://www.{dominio}/")
    for e in re.findall(r"<link\b[^>]*>", datos.decode("utf-8", "ignore"), re.I):
        if re.search(r"application/(rss|atom)\+xml", e, re.I):
            m = re.search(r"""href=["']?([^"'\s>]+)""", e)
            if m:
                yield urllib.parse.urljoin(base, html.unescape(m[1]))

def busca(patron, texto):
    return re.search(r"(?<![a-z])(?:" + patron + ")", texto)

def sobra(x):
    ruta, titulo = plano(urllib.parse.urlparse(x["url"]).path), plano(x["t"])
    if busca(FUERA_TITULO, titulo):
        return True
    # Una noticia de cultura se salva si el titular es político (por ejemplo, censura de un ayuntamiento).
    return bool(re.search(FUERA_RUTA, ruta)) and not (re.search(r"/culturas?/", ruta) and busca(POLITICA + "|censura", titulo))

def seccion(x, dominio):
    ruta, titulo = plano(urllib.parse.urlparse(x["url"]).path), plano(x["t"])
    corto = titulo + " " + ruta.replace("-", " ")
    todo = corto + " " + plano(x["k"])
    espana = dominio in ESPANA
    fuera = not espana or bool(busca(FUERA, corto)) or bool(re.match(r"/(internacional|america|us|mexico|argentina|colombia|chile)/", ruta))
    if re.match(r"/politica/", ruta) and espana:
        return "Política"
    if re.match(r"/(economia|business|money)/", ruta):
        return "Economía internacional" if fuera else "Economía nacional"
    if re.match(r"/internacional/", ruta) or (fuera and busca(GUERRA, titulo)):
        return "Internacional"
    if busca(ECONOMIA, corto):
        return "Economía internacional" if fuera else "Economía nacional"
    if fuera:
        return "Internacional"
    return "Política" if busca(POLITICA, todo) else "España"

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
            if not ahora - timedelta(hours=HORAS) < x["f"] < ahora + timedelta(hours=1) or x["url"] in vistos or plano(x["t"]) in vistos:
                continue
            vistos.update((x["url"], plano(x["t"])))
            if "news.google.com" in url:
                x["t"], x["s"] = re.sub(r"\s+[-–]\s+[^-–]{2,40}$", "", x["t"]), ""
            if x["s"].startswith(x["t"]):
                x["s"] = ""
            if sobra(x):
                continue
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
