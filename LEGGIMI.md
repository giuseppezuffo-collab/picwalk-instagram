# Picwalk → Instagram

Ogni giorno, la sera:

1. **sul Mac**, ogni 15 minuti dalle 18 in poi, `picwalk_ig.py serata` legge le note pubblicate su Substack (API pubblica) e gli articoli (feed RSS), sceglie **un** post (l'articolo della domenica se è appena uscito, altrimenti la nota più recente delle ultime 36 ore), prepara l'immagine 4:5 (aggancio + foto, oppure card tipografica se il testo nomina un autore di `autori_protetti.txt` o se manca la foto) e la didascalia (testo della nota + invito + 5 hashtag), e li carica su GitHub;
2. **su GitHub Actions**, l'arrivo di `media/prossimo.json` avvia la pubblicazione su @picwalk.play con l'API ufficiale di Instagram e aggiorna la pagina dei link (`index.html`, servita da GitHub Pages) che va nella bio.

Insieme al post esce una **storia** 9:16 con lo stesso aggancio. L'API non permette lo sticker con il link: per aggiungerlo a mano c'è la pagina <https://giuseppezuffo-collab.github.io/picwalk-instagram/storia.html> (da salvare sulla schermata Home del telefono), con il link dell'ultimo post e il bottone «Copia».

Il lavoro è diviso perché Substack risponde «403» ai server di GitHub, mentre dal Mac legge normalmente. Basta che il Mac sia acceso qualche minuto dopo le 18: se è in stop, il controllo parte al risveglio; se una sera resta spento, la sera dopo esce la nota più recente. Mai più di un post al giorno.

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

### 7. Controllo serale sul Mac
Nel Terminale, dalla cartella del progetto (la chiave SSH per il push è `~/.ssh/picwalk_instagram_github`, alias `github-picwalk-instagram` in `~/.ssh/config`):

```bash
sh mac/installa.sh
```

Registro: `~/Library/Logs/picwalk-instagram.log`. Per pubblicare subito, senza aspettare le 18: `python3 picwalk_ig.py serata --subito`.

## Uso quotidiano
Niente. Quando serve:

- **Forzare foto o card su una nota**, o saltarla: in `scelte.json`, per esempio `"nota-404226574": "card"`.
- **Un autore da proteggere**: aggiungilo a `autori_protetti.txt`.
- **Cambiare l'invito, gli hashtag o i colori**: `config.json`.
- **Vedere come uscirebbero le prossime**: `python3 picwalk_ig.py anteprima`, poi apri `anteprime/anteprime.html`.

## Misura
I link della pagina portano `utm_source=instagram` (`utm_medium=bio` per il bottone d'iscrizione): nelle statistiche di Substack si vede quanti arrivano e quanti si iscrivono da Instagram.
