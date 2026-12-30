"""Server Farmachain: unico punto di accesso alla blockchain per interfaccia, NAO e telefono.

Uso:  python server.py
Poi:  http://localhost:5000/api/stato-iniziale   (dal PC)
      http://<IP-del-PC>:5000/...                 (da NAO e dal telefono, sulla stessa rete)
"""
import hashlib
import hmac
import io
import json
import secrets
import socket
import time
from pathlib import Path

import qrcode
from flask import Flask, jsonify, request, send_file, send_from_directory

from blockchain import NOMI_FASE, NOMI_STATO, Rifiutata, decodifica_motivi, impronta_tag_nfc
from sistema import Sistema, normalizza_uid_nfc

# Segreto condiviso con il robot: deve essere UGUALE a CHIAVE_NAO nel box Choregraphe.
# Cambiatelo prima della demo (qualsiasi stringa lunga e casuale).
CHIAVE_NAO = b"NAO"
# File di configurazione con il segreto dei tag NFC: la chiave resta la stessa tra un riavvio
# e l'altro, cosi gli URL gia scritti sui tag restano validi.
FILE_CONFIG_NFC = Path(__file__).parent / "config_nfc.json"
DURATA_SFIDA_SEC = 120


def carica_chiave_nfc(percorso=FILE_CONFIG_NFC):
    """Legge la chiave HMAC dei tag NFC dal file di configurazione.
    Solo se il file non esiste la genera una volta e la salva: ai riavvii successivi si rilegge."""
    if percorso.exists():
        chiave = json.loads(percorso.read_text(encoding="utf-8")).get("chiaveNfc", "")
        if not chiave:
            raise SystemExit(f"{percorso.name}: manca il valore 'chiaveNfc'")
        return chiave.encode("utf-8")
    chiave = secrets.token_hex(32)
    percorso.write_text(json.dumps({"chiaveNfc": chiave}, indent=2) + "\n", encoding="utf-8")
    print(f"Creato {percorso.name} con una nuova chiave NFC: non cancellarlo, o i tag scritti non saranno piu validi.")
    return chiave.encode("utf-8")


# Segreto usato dal server per autenticare i tag NFC MIFARE Classic (HMAC su lotto + UID).
CHIAVE_NFC = carica_chiave_nfc()

CARTELLA_WEB = Path(__file__).parent / "static"
app = Flask(__name__, static_folder=str(CARTELLA_WEB), static_url_path="")
sistema = Sistema()
verifiche_in_attesa = []     # id dei lotti per cui il destinatario ha avviato la verifica
sfide_nao = {}               # nonce -> scadenza (ogni sfida vale una volta sola: anti-replay)
esiti = {}                   # id lotto -> ultimo esito della verifica (per interfaccia e telefono)
verifiche_nfc = {}           # id lotto -> {uid, integro}: verifica avviata dal telefono con il tag NFC
scansioni_nfc = {}           # id lotto -> scansioni del tag (ora, dispositivo, esito)


