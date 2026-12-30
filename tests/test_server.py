"""Test del server: flusso completo con NAO simulato, firma, anti-replay, permessi.

Uso:  python -m pytest -v
"""
import hashlib
import hmac
import itertools
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import server  # noqa: E402

server.sistema.secondi_per_misura = 0.02     # trasporto veloce nei test
_contatore = itertools.count(1)


@pytest.fixture
def client():
    return server.app.test_client()


def firma(corpo: bytes, chiave=server.CHIAVE_NAO):
    return hmac.new(chiave, corpo, hashlib.sha256).hexdigest()


def nuovo_lotto(client):
    """Crea un lotto, lo trasporta per qualche misura e lo consegna. Restituisce l'id."""
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sigilli"]):
        client.post("/api/sigilli?ruolo=gestore")
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sensori"]):
        client.post("/api/sensori?ruolo=gestore")
    stato = client.get("/api/stato-iniziale").json
    r = client.post("/api/lotti?ruolo=mittente", json={
        "codiceLotto": f"LOTTO-T{next(_contatore):03d}", "farmaco": "Vaccino", "quantita": 10,
        "trasportatore": stato["trasportatori"][0], "destinatario": stato["destinatari"][0],
        "tMin": 2, "tMax": 8, "durataMax": 20})
    assert r.status_code == 200, r.json
    id_lotto = r.json["id"]
    assert client.post(f"/api/lotti/{id_lotto}/prendi-in-carico?ruolo=trasportatore").status_code == 200
    time.sleep(0.2)
    assert client.post(f"/api/lotti/{id_lotto}/consegna?ruolo=trasportatore").status_code == 200
    return id_lotto


def nao(client, codice, integro=True, chiave=server.CHIAVE_NAO, nonce=None):
    """Fa quello che fa il box Choregraphe: sfida + richiesta firmata."""
    sfida = client.get("/api/nao/sfida").json
    if not sfida["inAttesa"]:
        return sfida, None
    corpo = json.dumps({"lotto": sfida["lotto"], "codice": codice, "integro": integro,
                        "nonce": nonce or sfida["nonce"]}).encode()
    r = client.post("/api/nao/verifica", data=corpo, headers={"X-Firma": firma(corpo, chiave),
                                                               "Content-Type": "application/json"})
    return sfida, r


def test_flusso_completo_nao(client):
    id_lotto = nuovo_lotto(client)
    codice = server.sistema.codice_sigillo_del_lotto(id_lotto)
    assert client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario").status_code == 200
    _, r = nao(client, codice)
    assert r.status_code == 200 and r.json["positivo"]
    assert r.json["frase"] == "Verifica completata. Il lotto passa allo stato Arrivo ed è utilizzabile."
    assert client.get(f"/api/lotti/{id_lotto}?ruolo=destinatario").json["stato"] == "Arrivo"


def test_nao_senza_verifica_avviata(client):
    server.verifiche_in_attesa.clear()
    sfida, _ = nao(client, "SIG-X")
    assert not sfida["inAttesa"] and "Nessuna verifica" in sfida["frase"]


def test_codice_sbagliato_frase_negativa(client):
    id_lotto = nuovo_lotto(client)
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, "SIG-FALSO")
    assert not r.json["positivo"] and "codice del sigillo" in r.json["frase"]


def test_firma_sbagliata_rifiutata(client):
    id_lotto = nuovo_lotto(client)
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto), chiave=b"chiave-sbagliata")
    assert r.status_code == 401
    # la verifica resta in attesa: il robot vero puo ancora farla
    _, r = nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto))
    assert r.json["positivo"]


def test_sfida_riusata_rifiutata(client):
    id_lotto = nuovo_lotto(client)
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, "SIG-X", nonce="sfida-inventata")
    assert r.status_code == 401 and "replay" in r.json["errore"]


def test_solo_destinatario_avvia(client):
    id_lotto = nuovo_lotto(client)
    r = client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=mittente")
    assert r.status_code == 400 and "RF-3.1" in r.json["errore"]


def test_trasportatore_non_vede_stato(client):
    id_lotto = nuovo_lotto(client)
    assert client.get(f"/api/lotti/{id_lotto}?ruolo=trasportatore").json["stato"] is None


def test_comandi_demo_solo_dal_pc(client):
    r = client.post("/api/lotti/1/anomalia", environ_overrides={"REMOTE_ADDR": "192.168.1.50"})
    assert r.status_code == 400 and "solo dal PC" in r.json["errore"]


def test_qr_del_sigillo(client):
    codice = client.post("/api/sigilli?ruolo=gestore").json["sigillo"]
    r = client.get(f"/api/sigilli/{codice}/qr.png")
    assert r.status_code == 200 and r.data[:4] == b"\x89PNG"


