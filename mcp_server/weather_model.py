"""Inferenza del modello di previsione pioggia a +1 giorno.

L'artefatto non viene addestrato qui. E' `models/conegliano.json` di
rain-tomorrow montato verbatim: stesso punto di griglia ERA5 del campo
(45.888, 12.297 contro 45.89, 12.30), stesse feature, stesso file byte per
byte. Si aggiorna con scripts/sync_model.py, mai a mano.

Una regressione logistica serializzata e' un vettore di coefficienti: qui si
standardizza, si somma e si applica una sigmoide. Nessuna dipendenza da
scikit-learn, numpy o pandas nell'immagine.

L'artefatto porta quattro soglie di intensita' (1, 5, 10, 20 mm). Il gioco ne
usa una sola, >= 1 mm, che e' la domanda su cui la logica di trattamento e'
calibrata. Le altre restano nel file senza essere lette: qualunque
alleggerimento reintrodurrebbe un passo di traduzione fra i due repository, che
e' esattamente cio' che montare il file intero evita.

Le feature si costruiscono dalle righe di `weather_daily`, che contiene solo i
giorni gia' attraversati dall'orologio simulato. Il modello non puo' vedere il
futuro nemmeno volendo.
"""
import json
import logging
import math
from datetime import date
from pathlib import Path

import config

logger = logging.getLogger("weather_model")

FALLBACK_VERSION = "climatology-fallback"
# usata solo se manca anche l'artefatto: media annua del regime recente
FALLBACK_BASE_RATE = 0.32

# La soglia che il gioco interroga, fra le quattro pubblicate nell'artefatto.
GAME_THRESHOLD = "1"

# I vettori di riferimento sono calcolati dallo stesso codice che ha addestrato
# il modello: uno scarto oltre questo e' un artefatto diverso, non un
# arrotondamento.
SELF_CHECK_TOLERANCE = 1e-9


class ArtifactError(RuntimeError):
    """L'artefatto c'e' ma non riproduce se stesso: meglio non partire."""


def _sigmoid(z: float) -> float:
    """Forma stabile: exp(-z) trabocca per z molto negativo ed exp(z) per z
    molto positivo, ma le due meta' non traboccano mai insieme."""
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    exp_z = math.exp(z)
    return exp_z / (1.0 + exp_z)


class _Model:
    """La sola soglia che serve al gioco, estratta da un artefatto schema 2.

    Nello schema 2 `feature_names` e `decision_threshold` stanno al livello
    alto perche' sono comuni a tutte le soglie, mentre coefficienti, scaler e
    climatologia vivono dentro `thresholds[<mm>]`.
    """

    def __init__(self, payload: dict):
        schema = payload["schema_version"]
        if schema != 2:
            raise ArtifactError(
                f"schema {schema} non supportato: serve il 2, cioe' "
                f"models/conegliano.json di rain-tomorrow"
            )
        block = payload["thresholds"][GAME_THRESHOLD]

        self.version = f"lr-v{schema}@{payload['trained_at'][:10]}"
        self.location = payload.get("location", {})
        self.features = payload["feature_names"]
        self.decision_threshold = payload["decision_threshold"]

        self.coefficients = block["coefficients"]
        self.intercept = block["intercept"]
        self.mean = block["scaler_mean"]
        self.scale = block["scaler_scale"]
        self.threshold_mm = block["threshold_mm"]
        self.monthly_climatology = {int(k): v for k, v in block["monthly_climatology"].items()}
        self.base_rate = block["base_rate"]
        self.reference_vectors = block.get("reference_vectors", [])
        self.test_metrics = block.get("test_metrics", {})

    def predict(self, features: dict[str, float]) -> float:
        z = self.intercept
        for name, coef, mu, sigma in zip(
            self.features, self.coefficients, self.mean, self.scale
        ):
            z += coef * (features[name] - mu) / (sigma or 1.0)
        return _sigmoid(z)

    def self_check(self) -> None:
        """Riprodurre l'uscita del training sui casi conservati nell'artefatto.

        Aver cancellato la cartella ml/ impedisce a due modelli di essere
        ADDESTRATI separatamente. Non impedisce all'artefatto copiato di essere
        modificato a mano o sostituito con uno incompatibile. Questo controllo
        si': se la matematica qui non riproduce quella di rain-tomorrow il
        server non parte, invece di prevedere male in silenzio per settimane.
        """
        if not self.reference_vectors:
            raise ArtifactError("artefatto senza vettori di riferimento: non verificabile")
        for i, case in enumerate(self.reference_vectors):
            got = self.predict(case["features"])
            expected = case["expected_probability"]
            if abs(got - expected) > SELF_CHECK_TOLERANCE:
                raise ArtifactError(
                    f"vettore di riferimento {i}: ottenuto {got!r}, atteso {expected!r}. "
                    f"L'artefatto non riproduce il proprio addestramento; "
                    f"riallinealo con scripts/sync_model.py"
                )


_model: _Model | None = None
_load_attempted = False


