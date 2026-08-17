# Previsione di pioggia a +1 giorno — report di verifica

> Conegliano (TV), 45.89 N / 12.30 E. Dati Open-Meteo Archive (rianalisi ERA5 del
> Copernicus Climate Change Service, ECMWF), CC-BY 4.0.
> Generato da `ml/train_rain_forecast.py` il 17/08/2026.

**Bersaglio:** precipitazione di domani ≥ 1.0 mm. La soglia distingue un evento
agronomicamente rilevante da una traccia, ed è dichiarata prima di misurare.

---

## Il risultato che conta più di tutti

La persistenza — *"domani come oggi"* — è il predittore singolo più forte. Espressa come
**decisione secca 0/1** ottiene un Brier di 0.2948, cioè **BSS
-0.368: peggio del non dire nulla.** La stessa identica informazione,
espressa come **probabilità calibrata** (`P(pioggia|ieri bagnato)` = 0.564,
`P(pioggia|ieri asciutto)` = 0.214), ottiene +0.099.

Uno scarto di 0.467 di Brier Skill Score
**a parità di segnale**, dovuto unicamente alla calibrazione. Non basta avere il predittore giusto:
bisogna esprimerlo come probabilità.

---

## Protocollo

| insieme | finestra | giorni | tasso base |
|---|---|---|---|
| train | 2016-01-07 → 2023-12-31 | 2916 | 0.325 |
| validation | 2024-01-01 → 2024-12-30 | 365 | 0.364 |
| **test** | 2025-01-07 → 2026-08-09 | 580 | 0.314 |

Lo split è **temporale**, mai casuale: un giorno del 2023 non può finire nel test insieme al suo
vicino del 2024. Il test è interamente **posteriore** alla fine dell'addestramento, ed è la stessa
regione temporale da cui il gioco estrae il proprio nastro meteo.

**Perché il training parte dal 2016 e non dal 1996.** La serie non è stazionaria: la frequenza di
giorni piovosi resta su 46–49% dal 1996 al 2015 e scende al 29% nel 2021–2024, con il calo
concentrato sugli eventi deboli (−30% sui giorni ≥1 mm, −3% sui ≥10 mm, **+7% sui ≥20 mm**) e
l'intensità media che sale da 8,2 a 10,2 mm per giorno piovoso. È la firma dell'intensificazione
delle precipitazioni. Addestrare sull'intera serie darebbe un modello tarato su un tasso base del
43% contro il 31% che incontrerà: un bias umido sistematico. Dettagli in `ml/API_NOTES.md` §5.

---

## Baseline prima del modello

Le baseline non sono un contorno: senza, non si sa se il modello valga qualcosa.

| previsore | Brier | BSS vs clim. | PR-AUC | ROC-AUC | POD | FAR | CSI |
|---|---|---|---|---|---|---|---|
| climatologia costante | 0.2156 | +0.000 | — | — | 0.000 | nan | 0.000 |
| climatologia mensile | 0.2117 | +0.018 | 0.379 | 0.588 | 0.154 | 0.548 | 0.130 |
| persistenza secca (0/1) | 0.2948 | -0.368 | 0.429 | 0.658 | 0.533 | 0.470 | 0.362 |
| persistenza calibrata (Markov) | 0.1941 | +0.099 | 0.429 | 0.658 | 0.533 | 0.470 | 0.362 |
| regressione logistica | 0.1700 | +0.211 | 0.588 | 0.792 | 0.401 | 0.387 | 0.320 |
| gradient boosting | 0.1705 | +0.209 | 0.595 | 0.784 | 0.445 | 0.391 | 0.346 |


Sul test, la regressione logistica ottiene il Brier più basso.

---

## Criterio di stop

Fissato **prima** di vedere i risultati, in `ml/API_NOTES.md` §6:

- BSS vs climatologia ≥ **0.167**
- guadagno di BSS sulla persistenza calibrata ≥ **0.050**

La seconda clausola è quella vincolante. Una catena di Markov a due stati, tre righe di codice,
ottiene già +0.099: battere la climatologia non dimostra niente.

**Ottenuto:** BSS +0.211, guadagno +0.112 sulla persistenza. → **SUPERATO**

---

## Coefficienti — il modello ha ritrovato la meteorologia sinottica

Su feature standardizzate, quindi confrontabili fra loro.

