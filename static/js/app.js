// app.js – interfaccia della demo collegata al server Farmachain.
//
// La blockchain (smart contract Solidity su EVM), i sensori e il gateway girano sul server
// (server.py). Questa pagina non contiene più nessuna logica del contratto: chiede i dati
// alle API e mostra il risultato. Tutte le regole e i permessi li applica il contratto.

// ======================= SETUP =======================
const $ = (id) => document.getElementById(id);
const gradi = (decimi) => (decimi / 10).toFixed(1);
const abbrevia = (s) => (s ? s.slice(0, 6) + "…" + s.slice(-4) : "");
const AGGIORNAMENTO_MS = 1500;   // la pagina si aggiorna da sola

const RUOLI_ACCESSO = ["mittente", "trasportatore", "destinatario", "gestore", "regolatore"];
const NOMI_RUOLO = {
  mittente: "Mittente", trasportatore: "Trasportatore", destinatario: "Destinatario",
  gestore: "Gestore del sistema", regolatore: "Ente regolatore"
};
const FASE = { PARTENZA: "Partenza", TRASPORTO: "Trasporto", CONSEGNATO: "Consegnato", VERIFICATO: "Verificato" };

let info = null;               // configurazione letta dal server all'avvio
let ruoloAttivo = null;
let lottoSelezionato = null;
let elencoLottiMostrato = "";
let ultimoEsitoMostrato = null;
let ultimoLottoNfcInput = null;
let aggiornamentoInCorso = false;

// ======================= COMUNICAZIONE CON IL SERVER =======================
// Ogni richiesta porta il ruolo dell'account con cui si è entrati.
async function api(percorso, metodo = "GET", corpo = null) {
  const separatore = percorso.includes("?") ? "&" : "?";
  const url = ruoloAttivo ? `${percorso}${separatore}ruolo=${ruoloAttivo}` : percorso;
  const opzioni = { method: metodo, headers: {} };
  if (corpo) {
    opzioni.headers["Content-Type"] = "application/json";
    opzioni.body = JSON.stringify(corpo);
  }
  const risposta = await fetch(url, opzioni);
  const dati = await risposta.json().catch(() => ({}));
  if (!risposta.ok) throw new Error(dati.errore || `Errore del server (${risposta.status})`);
  return dati;
}

// ======================= MESSAGGI =======================
function avvisa(testo, tipo = "info") {
  const box = $("messaggio");
  box.className = testo ? tipo : "";
  box.textContent = testo;
}

// esegue un'operazione mostrando l'eventuale errore del contratto (RNF-U3)
async function esegui(operazione, messaggioOk) {
  try {
    const risultato = await operazione();
    if (messaggioOk) avvisa(typeof messaggioOk === "function" ? messaggioOk(risultato) : messaggioOk, "ok");
    return risultato ?? true;
  } catch (errore) {
    avvisa(errore.message, "errore");
    return undefined;
  } finally {
    aggiorna();
  }
}

function parlaNAO(testo) {
  try {
    const frase = new SpeechSynthesisUtterance(testo);
    frase.lang = "it-IT"; // RNF-U4
    speechSynthesis.speak(frase);
  } catch {
    // sintesi vocale non disponibile: l'esito resta comunque a video (RF-3.9)
  }
}

// ======================= ACCESSO =======================
async function inizializza() {
  try {
    info = await api("/api/stato-iniziale");
  } catch {
    $("errore-login").textContent = "Server non raggiungibile: avvia server.py e ricarica la pagina.";
    return;
  }
  $("elenco-account").innerHTML = RUOLI_ACCESSO.map((ruolo) => {
    const indirizzo = info.account[ruolo];
    return `<label class="account-login">
        <input type="radio" name="account" value="${ruolo}">
        <span><strong>${info.nomi[indirizzo]}</strong> · ${NOMI_RUOLO[ruolo]}<br><code>${indirizzo}</code></span>
      </label>`;
  }).join("");

  for (const [select, elenco] of [[$("selTrasportatore"), info.trasportatori], [$("selDestinatario"), info.destinatari]]) {
    select.innerHTML = elenco
      .map((a) => `<option value="${a}">${info.nomi[a] || ""} (${abbrevia(a)})</option>`).join("");
  }
}

