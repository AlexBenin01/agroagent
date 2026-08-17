"""Il runtime deve riprodurre esattamente le probabilita' del training.

L'artefatto porta con se' alcuni vettori di riferimento con la probabilita'
attesa. Se qualcuno cambia l'ordine delle feature, la standardizzazione o la
sigmoide, questo test lo scopre subito invece di lasciare il gioco con un
modello silenziosamente sbagliato.
"""
import json
import math
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
import weather_model

# Dalla configurazione, non da un percorso relativo: nel container i test
# stanno in /app/tests e l'artefatto in /app/artifacts.
ARTIFACT = Path(config.RAIN_MODEL_PATH)


@pytest.fixture(scope="module")
def payload() -> dict:
    assert ARTIFACT.is_file(), f"artefatto assente: {ARTIFACT}"
    return json.loads(ARTIFACT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def model(payload):
    return weather_model._Model(payload)


def test_artefatto_coerente(payload):
    n = len(payload["feature_names"])
    assert len(payload["coefficients"]) == n
    assert len(payload["scaler_mean"]) == n
    assert len(payload["scaler_scale"]) == n
    assert payload["horizon_days"] == 1
    assert all(s > 0 for s in payload["scaler_scale"]), "scala nulla: standardizzazione rotta"


def test_riproduce_le_probabilita_del_training(model, payload):
    """Il controllo che conta: stessa uscita del training, bit per bit (1e-9)."""
    vectors = payload["reference_vectors"]
    assert vectors, "l'artefatto non porta vettori di riferimento"
    for i, case in enumerate(vectors):
        got = model.predict(case["features"])
        assert got == pytest.approx(case["expected_probability"], abs=1e-9), (
            f"vettore {i}: atteso {case['expected_probability']}, ottenuto {got}"
        )


def test_probabilita_sempre_nel_dominio(model, payload):
    """Anche su valori estremi la sigmoide non deve uscire da [0, 1]."""
    for scale in (-1000.0, -1.0, 0.0, 1.0, 1000.0):
        features = {name: scale for name in model.features}
        p = model.predict(features)
        assert 0.0 <= p <= 1.0


def test_le_feature_hanno_i_segni_fisici_attesi(payload):
    """Il modello deve essere d'accordo con la meteorologia, non solo coi dati."""
    coef = dict(zip(payload["feature_names"], payload["coefficients"]))
    assert coef["pressure_today"] < 0, "bassa pressione deve aumentare la pioggia"
    assert coef["d_pressure_1d"] < 0, "pressione in calo = fronte in arrivo"
    assert coef["cloud_today"] > 0, "nuvolosita' oggi deve aumentare la pioggia domani"
    assert coef["rain_today_log"] > 0, "la persistenza deve avere segno positivo"
    assert coef["rh_today"] > 0, "umidita' alta deve aumentare la pioggia"


def _weather_day(day: date, **kwargs):
    """Riga weather_daily finta, con valori di default plausibili."""
    base = dict(
        sim_date=day, rainfall_mm=0.0, humidity_pct=70.0, temp_min=10.0, temp_max=20.0,
        leaf_wetness_h=4.0, pressure_hpa=1015.0, cloud_pct=50.0,
        wind_dir_deg=180.0, wind_speed_kmh=8.0,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_build_features_rifiuta_una_storia_troppo_corta():
    history = [_weather_day(date(2025, 6, i)) for i in range(1, 5)]  # 4 giorni
    assert weather_model.build_features(history, date(2025, 6, 5)) is None


def test_build_features_calcola_le_differenze_giuste():
    history = [_weather_day(date(2025, 6, i), pressure_hpa=1000.0 + i) for i in range(1, 9)]
    features = weather_model.build_features(history, date(2025, 6, 9))
    assert features is not None
    assert features["d_pressure_1d"] == pytest.approx(1.0)
    assert features["d_pressure_2d"] == pytest.approx(2.0)


def test_wet_days_last_7_conta_solo_sopra_soglia():
    history = [_weather_day(date(2025, 6, i), rainfall_mm=0.5) for i in range(1, 6)]
    history += [_weather_day(date(2025, 6, i), rainfall_mm=5.0) for i in range(6, 9)]
    features = weather_model.build_features(history, date(2025, 6, 9))
    # gli ultimi 7 giorni sono il 2..8: quattro sotto soglia, tre sopra
    assert features["wet_days_last_7"] == pytest.approx(3.0)


def _wind_features(degrees: float) -> dict:
    return weather_model.build_features(
        [_weather_day(date(2025, 6, i), wind_dir_deg=degrees) for i in range(1, 9)],
        date(2025, 6, 9),
    )


def test_vento_scomposto_senza_discontinuita():
    """359 e 1 grado sono vicini: la scomposizione lo deve rispettare.

    Con l'angolo grezzo disterebbero 358; scomposto in seno e coseno la
    distanza deve restare dell'ordine di 2 gradi di arco (~0.035).
    """
    a, b = _wind_features(359.0), _wind_features(1.0)
    assert abs(a["wind_from_south"] - b["wind_from_south"]) < 0.01
    assert abs(a["wind_from_east"] - b["wind_from_east"]) < 0.05
    # e 0 gradi e 360 gradi sono lo stesso vento, senza margini
    zero, full = _wind_features(0.0), _wind_features(360.0)
    assert zero["wind_from_east"] == pytest.approx(full["wind_from_east"], abs=1e-12)
    assert zero["wind_from_south"] == pytest.approx(full["wind_from_south"], abs=1e-12)


def test_componenti_del_vento_hanno_il_verso_giusto():
    """Convenzione meteo: la direzione e' quella DA CUI spira il vento."""
    assert _wind_features(180.0)["wind_from_south"] == pytest.approx(1.0)
    assert _wind_features(0.0)["wind_from_south"] == pytest.approx(-1.0)
    assert _wind_features(90.0)["wind_from_east"] == pytest.approx(1.0)
    assert _wind_features(270.0)["wind_from_east"] == pytest.approx(-1.0)


def test_fallback_climatologico_se_la_storia_manca():
    result = weather_model.forecast([], date(2025, 6, 15))
    assert result["model_version"] == weather_model.FALLBACK_VERSION
    assert 0.0 <= result["rain_probability"] <= 1.0
    assert result["note"] is not None, "il ripiego deve essere dichiarato, mai silenzioso"


def test_forecast_dichiara_sempre_la_provenienza():
    history = [_weather_day(date(2025, 6, i)) for i in range(1, 9)]
    result = weather_model.forecast(history, date(2025, 6, 9))
    assert result["model_version"]
    assert "climatology_prob" in result
    assert 0.0 <= result["rain_probability"] <= 1.0