def test_errore_con_causa(client):                                  # RNF-U3
    r = client.post("/api/lotti?ruolo=mittente", json={"codiceLotto": "X"})
    assert r.status_code == 400 and "compila tutti i campi" in r.json["errore"]


def test_pagine_servite(client):
    assert client.get("/").status_code == 200
    assert client.get("/js/app.js").status_code == 200
    assert client.get("/lotto/1").status_code == 200


def test_guasto_con_misure_contraffatte(client):
    """Durante il guasto un attaccante prova a riempire il buco con misure false:
    il gateway le scarta (RNF-S2), il buco resta e il lotto passa a Da controllare (RF-2.10)."""
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sigilli"]):
        client.post("/api/sigilli?ruolo=gestore")
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sensori"]):
        client.post("/api/sensori?ruolo=gestore")
    stato = client.get("/api/stato-iniziale").json
    id_lotto = client.post("/api/lotti?ruolo=mittente", json={
        "codiceLotto": f"LOTTO-T{next(_contatore):03d}", "farmaco": "Vaccino", "quantita": 10,
        "trasportatore": stato["trasportatori"][0], "destinatario": stato["destinatari"][0],
        "tMin": 2, "tMax": 8, "durataMax": 60}).json["id"]
    assert client.post(f"/api/lotti/{id_lotto}/prendi-in-carico?ruolo=trasportatore").status_code == 200
    gw = server.sistema.gateways[id_lotto]
    gw.secondi_per_misura = 0.5               # guasto di ~3 s: il tempo di inviare le misure false
    while not gw.misure:
        time.sleep(0.02)

    assert client.post(f"/api/lotti/{id_lotto}/guasto").status_code == 200
    r = client.post(f"/api/lotti/{id_lotto}/guasto")                  # un solo guasto alla volta
    assert r.status_code == 400
    for _ in range(3):
        r = client.post(f"/api/lotti/{id_lotto}/misura-contraffatta")
        assert r.status_code == 200 and not r.json["accettata"]
    assert gw.guasto                          # le misure false sono arrivate durante il guasto

    scadenza = time.time() + 5
    while gw.guasto or gw.gruppi_inviati == 0:
        assert time.time() < scadenza, "il gateway non ha inviato il gruppo dopo il guasto"
        time.sleep(0.02)
    vista = client.get(f"/api/lotti/{id_lotto}?ruolo=gestore").json
    assert vista["gateway"]["rifiutate"] == 3
    assert vista["stato"] == "Da controllare"
    assert any("30 minuti" in v["dettaglio"] for v in vista["storico"] if v["evento"] == "Cambio stato")
    ts = sorted(m["ts"] for m in vista["misure"])
    assert max(b - a for a, b in zip(ts, ts[1:])) == 35 * 60      # il buco non e stato riempito
    assert client.post(f"/api/lotti/{id_lotto}/consegna?ruolo=trasportatore").status_code == 200

    # NAO dice il nuovo stato e il motivo, compresa la combinazione con le misure contraffatte
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto))
    frase = r.json["frase"]
    assert not r.json["positivo"]
    assert "stato Da controllare durante il trasporto" in frase
    assert frase.endswith("Motivo: assenza di misure per oltre 30 minuti per guasto del sensore.")


def test_nao_spiega_anomalia_di_temperatura(client):
    """Anomalia oltre la durata massima: NAO dice stato e motivo, senza durata ne picco."""
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sigilli"]):
        client.post("/api/sigilli?ruolo=gestore")
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sensori"]):
        client.post("/api/sensori?ruolo=gestore")
    stato = client.get("/api/stato-iniziale").json
    id_lotto = client.post("/api/lotti?ruolo=mittente", json={
        "codiceLotto": f"LOTTO-T{next(_contatore):03d}", "farmaco": "Vaccino", "quantita": 10,
        "trasportatore": stato["trasportatori"][0], "destinatario": stato["destinatari"][0],
        "tMin": 2, "tMax": 8, "durataMax": 20}).json["id"]
    client.post(f"/api/lotti/{id_lotto}/prendi-in-carico?ruolo=trasportatore")
    assert client.post(f"/api/lotti/{id_lotto}/anomalia").json["anomalia"]
    scadenza = time.time() + 30
    while client.get(f"/api/lotti/{id_lotto}?ruolo=gestore").json["stato"] != "Da controllare":
        assert time.time() < scadenza
        time.sleep(0.05)
    client.post(f"/api/lotti/{id_lotto}/anomalia")
    time.sleep(0.1)
    client.post(f"/api/lotti/{id_lotto}/consegna?ruolo=trasportatore")
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto))
    frase = r.json["frase"]
    assert "stato Da controllare durante il trasporto" in frase
    assert frase.endswith("Motivo: temperatura fuori intervallo oltre la durata massima.")
    assert "picco" not in frase and "gradi" not in frase