$("form-login").addEventListener("submit", (evento) => {
  evento.preventDefault();
  const scelto = document.querySelector('input[name="account"]:checked');
  if (!scelto) {
    $("errore-login").textContent = "Scegli un account per entrare.";
    return;
  }
  $("errore-login").textContent = "";
  entra(scelto.value);
});

function entra(ruolo) {
  ruoloAttivo = ruolo;
  const indirizzo = info.account[ruolo];
  $("account-attivo").textContent = `${info.nomi[indirizzo]} · ${NOMI_RUOLO[ruolo]} · ${abbrevia(indirizzo)}`;
  $("pannello-login").classList.add("nascosto");
  $("area-lavoro").classList.remove("nascosto");
  $("utente-box").classList.remove("nascosto");
  document.querySelectorAll(".pannello").forEach((p) => p.classList.add("nascosto"));
  const pannello = $(`pannello-${ruolo}`);
  if (pannello) pannello.classList.remove("nascosto");
  $("sezione-grafico").classList.toggle("nascosto", ruolo !== "gestore");   // grafico solo per il gestore
  lottoSelezionato = null;
  elencoLottiMostrato = "";
  ultimoEsitoMostrato = null;
  ultimoLottoNfcInput = null;
  $("uidNfc").value = "";
  $("esito-nao").innerHTML = "";
  $("esito-gas").innerHTML = "";
  avvisa("");
  aggiorna();
}

$("btn-esci").addEventListener("click", () => {
  ruoloAttivo = null;
  $("area-lavoro").classList.add("nascosto");
  $("utente-box").classList.add("nascosto");
  $("pannello-login").classList.remove("nascosto");
});

// ======================= MITTENTE =======================
$("form-lotto").addEventListener("submit", async (evento) => {
  evento.preventDefault();
  const dati = {
    codiceLotto: $("codiceLotto").value.trim(),
    farmaco: $("farmaco").value.trim(),
    quantita: $("quantita").value,
    tMin: $("tMin").value,
    tMax: $("tMax").value,
    durataMax: $("durataMax").value,
    trasportatore: $("selTrasportatore").value,
    destinatario: $("selDestinatario").value
  };
  const risposta = await esegui(() => api("/api/lotti", "POST", dati),
    (r) => `Lotto registrato sulla blockchain con ID ${r.id}, stato «Utilizzabile». ` +
           "Sigillo e sensore sono stati assegnati dal sistema.");
  if (risposta && risposta.id) {
    lottoSelezionato = risposta.id;
    $("codiceLotto").value = `LOTTO-${String(risposta.id + 1).padStart(3, "0")}`;
  }
});

// ======================= TRASPORTATORE =======================
$("btn-prendi").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/prendi-in-carico`, "POST"),
    "Lotto preso in carico: il sensore IoT ha iniziato a trasmettere."));

$("btn-consegna").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/consegna`, "POST"),
    "Lotto consegnato: il monitoraggio è terminato."));

// ======================= DESTINATARIO + NAO =======================
$("btn-avvia-verifica").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/avvia-verifica`, "POST"),
    "Verifica avviata sulla blockchain: avvia il comportamento su NAO e mostragli il QR del sigillo."));

// Riserva per la demo: stessa transazione del robot, eseguita dal PC
$("btn-nao").addEventListener("click", async () => {
  const corpo = {
    sigilloIntegro: $("chkIntegro").checked,                       // RF-3.5
    codiceLetto: $("chkCodiceErrato").checked ? "SIG-ERRATO" : null
  };
  const esito = await esegui(() => api(`/api/lotti/${lottoSelezionato}/verifica-manuale`, "POST", corpo));
  if (esito && esito.frase) parlaNAO(esito.frase);                // RF-3.8
});

function mostraEsito(verifica) {
  if (!verifica) return;
  const chiave = `${lottoSelezionato}-${verifica.ora}`;
  if (chiave === ultimoEsitoMostrato) return;
  ultimoEsitoMostrato = chiave;
  const origine = verifica.fonte === "NAO" ? "🤖 NAO" : "🤖 NAO (simulato)";
  $("esito-nao").innerHTML =
    `<div class="${verifica.positivo ? "ok" : "errore"}"><strong>${origine}:</strong> ${verifica.frase}</div>`;
}

// ======================= GESTORE =======================
$("btn-anomalia").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/anomalia`, "POST"),
    (r) => r.anomalia
      ? "Anomalia avviata: la temperatura esce dall'intervallo ammesso."
      : "Anomalia terminata: la temperatura torna nell'intervallo."));

