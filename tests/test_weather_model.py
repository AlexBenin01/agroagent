"""Il runtime deve riprodurre esattamente le probabilita' del training.

L'artefatto e' models/conegliano.json di rain-tomorrow montato verbatim, e porta
con se' alcuni vettori di riferimento con la probabilita' attesa. Se qualcuno
cambia l'ordine delle feature, la standardizzazione o la sigmoide, questi test lo
scoprono subito invece di lasciare il gioco con un modello silenziosamente
sbagliato.
"""
import copy
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
import weather_model
from intraday import INTRADAY_FIELDS

# Dalla configurazione, non da un percorso relativo: nel container i test
# stanno in /app/tests e l'artefatto in /app/artifacts.
ARTIFACT = Path(config.RAIN_MODEL_PATH)


@pytest.fixture(scope="module")
def payload() -> dict:
    assert ARTIFACT.is_file(), f"artefatto assente: {ARTIFACT}"
    return json.loads(ARTIFACT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def block(payload) -> dict:
    """La soglia che il gioco interroga. Le altre tre restano nel file, non lette."""
    return payload["thresholds"][weather_model.GAME_THRESHOLD]


@pytest.fixture(scope="module")
def model(payload):
    return weather_model._Model(payload)


def test_artefatto_coerente(payload):
    """Tutte le soglie, non solo quella usata.

    Il file arriva da un altro repository: se una soglia che il gioco non legge
    fosse malformata sarebbe comunque il segnale che la copia e' andata storta.
    """
    assert payload["schema_version"] == 2
    assert payload["horizon_days"] == 1
    assert payload["location"]["key"] == "conegliano"

    n = len(payload["feature_names"])
    assert n == 25
    for mm, threshold in payload["thresholds"].items():
        assert len(threshold["coefficients"]) == n, f"soglia {mm}"
        assert len(threshold["scaler_mean"]) == n, f"soglia {mm}"
        assert len(threshold["scaler_scale"]) == n, f"soglia {mm}"
        assert all(s > 0 for s in threshold["scaler_scale"]), (
            f"soglia {mm}: scala nulla, standardizzazione rotta"
        )


def test_l_artefatto_e_del_posto_giusto(payload):
    """Le coordinate devono essere quelle del campo.

    45.888, 12.297 e 45.89, 12.30 cadono sullo stesso nodo di griglia ERA5,
    quindi il modello e' stato addestrato sulla stessa serie che il nastro
    riproduce. L'artefatto di un'altra citta' passerebbe ogni altro controllo di
    questo file e prevederebbe il tempo di un altro posto.
    """
    loc = payload["location"]
    assert abs(loc["lat"] - config.WEATHER_LAT) < 0.05, "latitudine lontana dal campo"
    assert abs(loc["lon"] - config.WEATHER_LON) < 0.05, "longitudine lontana dal campo"


def test_le_feature_del_modello_sono_quelle_che_il_nastro_porta(payload):
    """Il nastro deve saper costruire ogni feature che il modello si aspetta.

    Le prime diciassette vengono dagli aggregati giornalieri, le ultime otto
    dalla serie oraria. Se rain-tomorrow ne aggiungesse una diciannovesima
    famiglia, questo test la scoprirebbe prima che build_features vada in
    AttributeError su un campo che weather_daily non ha.
    """
    assert payload["feature_names"][-8:] == INTRADAY_FIELDS


def test_riproduce_le_probabilita_del_training(model, block):
    """Il controllo che conta: stessa uscita del training, bit per bit (1e-9)."""
    vectors = block["reference_vectors"]
    assert vectors, "l'artefatto non porta vettori di riferimento"
    for i, case in enumerate(vectors):
        got = model.predict(case["features"])
        assert got == pytest.approx(case["expected_probability"], abs=1e-9), (
            f"vettore {i}: atteso {case['expected_probability']}, ottenuto {got}"
        )


def test_self_check_rifiuta_un_artefatto_manomesso(payload):
    """La difesa vera contro la divergenza fra i due repository.

    Aver cancellato ml/ impedisce a due modelli di essere ADDESTRATI
    separatamente. Non impedisce a questa copia di essere modificata a mano. Un
    coefficiente spostato deve impedire l'avvio, non peggiorare in silenzio le
    previsioni per settimane.
    """
    tampered = copy.deepcopy(payload)
    tampered["thresholds"][weather_model.GAME_THRESHOLD]["coefficients"][0] += 0.01
    with pytest.raises(weather_model.ArtifactError, match="riferimento"):
        weather_model._Model(tampered).self_check()


def test_uno_schema_diverso_non_passa_inosservato(payload):
    """Se rain-tomorrow passasse a schema 3 il gioco deve fermarsi.

    Leggere alla cieca un formato nuovo darebbe un KeyError a meta' partita, o
    peggio dei numeri plausibili letti dal posto sbagliato.
    """
    future = copy.deepcopy(payload)
    future["schema_version"] = 3
    with pytest.raises(weather_model.ArtifactError, match="schema"):
        weather_model._Model(future)


def test_probabilita_sempre_nel_dominio(model):
    """Anche su valori estremi la sigmoide non deve uscire da [0, 1]."""
    for scale in (-1e6, -1000.0, -1.0, 0.0, 1.0, 1000.0, 1e6):
        features = {name: scale for name in model.features}
        p = model.predict(features)
        assert 0.0 <= p <= 1.0, f"con feature tutte a {scale} la sigmoide da' {p}"


def test_le_feature_hanno_i_segni_fisici_attesi(payload, block):
    """Il modello deve essere d'accordo con la meteorologia, non solo coi dati.

    I coefficienti dentro un blocco collineare NON si giudicano uno per uno. Le
    tre misure di tendenza della pressione si spartiscono un segnale solo, e
    d_pressure_1d qui e' positivo pur essendo negativa la fisica: da quando
    esiste d_pressure_intraday, piu' netta, il termine giornaliero e' diventato
    una piccola correzione. Solo la somma resta interpretabile.
    """
    coef = dict(zip(payload["feature_names"], block["coefficients"]))
    assert coef["pressure_today"] < 0, "bassa pressione deve aumentare la pioggia"
    assert coef["cloud_today"] > 0, "nuvolosita' oggi deve aumentare la pioggia domani"
    assert coef["rh_today"] > 0, "umidita' alta deve aumentare la pioggia"
    assert coef["d_pressure_intraday"] < 0, (
        "pressione che cala DENTRO la giornata = fronte in arrivo"
    )
    assert coef["dewpoint_depression_pm"] < 0, "aria secca nel pomeriggio = meno pioggia"

    tendenza = coef["d_pressure_1d"] + coef["d_pressure_2d"] + coef["d_pressure_intraday"]
    assert tendenza < 0, "la pressione in calo deve annunciare pioggia, nel complesso"
    persistenza = coef["rain_today_log"] + coef["rained_today"]
    assert persistenza > 0, "la persistenza deve avere segno positivo, nel complesso"


def _weather_day(day: date, **kwargs):
    """Riga weather_daily finta, con valori di default plausibili."""
    base = dict(
        sim_date=day, rainfall_mm=0.0, humidity_pct=70.0, temp_min=10.0, temp_max=20.0,
        leaf_wetness_h=4.0, pressure_hpa=1015.0, cloud_pct=50.0,
        wind_dir_deg=180.0, wind_speed_kmh=8.0,
        # giornata senza forma: e' lo stesso ripiego che intraday_features
        # applica quando le ore mancano
        **{name: 0.0 for name in INTRADAY_FIELDS},
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_build_features_rifiuta_una_storia_troppo_corta():
    history = [_weather_day(date(2025, 6, i)) for i in range(1, 5)]  # 4 giorni
    assert weather_model.build_features(history, date(2025, 6, 5)) is None


def test_build_features_produce_esattamente_le_feature_attese(model):
    """Ne' una in meno, che darebbe KeyError, ne' una in piu', che verrebbe
    ignorata in silenzio spostando il modello dal suo addestramento."""
    history = [_weather_day(date(2025, 6, i)) for i in range(1, 9)]
    features = weather_model.build_features(history, date(2025, 6, 9))
    assert set(features) == set(model.features)


def test_build_features_calcola_le_differenze_giuste():
    history = [_weather_day(date(2025, 6, i), pressure_hpa=1000.0 + i) for i in range(1, 9)]
    features = weather_model.build_features(history, date(2025, 6, 9))
    assert features is not None
    assert features["d_pressure_1d"] == pytest.approx(1.0)
    assert features["d_pressure_2d"] == pytest.approx(2.0)


def test_le_derivate_arrivano_dal_giorno_corrente():
    """Sono proprieta' di oggi, non differenze: devono passare intatte."""
    history = [_weather_day(date(2025, 6, i)) for i in range(1, 8)]
    history.append(_weather_day(date(2025, 6, 8), cloud_trend=-30.0, wind_veer=12.5))
    features = weather_model.build_features(history, date(2025, 6, 9))
    assert features["cloud_trend"] == pytest.approx(-30.0)
    assert features["wind_veer"] == pytest.approx(12.5)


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
    assert result["model_version"].startswith("lr-v2@")
    assert "climatology_prob" in result
    assert 0.0 <= result["rain_probability"] <= 1.0
    assert result["threshold_mm"] == 1.0, "il gioco interroga la soglia da 1 mm"
