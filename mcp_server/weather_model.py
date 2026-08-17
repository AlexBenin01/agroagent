"""Inferenza del modello di previsione pioggia a +1 giorno.

Una regressione logistica serializzata e' un vettore di coefficienti: qui si
standardizza, si somma e si applica una sigmoide. Nessuna dipendenza da
scikit-learn, numpy o pandas nell'immagine: l'artefatto e' un JSON di 9 KB
prodotto offline da ml/train_rain_forecast.py.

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


class _Model:
    def __init__(self, payload: dict):
        self.version = f"lr-v{payload['schema_version']}@{payload['trained_at'][:10]}"
        self.features = payload["feature_names"]
        self.coefficients = payload["coefficients"]
        self.intercept = payload["intercept"]
        self.mean = payload["scaler_mean"]
        self.scale = payload["scaler_scale"]
        self.threshold_mm = payload["threshold_mm"]
        self.decision_threshold = payload["decision_threshold"]
        self.monthly_climatology = {int(k): v for k, v in payload["monthly_climatology"].items()}
        self.base_rate = payload["base_rate"]
        self.reference_vectors = payload.get("reference_vectors", [])
        self.test_metrics = payload.get("test_metrics", {})

    def predict(self, features: dict[str, float]) -> float:
        z = self.intercept
        for name, coef, mu, sigma in zip(
            self.features, self.coefficients, self.mean, self.scale
        ):
            z += coef * (features[name] - mu) / (sigma or 1.0)
        return 1.0 / (1.0 + math.exp(-z))


_model: _Model | None = None
_load_attempted = False


def get_model() -> _Model | None:
    """Carica l'artefatto una volta sola. None se assente: si va di climatologia."""
    global _model, _load_attempted
    if _load_attempted:
        return _model
    _load_attempted = True
    path = Path(config.RAIN_MODEL_PATH)
    if not path.is_file():
        logger.warning("artefatto del modello assente in %s: uso la climatologia", path)
        return None
    try:
        _model = _Model(json.loads(path.read_text(encoding="utf-8")))
        logger.info("modello di previsione caricato: %s", _model.version)
    except (KeyError, ValueError) as exc:
        logger.error("artefatto illeggibile (%s): uso la climatologia", exc)
        _model = None
    return _model


def climatology_prob(month: int) -> float:
    model = get_model()
    if model is None:
        return FALLBACK_BASE_RATE
    return model.monthly_climatology.get(month, model.base_rate)


def rain_threshold_mm() -> float:
    model = get_model()
    return model.threshold_mm if model else 1.0


def build_features(history: list, target_day: date) -> dict[str, float] | None:
    """Feature del modello dalle righe weather_daily, ordinate per data crescente.

    `history` deve finire sul giorno corrente e coprire almeno 7 giorni: senza,
    `wet_days_last_7` e le differenze a 1-2 giorni non sono calcolabili e si
    ritorna None invece di inventare valori.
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
