"""Genera i dump MIFARE Classic Tool (.mct) per la demo del sigillo NFC Farmachain.

Da un solo URL (quello di "Copia URL" sulla pagina del server) crea 3 file:
  farmachain_buono.mct      -> URL originale                    : sigillo originale
  farmachain_falso_mac.mct  -> mac alterato di un carattere      : sigillo contraffatto
  farmachain_falso_uid.mct  -> UID inventato, mac originale      : sigillo di un altro lotto

Uso: avvialo con il pulsante Esegui di VS Code (ti chiede l'URL) oppure
     python genera_tag.py "http://IP:5000/lotto/1?uid=...&mac=..."
I file vengono creati nella stessa cartella di questo script.
Su MIFARE Classic Tool: Importa dump -> Scrivi dump, settori 0-4, chiavi std.keys,
"Scrivi solo quello che e possibile".
"""
import os
import re
import sys

UID_FALSO = "094E381E"
PREFISSI = (("https://www.", 0x02), ("http://www.", 0x01), ("https://", 0x04), ("http://", 0x03))


def crc8_mad(dati):
    c = 0xC7
    for b in dati:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x1D) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def dump_mct(url):
    """Restituisce il testo del dump .mct che scrive l'URL come record NDEF nei settori 1-3."""
    codice, resto = 0x00, url
    for prefisso, c in PREFISSI:
        if url.startswith(prefisso):
            codice, resto = c, url[len(prefisso):]
            break
    payload = bytes([codice]) + resto.encode()
    record = bytes([0xD1, 0x01, len(payload), 0x55]) + payload
    tlv = bytes([0x03, len(record)]) + record + bytes([0xFE])
    if len(tlv) > 144:
        sys.exit("URL troppo lungo: non entra in 3 settori")
    dati = tlv + bytes(144 - len(tlv))

    corpo = bytes([0x01]) + bytes.fromhex("03E1") * 3 + bytes(24)   # MAD: settori 1-3 NDEF
    mad = bytes([crc8_mad(corpo)]) + corpo
    h = lambda b: b.hex().upper()
    vuoto = "-" * 32
    righe = ["+Sector: 0", vuoto, h(mad[:16]), h(mad[16:]), vuoto]
    trailer = {1: "D3F7D3F7D3F7FF0F00FFFFFFFFFFFFFF",   # settore 1: permessi bloccati, cambia solo la chiave
               2: "D3F7D3F7D3F77F078840FFFFFFFFFFFF",
               3: "D3F7D3F7D3F77F078840FFFFFFFFFFFF"}
    for i, s in enumerate((1, 2, 3)):
        righe.append("+Sector: %d" % s)
        righe += [h(dati[i * 48 + j * 16: i * 48 + j * 16 + 16]) for j in range(3)]
        righe.append(trailer[s])
    righe += ["+Sector: 4"] + ["0" * 32] * 3 + [vuoto]
    return "\n".join(righe) + "\n"


def casi(url):
    m = re.search(r"uid=([0-9A-Fa-f]+)&mac=([0-9A-Fa-f]+)", url)
    if not m:
        sys.exit("URL non valido: deve contenere uid=...&mac=...")
    uid, mac = m.group(1), m.group(2)
    mac_falso = mac[:-1] + ("4" if mac[-1] != "4" else "5")
    return {
        "farmachain_buono.mct": url,
        "farmachain_falso_mac.mct": url.replace("mac=" + mac, "mac=" + mac_falso),
        "farmachain_falso_uid.mct": url.replace("uid=" + uid, "uid=" + UID_FALSO),
    }


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else input("Incolla l'URL copiato dalla pagina del server: ")
    url = url.strip().strip('"')
    cartella = os.path.dirname(os.path.abspath(__file__))
    for nome, u in casi(url).items():
        with open(os.path.join(cartella, nome), "w") as f:
            f.write(dump_mct(u))
        print("Creato %-26s %s" % (nome, u))