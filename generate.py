#!/usr/bin/env python3
"""Briefing du matin de Jean : collecte des données gratuites, rédaction par Gemini,
voix d'animateur par Gemini TTS, export en public/briefing.m4a.

Variables d'environnement : GEMINI_API_KEY (obligatoire), VOICE (optionnel, défaut Puck).
"""
import base64
import datetime as dt
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
NOW = dt.datetime.now(PARIS)
TODAY = NOW.strftime("%Y-%m-%d")
ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "public")
HISTORY = os.path.join(ROOT, "history.json")
KEY = os.environ.get("GEMINI_API_KEY", "").strip()
VOICE = os.environ.get("VOICE", "").strip() or "Puck"
UA = "Mozilla/5.0 (compatible; BriefingDuMatin/1.0)"

TEXT_MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-flash-latest", "gemini-flash-lite-latest"]
TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.1-flash-tts-preview", "gemini-3.8-flash-lite-tts"]

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]
DATE_LONGUE = f"{JOURS[NOW.weekday()]} {NOW.day} {MOIS[NOW.month - 1]} {NOW.year}"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- réseau
def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def get_json(url):
    return json.loads(get(url))


def clean(s):
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = html.unescape(s)  # double encodage fréquent dans les flux
    return re.sub(r"\s+", " ", s).strip()


def rss(url, n, desc=True):
    xml = get(url)
    out = []
    for it in re.findall(r"<item[\s>].*?</item>", xml, flags=re.S)[:n]:
        t = clean((re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1])
        d = clean((re.search(r"<description>(.*?)</description>", it, re.S) or [None, ""])[1]) if desc else ""
        out.append(f"- {t} — {d[:260]}" if d and d != t else f"- {t}")
    return "\n".join(out)


