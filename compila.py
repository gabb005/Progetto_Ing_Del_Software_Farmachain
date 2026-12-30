"""Compila contracts/Farmachain.sol e rende disponibili abi e bytecode.

Uso da altri script:   from compila import abi, bytecode
Uso da terminale:      python compila.py      (controlla che il contratto compili)
"""
from pathlib import Path

import solcx

VERSIONE = "0.8.24"
SORGENTE = Path(__file__).parent / "contracts" / "Farmachain.sol"

# scarica il compilatore solo la prima volta
if VERSIONE not in [str(v) for v in solcx.get_installed_solc_versions()]:
    solcx.install_solc(VERSIONE)

with open(SORGENTE, encoding="utf-8") as f:
    sorgente = f.read()

risultato = solcx.compile_source(
    sorgente,
    output_values=["abi", "bin"],
    solc_version=VERSIONE,
    optimize=True,          # senza ottimizzatore il contratto supera il limite di 24 KB
    optimize_runs=200,
)
contratto = risultato["<stdin>:Farmachain"]
abi = contratto["abi"]
bytecode = contratto["bin"]

if __name__ == "__main__":
    funzioni = [e["name"] for e in abi if e["type"] == "function"]
    eventi = [e["name"] for e in abi if e["type"] == "event"]
    print(f"Compilato: {len(bytecode) // 2} byte")
    print("Funzioni:", ", ".join(funzioni))
    print("Eventi:", ", ".join(eventi))
