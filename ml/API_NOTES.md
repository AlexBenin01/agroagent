# Fase 0 — Spike Open-Meteo Archive API

> Verifiche eseguite il 17 agosto 2026, punto **Conegliano (45.89 N, 12.30 E)**.
> Scopo: chiudere le assunzioni del piano *prima* di scrivere codice.

Endpoint: `https://archive-api.open-meteo.com/v1/archive` — nessuna API key, nessuna registrazione.
Il punto richiesto viene agganciato al nodo di griglia ERA5 **45.869946 N, 12.246836 E, quota 64 m**.

---

## 1. Le quattro domande del piano

| Domanda | Risposta | Conseguenza |
|---|---|---|
| `relative_humidity_2m_mean` esiste fra i `daily`? | **Sì**, unità `%` | Niente formula di Magnus, niente `dew_point_2m` |
| Copre il 1996? | **Sì** — e anche il 1950 | Finestra libera |
| Fin dove arriva in avanti? | **Fino a oggi**, senza `null` | Vedi §2 sulla qualità della coda |
| Il free tier regge 29 anni orari? | **Sì, in UNA richiesta**: HTTP 200, **6,9 MB in 10,7 s** | **Il piano B non serve: la bagnatura fogliare storica si fa** |

Il rischio dichiarato come bloccante nel piano (254.000 record orari fuori dal free tier) **non
esiste**. Un anno orario pesa 238 KB in 1,0 s; 29 anni pesano 6,9 MB in 10,7 s.

## 2. Integrità dei dati — controlli superati

29 anni orari (`relative_humidity_2m`, `precipitation`):

```
ore totali        : 254232   (atteso 254232, con gli 8 bisestili '96 '00 '04 '08 '12 '16 '20 '24)
null              : 0 su entrambe le variabili
precipitazioni <0 : 0                  <- il controllo che nel test HyperMeteo trovò il guasto radar
precip min / max  : 0.0 / 26.2 mm/h
RH min / max      : 15 / 100 %
```

**Verifiche fisiche, non solo tecniche:**
- Massimo orario di pioggia: **26,2 mm il 2020-08-03 alle 06:00** — evento convettivo estivo,
  coerente per la pedemontana veneta.
