#!/usr/bin/env python3
"""
Picwalk → Instagram.

Trasforma le note e gli articoli pubblicati su Substack in post Instagram
(immagine 4:5 + didascalia) e li pubblica con l'API ufficiale di Instagram
(«Instagram API»). Substack non risponde ai server di GitHub, quindi il lavoro è diviso:
il Mac legge Substack e prepara il post («serata», ogni 15 minuti con launchd),
GitHub Actions lo riceve in media/prossimo.json e lo pubblica all'ora scritta lì
(«pubblica_dalle», le 18: il Mac lo prepara già dalle 12:15).

Comandi:
  python3 picwalk_ig.py anteprima [N]  immagini e didascalie dell'ultimo articolo
                                       e delle ultime N note, senza pubblicare
  python3 picwalk_ig.py prepara [--forza]
                                       sceglie cosa pubblicare oggi e prepara
                                       immagine e didascalia in media/
  python3 picwalk_ig.py pubblica       pubblica su Instagram quello che «prepara»
                                       ha lasciato in media/prossimo.json
  python3 picwalk_ig.py pagina         rigenera la pagina dei link (index.html)
  python3 picwalk_ig.py rinnova        controlla il token (e rinnova quelli che scadono)
  python3 picwalk_ig.py storia         recupero: pubblica la storia del post di oggi se manca
  python3 picwalk_ig.py serata [--subito]
                                       sul Mac, dalle 18: prepara il post del giorno
                                       (e, nel giorno dei reel, il reel della settimana)
                                       e lo carica su GitHub, che lo pubblica
  python3 picwalk_ig.py reel-anteprima [nota-ID]
                                       sul Mac: il video del reel in anteprime/, senza pubblicare
                                       (serve ffmpeg: pip install imageio-ffmpeg)
  python3 picwalk_ig.py reel-prepara [--forza]
                                       sul Mac: mette subito in coda il reel della settimana
  python3 picwalk_ig.py reel [--prova] su GitHub: crea il video e pubblica il reel in coda
                                       (--prova lo carica su Instagram senza pubblicarlo)

Segreti (solo per «pubblica», come variabili d'ambiente):
  IG_TOKEN  token lungo di Instagram, serve solo la prima volta
  CHIAVE    frase segreta con cui il token rinnovato viene cifrato in segreti/token.enc
"""
from __future__ import annotations

import base64
import datetime as dt
import email.utils
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

BASE = Path(__file__).resolve().parent
CONF = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
STATO = BASE / "stato.json"
SCELTE = BASE / "scelte.json"
MEDIA = BASE / "media"
PROSSIMO = MEDIA / "prossimo.json"
TOKEN_ENC = BASE / "segreti" / "token.enc"
PAGINA = BASE / "index.html"
UA = "Mozilla/5.0 (compatible; picwalk-instagram/1.0)"
try:
    from zoneinfo import ZoneInfo
    ROMA = ZoneInfo("Europe/Rome")
except Exception:  # senza database dei fusi: ora solare fissa
    ROMA = dt.timezone(dt.timedelta(hours=1))
SEGNO_SERATA = BASE / ".ultima_serata"  # sul Mac: giorno dell'ultimo post caricato
REEL = MEDIA / "reel.json"
SEGNO_REEL = BASE / ".ultimo_reel"  # sul Mac: settimana dell'ultimo reel caricato


# ───────────────────────── utilità ─────────────────────────

def scarica(url: str, tentativi: int = 3) -> bytes:
    for i in range(tentativi):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read()
        except Exception:
            if i == tentativi - 1:
                raise
            time.sleep(4 * (i + 1))
    raise RuntimeError("irraggiungibile")


def leggi_json(percorso: Path, predefinito):
    if percorso.exists():
        return json.loads(percorso.read_text(encoding="utf-8"))
    return predefinito