def ip_rete():
    """IP del PC sulla rete locale: serve per l'URL da scrivere nel tag NFC."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))       # nessun pacchetto inviato: serve solo a scegliere la scheda di rete
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ======================================================================
# Pagine
# ======================================================================
@app.get("/")
def pagina_principale():
    return send_from_directory(CARTELLA_WEB, "index.html")


@app.get("/lotto/<int:id_lotto>")
def pagina_telefono(id_lotto):
    """Pagina aperta dal tag NFC sul telefono (consultazione in sola lettura)."""
    return send_from_directory(CARTELLA_WEB, "telefono.html")


# ======================================================================
# Utilita
# ======================================================================
@app.errorhandler(Rifiutata)
def rifiutata(e):
    # RNF-U3: il messaggio del contratto contiene causa e azione correttiva
    return jsonify({"errore": str(e)}), 400


@app.after_request
def consenti_pagine_locali(risposta):
    # permette alla dashboard aperta come file locale di chiamare le API durante lo sviluppo
    risposta.headers["Access-Control-Allow-Origin"] = "*"
    risposta.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return risposta


def attore():
    """Nella demo l'interfaccia sceglie il ruolo con le schede: ?ruolo=mittente ecc.
    In un sistema reale qui ci sarebbe il login e ogni utente firmerebbe con la propria chiave."""
    ruolo = request.args.get("ruolo") or (request.get_json(silent=True) or {}).get("ruolo")
    if ruolo not in sistema.account:
        raise Rifiutata(f"Ruolo '{ruolo}' sconosciuto: scegline uno tra {', '.join(sistema.account)}")
    return sistema.account[ruolo]


def solo_dal_pc():
    """I comandi demo (anomalia, blackout...) sono accettati solo dal PC della presentazione."""
    if request.remote_addr not in ("127.0.0.1", "::1"):
        raise Rifiutata("Comando demo consentito solo dal PC della presentazione")


def dati_json():
    return request.get_json(force=True, silent=True) or {}


# ======================================================================
# Configurazione e consultazione
# ======================================================================
@app.get("/api/stato-iniziale")
def stato_iniziale():
    from blockchain import DESTINATARIO, TRASPORTATORE
    return jsonify({
        "contratto": sistema.fc.c.address,
        "account": sistema.account,
        "nomi": sistema.nomi,
        "trasportatori": sistema.fc.elenco_utenti(TRASPORTATORE),
        "destinatari": sistema.fc.elenco_utenti(DESTINATARIO),
        "urlRete": f"http://{ip_rete()}:5000",
    })


@app.get("/api/lotti")
def elenco_lotti():
    chi = attore()
    lotti = []
    for id_lotto in sistema.fc.lotti_visibili(chi):
        lotto = sistema.fc.leggi_lotto(sistema.account["gestore"], id_lotto)
        lotti.append({"id": id_lotto, "codiceLotto": lotto["codiceLotto"]})
    return jsonify(lotti)


def calcola_mac_nfc(id_lotto, uid):
    """HMAC-SHA256 che lega il lotto all'UID a 4 byte della scheda MIFARE.
    Usa solo dati stabili (chiave del file di configurazione, id del lotto, UID): niente codice
    del sigillo, blocco, timestamp o indirizzo del contratto, che cambiano a ogni avvio."""
    messaggio = f"{id_lotto}|{uid}".encode("utf-8")
    return hmac.new(CHIAVE_NFC, messaggio, hashlib.sha256).hexdigest()


def url_nfc_lotto(id_lotto, uid):
    mac = calcola_mac_nfc(id_lotto, uid)
    return f"http://{ip_rete()}:5000/lotto/{id_lotto}?uid={uid}&mac={mac}"


def impronta_dispositivo():
    """Riconosce (in modo approssimativo) il telefono che ha scansionato il tag: IP + browser."""
    origine = f"{request.remote_addr}|{request.headers.get('User-Agent', '')}"
    return hashlib.sha256(origine.encode()).hexdigest()[:10]


def riepilogo_scansioni(id_lotto):
    voci = scansioni_nfc.get(id_lotto, [])
    return {"numero": len(voci),
            "dispositivi": len({v["dispositivo"] for v in voci}),
            "rifiutate": sum(1 for v in voci if v["esito"] == "non_autentico"),
            "prima": voci[0]["ora"] if voci else None,
            "ultima": voci[-1]["ora"] if voci else None}


def certifica_sigillo_nfc(id_lotto, uid, mac):
    """Certificato di originalita del sigillo letto dal tag NFC da un telefono qualsiasi.

    Controlli, in ordine:
    1. sulla blockchain c'e un tag NFC associato al lotto (associazione definitiva del gestore);
    2. l'UID scritto nel tag ha la stessa impronta registrata sulla blockchain;
    3. il MAC dell'URL e valido: l'URL l'ha emesso il server e non e stato alterato;
    4. il sigillo non e gia stato chiuso dalla verifica di arrivo, ne segnalato come manomesso.
    esito: "autentico", "attenzione" (tag originale ma sigillo chiuso/manomesso),
           "non_autentico", "non_verificato" (pagina aperta senza il tag).
    """
    tag = sistema.fc.tag_nfc(id_lotto)
    cert = {"presente": uid is not None or mac is not None, "registrato": tag is not None,
            "uid": None, "blockchain": None, "scansioni": riepilogo_scansioni(id_lotto)}
    if tag:
        cert["blockchain"] = {"blocco": tag["blocco"], "transazione": tag["transazione"],
                              "quando": tag["quando"], "impronta": "0x" + bytes(tag["impronta"]).hex()}

    def esito(tipo, messaggio):
        cert.update(esito=tipo, messaggio=messaggio,
                    autentico={"autentico": True, "attenzione": True, "non_autentico": False}.get(tipo))
        return cert

    if not cert["presente"]:
        return esito("non_verificato", "Avvicina il telefono al tag NFC del sigillo per verificarne l'originalità.")
    if not uid or not mac:
        return esito("non_autentico", "Il tag non contiene i dati di un sigillo Farmachain.")
    try:
        cert["uid"] = normalizza_uid_nfc(uid)
    except Rifiutata:
        return esito("non_autentico", "Il tag contiene un UID non valido.")
    if tag is None:
        return esito("non_autentico", "Nessun tag NFC registrato sulla blockchain per questo lotto.")
    if bytes(impronta_tag_nfc(cert["uid"])) != bytes(tag["impronta"]):
        return esito("non_autentico", "Il tag non è quello registrato sulla blockchain per questo lotto: "
                                      "sigillo non originale.")
    mac_atteso = calcola_mac_nfc(id_lotto, cert["uid"])
    if not hmac.compare_digest(str(mac).lower(), mac_atteso):
        return esito("non_autentico", "Firma del tag non valida: tag riscritto o URL alterato.")
    verifica = sistema.fc.esito_verifica(id_lotto)
    if verifica and verifica[1] & 16:                     # MOTIVO_SIGILLO_MANOMESSO
        return esito("attenzione", "Tag originale, ma alla verifica di arrivo il sigillo è risultato manomesso.")
    if verifica:
        return esito("attenzione", "Tag originale, ma il sigillo è già stato verificato all'arrivo: "
                                   "è chiuso e non vale per un nuovo controllo.")
    return esito("autentico", "Sigillo originale: il tag è quello registrato sulla blockchain "
                              "e il suo contenuto è firmato dal sistema.")


@app.post("/api/lotti/<int:id_lotto>/scansione-nfc")
def scansione_nfc(id_lotto):
    """Chiamata dalla pagina del telefono una volta per ogni scansione del tag.
    Aperta a qualsiasi telefono sulla LAN: non serve un ruolo, restituisce solo il certificato."""
    lotto = sistema.fc.leggi_lotto(sistema.account["gestore"], id_lotto)   # lotto inesistente -> errore
    d = dati_json()
    cert = certifica_sigillo_nfc(id_lotto, d.get("uid"), d.get("mac"))
    if cert["presente"]:
        scansioni_nfc.setdefault(id_lotto, []).append(
            {"ora": time.time(), "dispositivo": impronta_dispositivo(), "esito": cert["esito"]})
        cert["scansioni"] = riepilogo_scansioni(id_lotto)
    cert.update(lotto=id_lotto, codiceLotto=lotto["codiceLotto"], farmaco=lotto["farmaco"], fase=lotto["fase"])
    return jsonify(cert)


@app.get("/api/lotti/<int:id_lotto>")
def dettaglio_lotto(id_lotto):
    chi = attore()
    vista = sistema.vista_lotto(chi, id_lotto)
    vista["storico"] = [voce_storico(v) for v in sistema.fc.storico(id_lotto)]
    vista["verificaInAttesa"] = id_lotto in verifiche_in_attesa
    vista["verificaNfc"] = id_lotto in verifiche_nfc
    vista["integritaNfc"] = verifiche_nfc[id_lotto]["integro"] if id_lotto in verifiche_nfc else None
    vista["verifica"] = esiti.get(id_lotto)
    vista["nfc"] = certifica_sigillo_nfc(id_lotto, request.args.get("uid"), request.args.get("mac"))
    if chi == sistema.account["gestore"]:
        uid_reg = sistema.uid_nfc_del_lotto(id_lotto)
        vista["uidNfc"] = uid_reg
        vista["urlNfc"] = url_nfc_lotto(id_lotto, uid_reg) if uid_reg else None
    return jsonify(vista)


def voce_storico(v):
    """Traduce un evento della blockchain in una riga leggibile dello storico (RF-4.5)."""
    d, e = v["dati"], v["evento"]
    nome = lambda indirizzo: sistema.nomi.get(indirizzo, indirizzo)
    if e == "LottoCreato":
        evento, attore = "Registrazione lotto", nome(d["mittente"])
        dettaglio = f"Lotto {d['codiceLotto']}: sigillo e sensore assegnati dal sistema"
    elif e == "FaseCambiata":
        nuova = NOMI_FASE[d["a"]]
        evento = {"Trasporto": "Presa in carico", "Consegnato": "Consegna",
                  "Verificato": "Chiusura verifica"}.get(nuova, "Cambio fase")
        attore, dettaglio = nome(d["attore"]), f"Fase {NOMI_FASE[d['da']]} → {nuova}"
    elif e == "StatoCambiato":
        evento, attore = "Cambio stato", nome(d["attore"])
        dettaglio = f"{NOMI_STATO[d['da']]} → {NOMI_STATO[d['a']]}: {d['motivo']}"
    elif e == "GruppoMisure":
        evento, attore = "Gruppo misure", "Gateway IoT"
        dettaglio = f"{d['nMisure']} misure firmate, impronta {d['hashMisure'].hex()[:12]}…"
        if d["escursioneSec"]:
            dettaglio += f", escursione più lunga {d['escursioneSec'] // 60} min"
    elif e == "TagNfcAssociato":
        evento, attore = "Associazione tag NFC", nome(d["gestore"])
        dettaglio = f"Impronta del tag del sigillo registrata ({d['impronta'].hex()[:12]}…), associazione definitiva"
    elif e == "VerificaAvviata":
        evento, attore, dettaglio = "Avvio verifica", nome(d["destinatario"]), "In attesa del robot NAO"
    else:   # EsitoVerifica
        motivi = decodifica_motivi(d["motivi"])
        evento, attore = "Verifica di arrivo", nome(d["robot"])
        dettaglio = "Esito positivo" if d["positivo"] else "Esito negativo: " + "; ".join(motivi)
    return {"ora": d["quando"], "evento": evento, "attore": attore, "dettaglio": dettaglio,
            "blocco": v["blocco"], "hash": v["transazione"]}


@app.get("/api/gas")
def riepilogo_gas():
    per_op = {}
    for op, _, g in sistema.fc.gas:
        per_op.setdefault(op, []).append(g)
    return jsonify({
        "contratto": sistema.fc.c.address,
        "numeroBlocco": sistema.fc.w3.eth.block_number,
        "operazioni": {op: {"volte": len(v), "media": sum(v) // len(v), "totale": sum(v)}
                       for op, v in per_op.items()},
    })


# ======================================================================
# Gestore
# ======================================================================
@app.get("/api/dispositivi")
def dispositivi():
    if attore() != sistema.account["gestore"]:
        raise Rifiutata("Operazione non consentita al tuo ruolo (RF-4.2)")
    fc, g = sistema.fc, sistema.account["gestore"]
    sensori = [{"id": s.nome, "indirizzo": ind, "lotto": fc.leggi(g, "lottoDelSensore", ind) or None}
               for ind, s in sistema.sensori.items()]
    sigilli = [{"codice": codice, "lotto": fc.leggi(g, "lottoDelSigillo", h) or None}
               for h, codice in sistema.codici_sigillo.items()]
    return jsonify({"sensori": sensori, "sigilli": sigilli})


@app.post("/api/sensori")
def nuovo_sensore():
    if attore() != sistema.account["gestore"]:
        raise Rifiutata("Operazione non consentita al tuo ruolo (RF-4.2)")
    return jsonify({"sensore": sistema.nuovo_sensore()})


@app.post("/api/sigilli")
def nuovo_sigillo():
    if attore() != sistema.account["gestore"]:
        raise Rifiutata("Operazione non consentita al tuo ruolo (RF-4.2)")
    return jsonify({"sigillo": sistema.nuovo_sigillo()})


@app.get("/api/sigilli/<codice>/qr.png")
def qr_sigillo(codice):
    """QR da stampare e attaccare al sigillo fisico: lo legge NAO."""
    if codice not in sistema.codici_sigillo.values():
        raise Rifiutata("Sigillo sconosciuto")
    immagine = qrcode.make(codice, box_size=20, border=4)
    buffer = io.BytesIO()
    immagine.save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png", download_name=f"{codice}.png")


@app.get("/api/lotti/<int:id_lotto>/qr-sigillo")
def qr_sigillo_del_lotto(id_lotto):
    if attore() != sistema.account["gestore"]:
        raise Rifiutata("Operazione non consentita al tuo ruolo (RF-4.2)")
    return qr_sigillo(sistema.codice_sigillo_del_lotto(id_lotto))


@app.post("/api/lotti/<int:id_lotto>/nfc")
def associa_tag_nfc(id_lotto):
    """Associa l'UID a 4 byte della MIFARE Classic 1K al lotto e restituisce l'URL con MAC."""
    if attore() != sistema.account["gestore"]:
        raise Rifiutata("Operazione non consentita al tuo ruolo (RF-4.2)")
    d = dati_json()
    uid_norm = sistema.registra_uid_nfc(id_lotto, d.get("uid", ""))
    mac = calcola_mac_nfc(id_lotto, uid_norm)
    return jsonify({"ok": True, "uid": uid_norm, "mac": mac, "url": url_nfc_lotto(id_lotto, uid_norm)})


# ======================================================================
# Ciclo di vita del lotto
# ======================================================================
@app.post("/api/lotti")
def crea_lotto():
    d = dati_json()
    try:
        dati = {
            "codiceLotto": str(d.get("codiceLotto", "")).strip(),
            "farmaco": str(d.get("farmaco", "")).strip(),
            "quantita": int(d["quantita"]),
            "trasportatore": d["trasportatore"],
            "destinatario": d["destinatario"],
            "tMinDecimi": round(float(d["tMin"]) * 10),
            "tMaxDecimi": round(float(d["tMax"]) * 10),
            "durataMaxMin": int(d["durataMax"]),
        }
    except (KeyError, ValueError, TypeError):
        raise Rifiutata("Dati del lotto mancanti o non numerici: compila tutti i campi")
    return jsonify({"id": sistema.crea_lotto(dati, attore())})


@app.post("/api/lotti/<int:id_lotto>/prendi-in-carico")
def prendi_in_carico(id_lotto):
    sistema.prendi_in_carico(id_lotto, attore())
    return jsonify({"ok": True})


@app.post("/api/lotti/<int:id_lotto>/consegna")
def consegna(id_lotto):
    sistema.consegna(id_lotto, attore())
    return jsonify({"ok": True})


@app.post("/api/lotti/<int:id_lotto>/avvia-verifica")
def avvia_verifica(id_lotto):
    sistema.avvia_verifica(id_lotto, attore())       # RF-3.1: solo il destinatario
    metti_in_attesa(id_lotto)
    return jsonify({"ok": True, "messaggio": "Verifica avviata: avvicina il lotto al robot NAO"})


@app.post("/api/lotti/<int:id_lotto>/avvia-verifica-nfc")
def avvia_verifica_nfc(id_lotto):
    """Controllo del sigillo dal telefono, poi verifica di arrivo con NAO.
    1. il telefono scansiona il tag: il server certifica che il sigillo e originale;
    2. il destinatario guarda il sigillo e conferma sul telefono se e integro (RF-3.5);
    3. la verifica parte: NAO non legge il QR e non chiede l'integrita, usa quella confermata qui."""
    d = dati_json()
    if not isinstance(d.get("integro"), bool):
        raise Rifiutata("Indica se il sigillo è integro o manomesso prima di avviare la verifica")
    nfc = certifica_sigillo_nfc(id_lotto, d.get("uid"), d.get("mac"))
    if nfc["esito"] != "autentico":
        raise Rifiutata(f"Sigillo NFC non autentico, verifica non avviata: {nfc['messaggio']}")
    sistema.avvia_verifica(id_lotto, attore())       # RF-3.1: solo il destinatario
    metti_in_attesa(id_lotto, uid_nfc=nfc["uid"], integro=d["integro"])
    stato = "integro" if d["integro"] else "manomesso"
    return jsonify({"ok": True, "integro": d["integro"],
                    "messaggio": f"Sigillo originale, confermato {stato}: verifica avviata. "
                                 "Avvia il comportamento su NAO."})