- Giorno più caldo **2022-07-22, 36,2 °C** (l'estate dell'ondata di calore del 2022); più freddo
  **2001-12-14, −17,8 °C** (l'irruzione fredda di dicembre 2001 sulla Pianura Padana). Entrambi
  cadono su eventi reali documentati.
- Ore con RH ≥ 90% per mese: picco a **ottobre (7.077) e novembre (6.857)**, minimo a **luglio
  (3.246) e agosto (3.289)**. È il regime corretto della pianura padana — nebbie autunnali,
  estate secca.

**Nota agronomica non ovvia:** la bagnatura fogliare ha il massimo in autunno, ma la stagione
vegetativa della vite (aprile–luglio) cade nel **minimo** annuale. La pressione di peronospora nel
gioco sarà quindi guidata più dagli episodi piovosi che dall'umidità di fondo.

## 3. Latenza e qualità della coda

L'archivio restituisce dati **fino al giorno stesso**, senza `null` (verificato al 2026-08-17). I
giorni più recenti provengono da ERA5T preliminare anziché da ERA5 definitivo.

**Verifica di omogeneità della coda:** la frequenza di giorni piovosi per anno è
2025 = 32,9% e 2026 (parziale) = 28,4%, contro una media 2015–2024 del 33,8% con range
20,5%–46,7%. Gli anni recenti stanno **dentro** la variabilità storica: nessuna discontinuità di
sorgente. Manteniamo comunque `ARCHIVE_LAG_DAYS = 7` per stare al riparo dalla zona preliminare —
costa nulla.

## 4. ⚠️ Errore di aritmetica nel piano

La finestra `[oggi − 365, oggi − 7]` contiene **359 giorni, non 365** (verificato: 2025-08-17 →
2026-08-10 = 359 righe restituite).

**Correzione:** per un nastro di 365 giorni che finisce a `oggi − 7`, l'inizio è **`oggi − 371`**.

## 5. ⚠️ Non-stazionarietà della serie — cambia la finestra di addestramento

Frequenza di giorni piovosi (≥ 1 mm) per quinquennio:

| periodo | % giorni piovosi | mm/anno |
|---|---|---|
| 1996–2000 | 47,8% | 1450 |
| 2001–2005 | 45,9% | 1397 |
| 2006–2010 | 49,0% | 1541 |
| 2011–2015 | 47,6% | 1525 |
| **2016–2020** | **36,2%** | 1329 |
| **2021–2024** | **29,0%** | 1158 |

Stabile per vent'anni, poi un calo netto. **La causa si legge nella scomposizione per intensità**
(1996–2005 → 2016–2024):

| soglia | prima | dopo | variazione relativa |
|---|---|---|---|
| ≥ 0,2 mm | 60,8% | 46,0% | **−24%** |
| ≥ 1,0 mm | 46,9% | 33,0% | **−30%** |
| ≥ 5,0 mm | 20,6% | 18,3% | −11% |
| ≥ 10,0 mm | 11,1% | 10,7% | −3% |
| ≥ 20,0 mm | 4,5% | 4,8% | **+7%** |

Il calo è **monotono con l'intensità e si inverte in cima**, e l'intensità media nei giorni piovosi
sale da **8,16 a 10,21 mm** (mediana 4,3 → 5,8). È la firma dell'**intensificazione delle
precipitazioni**: meno giorni di pioggia, stessi o più episodi estremi. Un artefatto di
riassimilazione ERA5 si manifesterebbe sul solo drizzle, senza propagarsi coerentemente né
invertirsi a 20 mm.

*Onestà: con un solo punto di griglia e tre decenni non si separa in modo definitivo il segnale
climatico da un'eventuale disomogeneità della rianalisi. Ma la conseguenza operativa è identica nei
due casi, quindi la decisione non dipende dal risolvere la questione.*

**Decisione: la finestra di addestramento diventa il regime recente.**
Train **2016–2023**, validation **2024**, test **post-2024**.

Motivo: il nastro di gioco ha un tasso base del **28,1%**; il regime recente sta al **32,5%**, quello
completo al **43,3%**. Un modello addestrato su 1996–2023 sovrastimerebbe la pioggia in modo
sistematico su tutto il nastro, e il contatore azzeccate/sbagliate mostrerebbe un bias umido
permanente. Meglio una serie **corta e stazionaria** che una lunga e non stazionaria.

Costo: 2.922 coppie giorno→giorno invece di 10.227. Per una logistica a 9 feature è ampiamente
sufficiente — e la lezione del test HyperMeteo era proprio che con dati correlati il modello semplice
è la risposta giusta, non un ripiego.

## 6. ⚠️ Il criterio di stop approvato è troppo debole

Baseline misurate sulle coppie giorno→giorno, target `pioggia domani ≥ 1 mm`:

| baseline | Brier (1996–2023) | BSS | Brier (2016–2023) | BSS |
|---|---|---|---|---|
| climatologia costante | 0,2455 | 0,000 | 0,2195 | 0,000 |
| climatologia mensile | 0,2297 | +0,064 | 0,2116 | +0,036 |
| persistenza secca 0/1 | 0,2980 | **−0,214** | — | — |
| **persistenza calibrata (Markov 2 stati)** | 0,2076 | **+0,154** | 0,1937 | **+0,117** |

`P(bagnato\|bagnato) = 0,557` contro `P(bagnato\|asciutto) = 0,214` nel regime recente: **34,3 punti
di spread**. La persistenza è un predittore fortissimo, come previsto.

**Il criterio approvato — BSS ≥ 0,10 vs climatologia — è superato da una catena di Markov a due
stati scritta in tre righe.** Lascerebbe passare un modello privo di valore aggiunto.

**Criterio corretto: BSS ≥ 0,167 vs climatologia**, cioè **battere la persistenza calibrata di almeno
0,05 di BSS** sul test post-2024. La clausola vincolante è sempre stata la seconda; ora ha un numero.

## 7. Il risultato più interessante emerso finora

La persistenza **secca** (0/1) ottiene **BSS −0,214**: è *peggiore del non dire nulla*. La stessa
identica informazione, espressa come probabilità calibrata, ottiene **+0,154**. Uno scarto di 0,37
di BSS a parità di segnale, dovuto **solo alla calibrazione**.

È la lezione del documento — *"l'accuracy è una trappola"* — in una forma nuova e misurata: non basta
avere il predittore giusto, bisogna esprimerlo come probabilità. Va in apertura di `REPORT.md`.

## 8. Licenza e attribuzione

Dati Open-Meteo, **CC-BY 4.0**, basati sulla rianalisi **ERA5 / ERA5-Land del Copernicus Climate
Change Service (C3S), ECMWF**. Nota di attribuzione obbligatoria nel README, perché i CSV finiscono
in un repository pubblico.

---

## Riepilogo delle modifiche al piano

1. ~~Piano B per la bagnatura fogliare~~ — non serve, il free tier regge.
2. Nastro: inizio a **`oggi − 371`**, non `oggi − 365`.
3. Training: **2016–2023** (era 1996–2023), validation 2024, test post-2024.
4. Criterio di stop: **BSS ≥ 0,167 vs climatologia** (era ≥ 0,10).
5. Il CSV di training si chiama `veneto_daily_2016_2024.csv`; `TRAIN_END_DATE = 2024-12-31` resta.