def scrivi_json(percorso: Path, dati) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    percorso.write_text(json.dumps(dati, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def colore(nome: str) -> tuple:
    h = CONF["colori"][nome].lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def con_utm(url: str, utm: str | None = None) -> str:
    return url + ("&" if "?" in url else "?") + (utm or CONF["utm"])


def ora_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def da_iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def output_github(chiave: str, valore: str) -> None:
    f = os.environ.get("GITHUB_OUTPUT")
    if f:
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"{chiave}={valore}\n")


# ───────────────────────── sorgenti ─────────────────────────

def leggi_note(limite: int = 20, pagine: int = 1) -> list[dict]:
    """Note pubblicate da Picwalk (non risposte, non restack), dalla più recente.
    Con «pagine» > 1 va indietro nell'archivio (limite note per pagina)."""
    uid = CONF["substack_user_id"]
    elementi, cursore = [], None
    for _ in range(pagine):
        url = f"https://substack.com/api/v1/reader/feed/profile/{uid}?types%5B%5D=note&limit={limite}"
        if cursore:
            url += "&cursor=" + urllib.parse.quote(cursore)
        dati = json.loads(scarica(url))
        elementi += dati.get("items", [])
        cursore = dati.get("nextCursor")
        if not cursore:
            break
    note = []
    for it in elementi:
        c = it.get("comment") or {}
        if it.get("type") != "comment" or (it.get("context") or {}).get("type") != "note":
            continue
        if c.get("user_id") != uid or c.get("ancestor_path"):
            continue
        testo = (c.get("body") or "").strip()
        if not testo:
            continue
        immagine = None
        for a in c.get("attachments") or []:
            if a.get("type") == "image" and a.get("imageUrl"):
                immagine = a["imageUrl"]
                break
        if not immagine:  # nota che rilancia un articolo: si usa la sua copertina
            for a in c.get("attachments") or []:
                post = a.get("post") or {}
                if a.get("type") == "post" and post.get("cover_image"):
                    immagine = post["cover_image"]
                    break
        rimanda = [(a.get("post") or {}).get("slug") for a in c.get("attachments") or [] if a.get("type") == "post"]
        note.append({
            "id": f"nota-{c['id']}",
            "tipo": "nota",
            "rimanda_a": rimanda[0] if rimanda and rimanda[0] else None,
            "data": c["date"],
            "testo": testo,
            "aggancio": aggancio(testo),
            "immagine": immagine,
            "link": con_utm(f"https://substack.com/@{CONF['substack_handle']}/note/c-{c['id']}"),
            "reazioni": c.get("reaction_count") or 0,
            "restack": c.get("restacks") or 0,
            "commenti": c.get("children_count") or 0,
        })
    return note


def _testo_da_html(frammento: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", frammento)).strip()


def leggi_articoli(limite: int = 3) -> list[dict]:
    radice = ET.fromstring(scarica(CONF["pubblicazione"].rstrip("/") + "/feed"))
    ns = {"content": "http://purl.org/rss/1.0/modules/content/"}
    articoli = []
    for it in radice.find("channel").findall("item")[:limite]:
        link = (it.findtext("link") or "").strip()
        slug = link.rstrip("/").rsplit("/", 1)[-1]
        enc = it.find("enclosure")
        corpo = it.findtext("content:encoded", default="", namespaces=ns)
        paragrafi = [_testo_da_html(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", corpo, flags=re.S)]
        estratto = ""
        for p in paragrafi:
            if not p:
                continue
            if len(estratto) + len(p) > 700:
                break
            estratto += ("\n\n" if estratto else "") + p
        titolo = (it.findtext("title") or "").strip()
        sottotitolo = (it.findtext("description") or "").strip()
        # la prima foto nel testo: la copertina spesso è una grafica con le scritte
        nel_testo = re.search(r'<img[^>]+src="([^"]+)"', corpo)
        articoli.append({
            "id": f"articolo-{slug}",
            "tipo": "articolo",
            "data": email.utils.parsedate_to_datetime(it.findtext("pubDate")).isoformat(),
            "titolo": titolo,
            "sottotitolo": sottotitolo,
            "testo": estratto,
            "aggancio": titolo,
            "immagine": enc.get("url") if enc is not None else None,
            "foto_nel_testo": html.unescape(nel_testo.group(1)) if nel_testo else None,
            "link": con_utm(link),
        })
    return articoli


# ───────────────────────── scelte editoriali ─────────────────────────

def aggancio(testo: str, massimo: int = 230) -> str:
    """Il primo paragrafo della nota: è l'aggancio che va sull'immagine."""
    primo = testo.strip().split("\n")[0].strip()
    if len(primo) <= massimo:
        return primo
    frasi = re.split(r"(?<=[.?!…»])\s+", primo)
    out = ""
    for f in frasi:
        if len(out) + len(f) + 1 > massimo:
            break
        out = (out + " " + f).strip()
    if not out:
        out = primo[:massimo].rsplit(" ", 1)[0] + "…"
    return out


def autori_protetti() -> list[str]:
    righe = (BASE / "autori_protetti.txt").read_text(encoding="utf-8").splitlines()
    return [r.strip() for r in righe if r.strip() and not r.lstrip().startswith("#")]


def scegli_modo(el: dict) -> tuple[str, str]:
    """foto | card | salta, più il motivo (per l'anteprima e per la riga della card)."""
    scelte = leggi_json(SCELTE, {})
    if scelte.get(el["id"]) in ("foto", "card", "salta"):
        return scelte[el["id"]], "scelta a mano"
    if not el.get("immagine"):
        return "card", "senza foto"
    testo = " ".join([el.get("titolo", ""), el.get("sottotitolo", ""), el["testo"]])
    if re.search(r"\[\s*foto[^\]]*pubblico dominio", testo, re.I):  # lo dice la riga del credito: si può mostrare
        return "foto", "pubblico dominio"
    for nome in autori_protetti():
        if re.search(r"(?<![\w-])" + re.escape(nome) + r"(?![\w-])", testo):
            return "card", f"nomina {nome}"
    return "foto", ""


def categoria(el: dict) -> str:
    if el["tipo"] == "articolo":
        return "articolo"
    if el["aggancio"].startswith("Vuoi"):
        return "consiglio"
    if re.search(r"\b1[89]\d\d\b", el["testo"]):
        return "storia"
    return "consiglio"


def togli_menzioni(testo: str) -> str:
    # su Instagram una @menzione di Substack taggherebbe un account sconosciuto
    return re.sub(r"(?<!\S)@(?=\w)", "", testo)


def didascalia(el: dict, invito: str | None = None) -> str:
    tag = " ".join(CONF["hashtag"][categoria(el)][:5])
    if el["tipo"] == "articolo":
        corpo = "\n\n".join(x for x in (el["titolo"], el["sottotitolo"], el["testo"]) if x)
        invito = invito or CONF["invito_articolo"]
    else:
        corpo = el["testo"]
        invito = invito or CONF["invito_nota"]
    corpo = togli_menzioni(corpo)
    coda = f"\n\n{invito}\n\n{tag}"
    spazio = 2100 - len(coda)
    if len(corpo) > spazio:
        corpo = corpo[:spazio - 1].rsplit(" ", 1)[0] + "…"
    return corpo + coda


# ───────────────────────── grafica ─────────────────────────

W, H, M = 1080, 1350, 84
_FONT: dict = {}
_EMOJI = re.compile("[\U0001F000-\U0001FFFF☀-➿️‍]")


def font(file: str, size: int, peso: int | None = None):
    k = (file, size, peso)
    if k not in _FONT:
        f = ImageFont.truetype(str(BASE / "fonts" / file), size)
        if peso is not None:
            try:
                f.set_variation_by_axes([peso])
            except Exception:
                pass
        _FONT[k] = f
    return _FONT[k]


def per_grafica(s: str) -> str:
    return _EMOJI.sub("", s).replace(" ", " ").replace(" ", " ").strip()


def a_capo(testo: str, f, larghezza: int) -> list[str]:
    righe = []
    for par in testo.split("\n"):
        riga = ""
        for parola in par.split():
            prova = (riga + " " + parola).strip()
            if f.getlength(prova) <= larghezza or not riga:
                riga = prova
            else:
                righe.append(riga)
                riga = parola
        righe.append(riga)
    return righe


def adatta(testo, file, peso, larghezza, alt_max, da, a, interl=1.3):
    """Il corpo più grande (da → a) che fa stare il testo nell'altezza data."""
    for size in range(da, a - 1, -2):
        f = font(file, size, peso)
        righe = a_capo(testo, f, larghezza)
        if len(righe) * size * interl <= alt_max:
            return f, righe, size
    return f, righe, size


def scrivi_righe(d, x, y, righe, f, size, col, interl=1.3) -> int:
    for r in righe:
        d.text((x, y), r, font=f, fill=col)
        y += int(size * interl)
    return y


def spaziato(d, x, y, testo, f, col, spazio=3) -> int:
    for ch in testo:
        d.text((x, y), ch, font=f, fill=col)
        x += f.getlength(ch) + spazio
    return int(x)


def larghezza_spaziata(testo, f, spazio=3) -> float:
    return sum(f.getlength(c) + spazio for c in testo) - spazio


def occhiello(d, testo, col_barra, col_testo, y=M):
    d.rectangle([M, y + 11, M + 40, y + 16], fill=col_barra)
    spaziato(d, M + 56, y, testo, font("Lato-Bold.ttf", 24), col_testo, 4)


def piede(tela, d, col_testo, destra: str | None, alt: int = H, basso: int = M):
    logo = Image.open(BASE / "asset" / "logo.png").convert("RGBA").resize((64, 64), Image.LANCZOS)
    y = alt - basso - 64
    tela.paste(logo, (M, y), logo)
    f = font("Lato-Bold.ttf", 26)
    spaziato(d, M + 82, y + 18, "PICWALK", f, col_testo, 5)
    if destra:
        fr = font("Lato-Regular.ttf", 28)
        d.text((W - M - fr.getlength(destra), y + 17), destra, font=fr, fill=col_testo)


def carica_foto(url: str, sfondo) -> Image.Image:
    im = Image.open(io.BytesIO(scarica(url)))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        base = Image.new("RGB", im.size, sfondo)
        base.paste(im, mask=im.split()[-1])
        return base
    return im.convert("RGB")


def incolla(tela, foto, box) -> None:
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    s = min(bw / foto.width, bh / foto.height, 2.0)
    nw, nh = int(foto.width * s), int(foto.height * s)
    tela.paste(foto.resize((nw, nh), Image.LANCZOS), (x0 + (bw - nw) // 2, y0 + (bh - nh) // 2))


def velata(foto: Image.Image, misura: tuple, sfondo) -> Image.Image:
    """La foto a tutta pagina, in bianco e nero e coperta dal blu: si intuisce, non domina.
    Quanto si vede e quanto è sfocata lo decide «card_velata» in config.json."""
    velo = CONF.get("card_velata", {})
    im = ImageOps.fit(ImageOps.grayscale(foto).convert("RGB"), misura, Image.LANCZOS)
    if velo.get("sfocatura"):
        im = im.filter(ImageFilter.GaussianBlur(velo["sfocatura"]))
    return Image.blend(Image.new("RGB", misura, sfondo), im, velo.get("foto", 0.3))


def foto_velata(el: dict, modo: str, motivo: str) -> str | None:
    """L'indirizzo della foto da mettere velata sullo sfondo, oppure None. Vale per gli autori
    protetti e, con «tutte», per ogni post con la foto. Le scelte a mano di scelte.json restano
    com'erano: «foto» = foto in chiaro, «card» = tutta blu."""
    velo = CONF.get("card_velata", {})
    if not (velo.get("attiva") and el.get("immagine")) or motivo == "scelta a mano":
        return None
    if motivo.startswith("nomina") or (modo == "foto" and velo.get("tutte")):
        return el.get("foto_nel_testo") or el["immagine"]
    return None


def rendi(el: dict, percorso: Path, modo: str, motivo: str, storia: bool = False) -> None:
    """Post 4:5 (1080×1350) oppure storia 9:16 (1080×1920). Nella storia restano liberi
    in alto e in basso i bordi che Instagram copre con il nome e con la barra delle risposte."""
    blu, giallo, carta = colore("blu"), colore("giallo"), colore("carta")
    articolo = el["tipo"] == "articolo"
    titolo = per_grafica(el["aggancio"])
    occ = CONF["occhiello_articolo"] if articolo else \
        CONF.get("occhiello_archivio", CONF["occhiello_nota"]) if el.get("archivio") else CONF["occhiello_nota"]
    larg = W - 2 * M
    alt, alto, basso = (1920, 250, 300) if storia else (H, M, M)
    destra = CONF["piede_storia"] if storia else CONF["piede_foto"]
    sfondo = foto_velata(el, modo, motivo)

    if modo == "foto" and not sfondo:
        tela = Image.new("RGB", (W, alt), carta)
        d = ImageDraw.Draw(tela)
        occhiello(d, occ, giallo, blu, alto)
        y = alto + 62
        alt_titolo = (330 if articolo else 420) if storia else (250 if articolo else 330)
        f, righe, s = adatta(titolo, "LibreBaskerville.ttf", 700, larg, alt_titolo, 64 if storia else 58, 34)
        y = scrivi_righe(d, M, y, righe, f, s, blu)
        if articolo and el.get("sottotitolo"):
            fs, rs, ss = adatta(per_grafica(el["sottotitolo"]), "LibreBaskerville-Italic.ttf", 400, larg, 130, 30, 24)
            y = scrivi_righe(d, M, y + 14, rs, fs, ss, blu, 1.35)
        foto = carica_foto(el["immagine"], carta)
        incolla(tela, foto, (M, y + 36, W - M, alt - basso - 64 - 40))
        piede(tela, d, blu, destra, alt, basso)
    else:
        tela = Image.new("RGB", (W, alt), blu)
        if sfondo:
            try:
                tela = velata(carica_foto(sfondo, blu), (W, alt), blu)
            except Exception as e:
                print(f"  (foto di sfondo non caricata, card senza velo: {e})")
        d = ImageDraw.Draw(tela)
        occhiello(d, occ, giallo, giallo, alto)
        if articolo:
            riga = CONF["riga_card_articolo"]
        elif motivo == "senza foto" or (sfondo and not motivo.startswith("nomina")):  # o foto libera sullo sfondo
            riga = CONF["riga_card_senza_foto"]
        else:
            riga = CONF["riga_card_foto_protetta"]
        f, righe, s = adatta(titolo, "LibreBaskerville.ttf", 700, larg, 640, 84, 44, 1.27)
        blocco = len(righe) * int(s * 1.27)
        sott = None
        if articolo and el.get("sottotitolo"):
            sott = adatta(per_grafica(el["sottotitolo"]), "LibreBaskerville-Italic.ttf", 400, larg, 170, 36, 26)
            blocco += 24 + len(sott[1]) * int(sott[2] * 1.35)
        fr = font("Lato-Regular.ttf", 34)
        righe_riga = a_capo(riga, fr, larg)
        blocco += 56 + 6 + 40 + len(righe_riga) * 46
        y = max(alto + 110, alto + (alt - alto - basso - 64 - blocco) // 2 + 20)
        y = scrivi_righe(d, M, y, righe, f, s, carta, 1.27)
        if sott:
            y = scrivi_righe(d, M, y + 24, sott[1], sott[0], sott[2], carta, 1.35)
        y += 56
        d.rectangle([M, y, M + 96, y + 6], fill=giallo)
        y += 46
        for r in righe_riga:
            d.text((M, y), r, font=fr, fill=carta)
            y += 46
        piede(tela, d, carta, None, alt, basso)  # la riga sopra dice già dove andare

    percorso.parent.mkdir(parents=True, exist_ok=True)
    tela.save(percorso, "JPEG", quality=90, optimize=True, progressive=False)


# ───────────────────────── reel ─────────────────────────
# Video 9:16 (1080×1920, 30 fotogrammi al secondo) fatto di tre scene in dissolvenza:
# l'aggancio che entra riga per riga, la foto con un lento avvicinamento (oppure, per le
# card, il seguito della nota) e la chiusura con l'invito. Testi lontani dai bordi che
# Instagram copre nei reel: in alto il titolo, in basso la didascalia, a destra i bottoni.

FPS, RH = 30, 1920
R_ALTO, R_BASSO, R_DESTRA = 280, 470, 150
DISSOLVENZA = 0.5


def _morbido(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def _lettura(testo: str) -> float:
    """Secondi per leggere il testo, circa 20 caratteri al secondo."""
    return min(6.0, max(1.8, len(testo) / 20))


class _Entrata:
    """Righe di testo che entrano una alla volta, con una dissolvenza e una piccola salita."""

    def __init__(self, righe, f, size, col, x, y, interl, inizio=0.2, passo=0.3, durata=0.55):
        alt = int(size * interl)
        self.col, self.durata, self.pezzi = col, durata, []
        for i, r in enumerate(righe):
            m = Image.new("L", (int(f.getlength(r)) + 6, int(size * 1.5)), 0)
            ImageDraw.Draw(m).text((0, 0), r, font=f, fill=255)
            self.pezzi.append((m, x, y + i * alt, inizio + i * passo))
        self.fine = self.pezzi[-1][3] + durata if self.pezzi else inizio

    def disegna(self, tela, t: float) -> None:
        for m, x, y, t0 in self.pezzi:
            a = _morbido((t - t0) / self.durata)
            if a <= 0:
                continue
            y += int(round(30 * (1 - a)))
            maschera = m if a >= 1 else m.point(lambda v, a=a: int(v * a))
            tela.paste(self.col, (x, y, x + m.width, y + m.height), maschera)


def _scena_testo(testo: str, sfondo, col, occ: str | None, col_occ, corsivo: bool = False):
    larg = W - M - R_DESTRA
    file, peso, da = ("LibreBaskerville-Italic.ttf", 400, 64) if corsivo else ("LibreBaskerville.ttf", 700, 92)
    testo = per_grafica(testo)
    f, righe, s = adatta(testo, file, peso, larg, 880, da, 40, 1.3)
    blocco = len(righe) * int(s * 1.3)
    alto, basso = R_ALTO + 100, RH - R_BASSO
    y = alto + max(0, (basso - alto - blocco) // 2 - 30)
    entrata = _Entrata(righe, f, s, col, M, y, 1.3)

    def fisso(tela: Image.Image) -> Image.Image:
        if occ:
            occhiello(ImageDraw.Draw(tela), occ, colore("giallo"), col_occ, R_ALTO)
        return tela

    fondo = None if callable(sfondo) else fisso(Image.new("RGB", (W, RH), sfondo))

    def fotogramma(t: float) -> Image.Image:
        tela = fisso(sfondo(t)) if fondo is None else fondo.copy()
        entrata.disegna(tela, t)
        return tela

    return entrata.fine + _lettura(testo) + DISSOLVENZA, fotogramma, entrata.fine + 0.3


def _scena_foto(foto: Image.Image, durata: float = 5.5):
    """La foto intera, che si avvicina piano (7%), su un fondo fatto con la foto stessa sfocata."""
    alto, basso = 220, RH - 420
    s = min((W - 96) / foto.width, (basso - alto) / foto.height)
    bw, bh = int(foto.width * s), int(foto.height * s)
    x0, y0 = (W - bw) // 2, alto + (basso - alto - bh) // 2
    margine = 1.12  # la sorgente è un po' più grande del riquadro: l'avvicinamento non sgrana
    sorgente = foto.resize((int(bw * margine), int(bh * margine)), Image.LANCZOS)
    fondo = ImageOps.fit(foto, (W // 10, RH // 10), Image.LANCZOS).filter(ImageFilter.GaussianBlur(4))
    fondo = Image.blend(fondo.resize((W, RH), Image.BICUBIC), Image.new("RGB", (W, RH), colore("blu")), 0.6)

    def fotogramma(t: float) -> Image.Image:
        a = margine / (1.0 + 0.07 * min(1.0, t / durata))
        cx, cy = sorgente.width / 2, sorgente.height / 2
        quadro = sorgente.transform((bw, bh), Image.Transform.AFFINE,
                                    (a, 0, cx - a * bw / 2, 0, a, cy - a * bh / 2),
                                    resample=Image.Resampling.BICUBIC)
        tela = fondo.copy()
        tela.paste(quadro, (x0, y0))
        return tela

    return durata, fotogramma, None


def _scena_chiusura(sfondo, col):
    r = CONF["reel"]
    larg = W - M - R_DESTRA
    f, righe, s = adatta(r["chiusura"], "LibreBaskerville.ttf", 700, larg, 420, 78, 44, 1.25)
    fr = font("Lato-Regular.ttf", 40)
    righe_r = a_capo(r["riga_chiusura"], fr, larg)
    blocco = 140 + 56 + len(righe) * int(s * 1.25) + 44 + 6 + 44 + len(righe_r) * 56
    y0 = R_ALTO + max(0, (RH - R_BASSO - R_ALTO - blocco) // 2)
    logo = Image.open(BASE / "asset" / "logo.png").convert("RGBA").resize((140, 140), Image.LANCZOS)

    def disegna(tela: Image.Image) -> Image.Image:
        d = ImageDraw.Draw(tela)
        tela.paste(logo, (M, y0), logo)
        spaziato(d, M + 166, y0 + 52, "PICWALK", font("Lato-Bold.ttf", 36), col, 6)
        y = scrivi_righe(d, M, y0 + 140 + 56, righe, f, s, col, 1.25) + 44
        d.rectangle([M, y, M + 96, y + 6], fill=colore("giallo"))
        y += 50
        for riga in righe_r:
            d.text((M, y), riga, font=fr, fill=col)
            y += 56
        return tela

    if callable(sfondo):
        return 3.2, (lambda t: disegna(sfondo(t))), None
    fondo = disegna(Image.new("RGB", (W, RH), sfondo))
    return 3.2, (lambda t: fondo), None


def _fondo_mobile(grande: Image.Image):
    """Lo sfondo velato (già più grande del video) che si avvicina piano per tutto il reel:
    0,5% al secondo, al massimo 10%. È una funzione del tempo dall'inizio del video, così
    nelle dissolvenze tra una scena e l'altra lo sfondo resta fermo e cambia solo il testo."""
    m = grande.width / W
    cx, cy = grande.width / 2, grande.height / 2

    def fondo(t: float) -> Image.Image:
        a = m / (1 + min(0.10, 0.005 * t))
        return grande.transform((W, RH), Image.Transform.AFFINE,
                                (a, 0, cx - a * W / 2, 0, a, cy - a * RH / 2),
                                resample=Image.Resampling.BICUBIC)

    return fondo


def seguito(el: dict, massimo: int = 180) -> str:
    """Per le card: le frasi che vengono dopo l'aggancio, troncate con «…»."""
    testo = togli_menzioni(el["testo"]).strip()
    primo, _, resto = testo.partition("\n")
    resto = " ".join(p.strip() for p in resto.split("\n") if p.strip())
    if not resto:
        return ""
    out = ""
    for frase in re.split(r"(?<=[.?!…»])\s+", resto):
        if len(out) + len(frase) + 1 > massimo:
            break
        out = (out + " " + frase).strip()
    if not out:
        out = resto[:massimo].rsplit(" ", 1)[0]
    if out.count("«") > out.count("»"):  # tagliato dentro una citazione: la si chiude
        out = out.rstrip(" …") + " …»"
    elif len(out) < len(resto) and not out.endswith((".", "?", "!", "…", "»")):
        out += " …"
    return out


def _ffmpeg() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        pass
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("Per i reel serve ffmpeg: pip install imageio-ffmpeg")
    return exe


def _musica() -> Path | None:
    """Un brano dalla cartella musica/ (a rotazione, uno a settimana), se c'è."""
    cartella = BASE / "musica"
    brani = sorted(p for p in cartella.glob("*") if p.suffix.lower() in (".mp3", ".m4a", ".aac", ".wav")) \
        if cartella.is_dir() else []
    return brani[ora_utc().isocalendar()[1] % len(brani)] if brani else None


def rendi_reel(el: dict, modo: str, foto: Path | None, uscita: Path,
               sfondo: Path | None = None) -> tuple[float, int]:
    """Scrive il reel in «uscita» (MP4 H.264 + AAC). Restituisce durata e istante della copertina (ms).
    Con «sfondo» (la foto già velata, preparata sul Mac) è nello stile dei post: aggancio, seguito
    e chiusura sopra la foto velata che si avvicina piano."""
    blu, giallo, carta = colore("blu"), colore("giallo"), colore("carta")
    occ = CONF["reel"]["occhiello"]
    if sfondo:
        fondo = _fondo_mobile(Image.open(sfondo).convert("RGB"))
        testi = [(el["aggancio"], False)] + ([(seguito(el), True)] if seguito(el) else [])
        scene, t0 = [], 0.0
        for testo, corsivo in testi:
            scene.append(_scena_testo(testo, (lambda t, t0=t0: fondo(t0 + t)), carta, occ, giallo, corsivo))
            t0 += scene[-1][0] - DISSOLVENZA
        scene.append(_scena_chiusura((lambda t, t0=t0: fondo(t0 + t)), carta))
    elif modo == "foto":
        scene = [_scena_testo(el["aggancio"], carta, blu, occ, blu),
                 _scena_foto(Image.open(foto).convert("RGB")),
                 _scena_chiusura(blu, carta)]
    else:
        scene = [_scena_testo(el["aggancio"], blu, carta, occ, giallo)]
        if seguito(el):
            scene.append(_scena_testo(seguito(el), blu, carta, occ, giallo, corsivo=True))
        scene.append(_scena_chiusura(carta, blu))
    inizi, t = [], 0.0
    for durata, _, _ in scene:
        inizi.append(t)
        t += durata - DISSOLVENZA
    totale = t + DISSOLVENZA
    copertina = int(scene[0][2] * 1000)

    cmd = [_ffmpeg(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{RH}", "-framerate", str(FPS), "-i", "-"]
    brano = _musica()
    if brano:
        cmd += ["-stream_loop", "-1", "-i", str(brano),
                "-af", f"afade=t=in:d=0.8,afade=t=out:st={max(0.0, totale - 1.8):.2f}:d=1.8"]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    cmd += ["-map", "0:v", "-map", "1:a", "-t", f"{totale:.3f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-maxrate", "12M", "-bufsize", "24M",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2", "-g", str(FPS * 2),
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-use_editlist", "0", "-movflags", "+faststart", str(uscita)]
    uscita.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(int(round(totale * FPS))):
            t = i / FPS
            k = max(j for j, t0 in enumerate(inizi) if t0 <= t)
            im = scene[k][1](t - inizi[k])
            if k > 0 and t - inizi[k] < DISSOLVENZA:
                im = Image.blend(scene[k - 1][1](t - inizi[k - 1]), im, (t - inizi[k]) / DISSOLVENZA)
            proc.stdin.write(im.tobytes())
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg non è riuscito a creare il reel (codice {proc.returncode}).")
    return totale, copertina


def salva_sfondo_reel(url: str, percorso: Path) -> None:
    """La foto già velata, un po' più grande del video (serve all'avvicinamento): nel repo
    pubblico va solo questa, non la foto originale."""
    grande = velata(carica_foto(url, colore("blu")), (int(W * 1.12), int(RH * 1.12)), colore("blu"))
    percorso.parent.mkdir(parents=True, exist_ok=True)
    grande.save(percorso, "JPEG", quality=92)


def salva_foto_reel(el: dict, percorso: Path) -> None:
    im = carica_foto(el["immagine"], colore("carta"))
    im.thumbnail((2000, 2000), Image.LANCZOS)
    percorso.parent.mkdir(parents=True, exist_ok=True)
    im.save(percorso, "JPEG", quality=90)


# ───────────────────────── Instagram ─────────────────────────

class ErroreIG(RuntimeError):
    def __init__(self, msg, codice=None):
        super().__init__(msg)
        self.codice = codice


def token_instagram(token: str) -> bool:
    """True per i token dell'accesso con Instagram (IGAA…), che scadono dopo 60 giorni.
    Gli altri (EAA…, token di utente di sistema delle app nuove) non scadono e usano graph.facebook.com."""
    return token.startswith("IG")


def ig(metodo: str, percorso: str, token: str, **param) -> dict:
    v = CONF.get("versione_api", "").strip("/")
    host = "graph.instagram.com" if token_instagram(token) else "graph.facebook.com"
    url = f"https://{host}/" + (v + "/" if v else "") + percorso.lstrip("/")
    param["access_token"] = token
    dati = urllib.parse.urlencode(param).encode()
    if metodo == "GET":
        req = urllib.request.Request(url + "?" + dati.decode(), headers={"User-Agent": UA})
    else:
        req = urllib.request.Request(url, data=dati, method="POST", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        corpo = e.read().decode(errors="replace")
        try:
            err = json.loads(corpo).get("error", {})
            raise ErroreIG(f"Instagram {e.code}: {err.get('message')} (codice {err.get('code')})", err.get("code"))
        except ValueError:
            raise ErroreIG(f"Instagram {e.code}: {corpo[:300]}")


def _openssl(argomenti: list[str], dati: bytes) -> bytes:
    cmd = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-a", "-A", *argomenti, "-pass", "env:CHIAVE"]
    return subprocess.run(cmd, input=dati, capture_output=True, check=True).stdout


def token_cifrato() -> str | None:
    if TOKEN_ENC.exists() and os.environ.get("CHIAVE"):
        try:
            return _openssl(["-d"], TOKEN_ENC.read_bytes()).decode().strip()
        except subprocess.CalledProcessError:
            print("⚠ segreti/token.enc non si decifra con CHIAVE: uso IG_TOKEN.")
    return None


def salva_token(token: str) -> None:
    if not os.environ.get("CHIAVE"):
        print("⚠ CHIAVE mancante: il token rinnovato non viene salvato.")
        return
    TOKEN_ENC.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_ENC.write_bytes(_openssl(["-e", "-salt"], token.encode()))


def token_valido() -> tuple[str, dict]:
    """Prova prima il token cifrato nel repo, poi il segreto IG_TOKEN."""
    candidati = [t for t in (token_cifrato(), os.environ.get("IG_TOKEN", "").strip()) if t]
    if not candidati:
        sys.exit("Manca il token: aggiungi il segreto IG_TOKEN nelle impostazioni del repo su GitHub.")
    ultimo = None
    for t in candidati:
        try:
            if token_instagram(t):
                return t, ig("GET", "me", t, fields="user_id,username")
            io_ = ig("GET", CONF["ig_user_id"], t, fields="id,username")
            return t, {"user_id": io_["id"], "username": io_.get("username")}
        except ErroreIG as e:
            ultimo = e
    raise SystemExit(f"Nessun token valido ({ultimo}). Rigenera il token nella app Meta e aggiorna IG_TOKEN.")


def forse_rinnova(token: str, stato: dict) -> str:
    if not token_instagram(token):
        stato["token_scade"] = None  # token di utente di sistema: non scade, niente da rinnovare
        return token
    ultimo = stato.get("token_rinnovato")
    oggi = ora_utc().date()
    if ultimo and (oggi - dt.date.fromisoformat(ultimo)).days < CONF["giorni_rinnovo_token"]:
        if not TOKEN_ENC.exists():
            salva_token(token)
        return token
    try:
        r = _rinnova_senza_versione(token)
    except ErroreIG as e:
        print(f"⚠ Rinnovo del token non riuscito, riprovo al prossimo giro: {e}")
        if not TOKEN_ENC.exists():
            salva_token(token)
        return token
    nuovo = r["access_token"]
    stato["token_rinnovato"] = oggi.isoformat()
    stato["token_scade"] = (oggi + dt.timedelta(seconds=int(r.get("expires_in", 0)))).isoformat()
    salva_token(nuovo)
    print(f"✓ Token rinnovato, scade il {stato['token_scade']}.")
    return nuovo


def _rinnova_senza_versione(token: str) -> dict:
    # l'endpoint di rinnovo non ha versione
    q = urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token})
    req = urllib.request.Request("https://graph.instagram.com/refresh_access_token?" + q, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise ErroreIG(f"rinnovo {e.code}: {e.read().decode(errors='replace')[:300]}")


def attendi_url(url: str, secondi: int = 180) -> None:
    fine = time.time() + secondi
    while True:
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        if time.time() > fine:
            raise SystemExit(f"L'immagine non è raggiungibile: {url}")
        time.sleep(10)


def attendi_contenitore(cid: str, token: str, giri: int = 30, pausa: int = 5) -> None:
    for _ in range(giri):
        r = ig("GET", cid, token, fields="status_code,status")
        st = r.get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise SystemExit(f"Instagram ha rifiutato il contenuto (stato {st}: {r.get('status')}).")
        time.sleep(pausa)
    raise SystemExit("Instagram non ha finito di elaborare il contenuto in tempo.")


def carica_video(ig_id: str, token: str, video: Path, **param) -> str:
    """Reel caricato direttamente dal file («resumable upload»): il video non deve stare
    su un indirizzo pubblico. Restituisce l'id del contenitore, ancora da pubblicare."""
    c = ig("POST", f"{ig_id}/media", token, media_type="REELS", upload_type="resumable", **param)
    v = CONF.get("versione_api", "").strip("/")
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{v}/{c['id']}"
    dati = video.read_bytes()
    req = urllib.request.Request(uri, data=dati, method="POST", headers={
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(dati)), "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            esito = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ErroreIG(f"caricamento del video {e.code}: {e.read().decode(errors='replace')[:300]}")
    if not esito.get("success"):
        raise ErroreIG(f"caricamento del video non riuscito: {str(esito)[:300]}")
    return c["id"]


# ───────────────────────── comandi ─────────────────────────

def _git(*argomenti: str) -> str:
    # con un limite di tempo: il 21/12/26 un «git pull» rimasto appeso dopo lo stop del Mac
    # ha bloccato il giro per 8 ore (e launchd non ne avvia un altro finché quello è vivo)
    ambiente = {**os.environ, "GIT_SSH_COMMAND": "ssh -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4",
                "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(["git", "-C", str(BASE), *argomenti], capture_output=True, text=True,
                           timeout=180, env=ambiente)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"git {' '.join(argomenti)}: nessuna risposta in 3 minuti, riprovo al prossimo giro.")
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(argomenti)}: {r.stderr.strip()}")
    return r.stdout.strip()


def _ora_del_giorno(quando: dt.datetime, hhmm: str) -> dt.datetime:
    h, m = (int(x) for x in str(hhmm).split(":")) if ":" in str(hhmm) else (int(hhmm), 0)
    return quando.astimezone(ROMA).replace(hour=h, minute=m, second=0, microsecond=0)


def cmd_serata(subito: bool = False) -> None:
    """Sul Mac, ogni 15 minuti: da «prepara_dalle» prepara il post del giorno (e, dal giorno
    dei reel, il reel della settimana) e lo carica su GitHub con l'ora di uscita («ora_sera»);
    il push di media/prossimo.json o di media/reel.json avvia GitHub, che aspetta quell'ora e
    pubblica. Così basta che il Mac sia acceso un momento nel pomeriggio. Con --subito il post
    esce appena pronto. Al massimo un post al giorno e un reel a settimana."""
    adesso = ora_utc().astimezone(ROMA)
    oggi, settimana = adesso.date().isoformat(), _settimana(adesso)
    if not subito and adesso < _ora_del_giorno(adesso, CONF.get("prepara_dalle", CONF.get("ora_sera", 18))):
        return
    uscita = (adesso if subito else _ora_del_giorno(adesso, CONF.get("ora_sera", 18))).isoformat(timespec="seconds")
    fare_post = subito or _segno(SEGNO_SERATA) != oggi
    fare_reel = _reel_in_programma(adesso) and _segno(SEGNO_REEL) != settimana
    if not (fare_post or fare_reel):
        return
    print(f"[{adesso:%Y-%m-%d %H:%M}] controllo serale")
    _git("pull", "--rebase", "--quiet")
    post = reel = False
    if fare_post:
        if PROSSIMO.exists():
            PROSSIMO.unlink()  # un eventuale avanzo di un giro non riuscito
        cmd_prepara()
        post = PROSSIMO.exists()
        if post:
            scrivi_json(PROSSIMO, {**leggi_json(PROSSIMO, {}), "pubblica_dalle": uscita})
        else:
            _git("checkout", "--", "media")
    if fare_reel:
        reel = cmd_prepara_reel()
        if reel:
            scrivi_json(REEL, {**leggi_json(REEL, {}), "pubblica_dalle": uscita})
    if post or reel:
        _git("add", "media")
        cosa = " e ".join(n for n, fatto in (("post", post), ("reel", reel)) if fatto)
        _git("commit", "--quiet", "-m", f"Instagram: {cosa} del {oggi}")
        _git("push", "--quiet")
        print(f"✓ Caricato su GitHub: esce su Instagram dalle {da_iso(uscita):%H:%M}.")
    stato = leggi_json(STATO, {"pubblicati": []})
    if post or any(da_iso(x["pubblicato"]).astimezone(ROMA).date().isoformat() == oggi for x in stato["pubblicati"]):
        SEGNO_SERATA.write_text(oggi)
    if fare_reel and (reel or REEL.exists() or _reel_della_settimana(stato, adesso)):
        SEGNO_REEL.write_text(settimana)


def cmd_attesa_post() -> None:
    """Per GitHub: secondi da aspettare prima di pubblicare quello che è in coda (0 = subito).
    Il flusso smette comunque di aspettare dopo 5 ore e 50: un lavoro di GitHub dura al massimo 6 ore."""
    ore = [da_iso(x["pubblica_dalle"]) for x in (leggi_json(PROSSIMO, {}), leggi_json(REEL, {}))
           if x.get("pubblica_dalle")]
    print(max(0, int((max(ore) - ora_utc()).total_seconds())) if ore else 0)


def cmd_rinnova() -> None:
    """A ogni giro: controlla il token e lo rinnova ogni tot giorni, anche se non si pubblica."""
    stato = leggi_json(STATO, {"pubblicati": []})
    token, io_ = token_valido()
    forse_rinnova(token, stato)
    scrivi_json(STATO, stato)
    scade = f", scade il {stato['token_scade']}" if stato.get("token_scade") else ", non scade"
    print(f"✓ Token valido per @{io_.get('username')}{scade}")


def doppione(el: dict, stato: dict) -> bool:
    """La nota rilancia un articolo già uscito su Instagram (di solito quella del lunedì,
    che rimanda all'articolo della domenica): su Instagram sarebbe un secondo post uguale."""
    articoli = {p["id"] for p in stato.get("pubblicati", []) if p.get("tipo") == "articolo"}
    return bool(el.get("rimanda_a")) and f"articolo-{el['rimanda_a']}" in articoli


# frasi che legano una nota al giorno in cui è uscita: ripubblicata dopo mesi suonerebbe strana
_DEL_MOMENTO = re.compile(r"\b(ieri|oggi|domani|stamattina|stasera|scors[oai]|questo mese|questa settimana|"
                          r"giorni fa|l[’']altro giorno|domenica|lunedì|martedì|mercoledì|giovedì|venerdì|sabato|"
                          r"black friday|natale|capodanno|ferragosto)\b", re.I)


def scegli_dall_archivio(stato: dict, giorno: str) -> dict | None:
    """Una nota vecchia, mai uscita su Instagram, al posto di un doppione. Prima quella scelta a
    mano in scelte.json → «archivio» → giorno; altrimenti la più apprezzata su Substack tra
    quelle con la foto, non legate al momento in cui sono uscite e non rilanci di articoli."""
    scelte = leggi_json(SCELTE, {})
    voluta = (scelte.get("archivio") or {}).get(giorno)
    usati = {p["id"] for p in stato.get("pubblicati", [])} | {r["id"] for r in stato.get("reel", [])}
    minimo = dt.timedelta(days=CONF.get("archivio", {}).get("giorni_minimi", 14))
    adatte = []
    for el in leggi_note(50, pagine=10):
        if voluta:
            if el["id"] == voluta:
                return dict(el, archivio=True)
            continue
        if (el["id"] in usati or not el["immagine"] or el.get("rimanda_a")
                or ora_utc() - da_iso(el["data"]) < minimo or _DEL_MOMENTO.search(el["testo"])):
            continue
        if scegli_modo(el)[0] != "salta":
            adatte.append(el)
    if voluta:
        print(f"La nota d'archivio scelta per il {giorno} ({voluta}) non c'è più: scelgo io.")
        return scegli_dall_archivio({**stato}, "")  # stessa regola, senza la scelta a mano
    if not adatte:
        return None
    return dict(max(adatte, key=lambda n: (punteggio(n), n["data"])), archivio=True)


def cmd_prepara(forza: bool = False) -> None:
    output_github("pronto", "false")
    stato = leggi_json(STATO, {"pubblicati": []})
    oggi = ora_utc().astimezone(ROMA).date()
    if not forza and any(da_iso(p["pubblicato"]).astimezone(ROMA).date() == oggi for p in stato["pubblicati"]):
        print("Oggi è già uscito un post: mi fermo (al massimo uno al giorno).")
        return
    fatti = {p["id"] for p in stato["pubblicati"]}
    finestra = dt.timedelta(hours=CONF["finestra_ore"])
    candidati, doppioni = [], []
    for el in leggi_articoli() + leggi_note():
        if el["id"] in fatti or ora_utc() - da_iso(el["data"]) > finestra:
            continue
        if doppione(el, stato):
            doppioni.append(el["id"])
            continue
        modo, motivo = scegli_modo(el)
        if modo != "salta":
            candidati.append((el, modo, motivo))
    if not candidati and doppioni:
        print(f"{', '.join(doppioni)} rimanda a un articolo già uscito su Instagram: "
              "al suo posto esce una nota dall'archivio.")
        vecchia = scegli_dall_archivio(stato, oggi.isoformat())
        if vecchia:
            candidati.append((vecchia, *scegli_modo(vecchia)))
    if not candidati:
        print("Niente di nuovo da pubblicare.")
        return
    articoli = [c for c in candidati if c[0]["tipo"] == "articolo"]
    el, modo, motivo = articoli[0] if articoli else max(candidati, key=lambda c: c[0]["data"])
    nome = f"{da_iso(el['data']).astimezone(ROMA):%Y-%m-%d}-{el['id']}.jpg"[:120]
    rendi(el, MEDIA / nome, modo, motivo)
    nome_storia = nome[:-4] + "-storia.jpg"
    rendi(el, MEDIA / nome_storia, modo, motivo, storia=True)
    scrivi_json(PROSSIMO, {
        "elemento": el, "modo": modo, "motivo": motivo,
        "immagine": f"media/{nome}", "storia": f"media/{nome_storia}", "didascalia": didascalia(el),
    })
    output_github("pronto", "true")
    print(f"✓ Pronto: {el['id']} ({modo}{', ' + motivo if motivo else ''}) → media/{nome}")


def _pubblica_storia(ig_id: str, token: str, immagine: str) -> str | None:
    try:
        url_storia = CONF["url_grezzo"].rstrip("/") + "/" + immagine
        attendi_url(url_storia)
        c = ig("POST", f"{ig_id}/media", token, image_url=url_storia, media_type="STORIES")
        attendi_contenitore(c["id"], token)
        sid = ig("POST", f"{ig_id}/media_publish", token, creation_id=c["id"])["id"]
        print("✓ Storia pubblicata.")
        return sid
    except (ErroreIG, SystemExit) as e:
        print(f"⚠ Storia non pubblicata (il post è uscito): {e}")
        return None


def modo_storie() -> str:
    """subito = la storia esce con il post; riserva = esce in serata solo se non ne hai fatta
    una tua dall'app (con lo sticker del link); spenta = mai."""
    return CONF.get("storie", {}).get("modo", "subito")


def storia_tua(ig_id: str, token: str, dopo: dt.datetime) -> bool | None:
    """True se dopo il post sul profilo è uscita una storia (fatta dall'app: quelle automatiche
    in modalità riserva escono dopo). None se le storie attive non si possono leggere."""
    try:
        storie = ig("GET", f"{ig_id}/stories", token, fields="id,timestamp").get("data", [])
    except ErroreIG as e:
        print(f"⚠ Non riesco a leggere le storie attive: {e}")
        return None
    orari = [da_iso(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", x["timestamp"])) for x in storie if x.get("timestamp")]
    return any(o >= dopo for o in orari)


def momento_riserva(v: dict) -> dt.datetime:
    """Quando si decide la storia di riserva: alle storie.dalle (ora di Roma) del giorno del
    post, ma almeno un'ora dopo il post e al massimo cinque ore dopo (GitHub non aspetta di più)."""
    pub = da_iso(v["pubblicato"])
    sera = pub.astimezone(ROMA).replace(hour=CONF.get("storie", {}).get("dalle", 22), minute=0, second=0, microsecond=0)
    return min(max(sera, pub + dt.timedelta(hours=1)), pub + dt.timedelta(hours=5))


def _storia_da_decidere(stato: dict) -> dict | None:
    """L'ultimo post, se è delle ultime 12 ore e per la sua storia non è ancora deciso niente."""
    if modo_storie() == "spenta" or not stato["pubblicati"]:
        return None
    v = stato["pubblicati"][-1]
    if v.get("storia_id") or v.get("storia_tua") or ora_utc() - da_iso(v["pubblicato"]) > dt.timedelta(hours=12):
        return None
    return v if (BASE / (v["immagine"][:-4] + "-storia.jpg")).exists() else None


def cmd_storia_attesa() -> None:
    """Per GitHub: quanti secondi aspettare prima di decidere la storia di riserva («no» se non serve)."""
    v = _storia_da_decidere(leggi_json(STATO, {"pubblicati": []}))
    if not v or modo_storie() != "riserva":
        print("no")
        return
    print(max(0, int((momento_riserva(v) - ora_utc()).total_seconds())))


def cmd_storia() -> None:
    """La storia dell'ultimo post, se manca (immagine «-storia.jpg» già in media/). In modalità
    «riserva» si decide in serata (vedi momento_riserva): se dopo il post hai pubblicato una
    storia tua non esce niente, altrimenti esce quella automatica."""
    stato = leggi_json(STATO, {"pubblicati": []})
    v = _storia_da_decidere(stato)
    if not v:
        return
    riserva = modo_storie() == "riserva"
    if riserva and ora_utc() < momento_riserva(v) - dt.timedelta(minutes=2):
        print(f"Storia di riserva: si decide alle {momento_riserva(v).astimezone(ROMA):%H:%M}, "
              "se non avrai pubblicato la tua.")
        return
    token, io_ = token_valido()
    if riserva:
        if storia_tua(io_["user_id"], token, da_iso(v["pubblicato"])):
            v["storia_tua"] = True
            scrivi_json(STATO, stato)
            print("✓ Dopo il post hai pubblicato una storia tua: niente storia automatica.")
            return
        print("Nessuna storia tua dopo il post: esce quella automatica.")
    v["storia_id"] = _pubblica_storia(io_["user_id"], token, v["immagine"][:-4] + "-storia.jpg")
    scrivi_json(STATO, stato)


def cmd_pubblica() -> None:
    if not PROSSIMO.exists():
        print("Niente da pubblicare.")
        return
    p = leggi_json(PROSSIMO, {})
    stato = leggi_json(STATO, {"pubblicati": []})
    if p["elemento"]["id"] in {x["id"] for x in stato["pubblicati"]}:
        print(f"{p['elemento']['id']} è già uscito: non lo ripubblico.")
        PROSSIMO.unlink()
        return
    token, io_ = token_valido()
    token = forse_rinnova(token, stato)
    ig_id = io_["user_id"]
    print(f"Account: @{io_.get('username')}")
    url_img = CONF["url_grezzo"].rstrip("/") + "/" + p["immagine"]
    attendi_url(url_img)
    contenitore = ig("POST", f"{ig_id}/media", token, image_url=url_img, caption=p["didascalia"])
    attendi_contenitore(contenitore["id"], token)
    uscito = ig("POST", f"{ig_id}/media_publish", token, creation_id=contenitore["id"])
    try:
        info = ig("GET", uscito["id"], token, fields="permalink")
    except ErroreIG:
        info = {}
    storia_id = _pubblica_storia(ig_id, token, p["storia"]) if p.get("storia") and modo_storie() == "subito" else None
    el = p["elemento"]
    stato["pubblicati"].append({
        "id": el["id"], "tipo": el["tipo"], "modo": p["modo"],
        "aggancio": el["aggancio"], "link": el["link"], "immagine": p["immagine"],
        "pubblicato": ora_utc().isoformat(timespec="seconds"),
        "media_id": uscito["id"], "permalink": info.get("permalink"), "storia_id": storia_id,
    })
    scrivi_json(STATO, stato)
    PROSSIMO.unlink()
    cmd_pagina()
    print(f"✓ Pubblicato: {info.get('permalink') or uscito['id']}")


def _segno(p: Path) -> str:
    return p.read_text().strip() if p.exists() else ""


def _settimana(quando: dt.datetime) -> str:
    anno, sett, _ = quando.isocalendar()
    return f"{anno}-W{sett:02d}"


def _reel_della_settimana(stato: dict, adesso: dt.datetime) -> bool:
    return any(_settimana(da_iso(x["pubblicato"]).astimezone(ROMA)) == _settimana(adesso)
               for x in stato.get("reel", []))


def _reel_in_programma(adesso: dt.datetime) -> bool:
    r = CONF.get("reel", {})
    return bool(r.get("attivo")) and adesso.weekday() >= r.get("giorno", 5)


def punteggio(el: dict) -> int:
    """Quanto è piaciuta la nota su Substack: un restack o un commento valgono due like."""
    return el.get("reazioni", 0) + 2 * (el.get("restack", 0) + el.get("commenti", 0))


def scegli_reel(stato: dict, solo: str | None = None):
    """La nota degli ultimi giorni che è piaciuta di più (a parità, quella con la foto)."""
    fatti = {x["id"] for x in stato.get("reel", [])}
    limite = dt.timedelta(days=CONF["reel"].get("giorni_scelta", 7))
    candidati = []
    for el in leggi_note(30):
        if solo:
            if el["id"] != solo:
                continue
        elif el["id"] in fatti or ora_utc() - da_iso(el["data"]) > limite or doppione(el, stato):
            continue
        modo, motivo = scegli_modo(el)
        if modo != "salta":
            candidati.append((el, modo, motivo))
    if not candidati:
        return None
    return max(candidati, key=lambda c: (punteggio(c[0]), c[1] == "foto", c[0]["data"]))


def cmd_prepara_reel(forza: bool = False) -> bool:
    """Sul Mac: mette in coda (media/reel.json) il reel della settimana. True se l'ha fatto ora."""
    stato = leggi_json(STATO, {"pubblicati": []})
    if REEL.exists():
        print("C'è già un reel in coda: lo pubblica GitHub.")
        return False
    if not forza and _reel_della_settimana(stato, ora_utc().astimezone(ROMA)):
        print("Il reel di questa settimana è già uscito.")
        return False
    scelta = scegli_reel(stato)
    if not scelta:
        print("Nessuna nota adatta per il reel.")
        return False
    el, modo, motivo = scelta
    foto = sfondo = None
    url = foto_velata(el, modo, motivo) if CONF["reel"].get("velata") else None
    if url:
        sfondo = f"media/reel-{el['id']}-sfondo.jpg"
        salva_sfondo_reel(url, BASE / sfondo)
    elif modo == "foto":
        foto = f"media/reel-{el['id']}.jpg"
        salva_foto_reel(el, BASE / foto)
    scrivi_json(REEL, {
        "elemento": el, "modo": modo, "motivo": motivo, "foto": foto, "sfondo": sfondo,
        "didascalia": didascalia(el, CONF["reel"]["invito"]),
        "preparato": ora_utc().isoformat(timespec="seconds"),
    })
    print(f"✓ Reel in coda: {el['id']} ({modo}{', ' + motivo if motivo else ''}, punteggio {punteggio(el)})")
    return True


def cmd_reel_prepara(forza: bool = False) -> None:
    """Sul Mac, a mano: mette in coda il reel della settimana e lo carica su GitHub."""
    _git("pull", "--rebase", "--quiet")
    if cmd_prepara_reel(forza):
        _git("add", "media")
        _git("commit", "--quiet", "-m", f"Instagram: reel del {ora_utc().astimezone(ROMA):%Y-%m-%d}")
        _git("push", "--quiet")
        SEGNO_REEL.write_text(_settimana(ora_utc().astimezone(ROMA)))
        print("✓ Caricato su GitHub: la pubblicazione del reel parte da lì.")


def cmd_reel(prova: bool = False) -> None:
    """Su GitHub: crea il video del reel in coda e lo pubblica (con --prova lo carica soltanto)."""
    if not REEL.exists():
        print("Nessun reel in coda.")
        return
    if not CONF["reel"].get("attivo") and not prova:
        print("Reel spenti (config.json → reel → attivo): non pubblico.")
        return
    r = leggi_json(REEL, {})
    el = r["elemento"]
    with tempfile.TemporaryDirectory() as cartella:
        video = Path(cartella) / "reel.mp4"
        durata, copertina = rendi_reel(el, r["modo"], BASE / r["foto"] if r.get("foto") else None, video,
                                       BASE / r["sfondo"] if r.get("sfondo") else None)
        print(f"Video pronto: {durata:.1f} s, {video.stat().st_size / 1e6:.1f} MB")
        param = {"caption": r["didascalia"], "thumb_offset": copertina}
        if CONF["reel"].get("di_prova"):
            param["trial_params"] = json.dumps({"graduation_strategy": CONF["reel"].get("graduazione", "MANUAL")})
        stato = leggi_json(STATO, {"pubblicati": []})
        try:
            token, io_ = token_valido()
            ig_id = io_["user_id"]
            cid = carica_video(ig_id, token, video, **param)
            attendi_contenitore(cid, token, giri=40, pausa=10)
            if prova:
                print("✓ Prova riuscita: Instagram ha ricevuto ed elaborato il reel. Non l'ho pubblicato.")
                return
            uscito = ig("POST", f"{ig_id}/media_publish", token, creation_id=cid)
        except (ErroreIG, SystemExit) as e:
            if prova:
                raise SystemExit(f"Prova non riuscita: {e}")
            r["tentativi"] = r.get("tentativi", 0) + 1
            if r["tentativi"] >= 3:  # tre giri falliti: si lascia perdere, la settimana dopo se ne fa un altro
                REEL.unlink()
                for chiave in ("foto", "sfondo"):
                    if r.get(chiave):
                        (BASE / r[chiave]).unlink(missing_ok=True)
            else:
                scrivi_json(REEL, r)
            raise SystemExit(f"Reel non pubblicato (tentativo {r['tentativi']} di 3): {e}")
    try:
        info = ig("GET", uscito["id"], token, fields="permalink")
    except ErroreIG:
        info = {}
    stato.setdefault("reel", []).append({
        "id": el["id"], "aggancio": el["aggancio"], "link": el["link"], "modo": r["modo"],
        "punteggio": punteggio(el), "di_prova": bool(CONF["reel"].get("di_prova")),
        "pubblicato": ora_utc().isoformat(timespec="seconds"),
        "media_id": uscito["id"], "permalink": info.get("permalink"),
    })
    scrivi_json(STATO, stato)
    REEL.unlink()
    for chiave in ("foto", "sfondo"):
        if r.get(chiave):
            (BASE / r[chiave]).unlink(missing_ok=True)
    print(f"✓ Reel pubblicato: {info.get('permalink') or uscito['id']}")


def cmd_accessi() -> None:
    """Diagnostica: cosa permette il token oltre alla pubblicazione. Stampa solo esiti e conteggi."""
    token, io_ = token_valido()
    ig_id = io_["user_id"]
    prove = {
        "profili altrui (business_discovery)": lambda: ig(
            "GET", ig_id, token,
            fields="business_discovery.username(natgeo){followers_count,media.limit(3){timestamp,like_count,comments_count,permalink}}"
        )["business_discovery"]["media"]["data"],
        "commenti sotto i propri post": lambda: ig(
            "GET", f"{ig_id}/media", token, fields="id,comments_count,comments{id,timestamp}", limit=5)["data"],
        "storie attive del profilo": lambda: ig("GET", f"{ig_id}/stories", token, fields="id,timestamp")["data"],
    }
    for nome, prova in prove.items():
        try:
            dati = prova()
            orari = ", ".join(sorted(str(d.get("timestamp", ""))[:16] for d in dati if isinstance(d, dict)))
            print(f"✓ {nome}: {len(dati)} elementi letti" + (f" ({orari})" if orari and "storie" in nome else ""))
        except (ErroreIG, KeyError) as e:
            print(f"✗ {nome}: {e}")


def cmd_reel_anteprima(solo: str | None = None) -> None:
    """Sul Mac: il video del reel che uscirebbe adesso (o di una nota precisa) in anteprime/."""
    scelta = scegli_reel(leggi_json(STATO, {"pubblicati": []}), solo)
    if not scelta:
        sys.exit("Nessuna nota adatta.")
    el, modo, motivo = scelta
    cartella = BASE / "anteprime"
    foto = sfondo = None
    url = foto_velata(el, modo, motivo) if CONF["reel"].get("velata") else None
    if url:
        sfondo = cartella / f"reel-{el['id']}-sfondo.jpg"
        salva_sfondo_reel(url, sfondo)
    elif modo == "foto":
        foto = cartella / f"reel-{el['id']}.jpg"
        salva_foto_reel(el, foto)
    uscita = cartella / f"reel-{el['id']}.mp4"
    durata, copertina = rendi_reel(el, modo, foto, uscita, sfondo)
    print(f"✓ {uscita} ({durata:.1f} s, {modo}{', ' + motivo if motivo else ''}, punteggio {punteggio(el)}, "
          f"copertina a {copertina} ms)")
    print("\n" + didascalia(el, CONF["reel"]["invito"]))


def _pagina_html(voci: list[dict], immagini_inline: bool = False) -> str:
    blu, giallo, carta = CONF["colori"]["blu"], CONF["colori"]["giallo"], CONF["colori"]["carta"]
    iscriviti = con_utm(CONF["pubblicazione"].rstrip("/") + "/subscribe", CONF["utm_bio"])
    home = con_utm(CONF["pubblicazione"].rstrip("/"), CONF["utm_bio"])
    righe = []
    for v in voci:
        src = v["immagine"]
        if immagini_inline:
            src = "data:image/jpeg;base64," + base64.b64encode((BASE / src).read_bytes()).decode()
        etichetta = "Leggi l’articolo" if v["tipo"] == "articolo" else "Leggi la nota"
        righe.append(
            f'<a class="voce" href="{html.escape(v["link"])}">'
            f'<img src="{src}" alt="" loading="lazy">'
            f'<span class="testo"><span class="agg">{html.escape(v["aggancio"])}</span>'
            f'<span class="vai">{etichetta} →</span></span></a>')
    elenco = "\n".join(righe) or '<p class="vuoto">I primi post arrivano a giorni.</p>'
    return f"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Picwalk · link</title>
<meta name="description" content="Le ultime note e articoli di Picwalk, la newsletter di fotografia.">
<link rel="icon" href="asset/logo.png">
<style>
:root {{ --blu:{blu}; --giallo:{giallo}; --carta:{carta}; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--carta); color:var(--blu);
  font:16px/1.45 Georgia, 'Times New Roman', serif; }}
main {{ max-width:560px; margin:0 auto; padding:28px 16px 48px; }}
header {{ text-align:center; }}
header img {{ width:76px; height:76px; }}
h1 {{ font-size:26px; margin:10px 0 4px; letter-spacing:.02em; }}
header p {{ margin:0 0 22px; }}
.bottone {{ display:block; text-align:center; background:var(--blu); color:var(--carta);
  text-decoration:none; padding:16px; border-radius:12px; font:700 17px/1.2 system-ui, sans-serif; }}
.bottone small {{ display:block; font-weight:400; opacity:.85; margin-top:4px; font-size:13px; }}
.secondario {{ display:block; text-align:center; margin:12px 0 30px; color:var(--blu); font:15px system-ui, sans-serif; }}
h2 {{ font:700 13px system-ui, sans-serif; letter-spacing:.14em; text-transform:uppercase;
  border-top:3px solid var(--giallo); padding-top:14px; margin:0 0 14px; }}
.voce {{ display:flex; gap:14px; align-items:center; text-decoration:none; color:inherit;
  padding:10px 0; border-bottom:1px solid rgba(20,61,89,.15); }}
.voce img {{ width:96px; height:120px; object-fit:cover; flex:none; border-radius:4px; }}
.testo {{ min-width:0; flex:1; }}
.agg {{ display:block; font-size:16px; overflow-wrap:break-word; }}
.vai {{ display:block; margin-top:6px; font:700 13px system-ui, sans-serif; color:var(--blu); opacity:.8; }}
.vuoto {{ font-style:italic; }}
</style></head>
<body><main>
<header><img src="{'data:image/png;base64,' + base64.b64encode((BASE / 'asset' / 'logo.png').read_bytes()).decode() if immagini_inline else 'asset/logo.png'}" alt="Picwalk">
<h1>Picwalk</h1><p>Fotografia, una nota al giorno. La domenica, un articolo.</p></header>
<a class="bottone" href="{html.escape(iscriviti)}">Iscriviti alla newsletter<small>gratis, su Substack</small></a>
<a class="secondario" href="{html.escape(home)}">Tutti gli articoli</a>
<h2>Visti su Instagram</h2>
{elenco}
</main></body></html>
"""


def _storia_html(v: dict | None) -> str:
    """Pagina per Giuseppe, da salvare sulla schermata Home: il link dell'ultimo post,
    da copiare nello sticker «Link» di una storia fatta a mano."""
    blu, giallo, carta = CONF["colori"]["blu"], CONF["colori"]["giallo"], CONF["colori"]["carta"]
    if v:
        link = v["link"].replace(CONF["utm"], CONF["utm_storia"])
        quando = da_iso(v["pubblicato"]).astimezone(ROMA)
        tipo = "l’articolo" if v["tipo"] == "articolo" else "la nota"
        post = (f'<a class="secondo" href="{html.escape(v["permalink"])}">Apri il post su Instagram</a>'
                if v.get("permalink") else "")
        corpo = f"""<p class="data">Uscito il {quando:%d/%m alle %H:%M}</p>
<p class="agg">{html.escape(v["aggancio"])}</p>
<button id="copia">Copia il link del{'l’articolo' if v["tipo"] == "articolo" else 'la nota'}</button>
<input id="link" value="{html.escape(link)}" readonly>
{post}
<ol><li>Copia il link qui sopra.</li>
<li>Su Instagram apri il post, tocca l’aeroplanino e «Aggiungi alla storia».</li>
<li>Aggiungi lo sticker «Link», incolla e pubblica.</li></ol>
<img src="{html.escape(v["immagine"])}" alt="">
<p class="nota">Link per {tipo} con <code>utm_medium=storia</code>, così nelle statistiche di Substack si distingue dal resto.</p>"""
    else:
        corpo = '<p class="agg">Ancora nessun post.</p>'
    return f"""<!doctype html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Link storia</title>
<link rel="apple-touch-icon" href="asset/logo.png">
<link rel="icon" href="asset/logo.png">
<style>
body {{ margin:0; background:{carta}; color:{blu}; font:16px/1.45 system-ui, sans-serif; }}
main {{ max-width:480px; margin:0 auto; padding:24px 18px 40px; }}
h1 {{ font:700 22px Georgia, serif; margin:0 0 4px; }}
.data {{ margin:0 0 14px; opacity:.75; font-size:14px; }}
img {{ width:55%; border-radius:6px; display:block; margin:18px auto 8px; }}
.agg {{ font:18px/1.4 Georgia, serif; margin:14px 0; }}
button {{ width:100%; padding:18px; border:0; border-radius:12px; background:{blu}; color:{carta};
  font:700 18px system-ui, sans-serif; }}
button.fatto {{ background:{giallo}; color:{blu}; }}
input {{ width:100%; box-sizing:border-box; margin:10px 0; padding:10px; font-size:14px;
  border:1px solid rgba(20,61,89,.3); border-radius:8px; background:#fff; color:{blu}; }}
.secondo {{ display:block; text-align:center; margin:6px 0 18px; color:{blu}; font-weight:700; }}
ol {{ padding-left:20px; }} li {{ margin:6px 0; }}
.nota {{ font-size:13px; opacity:.75; }}
</style></head>
<body><main>
<h1>Link per la storia</h1>
{corpo}
</main>
<script>
const b = document.getElementById("copia"), i = document.getElementById("link");
if (b) b.addEventListener("click", async () => {{
  try {{ await navigator.clipboard.writeText(i.value); }}
  catch (e) {{ i.select(); document.execCommand("copy"); }}
  b.textContent = "Copiato ✓"; b.classList.add("fatto");
}});
</script>
</body></html>
"""


def cmd_pagina() -> None:
    stato = leggi_json(STATO, {"pubblicati": []})
    voci = list(reversed(stato["pubblicati"]))[:15]
    PAGINA.write_text(_pagina_html(voci), encoding="utf-8")
    (BASE / "storia.html").write_text(_storia_html(voci[0] if voci else None), encoding="utf-8")
    print(f"✓ Pagina dei link aggiornata ({len(voci)} voci) e pagina della storia.")


def cmd_anteprima(n: int = 7) -> None:
    cartella = BASE / "anteprime"
    cartella.mkdir(exist_ok=True)
    elementi = leggi_articoli()[:1] + leggi_note()[:n]
    schede, voci = [], []
    for el in elementi:
        modo, motivo = scegli_modo(el)
        if modo == "salta":
            continue
        f = cartella / f"{el['id']}.jpg"
        rendi(el, f, modo, motivo)
        piccola = Image.open(f)
        piccola.thumbnail((540, 675))
        buf = io.BytesIO()
        piccola.save(buf, "JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode()
        quando = da_iso(el["data"]).astimezone(ROMA).strftime("%d/%m")
        etichetta = f"{'Articolo' if el['tipo'] == 'articolo' else 'Nota'} del {quando} · {modo}" + (f" ({motivo})" if motivo else "")
        schede.append(
            f'<figure><img src="data:image/jpeg;base64,{b64}" alt="">'
            f'<figcaption><b>{html.escape(etichetta)}</b><pre>{html.escape(didascalia(el))}</pre></figcaption></figure>')
        voci.append({**el, "immagine": f"anteprime/{f.name}"})
        print(f"  {el['id']}: {modo} {motivo}")
    pagina = f"""<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Anteprime Instagram</title>
<style>
body {{ margin:0; background:#ECE7DD; color:#143D59; font:15px/1.4 system-ui, sans-serif; }}
main {{ max-width:1180px; margin:0 auto; padding:24px 16px; }}
h1 {{ font:700 22px Georgia, serif; }}
.griglia {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(300px, 1fr)); gap:22px; }}
figure {{ margin:0; background:#fff; border-radius:10px; overflow:hidden; box-shadow:0 1px 3px rgba(0,0,0,.12); }}
figure img {{ width:100%; display:block; }}
figcaption {{ padding:12px 14px; }}
pre {{ white-space:pre-wrap; font:13px/1.45 system-ui, sans-serif; margin:8px 0 0; max-height:260px; overflow:auto; }}
</style></head><body><main>
<h1>Anteprime: come uscirebbero su Instagram</h1>
<p>Ultimo articolo e ultime note, nel formato 4:5 del feed. Sotto ogni immagine, la didascalia.</p>
<div class="griglia">{''.join(schede)}</div></main></body></html>"""
    (cartella / "anteprime.html").write_text(pagina, encoding="utf-8")
    (cartella / "pagina-link.html").write_text(_pagina_html(voci, immagini_inline=True), encoding="utf-8")
    print(f"✓ {len(schede)} anteprime in {cartella / 'anteprime.html'}")


if __name__ == "__main__":
    args = sys.argv[1:]
    comando = args[0] if args else ""
    if comando == "anteprima":
        cmd_anteprima(int(args[1]) if len(args) > 1 else 7)
    elif comando == "prepara":
        cmd_prepara(forza="--forza" in args)
    elif comando == "pubblica":
        cmd_pubblica()
    elif comando == "pagina":
        cmd_pagina()
    elif comando == "rinnova":
        cmd_rinnova()
    elif comando == "storia":
        cmd_storia()
    elif comando == "storia-attesa":
        cmd_storia_attesa()
    elif comando == "attesa-post":
        cmd_attesa_post()
    elif comando == "serata":
        cmd_serata(subito="--subito" in args)
    elif comando == "reel":
        cmd_reel(prova="--prova" in args)
    elif comando == "reel-prepara":
        cmd_reel_prepara(forza="--forza" in args)
    elif comando == "accessi":
        cmd_accessi()
    elif comando == "reel-anteprima":
        cmd_reel_anteprima(args[1] if len(args) > 1 else None)
    else:
        print(__doc__)
        sys.exit(1)
