"""Test del contratto: un test per ogni regola importante dei requisiti.

Uso:  python -m pytest -v
"""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from blockchain import Rifiutata, hash_codice, impronta_tag_nfc   # noqa: E402
from sistema import Sistema                     # noqa: E402

GRUPPO = 30 * 60   # un gruppo copre 30 minuti


@pytest.fixture
def s():
    return Sistema(n_sensori=2, n_sigilli=2)


@pytest.fixture
def dati(s):
    a = s.account
    return {"codiceLotto": "LOTTO-001", "farmaco": "Vaccino", "quantita": 10,
            "trasportatore": a["trasportatore"], "destinatario": a["destinatario"],
            "tMinDecimi": 20, "tMaxDecimi": 80, "durataMaxMin": 20}


@pytest.fixture
def in_trasporto(s, dati):
    """Lotto creato e preso in carico (senza gateway automatico: le misure le mandiamo noi)."""
    id_lotto = s.crea_lotto(dati)
    s.fc.prendi_in_carico(s.account["trasportatore"], id_lotto)
    return id_lotto


def gruppo(s, id_lotto, inizio, escursione=0, buco=300):
    s.fc.invia_gruppo(s.account["gateway"], id_lotto, hash_codice(str(inizio)), 6,
                      inizio, inizio + 25 * 60, escursione, buco)


def consegna_e_verifica(s, id_lotto, codice=None, integro=True):
    s.fc.consegna(s.account["trasportatore"], id_lotto)
    s.avvia_verifica(id_lotto)
    return s.verifica_nao(id_lotto, codice or s.codice_sigillo_del_lotto(id_lotto), integro)


def stato(s, id_lotto):
    return s.fc.leggi_lotto(s.account["gestore"], id_lotto)["stato"]


# ---------------------------------------------------------------- ruoli
def test_solo_il_gestore_registra_utenti(s):                      # RF-4.2
    with pytest.raises(Rifiutata, match="ruolo"):
        s.fc.registra_utente(s.account["mittente"], s.fc.conti[8], 2)


def test_un_solo_ruolo_per_attore(s):                              # RF-4.1
    with pytest.raises(Rifiutata, match="un solo ruolo"):
        s.fc.registra_utente(s.account["gestore"], s.account["mittente"], 3)


def test_solo_il_mittente_crea_lotti(s, dati):                     # RF-4.2
    with pytest.raises(Rifiutata, match="ruolo"):
        s.crea_lotto(dati, s.account["trasportatore"])


# ---------------------------------------------------------------- partenza
def test_lotto_nasce_utilizzabile_in_partenza(s, dati):            # RF-1.8
    id_lotto = s.crea_lotto(dati)
    lotto = s.fc.leggi_lotto(s.account["mittente"], id_lotto)
    assert (id_lotto, lotto["stato"], lotto["fase"]) == (1, "Utilizzabile", "Partenza")


def test_codice_duplicato_rifiutato(s, dati):
    s.crea_lotto(dati)
    with pytest.raises(Rifiutata, match="gia usato"):
        s.crea_lotto(dati)


def test_intervallo_non_valido_rifiutato(s, dati):
    with pytest.raises(Rifiutata, match="minima"):
        s.crea_lotto(dict(dati, tMinDecimi=80, tMaxDecimi=20))


def test_senza_sigilli_liberi_non_si_crea(s, dati):                # RF-1.9
    s.crea_lotto(dati)
    s.crea_lotto(dict(dati, codiceLotto="LOTTO-002"))
    with pytest.raises(Rifiutata, match="sensore|sigillo"):
        s.crea_lotto(dict(dati, codiceLotto="LOTTO-003"))


# ---------------------------------------------------------------- trasporto
def test_solo_il_trasportatore_designato_prende_in_carico(s, dati):
    id_lotto = s.crea_lotto(dati)
    with pytest.raises(Rifiutata, match="trasportatore designato"):
        s.fc.prendi_in_carico(s.account["destinatario"], id_lotto)


def test_solo_il_gateway_invia_misure(s, in_trasporto):            # RI-3
    with pytest.raises(Rifiutata, match="ruolo"):
        s.fc.invia_gruppo(s.account["trasportatore"], in_trasporto, hash_codice("x"), 1, 10, 20, 0, 0)


def test_escursione_oltre_durata_massima(s, in_trasporto):         # RF-2.4, RF-2.5
    gruppo(s, in_trasporto, 1000, escursione=21 * 60)
    assert stato(s, in_trasporto) == "Da controllare"


def test_escursione_entro_tolleranza(s, in_trasporto):
    gruppo(s, in_trasporto, 1000, escursione=15 * 60)
    assert stato(s, in_trasporto) == "Utilizzabile"


def test_assenza_misure_oltre_30_minuti(s, in_trasporto):          # RF-2.10
    gruppo(s, in_trasporto, 1000)
    gruppo(s, in_trasporto, 1000 + 25 * 60 + 31 * 60)
    assert stato(s, in_trasporto) == "Da controllare"


def test_misure_fuori_ordine_rifiutate(s, in_trasporto):           # RF-2.9, RF-4.4
    gruppo(s, in_trasporto, 5000)
    with pytest.raises(Rifiutata, match="fuori ordine"):
        gruppo(s, in_trasporto, 1000)