def metti_in_attesa(id_lotto, uid_nfc=None, integro=None):
    if id_lotto in verifiche_in_attesa:
        verifiche_in_attesa.remove(id_lotto)
    verifiche_in_attesa.append(id_lotto)
    verifiche_nfc.pop(id_lotto, None)
    if uid_nfc:
        verifiche_nfc[id_lotto] = {"uid": uid_nfc, "integro": bool(integro)}


def codice_da_nfc(id_lotto):
    """Verifica avviata dal tag NFC: il codice del sigillo e quello legato al tag (UID + MAC
    gia controllati). Se nel frattempo il tag registrato e cambiato, il codice non vale."""
    uid = verifiche_nfc.get(id_lotto, {}).get("uid")
    if uid is None or uid != sistema.uid_nfc_del_lotto(id_lotto):
        return "NFC-NON-VALIDO"
    return sistema.codice_sigillo_del_lotto(id_lotto)


def chiudi_attesa(id_lotto):
    if id_lotto in verifiche_in_attesa:
        verifiche_in_attesa.remove(id_lotto)
    verifiche_nfc.pop(id_lotto, None)


@app.post("/api/lotti/<int:id_lotto>/verifica-manuale")
def verifica_manuale(id_lotto):
    """Riserva per la demo se il robot non risponde: stessa transazione, eseguita dal PC
    con l'account del robot."""
    solo_dal_pc()
    d = dati_json()
    integro = bool(d.get("sigilloIntegro", True))
    if id_lotto in verifiche_nfc and not d.get("codiceLetto"):
        codice = codice_da_nfc(id_lotto)
        integro = verifiche_nfc[id_lotto]["integro"]          # confermata dal telefono
    else:
        codice = d.get("codiceLetto") or sistema.codice_sigillo_del_lotto(id_lotto)
    esito = sistema.verifica_nao(id_lotto, codice, integro)
    chiudi_attesa(id_lotto)
    return jsonify(registra_esito(id_lotto, esito, "simulata"))