$("btn-blackout").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/blackout`, "POST"),
    "Trasmissione interrotta: le prossime 6 misure (30 min) restano nel sensore e vengono inviate al ritorno della connessione."));

$("btn-guasto").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/guasto`, "POST"),
    "Guasto del sensore: le prossime 6 misure non vengono effettuate. Il buco resta e il lotto passa a \"Da controllare\"."));

$("btn-contraffatta").addEventListener("click", () =>
  esegui(() => api(`/api/lotti/${lottoSelezionato}/misura-contraffatta`, "POST"), (r) => r.messaggio));

$("btn-nuovo-sensore").addEventListener("click", () =>
  esegui(() => api("/api/sensori", "POST"), (r) => `Nuovo sensore registrato: ${r.sensore}.`));

$("btn-nuovo-sigillo").addEventListener("click", () =>
  esegui(() => api("/api/sigilli", "POST"), (r) => `Nuovo sigillo registrato: ${r.sigillo}.`));

$("btn-gas").addEventListener("click", async () => {
  const gas = await esegui(() => api("/api/gas"));
  if (!gas || !gas.operazioni) return;
  const righe = Object.entries(gas.operazioni)
    .map(([op, v]) => `<tr><td>${op}</td><td>${v.volte}</td><td>${v.media.toLocaleString("it-IT")}</td></tr>`).join("");
  $("esito-gas").innerHTML =
    `<p class="nota">Contratto <code>${gas.contratto}</code> · blocco attuale ${gas.numeroBlocco}</p>
     <table><thead><tr><th>Operazione</th><th>Volte</th><th>Gas medio</th></tr></thead><tbody>${righe}</tbody></table>`;
});

$("form-nfc").addEventListener("submit", async (evento) => {
  evento.preventDefault();
  if (!lottoSelezionato) return;
  const uid = $("uidNfc").value.trim();
  if (!confirm(`Associare il tag ${uid} al lotto #${lottoSelezionato}?

` +
      "L'associazione viene registrata sulla blockchain ed è definitiva: il tag non si potrà " +
      "sostituire né usare per un altro lotto.")) return;
  const r = await esegui(() => api(`/api/lotti/${lottoSelezionato}/nfc`, "POST", { uid }),
    (res) => `Tag NFC ${res.uid} registrato sulla blockchain: scrivi l'URL firmato sul tag.`);
  if (r && r.uid) $("uidNfc").value = r.uid;
});

// ======================= COMUNE =======================
$("selLotto").addEventListener("change", () => {
  lottoSelezionato = Number($("selLotto").value) || null;
  $("esito-nao").innerHTML = "";
  ultimoEsitoMostrato = null;
  aggiorna();
});
$("chkMisure").addEventListener("change", () => aggiorna());
window.addEventListener("resize", () => aggiorna());

// ======================= AGGIORNAMENTO =======================
async function aggiorna() {
  if (!ruoloAttivo || aggiornamentoInCorso) return;
  aggiornamentoInCorso = true;
  try {
    // elenco lotti (ricostruito solo se cambia, così il menu non si chiude da solo)
    const lotti = await api("/api/lotti");
    if (!lotti.some((l) => l.id === lottoSelezionato)) {
      lottoSelezionato = lotti.length ? lotti[lotti.length - 1].id : null;
    }
    const firma = lotti.map((l) => l.id).join(",");
    if (firma !== elencoLottiMostrato) {
      $("selLotto").innerHTML = lotti.length
        ? lotti.map((l) => `<option value="${l.id}">#${l.id} · ${l.codiceLotto}</option>`).join("")
        : `<option value="">Nessun lotto</option>`;
      elencoLottiMostrato = firma;
    }
    if (lottoSelezionato) $("selLotto").value = lottoSelezionato;

    const lotto = lottoSelezionato ? await api(`/api/lotti/${lottoSelezionato}`) : null;
    renderDettaglio(lotto);
    renderPulsanti(lotto);
    if (ruoloAttivo === "gestore") await renderGestore(lotto);
    if (ruoloAttivo === "gestore") renderGrafico(lotto);
    renderStorico(lotto);
    if (lotto) mostraEsito(lotto.verifica);
  } catch (errore) {
    avvisa(`Aggiornamento non riuscito: ${errore.message}`, "errore");
  } finally {
    aggiornamentoInCorso = false;
  }
}

