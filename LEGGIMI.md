# Farmachain – smart contract e simulazione Python

## File
| File | Cosa fa |
|---|---|
| `contracts/Farmachain.sol` | smart contract: ruoli, sensori, sigilli, lotti, fasi e stati, gruppi di misure, verifica di arrivo, eventi |
| `compila.py` | compila il contratto (con ottimizzatore) → `abi`, `bytecode` |
| `blockchain.py` | collegamento alla blockchain, funzioni per ogni operazione, registro del gas, storico dagli eventi |
| `sensore.py` | sensore simulato (firma ECDSA delle misure) e gateway (verifica firme, gruppi ogni 30 min, blackout, guasto) |
| `sistema.py` | il sistema completo: attori, dispositivi, gateway; lo userà il server Flask |
| `server.py` | server Flask: API per interfaccia, telefono e NAO (sfida + richiesta firmata HMAC), QR dei sigilli |
| `nao/box_verifica_arrivo.py` | codice del box Choregraphe "Verifica di arrivo" (Python 2.7, NAO V6) |
| `nao/simula_nao.py` | NAO simulato dal PC, per provare il server senza robot |
| `static/` | interfaccia web: `index.html`, `style.css`, `js/app.js` (parla solo con le API del server) e `telefono.html` (pagina del tag NFC) |
| `simulazione.py` | prova completa da terminale: un lotto regolare e uno con escursione |
| `tests/` | 46 test: contratto (26) e server con NAO simulato (20) |

## Comandi (con l'ambiente virtuale attivo)
```
pip install -r requirements.txt
python compila.py          # controlla che il contratto compili
python simulazione.py      # simulazione completa
python -m pytest -v        # test
python server.py           # avvia il server (lasciarlo acceso durante la demo)
```

## Demo con l'interfaccia
1. `python server.py` e lasciarlo acceso.
2. Sul PC aprire **http://localhost:5000** e accedere con l'account del ruolo desiderato.
3. Flusso: mittente registra il lotto → trasportatore lo prende in carico → (gestore: anomalia, blackout,
   guasto del sensore, misura contraffatta) → trasportatore consegna → destinatario avvia la verifica → NAO verifica.
4. Il gestore vede il codice del sigillo, il link al QR da stampare e associa al lotto il tag NFC
   (vedi "Certificazione del sigillo con il tag NFC").
5. Se il robot non è disponibile: nel pannello del destinatario, "Riserva: verifica senza robot".

## Verifica di arrivo con NAO
1. `python server.py` sul PC (stessa rete del robot).
2. Nel box Choregraphe impostare `IP_PC` e la stessa `CHIAVE_NAO` di `server.py`.
3. Il destinatario avvia la verifica (`POST /api/lotti/<id>/avvia-verifica?ruolo=destinatario`).
4. Si avvia il box: NAO chiede la sfida, legge il QR, chiede l'integrità, invia la richiesta firmata, dice l'esito.
5. Il QR del sigillo di un lotto si scarica da `/api/lotti/<id>/qr-sigillo?ruolo=gestore`.

## Certificazione del sigillo con il tag NFC
Qualsiasi telefono collegato alla stessa rete del PC può controllare se il sigillo è originale.
1. **Il gestore registra il tag.** Legge l'UID a 4 byte della MIFARE Classic 1K (es. con l'app *NFC Tools*),
   lo inserisce nel pannello e conferma. L'impronta dell'UID va sulla blockchain
   (`associaTagNfc`, evento `TagNfcAssociato`): l'associazione è **definitiva**, il tag non si può
   sostituire né riusare per un altro lotto.
2. **Il gestore scrive il tag.** Con *NFC Tools* → Scrivi → URL, copia l'URL firmato mostrato nel pannello
   (`http://<IP-del-PC>:5000/lotto/<id>?uid=<UID>&mac=<MAC>`).
3. **Un telefono qualsiasi scansiona il tag.** Si apre la pagina del lotto, che registra la scansione
   (`POST /api/lotti/<id>/scansione-nfc`, senza ruolo) e mostra il certificato:
   - ✔ **Sigillo originale**: tag registrato sulla blockchain, UID uguale all'impronta, URL firmato dal server;
   - ⚠ **Attenzione**: tag originale ma sigillo già chiuso dalla verifica di arrivo, o risultato manomesso;
   - ✖ **Non originale**: UID diverso da quello sulla blockchain, URL alterato, tag di un altro lotto.
   La pagina mostra anche blocco e impronta della registrazione e quante scansioni ci sono state e da
   quanti telefoni; il gestore vede lo stesso conteggio nel suo pannello.

Requisiti per la demo:
- telefono **Android con NFC** sulla stessa rete Wi-Fi del PC. Gli **iPhone non leggono le MIFARE Classic**,
  e nemmeno alcuni Android senza chip NFC NXP: per loro usare il QR;
- su Windows consentire a Python le connessioni in ingresso sulla porta 5000 (firewall, rete privata);
- la blockchain della demo riparte a ogni avvio di `server.py`: i tag vanno registrati e riscritti dopo ogni riavvio,
  e se cambia l'IP del PC anche l'URL cambia.

