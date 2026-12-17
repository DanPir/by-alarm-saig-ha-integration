# Vimar By-alarm (SAIG) - Integrazione Home Assistant

Integrazione custom non ufficiale per controllare un sistema antintrusione
Vimar By-alarm (gateway modello **SAIG**) da Home Assistant, senza VIEW Pro.

Il protocollo (WebSocket cifrato, porta 20615, sottoprotocollo
"ipconnector-protocol") è stato interamente ricostruito tramite reverse
engineering: decompilazione di By-alarm Manager (.NET), delle app Vimar View
(Android/Kotlin) e View Pro (Xamarin/.NET), cattura di rete con mitmproxy,
instrumentazione runtime con Frida, e decifratura dello storage locale di
View Pro (DPAPI + AES). Lavoro svolto in una lunghissima sessione di chat con
Claude (claude.ai) - questo file ne è il riassunto tecnico.

## Aggiornamento SAIG2 del 17 dicembre 2026

La [PR #13](https://github.com/DanPir/by-alarm-saig-ha-integration/pull/13)
è stata aperta in bozza da `feature/zone-exclusions` verso `DanPir/master`.
Testa verificata il 17/12: `dfdbe0a`, inclusa l'icona della scheda estesa.
La base upstream è ancora `0b92418` (v0.9.10). La sequenza delle PR è
#9 (countdown e dialog esteso), #11 (memoria), #12 (Immediate) e #13
(esclusioni). Per isolare il lavoro della #13 confrontare con
`feature/immediate-activation`. Non aprire un'altra PR per questo ramo.

- Il coordinator combina polling e live push opzionale. Il countdown
  della card è una stima basata sul tempo configurato. Termina quando
  la centrale segnala la fine dell'uscita, anche anticipata dalla chiusura
  di una porta. Il comando Immediate richiede `specialAllowed`.
- Il reset memoria è stato verificato su singola area dal dialog HA.
  Richiede il permesso di ripristino e verifica lo stato dopo il comando.
  Disponibile anche come pulsante HA. Ambito multi-area da verificare.
- `zone_profiles.py` conserva localmente le zone osservate per area e
  modalità. Una lettura completa a inserimento concluso e senza esclusioni
  aggiorna il profilo. Dopo modifiche alla configurazione, inserire ogni
  parziale senza esclusioni e attendere un aggiornamento completo.
  In assenza del profilo si considerano tutte le zone aperte. In
  `zone_aperte_per_parziale` una lista vuota indica un profilo noto
  senza aperture pertinenti.
- La card compatta e il dialog esteso mostrano le aperture pertinenti
  alla modalità scelta. I badge di zona restano globali per l'area.
  La conferma si aggiorna con lo stato HA e abilita l'inserimento
  normale quando si chiude l'ultima zona pertinente. Un errore 23 può
  precedere il push. La card compatta può riproporre la conferma senza
  ritentare automaticamente. Diagnostica in `arming_options.recent_attempts`.
- `arm_with_exclusions` richiede conferma e `inhibitZonesAllowed`.
  Prima dell'invio si rileggono stato, permessi e aperture pertinenti.
  `inhibitZones` vale per l'intera area, come in VIEW Android. Controllare
  le esclusioni effettive dopo l'inserimento. `forced` resta falso.
- In `www/byalarm-card.js`, `byAlarmModeIcon` sceglie la stessa icona per
  il badge centrale e i pulsanti normali e immediati del dialog esteso.
  Usa lo stato HA risultante dalla mappatura dei parziali A-D e le icone
  YAML della card di origine. Allarme e transizioni hanno simboli dedicati.

**Collaudo in corso.** Superati 192 test Python (file `tests/test_*.py`
eseguiti separatamente) e 32 test della card (`node --test tests/test_card.cjs`).
Su impianto reale provati Tot e ParA, incluso ParA con PIR attivo fuori
dal profilo. ParB-D coperti solo offline. Tenere la #13 in bozza durante
alcuni giorni di uso quotidiano. Verificare le icone in HA, la persistenza
dei profili dopo reload, i push durante la conferma su entrambe le card e
le esclusioni effettive prima e dopo il disinserimento. In caso di errore
23 confrontare `open_before`, `relevant_before`, `late_push_ms` e
`inhibit_requested`. Ricontrollare le dipendenze prima della review.
M7 (registro eventi) resta in fase di ricerca. Le note sotto sono storiche.

## Struttura del repository

```
custom_components/byalarm_saig/   integrazione Home Assistant (HACS-ready)
  api.py                          client asyncio del protocollo
  config_flow.py                  form di configurazione UI (valida le
                                   credenziali connettendosi davvero al gateway)
  const.py
  coordinator.py                  DataUpdateCoordinator, polling ogni 30s
                                   (+ push opzionale e riconnessione)
  push.py                         applica le notifiche changestatus (Plus)
  sensor.py                       batteria comunicatore GSM (Plus)
  ws_observer.py, diagnostics.py  contatori per la diagnostica scaricabile
  partial_modes.py                mappa parziali A-D -> modi HA (Plus)
  alarm_control_panel.py          entita' principale
  binary_sensor.py                zone + stato sistema
  www/byalarm-card.js             card Lovelace custom (incapsula la card
                                   nativa "tile" + feature "alarm-modes",
                                   aggiunge tooltip, icona custom per
                                   "Perimetrale" e avviso arancione + elenco
                                   zone nel tooltip se ci sono zone aperte)
  brand/icon.png, icon@2x.png     icona richiesta dalla validazione HACS
  manifest.json, strings.json, translations/
tools/byalarm_sai_client.py       libreria standalone sincrona, per test/debug
                                   da riga di comando senza Home Assistant
tools/decrypt_view_pro_password.py  decifra associations.json di View Pro
.github/workflows/validate.yml    validazione HACS + hassfest (anche ogni notte)
hacs.json, README.md, LICENSE (MIT)
```

## Protocollo (riassunto tecnico)

- Canale: WebSocket TLS su porta **20615**, path `/wss`, sottoprotocollo
  `ipconnector-protocol`. Nessun certificato client richiesto (TLS standard,
  verificato via cattura handshake).
- Flusso di connessione: prima un messaggio `session` su una connessione
  temporanea (comunica IP/porta del client), poi una **nuova** connessione
  per il vero `attach` (con le credenziali). Il gateway non richiede alcuno
  "sblocco" precedente (a differenza del vecchio protocollo legacy sulla
  porta 12000, che dipendeva da VIEW Pro - problema risolto passando del
  tutto a questo canale moderno).
- Messaggio `attach`: richiede `clientinfo.clienttag = "instapp"` e
  `protocolversion = "2.2"` (i valori dell'app **installer**, non
  `"userapp"`/`"2.4"` dell'app consumer - con quelli il gateway rifiuta con
  permission denied).
- Password del dispositivo (per l'attach) e' salvata da View Pro in
  `associations.json` (localstate dell'app, cifrato AES-256-CBC con chiave
  derivata da MD5(email+useruid) via PBKDF2-HMAC-SHA1, salt 8 zero-byte,
  5000 iterazioni - vedi `ApplicationUser.CreateRepositoryPassword` nel
  codice decompilato). **Risultata stabile nei test** (non ruota ad ogni
  attach nonostante il codice suggerisse una possibile rotazione).
- Comandi antifurto (arm/disarm) richiedono un secondo livello di
  autenticazione: un "accesscode" ottenuto cifrando con **RSA/PKCS1v15** (la
  chiave pubblica del gateway, ricevuta nella risposta di attach) la stringa
  `"{sessionToken}:{PIN_utente}:{contatore_progressivo}"`. Il contatore
  parte da 0 e viene incrementato PRIMA di ogni uso (quindi il primo valore
  usato e' 1).
- Comandi `doaction`: ogni azione e' una voce **diretta** nell'array `args`
  (NON annidata sotto una chiave "actions" - errore fatto e corretto durante
  lo sviluppo). Il valore del comando segue l'enum `SFState` del codice
  originale: `SFE_Cmd_Dis`->`"Dis"`, `SFE_Cmd_Int`->`"Int"`,
  `SFE_Cmd_Par`->`"Par"`, **`SFE_Cmd_On`->`"On"`** (non `"Tot"` - bug reale
  gia' corretto, causato da un'assunzione per analogia sbagliata durante la
  ricostruzione).
- Discovery (`sfdiscovery`, categoria `Sai`) richiede nei `params` sia
  `accesscode` che `idambient: []` e `withvalues: true` insieme (altrimenti
  errore "malformed args").
- Keepalive ogni 25 secondi sulla stessa connessione per non far scadere la
  sessione.
- Mappatura codici di errore nota (IPErrorType): 2=permission denied,
  3=invalid target, 7=malformed args, 10=dati non validi per il comando
  (es. valore sbagliato), 21=invalid password, 23=system block (es. il
  pannello rifiuta l'inserimento perche' ci sono zone aperte - comportamento
  normale, non un bug).

## Decisioni di design prese

- Mappatura modi: Totale->Away, Interno->Home, Parziale->Night (scelta
  ragionevole, personalizzabile).
- Un `alarm_control_panel` per ogni area letta dal gateway (dalla v0.9.7,
  contributo di Matteo2L per la By-alarm Plus, che ha piu' aree). Il
  pannello della prima area mantiene l'unique_id originale
  `{duid}_area_{idsf}`; il nome e' quello del dispositivo solo con una
  sola area. Il blocco `Saig2` della Plus (`SS_Area_Saig2`,
  `SS_SaiPlant_*_Saig2`, comando `SFE_Cmd_Insert`) e' gestito in
  `api.py`/`coordinator.py`/`alarm_control_panel.py`; la SAIG originale
  continua a usare `SS_Area`/`SS_Service_Saig` (invariata, verificata sul
  gateway reale). Con una sola area gli attributi zone restano su tutte le
  zone; il filtro per area vale solo con piu' aree.
- La card Lovelace custom incapsula la card nativa Home Assistant
  (`type: tile`, `features: [{type: "alarm-modes"}]`) via
  `window.loadCardHelpers()`, per garantire aspetto identico all'originale;
  aggiunge poi tooltip personalizzati facendo una ricerca ricorsiva
  attraverso gli shadow DOM annidati (attraversando sia lo shadow root che i
  figli "light DOM" di ogni nodo, necessario perche' `ha-card` proietta il
  suo contenuto reale via `<slot>`), e identifica ogni pulsante tramite
  l'attributo `id="option-<mode>"` che `ha-control-select` assegna gia' a
  ciascuna opzione (`option-disarmed`, `option-armed_home`,
  `option-armed_away`, `option-armed_night` - combaciano con le chiavi di
  `labels`). **Confermato funzionante** dopo debug dal vivo via DevTools
  (vedi sotto).
- Le risorse statiche servite da Home Assistant (`www/`) hanno cache
  browser di 31 giorni. L'URL della card include quindi `?v=<versione
  manifest>` (vedi `__init__.py`), cosi' ogni bump di versione forza il
  download della nuova card invece di servire una copia in cache obsoleta.
- La card viene registrata come **risorsa Lovelace persistente**
  (`hass.data["lovelace"].resources`, creata/aggiornata da
  `_async_ensure_lovelace_resource`), non con `add_extra_js_url` (usato
  inizialmente): quest'ultimo tiene lo stato solo in memoria di processo,
  ricalcolato ad ogni riavvio, e si e' rivelato inaffidabile su alcuni
  client (in particolare l'app companion Android mostrava "Custom element
  doesn't exist: byalarm-card" anche quando browser desktop funzionavano).
  Le risorse persistenti sono lo stesso meccanismo usato da HACS per le
  sue card e vengono rilette da ogni client ad ogni connessione. **Nota**:
  lo storage delle risorse potrebbe non essere ancora caricato quando
  l'integrazione fa il proprio setup durante l'avvio (anche con "lovelace"
  come dipendenza dichiarata) - la registrazione va quindi rimandata
  all'evento `EVENT_HOMEASSISTANT_STARTED` quando si parte da un boot
  freddo (altrimenti si rischia di creare una risorsa duplicata invece di
  aggiornare quella esistente - successo dal vivo durante lo sviluppo).
- Gestione errori (richiesta in review da frenck su hacs/default#10954):
  - `ByAlarmAuthError` (credenziali rifiutate) -> `ConfigEntryAuthFailed`
    sia in `async_setup_entry` sia nel coordinator a runtime (ferma il
    polling e avvia il reauth). `config_flow.py` ha `async_step_reauth`/
    `reauth_confirm`, che chiude con `async_update_reload_and_abort`
    (una entry con setup fallito non ha update listener: per questo non
    ce n'e' piu' nessuno, non c'e' options flow).
  - Ogni errore di rete (`OSError` incl. `SSLError`/`gaierror`,
    `TimeoutError`, `IncompleteReadError`, `LimitOverrunError`) diventa
    `ByAlarmConnectionError` in `_open_ws` (timeout 10s su TLS e
    handshake) e in `_send_and_wait` -> `ConfigEntryNotReady` al setup,
    `cannot_connect` nei flow.
  - Se qualcosa fallisce dopo che `client.connect()` e' riuscita, il
    client va chiuso (reader/keepalive/socket) prima di rilanciare: lo
    fanno `connect()` stessa e `async_setup_entry`.
  - Non gestito: un rifiuto delle credenziali proprio durante un comando
    arm/disarm (non durante il polling) arriva ancora grezzo all'utente e
    non avvia il reauth.
- `cryptography` NON va dichiarata in `manifest.json` (e' dipendenza di HA
  stesso, hassfest la rifiuta; l'import in `api.py` funziona comunque). Le
  chiavi del manifest devono essere ordinate: `domain`, `name`, poi
  alfabetico (altrimenti hassfest fallisce).
- `hacs.json` richiede HA >= 2026.10.3, la versione piu' vecchia su cui e'
  stato provato (poi anche la 2026.11.0); `alarm_control_panel.py`
  importa `AlarmControlPanelState`, che non esiste nelle versioni vecchie.
  Si puo' abbassare se qualcuno conferma una versione precedente.

## Come testare senza Home Assistant

```
pip install cryptography
python tools/byalarm_sai_client.py --host <IP> --username <email> \
  --useruid <uid> --duid <duid> [--profile auto|installer|user]
```

Password del dispositivo e PIN, se non passati con `--password`/`--pin`,
vengono chiesti a schermo; `--source` e' facoltativo (default: UUID nuovo).
Lo script usa le stesse regole dell'integrazione: porta di attach presa
dalla risposta `session` e profilo client esplicito o `auto` (installer,
poi user se l'attach viene rifiutato).

## To-do list (stato a fine sessione chat)

1. [FATTO] Bug "Fuori casa" non funzionava (valore sbagliato "Tot" invece
   di "On") - confermato risolto
2. [FATTO] Label personalizzate - risolto tramite card custom; tooltip
   confermati funzionanti dopo debug dal vivo (vedi sopra)
3. [FATTO] Stato zone (binary_sensor)
4. [FATTO] Stato sistema generale (binary_sensor)
5. [FATTO] Integrazione con Alarmo: 3 automazioni create via API
   (`byalarm_vimar_to_alarmo_sync`, `byalarm_alarmo_to_vimar_sync`,
   `byalarm_vimar_triggered_notify`). Il Vimar resta la fonte di verita':
   - Vimar -> Alarmo: su cambio stato del Vimar, chiama `alarmo.arm`
     (`skip_delay: true, force: true`) o `alarmo.disarm` sull'entita'
     `alarm_control_panel.alarmo`, bypassando countdown/blocco sensori di
     Alarmo (e' solo uno specchio).
   - Alarmo -> Vimar: su cambio stato di Alarmo, chiama i servizi standard
     `alarm_control_panel.alarm_arm_*`/`alarm_disarm` sul Vimar reale.
   - Entrambe le direzioni hanno una condition "solo se lo stato target e'
     diverso", per evitare loop (verificato dal vivo: nessuna oscillazione).
   - Quando il Vimar scatta ("triggered"), un'automazione dedicata
     richiama `script.alarmo_triggered` (sirena+luci) e le notifiche
     WhatsApp/Teams/push gia' usate da Alarmo, con le zone aperte del
     Vimar come causa (non testata dal vivo per non generare notifiche
     false ai destinatari reali - verificarla con un test controllato).
   - Card custom e card/entita' Alarmo convivono entrambe (scelta
     dell'utente): la prima per comandare il pannello reale, la seconda
     per sfruttare le funzioni di Alarmo (utenti, notifiche, automazioni).
6. [FATTO] Guida su dove/come reperire i parametri di configurazione
   (README: sezioni "Getting the User UID" e "Getting the Device
   password", con `tools/decrypt_view_pro_password.py` funzionante e
   testato contro un `associations.json` reale). Manca ancora un
   disclaimer generale su compatibilita'/sicurezza non garantite.
7. [FATTO] Pubblicazione su HACS: repository
   https://github.com/DanPir/by-alarm-saig-ha-integration, PR
   https://github.com/hacs/default/pull/10954 approvata e unita da frenck
   il 2026-10-24, quindi presente nella lista default (installabile senza
   aggiungere il repository come custom). Ultima release: v0.9.13.
   Processo seguito, utile per le prossime release: bump di versione in
   `manifest.json`, commit + push, tag `vX.Y.Z`, attendere che HACS e
   hassfest siano verdi, poi pubblicare la release su GitHub (stessa
   versione del manifest). Non ri-eseguire vecchie run dalla pagina Actions:
   rilanciano il vecchio commit. `gh` non e' installato; i passaggi su
   GitHub si fanno dal Chrome gia' loggato (estensione claude-in-chrome).
8. [FATTO] File con tutti i parametri dell'utente (tenuto FUORI da questo
   repository per sicurezza - non committare mai credenziali reali)
9. [FATTO] Documentazione completa di tutto il lavoro (parzialmente coperta da
   questo file + i commenti nel codice; potrebbe servire un documento
   piu' esteso e discorsivo)
10. [FATTO] Rimossa la variabile d'ambiente di debug (WEBVIEW2_ADDITIONAL_
    BROWSER_ARGUMENTS) e verificata l'esenzione di rete residua (innocua,
    gia' orfana)
11. [FATTO] Nuova automazione (non legata all'integrazione By-alarm): notifica
    Telegram + notifica HA per apertura/chiusura della cassetta delle
    lettere (entita' Aqara "Cassetta Lettere")
12. [FATTO] Supporto By-alarm Plus (centrale 03800-03802 + gateway 03812):
    richiesto da Matteo2L in
    https://github.com/DanPir/by-alarm-saig-ha-integration/issues/2 e
    contribuito da lui con la PR #3, unita il 2026-10-28 e rilasciata come
    v0.9.7. Su Plus i binary_sensor di sistema originali restavano sempre
    "off" (`SS_SaiPlant_All_Saig2` ha solo comandi): la PR li sostituisce
    con anomalie/tamper reali. Arm/disarm sulla Plus e' SPERIMENTALE
    (testato solo da lui, su un impianto). Noi non abbiamo una Plus: la
    parte Plus si regge sui suoi 43 test offline (`tests/`, con stub
    minimi di HA, si lanciano con `python tests/<file>.py`); sulla SAIG
    abbiamo solo verificato che non ci siano regressioni. In review gli
    abbiamo chiesto (e ha fatto) di legare il task di conferma dopo un
    comando alla config entry (altrimenti riapre una connessione dopo un
    reload) e di non filtrare le zone per area con una sola area. Nota di
    processo: le run di un fork richiedono "Approve workflows to run" ad
    ogni push; controllare prima che non tocchi `.github/`. L'issue #2 e'
    ancora aperta (da chiudere/ringraziare).
13. [FATTO in parte] v0.9.7 installata su HA (2026.11.0) e verificata
    il 2026-11-04 sulla SAIG: un solo pannello, stesso entity_id e
    unique_id (`<duid>_area_21001`), 27 binary_sensor come prima,
    nuovi attributi `id_area`/`zone_ultimo_allarme`, card registrata senza
    errori, tooltip corretti e risorsa Lovelace aggiornata da sola a
    `?v=0.9.7`. NON verificato dentro HA: il reauth
    (`async_update_reload_and_abort`) e il passaggio a runtime
    `ByAlarmAuthError` -> `ConfigEntryAuthFailed`; provarli richiede di
    rendere invalide le credenziali salvate e reinserirle nel form (cosa
    che Claude non puo' fare: niente password nei campi), quindi vanno
    provati dall'utente. Accesso a HA: l'SSO (OIDC) funziona solo da
    `https://ha.dan-pir.net` (redirect URI registrato li'), non da
    `http://192.168.178.120:8123`; li' serve il "Default login". Dopo il
    login l'utente della scheda `seed` del browser integrato (origin
    `ha.dan-pir.net`) non e' admin (`system_log/list` -> Unauthorized).
14. [FATTO] Modi parziali A-D sulla By-alarm Plus: PR #4 di Mauxx91, unita
    il 2026-12-13 e rilasciata come v0.9.8. Default sulla Plus: ParA->Night,
    ParB->Home, ParC->Vacation, ParD->Custom bypass, modificabile dalle
    opzioni dell'integrazione (options flow `PartialOptionsFlow`, mappa in
    `partial_modes.py`, salvata in `entry.options["partial_modes"]`). Sulla
    SAIG originale Home=Int e Night=Par restano invariati. Testato su
    hardware solo il Parziale A (da lui); 53 test offline. Sulla nostra
    SAIG verificata il 2026-12-14 insieme al punto 15. Nota: dalle sessioni
    cloud di Claude Code GitHub rifiuta la creazione di tag e release (git
    push del tag e API): vanno fatti dall'utente o da una sessione sul PC.
15. [FATTO] Aggiornamenti in tempo reale (register/changestatus, solo Plus,
    **opt-in**: `DEFAULT_LIVE_PUSH = False`) e riconnessione automatica
    (tutti i gateway, indipendente dall'opzione): PR #6 di Mauxx91, unita il
    2026-12-14 e rilasciata come v0.9.9. 105 test Python + 3 della card.
    Sulla SAIG (HA 2026.12.2) verificati il 2026-12-14: caricamento, 28
    entita' disponibili, aggiornamento sensori, inserimento Home e
    disinserimento. NON provata la riconnessione dopo perdita di rete.
    Il riavvio di HA richiede un
    utente admin: lo fa l'utente.
16. [FATTO] Issue #5 (Seresam): supporto agli account utente senza View Pro,
    PR #7 unita il 2026-12-15 e rilasciata come v0.9.10. Opzione esplicita
    "Account type" (Automatic / Installer / User), nessuna deduzione dallo
    username; porta di attach presa dalla risposta `session` (fallback sulla
    porta configurata, ma NON su errore di connessione alla porta indicata).
    Verificata sulla nostra SAIG (account installer, entry esistente senza
    profilo salvato = Automatic): entry caricata, 28/28 entita' disponibili.
    NON provato: account utente puro (non ne abbiamo uno), reauth con il
    nuovo campo, comando arm/disarm con il codice nuovo.
17. [FATTO] PR #8 (Mauxx91, solo Plus): attributo `inserita` sulle zone e
    sensore batteria del comunicatore GSM (`sensor.py`), unita il 2026-12-15
    e rilasciata come v0.9.10. Sulla SAIG originale non cambia nulla (test
    `test_original_saig_omits_inserita`). Aggiunge `SAIG2_RESEARCH.md`.
18. [FATTO] Le credenziali reali erano nella docstring di
    `tools/byalarm_sai_client.py` dal primo commit (repo pubblico); sostituite
    con segnaposto il 2026-12-15 (commit 43b8daf) ma restano nella cronologia
    git. L'utente ha confermato il 2026-12-18 di aver cambiato le credenziali.
    I backup dell'integrazione sulla share di HA (v0.9.7, PR #6, PR #7)
    sono stati cancellati il 2026-12-18 su richiesta dell'utente.
19. [FATTO] PR #9 (Mauxx91, Plus): countdown di uscita, dialog esteso
    opzionale, colori e badge sulla card. Unita il 2026-12-18 e rilasciata
    come v0.9.11. Colori e badge solo con l'opzione del dialog esteso (spenta
    di default), su nostra richiesta: la card della SAIG originale resta
    invariata (verificata sulla nostra SAIG: nessun badge, scudo e tooltip
    come prima, 28 entita' disponibili).
20. [FATTO] PR #11 (Mauxx91, Plus): reset della memoria allarme (pulsante,
    azione `byalarm_saig.reset_alarm_memory`, controllo nel dialog esteso) e
    `tools/sanitize_capture.py`. Unita il 2026-12-18 e rilasciata come
    v0.9.12. Sulla nostra SAIG: 28 entita' disponibili, nessun pulsante,
    "Allarme in memoria" resta diagnostico (chiesto in review: categoria
    primaria solo sulla Plus). Il reset non e' provato da noi (non abbiamo
    una Plus).
21. [FATTO] PR #12 (Mauxx91, Plus): inserimento immediato (interruttore
    sulla card e nel dialog, azione `byalarm_saig.arm_immediate`). Unita il
    2026-12-18 e rilasciata come v0.9.13. La card ora racchiude la tile in
    un secondo `ha-card` per tutti: sulla nostra SAIG e' visivamente uguale
    (2px piu' alta), tooltip invariati, disinserimento e inserimento Home da
    HA verificati. L'inserimento immediato non e' provato da noi.
22. [APERTO] PR #13 (esclusioni temporanee): in bozza di Mauxx91, da rivedere
    dopo il rebase su master. Chiesto: test che le nuove azioni siano
    rifiutate sulla SAIG originale e niente modifiche a questo file (fatto).

## Sicurezza / cose a cui fare attenzione

- MAI committare credenziali reali (password dispositivo, PIN, useruid,
  duid) in questo repository, specialmente se diventa pubblico su GitHub
  per HACS. Tenerle in un file locale non tracciato (vedi `.gitignore`).
- Il meccanismo e' interamente non ufficiale: nessuna garanzia che Vimar non
  cambi il protocollo lato server in futuro.
