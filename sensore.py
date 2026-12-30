"""Simulazione del mondo fisico: sensore IoT nel lotto + gateway verso la blockchain.

Traduzione di sensore.js con due differenze:
- il sensore firma ogni misura con una chiave ECDSA (come un conto Ethereum):
  il contratto conosce solo l'indirizzo pubblico, la chiave privata resta nel sensore;
- il gateway invia le misure a gruppi di 30 minuti (RF-2.3), ma anticipa l'invio
  appena un'escursione supera la durata massima (RNF-P1: entro 10 minuti).
"""
import json
import random
import threading
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

MINUTI_PER_MISURA = 5          # ogni misura rappresenta 5 minuti reali (RF-2.1)
SECONDI_DEMO_PER_MISURA = 3    # nella demo arriva una misura ogni 3 secondi
MISURE_PER_GRUPPO = 6          # 6 misure x 5 minuti = un gruppo ogni 30 minuti (RF-2.3)
MISURE_BLACKOUT = 6            # misure salvate in locale durante un blackout
MISURE_GUASTO = 6              # misure perse durante un guasto del sensore (RF-2.10)


# ======================================================================
# SENSORE
# ======================================================================
class SensoreSimulato:
    def __init__(self, nome):
        self.nome = nome
        # chiave fissa ricavata dal nome: cosi l'indirizzo e lo stesso a ogni avvio
        self._account = Account.from_key(Web3.keccak(text=f"farmachain-{nome}"))
        self.indirizzo = self._account.address      # e questo che si registra sul contratto
        self.anomalia = False                        # attivata dal gestore
        self._direzione = None
        self._ultimo = None

    def genera_valore_decimi(self, t_min, t_max):
        centro = (t_min + t_max) / 2
        ampiezza = (t_max - t_min) / 2

        if self.anomalia:
            # la direzione si sceglie alla prima misura anomala e resta per tutta l'escursione
            if self._direzione is None:
                self._direzione = random.choice(["sopra", "sotto"])
            scarto = random.uniform(10, 50)          # tra 1 e 5 °C oltre la soglia
            self._ultimo = t_max + scarto if self._direzione == "sopra" else t_min - scarto
            return round(self._ultimo)

        self._direzione = None
        # funzionamento normale: piccola passeggiata casuale dentro l'intervallo
        base = self._ultimo
        if base is None or base < t_min or base > t_max:
            base = centro
        valore = base + random.uniform(-0.25, 0.25) * ampiezza
        valore = min(centro + 0.7 * ampiezza, max(centro - 0.7 * ampiezza, valore))
        self._ultimo = valore
        return round(valore)

    def misura(self, ts, t_min, t_max):
        valore = self.genera_valore_decimi(t_min, t_max)
        messaggio = encode_defunct(text=f"{self.indirizzo}|{valore}|{ts}")
        firma = self._account.sign_message(messaggio).signature.hex()     # RNF-S1
        return {"sensore": self.indirizzo, "valoreDecimi": valore, "ts": ts, "firma": firma}


def firma_valida(misura, sensore_atteso):
    """RNF-S2: la firma deve corrispondere al sensore associato al lotto."""
    if misura["sensore"] != sensore_atteso:
        return False
    try:
        messaggio = encode_defunct(text=f"{misura['sensore']}|{misura['valoreDecimi']}|{misura['ts']}")
        return Account.recover_message(messaggio, signature=misura["firma"]) == sensore_atteso
    except Exception:
        return False


def calcola_escursioni(misure, t_min, t_max):
    """Sequenze consecutive di misure fuori intervallo, per l'interfaccia (come in blockchain.js)."""
    centro = (t_min + t_max) / 2
    escursioni, corrente = [], None
    for m in sorted(misure, key=lambda x: x["ts"]):
        v = m["valoreDecimi"]
        if v < t_min or v > t_max:
            if corrente is None:
                corrente = {"inizio": m["ts"], "fine": m["ts"], "picco": v, "inCorso": True}
            corrente["fine"] = m["ts"]
            if abs(v - centro) > abs(corrente["picco"] - centro):
                corrente["picco"] = v
        elif corrente is not None:
            corrente["fine"] = m["ts"]           # finisce quando la temperatura rientra
            corrente["inCorso"] = False
            escursioni.append(corrente)
            corrente = None
    if corrente is not None:
        escursioni.append(corrente)
    for e in escursioni:
        e["durataMin"] = (e["fine"] - e["inizio"]) // 60
    return escursioni


