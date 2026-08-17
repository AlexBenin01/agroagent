# AgroAgent — evoluzione della parte precipitazioni con ML leggero

> Documento di contesto, 17 agosto 2026. Serve a riprendere il lavoro senza rileggere tutto.

---

## 1. Da dove veniamo

**6 agosto 2026** — colloquio tecnico con **HyperMeteo** (Padova, ~25 persone, gruppo TERNA +
Bonifiche Ferraresi). Producono dataset meteo-climatici da rianalisi, spazializzati su griglie ad
alta risoluzione, per energia / agricoltura / assicurativo. Team di fisici dell'atmosfera,
statistici e data scientist. Al conoscitivo l'HR aveva segnalato mancanza di esperienza in DS.

Nei giorni precedenti ho costruito il progetto in `GitHub/Copernicus` per colmare il gap, e ho
consegnato il **test pratico** che mi avevano assegnato (previsione di pioggia a +24h su un anno
di dati a 1 km, `colloquio/INTERVIEW_AI_HYPERMETEO.ipynb`).

**Obiettivo di questa nuova fase**: far evolvere AgroAgent introducendo ML leggero sulle
precipitazioni, per avere qualcosa di concreto e continuativo da mostrare a HyperMeteo.

*(Da chiarire: com'è andato il colloquio, che feedback è arrivato, e se c'è un canale aperto per
ricontattarli. Cambia il tono del deliverable — portfolio pubblico vs follow-up mirato.)*

---

## 2. Cosa ho imparato e posso difendere

Sono i risultati **misurati**, non letture. Vanno riusati come argomenti.

**Sul dato**
- Il mancante si nasconde nei numeri validi. Nel dataset del test la precipitazione aveva minimo
  −1.00 mm e **zero NaN dichiarati**: un blocco 40×40 celle per 50 giorni consecutivi, guasto radar
  simulato. Prima regola: guardare i valori, non solo le dimensioni.
- La verifica che conta è **fisica**, non tecnica. Su ERA5-Land il minimo della serie di Padova
  cadeva l'11/1/2017 (ondata di gelo reale) e il massimo il 4/8/2017 (anticiclone Lucifero).

**Sulla valutazione**
- **L'accuracy è una trappola** su eventi sbilanciati: con 28% di giorni piovosi, "non piove mai"
  prende il 72% e la persistenza il 72,45%. Si usano PR-AUC, Brier score, **Brier Skill Score**,
  e i punteggi di contingenza meteo **POD / FAR / CSI**.
- La baseline viene **prima** del modello: persistenza e climatologia. Senza, non sai se il modello
  vale qualcosa.

**Sul metodo**
- La numerosità campionaria vera non è il numero di righe. Nel test: 963.000 righe ma **267 giorni
  indipendenti**, perché le due metà del dominio (270 km) sono correlate a **0,88** — una
  perturbazione le copre entrambe. Da qui: niente split spaziale, e capacità del modello ridotta.
- Conseguenza misurata: il **gradient boosting overfittava** (train ROC 0,824 → test 0,697) al punto
  da perdere contro una singola feature grezza. La **regressione logistica** ha vinto
  (test ROC 0,752, PR-AUC 0,490, BSS +0,19). *Con poche centinaia di campioni effettivi, il modello
  semplice è la risposta giusta, non un ripiego.*
- Il segnale sta nel **contesto spaziale** (pioggia media entro ~50 km oggi), non nella memoria
  della singola cella. E i coefficienti hanno ritrovato da soli l'**avvezione calda pre-frontale**.
- Il leakage va eliminato **per principio**: non puoi sapere in anticipo se in quel dataset varrà
  il 3% o il 50%.

**Materiale già pronto in `GitHub/Copernicus`**
- `data/` — ERA5-Land, t2m oraria, Veneto, 2015–2024, 87.672 ore verificate senza buchi
- `train/` — esercizi su downscaling, leakage, pipeline sklearn, e cosa serve per andare a 1 km
- `colloquio/` — il notebook consegnato
- `Prova/` — download e prime esplorazioni

---

## 3. AgroAgent oggi: dov'è esattamente il buco

AgroAgent è un vigneto simulato 10×10 supervisionato da un agente LangGraph ReAct che agisce solo
tramite 13 tool MCP. La malattia si diffonde **in funzione del meteo** e del contagio.

Tutto il meteo nasce da `mcp_server/weather_gen.py`, che in 20 righe fa così:

```python
raining = rng.random() < 0.3
rainfall_mm = round(rng.expovariate(1 / 8.0), 1) if raining else 0.0
```

**I tre difetti, in ordine di gravità:**

1. **Nessuna memoria temporale.** Ogni giorno è estratto indipendentemente dagli altri. È il difetto
   più grave, perché la pioggia reale *persiste*: nei dati veri "piove oggi" è il singolo predittore
   più forte di "piove domani" (AUC 0,70). Un simulatore senza autocorrelazione produce sequenze
   meteorologicamente impossibili — asciutto/piovoso/asciutto a giorni alterni — e quindi una
   dinamica di malattia falsa.
2. **Nessuna stagionalità.** Probabilità fissa al 30% tutto l'anno. Nei dati reali si va dal 9% di
   novembre al 46% di maggio. *(Il 30% è però vicino al 28% misurato come media annua: la
   calibrazione media è ragionevole, è la struttura che manca.)*
