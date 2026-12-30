# -*- coding: utf-8 -*-
# Box Choregraphe "Verifica di arrivo" - NAO V6, NAOqi 2.8 (Python 2.7)
#
# Flusso (RF-3.3 - RF-3.8):
#   1. chiede al server se c'e una verifica avviata dal destinatario e riceve una sfida monouso
#   2. modo "qr": legge il QR del sigillo con la telecamera e chiede al destinatario se il
#      sigillo e integro (sensori tattili della testa)
#      modo "nfc": la verifica e stata avviata dal telefono, che ha scansionato il tag (sigillo
#      originale) e su cui il destinatario ha confermato l'integrita: niente QR, niente domande
#   3. invia codice + integrita al server, firmando la richiesta con HMAC-SHA256
#   4. dice a voce l'esito restituito dal server
#
# Nota per VS Code: questo file gira DENTRO Choregraphe (Python 2.7), che fornisce
# da solo GeneratedClass e ALProxy; urllib2 e unicode esistono solo in Python 2.
# Pylance lo analizza come Python 3 e segnala falsi errori: la riga sotto li silenzia.
# pyright: reportMissingImports=false, reportUndefinedVariable=false
import hashlib
import hmac
import json
import time
import urllib2

# ------------------------------------------------------------------
# CONFIGURAZIONE: da adattare
# ------------------------------------------------------------------
IP_PC = "192.168.X.X"          # IP del PC su cui gira server.py
PORTA = 5000
CHIAVE_NAO = "cambia-questa-chiave-farmachain-2026"   # UGUALE a CHIAVE_NAO in server.py
TIMEOUT_QR = 20                # secondi per mostrare il sigillo
TIMEOUT_RISPOSTA = 20          # secondi per toccare la testa


class MyClass(GeneratedClass):
    def __init__(self):
        GeneratedClass.__init__(self)

    def onLoad(self):
        self.tts = ALProxy("ALTextToSpeech")
        self.memory = ALProxy("ALMemory")
        self.barcode = ALProxy("ALBarcodeReader")

    def onUnload(self):
        try:
            self.barcode.unsubscribe("Farmachain")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Voce
    # ------------------------------------------------------------------
    def di(self, testo):
        # il server risponde in JSON: in Python 2 i testi arrivano come unicode,
        # la sintesi vocale li vuole come stringhe UTF-8
        if isinstance(testo, unicode):
            testo = testo.encode("utf-8")
        self.logger.info("NAO dice: %s" % testo)
        self.tts.say(testo)

    # ------------------------------------------------------------------
    # Server
    # ------------------------------------------------------------------
    def chiama(self, percorso, corpo=None):
        """GET se corpo e None, altrimenti POST firmato. Restituisce il JSON di risposta."""
        url = "http://%s:%d%s" % (IP_PC, PORTA, percorso)
        intestazioni = {"Content-Type": "application/json"}
        dati = None
        if corpo is not None:
            dati = json.dumps(corpo)
            # la firma copre i byte esatti inviati: il server la ricalcola con la stessa chiave
            intestazioni["X-Firma"] = hmac.new(CHIAVE_NAO, dati, hashlib.sha256).hexdigest()
        richiesta = urllib2.Request(url, dati, intestazioni)
        try:
            return json.loads(urllib2.urlopen(richiesta, timeout=10).read())
        except urllib2.HTTPError as e:      # il server ha risposto con un errore: leggiamo il motivo
            try:
                return json.loads(e.read())
            except Exception:
                return {"frase": "Errore del server."}

    # ------------------------------------------------------------------
    # Telecamera e sensori (provati nei test 2 e 3)
    # ------------------------------------------------------------------
    def leggi_qr(self, timeout=TIMEOUT_QR):
        self.memory.insertData("BarcodeReader/BarcodeDetected", [])
        self.barcode.subscribe("Farmachain")
        try:
            fine = time.time() + timeout
            while time.time() < fine:
                letti = self.memory.getData("BarcodeReader/BarcodeDetected")
                if letti:
                    return letti[0][0]
                time.sleep(0.2)
            return None
        finally:
            self.barcode.unsubscribe("Farmachain")

    def chiedi_integrita(self, timeout=TIMEOUT_RISPOSTA):
        self.di("Il sigillo è integro? Tocca la parte anteriore della mia testa per sì, "
                "quella posteriore per no.")
        fine = time.time() + timeout
        while time.time() < fine:
            if self.memory.getData("FrontTactilTouched") == 1.0:
                return True
            if self.memory.getData("RearTactilTouched") == 1.0:
                return False
            time.sleep(0.1)
        return None

    # ------------------------------------------------------------------
    # Flusso completo
    # ------------------------------------------------------------------
    def verifica(self):
        # 1. c'e una verifica in attesa?
        try:
            sfida = self.chiama("/api/nao/sfida")
        except Exception as e:
            self.logger.info("Server non raggiungibile: %s" % e)
            self.di("Non riesco a raggiungere il server.")
            return
        if not sfida.get("inAttesa"):
            self.di(sfida.get("frase", "Nessuna verifica in attesa."))
            return

        # 2. identificazione del sigillo
        if sfida.get("modo") == "nfc":
            # il telefono ha gia certificato il tag e il destinatario ha confermato l'integrita
            integro = bool(sfida.get("integro"))
            self.di("Verifico il lotto %s. Sigillo controllato con il telefono: %s." %
                    (sfida["codiceLotto"], "integro" if integro else "manomesso"))
            codice = ""
        else:
            self.di("Verifico il lotto %s. Mostrami il sigillo." % sfida["codiceLotto"])
            codice = self.leggi_qr()
            if not codice:
                self.di("Non riesco a leggere il codice del sigillo. Verifica annullata.")
                return
            self.di("Codice letto.")

            # 3. integrita fisica (RF-3.5: la rileva il destinatario)
            integro = self.chiedi_integrita()
            if integro is None:
                self.di("Non ho ricevuto risposta. Verifica annullata.")
                return

        # 4. invio firmato
        self.di("Controllo il lotto sulla blockchain.")
        try:
            esito = self.chiama("/api/nao/verifica", {
                "lotto": sfida["lotto"],
                "codice": codice,
                "integro": integro,
                "nonce": sfida["nonce"],
            })
        except Exception as e:
            self.logger.info("Errore di rete: %s" % e)
            self.di("Errore di comunicazione con il server.")
            return

        # 5. esito a voce (RF-3.8)
        self.logger.info("Esito: %s" % esito)
        self.di(esito.get("frase", "Risposta non valida dal server."))

    def onInput_onStart(self):
        self.tts.setLanguage("Italian")
        try:
            self.verifica()
        finally:
            self.onStopped()

    def onInput_onStop(self):
        self.onUnload()
        self.onStopped()