def test_nao_interruzione_trasmissione(client):
    """Blackout: le misure vengono recuperate, nessun buco. NAO lo distingue dal guasto."""
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sigilli"]):
        client.post("/api/sigilli?ruolo=gestore")
    if not any(s["lotto"] is None for s in client.get("/api/dispositivi?ruolo=gestore").json["sensori"]):
        client.post("/api/sensori?ruolo=gestore")
    stato = client.get("/api/stato-iniziale").json
    id_lotto = client.post("/api/lotti?ruolo=mittente", json={
        "codiceLotto": f"LOTTO-T{next(_contatore):03d}", "farmaco": "Vaccino", "quantita": 10,
        "trasportatore": stato["trasportatori"][0], "destinatario": stato["destinatari"][0],
        "tMin": 2, "tMax": 8, "durataMax": 60}).json["id"]
    client.post(f"/api/lotti/{id_lotto}/prendi-in-carico?ruolo=trasportatore")
    gw = server.sistema.gateways[id_lotto]
    assert client.post(f"/api/lotti/{id_lotto}/blackout").status_code == 200
    scadenza = time.time() + 5
    while gw.offline or not any(m["offline"] for m in gw.misure):
        assert time.time() < scadenza
        time.sleep(0.02)
    client.post(f"/api/lotti/{id_lotto}/consegna?ruolo=trasportatore")
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    _, r = nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto))
    assert r.json["positivo"]
    assert r.json["frase"] == ("Verifica completata. Il lotto passa allo stato Arrivo ed è utilizzabile. "
                               "Nota: trasmissione interrotta durante il trasporto, misure recuperate dal sensore.")


def test_avvio_verifica_da_sigillo_nfc(client):
    """Il destinatario scansiona il tag NFC: con UID e MAC autentici la verifica parte
    e NAO non deve leggere il QR; con un tag falso la verifica non parte."""
    id_lotto = nuovo_lotto(client)
    mac = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04A1B2C3"}).json["mac"]
    url = f"/api/lotti/{id_lotto}/avvia-verifica-nfc"

    r = client.post(url + "?ruolo=destinatario", json={"uid": "04A1B2C3", "mac": "0" * 64, "integro": True})
    assert r.status_code == 400 and "non autentico" in r.json["errore"]
    r = client.post(url + "?ruolo=destinatario", json={"uid": "04FFFFFF", "mac": mac, "integro": True})
    assert r.status_code == 400
    r = client.post(url + "?ruolo=destinatario", json={"uid": "04A1B2C3", "mac": mac})
    assert r.status_code == 400 and "integro" in r.json["errore"]     # serve la conferma del telefono
    assert not client.get(f"/api/lotti/{id_lotto}?ruolo=destinatario").json["verificaInAttesa"]
    r = client.post(url + "?ruolo=trasportatore", json={"uid": "04A1B2C3", "mac": mac, "integro": True})
    assert r.status_code == 400                                       # RF-3.1: solo il destinatario

    r = client.post(url + "?ruolo=destinatario", json={"uid": "04a1b2c3", "mac": mac, "integro": True})
    assert r.status_code == 200
    vista = client.get(f"/api/lotti/{id_lotto}?ruolo=destinatario").json
    assert vista["verificaInAttesa"] and vista["verificaNfc"] and vista["integritaNfc"] is True
    sfida, r = nao(client, "", integro=False)            # NAO non legge QR ne chiede: vale il telefono
    assert sfida["modo"] == "nfc" and sfida["lotto"] == id_lotto and sfida["integro"] is True
    assert r.status_code == 200 and r.json["positivo"]
    assert not client.get(f"/api/lotti/{id_lotto}?ruolo=destinatario").json["verificaNfc"]


def test_nfc_sigillo_manomesso(client):
    id_lotto = nuovo_lotto(client)
    mac = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04C0FFEE"}).json["mac"]
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica-nfc?ruolo=destinatario",
                json={"uid": "04C0FFEE", "mac": mac, "integro": False})     # manomesso, visto dal telefono
    sfida, r = nao(client, "", integro=True)
    assert sfida["integro"] is False
    assert not r.json["positivo"] and r.json["frase"].endswith("Motivo: sigillo manomesso.")


def test_nfc_solo_gestore_e_uid_valido(client):
    id_lotto = nuovo_lotto(client)
    r = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=mittente", json={"uid": "04A1B2C3"})
    assert r.status_code == 400 and "RF-4.2" in r.json["errore"]

    r = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "NON-VALIDO"})
    assert r.status_code == 400 and "UID NFC" in r.json["errore"]

    r = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04:a1:b2:c4"})
    assert r.status_code == 200 and r.json["uid"] == "04A1B2C4"
    assert f"/lotto/{id_lotto}?uid=04A1B2C4&mac={r.json['mac']}" in r.json["url"]

    r = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04A1B2C5"})
    assert r.status_code == 400 and "definitiva" in r.json["errore"]       # sulla catena, non sostituibile