def gnews(q, n=15, lang="fr"):
    if lang == "fr":
        p = "hl=fr&gl=FR&ceid=FR:fr"
    else:
        p = "hl=en-US&gl=US&ceid=US:en"
    return rss(f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&{p}", n, desc=False)


# ---------------------------------------------------------------- données
WMO = {0: "ciel dégagé", 1: "plutôt dégagé", 2: "partiellement nuageux", 3: "couvert", 45: "brouillard",
       48: "brouillard givrant", 51: "bruine légère", 53: "bruine", 55: "bruine dense", 61: "pluie faible",
       63: "pluie", 65: "forte pluie", 71: "neige faible", 73: "neige", 75: "forte neige", 80: "averses",
       81: "averses", 82: "violentes averses", 95: "orages", 96: "orages avec grêle", 99: "orages avec grêle"}


def weather():
    # Après 18h (aperçu la veille), on prend la météo du lendemain
    k = 1 if NOW.hour >= 18 else 0
    j = get_json("https://api.open-meteo.com/v1/forecast?latitude=48.8566&longitude=2.3522"
                 "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,weather_code"
                 "&hourly=temperature_2m,precipitation_probability,precipitation"
                 "&timezone=Europe%2FParis&forecast_days=2")
    d, h = j["daily"], j["hourly"]
    H = lambda x: 24 * k + x
    trajet = lambda hs: ", ".join(f"{x}h : {h['precipitation_probability'][H(x)]} pour cent de risque, "
                                  f"{round(h['precipitation'][H(x)], 1)} mm" for x in hs)
    return (f"Paris : {WMO.get(d['weather_code'][k], 'temps variable')}. ALLER (8h) : {round(h['temperature_2m'][H(8)])} degrés, "
            f"pluie : {trajet((7, 8, 9))}. RETOUR (17h-18h) : {round(h['temperature_2m'][H(17)])} degrés, pluie : {trajet((17, 18, 19))}.")


def velib(code="15105"):
    B = "https://velib-metropole-opendata.smovengo.cloud/opendata/Velib_Metropole/"
    info = {x["station_id"]: x for x in get_json(B + "station_information.json")["data"]["stations"]}
    for x in get_json(B + "station_status.json")["data"]["stations"]:
        if str(x.get("stationCode")) == code:
            t = {k: v for d in x.get("num_bikes_available_types", []) for k, v in d.items()}
            heure = dt.datetime.fromtimestamp(x.get("last_reported", 0), PARIS).strftime("%Hh%M")
            return (f"Station {info.get(x['station_id'], {}).get('name', code)} ({code}), relevé à {heure} : "
                    f"{t.get('mechanical', 0)} Vélib verts (mécaniques), {t.get('ebike', 0)} Vélib bleus (électriques).")
    return "(station introuvable)"


def quote(symbol, rng="5d"):
    last_err = None
    for host in ("query1", "query2"):
        try:
            j = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range={rng}&interval=1d")
            r = j["chart"]["result"][0]
            closes = [c for c in r["indicators"]["quote"][0]["close"] if c is not None]
            last, prev, first = closes[-1], closes[-2] if len(closes) > 1 else None, closes[0]
            m = r["meta"]
            return {"last": last, "day": (last - prev) / prev * 100 if prev else None,
                    "range": (last - first) / first * 100, "hi": m.get("fiftyTwoWeekHigh"),
                    "lo": m.get("fiftyTwoWeekLow"), "cur": m.get("currency")}
        except Exception as e:  # noqa
            last_err = e
    raise last_err


def pct(x):
    """Variation arrondie à l'unité, sans décimale."""
    if x is None:
        return "inconnu"
    r = round(x)
    if r == 0:
        return "stable (moins de 0,5 pour cent)" if abs(x) < 0.5 else "stable"
    return f"{'+' if r > 0 else 'moins '}{abs(r)} pour cent"


def markets():
    lines = []
    calme = True  # passe à False dès qu'un marché principal bouge vraiment (retour de Jean du 22/12/2026)
    indices = (("CAC 40", "^FCHI", True), ("MSCI World (via l'ETF iShares MSCI World)", "URTH", True),
               ("Euro Stoxx 50", "^STOXX50E", False), ("S&P 500", "^GSPC", False), ("Nasdaq", "^IXIC", False),
               ("Nikkei", "^N225", False))
    for name, sym, toujours in indices:
        try:
            q = quote(sym)
            if toujours and (q["day"] is None or abs(q["day"]) >= 1):
                calme = False
            lines.append(f"{'[À CITER]' if toujours else '[SEULEMENT SI ÇA BOUGE FORT]'} {name} : {round(q['last'])} points, "
                         f"{pct(q['day'])} sur la dernière séance, {pct(q['range'])} sur 5 séances.")
        except Exception as e:
            log("bourse", name, e)
    try:
        b = get_json("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=eur&include_24hr_change=true")["bitcoin"]
        if abs(b.get("eur_24h_change") or 0) >= 3:
            calme = False
        lines.append(f"[À CITER] Bitcoin : {round(b['eur'] / 1000)} mille euros, {pct(b['eur_24h_change'])} sur 24 heures.")
    except Exception as e:
        log("btc", e)
        calme = False
    if lines and calme:
        lines.insert(0, "[MARCHÉS CALMES]")
    return "\n".join(lines) or "(indisponible)"


def saint():
    j = get_json("https://nominis.cef.fr/json/saintdujour.php")["response"]
    s = j.get("saintdujour") or {}
    autres = list((j.get("saints") or {}).get("majeurs", {}).keys())[:3]
    txt = s.get("nom", "inconnu") + (f" ({clean(s['description'])})" if s.get("description") else "")
    return txt + (f". Autres fêtés : {', '.join(autres)}" if autres else "")


def evangile():
    """Évangile du jour (AELF) et commentaire des papes (Vatican News). Renvoie un dict ou lève une erreur."""
    jour = NOW + dt.timedelta(days=1 if NOW.hour >= 18 else 0)  # après 18h (aperçu la veille) : celui du lendemain
    j = get_json(f"https://api.aelf.org/v1/messes/{jour:%Y-%m-%d}/france")
    ev = None
    for m in j.get("messes", []):
        for l in m.get("lectures", []):
            if l.get("type") == "evangile":
                ev = l
                break
        if ev:
            break
    if not ev:
        raise RuntimeError("pas d'évangile")
    texte = clean(re.sub(r"</p>|<br\s*/?>", " ", ev.get("contenu", "")))
    pape = ""
    try:
        page = get(f"https://www.vaticannews.va/fr/evangile-du-jour/{jour.year}/{jour.month:02d}/{jour.day:02d}.html", timeout=30)
        page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
        txt = clean(page)
        i = txt.lower().find("paroles des papes")
        if i >= 0:
            pape = txt[i + len("paroles des papes"):i + 2200].strip()
    except Exception as e:  # noqa
        log("paroles des papes indisponibles", e)
    log(f"évangile {ev.get('ref')} : {len(texte)} caractères (court si <= {EVANGILE_COURT}), paroles des papes : {len(pape)} caractères"
        + ("" if pape else f", extrait de la page : {txt[:300] if 'txt' in dir() else '?'}"))
    return {"ref": clean(ev.get("ref", "")), "titre": clean(ev.get("titre", "") or ev.get("intro_lue", "")),
            "texte": texte, "pape": pape}


EVANGILE_COURT = 1300  # caractères : au-delà, l'évangile est trop long pour le briefing


def births():
    j = get_json(f"https://api.wikimedia.org/feed/v1/wikipedia/fr/onthisday/births/{NOW.month:02d}/{NOW.day:02d}")
    rows = [f"{b['year']} : {b['text']}" for b in j.get("births", []) if b.get("year", 0) >= 1900]
    return "\n".join(rows[:90])


CAC40 = [("AI.PA", "Air Liquide"), ("AIR.PA", "Airbus"), ("MT.AS", "ArcelorMittal"), ("CS.PA", "AXA"),
         ("BNP.PA", "BNP Paribas"), ("EN.PA", "Bouygues"), ("BVI.PA", "Bureau Veritas"), ("CAP.PA", "Capgemini"),
         ("CA.PA", "Carrefour"), ("ACA.PA", "Crédit Agricole"), ("BN.PA", "Danone"), ("DSY.PA", "Dassault Systèmes"),
         ("ENGI.PA", "Engie"), ("EL.PA", "EssilorLuxottica"), ("ERF.PA", "Eurofins Scientific"), ("RMS.PA", "Hermès"),
         ("KER.PA", "Kering"), ("OR.PA", "L'Oréal"), ("LR.PA", "Legrand"), ("MC.PA", "LVMH"),
         ("ML.PA", "Michelin"), ("ORA.PA", "Orange"), ("RI.PA", "Pernod Ricard"), ("PUB.PA", "Publicis"),
         ("RNO.PA", "Renault"), ("SAF.PA", "Safran"), ("SGO.PA", "Saint-Gobain"), ("SAN.PA", "Sanofi"),
         ("SU.PA", "Schneider Electric"), ("GLE.PA", "Société Générale"), ("STLAP.PA", "Stellantis"),
         ("STMPA.PA", "STMicroelectronics"), ("TEP.PA", "Teleperformance"), ("HO.PA", "Thales"),
         ("TTE.PA", "TotalEnergies"), ("URW.PA", "Unibail-Rodamco-Westfield"), ("VIE.PA", "Veolia"),
         ("DG.PA", "Vinci"), ("EDEN.PA", "Edenred"), ("ALO.PA", "Alstom")]


def sujet_mode():
    """Renvoie (consigne, nombre de mots visé)."""
    r = random.random()
    if r < 0.5 or os.environ.get("PREVIEW") == "1":
        return ("L'HISTOIRE D'UNE GRANDE ENTREPRISE EN 5 MINUTES (Jean adore ce format) : raconte comme un récit l'histoire "
                "d'une grande entreprise (française ou mondiale, cotée ou non, de n'importe quel secteur) : le fondateur et le "
                "point de départ, les moments décisifs, les coups de génie et les crises, comment elle gagne de l'argent "
                "aujourd'hui, et deux ou trois chiffres marquants dont tu es sûr. Exemples du style attendu : « comment Bernard "
                "Arnault a bâti LVMH », « la saga Michelin », « l'épopée de Xavier Niel et de Free ». Finis par la leçon "
                "à retenir pour un entrepreneur ou un investisseur.", 750)
    if r < 0.62:
        return ("SUJET LIBRE : choisis toi-même un sujet passionnant adapté au profil de Jean (un mécanisme économique ou "
                "financier, une crypto ou une technologie, une notion d'investissement, une innovation dans le bâtiment ou la "
                "domotique, un grand chantier, une découverte scientifique, un fait historique méconnu...).", 400)
    if r < 0.72:
        return ("INNOVATION : raconte une innovation récente ou à venir, dans la tech et l'IA ou dans le bâtiment et les "
                "matériaux (béton bas carbone, impression 3D de maisons, robots de chantier, BIM, jumeau numérique...) : "
                "le principe, qui est derrière, où on en est, ce que ça change concrètement.", 400)
    if r < 0.84:
        return ("LIVRE OU THÉORIE : explique un livre célèbre (essai, économie, business, classique) ou une théorie connue "
                "(économie, psychologie, sciences, stratégie) : idée centrale, origine, ce qu'il faut en retenir concrètement.", 400)
    if r < 0.92:
        return ("POÉSIE : présente un poème célèbre du domaine public (auteur mort avant 1950 : Hugo, Baudelaire, Verlaine, "
                "Rimbaud, Apollinaire, La Fontaine...), récite-le ou ses strophes les plus connues s'il est long, puis explique-le simplement.", 400)
    return ("ARCHITECTURE : raconte un bâtiment, un architecte ou un courant architectural marquant, avec des détails concrets "
            "de construction (Jean est conducteur de travaux, il apprécie les détails techniques).", 400)


def github_week():
    since = (NOW - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    hdr = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        hdr["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    out = []
    for label, q in (("Connecteurs MCP (pour brancher une IA sur des outils)", f"topic:mcp created:>{since}"),
                     ("Projets IA", f"topic:ai created:>{since}"),
                     ("Projets IA les plus suivis cette semaine (toutes dates)", f"topic:llm pushed:>{since} stars:>5000")):
        req = urllib.request.Request("https://api.github.com/search/repositories?" +
                                     urllib.parse.urlencode({"q": q, "sort": "stars", "order": "desc", "per_page": 5}), headers=hdr)
        with urllib.request.urlopen(req, timeout=20) as r:
            items = json.loads(r.read()).get("items", [])
        out.append(f"{label} :\n" + "\n".join(f"- {i['full_name']} ({i['stargazers_count']} étoiles) : {(i.get('description') or '')[:160]}" for i in items))
    return "\n".join(out)


def atom(url, n):
    """Flux Atom (ou RSS) : titres + résumé court."""
    xml = get(url)
    items = re.findall(r"<entry[\s>].*?</entry>", xml, flags=re.S) or re.findall(r"<item[\s>].*?</item>", xml, flags=re.S)
    out = []
    for it in items[:n]:
        t = clean((re.search(r"<title[^>]*>(.*?)</title>", it, re.S) or [None, ""])[1])
        d = clean((re.search(r"<(?:summary|content|description)[^>]*>(.*?)</(?:summary|content|description)>", it, re.S) or [None, ""])[1])
        out.append(f"- {t} — {d[:220]}" if d and d != t else f"- {t}")
    return "\n".join(out)


def hn_ai():
    """Hacker News : histoires IA les plus votées des dernières 36 h (le radar des développeurs)."""
    since = int(time.time()) - 36 * 3600
    seen, out = set(), []
    for q in ("LLM", "AI model", "OpenAI", "Anthropic Claude", "Gemini", "DeepSeek", "Qwen", "agent"):
        j = get_json("https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(
            {"tags": "story", "query": q, "numericFilters": f"created_at_i>{since},points>60", "hitsPerPage": 8}))
        for h in j.get("hits", []):
            if h["objectID"] not in seen:
                seen.add(h["objectID"])
                out.append((h.get("points", 0), f"- {h['title']} ({h.get('points', 0)} points)"))
    return "\n".join(x for _, x in sorted(out, reverse=True)[:15]) or "(rien de marquant)"


def hf_trending():
    """Hugging Face : modèles ouverts en tendance (on y voit arriver les modèles chinois et open source)."""
    j = get_json("https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit=20")
    out = []
    for m in j:
        created = (m.get("createdAt") or "")[:10]
        out.append(f"- {m['id']} (tâche : {m.get('pipeline_tag') or '?'}, créé le {created}, {m.get('likes', 0)} likes)")
    return "\n".join(out)


def hf_papers():
    """Hugging Face Daily Papers : les publications de recherche du jour les plus votées."""
    j = get_json("https://huggingface.co/api/daily_papers?limit=30")
    j = sorted(j, key=lambda x: x.get("paper", {}).get("upvotes", 0), reverse=True)[:6]
    return "\n".join(f"- {x['paper']['title']} — {clean(x['paper'].get('summary', ''))[:200]}" for x in j)


IPHONE_ALERTE_FIN = "2026-12-17"  # alerte demandée le 17/11/2026, pour un mois
IPHONE_SEUIL = 400


def iphone_deals():
    """Titres de bons plans iPhone 15 reconditionné (presse bons plans + Dealabs), pour l'alerte < 400 €."""
    out = []
    for q in ("iPhone 15 reconditionné prix when:3d", "iPhone 15 reconditionné Black Friday when:3d",
              "iPhone 15 reconditionné Back Market when:3d"):
        try:
            out.append(gnews(q, 10))
        except Exception as e:
            log("iphone gnews", e)
    try:
        out.append(rss("https://www.dealabs.com/rss/search?q=" + urllib.parse.quote("iphone 15 reconditionné"), 15))
    except Exception as e:
        log("iphone dealabs", e)
    lines = []
    for l in "\n".join(out).splitlines():
        if l.strip() and l not in lines:
            lines.append(l)
    return "\n".join(lines[:35]) or "(rien trouvé)"


# ---------------------------------------------------------------- Gemini
STATS = {"voix": [], "erreurs": []}


def gemini_call(model, body, timeout=180):
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{model} HTTP {e.code}: {e.read()[:400]!r}") from None


def write_script(prompt):
    schema = {"type": "OBJECT", "properties": {"script": {"type": "STRING"}, "initiative": {"type": "STRING"},
              "sujet_titre": {"type": "STRING"},
              "ia_titre": {"type": "STRING"},
              "btp_termes": {"type": "ARRAY", "items": {"type": "STRING"}},
              "ia_actus": {"type": "ARRAY", "items": {"type": "STRING"}},
              "actus": {"type": "ARRAY", "items": {"type": "STRING"}}},
              "required": ["script", "sujet_titre", "ia_titre", "ia_actus", "actus"]}
    err, best = None, None
    for model in TEXT_MODELS * 2:  # deux tours complets (Gemini sature souvent vers 4-5h)
        if best is not None and best[2] >= 1000:
            break
        for attempt in range(2):
            try:
                body = gemini_call(model, {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                                           "generationConfig": {"temperature": 0.9, "maxOutputTokens": 20000,
                                                                "responseMimeType": "application/json",
                                                                "responseSchema": schema}})
                cand = body["candidates"][0]
                if "content" not in cand:
                    raise RuntimeError(f"réponse vide ({cand.get('finishReason')})")
                out = json.loads("".join(p.get("text", "") for p in cand["content"]["parts"]))
                n = len(str(out.get("script", "")).split())
                log("texte rédigé par", model, n, "mots")
                if best is None or n > best[2]:
                    best = (out, model, n)
                if n >= 1400:
                    return out, model
                STATS["erreurs"].append(f"{model}: texte trop court ({n} mots)")
                break
            except Exception as e:
                err = e
                STATS["erreurs"].append(f"{model}: {str(e)[:150]}")
                log("échec texte", model, e)
                if "404" in str(e):
                    break
                time.sleep(30 if ("429" in str(e) or "503" in str(e)) else 5)
    if best:
        return best[0], best[1]
    raise RuntimeError(err)


def fallback_script(data, action):
    """Briefing minimal sans ia de rédaction, si Gemini texte est indisponible."""
    def titres(k, n):
        return ". ".join(l.lstrip("- ").split(" — ")[0] for l in str(data.get(k, "")).splitlines()[:n] if l.strip())
    txt = (f"Bonjour Jean. Petit souci technique ce matin : l'ia n'a pas pu rédiger ton briefing complet, "
           f"alors voici l'essentiel.\n\n{data.get('meteo', '')}\n\n{data.get('velib', '')}\n\n"
           f"Les titres de l'actualité. {titres('fi', 8)}.\n\nLa bourse. "
           + str(data.get('marches', '')).replace('[À CITER] ', '').replace('[SEULEMENT SI ÇA BOUGE FORT] ', '').replace('[MARCHÉS CALMES]\n', '')
           + f"\n\nCôté ia. {titres('ia_fr', 4)}.\n\nBonne journée !")
    return {"script": txt, "initiative": "", "sujet_titre": "", "ia_titre": "", "ia_actus": [], "actus": []}


TTS_STYLE = ""  # aucune consigne : le modèle de voix la lisait à voix haute


START = time.time()
DEADLINE = 32 * 60  # au-delà, voix de secours pour garantir un briefing à l'heure


QUOTA_DEAD = False  # True dès qu'un morceau entier a échoué sur quota : on passe direct à la voix de secours


def tts_chunk(text):
    global QUOTA_DEAD
    if time.time() - START > DEADLINE:
        raise RuntimeError("temps dépassé, voix de secours")
    if QUOTA_DEAD:
        raise RuntimeError("quota de voix Gemini épuisé, voix de secours")
    err = None
    for model in TTS_MODELS:
        for attempt in range(3):
            try:
                body = gemini_call(model, {
                    "contents": [{"role": "user", "parts": [{"text": TTS_STYLE + text}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}}}}, timeout=240)
                cand = body["candidates"][0]
                if "content" not in cand:
                    raise RuntimeError(f"pas d'audio ({cand.get('finishReason')})")
                part = cand["content"]["parts"][0]["inlineData"]
                pcm = base64.b64decode(part["data"])
                if len(pcm) < 24000 * 2:  # moins d'une seconde : réponse suspecte
                    raise RuntimeError("audio vide")
                log(f"  voix OK ({model}, {len(pcm) / 48000:.0f} s)")
                STATS["voix"].append(model)
                return pcm
            except Exception as e:
                err = e
                log("  échec voix", model, str(e)[:200])
                STATS["erreurs"].append(str(e)[:200])
                if "404" in str(e) or "not found" in str(e).lower():
                    break
                if time.time() - START > DEADLINE:
                    break
                time.sleep(40 if "429" in str(e) else 8)
    if err is not None and "429" in str(err) and "quota" in str(err).lower():
        QUOTA_DEAD = True
    raise RuntimeError(err)


def pico_chunk(text):
    """Voix de secours hors ligne (moins naturelle)."""
    if not shutil.which("pico2wave"):
        raise RuntimeError("pas de voix de secours")
    tmp = os.path.join(OUT, "_pico.wav")
    subprocess.run(["pico2wave", "-l", "fr-FR", "-w", tmp, text[:30000]], check=True)
    raw = os.path.join(OUT, "_pico.pcm")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", tmp, "-f", "s16le", "-ac", "1", "-ar", "24000", raw], check=True)
    with open(raw, "rb") as f:
        pcm = f.read()
    os.remove(tmp)
    os.remove(raw)
    return pcm


def chunks(script, max_chars=3200):
    parts, cur = [], ""
    for para in [p.strip() for p in re.split(r"\n\s*\n", script) if p.strip()]:
        if cur and len(cur) + len(para) > max_chars:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts


def to_audio(script):
    os.makedirs(OUT, exist_ok=True)
    silence = b"\x00\x00" * int(24000 * 0.6)
    pcm = b""
    for i, c in enumerate(chunks(script)):
        log(f"voix, morceau {i + 1}")
        try:
            pcm += tts_chunk(c)
        except Exception as e:
            log("  voix Gemini indisponible, voix de secours :", e)
            STATS["voix"].append("secours-pico")
            pcm += pico_chunk(c)
        pcm += silence
        time.sleep(22)  # respecte les quotas gratuits
    wav = os.path.join(OUT, "_briefing.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    dest = os.path.join(OUT, "briefing.m4a")
    music_dir = os.path.join(ROOT, "music")
    # Musique d'intro désactivée pour l'instant (mettre MUSIC=1 pour la réactiver)
    tracks = sorted(f for f in os.listdir(music_dir) if f.endswith(".mp3")) if os.path.isdir(music_dir) and os.environ.get("MUSIC", "1") == "1" else []
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-af", "loudnorm=I=-16:TP=-1.5",
                    "-ar", "44100", "-ac", "1", "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", os.path.join(OUT, "briefing-voix.m4a")], check=True)
    if tracks:
        track = random.choice(tracks)
        STATS["musique"] = track
        log("musique d'intro :", track)
        # La musique dure pile 1 min 05 : montée douce (35 s), fondu de sortie de 4 s, puis la voix démarre
        # à 65 s. Jean peut sauter deux fois 30 s et tomber juste avant la voix.
        flt = ("[0:a]atrim=0:65,asetpts=N/SR/TB,aformat=sample_rates=44100:channel_layouts=mono,"
               "loudnorm=I=-18:TP=-2,aresample=44100,afade=t=in:st=0:d=35:curve=qua,afade=t=out:st=61:d=4[m];"
               "[1:a]aformat=sample_rates=44100:channel_layouts=mono,loudnorm=I=-16:TP=-1.5,aresample=44100,"
               "adelay=65000:all=1[v];"
               "[m][v]amix=inputs=2:duration=longest:normalize=0[out]")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", os.path.join(music_dir, track), "-i", wav,
                        "-filter_complex", flt, "-map", "[out]", "-ar", "44100", "-ac", "1", "-c:a", "aac", "-b:a", "80k", "-movflags", "+faststart", dest], check=True)
    else:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-af", "loudnorm=I=-16:TP=-1.5",
                        "-ar", "44100", "-ac", "1", "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", dest], check=True)
    os.remove(wav)
    return len(pcm) / 48000


