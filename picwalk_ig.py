#!/usr/bin/env python3
"""
Picwalk → Instagram.

Trasforma le note e gli articoli pubblicati su Substack in post Instagram
(immagine 4:5 + didascalia) e li pubblica con l'API ufficiale di Instagram
(«Instagram API»). Substack non risponde ai server di GitHub, quindi il lavoro è diviso:
il Mac legge Substack e prepara il post («serata», ogni 15 minuti con launchd),
GitHub Actions lo pubblica appena riceve media/prossimo.json.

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
                                       e lo carica su GitHub, che lo pubblica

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
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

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

def leggi_note(limite: int = 20) -> list[dict]:
    """Note pubblicate da Picwalk (non risposte, non restack), dalla più recente."""
    uid = CONF["substack_user_id"]
    url = f"https://substack.com/api/v1/reader/feed/profile/{uid}?types%5B%5D=note&limit={limite}"
    dati = json.loads(scarica(url))
    note = []
    for it in dati.get("items", []):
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
        note.append({
            "id": f"nota-{c['id']}",
            "tipo": "nota",
            "data": c["date"],
            "testo": testo,
            "aggancio": aggancio(testo),
            "immagine": immagine,
            "link": con_utm(f"https://substack.com/@{CONF['substack_handle']}/note/c-{c['id']}"),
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
        articoli.append({
            "id": f"articolo-{slug}",
            "tipo": "articolo",
            "data": email.utils.parsedate_to_datetime(it.findtext("pubDate")).isoformat(),
            "titolo": titolo,
            "sottotitolo": sottotitolo,
            "testo": estratto,
            "aggancio": titolo,
            "immagine": enc.get("url") if enc is not None else None,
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


def didascalia(el: dict) -> str:
    tag = " ".join(CONF["hashtag"][categoria(el)][:5])
    if el["tipo"] == "articolo":
        corpo = "\n\n".join(x for x in (el["titolo"], el["sottotitolo"], el["testo"]) if x)
        invito = CONF["invito_articolo"]
    else:
        corpo = el["testo"]
        invito = CONF["invito_nota"]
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


def rendi(el: dict, percorso: Path, modo: str, motivo: str, storia: bool = False) -> None:
    """Post 4:5 (1080×1350) oppure storia 9:16 (1080×1920). Nella storia restano liberi
    in alto e in basso i bordi che Instagram copre con il nome e con la barra delle risposte."""
    blu, giallo, carta = colore("blu"), colore("giallo"), colore("carta")
    articolo = el["tipo"] == "articolo"
    titolo = per_grafica(el["aggancio"])
    occ = CONF["occhiello_articolo"] if articolo else CONF["occhiello_nota"]
    larg = W - 2 * M
    alt, alto, basso = (1920, 250, 300) if storia else (H, M, M)
    destra = CONF["piede_storia"] if storia else CONF["piede_foto"]

    if modo == "foto":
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
        d = ImageDraw.Draw(tela)
        occhiello(d, occ, giallo, giallo, alto)
        if articolo:
            riga = CONF["riga_card_articolo"]
        elif motivo == "senza foto":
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


def attendi_contenitore(cid: str, token: str) -> None:
    for _ in range(30):
        st = ig("GET", cid, token, fields="status_code").get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise SystemExit(f"Instagram ha rifiutato l'immagine (stato {st}).")
        time.sleep(5)
    raise SystemExit("Instagram non ha finito di elaborare l'immagine in tempo.")


# ───────────────────────── comandi ─────────────────────────

def _git(*argomenti: str) -> str:
    r = subprocess.run(["git", "-C", str(BASE), *argomenti], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(argomenti)}: {r.stderr.strip()}")
    return r.stdout.strip()


def cmd_serata(subito: bool = False) -> None:
    """Sul Mac, ogni 15 minuti: dall'ora di «ora_sera» prepara il post del giorno e lo carica
    su GitHub; il push di media/prossimo.json avvia la pubblicazione. Al massimo uno al giorno."""
    adesso = ora_utc().astimezone(ROMA)
    oggi = adesso.date().isoformat()
    if not subito:
        if adesso.hour < CONF.get("ora_sera", 18):
            return
        if SEGNO_SERATA.exists() and SEGNO_SERATA.read_text().strip() == oggi:
            return
    print(f"[{adesso:%Y-%m-%d %H:%M}] controllo serale")
    _git("pull", "--rebase", "--quiet")
    if PROSSIMO.exists():
        PROSSIMO.unlink()  # un eventuale avanzo di un giro non riuscito
    cmd_prepara()
    if PROSSIMO.exists():
        _git("add", "media")
        _git("commit", "--quiet", "-m", f"Post Instagram del {oggi}")
        _git("push", "--quiet")
        SEGNO_SERATA.write_text(oggi)
        print("✓ Caricato su GitHub: la pubblicazione su Instagram parte da lì.")
        return
    _git("checkout", "--", "media")
    stato = leggi_json(STATO, {"pubblicati": []})
    if any(da_iso(x["pubblicato"]).astimezone(ROMA).date().isoformat() == oggi for x in stato["pubblicati"]):
        SEGNO_SERATA.write_text(oggi)


def cmd_rinnova() -> None:
    """A ogni giro: controlla il token e lo rinnova ogni tot giorni, anche se non si pubblica."""
    stato = leggi_json(STATO, {"pubblicati": []})
    token, io_ = token_valido()
    forse_rinnova(token, stato)
    scrivi_json(STATO, stato)
    scade = f", scade il {stato['token_scade']}" if stato.get("token_scade") else ", non scade"
    print(f"✓ Token valido per @{io_.get('username')}{scade}")


def cmd_prepara(forza: bool = False) -> None:
    output_github("pronto", "false")
    stato = leggi_json(STATO, {"pubblicati": []})
    oggi = ora_utc().astimezone(ROMA).date()
    if not forza and any(da_iso(p["pubblicato"]).astimezone(ROMA).date() == oggi for p in stato["pubblicati"]):
        print("Oggi è già uscito un post: mi fermo (al massimo uno al giorno).")
        return
    fatti = {p["id"] for p in stato["pubblicati"]}
    finestra = dt.timedelta(hours=CONF["finestra_ore"])
    candidati = []
    for el in leggi_articoli() + leggi_note():
        if el["id"] in fatti or ora_utc() - da_iso(el["data"]) > finestra:
            continue
        modo, motivo = scegli_modo(el)
        if modo != "salta":
            candidati.append((el, modo, motivo))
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


def cmd_storia() -> None:
    """Recupero: pubblica la storia del post di oggi se manca (immagine «-storia.jpg» già in media/)."""
    stato = leggi_json(STATO, {"pubblicati": []})
    if not stato["pubblicati"]:
        return
    v = stato["pubblicati"][-1]
    immagine = v["immagine"][:-4] + "-storia.jpg"
    oggi = ora_utc().astimezone(ROMA).date()
    if v.get("storia_id") or da_iso(v["pubblicato"]).astimezone(ROMA).date() != oggi or not (BASE / immagine).exists():
        return
    token, io_ = token_valido()
    v["storia_id"] = _pubblica_storia(io_["user_id"], token, immagine)
    scrivi_json(STATO, stato)


def cmd_pubblica() -> None:
    if not PROSSIMO.exists():
        print("Niente da pubblicare.")
        return
    p = leggi_json(PROSSIMO, {})
    stato = leggi_json(STATO, {"pubblicati": []})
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
    storia_id = _pubblica_storia(ig_id, token, p["storia"]) if p.get("storia") else None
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
    elif comando == "serata":
        cmd_serata(subito="--subito" in args)
    else:
        print(__doc__)
        sys.exit(1)