def test_nfc_verifica_uid_e_mac(client):
    id1 = nuovo_lotto(client)
    id2 = nuovo_lotto(client)
    reg = client.post(f"/api/lotti/{id1}/nfc?ruolo=gestore", json={"uid": "DEADBEEF"}).json
    mac = reg["mac"]

    # Senza parametri: stato neutro, nessun dato segreto esposto al destinatario
    senza = client.get(f"/api/lotti/{id1}?ruolo=destinatario").json
    assert senza["nfc"]["autentico"] is None
    assert "uidNfc" not in senza and "urlNfc" not in senza

    # UID e MAC corretti -> autentico
    ok = client.get(f"/api/lotti/{id1}?ruolo=destinatario&uid=de:ad:be:ef&mac={mac}").json["nfc"]
    assert ok["autentico"] is True and ok["uid"] == "DEADBEEF"

    # MAC alterato -> rifiutato
    mac_falso = ("0" if mac[0] != "0" else "1") + mac[1:]
    ko_mac = client.get(f"/api/lotti/{id1}?ruolo=destinatario&uid=DEADBEEF&mac={mac_falso}").json["nfc"]
    assert ko_mac["autentico"] is False

    # UID diverso (copia su altro tag) -> rifiutato
    ko_uid = client.get(f"/api/lotti/{id1}?ruolo=destinatario&uid=11223344&mac={mac}").json["nfc"]
    assert ko_uid["autentico"] is False

    # Lo stesso tag non si puo associare a un altro lotto
    r = client.post(f"/api/lotti/{id2}/nfc?ruolo=gestore", json={"uid": "DEADBEEF"})
    assert r.status_code == 400 and "altro lotto" in r.json["errore"]

    # Contenuto del tag del lotto 1 copiato su un tag del lotto 2 -> rifiutato
    client.post(f"/api/lotti/{id2}/nfc?ruolo=gestore", json={"uid": "DEADBEE0"})
    ko_lotto = client.get(f"/api/lotti/{id2}?ruolo=destinatario&uid=DEADBEEF&mac={mac}").json["nfc"]
    assert ko_lotto["autentico"] is False and "blockchain" in ko_lotto["messaggio"]


def test_scansione_nfc_da_qualsiasi_telefono(client):
    """Un telefono qualsiasi sulla LAN, senza ruolo, scansiona il tag e riceve il certificato
    di originalita del sigillo; le scansioni vengono contate, i cloni segnalati."""
    id_lotto = nuovo_lotto(client)
    mac = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04BADA55"}).json["mac"]
    url = f"/api/lotti/{id_lotto}/scansione-nfc"
    telefono_a = {"REMOTE_ADDR": "192.168.1.31"}
    telefono_b = {"REMOTE_ADDR": "192.168.1.47"}

    c = client.post(url, json={"uid": "04BADA55", "mac": mac}, environ_overrides=telefono_a).json
    assert c["esito"] == "autentico" and c["autentico"] is True
    assert c["blockchain"]["blocco"] > 0 and c["blockchain"]["impronta"].startswith("0x")
    assert c["scansioni"]["numero"] == 1 and c["codiceLotto"]

    client.post(url, json={"uid": "04BADA55", "mac": mac}, environ_overrides=telefono_b)
    client.get(f"/api/lotti/{id_lotto}?ruolo=destinatario&uid=04BADA55&mac={mac}")   # aggiornamento: non conta
    clone = client.post(url, json={"uid": "04C10E00", "mac": mac}, environ_overrides=telefono_b).json
    assert clone["esito"] == "non_autentico"
    assert clone["scansioni"] == dict(clone["scansioni"], numero=3, dispositivi=2, rifiutate=1)

    # dopo la verifica di arrivo il sigillo e chiuso: tag originale ma "attenzione"
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto))
    dopo = client.post(url, json={"uid": "04BADA55", "mac": mac}).json
    assert dopo["esito"] == "attenzione" and "già stato verificato" in dopo["messaggio"]


def test_scansione_nfc_sigillo_manomesso(client):
    id_lotto = nuovo_lotto(client)
    mac = client.post(f"/api/lotti/{id_lotto}/nfc?ruolo=gestore", json={"uid": "04DEFACE"}).json["mac"]
    client.post(f"/api/lotti/{id_lotto}/avvia-verifica?ruolo=destinatario")
    nao(client, server.sistema.codice_sigillo_del_lotto(id_lotto), integro=False)
    c = client.post(f"/api/lotti/{id_lotto}/scansione-nfc", json={"uid": "04DEFACE", "mac": mac}).json
    assert c["esito"] == "attenzione" and "manomesso" in c["messaggio"]