# ======================================================================
# Comandi demo del gestore (solo dal PC)
# ======================================================================
@app.post("/api/lotti/<int:id_lotto>/anomalia")
def anomalia(id_lotto):
    solo_dal_pc()
    return jsonify({"anomalia": sistema.commuta_anomalia(id_lotto)})


@app.post("/api/lotti/<int:id_lotto>/blackout")
def blackout(id_lotto):
    solo_dal_pc()
    sistema.blackout(id_lotto)
    return jsonify({"ok": True})


@app.post("/api/lotti/<int:id_lotto>/guasto")
def guasto(id_lotto):
    solo_dal_pc()
    sistema.guasto(id_lotto)
    return jsonify({"ok": True})


@app.post("/api/lotti/<int:id_lotto>/misura-contraffatta")
def misura_contraffatta(id_lotto):
    solo_dal_pc()
    accettata = sistema.misura_contraffatta(id_lotto)
    return jsonify({"accettata": accettata,
                    "messaggio": "Misura con firma non valida scartata dal gateway (RNF-S2)"
                    if not accettata else "ATTENZIONE: misura contraffatta accettata"})


# ======================================================================
# Robot NAO
# ======================================================================
def registra_esito(id_lotto, esito, fonte):
    """La frase che NAO dice a voce (RF-3.8, RNF-U4): la compone il server, cosi il robot
    deve solo leggerla. Contiene il nuovo stato del lotto e la motivazione."""
    frase, motivazioni = sistema.spiega_esito(id_lotto, esito)
    esiti[id_lotto] = dict(esito, frase=frase, motivazioni=motivazioni, fonte=fonte, ora=time.time())
    return esiti[id_lotto]


