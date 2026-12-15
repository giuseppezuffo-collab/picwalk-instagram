# Picwalk → Instagram

Ogni giorno, la sera:

1. **sul Mac**, ogni 15 minuti dalle 12:15 in poi (`prepara_dalle` in `config.json`: basta che il Mac sia acceso un momento nel pomeriggio), `picwalk_ig.py serata` legge le note pubblicate su Substack (API pubblica) e gli articoli (feed RSS), sceglie **un** post (l'articolo della domenica se è appena uscito, altrimenti la nota più recente delle ultime 36 ore), prepara l'immagine 4:5 (aggancio + foto, oppure card tipografica se il testo nomina un autore di `autori_protetti.txt` o se manca la foto) e la didascalia (testo della nota + invito + 5 hashtag), e li carica su GitHub con l'ora di uscita, le 18 (`ora_sera`);
2. **su GitHub Actions**, l'arrivo di `media/prossimo.json` avvia il flusso, che aspetta l'ora di uscita (ogni due minuti ricontrolla la coda, al massimo 5 ore e 50) e poi pubblica su @picwalk.play con l'API ufficiale di Instagram e aggiorna la pagina dei link (`index.html`, servita da GitHub Pages) che va nella bio.

**Storie.** La storia buona è quella che fai tu dall'app, condividendo il post e aggiungendo lo sticker del link: l'API non permette lo sticker, e una storia pubblicata non si può più modificare. Il link da incollare è sulla pagina <https://link.picwalk.net/storia.html> (da salvare sulla schermata Home del telefono), con il bottone «Copia». La storia automatica 9:16 è **di riserva**: dopo aver pubblicato il post, GitHub aspetta le 22 (almeno un'ora dopo il post, al massimo cinque) e guarda le storie attive del profilo; se dopo il post ne hai pubblicata una non fa niente, altrimenti pubblica la sua. (Fino al 15/12/26 c'era un cron di GitHub alle 21 UTC, ma partiva con 5–18 ore di ritardo e la storia di riserva non è mai uscita.) In `config.json` → `storie`: `modo` è `riserva`, `subito` (la storia esce insieme al post, come all'inizio) o `spenta`; `dalle` è l'ora di Roma da cui si decide.

**Il lunedì (e ogni volta che la nota del giorno rilancia un articolo già uscito su Instagram)** non esce la nota: sarebbe un secondo post uguale che porta allo stesso articolo. Al suo posto esce una **nota dall'archivio** mai pubblicata su Instagram, con l'occhiello «Dall'archivio». La sceglie lo script: la più apprezzata su Substack tra quelle con la foto, uscite da almeno 14 giorni, che non rilanciano articoli e non sono legate al giorno in cui sono uscite («ieri», «domenica scorsa», «questo mese», feste…). Per sceglierne una a mano, ad esempio per legarla all'articolo della settimana: in `scelte.json` → `archivio`, `"2026-12-07": "nota-340735343"`. Vale anche per i reel: una nota-rimando non diventa il reel della settimana.

Una volta a settimana esce anche un **reel** (dal sabato, `reel.giorno` in `config.json`: 0 = lunedì … 5 = sabato). Il Mac sceglie la nota degli ultimi 7 giorni che è piaciuta di più su Substack (un restack o un commento valgono due like) e la mette in coda in `media/reel.json`. GitHub crea il video 9:16 di 12–20 secondi, nello stesso stile dei post: sopra la foto velata, che si avvicina piano per tutto il video, entrano l'aggancio riga per riga, poi il seguito della nota in corsivo e una chiusura con «link in bio». Il Mac mette nel repo solo la foto già velata (`media/reel-…-sfondo.jpg`), mai l'originale. Con `reel.velata` a `false` si torna al vecchio reel con la foto in chiaro (o il seguito su blu per gli autori protetti). Poi lo carica direttamente su Instagram. Esce come **reel di prova**: lo vede solo chi non ti segue, così i follower non rivedono la nota della settimana; dall'app puoi condividerlo anche con loro. Il video è muto. Se metti dei brani in una cartella `musica/` (mp3 o m4a, con licenza che ne permetta l'uso), ne usa uno a settimana, a rotazione.

Le note che nel credito dichiarano la foto di **pubblico dominio** («[Foto: …, pubblico dominio]») escono con la foto anche se nominano un autore protetto.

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
Dopo un paio di minuti la pagina è su <https://link.picwalk.net/>.

Il dominio `link.picwalk.net` è un record CNAME nella zona DNS di picwalk.net su SiteGround (*Site Tools → Dominio → Zona DNS*), che punta a `giuseppezuffo-collab.github.io`. Il file `CNAME` nel repo dice a GitHub di usarlo: se lo togli, la pagina torna all'indirizzo di github.io. Il vecchio indirizzo di github.io porta in automatico a quello nuovo.

### 6. Bio di Instagram
Metti come link quello del punto 5.

### 7. Controllo serale sul Mac
Nel Terminale, dalla cartella del progetto (la chiave SSH per il push è `~/.ssh/picwalk_instagram_github`, alias `github-picwalk-instagram` in `~/.ssh/config`):

```bash
sh mac/installa.sh
```

Registro: `~/Library/Logs/picwalk-instagram.log`. Per pubblicare subito, senza aspettare le 18: `python3 picwalk_ig.py serata --subito` (funziona anche se il post è già in coda: GitHub se ne accorge entro due minuti).

## Uso quotidiano
Niente. Quando serve:

- **Forzare foto o card su una nota**, o saltarla: in `scelte.json`, per esempio `"nota-404226574": "card"`.
- **Un autore da proteggere**: aggiungilo a `autori_protetti.txt`.
- **La foto velata**: dal 6/12/26 ogni post con una foto è una card blu con la foto sullo sfondo, in bianco e nero e velata dal blu (per gli articoli la prima foto nel testo, non la copertina). Così la griglia di Instagram resta uniforme e le foto degli autori protetti non sono mai il soggetto del post. In `config.json`, `card_velata`: `foto` è quanto si vede (0,3 = 30%), `sfocatura` in pixel, `tutte: false` la tiene solo per gli autori protetti (gli altri tornano con la foto in chiaro), `attiva: false` la toglie del tutto. Le scelte a mano di `scelte.json` restano come prima: `foto` = foto in chiaro, `card` = tutta blu.
- **Cambiare l'invito, gli hashtag o i colori**: `config.json`.
- **Vedere come uscirebbero le prossime**: `python3 picwalk_ig.py anteprima`, poi apri `anteprime/anteprime.html`.
- **Reel**: accesi o spenti con `reel.attivo`; `reel.di_prova` a `false` li fa vedere anche ai follower; testi della chiusura in `reel.chiusura` e `reel.riga_chiusura`. Anteprima del video sul Mac (serve `pip3 install imageio-ffmpeg`): `python3 picwalk_ig.py reel-anteprima`, che lo scrive in `anteprime/`. Per mettere in coda subito il reel della settimana: `python3 picwalk_ig.py reel-prepara`. Su GitHub, *Actions → Instagram → Run workflow* con «Solo prova del reel» carica il video su Instagram senza pubblicarlo.

## Misura
I link della pagina portano `utm_source=instagram` (`utm_medium=bio` per il bottone d'iscrizione): nelle statistiche di Substack si vede quanti arrivano e quanti si iscrivono da Instagram.