def test_trasportatore_non_vede_lo_stato(s, in_trasporto):         # RF-4.6
    assert s.fc.leggi_lotto(s.account["trasportatore"], in_trasporto)["stato"] is None
    with pytest.raises(Rifiutata, match="RF-4.6"):
        s.fc.leggi(s.account["trasportatore"], "statoLotto", in_trasporto)


# ---------------------------------------------------------------- arrivo
def test_lotto_regolare_arriva(s, in_trasporto):                   # RF-3.6, RF-3.10
    gruppo(s, in_trasporto, 1000)
    assert consegna_e_verifica(s, in_trasporto)["positivo"]
    assert stato(s, in_trasporto) == "Arrivo"


def test_solo_il_destinatario_avvia_la_verifica(s, in_trasporto):  # RF-3.1
    gruppo(s, in_trasporto, 1000)
    s.fc.consegna(s.account["trasportatore"], in_trasporto)
    with pytest.raises(Rifiutata, match="RF-3.1"):
        s.fc.avvia_verifica(s.account["mittente"], in_trasporto)


def test_robot_senza_verifica_avviata(s, in_trasporto):
    gruppo(s, in_trasporto, 1000)
    s.fc.consegna(s.account["trasportatore"], in_trasporto)
    with pytest.raises(Rifiutata, match="non avviata"):
        s.verifica_nao(in_trasporto, s.codice_sigillo_del_lotto(in_trasporto), True)


def test_codice_sigillo_errato(s, in_trasporto):                   # RF-3.4
    gruppo(s, in_trasporto, 1000)
    esito = consegna_e_verifica(s, in_trasporto, codice="SIG-FALSO")
    assert not esito["positivo"] and "codice del sigillo" in esito["motivi"][0]
    assert stato(s, in_trasporto) == "Da controllare"


def test_sigillo_manomesso(s, in_trasporto):                       # RNF-SF2
    gruppo(s, in_trasporto, 1000)
    assert not consegna_e_verifica(s, in_trasporto, integro=False)["positivo"]


def test_nessuna_misura(s, in_trasporto):
    assert not consegna_e_verifica(s, in_trasporto)["positivo"]


def test_da_controllare_mai_utilizzabile(s, in_trasporto):         # RNF-SF1, RF-2.6
    gruppo(s, in_trasporto, 1000, escursione=25 * 60)
    assert not consegna_e_verifica(s, in_trasporto)["positivo"]
    assert stato(s, in_trasporto) == "Da controllare"


def test_lotto_verificato_bloccato(s, in_trasporto):               # RF-3.11
    gruppo(s, in_trasporto, 1000)
    consegna_e_verifica(s, in_trasporto)
    with pytest.raises(Rifiutata, match="RF-3.11"):
        s.fc.avvia_verifica(s.account["destinatario"], in_trasporto)


# ---------------------------------------------------------------- sensore e gateway
def test_gateway_scarta_misure_contraffatte(s, dati):              # RNF-S2
    s.secondi_per_misura = 0.02
    id_lotto = s.crea_lotto(dati)
    gw = s.prendi_in_carico(id_lotto)
    time.sleep(0.2)
    assert s.misura_contraffatta(id_lotto) is False and gw.rifiutate == 1
    s.consegna(id_lotto)


def test_blackout_nessuna_misura_persa(s, dati):                   # RF-2.8, RNF-A2
    s.secondi_per_misura = 0.02
    id_lotto = s.crea_lotto(dati)
    gw = s.prendi_in_carico(id_lotto)
    time.sleep(0.1)
    s.blackout(id_lotto)
    time.sleep(0.4)
    s.consegna(id_lotto)
    numeri = [m["ts"] for m in gw.misure]
    assert any(m["offline"] for m in gw.misure)
    assert numeri == sorted(numeri) and len(numeri) == gw.numero_misura
    assert s.fc.leggi_lotto(s.account["gestore"], id_lotto)["numeroMisure"] == len(numeri)


# ---------------------------------------------------------------- tag NFC del sigillo
def test_tag_nfc_registrato_definitivo_e_unico(s, dati):
    id1 = s.crea_lotto(dati)
    id2 = s.crea_lotto(dict(dati, codiceLotto="LOTTO-002"))
    with pytest.raises(Rifiutata, match="RF-4.2"):                 # solo il gestore
        s.fc.associa_tag_nfc(s.account["mittente"], id1, "04A1B2C3")
    s.registra_uid_nfc(id1, "04:a1:b2:c3")
    assert s.fc.tag_nfc(id1)["impronta"] == bytes(impronta_tag_nfc("04A1B2C3"))
    with pytest.raises(Rifiutata, match="definitiva"):              # non si sostituisce
        s.registra_uid_nfc(id1, "04FFFFFF")
    with pytest.raises(Rifiutata, match="altro lotto"):             # un tag, un lotto
        s.registra_uid_nfc(id2, "04A1B2C3")
    assert s.fc.tag_nfc(id2) is None
    assert any(v["evento"] == "TagNfcAssociato" for v in s.fc.storico(id1))


def test_tag_nfc_non_dopo_la_verifica(s, dati):                     # RF-3.11
    id_lotto = s.crea_lotto(dati)
    s.fc.prendi_in_carico(s.account["trasportatore"], id_lotto)
    consegna_e_verifica(s, id_lotto)
    with pytest.raises(Rifiutata, match="RF-3.11"):
        s.registra_uid_nfc(id_lotto, "04A1B2C3")
