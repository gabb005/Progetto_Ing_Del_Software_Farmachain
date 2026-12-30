// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// Farmachain: tutela della catena del freddo per farmaci termolabili.
/// Un solo contratto fa da registro per tutti i lotti (RNF-P2).
/// Traduzione in Solidity delle regole di FarmachainContract (blockchain.js).
contract Farmachain {

    // =====================================================================
    // Tipi
    // =====================================================================
    enum Stato { Utilizzabile, DaControllare, Arrivo }
    enum Fase { Partenza, Trasporto, Consegnato, Verificato }
    enum Ruolo { Nessuno, Gestore, Mittente, Trasportatore, Destinatario, Robot, Gateway, Regolatore }

    struct Lotto {
        bool esistente;
        string codiceLotto;
        string farmaco;
        uint32 quantita;
        address mittente;
        address trasportatore;
        address destinatario;
        int16 tMinDecimi;          // RF-1.4, in decimi di grado (2,0 °C = 20)
        int16 tMaxDecimi;
        uint32 durataMaxMin;       // RF-1.5, minuti tollerati fuori intervallo
        address sensore;           // indirizzo derivato dalla chiave del sensore
        bytes32 hashSigillo;       // solo l'impronta del codice del sigillo
        Stato stato;
        Fase fase;
        // monitoraggio (tempi in secondi dell'orologio del sensore)
        uint64 ultimaMisura;
        uint64 bucoMassimoSec;     // intervallo piu lungo senza misure
        uint32 numeroGruppi;
        uint32 numeroMisure;
        // verifica di arrivo
        bool verificaAperta;
    }

    /// Dati inseriti dal mittente (raggruppati: troppi parametri singoli
    /// superano il limite di variabili della EVM, "stack too deep")
    struct NuovoLotto {
        string codiceLotto;
        string farmaco;
        uint32 quantita;
        address trasportatore;
        address destinatario;
        int16 tMinDecimi;
        int16 tMaxDecimi;
        uint32 durataMaxMin;
    }

    // Motivi di esito negativo della verifica (bit di una maschera, RF-3.6)
    uint8 public constant MOTIVO_DA_CONTROLLARE = 1;
    uint8 public constant MOTIVO_NESSUNA_MISURA = 2;
    uint8 public constant MOTIVO_BUCO_MISURE = 4;
    uint8 public constant MOTIVO_CODICE_ERRATO = 8;
    uint8 public constant MOTIVO_SIGILLO_MANOMESSO = 16;

    uint64 public constant MAX_ASSENZA_MISURE_SEC = 30 * 60;   // RF-2.10

    // =====================================================================
    // Dati
    // =====================================================================
    mapping(address => Ruolo) public ruoli;
    address[] private utenti;

    mapping(address => uint256) public lottoDelSensore;   // 0 = sensore libero
    mapping(address => bool) public sensoreRegistrato;
    address[] private sensori;

    mapping(bytes32 => uint256) public lottoDelSigillo;   // 0 = sigillo libero
    mapping(bytes32 => bool) public sigilloRegistrato;
    bytes32[] private sigilli;

    // Tag NFC (MIFARE Classic) applicato al sigillo: sulla catena solo l'impronta dell'UID.
    // Un tag per lotto, non sostituibile; lo stesso tag non vale per due lotti.
    mapping(uint256 => bytes32) public tagNfcDelLotto;
    mapping(bytes32 => uint256) public lottoDelTagNfc;

    mapping(uint256 => Lotto) private lotti;
    mapping(string => bool) private codiciUsati;
    mapping(address => uint256[]) private lottiDiAttore;
    uint256 public numeroLotti;

    // =====================================================================
    // Eventi: lo storico di chi ha fatto cosa e quando (RF-4.5)
    // =====================================================================
    event UtenteRegistrato(address indexed utente, Ruolo ruolo);
    event SensoreRegistrato(address indexed sensore);
    event SigilloRegistrato(bytes32 indexed hashSigillo);
    event LottoCreato(uint256 indexed id, string codiceLotto, address indexed mittente,
                      address sensore, bytes32 hashSigillo, uint256 quando);
    event FaseCambiata(uint256 indexed id, Fase da, Fase a, address indexed attore, uint256 quando);
    event StatoCambiato(uint256 indexed id, Stato da, Stato a, address indexed attore, string motivo, uint256 quando);
    event GruppoMisure(uint256 indexed id, uint32 numero, bytes32 hashMisure, uint16 nMisure,
                       uint64 primaMisura, uint64 ultimaMisura, uint32 escursioneSec, uint256 quando);
    event VerificaAvviata(uint256 indexed id, address indexed destinatario, uint256 quando);
    event TagNfcAssociato(uint256 indexed id, bytes32 impronta, address indexed gestore, uint256 quando);
    event EsitoVerifica(uint256 indexed id, bool positivo, uint8 motivi, address indexed robot, uint256 quando);

    // =====================================================================
    // Controlli riutilizzabili (equivalenti di _soloRuolo e _lotto in JS)
    // =====================================================================
    modifier soloRuolo(Ruolo r) {
        require(ruoli[msg.sender] == r, "Operazione non consentita al tuo ruolo (RF-4.2)");
        _;
    }

    modifier lottoEsistente(uint256 id) {
        require(lotti[id].esistente, "Lotto inesistente: selezionane uno dall'elenco");
        _;
    }

    modifier nonVerificato(uint256 id) {
        require(lotti[id].fase != Fase.Verificato, "Lotto gia verificato: dati non modificabili (RF-3.11)");
        _;
    }

    /// Chi esegue il deploy diventa il gestore del sistema.
    constructor() {
        ruoli[msg.sender] = Ruolo.Gestore;
        utenti.push(msg.sender);
        emit UtenteRegistrato(msg.sender, Ruolo.Gestore);
    }

    // =====================================================================
    // GESTORE (RI-5)
    // =====================================================================
    function registraUtente(address utente, Ruolo ruolo) external soloRuolo(Ruolo.Gestore) {
        require(ruolo != Ruolo.Nessuno && ruolo != Ruolo.Gestore, "Ruolo non valido: scegline uno dall'elenco");
        require(ruoli[utente] == Ruolo.Nessuno, "Utente gia registrato: ogni attore ha un solo ruolo (RF-4.1)");
        ruoli[utente] = ruolo;
        utenti.push(utente);
        emit UtenteRegistrato(utente, ruolo);
    }

    /// Il sensore si identifica con l'indirizzo derivato dalla sua chiave pubblica:
    /// la chiave privata resta nel dispositivo e firma le misure (RNF-S1).
    function registraSensore(address sensore) external soloRuolo(Ruolo.Gestore) {
        require(sensore != address(0) && !sensoreRegistrato[sensore], "Sensore gia registrato o non valido");
        sensoreRegistrato[sensore] = true;
        sensori.push(sensore);
        emit SensoreRegistrato(sensore);
    }

    /// Sulla catena va solo l'impronta del codice: chi legge la blockchain non scopre il codice.
    function registraSigillo(bytes32 hashSigillo) external soloRuolo(Ruolo.Gestore) {
        require(hashSigillo != bytes32(0) && !sigilloRegistrato[hashSigillo], "Sigillo gia registrato o non valido");
        sigilloRegistrato[hashSigillo] = true;
        sigilli.push(hashSigillo);
        emit SigilloRegistrato(hashSigillo);
    }

    // =====================================================================
    // MITTENTE: fase Partenza
    // =====================================================================
    function creaLotto(NuovoLotto calldata d) external soloRuolo(Ruolo.Mittente) returns (uint256 id) {
        require(bytes(d.codiceLotto).length > 0, "Codice lotto vuoto: inseriscilo");
        require(!codiciUsati[d.codiceLotto], "Codice lotto gia usato: scegline uno diverso");
        require(bytes(d.farmaco).length > 0, "Nome del farmaco vuoto: inseriscilo");
        require(d.quantita > 0, "Quantita non valida: inserisci un numero maggiore di 0");
        require(d.tMinDecimi < d.tMaxDecimi, "Temperatura massima non maggiore della minima: correggi l'intervallo");
        require(d.tMinDecimi >= -200 && d.tMaxDecimi <= 500, "Intervallo fuori dalla portata del sensore: usa valori tra -20 e 50 C (RNF-F1)");
        require(d.durataMaxMin > 0, "Durata massima non valida: inserisci un numero di minuti maggiore di 0");
        require(ruoli[d.trasportatore] == Ruolo.Trasportatore, "Trasportatore non registrato con quel ruolo");
        require(ruoli[d.destinatario] == Ruolo.Destinatario, "Destinatario non registrato con quel ruolo");

        id = ++numeroLotti;                  // id progressivo che parte da 1
        codiciUsati[d.codiceLotto] = true;

        Lotto storage l = lotti[id];
        l.esistente = true;
        l.codiceLotto = d.codiceLotto;
        l.farmaco = d.farmaco;
        l.quantita = d.quantita;
        l.mittente = msg.sender;
        l.trasportatore = d.trasportatore;
        l.destinatario = d.destinatario;
        l.tMinDecimi = d.tMinDecimi;
        l.tMaxDecimi = d.tMaxDecimi;
        l.durataMaxMin = d.durataMaxMin;     // non modificabile in seguito (RF-1.11)
        l.stato = Stato.Utilizzabile;
        l.fase = Fase.Partenza;

        // Sensore e sigillo li assegna il sistema (RF-1.9, RF-1.10).
        // Nota: la ricerca scorre l'elenco; va bene per pochi dispositivi come nella demo.
        l.sensore = _sensoreLibero();
        l.hashSigillo = _sigilloLibero();
        lottoDelSensore[l.sensore] = id;
        lottoDelSigillo[l.hashSigillo] = id;

        lottiDiAttore[msg.sender].push(id);
        lottiDiAttore[d.trasportatore].push(id);
        lottiDiAttore[d.destinatario].push(id);

        emit LottoCreato(id, d.codiceLotto, msg.sender, l.sensore, l.hashSigillo, block.timestamp);
    }

    // =====================================================================
    // TRASPORTATORE
    // =====================================================================
    function prendiInCarico(uint256 id) external lottoEsistente(id) nonVerificato(id) {
        Lotto storage l = lotti[id];
        require(msg.sender == l.trasportatore, "Solo il trasportatore designato puo prendere in carico il lotto");
        require(l.fase == Fase.Partenza, "Il lotto e gia stato preso in carico");
        _cambiaFase(id, Fase.Trasporto);
    }

    function consegna(uint256 id) external lottoEsistente(id) nonVerificato(id) {
        Lotto storage l = lotti[id];
        require(msg.sender == l.trasportatore, "Solo il trasportatore designato puo consegnare il lotto");
        require(l.fase == Fase.Trasporto, "Il lotto non e in trasporto: prendilo prima in carico");
        _cambiaFase(id, Fase.Consegnato);
    }

    // =====================================================================
    // GATEWAY IoT: gruppi di misure (RF-2.3)
    // =====================================================================
    /// Il gateway ha gia verificato fuori catena la firma di ogni misura (RNF-S2)
    /// e invia un riepilogo del gruppo con l'hash delle misure: chiunque abbia le
    /// misure originali puo ricalcolare l'hash e controllare il riepilogo.
    /// La regola soglia + durata la applica il contratto (RF-2.4, RF-2.5).
    /// @param escursioneSec durata dell'escursione continua piu lunga fino a questo gruppo
    /// @param bucoMaxSec    intervallo piu lungo tra due misure consecutive del gruppo
    function registraGruppoMisure(
        uint256 id,
        bytes32 hashMisure,
        uint16 nMisure,
        uint64 primaMisura,
        uint64 ultimaMisura,
        uint32 escursioneSec,
        uint64 bucoMaxSec
    ) external soloRuolo(Ruolo.Gateway) lottoEsistente(id) nonVerificato(id) {
        Lotto storage l = lotti[id];
        require(l.fase == Fase.Trasporto, "Il lotto non e in trasporto: misure scartate");
        require(nMisure > 0 && ultimaMisura >= primaMisura, "Gruppo di misure vuoto o non valido");
        require(primaMisura > l.ultimaMisura, "Misure fuori ordine o gia registrate (RF-2.9, RF-4.4)");

        // buco tra l'ultima misura del gruppo precedente e la prima di questo
        uint64 buco = l.numeroMisure == 0 ? 0 : primaMisura - l.ultimaMisura;
        if (bucoMaxSec > buco) buco = bucoMaxSec;
        if (buco > l.bucoMassimoSec) l.bucoMassimoSec = buco;

        l.ultimaMisura = ultimaMisura;
        l.numeroGruppi += 1;
        l.numeroMisure += nMisure;
        emit GruppoMisure(id, l.numeroGruppi, hashMisure, nMisure, primaMisura, ultimaMisura,
                          escursioneSec, block.timestamp);

        if (l.stato != Stato.Utilizzabile) return;   // «Da controllare» e definitivo (RF-2.6)

        if (escursioneSec > uint32(l.durataMaxMin) * 60) {
            _cambiaStato(id, Stato.DaControllare, "Temperatura fuori intervallo oltre la durata massima");
        } else if (buco > MAX_ASSENZA_MISURE_SEC) {
            _cambiaStato(id, Stato.DaControllare, "Assenza di misure per oltre 30 minuti");
        }
    }

    /// Il gestore associa al lotto il tag NFC del sigillo (impronta dell'UID).
    /// L'associazione e definitiva: chi controlla il server non puo sostituire il tag di nascosto.
    function associaTagNfc(uint256 id, bytes32 impronta)
        external soloRuolo(Ruolo.Gestore) lottoEsistente(id) nonVerificato(id)
    {
        require(impronta != bytes32(0), "Impronta del tag NFC non valida");
        require(tagNfcDelLotto[id] == bytes32(0), "Tag NFC gia associato a questo lotto: l'associazione e definitiva");
        require(lottoDelTagNfc[impronta] == 0, "Tag NFC gia usato per un altro lotto: usa un tag nuovo");
        tagNfcDelLotto[id] = impronta;
        lottoDelTagNfc[impronta] = id;
        emit TagNfcAssociato(id, impronta, msg.sender, block.timestamp);
    }

    // =====================================================================
    // ARRIVO: il destinatario avvia, il robot NAO completa
    // =====================================================================
    function avviaVerifica(uint256 id) external lottoEsistente(id) nonVerificato(id) {
        Lotto storage l = lotti[id];
        require(msg.sender == l.destinatario, "Solo il destinatario designato puo avviare la verifica (RF-3.1)");
        require(l.fase == Fase.Consegnato, "Il lotto non e ancora stato consegnato: attendi la consegna");
        l.verificaAperta = true;
        emit VerificaAvviata(id, msg.sender, block.timestamp);
    }

    function verificaArrivo(uint256 id, string calldata codiceLetto, bool sigilloIntegro)
        external soloRuolo(Ruolo.Robot) lottoEsistente(id) nonVerificato(id) returns (bool positivo, uint8 motivi)
    {
        Lotto storage l = lotti[id];
        require(l.verificaAperta, "Verifica non avviata: il destinatario deve prima avviarla");
        l.verificaAperta = false;

        // RF-3.6: «Utilizzabile» solo se TUTTE le condizioni sono vere
        if (l.stato == Stato.DaControllare) motivi |= MOTIVO_DA_CONTROLLARE;
        if (l.numeroMisure == 0) motivi |= MOTIVO_NESSUNA_MISURA;
        if (l.bucoMassimoSec > uint64(l.durataMaxMin) * 60) motivi |= MOTIVO_BUCO_MISURE;
        if (keccak256(bytes(codiceLetto)) != l.hashSigillo) motivi |= MOTIVO_CODICE_ERRATO;
        if (!sigilloIntegro) motivi |= MOTIVO_SIGILLO_MANOMESSO;
        positivo = (motivi == 0);

        emit EsitoVerifica(id, positivo, motivi, msg.sender, block.timestamp);   // RF-3.7, RD-3

        if (positivo) {
            _cambiaStato(id, Stato.Arrivo, "Verifica di arrivo superata");      // RF-3.10
        } else if (l.stato == Stato.Utilizzabile) {
            _cambiaStato(id, Stato.DaControllare, "Verifica di arrivo non superata");
        }
        _cambiaFase(id, Fase.Verificato);        // da qui il lotto e bloccato (RF-3.11)
        lottoDelSensore[l.sensore] = 0;          // il sensore torna disponibile
    }

    // =====================================================================
    // CONSULTAZIONE (view: chiamate da fuori non costano gas)
    // Nota: su una blockchain i dati sono comunque leggibili da chi ha accesso
    // al nodo; questi controlli valgono per l'interfaccia, il vero controllo
    // degli accessi lo fanno il server e, in produzione, la rete permissioned.
    // =====================================================================
    struct Vista {
        uint256 id;
        string codiceLotto;
        string farmaco;
        uint32 quantita;
        address mittente;
        address trasportatore;
        address destinatario;
        int16 tMinDecimi;
        int16 tMaxDecimi;
        uint32 durataMaxMin;
        Fase fase;
        uint32 numeroGruppi;
        uint32 numeroMisure;
        uint64 ultimaMisura;
        uint64 bucoMassimoSec;
    }

    /// Dati del lotto senza lo stato: lo stato si legge con statoLotto (RF-4.6).
    function leggiLotto(uint256 id) external view lottoEsistente(id) returns (Vista memory v) {
        Lotto storage l = lotti[id];
        require(_puoConsultare(l, msg.sender), "Non sei associato a questo lotto: non puoi consultarlo");
        v.id = id;
        v.codiceLotto = l.codiceLotto;
        v.farmaco = l.farmaco;
        v.quantita = l.quantita;
        v.mittente = l.mittente;
        v.trasportatore = l.trasportatore;
        v.destinatario = l.destinatario;
        v.tMinDecimi = l.tMinDecimi;
        v.tMaxDecimi = l.tMaxDecimi;
        v.durataMaxMin = l.durataMaxMin;
        v.fase = l.fase;
        v.numeroGruppi = l.numeroGruppi;
        v.numeroMisure = l.numeroMisure;
        v.ultimaMisura = l.ultimaMisura;
        v.bucoMassimoSec = l.bucoMassimoSec;
    }

    /// RF-4.6: lo stato lo vedono gli attori associati tranne il trasportatore.
    function statoLotto(uint256 id) external view lottoEsistente(id) returns (Stato) {
        Lotto storage l = lotti[id];
        require(msg.sender != l.trasportatore, "Il trasportatore non puo consultare lo stato (RF-4.6)");
        require(_puoConsultare(l, msg.sender), "Non sei associato a questo lotto: non puoi consultarlo");
        return l.stato;
    }

    /// Sensore e sigillo li conosce solo il gestore (e il robot, per la verifica).
    function dispositiviLotto(uint256 id) external view lottoEsistente(id) returns (address sensore, bytes32 hashSigillo) {
        Ruolo r = ruoli[msg.sender];
        require(r == Ruolo.Gestore || r == Ruolo.Gateway || r == Ruolo.Robot, "Operazione non consentita al tuo ruolo (RF-4.2)");
        return (lotti[id].sensore, lotti[id].hashSigillo);
    }

    /// Elenco dei lotti visibili a chi chiama.
    function lottiVisibili() external view returns (uint256[] memory) {
        Ruolo r = ruoli[msg.sender];
        if (r == Ruolo.Gestore || r == Ruolo.Robot || r == Ruolo.Regolatore || r == Ruolo.Gateway) {
            uint256[] memory tutti = new uint256[](numeroLotti);
            for (uint256 i = 0; i < numeroLotti; i++) tutti[i] = i + 1;
            return tutti;
        }
        return lottiDiAttore[msg.sender];
    }

    function elencoUtenti(Ruolo ruolo) external view returns (address[] memory) {
        uint256 n = 0;
        for (uint256 i = 0; i < utenti.length; i++) if (ruoli[utenti[i]] == ruolo) n++;
        address[] memory risultato = new address[](n);
        uint256 k = 0;
        for (uint256 i = 0; i < utenti.length; i++) if (ruoli[utenti[i]] == ruolo) risultato[k++] = utenti[i];
        return risultato;
    }

    function elencoSensori() external view soloRuolo(Ruolo.Gestore) returns (address[] memory) {
        return sensori;
    }

    function elencoSigilli() external view soloRuolo(Ruolo.Gestore) returns (bytes32[] memory) {
        return sigilli;
    }

    // =====================================================================
    // Interne
    // =====================================================================
    function _puoConsultare(Lotto storage l, address chi) internal view returns (bool) {
        Ruolo r = ruoli[chi];
        return chi == l.mittente || chi == l.trasportatore || chi == l.destinatario ||
               r == Ruolo.Gestore || r == Ruolo.Robot || r == Ruolo.Regolatore;   // RF-4.7, RF-4.8
    }

    function _sensoreLibero() internal view returns (address) {
        for (uint256 i = 0; i < sensori.length; i++) {
            if (lottoDelSensore[sensori[i]] == 0) return sensori[i];
        }
        revert("Nessun sensore disponibile: chiedi al gestore di registrarne uno nuovo");
    }

    function _sigilloLibero() internal view returns (bytes32) {
        for (uint256 i = 0; i < sigilli.length; i++) {
            if (lottoDelSigillo[sigilli[i]] == 0) return sigilli[i];   // un sigillo si usa una sola volta
        }
        revert("Nessun sigillo disponibile: chiedi al gestore di registrarne uno nuovo");
    }

    function _cambiaFase(uint256 id, Fase nuova) internal {
        Fase vecchia = lotti[id].fase;
        lotti[id].fase = nuova;
        emit FaseCambiata(id, vecchia, nuova, msg.sender, block.timestamp);
    }

    function _cambiaStato(uint256 id, Stato nuovo, string memory motivo) internal {
        Stato vecchio = lotti[id].stato;
        require(vecchio == Stato.Utilizzabile, "Transizione non consentita dalla macchina a stati (RF-4.3)");
        lotti[id].stato = nuovo;
        emit StatoCambiato(id, vecchio, nuovo, msg.sender, motivo, block.timestamp);
    }
}
