"""Simulazione completa da terminale, senza interfaccia: due lotti, uno regolare
e uno con escursione termica. Utile per provare il sistema prima del server.

Uso:  python simulazione.py
"""
import time

from blockchain import Rifiutata
from sistema import Sistema

VELOCE = 0.05   # secondi reali per misura (nella demo vera sono 3)


def attendi_misure(gw, n):
    obiettivo = gw.numero_misura + n
    while gw.numero_misura < obiettivo and gw.attivo:
        time.sleep(VELOCE / 2)


def stampa_lotto(s, id_lotto, titolo):
    l = s.vista_lotto(s.account["gestore"], id_lotto)
    print(f"  [{titolo}] lotto {id_lotto} {l['codiceLotto']}: stato={l['stato']}, fase={l['fase']}, "
          f"misure={len(l['misure'])} (on-chain {l['numeroMisure']} in {l['numeroGruppi']} gruppi), "
          f"gas={l['gasTotale']:,}")


def main():
    s = Sistema(secondi_per_misura=VELOCE)
    a = s.account
    print("Contratto installato:", s.fc.c.address)
    print("Sensori:", ", ".join(x.nome for x in s.sensori.values()))

    dati = {"farmaco": "Vaccino XYZ", "quantita": 100, "trasportatore": a["trasportatore"],
            "destinatario": a["destinatario"], "tMinDecimi": 20, "tMaxDecimi": 80, "durataMaxMin": 20}

    # ---------------- LOTTO 1: trasporto regolare ----------------
    print("\nLotto 1 - trasporto regolare")
    id1 = s.crea_lotto(dict(dati, codiceLotto="LOTTO-001"))
    gw = s.prendi_in_carico(id1)
    attendi_misure(gw, 8)
    s.blackout(id1)                                      # 30 minuti senza connessione
    attendi_misure(gw, 10)
    print("  misura contraffatta accettata?", s.misura_contraffatta(id1))
    s.consegna(id1)
    s.avvia_verifica(id1)
    codice = s.codice_sigillo_del_lotto(id1)             # NAO legge il QR del sigillo
    print("  NAO:", s.verifica_nao(id1, codice, True))
    stampa_lotto(s, id1, "fine")

    # ---------------- LOTTO 2: escursione termica ----------------
    print("\nLotto 2 - escursione termica")
    id2 = s.crea_lotto(dict(dati, codiceLotto="LOTTO-002"))
    gw = s.prendi_in_carico(id2)
    attendi_misure(gw, 4)
    s.commuta_anomalia(id2)                              # temperatura fuori intervallo
    attendi_misure(gw, 7)
    print("  cambio di stato registrato dal contratto:", gw.ultimo_cambio_stato)
    s.consegna(id2)
    s.avvia_verifica(id2)
    print("  NAO:", s.verifica_nao(id2, s.codice_sigillo_del_lotto(id2), True))
    stampa_lotto(s, id2, "fine")

    # ---------------- permessi ----------------
    print("\nControlli di ruolo")
    for descrizione, azione in [
        ("trasportatore legge lo stato", lambda: s.fc.leggi(a["trasportatore"], "statoLotto", id1)),
        ("mittente avvia la verifica di un lotto gia verificato", lambda: s.fc.avvia_verifica(a["mittente"], id1)),
        ("trasportatore crea un lotto", lambda: s.crea_lotto(dict(dati, codiceLotto="X"), a["trasportatore"])),
    ]:
        try:
            azione()
            print(f"  {descrizione}: ACCETTATO (errore!)")
        except Rifiutata as e:
            print(f"  {descrizione}: rifiutato -> {e}")

    print("\nStorico del lotto 2 dagli eventi:")
    for v in s.fc.storico(id2):
        if v["evento"] != "GruppoMisure":
            print(f"  blocco {v['blocco']:>3}  {v['evento']}")

    print("\nGas per operazione (media):")
    per_op = {}
    for op, _, g in s.fc.gas:
        per_op.setdefault(op, []).append(g)
    for op, valori in per_op.items():
        print(f"  {op:<22} {sum(valori) // len(valori):>9,} gas  x{len(valori)}")


if __name__ == "__main__":
    main()