@app.get("/api/nao/sfida")
def nao_sfida():
    """Primo passo del robot: chiede se c'e una verifica in attesa e riceve una sfida
    (numero casuale monouso) da includere nella richiesta firmata."""
    adesso = time.time()
    for n in [n for n, scad in sfide_nao.items() if scad < adesso]:
        del sfide_nao[n]
    if not verifiche_in_attesa:
        return jsonify({"inAttesa": False,
                        "frase": "Nessuna verifica in attesa. Il destinatario deve prima avviarla."})
    id_lotto = verifiche_in_attesa[-1]
    nonce = secrets.token_hex(16)
    sfide_nao[nonce] = adesso + DURATA_SFIDA_SEC
    codice_lotto = sistema.fc.leggi_lotto(sistema.account["robot"], id_lotto)["codiceLotto"]
    # modo "nfc": sigillo gia certificato dal tag e integrita gia confermata dal telefono:
    # NAO non legge il QR e non fa domande
    risposta = {"inAttesa": True, "lotto": id_lotto, "codiceLotto": codice_lotto, "nonce": nonce,
                "modo": "nfc" if id_lotto in verifiche_nfc else "qr"}
    if id_lotto in verifiche_nfc:
        risposta["integro"] = verifiche_nfc[id_lotto]["integro"]
    return jsonify(risposta)


