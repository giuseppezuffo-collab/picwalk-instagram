# Picwalk → Instagram

Ogni sera alle 18:30 (19:30 con l'ora legale) GitHub Actions:

1. legge le note pubblicate su Substack (API pubblica) e gli articoli (feed RSS);
2. sceglie **un** post: l'articolo della domenica se è appena uscito, altrimenti la nota più recente delle ultime 36 ore;
3. prepara l'immagine 4:5 (aggancio + foto, oppure card tipografica se il testo nomina un autore di `autori_protetti.txt` o se manca la foto) e la didascalia (testo della nota + invito + 5 hashtag);
4. la pubblica su @picwalk.play con l'API ufficiale di Instagram;
5. aggiorna la pagina dei link (`index.html`, servita da GitHub Pages) che va nella bio.

Mai più di un post al giorno.

## Impostazione (una volta sola)

### 1. Instagram: account professionale
App Instagram → profilo → ☰ → *Tipo di account e strumenti* → *Passa a un account professionale* → **Creator** (categoria: Fotografo o Blogger). Se è già professionale, salta.

### 2. App Meta e token
Fatto il 5/12/2026: app **«Picwalk Pubblicazioni»** (Meta non accetta «IG» nei nomi), collegata al portfolio business picwalk.play. Per rifarlo:

1. <https://developers.facebook.com/apps> → *Create App* → caso d'uso **«Manage messaging & content on Instagram»**.
2. *Use cases* → *Customize* → *Permissions and features*: aggiungi `instagram_business_basic` e `instagram_business_content_publish`.
3. *API setup with Unified login* (le app nuove non hanno più l'accesso con Instagram): collega il portfolio business, poi *Create new configuration* dal modello proposto.
4. *App roles* → *Roles* → *Add People* → **Instagram Tester** → picwalk.play; l'invito si accetta su <https://www.instagram.com/accounts/manage_access/>.
5. Torna a *API setup with Unified login* → *Generate access tokens* → *Generate token* accanto a picwalk.play, autorizza solo l'account Instagram e copia il token: serve al punto 4.

È un token «di utente di sistema»: non scade, quindi non va rinnovato. Lo script riconosce da solo anche i vecchi token dell'accesso con Instagram (iniziano con `IG`) e in quel caso li rinnova ogni 7 giorni.

### 3. GitHub: repository
Su <https://github.com/new>: nome **picwalk-instagram**, **pubblico** (Instagram scarica le immagini da un indirizzo pubblico), senza README. Poi si carica questa cartella.

### 4. GitHub: segreti
Nel repo: *Settings → Secrets and variables → Actions → New repository secret*:

- **IG_TOKEN**: il token del punto 2.
- **CHIAVE**: una frase lunga e casuale. Per generarla e copiarla negli appunti, nel Terminale:

```bash
openssl rand -base64 32 | pbcopy
```

Il token rinnovato viene salvato cifrato con CHIAVE in `segreti/token.enc`: senza CHIAVE è illeggibile.

### 5. GitHub Pages
*Settings → Pages → Build and deployment*: *Deploy from a branch*, ramo **main**, cartella **/ (root)**.
Dopo un paio di minuti la pagina è su <https://giuseppezuffo-collab.github.io/picwalk-instagram/>.

### 6. Bio di Instagram
Metti come link quello del punto 5.

### 7. Prima prova
Nel repo: *Actions → Instagram → Run workflow*. Se oggi è già uscito un post, spunta «Pubblica anche se…».

## Uso quotidiano
Niente. Quando serve:

- **Forzare foto o card su una nota**, o saltarla: in `scelte.json`, per esempio `"nota-404226574": "card"`.
- **Un autore da proteggere**: aggiungilo a `autori_protetti.txt`.
- **Cambiare l'invito, gli hashtag o i colori**: `config.json`.
- **Vedere come uscirebbero le prossime**: `python3 picwalk_ig.py anteprima`, poi apri `anteprime/anteprime.html`.

## Misura
I link della pagina portano `utm_source=instagram` (`utm_medium=bio` per il bottone d'iscrizione): nelle statistiche di Substack si vede quanti arrivano e quanti si iscrivono da Instagram.