function renderDettaglio(lotto) {
  if (!lotto) {
    $("dettaglio-lotto").innerHTML = `<p class="nota">Nessun lotto da mostrare per questo account.</p>`;
    return;
  }
  const stato = lotto.stato === null
    ? `<span class="badge nascosto-stato">non visibile al trasportatore</span>`
    : `<span class="badge ${lotto.stato.replace(" ", "-")}">${lotto.stato}</span>`;
  const righe = [
    ["Stato", stato],
    ["Fase", lotto.fase],
    ["Farmaco", `${lotto.farmaco} · ${lotto.quantita} pz`],
    ["Intervallo", `${gradi(lotto.tMinDecimi)} – ${gradi(lotto.tMaxDecimi)} °C`],
    ["Max fuori intervallo", `${lotto.durataMaxMin} min`],
    ["Misure", `${lotto.misure.length} ricevute · ${lotto.numeroMisure} sulla catena in ${lotto.numeroGruppi} gruppi`],
    ["Gas speso per il lotto", lotto.gasTotale.toLocaleString("it-IT")]
  ];
  if (ruoloAttivo === "gestore") {
    righe.push(["Sensore", lotto.sensore || "–"], ["Sigillo", lotto.codiceSigillo || "–"],
      ["Tag NFC (UID)", lotto.uidNfc || "non associato"]);
  }
  if (lotto.stato !== null && lotto.escursioni.length) {
    righe.push(["Escursioni", lotto.escursioni
      .map((e) => `${e.durataMin} min, picco ${gradi(e.picco)} °C${e.inCorso ? " (in corso)" : ""}`).join("<br>")]);
  }
  if (lotto.verifica) {
    righe.push(["Verifica arrivo", (lotto.verifica.positivo ? "Positivo" : "Negativo") +
      ((lotto.verifica.motivazioni || lotto.verifica.motivi).length
        ? ": " + (lotto.verifica.motivazioni || lotto.verifica.motivi).join("; ") : "")]);
  }
  $("dettaglio-lotto").innerHTML = `<div class="righe-dettaglio">${righe
    .map(([k, v]) => `<div><strong>${k}:</strong> ${v}</div>`).join("")}</div>`;
}

function renderPulsanti(lotto) {
  const fase = lotto ? lotto.fase : null;
  $("btn-prendi").disabled = fase !== FASE.PARTENZA;
  $("btn-consegna").disabled = fase !== FASE.TRASPORTO;
  const inAttesa = lotto && lotto.verificaInAttesa;
  $("btn-avvia-verifica").disabled = fase !== FASE.CONSEGNATO || inAttesa;
  $("btn-nao").disabled = !inAttesa;

  let stato = "";
  if (fase === FASE.PARTENZA || fase === FASE.TRASPORTO) stato = "Il lotto non è ancora stato consegnato.";
  if (fase === FASE.CONSEGNATO && !inAttesa) stato = "Lotto consegnato: puoi avviare la verifica.";
  if (inAttesa) stato = "⏳ Verifica avviata: in attesa del robot NAO…";
  if (fase === FASE.VERIFICATO) stato = "Verifica conclusa: il lotto non è più modificabile (RF-3.11).";
  $("stato-verifica").textContent = stato;
}