### Avvio della verifica dal sigillo NFC
NAO V6 non ha un lettore NFC: il tag lo legge il telefono del destinatario.
1. Il gestore associa al lotto l'UID della MIFARE Classic e scrive nel tag l'URL con MAC (vedi sopra).
2. A lotto consegnato, il destinatario avvicina il telefono al tag: si apre la pagina del lotto e il
   server certifica il sigillo (controlli sopra).
3. Se il sigillo è originale, il destinatario lo guarda e conferma sul telefono **"Sigillo integro"** o
   **"Sigillo manomesso"** (RF-3.5): la scelta avvia la verifica (`POST /api/lotti/<id>/avvia-verifica-nfc`
   con `uid`, `mac`, `integro`). Con un tag falso o un URL alterato la verifica **non** parte.
4. Si avvia il box su NAO: la sfida ha `"modo": "nfc"` e `"integro"`, quindi NAO non legge il QR e non chiede
   l'integrità (già controllati con il telefono): invia la richiesta firmata e dice l'esito.
5. Il codice del sigillo inviato al contratto è quello legato al tag autenticato. Il flusso con il QR resta
   disponibile come prima.
6. Dopo aver modificato il box, aggiornare il comportamento sul robot da Choregraphe (progetto `FarmaNao`).

Sicurezza della richiesta di NAO: firma HMAC-SHA256 con chiave condivisa (RNF-S3) + sfida monouso
generata dal server (anti-replay, senza dipendere dall'orologio del robot).

## Scelte da riportare nella relazione
- **Fase e stato separati.** Fase: Partenza → Trasporto → Consegnato → Verificato. Stato: Utilizzabile → Da controllare / Arrivo.
- **La registrazione del lotto coincide con la partenza**: sensore e sigillo sono assegnati dal sistema alla creazione (RF-1.9, RF-1.10).
- **Gateway = oracolo.** Verifica la firma ECDSA di ogni misura fuori catena (RNF-S2) e invia ogni 30 minuti l'hash del gruppo con un riepilogo (RF-2.3). La regola soglia + durata la applica il contratto (RF-2.4). L'invio è anticipato appena un'escursione supera la durata massima (RNF-P1).
- **Sensore identificato da un indirizzo**: sulla catena c'è solo la chiave pubblica, la privata resta nel dispositivo.
- **Sigilli**: sulla catena solo l'hash; il codice in chiaro è nel registro del gestore, fuori catena. Ogni sigillo vale per un solo lotto.
- **Verifica in due passi**: il destinatario la avvia (RF-3.1), il robot invia codice letto e integrità del sigillo.
- **Sigillo NFC certificato dalla blockchain.** Il gestore registra sulla catena l'impronta dell'UID del tag (una volta, un tag per lotto). Alla scansione il server controlla: impronta sulla catena, MAC dell'URL (HMAC-SHA256 su lotto + codice del sigillo + UID, chiave solo nel server) e stato del sigillo (non già verificato, non manomesso). Un tag con UID diverso, un URL alterato o il contenuto di un altro lotto vengono rifiutati e la verifica con NAO non parte.
- **Limite della MIFARE Classic (da dichiarare).** Il telefono apre solo l'URL scritto nel tag: non può dimostrare che il chip sia proprio quello. Un clone fatto con una scheda a UID modificabile ("magic card"), con lo stesso UID e lo stesso URL, non è distinguibile. Il sistema lo rende più difficile e visibile: il tag vale per un solo lotto, dopo la verifica di arrivo è "chiuso", e ogni scansione viene contata con il numero di telefoni diversi. La soluzione completa sono tag con firma crittografica dinamica (es. NTAG 424 DNA, che genera un URL firmato diverso a ogni lettura).
- **Esito con maschera di bit**: il contratto restituisce i motivi come numero, Python li traduce in testo.
- **NAO dice stato e motivo, senza dettagli.** La frase indica il nuovo stato del lotto (Arrivo o Da controllare) e il motivo con le stesse parole del contratto (evento `StatoCambiato` o motivi della verifica): nessun valore di temperatura, durata o conteggio di misure. Le due assenze di trasmissione si distinguono: con il **guasto** il motivo è "assenza di misure per oltre 30 minuti per guasto del sensore"; con l'**interruzione della trasmissione** le misure sono recuperate, il lotto resta utilizzabile e NAO aggiunge solo la nota "trasmissione interrotta durante il trasporto, misure recuperate dal sensore".
- **Grafico delle temperature solo per il gestore**: gli altri ruoli vedono stato, escursioni e storico, ma non il grafico.
- **Consultazione**: il trasportatore non vede lo stato (RF-4.6). Su una blockchain i dati restano comunque leggibili da chi accede al nodo: il controllo vero lo fanno il server e, in produzione, una rete permissioned.
- **Blackout e guasto sono diversi.** Nel blackout il sensore misura e salva: le misure si recuperano dopo, nessun buco, il lotto resta "Utilizzabile" (RF-2.8). Nel guasto il sensore non misura: le misure sono perse, resta un buco di 35 minuti e il contratto porta il lotto a "Da controllare" (RF-2.10). Al ritorno del sensore il gateway invia subito il gruppo.
- **I dati mancanti non si possono inventare.** Se durante il guasto si inviano misure contraffatte per riempire il buco, il gateway le scarta perché la firma non è del sensore (RNF-S2): vale solo ciò che il sensore ha firmato.
- **Rimossa la "regola della media offline"** del JavaScript: non è nei requisiti e con il blackout le misure non vanno perse (RF-2.8).