def get_model() -> _Model | None:
    """Carica e verifica l'artefatto una volta sola.

    Assente: si va di climatologia, che e' un ripiego dichiarato e usabile.
    Presente ma incoerente: si alza ArtifactError, perche' un modello che non
    riproduce se stesso non offre un ripiego, produce un errore silenzioso.
    """
    global _model, _load_attempted
    if _load_attempted:
        return _model
    _load_attempted = True
    path = Path(config.RAIN_MODEL_PATH)
    if not path.is_file():
        logger.warning("artefatto del modello assente in %s: uso la climatologia", path)
        return None
    model = _Model(json.loads(path.read_text(encoding="utf-8")))
    model.self_check()
    _model = model
    logger.info(
        "modello caricato e verificato: %s (%s, soglia %.0f mm, %d feature)",
        model.version,
        model.location.get("name", "?"),
        model.threshold_mm,
        len(model.features),
    )
    return _model


def climatology_prob(month: int) -> float:
    model = get_model()
    if model is None:
        return FALLBACK_BASE_RATE
    return model.monthly_climatology.get(month, model.base_rate)


def rain_threshold_mm() -> float:
    model = get_model()
    return model.threshold_mm if model else 1.0


def offline_bss() -> float | None:
    """Skill misurato fuori partita, per il confronto di verify_forecast_skill."""
    model = get_model()
    return model.test_metrics.get("bss") if model else None


def build_features(history: list, target_day: date) -> dict[str, float] | None:
    """Feature del modello dalle righe weather_daily, ordinate per data crescente.

    `history` deve finire sul giorno corrente e coprire almeno 7 giorni: senza,
    `wet_days_last_7` e le differenze a 1-2 giorni non sono calcolabili e si
    ritorna None invece di inventare valori.

    Le ultime otto descrivono la forma della giornata corrente, ricavata dalle
    ore in weather_tape.py. Il giorno da prevedere entra SOLO come giorno
    dell'anno, per il ciclo stagionale.
    """
    if len(history) < 7:
        return None
    today, yesterday, before = history[-1], history[-2], history[-3]
    threshold = rain_threshold_mm()
    tmean = lambda w: (w.temp_min + w.temp_max) / 2.0  # noqa: E731
    doy = target_day.timetuple().tm_yday
    wind_rad = math.radians(today.wind_dir_deg)

    return {
        "rain_today_log": math.log1p(today.rainfall_mm),
        "rained_today": 1.0 if today.rainfall_mm >= threshold else 0.0,
        "wet_days_last_7": float(
            sum(1 for w in history[-7:] if w.rainfall_mm >= threshold)
        ),
        "rh_today": today.humidity_pct,
        "d_rh_1d": today.humidity_pct - yesterday.humidity_pct,
        "tmean_today": tmean(today),
        "d_tmean_1d": tmean(today) - tmean(yesterday),
        "leaf_wetness_today": today.leaf_wetness_h,
        "pressure_today": today.pressure_hpa,
        "d_pressure_1d": today.pressure_hpa - yesterday.pressure_hpa,
        "d_pressure_2d": today.pressure_hpa - before.pressure_hpa,
        "cloud_today": today.cloud_pct,
        # convenzione meteo: wind_dir_deg = direzione DA CUI spira il vento
        "wind_from_south": -math.cos(wind_rad),
        "wind_from_east": math.sin(wind_rad),
        "wind_speed": today.wind_speed_kmh,
        "sin_doy": math.sin(2 * math.pi * doy / 365.25),
        "cos_doy": math.cos(2 * math.pi * doy / 365.25),
        # la forma della giornata: tutte proprieta' di OGGI
        "d_pressure_intraday": today.d_pressure_intraday,
        "pressure_drop_today": today.pressure_drop_today,
        "cloud_evening": today.cloud_evening,
        "cloud_trend": today.cloud_trend,
        "dewpoint_depression_pm": today.dewpoint_depression_pm,
        "wind_veer": today.wind_veer,
        "precip_hours_today": today.precip_hours_today,
        "rh_evening_excess": today.rh_evening_excess,
    }


def forecast(history: list, target_day: date) -> dict:
    """Probabilita' di pioggia per `target_day`, con la sua provenienza.

    Ritorna sempre un risultato utilizzabile: se il modello o la storia mancano
    si ripiega sulla climatologia del mese, dichiarandolo in `model_version`.
    """
    climatology = climatology_prob(target_day.month)
    model = get_model()
    features = build_features(history, target_day) if model else None

    if model is None or features is None:
        reason = "artefatto assente" if model is None else "storia meteo insufficiente"
        return {
            "rain_probability": round(climatology, 4),
            "climatology_prob": round(climatology, 4),
            "model_version": FALLBACK_VERSION,
            "threshold_mm": rain_threshold_mm(),
            "decision_threshold": 0.5,
            "note": f"previsione climatologica ({reason})",
        }

    probability = model.predict(features)
    return {
        "rain_probability": round(probability, 4),
        "climatology_prob": round(climatology, 4),
        "model_version": model.version,
        "threshold_mm": model.threshold_mm,
        "decision_threshold": model.decision_threshold,
        "note": None,
    }
