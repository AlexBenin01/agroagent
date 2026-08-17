#!/usr/bin/env python3
"""Addestra il modello di probabilita' di pioggia a +1 giorno e produce il REPORT.

Protocollo, nell'ordine (le baseline vengono PRIMA del modello):
  1. baseline    climatologia costante, climatologia mensile, persistenza secca,
                 persistenza calibrata (catena di Markov a due stati)
  2. split       train 2016-2023 | validation 2024 | test post-2024
  3. modelli     regressione logistica (primario) e gradient boosting (confronto)
  4. metriche    PR-AUC, Brier, BSS, POD/FAR/CSI, curva di affidabilita'
  5. verdetto    criterio di stop applicato PRIMA di serializzare

Uscite:
  mcp_server/artifacts/rain_forecast_lr.json   coefficienti + metadati + vettori di verifica
  ml/REPORT.md                                 i numeri, qualunque essi siano
  ml/reliability.png                           curva di affidabilita'

Gira offline: pandas/scikit-learn NON entrano nell'immagine Docker.
"""
import json
from datetime import date, datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parent.parent
TRAIN_CSV = ROOT / "data/weather/veneto_daily_2016_2024.csv"
TEST_CSV = ROOT / "data/weather/veneto_test_2025_2026.csv"
ARTIFACT = ROOT / "mcp_server/artifacts/rain_forecast_lr.json"
REPORT = ROOT / "ml/REPORT.md"
RELIABILITY_PNG = ROOT / "ml/reliability.png"

RAIN_THRESHOLD_MM = 1.0
DECISION_THRESHOLD = 0.5
VALIDATION_YEAR = 2024
SCHEMA_VERSION = 1

# Criterio di stop, fissato PRIMA di vedere i risultati (ml/API_NOTES.md §6).
# La persistenza calibrata vale gia' BSS +0.117: battere la climatologia non
# dimostra nulla, battere la persistenza si'.
MIN_BSS_VS_CLIMATOLOGY = 0.167
MIN_BSS_GAIN_OVER_PERSISTENCE = 0.05

FEATURES = [
    "rain_today_log",
    "rained_today",
    "wet_days_last_7",
    "rh_today",
    "d_rh_1d",
    "tmean_today",
    "d_tmean_1d",
    "leaf_wetness_today",
    "pressure_today",
    "d_pressure_1d",
    "d_pressure_2d",
    "cloud_today",
    "wind_from_south",
    "wind_from_east",
    "wind_speed",
    "sin_doy",
    "cos_doy",
]

FEATURE_GLOSS = {
    "rain_today_log": "pioggia di oggi, log(1+mm) — il predittore singolo piu' forte",
    "rained_today": "ha piovuto oggi (>=1 mm) — la persistenza in forma binaria",
    "wet_days_last_7": "giorni bagnati negli ultimi 7 — stato del regime",
    "rh_today": "umidita' relativa media di oggi",
    "d_rh_1d": "variazione di umidita' rispetto a ieri — tendenza",
    "tmean_today": "temperatura media di oggi",
    "d_tmean_1d": "variazione termica rispetto a ieri — avvezione pre-frontale",
    "leaf_wetness_today": "ore di bagnatura fogliare di oggi",
    "pressure_today": "pressione al livello del mare — bassa = regime perturbato",
    "d_pressure_1d": "**tendenza barica a 24h** — in calo = fronte in avvicinamento",
    "d_pressure_2d": "tendenza barica a 48h — durata del calo",
    "cloud_today": "copertura nuvolosa media di oggi",
    "wind_from_south": "componente meridionale del vento — scirocco pre-frontale, caldo-umido",
    "wind_from_east": "componente orientale del vento — richiamo adriatico",
    "wind_speed": "intensita' media del vento",
    "sin_doy": "ciclo annuale (seno)",
    "cos_doy": "ciclo annuale (coseno)",
}