3. **Temperatura senza persistenza né ciclo annuale**, gaussiana indipendente giorno per giorno.

**Cosa invece NON è un difetto:** il meteo è uniforme su tutto il campo, e a scala di vigneto è
fisicamente corretto. **Qui non serve downscaling spaziale** — sarebbe lavoro sprecato, per quanto
tentante visto quello che ho studiato. Va detto esplicitamente per non cadere nella trappola di
riusare il martello sbagliato.

---

## 4. Cosa costruire

Due pezzi distinti. Il secondo è quello che vale.

### 4a. Simulatore meteo calibrato sui dati reali

Sostituire il generatore i.i.d. con uno che riproduca la struttura vera, **calibrato sui dati
ERA5-Land già scaricati**:

- **catena di Markov a due stati** per l'occorrenza (asciutto/piovoso) con probabilità di
  transizione P(bagnato|bagnato) e P(bagnato|asciutto) stimate dai dati, **variabili per mese**.
  È il modello standard in letteratura agro-climatica ed è tre righe di codice.
- **quantità** condizionata alla pioggia: gamma o esponenziale con parametri per mese, non fissi.
- **temperatura** con ciclo annuale (seno/coseno) più residuo autocorrelato AR(1), invece di
  gaussiana indipendente.

Costo basso, guadagno alto: la simulazione diventa realistica e la dinamica della malattia
credibile. Ed è difendibile con i numeri della calibrazione.

### 4b. Un tool MCP di previsione probabilistica ← **il pezzo che conta**

Oggi l'agente **reagisce** al meteo. Con una previsione può **pianificare**:

> "Non trattare adesso: 78% di probabilità di pioggia domani, il fungicida verrebbe dilavato."
> "Salta l'irrigazione: piove nelle prossime 24h."

Un nuovo tool, es. `get_rain_forecast(days_ahead=1)`, che restituisce una **probabilità calibrata**,
non un sì/no. Sotto: una **regressione logistica** sulle stesse feature che hanno funzionato nel test
(pioggia di oggi e dei giorni scorsi, giorni bagnati negli ultimi 7, stato termico e sua variazione),
addestrata offline e serializzata — nessuna dipendenza pesante, nessun training a runtime.

Perché è la mossa giusta:
- è **previsione**, che è il mestiere di HyperMeteo, non simulazione
- cambia il **comportamento dell'agente** in modo osservabile: è una feature di prodotto, non un
  esercizio incollato di lato
- resta **leggera**: un `.joblib` di pochi KB dentro un tool MCP
- si presta a essere **verificata**: il simulatore genera la verità, quindi si può mostrare
  affidabilità e skill score sulle previsioni fatte durante una partita

### 4c. Verifica in-app

Un piccolo pannello o un tool che confronti previsioni emesse e osservato accumulato durante la
simulazione, riportando Brier Skill Score e curva di affidabilità rispetto alla climatologia.
**La verifica è parte del prodotto, non un dopo** — è la cosa che un'azienda meteo guarda per prima.

---

## 5. Perché questo mi fa notare

Il punto non è "so usare scikit-learn". È mostrare tre cose che al colloquio erano il gap:

1. **Metodo su dati spaziotemporali** — baseline prima del modello, split che rispetta il tempo,
   metriche di verifica meteorologiche e non accuracy.
2. **Onestà nei numeri** — riportare che il modello lineare batte il boosting, e perché; riportare
   il protocollo di validazione più severo e non quello più lusinghiero.
3. **Il mio vantaggio vero** — architettura, MCP, Docker, servizi. Un team di fisici e statistici
   spesso ha esattamente quel buco. AgroAgent dimostra che so **mettere un modello dentro un
   sistema che gira**, che è diverso dal farlo girare in un notebook.

Il messaggio implicito, se si arriva a un follow-up: *"dopo il test ho continuato. Ecco dove l'ho
messo a lavorare davvero."*

---

## 6. Ordine di attacco proposto

1. Calibrare la catena di Markov e le distribuzioni mensili sui dati ERA5-Land già presenti in
   `Copernicus/data/`, e **verificare** che il simulatore riproduca autocorrelazione e stagionalità
   osservate (confronto diretto simulato vs reale).
2. Sostituire `weather_gen.py` mantenendo la stessa firma, così il resto del sistema non cambia.
3. Addestrare offline il modello di previsione, serializzarlo, aggiungere il tool MCP.
4. Aggiornare il prompt dell'agente perché usi la previsione nelle decisioni di trattamento.
5. Aggiungere la verifica e un breve README tecnico con i numeri onesti.

**Nota di scoping**: i passi 1–3 sono il cuore. Se il tempo stringe, si taglia il 4 e il 5, non il
rigore dei primi tre.

---

## 7. Cose da decidere prima di partire

- Il simulatore va calibrato sul **Veneto** (coerente con il vigneto e con i dati che ho) o su
  un'area configurabile?
- La previsione deve prevedere il **meteo simulato** (chiuso e verificabile) o agganciarsi a dati
  reali? La prima è più onesta e più dimostrabile; la seconda è più "vera" ma introduce dipendenze
  di rete e latenza.
- Serve anche la previsione di **umidità/bagnatura fogliare**, che per la peronospora conta più
  della pioggia in sé? Aumenta il valore agronomico ma allarga lo scope.