| feature | coefficiente | significato |
|---|---|---|
| `pressure_today` | -0.3831 | pressione al livello del mare — bassa = regime perturbato |
| `cloud_today` | +0.3713 | copertura nuvolosa media di oggi |
| `d_rh_1d` | +0.1924 | variazione di umidita' rispetto a ieri — tendenza |
| `tmean_today` | +0.1891 | temperatura media di oggi |
| `rain_today_log` | +0.1819 | pioggia di oggi, log(1+mm) — il predittore singolo piu' forte |
| `rh_today` | +0.1775 | umidita' relativa media di oggi |
| `wet_days_last_7` | +0.1655 | giorni bagnati negli ultimi 7 — stato del regime |
| `cos_doy` | -0.1502 | ciclo annuale (coseno) |
| `wind_speed` | -0.1191 | intensita' media del vento |
| `d_pressure_1d` | -0.1079 | **tendenza barica a 24h** — in calo = fronte in avvicinamento |
| `wind_from_east` | +0.1069 | componente orientale del vento — richiamo adriatico |
| `wind_from_south` | +0.0876 | componente meridionale del vento — scirocco pre-frontale, caldo-umido |
| `rained_today` | +0.0584 | ha piovuto oggi (>=1 mm) — la persistenza in forma binaria |
| `leaf_wetness_today` | -0.0480 | ore di bagnatura fogliare di oggi |
| `sin_doy` | +0.0358 | ciclo annuale (seno) |
| `d_tmean_1d` | +0.0219 | variazione termica rispetto a ieri — avvezione pre-frontale |
| `d_pressure_2d` | -0.0104 | tendenza barica a 48h — durata del calo |

Nessuna regola fisica è stata imposta al modello: sono minimi quadrati su una sigmoide. Eppure i
segni sono **tutti quelli che un previsore si aspetta**:

- **pressione al livello del mare, il coefficiente più forte, negativo** — bassa pressione, regime
  perturbato. È il primo strumento che si guarda in una stazione meteo, e il modello lo ha messo al
  primo posto da solo.
- **tendenza barica a 24 h, negativa** — pressione in calo significa fronte in avvicinamento.
- **copertura nuvolosa, fortemente positiva** — nuvolosità oggi, pioggia domani.
- **vento da est e da sud, entrambi positivi** — richiamo adriatico e scirocco pre-frontale, le due
  correnti che portano aria umida sulla pianura veneta. Il segno è corretto per la geografia
  *specifica* di questo punto, non in generale.
- **temperatura media, positiva** — avvezione calda pre-frontale, lo stesso segnale che era emerso
  nel test su ERA5-Land.

Il predittore "ha piovuto oggi" scende a +0,058: non perché la persistenza non conti, ma perché
umidità, nuvolosità e giorni bagnati recenti la contengono già. È collinearità, e infatti la
regolarizzazione scelta sulla validazione (C = 0.01) è forte proprio per questo.

**Da non sovrainterpretare:** `leaf_wetness_today` esce con segno negativo (−0,048). Non significa
che la bagnatura fogliare riduca la pioggia: è un coefficiente parziale in presenza di umidità e
nuvolosità, con cui è quasi collineare. Un coefficiente piccolo dentro un blocco collineare non si
legge da solo.

---

## Affidabilità

Quando il modello dice 70%, piove il 70% delle volte?

| probabilità prevista | frequenza osservata | n |
|---|---|---|
| 0.07 | 0.06 | 68 |
| 0.14 | 0.08 | 155 |
| 0.24 | 0.30 | 102 |
| 0.34 | 0.37 | 84 |
| 0.45 | 0.60 | 52 |
| 0.55 | 0.59 | 34 |
| 0.65 | 0.62 | 48 |
| 0.74 | 0.59 | 27 |
| 0.84 | 0.70 | 10 |

![curva di affidabilità](reliability.png)

---

## Soglia decisionale

La soglia non è un dettaglio tecnico: governa la regola di trattamento dell'agente. Per la decisione
*"non trattare adesso, sta per piovere"* l'errore costoso è il **mancato allarme** — il fungicida
viene applicato e dilavato — non il falso allarme, che costa solo un rinvio.

| soglia | POD | FAR | CSI | allarmi emessi |
|---|---|---|---|---|
| 0.2 | 0.912 | 0.535 | 0.445 | 357 |
| 0.3 | 0.742 | 0.471 | 0.447 | 255 |
| 0.4 | 0.571 | 0.392 | 0.418 | 171 |
| 0.5 | 0.401 | 0.387 | 0.320 | 119 |
| 0.6 | 0.291 | 0.376 | 0.248 | 85 |
| 0.7 | 0.126 | 0.378 | 0.117 | 37 |

A 0,5 il modello è **più conservativo della persistenza** (POD 0.401 contro
0.533): discrimina meglio, ma alla soglia di default emette meno allarmi. Per l'uso
agronomico la soglia va abbassata, accettando più falsi allarmi in cambio di meno piogge non viste.

---

## Limiti dichiarati

- **Un solo punto di griglia.** A scala di vigneto il meteo è uniforme e il downscaling spaziale
  sarebbe lavoro sprecato — è una scelta, non una dimenticanza.
- **Numerosità effettiva.** 580 giorni di test sono fortemente autocorrelati: i campioni
  indipendenti sono molti meno delle righe, e gli intervalli di confidenza sono più larghi di quanto
  la dimensione del campione suggerisca.
- **Causa della non-stazionarietà.** Con un solo punto e tre decenni non si separa in modo
  definitivo il segnale climatico da un'eventuale disomogeneità della rianalisi. La conseguenza
  operativa è però identica nei due casi, quindi la decisione sulla finestra non dipende dal
  risolvere la questione.