# ---------------------------------------------------------------- principal
def republish():
    """Republie le site (flux podcast compris) à partir de l'audio déjà en ligne, sans regénérer."""
    os.makedirs(OUT, exist_ok=True)
    for f in ("briefing.m4a", "briefing-voix.m4a", "briefing.txt", "index.html"):
        try:
            req = urllib.request.Request(BASE_URL + f, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r, open(os.path.join(OUT, f), "wb") as o:
                o.write(r.read())
        except Exception as e:
            log("republication : fichier absent", f, e)
    for f in ("briefing.m4a", "briefing-voix.m4a"):  # ré-encodage au format lu par Apple Podcasts
        src = os.path.join(OUT, f)
        if os.path.exists(src):
            tmp = src + ".tmp.m4a"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ar", "44100", "-ac", "1",
                            "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", tmp], check=True)
            os.replace(tmp, src)
    if not os.path.exists(os.path.join(OUT, "briefing-voix.m4a")):
        shutil.copy(os.path.join(OUT, "briefing.m4a"), os.path.join(OUT, "briefing-voix.m4a"))
    secs = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 os.path.join(OUT, "briefing.m4a")], capture_output=True, text=True).stdout.strip() or 0)
    with open(HISTORY, encoding="utf-8") as f:
        h = json.load(f)
    out = {"sujet_titre": h["topics"][-1]["title"]}
    write_feed(secs, out)
    log("republication faite", round(secs / 60, 1), "minutes")


