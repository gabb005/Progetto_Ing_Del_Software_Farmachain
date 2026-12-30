"""NAO simulato: fa dal PC le stesse richieste del box Choregraphe, senza robot.
Serve a provare il server prima di collegare il NAO vero.

Uso (con server.py acceso e una verifica avviata dal destinatario):
    python nao/simula_nao.py SIG-XXXXXX            -> sigillo integro
    python nao/simula_nao.py SIG-XXXXXX manomesso  -> sigillo manomesso
    python nao/simula_nao.py nfc [manomesso]       -> verifica avviata dal tag NFC (niente QR)
"""
import hashlib
import hmac
import json
import sys
import urllib.error
import urllib.request

SERVER = "http://172.20.10.4:5000"
CHIAVE_NAO = b"cambia-questa-chiave-farmachain-2026"   # uguale a server.py


def chiama(percorso, corpo=None):
    intestazioni = {"Content-Type": "application/json"}
    dati = None
    if corpo is not None:
        dati = json.dumps(corpo).encode("utf-8")
        intestazioni["X-Firma"] = hmac.new(CHIAVE_NAO, dati, hashlib.sha256).hexdigest()
    richiesta = urllib.request.Request(SERVER + percorso, dati, intestazioni)
    try:
        with urllib.request.urlopen(richiesta, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    codice = sys.argv[1]
    integro = not (len(sys.argv) > 2 and sys.argv[2] == "manomesso")

    sfida = chiama("/api/nao/sfida")
    if not sfida.get("inAttesa"):
        print("NAO:", sfida.get("frase"))
        return
    if sfida.get("modo") == "nfc":
        codice, integro = "", bool(sfida.get("integro"))      # confermata dal telefono
        print(f"NAO: Verifico il lotto {sfida['codiceLotto']}. Sigillo controllato con il telefono: "
              f"{'integro' if integro else 'manomesso'}.")
    else:
        print(f"NAO: Verifico il lotto {sfida['codiceLotto']}. Codice letto: {codice}. Integro: {integro}")
    esito = chiama("/api/nao/verifica", {"lotto": sfida["lotto"], "codice": codice,
                                          "integro": integro, "nonce": sfida["nonce"]})
    print("NAO:", esito.get("frase"))
    print("Risposta completa:", esito)


if __name__ == "__main__":
    main()
