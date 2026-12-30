"""Collegamento alla blockchain e funzioni per usare il contratto Farmachain.

E il "ponte" tra Python e lo smart contract: lo useranno il server, il gateway
e gli script di prova. Ogni transazione registra il gas speso (RNF-P5).
"""
import threading

from web3 import EthereumTesterProvider, Web3
from web3.logs import DISCARD

from compila import abi, bytecode

# Stesso ordine degli enum nel contratto
NOMI_STATO = ["Utilizzabile", "Da controllare", "Arrivo"]
NOMI_FASE = ["Partenza", "Trasporto", "Consegnato", "Verificato"]
NESSUNO, GESTORE, MITTENTE, TRASPORTATORE, DESTINATARIO, ROBOT, GATEWAY, REGOLATORE = range(8)
NOMI_RUOLO = ["nessuno", "gestore", "mittente", "trasportatore", "destinatario", "robot", "gateway", "regolatore"]

# Bit della maschera "motivi" restituita dalla verifica di arrivo (RF-3.6)
MOTIVI_VERIFICA = {
    1: "il lotto e risultato «Da controllare» durante il trasporto",
    2: "non e stata registrata nessuna misura di temperatura",
    4: "mancano misure per un tempo superiore alla durata massima",
    8: "il codice del sigillo non corrisponde a quello registrato alla partenza",
    16: "il sigillo risulta manomesso",
}


class Rifiutata(Exception):
    """Il contratto ha rifiutato l'operazione: il messaggio e il motivo del require."""


def _motivo_rifiuto(errore):
    testo = str(errore)
    if "revert" not in testo:
        return None
    motivo = testo.split("reverted:")[-1].strip(" '\"")
    return Rifiutata(motivo or "Operazione rifiutata dal contratto")


def hash_codice(codice: str) -> bytes:
    """Impronta keccak256 di un codice (sigillo): e quella che finisce sulla catena."""
    return Web3.keccak(text=codice)


def impronta_tag_nfc(uid: str) -> bytes:
    """Impronta dell'UID del tag NFC: e quella che finisce sulla catena."""
    return Web3.keccak(text=f"NFC-MIFARE|{uid}")


def decodifica_motivi(maschera: int) -> list:
    return [testo for bit, testo in MOTIVI_VERIFICA.items() if maschera & bit]