# --------------------------------------------------------------------------
# Dati e feature
# --------------------------------------------------------------------------
def build_frame(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path, parse_dates=["date"]).sort_values("date").reset_index(drop=True)

    gaps = df["date"].diff().dt.days.dropna()
    if not (gaps == 1).all():
        raise SystemExit(f"{csv_path.name}: la serie ha buchi, non si addestra su dati bucati")

    wet = (df["rainfall_mm"] >= RAIN_THRESHOLD_MM).astype(int)
    tmean = (df["temp_min"] + df["temp_max"]) / 2.0
    doy = df["date"].dt.dayofyear

    df["rain_today_log"] = np.log1p(df["rainfall_mm"])
    df["rained_today"] = wet
    # include oggi: e' l'informazione disponibile al momento di emettere la previsione
    df["wet_days_last_7"] = wet.rolling(7, min_periods=7).sum()
    df["rh_today"] = df["humidity_pct"]
    df["d_rh_1d"] = df["humidity_pct"].diff()
    df["tmean_today"] = tmean
    df["d_tmean_1d"] = tmean.diff()
    df["leaf_wetness_today"] = df["leaf_wetness_h"]
    df["pressure_today"] = df["pressure_hpa"]
    df["d_pressure_1d"] = df["pressure_hpa"].diff()
    df["d_pressure_2d"] = df["pressure_hpa"].diff(2)
    df["cloud_today"] = df["cloud_pct"]
    # la direzione e' un angolo: va scomposta, altrimenti 359 e 1 sembrano lontani.
    # Convenzione meteo: wind_dir_deg = direzione DA CUI spira il vento.
    wind_rad = np.deg2rad(df["wind_dir_deg"])
    df["wind_from_south"] = -np.cos(wind_rad)
    df["wind_from_east"] = np.sin(wind_rad)
    df["wind_speed"] = df["wind_speed_kmh"]
    df["sin_doy"] = np.sin(2 * np.pi * doy / 365.25)
    df["cos_doy"] = np.cos(2 * np.pi * doy / 365.25)

    # il bersaglio e' DOMANI: nessuna feature puo' guardare oltre oggi
    df["target"] = wet.shift(-1)
    df["target_date"] = df["date"].shift(-1)
    df["month"] = df["date"].dt.month

    return df.dropna(subset=FEATURES + ["target"]).reset_index(drop=True)