async function renderGestore(lotto) {
  const dispositivi = await api("/api/dispositivi");
  const cellaLotto = (id) => (id ? `#${id}` : `<span class="nota">libero</span>`);
  $("tab-sensori").innerHTML = dispositivi.sensori
    .map((s) => `<tr><td>${s.id}</td><td>${cellaLotto(s.lotto)}</td></tr>`).join("");
  $("tab-sigilli").innerHTML = dispositivi.sigilli
    .map((s) => `<tr><td>${s.codice}</td><td>${cellaLotto(s.lotto)}</td>
                 <td><a href="/api/sigilli/${s.codice}/qr.png" target="_blank">QR</a></td></tr>`).join("");

  const gw = lotto ? lotto.gateway : null;
  const inTrasporto = !!(gw && gw.attivo);
  $("btn-anomalia").disabled = !inTrasporto;
  $("btn-blackout").disabled = !inTrasporto || gw.offline || gw.guasto;
  $("btn-guasto").disabled = !inTrasporto || gw.offline || gw.guasto;
  $("btn-contraffatta").disabled = !inTrasporto;
  $("btn-anomalia").classList.toggle("attivo", inTrasporto && gw.anomalia);
  $("btn-anomalia").textContent = inTrasporto && gw.anomalia
    ? "Termina anomalia di temperatura" : "Provoca anomalia di temperatura";

  let testo = "Seleziona un lotto in trasporto per usare la simulazione.";
  if (inTrasporto) {
    testo = `Sensore ${lotto.sensore}: ` +
      (gw.guasto ? "GUASTO, nessuna misura effettuata"
        : gw.offline ? "OFFLINE, le misure restano salvate nel sensore" : "online, trasmissione in tempo reale") +
      (gw.anomalia ? " · anomalia di temperatura ATTIVA" : "") +
      ` · ${gw.gruppiInviati} gruppi inviati alla blockchain` +
      (gw.rifiutate ? ` · ${gw.rifiutate} misure contraffatte scartate` : "");
  }
  if (gw && gw.errore) testo = `Gateway fermato: ${gw.errore}`;
  $("stato-simulazione").textContent = testo;

  if (lotto) {
    const bc = lotto.nfc && lotto.nfc.blockchain;
    const sc = lotto.nfc && lotto.nfc.scansioni;
    const infoNfc = lotto.urlNfc
      ? `UID MIFARE: <code>${lotto.uidNfc}</code>` +
        (bc ? ` · registrato sulla blockchain al blocco #${bc.blocco} (associazione definitiva)` : "") + `<br>
         URL da scrivere nel tag NFC: <code id="url-nfc-testo">${lotto.urlNfc}</code>
         <button type="button" id="btn-copia-nfc" class="secondario copia-inline">Copia URL</button>` +
        (sc && sc.numero
          ? `<br>Scansioni del tag: ${sc.numero} da ${sc.dispositivi} dispositivi` +
            (sc.rifiutate ? ` · <strong>${sc.rifiutate} con tag non originale</strong>` : "")
          : "<br>Nessuna scansione del tag finora.")
      : `Tag NFC non ancora associato: inserisci qui sotto l'UID a 4 byte della scheda MIFARE. ` +
        `L'impronta del tag viene registrata sulla blockchain (una sola volta).`;
    $("info-lotto-gestore").innerHTML =
      `Sigillo <strong>${lotto.codiceSigillo}</strong> ·
       <a href="/api/sigilli/${lotto.codiceSigillo}/qr.png" target="_blank">stampa il QR per NAO</a><br>${infoNfc}`;
    const btnCopia = $("btn-copia-nfc");
    if (btnCopia) {
      btnCopia.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(lotto.urlNfc);
          avvisa("URL NFC copiato negli appunti.", "ok");
        } catch {
          avvisa("Copia manuale dall'URL mostrato qui sopra.", "info");
        }
      });
    }
    // associazione definitiva: il modulo sparisce quando il tag e registrato sulla catena
    $("form-nfc").classList.toggle("nascosto", !!lotto.uidNfc);
    $("btn-salva-nfc").disabled = lotto.fase === FASE.VERIFICATO;
    if (ultimoLottoNfcInput !== lotto.id) {
      $("uidNfc").value = lotto.uidNfc || "";
      ultimoLottoNfcInput = lotto.id;
    }
  } else {
    $("info-lotto-gestore").textContent = "Nessun lotto selezionato.";
    $("form-nfc").classList.add("nascosto");
    ultimoLottoNfcInput = null;
  }
}