class Farmachain:
    """Contratto installato + registro del gas. Sicuro da usare da piu thread."""

    def __init__(self, w3, contratto):
        self.w3 = w3
        self.c = contratto
        self.gas = []                  # (operazione, id_lotto, gas)
        self._lock = threading.RLock() # server e gateway lavorano in parallelo

    # ------------------------------------------------------------------
    # Collegamento e deploy
    # ------------------------------------------------------------------
    @classmethod
    def nuovo(cls, modalita="tester", url="http://127.0.0.1:8545"):
        """Crea la blockchain (o si collega ad Anvil) e installa il contratto.
        Il primo conto diventa il gestore."""
        w3 = Web3(EthereumTesterProvider()) if modalita == "tester" else Web3(Web3.HTTPProvider(url))
        if not w3.is_connected():
            raise ConnectionError(f"Blockchain non raggiungibile ({modalita})")
        gestore = w3.eth.accounts[0]
        tx = w3.eth.contract(abi=abi, bytecode=bytecode).constructor().transact({"from": gestore})
        ricevuta = w3.eth.wait_for_transaction_receipt(tx)
        istanza = cls(w3, w3.eth.contract(address=ricevuta.contractAddress, abi=abi))
        istanza.gas.append(("deploy", None, ricevuta.gasUsed))
        return istanza

    @property
    def conti(self):
        return self.w3.eth.accounts

    # ------------------------------------------------------------------
    # Primitive: transazioni (costano gas) e letture (gratis)
    # ------------------------------------------------------------------
    def invia(self, chi, funzione, *argomenti, lotto=None):
        with self._lock:
            try:
                tx = getattr(self.c.functions, funzione)(*argomenti).transact({"from": chi})
            except Exception as e:
                raise (_motivo_rifiuto(e) or e) from None
            ricevuta = self.w3.eth.wait_for_transaction_receipt(tx)
            self.gas.append((funzione, lotto, ricevuta.gasUsed))
            return ricevuta

    def leggi(self, chi, funzione, *argomenti):
        with self._lock:
            try:
                return getattr(self.c.functions, funzione)(*argomenti).call({"from": chi})
            except Exception as e:
                raise (_motivo_rifiuto(e) or e) from None

    def eventi(self, nome, ricevuta):
        return getattr(self.c.events, nome)().process_receipt(ricevuta, errors=DISCARD)

    # ------------------------------------------------------------------
    # Gestore
    # ------------------------------------------------------------------
    def registra_utente(self, gestore, utente, ruolo):
        self.invia(gestore, "registraUtente", utente, ruolo)

    def registra_sensore(self, gestore, indirizzo_sensore):
        self.invia(gestore, "registraSensore", indirizzo_sensore)

    def registra_sigillo(self, gestore, codice):
        self.invia(gestore, "registraSigillo", hash_codice(codice))

    def associa_tag_nfc(self, gestore, id_lotto, uid):
        self.invia(gestore, "associaTagNfc", id_lotto, impronta_tag_nfc(uid), lotto=id_lotto)

    def esito_verifica(self, id_lotto):
        """Esito della verifica di arrivo registrato sulla catena: (positivo, maschera motivi) o None."""
        with self._lock:
            logs = self.c.events.EsitoVerifica.get_logs(from_block=0, argument_filters={"id": id_lotto})
        return (logs[-1]["args"]["positivo"], logs[-1]["args"]["motivi"]) if logs else None

    def tag_nfc(self, id_lotto):
        """Associazione del tag NFC registrata sulla catena: impronta, blocco, transazione, ora."""
        with self._lock:
            impronta = self.c.functions.tagNfcDelLotto(id_lotto).call()
            if impronta == bytes(32):
                return None
            e = self.c.events.TagNfcAssociato.get_logs(from_block=0, argument_filters={"id": id_lotto})[-1]
        return {"impronta": impronta, "blocco": e["blockNumber"], "transazione": e["transactionHash"].hex(),
                "quando": e["args"]["quando"]}

    # ------------------------------------------------------------------
    # Mittente
    # ------------------------------------------------------------------
    def crea_lotto(self, mittente, d):
        """d: dizionario con codiceLotto, farmaco, quantita, trasportatore, destinatario,
        tMinDecimi, tMaxDecimi, durataMaxMin. Restituisce l'id assegnato dal contratto."""
        dati = (d["codiceLotto"], d["farmaco"], int(d["quantita"]), d["trasportatore"], d["destinatario"],
                int(d["tMinDecimi"]), int(d["tMaxDecimi"]), int(d["durataMaxMin"]))
        ricevuta = self.invia(mittente, "creaLotto", dati)
        id_lotto = self.eventi("LottoCreato", ricevuta)[0]["args"]["id"]
        self.gas[-1] = ("creaLotto", id_lotto, ricevuta.gasUsed)
        return id_lotto

    # ------------------------------------------------------------------
    # Trasportatore, gateway, destinatario, robot
    # ------------------------------------------------------------------
    def prendi_in_carico(self, trasportatore, id_lotto):
        self.invia(trasportatore, "prendiInCarico", id_lotto, lotto=id_lotto)

    def consegna(self, trasportatore, id_lotto):
        self.invia(trasportatore, "consegna", id_lotto, lotto=id_lotto)

    def invia_gruppo(self, gateway, id_lotto, hash_misure, n, prima, ultima, escursione_sec, buco_max_sec):
        ricevuta = self.invia(gateway, "registraGruppoMisure", id_lotto, hash_misure, n,
                              prima, ultima, escursione_sec, buco_max_sec, lotto=id_lotto)
        cambi = self.eventi("StatoCambiato", ricevuta)
        return cambi[0]["args"]["motivo"] if cambi else None

    def avvia_verifica(self, destinatario, id_lotto):
        self.invia(destinatario, "avviaVerifica", id_lotto, lotto=id_lotto)

    def verifica_arrivo(self, robot, id_lotto, codice_letto, sigillo_integro):
        ricevuta = self.invia(robot, "verificaArrivo", id_lotto, codice_letto, bool(sigillo_integro), lotto=id_lotto)
        esito = self.eventi("EsitoVerifica", ricevuta)[0]["args"]
        return {"positivo": esito["positivo"], "motivi": decodifica_motivi(esito["motivi"])}

    # ------------------------------------------------------------------
    # Consultazione
    # ------------------------------------------------------------------
    def leggi_lotto(self, chi, id_lotto):
        v = self.leggi(chi, "leggiLotto", id_lotto)
        lotto = {
            "id": v[0], "codiceLotto": v[1], "farmaco": v[2], "quantita": v[3],
            "mittente": v[4], "trasportatore": v[5], "destinatario": v[6],
            "tMinDecimi": v[7], "tMaxDecimi": v[8], "durataMaxMin": v[9],
            "fase": NOMI_FASE[v[10]], "numeroGruppi": v[11], "numeroMisure": v[12],
            "ultimaMisura": v[13], "bucoMassimoSec": v[14],
        }
        # RF-4.6: il trasportatore non vede lo stato
        lotto["stato"] = None if chi == lotto["trasportatore"] else NOMI_STATO[self.leggi(chi, "statoLotto", id_lotto)]
        return lotto

    def dispositivi_lotto(self, chi, id_lotto):
        sensore, hash_sigillo = self.leggi(chi, "dispositiviLotto", id_lotto)
        return sensore, hash_sigillo

    def lotti_visibili(self, chi):
        return list(self.leggi(chi, "lottiVisibili"))

    def elenco_utenti(self, ruolo):
        return list(self.leggi(self.conti[0], "elencoUtenti", ruolo))

    def ruolo_di(self, indirizzo):
        return NOMI_RUOLO[self.leggi(indirizzo, "ruoli", indirizzo)]

    def storico(self, id_lotto):
        """Ricostruisce lo storico di un lotto dagli eventi sulla blockchain (RF-4.5, RF-4.7)."""
        voci = []
        with self._lock:
            for nome in ("LottoCreato", "FaseCambiata", "StatoCambiato", "GruppoMisure",
                         "TagNfcAssociato", "VerificaAvviata", "EsitoVerifica"):
                for e in getattr(self.c.events, nome).get_logs(from_block=0, argument_filters={"id": id_lotto}):
                    voci.append({"evento": nome, "blocco": e["blockNumber"],
                                 "transazione": e["transactionHash"].hex(), "dati": dict(e["args"])})
        voci.sort(key=lambda v: (v["blocco"], v["evento"]))
        return voci

    def gas_lotto(self, id_lotto):
        return sum(g for _, l, g in self.gas if l == id_lotto)
