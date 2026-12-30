"""Il sistema Farmachain completo: contratto, attori, dispositivi e gateway.

Fa lato server quello che app.js faceva nel browser: configurazione iniziale,
registro dei dispositivi del gestore, avvio e arresto del gateway.
"""
import re
import secrets

from blockchain import (DESTINATARIO, GATEWAY, MITTENTE, REGOLATORE, ROBOT, TRASPORTATORE,
                        Farmachain, MOTIVI_VERIFICA, Rifiutata, hash_codice)
from sensore import SECONDI_DEMO_PER_MISURA, Gateway, SensoreSimulato, calcola_escursioni

# motivi scritti dal contratto negli eventi StatoCambiato durante il trasporto
MOTIVO_TEMPERATURA = "Temperatura fuori intervallo oltre la durata massima"
MOTIVO_ASSENZA = "Assenza di misure per oltre 30 minuti"
MOTIVI_TRASPORTO = {     # come li dice NAO
    MOTIVO_TEMPERATURA: "temperatura fuori intervallo oltre la durata massima",
    MOTIVO_ASSENZA: "assenza di misure per oltre 30 minuti",
}
MOTIVO_ASSENZA_GUASTO = "assenza di misure per oltre 30 minuti per guasto del sensore"
NOTA_INTERRUZIONE = "Nota: trasmissione interrotta durante il trasporto, misure recuperate dal sensore."
MOTIVI_NAO = {           # motivi della verifica (maschera di bit del contratto), in forma breve
    1: "lotto da controllare",
    2: "nessuna misura registrata",
    4: "misure mancanti oltre la durata massima",
    8: "codice del sigillo non corrispondente",
    16: "sigillo manomesso",
}


def normalizza_uid_nfc(uid: str) -> str:
    """Normalizza e valida un UID MIFARE Classic a 4 byte (8 caratteri esadecimali)."""
    pulito = re.sub(r"[:\-\s]+", "", str(uid or "")).upper()
    if not re.fullmatch(r"[0-9A-F]{8}", pulito):
        raise Rifiutata("UID NFC non valido: inserisci 4 byte esadecimali (8 caratteri, es. 04A1B2C3)")
    return pulito