function renderGrafico(lotto) {
  const canvas = $("grafico");
  const dpr = window.devicePixelRatio || 1;
  const larghezza = canvas.clientWidth;
  const altezza = 260;
  canvas.width = larghezza * dpr;
  canvas.height = altezza * dpr;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, larghezza, altezza);
  ctx.font = "11px system-ui, sans-serif";

  if (!lotto || lotto.misure.length === 0) {
    ctx.fillStyle = "#8a94a3";
    ctx.textAlign = "center";
    ctx.fillText("Nessuna misura ancora registrata", larghezza / 2, altezza / 2);
    return;
  }

  // i tempi delle misure arrivano dal server in secondi (orologio del sensore)
  const misure = lotto.misure;
  const tMin = lotto.tMinDecimi / 10;
  const tMax = lotto.tMaxDecimi / 10;
  const valori = misure.map((m) => m.valoreDecimi / 10);
  const yMin = Math.floor(Math.min(tMin - 2, ...valori) - 1);
  const yMax = Math.ceil(Math.max(tMax + 2, ...valori) + 1);
  const t0 = misure[0].ts;
  const durataMin = Math.max((misure[misure.length - 1].ts - t0) / 60, 30);

  const margine = { sx: 40, dx: 12, su: 12, giu: 26 };
  const x = (ts) => margine.sx + ((ts - t0) / 60 / durataMin) * (larghezza - margine.sx - margine.dx);
  const y = (v) => altezza - margine.giu - ((v - yMin) / (yMax - yMin)) * (altezza - margine.su - margine.giu);

  // banda dell'intervallo ammesso
  ctx.fillStyle = "rgba(26, 127, 55, 0.12)";
  ctx.fillRect(margine.sx, y(tMax), larghezza - margine.sx - margine.dx, y(tMin) - y(tMax));
  ctx.strokeStyle = "rgba(26, 127, 55, 0.6)";
  ctx.setLineDash([4, 4]);
  [tMin, tMax].forEach((v) => {
    ctx.beginPath(); ctx.moveTo(margine.sx, y(v)); ctx.lineTo(larghezza - margine.dx, y(v)); ctx.stroke();
  });
  ctx.setLineDash([]);

  // assi ed etichette
  ctx.fillStyle = "#6b7686";
  ctx.textAlign = "right";
  const passoY = Math.max(1, Math.round((yMax - yMin) / 6));
  for (let v = yMin; v <= yMax; v += passoY) ctx.fillText(`${v}°`, margine.sx - 6, y(v) + 4);
  ctx.textAlign = "center";
  const passoX = durataMin > 120 ? 30 : 15;
  for (let m = 0; m <= durataMin; m += passoX) ctx.fillText(`${m} min`, x(t0 + m * 60), altezza - 8);

  // linea
  ctx.strokeStyle = "#8fb3e0";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  misure.forEach((m, i) => (i ? ctx.lineTo(x(m.ts), y(m.valoreDecimi / 10)) : ctx.moveTo(x(m.ts), y(m.valoreDecimi / 10))));
  ctx.stroke();

  // punti: blu online, arancioni offline, bordo rosso se fuori intervallo
  misure.forEach((m) => {
    const v = m.valoreDecimi / 10;
    ctx.beginPath();
    ctx.arc(x(m.ts), y(v), 4, 0, Math.PI * 2);
    ctx.fillStyle = m.offline ? "#e08a00" : "#1d6fd1";
    ctx.fill();
    if (v < tMin || v > tMax) {
      ctx.strokeStyle = "#b3261e";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  });
}

function renderStorico(lotto) {
  if (!lotto) {
    $("tab-storico").innerHTML = "";
    return;
  }
  const mostraGruppi = $("chkMisure").checked;
  $("tab-storico").innerHTML = lotto.storico
    .filter((r) => mostraGruppi || r.evento !== "Gruppo misure")
    .slice()
    .reverse()
    .map((r) => `<tr>
        <td>${new Date(r.ora * 1000).toLocaleTimeString("it-IT")}</td>
        <td>${r.evento}</td>
        <td>${r.attore}</td>
        <td>${r.dettaglio}</td>
        <td class="hash" title="${r.hash}">#${r.blocco} ${r.hash.slice(0, 10)}</td>
      </tr>`)
    .join("");
}

// ======================= AVVIO =======================
inizializza();
setInterval(aggiorna, AGGIORNAMENTO_MS);