@app.post("/api/nao/verifica")
def nao_verifica():
    corpo = request.get_data()          # firma calcolata sui byte esatti inviati dal robot
    firma = request.headers.get("X-Firma", "")
    attesa = hmac.new(CHIAVE_NAO, corpo, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(firma, attesa):
        return jsonify({"errore": "Firma della richiesta non valida: richiesta rifiutata",
                        "frase": "Errore di autenticazione con il server."}), 401

    d = dati_json()
    nonce = d.get("nonce", "")
    if sfide_nao.pop(nonce, 0) < time.time():     # sfida sconosciuta, scaduta o gia usata
        return jsonify({"errore": "Sfida non valida o gia usata (replay)",
                        "frase": "Richiesta scaduta. Riprova."}), 401

    id_lotto = int(d.get("lotto", 0))
    if id_lotto not in verifiche_in_attesa:
        raise Rifiutata("Nessuna verifica in attesa per questo lotto")
    if id_lotto in verifiche_nfc:      # sigillo e integrita gia controllati dal telefono
        codice, integro = codice_da_nfc(id_lotto), verifiche_nfc[id_lotto]["integro"]
    else:
        codice, integro = str(d.get("codice", "")), bool(d.get("integro"))
    try:
        esito = sistema.verifica_nao(id_lotto, codice, integro)
    except Rifiutata as e:
        return jsonify({"errore": str(e), "frase": "Verifica non riuscita: " + str(e)}), 400
    chiudi_attesa(id_lotto)
    return jsonify(dict(registra_esito(id_lotto, esito, "NAO"), lotto=id_lotto))


if __name__ == "__main__":
    print("Contratto:", sistema.fc.c.address)
    print("Sigilli registrati:", ", ".join(sistema.codici_sigillo.values()))
    print("Interfaccia:  http://localhost:5000")
    print(f"Rete locale:  {'http://' + ip_rete() + ':5000'}  (NAO, telefono, tag NFC)")
    # host 0.0.0.0: raggiungibile da NAO e dal telefono sulla stessa rete
    app.run(host="0.0.0.0", port=5000, threaded=True)