class Sistema:
    def __init__(self, modalita="tester", n_sensori=3, n_sigilli=3,
                 secondi_per_misura=SECONDI_DEMO_PER_MISURA):
        self.fc = Farmachain.nuovo(modalita)
        c = self.fc.conti
        # un conto per ogni attore (RF-4.1: un solo ruolo per attore)
        self.account = {
            "gestore": c[0], "mittente": c[1], "trasportatore": c[2], "destinatario": c[3],
            "robot": c[4], "gateway": c[5], "regolatore": c[6],
        }
        self.nomi = {
            c[0]: "Gestore", c[1]: "Mittente 1", c[2]: "Trasportatore 1", c[3]: "Farmacia 1",
            c[4]: "Robot NAO", c[5]: "Gateway IoT", c[6]: "Ente regolatore",
        }
        self.secondi_per_misura = secondi_per_misura
        self.sensori = {}        # indirizzo -> SensoreSimulato (il dispositivo fisico)
        self.codici_sigillo = {} # hash -> codice in chiaro: registro del gestore, FUORI catena
        self.uid_nfc = {}        # id lotto -> UID a 4 byte della scheda MIFARE associata dal gestore
        self.gateways = {}       # id lotto -> Gateway
        self.archivio_misure = {}# id lotto -> misure (restano anche dopo la fine del trasporto)

        g = self.account["gestore"]
        for nome, ruolo in [("mittente", MITTENTE), ("trasportatore", TRASPORTATORE),
                            ("destinatario", DESTINATARIO), ("robot", ROBOT),
                            ("gateway", GATEWAY), ("regolatore", REGOLATORE)]:
            self.fc.registra_utente(g, self.account[nome], ruolo)
        for _ in range(n_sensori):
            self.nuovo_sensore()
        for _ in range(n_sigilli):
            self.nuovo_sigillo()

    # ------------------------------------------------------------------
    # Gestore: dispositivi
    # ------------------------------------------------------------------
    def nuovo_sensore(self):
        sensore = SensoreSimulato(f"sensore-{len(self.sensori) + 1}")
        self.fc.registra_sensore(self.account["gestore"], sensore.indirizzo)
        self.sensori[sensore.indirizzo] = sensore
        return sensore.nome

    def nuovo_sigillo(self):
        codice = f"SIG-{secrets.token_hex(3).upper()}"     # codice generato, non scritto a mano
        self.fc.registra_sigillo(self.account["gestore"], codice)
        self.codici_sigillo[bytes(hash_codice(codice))] = codice
        return codice

    def codice_sigillo_del_lotto(self, id_lotto):
        """Il codice stampato sul sigillo fisico (lo legge NAO dal QR)."""
        _, hash_sigillo = self.fc.dispositivi_lotto(self.account["gestore"], id_lotto)
        return self.codici_sigillo.get(bytes(hash_sigillo))

    def registra_uid_nfc(self, id_lotto, uid):
        """Associa al lotto il tag MIFARE Classic del sigillo. L'impronta dell'UID va sulla catena
        (definitiva, un tag per lotto); l'UID in chiaro resta nel registro del gestore."""
        uid_norm = normalizza_uid_nfc(uid)
        self.fc.associa_tag_nfc(self.account["gestore"], id_lotto, uid_norm)
        self.uid_nfc[id_lotto] = uid_norm
        return uid_norm

    def uid_nfc_del_lotto(self, id_lotto):
        return self.uid_nfc.get(id_lotto)

    # ------------------------------------------------------------------
    # Ciclo di vita del lotto
    # ------------------------------------------------------------------
    def crea_lotto(self, dati, mittente=None):
        return self.fc.crea_lotto(mittente or self.account["mittente"], dati)

    def prendi_in_carico(self, id_lotto, trasportatore=None):
        self.fc.prendi_in_carico(trasportatore or self.account["trasportatore"], id_lotto)
        # mondo fisico: il gateway sa quale sensore e nella cassa
        indirizzo_sensore, _ = self.fc.dispositivi_lotto(self.account["gestore"], id_lotto)
        lotto = self.fc.leggi_lotto(self.account["gestore"], id_lotto)
        gw = Gateway(self.fc, self.account["gateway"], id_lotto, self.sensori[indirizzo_sensore],
                     indirizzo_sensore, lotto["tMinDecimi"], lotto["tMaxDecimi"], lotto["durataMaxMin"],
                     self.secondi_per_misura)
        self.gateways[id_lotto] = gw
        self.archivio_misure[id_lotto] = gw.misure
        gw.avvia()
        return gw

    def consegna(self, id_lotto, trasportatore=None):
        gw = self.gateways.get(id_lotto)
        if gw:
            gw.sensore.anomalia = False
            gw.ferma()                      # le misure rimaste vengono inviate prima della consegna
        self.fc.consegna(trasportatore or self.account["trasportatore"], id_lotto)

    def avvia_verifica(self, id_lotto, destinatario=None):
        self.fc.avvia_verifica(destinatario or self.account["destinatario"], id_lotto)

    def verifica_nao(self, id_lotto, codice_letto, sigillo_integro):
        return self.fc.verifica_arrivo(self.account["robot"], id_lotto, codice_letto, sigillo_integro)

    # ------------------------------------------------------------------
    # Comandi demo del gestore
    # ------------------------------------------------------------------
    def _gateway_attivo(self, id_lotto):
        gw = self.gateways.get(id_lotto)
        if not gw or not gw.attivo:
            raise Rifiutata("Il lotto selezionato non e in trasporto: fallo prima prendere in carico")
        return gw

    def commuta_anomalia(self, id_lotto):
        gw = self._gateway_attivo(id_lotto)
        gw.sensore.anomalia = not gw.sensore.anomalia
        return gw.sensore.anomalia

    def blackout(self, id_lotto):
        gw = self._gateway_attivo(id_lotto)
        if gw.offline:
            raise Rifiutata("La trasmissione e gia interrotta: attendi che il sensore torni online")
        if gw.guasto:
            raise Rifiutata("Il sensore e guasto: attendi che riprenda a misurare")
        gw.interrompi_trasmissione()

    def guasto(self, id_lotto):
        gw = self._gateway_attivo(id_lotto)
        if gw.guasto:
            raise Rifiutata("Il sensore e gia guasto: attendi che riprenda a misurare")
        if gw.offline:
            raise Rifiutata("La trasmissione e interrotta: attendi che il sensore torni online")
        if not gw.misure:
            raise Rifiutata("Il sensore non ha ancora misurato: attendi la prima misura")
        gw.simula_guasto()

    def misura_contraffatta(self, id_lotto):
        return self._gateway_attivo(id_lotto).inietta_misura_contraffatta()

    # ------------------------------------------------------------------
    # Spiegazione dell'esito (la frase che NAO dice a voce, RF-3.8)
    # ------------------------------------------------------------------
    def spiega_esito(self, id_lotto, esito):
        """Nuovo stato del lotto + motivo, con le stesse parole del contratto e senza dettagli
        (niente valori, durate o conteggi). Restituisce (frase, motivazioni)."""
        # eventi generati dai pulsanti del gestore durante il trasporto
        gw = self.gateways.get(id_lotto)
        guasto = bool(gw and gw.guasti)
        nota = [NOTA_INTERRUZIONE] if gw and gw.interruzioni else []   # blackout: misure non perse

        if esito["positivo"]:
            return " ".join(["Verifica completata. Il lotto passa allo stato Arrivo ed è utilizzabile."] + nota), []

        # causa del cambio di stato durante il trasporto, letta dall'evento StatoCambiato
        motivo_trasporto = next((v["dati"]["motivo"] for v in self.fc.storico(id_lotto)
                                 if v["evento"] == "StatoCambiato"
                                 and v["dati"]["motivo"] in MOTIVI_TRASPORTO), None)
        bit = {b for b, testo in MOTIVI_VERIFICA.items() if testo in esito["motivi"]}
        motivazioni = []
        if motivo_trasporto == MOTIVO_ASSENZA and guasto:
            motivazioni.append(MOTIVO_ASSENZA_GUASTO)          # il buco l'ha lasciato il guasto
        elif motivo_trasporto:
            motivazioni.append(MOTIVI_TRASPORTO[motivo_trasporto])
        elif 1 in bit:
            motivazioni.append(MOTIVI_NAO[1])
        for b in (2, 4, 8, 16):
            if b in bit and not (b == 4 and motivo_trasporto == MOTIVO_ASSENZA):
                motivazioni.append(MOTIVI_NAO[b])

        if motivo_trasporto:
            inizio = "Attenzione. Il lotto è passato allo stato Da controllare durante il trasporto e non è utilizzabile."
        else:
            inizio = "Attenzione. Il lotto passa allo stato Da controllare e non è utilizzabile."
        etichetta = "Motivo" if len(motivazioni) == 1 else "Motivi"
        frase = f"{inizio} {etichetta}: " + "; ".join(motivazioni) + "."
        return " ".join([frase] + nota), motivazioni

    # ------------------------------------------------------------------
    # Vista completa di un lotto per l'interfaccia
    # ------------------------------------------------------------------
    def vista_lotto(self, chi, id_lotto):
        lotto = self.fc.leggi_lotto(chi, id_lotto)
        misure = self.archivio_misure.get(id_lotto, [])
        lotto["misure"] = [{"ts": m["ts"], "valoreDecimi": m["valoreDecimi"], "offline": m["offline"]} for m in misure]
        lotto["escursioni"] = calcola_escursioni(misure, lotto["tMinDecimi"], lotto["tMaxDecimi"])
        lotto["gasTotale"] = self.fc.gas_lotto(id_lotto)
        gw = self.gateways.get(id_lotto)
        lotto["gateway"] = None if not gw else {
            "attivo": gw.attivo, "offline": gw.offline, "guasto": gw.guasto, "anomalia": gw.sensore.anomalia,
            "rifiutate": gw.rifiutate, "gruppiInviati": gw.gruppi_inviati, "errore": gw.errore,
        }
        if chi == self.account["gestore"]:
            sensore, _ = self.fc.dispositivi_lotto(chi, id_lotto)
            lotto["sensore"] = self.sensori[sensore].nome
            lotto["codiceSigillo"] = self.codice_sigillo_del_lotto(id_lotto)
        return lotto