def main():
    if os.environ.get("REPUBLISH") == "1":
        return republish()
    if not KEY:
        sys.exit("GEMINI_API_KEY manquante")
    hist = {"vocab": [], "topics": [], "actions": [], "ia": [], "ia_news": [], "actus": [], "initiatives": []}
    if os.path.exists(HISTORY):
        with open(HISTORY, encoding="utf-8") as f:
            hist.update(json.load(f))

    recent = {a["name"] for a in hist["actions"][-30:]}
    pool = [c for c in CAC40 if c[1] != "Saint-Gobain"]
    ticker, action = random.choice([c for c in pool if c[1] not in recent] or pool)

    jobs = {
        "meteo": weather, "velib": velib, "fi": lambda: rss("https://www.francetvinfo.fr/titres.rss", 18),
        "lemonde": lambda: rss("https://www.lemonde.fr/rss/une.xml", 15), "saint": saint, "naissances": births,
        "marches": markets,
        "ia_fr": lambda: gnews("intelligence artificielle when:2d", 20),
        "ia_en": lambda: gnews("artificial intelligence OpenAI OR Anthropic OR Google when:2d", 15, "en"),
        "eco": lambda: rss("https://www.lemonde.fr/economie/rss_full.xml", 12),
        "politique": lambda: rss("https://www.lemonde.fr/politique/rss_full.xml", 10),
        "inter": lambda: rss("https://www.lemonde.fr/international/rss_full.xml", 10),
        "action": lambda: quote(ticker, "1y"),
        "action_news": lambda: gnews(f"{action} bourse when:14d", 8),
        "sgo": lambda: quote("SGO.PA", "1mo"),
        "rms": lambda: quote("RMS.PA", "5d"),
        "sgo_news": lambda: gnews("Saint-Gobain when:3d", 12),
        "ia_innov": lambda: gnews("nouveau modèle IA lancement innovation when:3d", 12),
        "ia_labos": lambda: gnews("(OpenAI OR Anthropic OR \"Google DeepMind\" OR Gemini OR Meta OR xAI OR Mistral) "
                                  "(launches OR releases OR unveils OR announces) model when:2d", 15, "en"),
        "ia_chine": lambda: gnews("(DeepSeek OR Qwen OR Alibaba OR Kimi OR Moonshot OR Zhipu OR GLM OR MiniMax OR "
                                  "ByteDance Doubao OR Tencent Hunyuan OR Baidu Ernie) AI model when:4d", 12, "en"),
        "ia_outils": lambda: gnews("(new feature OR now lets OR now can OR rolls out) (ChatGPT OR Claude OR Gemini OR "
                                   "Copilot OR Perplexity OR Cursor OR agent) when:3d", 12, "en"),
        "ia_hn": hn_ai, "ia_hf": hf_trending, "ia_papers": hf_papers,
        "ia_decoder": lambda: atom("https://the-decoder.com/feed/", 12),
        "ia_simon": lambda: atom("https://simonwillison.net/atom/everything/", 10),
        "batiment": lambda: gnews("innovation bâtiment construction BTP when:7d", 12),
        "bourse_news": lambda: "\n".join([gnews("action bourse Paris titre bondit OR chute OR s'envole OR plonge when:1d", 15),
                                          gnews("stock shares jump OR plunge OR soar OR tumble when:1d", 10, "en")]),
        "evangile": evangile,
    }
    if NOW.weekday() == 0 or os.environ.get("PREVIEW") == "1":
        jobs["github"] = github_week
    if TODAY <= IPHONE_ALERTE_FIN:
        jobs["iphone"] = iphone_deals
    data = {}
    with ThreadPoolExecutor(12) as ex:
        futs = {k: ex.submit(f) for k, f in jobs.items()}
        for k, fu in futs.items():
            try:
                data[k] = fu.result()
            except Exception as e:
                log("donnée indisponible", k, e)
                data[k] = "(indisponible)"
    q = data["action"]
    action_data = (f"Cours {q['last']:.2f} {q['cur']}, {pct(q['day'])} sur la dernière séance, {pct(q['range'])} sur un an, "
                   f"plus haut sur un an {q['hi']}, plus bas {q['lo']}.") if isinstance(q, dict) else "(cours indisponible)"

    past_topics = [t["title"] for t in hist["topics"][-60:]]
    past_ia = [t["title"] for t in hist.get("ia", [])[-80:]]
    past_ia_news = [t["title"] for t in hist.get("ia_news", [])[-60:]]
    jours_recents = sorted({a["date"] for a in hist.get("actus", []) if a.get("date", "") < TODAY})[-3:]
    past_actus = [f"{a['date']} : {a['title']}" for a in hist.get("actus", []) if a.get("date") in jours_recents]
    try:  # texte du dernier briefing publié (celui d'hier, encore en ligne au moment de la génération)
        veille_txt = get(BASE_URL + "briefing.txt", timeout=30)[:14000]
    except Exception as e:
        log("briefing de la veille indisponible", e)
        veille_txt = ""
    if hist.get("last") == TODAY:  # régénération le même jour : le texte en ligne est celui d'aujourd'hui, inutile
        veille_txt = ""
    extra = ""
    if NOW.weekday() in (1, 4):  # mardi et vendredi
        extra += ("8 bis. Innovation bâtiment (environ 120 mots) : une innovation récente du bâtiment ou de la construction tirée "
                  "des titres [BÂTIMENT], expliquée concrètement pour un conducteur de travaux.\n")
    if (NOW.weekday() == 0 or os.environ.get("PREVIEW") == "1") and isinstance(data.get("github"), str) and data["github"] != "(indisponible)":
        extra += ("8 ter. Le GitHub de la semaine (environ 150 mots) : présente les 3 meilleurs connecteurs ou projets IA de la "
                  "semaine tirés de [GITHUB], à quoi ils servent concrètement et pour qui. Dis les noms simplement, sans le "
                  "nom du compte s'il est imprononçable.\n")
    # BTP : 1 ou 2 notions techniques par jour + révisions éclair (J+4, J+11, J+2 mois, J+4 mois)
    BTP_RAPPELS = (4, 11, 60, 120)
    btp_hist = hist.get("btp", [])
    btp_vus = sorted({b["terme"] for b in btp_hist})
    btp_revisions = []
    for b in btp_hist:
        try:
            ecart = (dt.date.fromisoformat(TODAY) - dt.date.fromisoformat(b["date"])).days
        except Exception:
            continue
        if ecart in BTP_RAPPELS and b["terme"] not in btp_revisions:
            btp_revisions.append(b["terme"])
    extra += ("11 bis. Le BTP technique du jour (environ 200 mots), CHAQUE JOUR, juste avant la conclusion : Jean est ingénieur "
              "travaux en réhabilitation, il connaît bien le second œuvre courant. Explique 1 ou 2 notions TECHNIQUES qu'il maîtrise "
              "moins, en priorité : gros œuvre et structure (béton armé, ferraillage, armatures, enrobage, recouvrement, cadres et "
              "étriers, aciers HA, treillis soudés, coffrages, fondations, reprises en sous-œuvre), ventilation et CVC (VMC simple et "
              "double flux, débits, gaines, extraction, désenfumage), électricité (sections de câbles et comment on les nomme, par exemple "
              "U1000 R2V, H07V-U, 3G2,5 ; calibres de disjoncteurs, différentiels, NF C 15-100, chutes de tension), et plus "
              "généralement les sujets techniques pointus du bâtiment. Pour chacune : une définition courte et claire, puis 2 ou 3 "
              "informations concrètes et chiffrées utiles sur un chantier. Évite les notions générales qu'un conducteur de travaux "
              f"connaît déjà. Notions déjà vues, à NE PAS reprendre comme nouvelles : {', '.join(btp_vus) or 'aucune'}.\n")
    if btp_revisions:
        extra += ("   Puis une RÉVISION ÉCLAIR, annoncée en trois mots (« petite révision express »), pour ancrer la mémoire : pour "
                  f"chacune de ces notions déjà vues — {', '.join(btp_revisions)} — UNE SEULE phrase courte qui redonne l'essentiel. "
                  "Pas de question, pas de développement.\n")
    EXTRA = extra
    GITHUB_DATA = f"[GITHUB - nouveautés de la semaine]\n{data['github']}\n\n" if "github" in data else ""
    g = data["sgo"]
    sgo_data = (f"Cours {round(g['last'])} euros, {pct(g['day'])} sur la dernière séance, {pct(g['range'])} sur un mois."
                if isinstance(g, dict) else "(cours indisponible)")
    IPHONE_DATA = (f"[ALERTE IPHONE 15 RECONDITIONNÉ, seuil {IPHONE_SEUIL} euros]\n{data['iphone']}\n\n"
                   if "iphone" in data else "")
    if "iphone" in data:
        extra += ("4 ter. Alerte iPhone (une ou deux phrases, SEULEMENT si pertinent), juste après Hermès : Jean veut acheter un "
                  f"iPhone 15 reconditionné à MOINS de {IPHONE_SEUIL} euros. Si les titres [ALERTE IPHONE 15 RECONDITIONNÉ] "
                  f"contiennent une offre d'iPhone 15 (pas 14, pas 13, pas 16) reconditionné à un prix explicitement inférieur à {IPHONE_SEUIL} "
                  "euros, annonce-la : le vrai VENDEUR (Back Market, CertiDeal, Cdiscount, Fnac, Amazon...), le prix arrondi à l'euro et la capacité si connue. Le site qui publie l'article (Futura, Ariase, Dealabs, Les Mobiles...) n'est PAS le vendeur : ne le présente jamais comme tel ; si le vendeur n'est pas clairement indiqué, dis « repéré par » suivi du site. Si aucune offre ne passe "
                  "sous le seuil avec un prix clairement écrit, n'en parle PAS du tout. N'invente jamais de prix.\n")
        EXTRA = extra
    h = data.get("rms")
    rms_data = f"{int(h['last'])} euros" if isinstance(h, dict) else "(cours indisponible)"

    # Évangile : de temps en temps, et seulement quand il est court
    ev = data.get("evangile")
    EVANGILE_DATA, EVANGILE_TXT = "", ""
    if (isinstance(ev, dict) and len(ev["texte"]) <= EVANGILE_COURT and ev["pape"]
            and (random.random() < 0.35 or os.environ.get("PREVIEW") == "1")):
        EVANGILE_DATA = (f"[ÉVANGILE DU JOUR ({ev['ref']}), traduction liturgique AELF]\n{ev['texte']}\n\n"
                         f"[CE QU'EN DISENT LES PAPES (Vatican News)]\n{ev['pape']}\n\n")
        EVANGILE_TXT = ("3 bis. L'évangile du jour (environ 150 à 200 mots), juste après le saint : annonce-le simplement "
                        "(« l'évangile du jour, selon saint ... »), lis-le EN ENTIER, mot pour mot, tel que fourni dans [ÉVANGILE DU JOUR] "
                        "(sans la référence chiffrée), puis résume en deux ou trois phrases ce qu'en dit le pape d'après "
                        "[CE QU'EN DISENT LES PAPES], en nommant le pape. Ton posé et respectueux, sans sermon.\n")

    # Initiative : de temps en temps, une petite nouveauté choisie par l'ia, pour avoir le retour de Jean
    # Initiatives que Jean a aimées : elles peuvent revenir (retours de Jean)
    INITIATIVES_AIMEES = ["Le pré-mortem de phasage sur chantier (petit outil d'organisation : imaginer que le phasage a échoué et chercher pourquoi, avant de commencer)"]
    past_init = [t["title"] for t in hist.get("initiatives", [])[-30:] if "pré-mortem" not in t["title"].lower()]
    INITIATIVE_TXT = ""
    if random.random() < 0.3 or os.environ.get("PREVIEW") == "1":
        INITIATIVE_TXT = ("13. La petite nouveauté du jour (environ 80 à 120 mots) : Jean t'a demandé de prendre des initiatives de "
                          "temps en temps. Propose UNE idée nouvelle de ton choix qui pourrait lui plaire (un mini quiz, un défi du "
                          "jour, une astuce de chantier, un chiffre fou expliqué, un conseil d'organisation, une question pour faire "
                          "réfléchir, une recommandation de livre ou de podcast...), annonce-la comme « la petite nouveauté du jour » "
                          "et termine en disant que Jean peut dire s'il veut la revoir. Initiatives déjà tentées, à ne pas refaire : "
                          f"{' | '.join(past_init) or 'aucune'}. Jean a ADORÉ ces initiatives et veut les revoir : {' | '.join(INITIATIVES_AIMEES)}. "
                          "Les petits outils d'organisation concrets, applicables sur chantier ou au bureau, lui plaisent particulièrement : "
                          "privilégie ce genre d'idée, et une fois sur deux environ reprends un outil aimé sous un nouvel angle ou dans "
                          "une nouvelle situation (par exemple le pré-mortem appliqué à une réunion, une livraison, un planning). "
                          "Donne son titre court dans le champ \"initiative\".\n")
    sujet_txt, sujet_mots = sujet_mode()
    total_min, total_max = 2000 + sujet_mots - 400, 2250 + sujet_mots - 400

    prompt = f"""Tu écris le texte d'une matinale audio personnelle pour Jean, conducteur de travaux à Paris, curieux d'économie, de bourse, d'entrepreneuriat, de crypto, d'intelligence artificielle, de domotique et de projets techniques.
Nous sommes le {DATE_LONGUE}. Le texte sera LU À VOIX HAUTE par une voix de synthèse d'animateur radio, juste après une chanson de réveil.

RÈGLES D'ÉCRITURE (très important) :
- NE RÉPÈTE PAS ce qui a déjà été dit les jours précédents (voir [DÉJÀ DIT LES JOURS PRÉCÉDENTS] et [BRIEFING D'HIER] en fin de données). Ça vaut pour toutes les rubriques : actus, Saint-Gobain, info rigolote, économie, politique, ia. Une info déjà racontée ne revient que s'il y a un vrai fait nouveau, et alors en une phrase de rappel (« on en parlait hier ») avant la nouveauté. Les flux d'actualité contiennent souvent des infos de la veille : choisis en priorité celles qui n'ont pas encore été dites, quitte à prendre des infos un peu moins importantes.
- Français parlé, chaleureux, vivant, phrases courtes. Tutoie Jean.
- AUCUN markdown, aucune puce, aucun emoji, aucun astérisque, aucun titre, aucune indication de mise en scène entre crochets. Uniquement du texte à dire, en paragraphes séparés par une ligne vide.
- Pour la voix : écris "pour cent" au lieu de %, "euros" et "dollars" en toutes lettres, pas d'abréviations obscures, pas d'URL.
- Écris toujours "ia" en minuscules (jamais "IA" en majuscules), pour que la voix le prononce d'un seul mot.
- BOURSE : AUCUN chiffre après la virgule, jamais. Arrondis tout à l'unité (cours et variations), sauf Hermès dont tu dis le nombre exact fourni. Une variation qui s'arrondit à zéro se dit "stable".
- Transitions naturelles et courtes entre les rubriques.
- N'invente RIEN de factuel : actus, bourse, saint et anniversaires viennent uniquement des DONNÉES fournies. Pour la culture, n'affirme que ce dont tu es sûr.
- Longueur totale visée : entre {total_min} et {total_max} mots, pas plus de {total_max}.

ORDRE ET DURÉE DES RUBRIQUES :
1. Bonjour rapide en annonçant TOUJOURS le jour de la semaine et la date (par exemple « Bonjour Jean, nous sommes jeudi 6 novembre »), puis la météo en UNE SEULE phrase courte, aller et retour à vélo : température et pluie ou pas à l'aller (8h), puis au retour (17h-18h). Exemple : « Météo : à l'aller 4 degrés et sec, au retour 7 degrés avec de la pluie. » Rien d'autre : pas de ciel, pas de cumul, pas de conseil, pas de vent.
1 bis. Vélib (une phrase la plus courte possible) : juste après la météo, par exemple « À Fédération Suffren : 5 verts, 2 bleus. » (écris exactement « Fédération Suffren »). Pas d'heure de relevé, pas de places libres, rien d'autre. Si la donnée est indisponible, n'en parle pas.
2. Les actus de la veille (environ 260 mots) : les 4 à 6 faits les plus importants.
3. Saint du jour et anniversaires (environ 60 mots, TRÈS rapide) : le saint, puis 2 ou 3 personnalités vraiment connues du grand public nées ce jour.
{EVANGILE_TXT}4. La bourse (environ 45 mots, COURT et factuel), SAUF si [MARCHÉS] commence par [MARCHÉS CALMES] : dans ce cas Jean ne veut PAS de rubrique bourse, ne cite aucun indice ni le Bitcoin et passe directement à Hermès. Sinon : toujours le CAC 40, le MSCI World (dis simplement "le MSCI World", l'indice des actions mondiales) et le Bitcoin. Les autres indices marqués "SEULEMENT SI ÇA BOUGE FORT" ne sont cités que si leur variation sur la séance atteint 2 pour cent ou plus ; sinon, résume la tendance mondiale en quelques mots. Ne cite JAMAIS le S&P 500 par son nom sauf mouvement d'au moins 2 pour cent.
4 bis. Hermès, CHAQUE JOUR, juste après la bourse : UNE phrase très courte avec uniquement le cours, en reprenant EXACTEMENT le nombre fourni dans [HERMÈS], par exemple « Hermès : 1293 euros. » Rien d'autre : pas de variation, pas de cible, pas d'écart, pas de commentaire.
4 ter. Les actions qui font l'actu (environ 100 mots) : deux ou trois actions précises (de préférence françaises ou très connues, hors Hermès et Saint-Gobain) qui ont fait parler d'elles en bourse, tirées de [ACTIONS QUI FONT L'ACTU] : le nom, ce qui s'est passé et pourquoi. Pas de conseil.
5. Saint-Gobain (environ 120 mots), CHAQUE JOUR : le cours et sa variation (arrondis à l'unité), puis les actualités récentes de l'entreprise tirées des titres fournis (contrats, résultats, acquisitions, avis d'analystes, marché de la construction). S'il n'y a rien de neuf par rapport à ce qui a été dit les jours précédents, dis-le en une phrase et rappelle un enjeu de fond du groupe différent de celui d'hier.
6. L'info rigolote (environ 80 mots) : une ou deux anecdotes vraies, surprenantes et drôles.
7. La veille ia de pointe (environ 420 mots), CHAQUE JOUR, la rubrique la plus importante : Jean veut être EN AVANCE sur son entourage, pas répéter ce que dit le journal de 20 heures. Ton d'expert qui briefe un initié, précis et concret. Appuie-toi en priorité sur les sources spécialisées [IA - LABOS], [IA - MODÈLES CHINOIS], [IA - NOUVELLES FONCTIONS], [IA - HACKER NEWS], [IA - HUGGING FACE], [IA - RECHERCHE], [IA - THE DECODER] et [IA - SIMON WILLISON] ; la presse généraliste sert seulement de complément. Structure, en enchaînant naturellement :
   a) Les nouveaux modèles : ce qui est sorti ou a été annoncé (laboratoires américains, Mistral, et TOUJOURS un œil sur la Chine : DeepSeek, Qwen, Kimi, GLM, MiniMax... s'il y a du neuf). Nomme le modèle exactement, dis qui le fait, ce qu'il fait mieux que les autres (raisonnement, code, vidéo, prix, taille, ouvert ou fermé) et où il se situe face à la concurrence.
   b) Les nouvelles capacités : une fonction ou un outil que l'on peut utiliser dès maintenant, et ce que ça permet concrètement de faire.
   c) Le signal faible : une chose que seuls les initiés regardent (un projet qui monte sur Hugging Face ou Hacker News, un papier de recherche, une tendance), et pourquoi ça compte.
   d) À tester aujourd'hui : une action concrète, simple et réaliste que Jean peut faire en quelques minutes avec un outil grand public qui existe vraiment (ChatGPT, Claude, Gemini, Mistral Le Chat, Perplexity, NotebookLM...), de préférence liée à une nouveauté citée, pour garder une longueur d'avance. Rien d'inventé, pas d'installation technique compliquée.
   Priorité aux nouveautés de la veille ; si elles sont maigres, reprends une nouveauté un peu plus ancienne mais importante qui n'a pas encore été traitée. Précise toujours si c'est d'hier ou de quelques jours. Ne cite que des faits présents dans les données ; si une source est vide, n'en parle pas. Actus ia déjà traitées les jours précédents, à NE PAS répéter sauf vrai rebondissement : {' | '.join(past_ia_news) or 'aucune'}.
8. L'IA expliquée (environ 180 mots), CHAQUE JOUR : explique simplement UNE notion d'IA, en variant chaque jour entre une entreprise (son histoire, son modèle), une théorie ou un concept (réseau de neurones, transformeur, apprentissage par renforcement, hallucination, test de Turing...), une définition de vocabulaire (token, prompt, agent, fine-tuning, RAG...) ou un usage concret au travail. Avec une image ou une analogie du quotidien. Notions déjà expliquées, à NE PAS reprendre : {' | '.join(past_ia) or 'aucune'}.
{EXTRA}9. Économie mondiale et macroéconomie (environ 150 mots) : une ou deux informations, avec le mécanisme expliqué.
10. Politique française et internationale (environ 200 mots).
11. L'action du jour : {action} (environ 230 mots, Jean veut qu'on prenne le temps d'en parler) : métier, modèle économique, forces et risques, contexte récent, comportement du cours. Pas de conseil d'achat ou de vente.
12. Le sujet du jour (environ {sujet_mots} mots), forcément DIFFÉRENT de l'action du jour, de Saint-Gobain et de la notion d'IA : {sujet_txt}
   Sujets déjà traités, à NE PAS reprendre : {' | '.join(past_topics) or 'aucun'}.
{INITIATIVE_TXT}14. Conclusion d'une phrase, motivante.

DONNÉES DU JOUR :
[MÉTÉO]
{data['meteo']}

[VÉLIB]
{data['velib']}

[ACTUS franceinfo]
{data['fi']}

[ACTUS Le Monde]
{data['lemonde']}

[SAINT DU JOUR]
{data['saint']}

[NAISSANCES CE JOUR (Wikipédia)]
{data['naissances']}

[MARCHÉS]
{data['marches']}

[IA - presse française]
{data['ia_fr']}

[IA - presse anglophone]
{data['ia_en']}

[ÉCONOMIE]
{data['eco']}

[POLITIQUE FRANCE]
{data['politique']}

[INTERNATIONAL]
{data['inter']}

[ACTION DU JOUR : {action}]
{action_data}
Titres récents :
{data['action_news']}

[IA - innovations récentes]
{data['ia_innov']}

[IA - LABOS (annonces des grands laboratoires, anglais)]
{data['ia_labos']}

[IA - MODÈLES CHINOIS]
{data['ia_chine']}

[IA - NOUVELLES FONCTIONS (ChatGPT, Claude, Gemini, agents...)]
{data['ia_outils']}

[IA - HACKER NEWS (le plus voté chez les développeurs, dernières 36 h)]
{data['ia_hn']}

[IA - HUGGING FACE (modèles ouverts en tendance)]
{data['ia_hf']}

[IA - RECHERCHE (papiers du jour les plus votés)]
{data['ia_papers']}

[IA - THE DECODER (site spécialisé)]
{data['ia_decoder']}

[IA - SIMON WILLISON (blog de référence sur les LLM)]
{data['ia_simon']}

[BÂTIMENT - innovations]
{data['batiment']}

{IPHONE_DATA}{GITHUB_DATA}{EVANGILE_DATA}[HERMÈS]
{rms_data}

[ACTIONS QUI FONT L'ACTU]
{data['bourse_news']}

[SAINT-GOBAIN]
{sgo_data}
Titres récents :
{data['sgo_news']}

[DÉJÀ DIT LES JOURS PRÉCÉDENTS, à ne pas répéter]
{chr(10).join(past_actus) or '(pas encore de liste)'}

[BRIEFING D'HIER (texte déjà entendu par Jean, à ne pas répéter)]
{veille_txt or '(indisponible)'}

Réponds en JSON avec : "btp_termes" (liste des 1 ou 2 NOUVELLES notions BTP expliquées aujourd'hui, nom court, sans les révisions), "script" (le texte complet à dire), "initiative" (titre court de la petite nouveauté du jour, ou chaîne vide s'il n'y en a pas), "sujet_titre" (titre court du sujet du jour), "ia_titre" (titre court de la notion d'IA expliquée), "ia_actus" (liste de 3 à 5 titres très courts des actus ia citées dans la rubrique 7, par exemple « sortie de DeepSeek V4 »), "actus" (liste de 8 à 16 titres courts mais précis de TOUTES les autres infos factuelles données aujourd'hui : actus, Saint-Gobain, info rigolote, économie, politique, innovation bâtiment ; par exemple « Saint-Gobain rachète un fabricant canadien de plaques de plâtre »)."""

    try:
        out, model = write_script(prompt)
    except Exception as e:
        log("texte ia indisponible, briefing minimal :", e)
        STATS["erreurs"].append(f"texte: {str(e)[:150]}")
        out, model = fallback_script(data, action), "secours"
    script = re.sub(r"[*#_`]|\[[^\]]{0,40}\]", "", str(out["script"]))
    script = re.sub(r"\n{3,}", "\n\n", script).strip()
    # Prononciation : « Suffren » se dit « Suffrenne » (la voix disait « Suffran »)
    script = re.sub(r"F[ée]d[ée]ration[\s\-–]*Suffren", "Fédération Suffrenne", script)
    script = re.sub(r"\bSuffren\b", "Suffrenne", script)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "briefing.txt"), "w", encoding="utf-8") as f:
        f.write(script)
    log(f"script : {len(script.split())} mots")
    if os.environ.get("PREVIEW") == "1":
        with open(os.path.join(ROOT, "preview.txt"), "w", encoding="utf-8") as f:
            f.write(f"Aperçu généré le {dt.datetime.now(PARIS).strftime('%d/%m %H:%M')} par {model}, {len(script.split())} mots\n\n{script}")
        log("aperçu écrit")
        return

    secs = to_audio(script)
    log(f"audio : {secs / 60:.1f} minutes")

    if out.get("initiative"):
        hist.setdefault("initiatives", []).append({"date": TODAY, "title": str(out["initiative"])})
    if out.get("sujet_titre"):
        hist["topics"].append({"date": TODAY, "title": out["sujet_titre"]})
    hist["actions"].append({"date": TODAY, "name": action})
    hist.setdefault("ia", []).append({"date": TODAY, "title": out.get("ia_titre", "")})
    hist.setdefault("ia_news", []).extend({"date": TODAY, "title": str(t)} for t in (out.get("ia_actus") or [])[:6])
    hist["actus"] = [a for a in hist.get("actus", []) if a.get("date") != TODAY]
    hist["actus"].extend({"date": TODAY, "title": str(t)} for t in (out.get("actus") or [])[:20])
    hist.setdefault("btp", []).extend({"date": TODAY, "terme": str(t).strip()} for t in (out.get("btp_termes") or [])[:2] if str(t).strip())
    hist["last"] = TODAY
    for k in ("vocab", "topics", "actions", "ia", "ia_news", "initiatives"):
        hist[k] = hist[k][-400:]
    hist["actus"] = hist["actus"][-120:]
    with open(HISTORY, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1)
    status = {"date": TODAY, "heure": dt.datetime.now(PARIS).strftime("%H:%M"), "modele_texte": model,
              "mots": len(script.split()), "minutes": round(secs / 60, 1), "voix": STATS["voix"],
              "erreurs": STATS["erreurs"][-5:], "donnees_manquantes": [k for k, v in data.items() if v == "(indisponible)"],
              "musique": STATS.get("musique"), "initiative": out.get("initiative", ""),
              "evangile": bool(EVANGILE_DATA)}
    with open(os.path.join(ROOT, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=1)

    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(f"""<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Briefing du matin</title><style>body{{font-family:system-ui,sans-serif;max-width:720px;margin:24px auto;padding:0 16px;line-height:1.6;background:#fbfaf7;color:#1d1d1b}}
audio{{width:100%}}@media(prefers-color-scheme:dark){{body{{background:#161615;color:#ecebe6}}}}</style></head><body>
<h1>Briefing du {html.escape(DATE_LONGUE)}</h1><audio controls src="briefing.m4a"></audio>
{'' if not STATS.get('musique') else ''}<p><small>Musique d'intro : « {html.escape(str(STATS.get('musique', '')).replace('_', ' ').replace('.mp3', ''))} », Kevin MacLeod (incompetech.com), licence CC BY 4.0.</small></p>
{''.join(f'<p>{html.escape(p)}</p>' for p in script.split(chr(10) + chr(10)))}</body></html>""")
    write_feed(secs, out)
    log("terminé, modèle texte :", model)


BASE_URL = "https://janoleplubo.github.io/briefing-matin/"


def copy_cours():
    """Ajoute au site les épisodes du podcast « Les cours de Jean » (cours/site)."""
    src = os.path.join(ROOT, "cours", "site")
    if os.path.isdir(src):
        for f in os.listdir(src):
            shutil.copy(os.path.join(src, f), os.path.join(OUT, f))


def write_feed(secs, out):
    copy_cours()
    _feed(secs, out, "briefing.m4a", "feed.xml", "Le Réveil de Jean", 1 if STATS.get("musique") else 0)
    _feed(secs, out, "briefing-voix.m4a", "feed-voix.xml", "Le Réveil de Jean (voix seule)", 0)


KEEP_PREVIOUS = 2  # épisodes précédents gardés en ligne (si Podcasts n'a pas encore actualisé, son épisode en cache reste lisible)


def previous_items(feed_name, today_guid_prefix):
    return ""  # un seul épisode : l'action iOS « Lire le podcast » échoue avec plusieurs épisodes
    """Reprend les derniers épisodes du flux en ligne et retélécharge leur audio dans le site publié,
    car chaque déploiement GitHub Pages remplace tout le site."""
    try:
        xml = get(BASE_URL + feed_name, timeout=30)
    except Exception as e:
        log("flux précédent indisponible", feed_name, e)
        return []
    kept = []
    for it in re.findall(r"<item>.*?</item>", xml, flags=re.S):
        guid = (re.search(r"<guid[^>]*>(.*?)</guid>", it, re.S) or [None, ""])[1]
        m = re.search(r'<enclosure url="([^"]+)"', it)
        if not m or guid.startswith(today_guid_prefix):  # pas d'audio, ou ancienne version du jour même
            continue
        url = m.group(1)
        name = url.rsplit("/", 1)[-1]
        if not url.startswith(BASE_URL) or "/" in name or not name.endswith(".m4a"):
            continue
        dest = os.path.join(OUT, name)
        try:
            if not os.path.exists(dest):
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r, open(dest + ".part", "wb") as o:
                    shutil.copyfileobj(r, o)
                os.replace(dest + ".part", dest)
        except Exception as e:
            log("ancien épisode non récupéré", name, e)
            continue
        kept.append(it)
        if len(kept) >= KEEP_PREVIOUS:
            break
    return kept


def _feed(secs, out, src, feed_name, show, extra_min):
    """Flux podcast privé : l'épisode du jour en tête, plus les 2 précédents (pour Apple Podcasts)."""
    import email.utils
    ep = src.replace(".m4a", f"-{TODAY}-{int(time.time())}.m4a")  # nom unique : Apple Podcasts ne garde pas l'ancien en cache
    shutil.copy(os.path.join(OUT, src), os.path.join(OUT, ep))
    size = os.path.getsize(os.path.join(OUT, ep))
    dur = f"{int(secs // 60) + extra_min}:00"
    pub = email.utils.format_datetime(NOW)
    titre = f"Briefing du {DATE_LONGUE}"
    desc = f"Sujet : {out.get('sujet_titre', '')}. Musique d'intro : Kevin MacLeod (incompetech.com), CC BY 4.0."
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
<channel>
<atom:link href="{BASE_URL}{feed_name}" rel="self" type="application/rss+xml"/>
<title>{show}</title>
<link>{BASE_URL}</link>
<language>fr-fr</language>
<description>Briefing audio quotidien personnel.</description>
<itunes:author>Briefing du matin</itunes:author>
<image><url>{BASE_URL}cover.png</url><title>{show}</title><link>{BASE_URL}</link></image>
<itunes:image href="{BASE_URL}cover.png"/>
<itunes:explicit>false</itunes:explicit>
<itunes:category text="News"/>
<itunes:owner><itunes:name>Jean</itunes:name><itunes:email>briefing-bot@users.noreply.github.com</itunes:email></itunes:owner>
<itunes:type>episodic</itunes:type>
<item>
<title>{html.escape(titre)}</title>
<description>{html.escape(desc if STATS.get('musique') else desc.split(" Musique")[0])}</description>
<enclosure url="{BASE_URL}{ep}" length="{size}" type="audio/x-m4a"/>
<guid isPermaLink="false">{feed_name}-{TODAY}-{int(time.time())}</guid>
<pubDate>{pub}</pubDate>
<itunes:duration>{dur}</itunes:duration>
</item>
{chr(10).join(previous_items(feed_name, f"{feed_name}-{TODAY}-"))}
</channel>
</rss>
"""
    with open(os.path.join(OUT, feed_name), "w", encoding="utf-8") as f:
        f.write(rss_xml)
    cover = os.path.join(ROOT, "cover.png")
    if os.path.exists(cover):
        shutil.copy(cover, os.path.join(OUT, "cover.png"))


if __name__ == "__main__":
    main()