# ======================================================================
# GATEWAY (l'oracolo tra sensore e blockchain)
# ======================================================================
class Gateway:
    def __init__(self, fc, indirizzo_gateway, id_lotto, sensore, sensore_registrato,
                 t_min, t_max, durata_max_min, secondi_per_misura=SECONDI_DEMO_PER_MISURA):
        self.fc = fc
        self.indirizzo = indirizzo_gateway
        self.id_lotto = id_lotto
        self.sensore = sensore                       # il dispositivo fisico nella cassa
        self.sensore_registrato = sensore_registrato # l'indirizzo associato al lotto sul contratto
        self.t_min, self.t_max = t_min, t_max
        self.durata_max_sec = durata_max_min * 60
        self.secondi_per_misura = secondi_per_misura

        self.inizio = int(time.time())               # orologio simulato del sensore
        self.numero_misura = 0
        self.misure = []          # tutte le misure accettate (archivio fuori catena)
        self.in_attesa = []       # misure accettate non ancora inviate in un gruppo
        self.buffer = []          # misure salvate nel sensore durante il blackout (RF-2.8)
        self.offline_rimanenti = 0
        self.guasto_rimanenti = 0  # misure che il sensore guasto non effettua (perse)
        self._dopo_guasto = False
        self.guasti = 0           # eventi generati dai pulsanti: servono a NAO per il motivo
        self.interruzioni = 0
        self.rifiutate = 0        # misure scartate per firma non valida
        self.gruppi_inviati = 0
        self.ultimo_cambio_stato = None
        self.errore = None

        self._inizio_fuori = None
        self._escursione_max = 0
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    @property
    def attivo(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def offline(self):
        return self.offline_rimanenti > 0

    @property
    def guasto(self):
        return self.guasto_rimanenti > 0

    def avvia(self):
        self._thread = threading.Thread(target=self._ciclo, daemon=True)
        self._thread.start()

    def ferma(self):
        """Ferma il monitoraggio e invia quello che resta (prima della consegna)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        with self._lock:
            self.offline_rimanenti = 0
            self.guasto_rimanenti = 0
            self._recupera_buffer()
            self._invia_gruppo()

    def interrompi_trasmissione(self, numero=MISURE_BLACKOUT):
        """Comando del gestore: le prossime N misure restano nel sensore."""
        with self._lock:
            self.offline_rimanenti = numero
            self.interruzioni += 1

    def simula_guasto(self, numero=MISURE_GUASTO):
        """Comando del gestore: il sensore smette di misurare per N misure.
        A differenza del blackout le misure non esistono: il buco resta (RF-2.10)."""
        with self._lock:
            self.guasto_rimanenti = numero
            self.guasti += 1

    def inietta_misura_contraffatta(self):
        """Per la demo: una misura con firma non valida deve essere scartata (RNF-S2)."""
        with self._lock:
            falsa = {"sensore": self.sensore_registrato, "valoreDecimi": self.t_min + 5,
                     "ts": self.inizio + self.numero_misura * MINUTI_PER_MISURA * 60 + 1,
                     "firma": "0x" + "ab" * 65}
            return self._ricevi(falsa)

    # ------------------------------------------------------------------
    def _ciclo(self):
        while not self._stop.wait(self.secondi_per_misura):
            try:
                self.tick()
            except Exception as e:                 # es. il contratto rifiuta: il gateway si ferma
                self.errore = str(e)
                self._stop.set()

    def tick(self):
        with self._lock:
            ts = self.inizio + self.numero_misura * MINUTI_PER_MISURA * 60
            self.numero_misura += 1

            if self.guasto_rimanenti > 0:           # sensore guasto: il tempo passa, nessuna misura
                self.guasto_rimanenti -= 1
                self._dopo_guasto = True
                return

            misura = self.sensore.misura(ts, self.t_min, self.t_max)

            if self.offline_rimanenti > 0:          # nessuna connessione: resta nel sensore
                self.buffer.append(misura)
                self.offline_rimanenti -= 1
                return

            self._recupera_buffer()                 # prima le misure salvate, in ordine (RF-2.9)
            self._ricevi(misura)

            superata = self._escursione_max > self.durata_max_sec
            # al ritorno dal guasto il gruppo parte subito: il contratto vede il buco
            if (len(self.in_attesa) >= MISURE_PER_GRUPPO or self._dopo_guasto
                    or (superata and self.ultimo_cambio_stato is None)):
                self._dopo_guasto = False
                self._invia_gruppo()

    def _recupera_buffer(self):
        for m in self.buffer:
            self._ricevi(m, offline=True)
        self.buffer = []

    def _ricevi(self, misura, offline=False):
        if not firma_valida(misura, self.sensore_registrato):
            self.rifiutate += 1
            return False
        ts, v = misura["ts"], misura["valoreDecimi"]
        fuori = v < self.t_min or v > self.t_max
        if fuori:
            if self._inizio_fuori is None:
                self._inizio_fuori = ts
            durata = ts - self._inizio_fuori
        else:
            durata = ts - self._inizio_fuori if self._inizio_fuori is not None else 0
            self._inizio_fuori = None
        self._escursione_max = max(self._escursione_max, durata)
        registrata = dict(misura, offline=offline)
        self.misure.append(registrata)
        self.in_attesa.append(registrata)
        return True

    def _invia_gruppo(self):
        if not self.in_attesa:
            return
        gruppo = sorted(self.in_attesa, key=lambda m: m["ts"])
        # impronta del gruppo: chi ha le misure originali puo ricalcolarla e confrontarla
        contenuto = json.dumps([[m["ts"], m["valoreDecimi"], m["firma"]] for m in gruppo])
        hash_misure = Web3.keccak(text=contenuto)
        buco_max = max((b["ts"] - a["ts"] for a, b in zip(gruppo, gruppo[1:])), default=0)
        motivo = self.fc.invia_gruppo(self.indirizzo, self.id_lotto, hash_misure, len(gruppo),
                                      gruppo[0]["ts"], gruppo[-1]["ts"], int(self._escursione_max), buco_max)
        self.in_attesa = []
        self.gruppi_inviati += 1
        if motivo:
            self.ultimo_cambio_stato = motivo