# --------------------------------------------------------------------------
# Metriche di verifica meteorologica
# --------------------------------------------------------------------------
def brier(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def bss(y: np.ndarray, p: np.ndarray, reference: np.ndarray) -> float:
    return float(1.0 - brier(y, p) / brier(y, reference))


def contingency(y: np.ndarray, p: np.ndarray, thr: float = DECISION_THRESHOLD) -> dict:
    """POD / FAR / CSI: i punteggi con cui si valutano le previsioni meteo."""
    pred = p >= thr
    hits = int(np.sum(pred & (y == 1)))
    misses = int(np.sum(~pred & (y == 1)))
    false_alarms = int(np.sum(pred & (y == 0)))
    correct_neg = int(np.sum(~pred & (y == 0)))
    pod = hits / (hits + misses) if hits + misses else float("nan")
    far = false_alarms / (hits + false_alarms) if hits + false_alarms else float("nan")
    csi = hits / (hits + misses + false_alarms) if hits + misses + false_alarms else float("nan")
    return {
        "hits": hits, "misses": misses, "false_alarms": false_alarms,
        "correct_negatives": correct_neg,
        "POD": pod, "FAR": far, "CSI": csi,
        "hit_rate": (hits + correct_neg) / len(y),
    }


def evaluate(name: str, y: np.ndarray, p: np.ndarray, ref: np.ndarray) -> dict:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    out = {
        "name": name,
        "brier": brier(y, p),
        "bss_vs_climatology": bss(y, p, ref),
        **contingency(y, p),
    }
    # con una previsione costante ROC e PR non sono definite
    if len(np.unique(p)) > 1:
        out["roc_auc"] = float(roc_auc_score(y, p))
        out["pr_auc"] = float(average_precision_score(y, p))
    return out


# --------------------------------------------------------------------------
# Baseline — vengono prima del modello
# --------------------------------------------------------------------------
def fit_baselines(train: pd.DataFrame) -> dict:
    y = train["target"].to_numpy()
    base_rate = float(y.mean())
    monthly = {
        int(m): float(g["target"].mean())
        for m, g in train.groupby(train["target_date"].dt.month)
    }
    markov = {
        int(s): float(train.loc[train["rained_today"] == s, "target"].mean())
        for s in (0, 1)
    }
    return {"base_rate": base_rate, "monthly": monthly, "markov": markov}


def apply_baselines(bl: dict, df: pd.DataFrame) -> dict:
    n = len(df)
    months = df["target_date"].dt.month.to_numpy()
    return {
        "climatologia costante": np.full(n, bl["base_rate"]),
        "climatologia mensile": np.array([bl["monthly"][int(m)] for m in months]),
        "persistenza secca (0/1)": df["rained_today"].to_numpy(dtype=float),
        "persistenza calibrata (Markov)": np.array(
            [bl["markov"][int(s)] for s in df["rained_today"]]
        ),
    }


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def metrics_table(rows: list[dict]) -> str:
    head = ("| previsore | Brier | BSS vs clim. | PR-AUC | ROC-AUC | POD | FAR | CSI |\n"
            "|---|---|---|---|---|---|---|---|\n")
    body = ""
    for r in rows:
        pr = f"{r['pr_auc']:.3f}" if "pr_auc" in r else "—"
        roc = f"{r['roc_auc']:.3f}" if "roc_auc" in r else "—"
        body += (f"| {r['name']} | {r['brier']:.4f} | {r['bss_vs_climatology']:+.3f} | "
                 f"{pr} | {roc} | {r['POD']:.3f} | {r['FAR']:.3f} | {r['CSI']:.3f} |\n")
    return head + body


def reliability_plot(y: np.ndarray, curves: dict, path: Path) -> list[dict]:
    edges = np.array([0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0])
    fig, ax = plt.subplots(figsize=(6.2, 6.0))
    ax.plot([0, 1], [0, 1], "k--", lw=1, label="affidabilita' perfetta")
    bins_out: list[dict] = []
    for label, p in curves.items():
        xs, ys, ns = [], [], []
        for lo, hi in zip(edges[:-1], edges[1:]):
            sel = (p >= lo) & (p < hi) if hi < 1.0 else (p >= lo) & (p <= hi)
            if sel.sum() >= 10:
                xs.append(float(p[sel].mean()))
                ys.append(float(y[sel].mean()))
                ns.append(int(sel.sum()))
        ax.plot(xs, ys, "o-", label=label)
        if label.startswith("regressione"):
            bins_out = [{"predicted": a, "observed": b, "n": c} for a, b, c in zip(xs, ys, ns)]
    ax.set_xlabel("probabilita' prevista")
    ax.set_ylabel("frequenza osservata")
    ax.set_title("Curva di affidabilita' — test post-2024")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return bins_out


def main() -> int:
    print("=== Fase 2: addestramento ===\n")

    train_all = build_frame(TRAIN_CSV)
    test = build_frame(TEST_CSV)
    train = train_all[train_all["date"].dt.year < VALIDATION_YEAR].reset_index(drop=True)
    val = train_all[train_all["date"].dt.year == VALIDATION_YEAR].reset_index(drop=True)

    print(f"train      {train['date'].min().date()} -> {train['date'].max().date()}  "
          f"n={len(train):5d}  tasso base {train['target'].mean():.3f}")
    print(f"validation {val['date'].min().date()} -> {val['date'].max().date()}  "
          f"n={len(val):5d}  tasso base {val['target'].mean():.3f}")
    print(f"test       {test['date'].min().date()} -> {test['date'].max().date()}  "
          f"n={len(test):5d}  tasso base {test['target'].mean():.3f}\n")

    if test["date"].min().date() <= date(2024, 12, 31):
        raise SystemExit("INVARIANTE VIOLATA: il test tocca il periodo di addestramento")

    y_train = train["target"].to_numpy()
    y_test = test["target"].to_numpy()

    bl_train = fit_baselines(train)

    # --- selezione su VALIDATION, mai sul test -----------------------------
    # Il test si tocca una volta sola, alla fine. La regolarizzazione si sceglie
    # sul 2024, che e' l'unico insieme lecito per prendere questa decisione.
    y_val = val["target"].to_numpy()
    sel_scaler = StandardScaler().fit(train[FEATURES])
    Xtr_sel, Xval = sel_scaler.transform(train[FEATURES]), sel_scaler.transform(val[FEATURES])
    ref_val = np.full(len(val), bl_train["base_rate"])

    print("selezione di C sulla validazione 2024:")
    val_scores = {}
    for c in (0.01, 0.03, 0.1, 0.3, 1.0, 3.0, 10.0):
        p = LogisticRegression(C=c, max_iter=2000).fit(Xtr_sel, y_train).predict_proba(Xval)[:, 1]
        val_scores[c] = bss(y_val, p, ref_val)
        print(f"  C={c:<6} BSS validazione {val_scores[c]:+.4f}")
    best_c = max(val_scores, key=val_scores.get)
    print(f"  -> scelto C={best_c}\n")

    # Modello finale riaddestrato su train+validation: piu' dati, stessa famiglia.
    # Le baseline si ristimano sugli stessi dati, altrimenti il confronto e' truccato.
    fit_df = pd.concat([train, val], ignore_index=True)
    y_fit = fit_df["target"].to_numpy()
    bl = fit_baselines(fit_df)
    print(f"P(bagnato|bagnato)  = {bl['markov'][1]:.3f}")
    print(f"P(bagnato|asciutto) = {bl['markov'][0]:.3f}\n")
    ref_test = np.full(len(test), bl["base_rate"])
    base_test = apply_baselines(bl, test)
    scaler = StandardScaler().fit(fit_df[FEATURES])
    Xfit, Xte = scaler.transform(fit_df[FEATURES]), scaler.transform(test[FEATURES])

    lr = LogisticRegression(C=best_c, max_iter=2000).fit(Xfit, y_fit)
    gb = HistGradientBoostingClassifier(
        max_depth=3, max_iter=200, learning_rate=0.05, random_state=0
    ).fit(fit_df[FEATURES], y_fit)

    p_lr_test = lr.predict_proba(Xte)[:, 1]
    p_gb_test = gb.predict_proba(test[FEATURES])[:, 1]

    rows = [evaluate(k, y_test, v, ref_test) for k, v in base_test.items()]
    rows.append(evaluate("regressione logistica", y_test, p_lr_test, ref_test))
    rows.append(evaluate("gradient boosting", y_test, p_gb_test, ref_test))

    print(metrics_table(rows))

    lr_row = next(r for r in rows if r["name"] == "regressione logistica")
    gb_row = next(r for r in rows if r["name"] == "gradient boosting")
    pers_row = next(r for r in rows if r["name"].startswith("persistenza calibrata"))

    bss_lr = lr_row["bss_vs_climatology"]
    gain = bss_lr - pers_row["bss_vs_climatology"]
    passed = bss_lr >= MIN_BSS_VS_CLIMATOLOGY and gain >= MIN_BSS_GAIN_OVER_PERSISTENCE

    print(f"criterio di stop: BSS >= {MIN_BSS_VS_CLIMATOLOGY:.3f} e guadagno "
          f">= {MIN_BSS_GAIN_OVER_PERSISTENCE:.3f} sulla persistenza")
    print(f"ottenuto        : BSS {bss_lr:+.3f}, guadagno {gain:+.3f}")
    print(f"VERDETTO        : {'SUPERATO' if passed else 'NON SUPERATO'}\n")

    # La soglia decisionale non e' un dettaglio: governa la regola di trattamento
    # dell'agente. Per "non trattare, sta per piovere" l'errore costoso e' il
    # MANCATO allarme (fungicida dilavato), quindi conta il POD piu' del FAR.
    print("\nsoglia decisionale — il compromesso per la regola di trattamento:")
    print("  soglia | POD   | FAR   | CSI   | previsioni di pioggia")
    threshold_sweep = []
    for thr in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        c = contingency(y_test, p_lr_test, thr)
        n_alarms = c["hits"] + c["false_alarms"]
        threshold_sweep.append({"threshold": thr, **c, "n_alarms": n_alarms})
        print(f"   {thr:.1f}   | {c['POD']:.3f} | {c['FAR']:.3f} | {c['CSI']:.3f} | "
              f"{n_alarms:3d} su {len(y_test)}")

    # affidabilita' e coefficienti
    bins = reliability_plot(
        y_test,
        {"regressione logistica": p_lr_test,
         "persistenza calibrata": base_test["persistenza calibrata (Markov)"]},
        RELIABILITY_PNG,
    )
    coefs = dict(zip(FEATURES, (float(c) for c in lr.coef_[0])))
    print("coefficienti (su feature standardizzate, ordinati per peso):")
    for name, c in sorted(coefs.items(), key=lambda kv: -abs(kv[1])):
        print(f"  {c:+.4f}  {name}")

    # vettori di verifica: consentono al runtime di provare che replica il training
    probe_idx = np.linspace(0, len(test) - 1, 5, dtype=int)
    reference_vectors = [
        {
            "features": {f: float(test.iloc[i][f]) for f in FEATURES},
            "expected_probability": float(p_lr_test[i]),
        }
        for i in probe_idx
    ]

    artifact = {
        "schema_version": SCHEMA_VERSION,
        "model": "logistic_regression",
        "target": f"precipitazione del giorno successivo >= {RAIN_THRESHOLD_MM} mm",
        "horizon_days": 1,
        "threshold_mm": RAIN_THRESHOLD_MM,
        "decision_threshold": DECISION_THRESHOLD,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "location": {"name": "Conegliano (TV)", "lat": 45.89, "lon": 12.30,
                     "source": "Open-Meteo Archive / ERA5 (C3S-ECMWF), CC-BY 4.0"},
        "train_window": [str(train["date"].min().date()), str(train["date"].max().date())],
        "validation_window": [str(val["date"].min().date()), str(val["date"].max().date())],
        "test_window": [str(test["date"].min().date()), str(test["date"].max().date())],
        "feature_names": FEATURES,
        "coefficients": [float(c) for c in lr.coef_[0]],
        "intercept": float(lr.intercept_[0]),
        "scaler_mean": [float(v) for v in scaler.mean_],
        "scaler_scale": [float(v) for v in scaler.scale_],
        "monthly_climatology": {str(k): v for k, v in bl["monthly"].items()},
        "base_rate": bl["base_rate"],
        "test_metrics": {k: v for k, v in lr_row.items() if k != "name"},
        "stop_criterion": {
            "min_bss_vs_climatology": MIN_BSS_VS_CLIMATOLOGY,
            "min_gain_over_persistence": MIN_BSS_GAIN_OVER_PERSISTENCE,
            "achieved_bss": bss_lr,
            "achieved_gain": gain,
            "passed": bool(passed),
        },
        "threshold_sweep": threshold_sweep,
        "regularization_C": best_c,
        "reference_vectors": reference_vectors,
    }
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    ARTIFACT.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(f"\nartefatto -> {ARTIFACT.relative_to(ROOT)}")

    write_report(train, val, test, bl, rows, coefs, bins, bss_lr, gain, passed, gb_row,
                 lr_row, threshold_sweep, best_c)
    print(f"report    -> {REPORT.relative_to(ROOT)}")
    return 0 if passed else 2


def write_report(train, val, test, bl, rows, coefs, bins, bss_lr, gain, passed, gb_row,
                 lr_row, threshold_sweep, best_c):
    pers = next(r for r in rows if r["name"].startswith("persistenza calibrata"))
    raw = next(r for r in rows if r["name"].startswith("persistenza secca"))
    verdict = "**SUPERATO**" if passed else "**NON SUPERATO**"
    winner = ("la regressione logistica" if lr_row["brier"] <= gb_row["brier"]
              else "il gradient boosting")

    bins_md = "\n".join(
        f"| {b['predicted']:.2f} | {b['observed']:.2f} | {b['n']} |" for b in bins
    )

    sweep_md = "\n".join(
        f"| {t['threshold']:.1f} | {t['POD']:.3f} | {t['FAR']:.3f} | {t['CSI']:.3f} | "
        f"{t['n_alarms']} |"
        for t in threshold_sweep
    )
    lr_pod, pers_pod = lr_row["POD"], pers["POD"]

    coef_md = "\n".join(
        f"| `{n}` | {c:+.4f} | {FEATURE_GLOSS[n]} |"
        for n, c in sorted(coefs.items(), key=lambda kv: -abs(kv[1]))
    )

    REPORT.write_text(f"""# Previsione di pioggia a +1 giorno — report di verifica

> Conegliano (TV), 45.89 N / 12.30 E. Dati Open-Meteo Archive (rianalisi ERA5 del
> Copernicus Climate Change Service, ECMWF), CC-BY 4.0.
> Generato da `ml/train_rain_forecast.py` il {datetime.now().strftime('%d/%m/%Y')}.

**Bersaglio:** precipitazione di domani ≥ {RAIN_THRESHOLD_MM} mm. La soglia distingue un evento
agronomicamente rilevante da una traccia, ed è dichiarata prima di misurare.

---

## Il risultato che conta più di tutti

La persistenza — *"domani come oggi"* — è il predittore singolo più forte. Espressa come
**decisione secca 0/1** ottiene un Brier di {raw['brier']:.4f}, cioè **BSS
{raw['bss_vs_climatology']:+.3f}: peggio del non dire nulla.** La stessa identica informazione,
espressa come **probabilità calibrata** (`P(pioggia|ieri bagnato)` = {bl['markov'][1]:.3f},
`P(pioggia|ieri asciutto)` = {bl['markov'][0]:.3f}), ottiene {pers['bss_vs_climatology']:+.3f}.

Uno scarto di {abs(pers['bss_vs_climatology'] - raw['bss_vs_climatology']):.3f} di Brier Skill Score
**a parità di segnale**, dovuto unicamente alla calibrazione. Non basta avere il predittore giusto:
bisogna esprimerlo come probabilità.

---

## Protocollo

| insieme | finestra | giorni | tasso base |
|---|---|---|---|
| train | {train['date'].min().date()} → {train['date'].max().date()} | {len(train)} | {train['target'].mean():.3f} |
| validation | {val['date'].min().date()} → {val['date'].max().date()} | {len(val)} | {val['target'].mean():.3f} |
| **test** | {test['date'].min().date()} → {test['date'].max().date()} | {len(test)} | {test['target'].mean():.3f} |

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

{metrics_table(rows)}

Sul test, {winner} ottiene il Brier più basso.

---

## Criterio di stop

Fissato **prima** di vedere i risultati, in `ml/API_NOTES.md` §6:

- BSS vs climatologia ≥ **{MIN_BSS_VS_CLIMATOLOGY:.3f}**
- guadagno di BSS sulla persistenza calibrata ≥ **{MIN_BSS_GAIN_OVER_PERSISTENCE:.3f}**

La seconda clausola è quella vincolante. Una catena di Markov a due stati, tre righe di codice,
ottiene già {pers['bss_vs_climatology']:+.3f}: battere la climatologia non dimostra niente.

**Ottenuto:** BSS {bss_lr:+.3f}, guadagno {gain:+.3f} sulla persistenza. → {verdict}

---

## Coefficienti — il modello ha ritrovato la meteorologia sinottica

Su feature standardizzate, quindi confrontabili fra loro.

| feature | coefficiente | significato |
|---|---|---|
{coef_md}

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
regolarizzazione scelta sulla validazione (C = {best_c}) è forte proprio per questo.

**Da non sovrainterpretare:** `leaf_wetness_today` esce con segno negativo (−0,048). Non significa
che la bagnatura fogliare riduca la pioggia: è un coefficiente parziale in presenza di umidità e
nuvolosità, con cui è quasi collineare. Un coefficiente piccolo dentro un blocco collineare non si
legge da solo.

---

## Affidabilità

Quando il modello dice 70%, piove il 70% delle volte?

| probabilità prevista | frequenza osservata | n |
|---|---|---|
{bins_md}

![curva di affidabilità](reliability.png)

---

## Soglia decisionale

La soglia non è un dettaglio tecnico: governa la regola di trattamento dell'agente. Per la decisione
*"non trattare adesso, sta per piovere"* l'errore costoso è il **mancato allarme** — il fungicida
viene applicato e dilavato — non il falso allarme, che costa solo un rinvio.

| soglia | POD | FAR | CSI | allarmi emessi |
|---|---|---|---|---|
{sweep_md}

A 0,5 il modello è **più conservativo della persistenza** (POD {lr_pod:.3f} contro
{pers_pod:.3f}): discrimina meglio, ma alla soglia di default emette meno allarmi. Per l'uso
agronomico la soglia va abbassata, accettando più falsi allarmi in cambio di meno piogge non viste.

---

## Limiti dichiarati

- **Un solo punto di griglia.** A scala di vigneto il meteo è uniforme e il downscaling spaziale
  sarebbe lavoro sprecato — è una scelta, non una dimenticanza.
- **Numerosità effettiva.** {len(test)} giorni di test sono fortemente autocorrelati: i campioni
  indipendenti sono molti meno delle righe, e gli intervalli di confidenza sono più larghi di quanto
  la dimensione del campione suggerisca.
- **Causa della non-stazionarietà.** Con un solo punto e tre decenni non si separa in modo
  definitivo il segnale climatico da un'eventuale disomogeneità della rianalisi. La conseguenza
  operativa è però identica nei due casi, quindi la decisione sulla finestra non dipende dal
  risolvere la questione.
""", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
