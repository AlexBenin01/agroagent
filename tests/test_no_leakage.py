"""Il test che protegge l'intero progetto: l'agente non deve vedere il futuro.

Prima di questa versione field_engine._advance_weather copiava la riga
`is_forecast=True` verbatim nella riga effettiva: la previsione di oggi ERA il
meteo di domani alla virgola. Qui si congelano le barriere che lo impediscono,
perche' un bug del genere non si vede guardando l'output — il gioco sembra solo
funzionare molto bene.
"""
import inspect
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import field_engine
import queries
import weather_model
import weather_tape


# --------------------------------------------------------------------------
# 1. La promozione previsione -> dato effettivo non deve tornare
# --------------------------------------------------------------------------
def test_il_meteo_effettivo_viene_solo_dal_nastro():
    """Nel corpo di _advance_weather l'unica sorgente ammessa e' il nastro."""
    src = inspect.getsource(field_engine._advance_weather)
    assert "weather_tape.tape_days" in src, "il meteo effettivo deve venire dal nastro"
    for vietato in ("forecast.rainfall_mm", "forecast.humidity_pct", "forecast.temp_min"):
        assert vietato not in src, (
            f"'{vietato}': la previsione sta tornando a essere promossa a dato effettivo"
        )


def test_il_generatore_casuale_di_meteo_non_esiste_piu():
    engine_dir = Path(field_engine.__file__).parent
    assert not (engine_dir / "weather_gen.py").exists(), (
        "weather_gen.py e' tornato: il gioco inventerebbe di nuovo il meteo"
    )


def test_il_modello_non_viene_addestrato_qui():
    """Una seconda pipeline di addestramento non deve ricomparire.

    Il modello vive in rain-tomorrow, che lo addestra su Conegliano e pubblica
    l'artefatto che questo repository monta verbatim. Due copie dello stesso
    modello divergono: la prossima volta che migliora, migliorerebbe da una parte
    sola, e il gioco girerebbe per mesi su una versione vecchia senza che nessuno
    veda il disallineamento.
    """
    root = Path(field_engine.__file__).parent.parent
    assert not (root / "ml").exists(), (
        "la cartella ml/ e' tornata: il modello va addestrato in rain-tomorrow"
    )
    for csv in ("veneto_daily_2016_2024.csv", "veneto_test_2025_2026.csv"):
        assert not (root / "data" / "weather" / csv).exists(), (
            f"{csv} e' tornato: i dati di addestramento stanno in rain-tomorrow"
        )


# --------------------------------------------------------------------------
# 2. La riga di previsione non deve far trapelare valori meteo
# --------------------------------------------------------------------------
def _forecast_row(**kwargs):
    base = dict(
        sim_date=date(2026, 6, 15), rainfall_mm=0.0, humidity_pct=88.0,
        temp_min=11.0, temp_max=24.0, leaf_wetness_h=0.0, is_forecast=True,
        rain_probability=0.73,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_la_previsione_espone_solo_la_probabilita():
    """La riga di forecast porta copie dei valori dell'ultimo giorno noto.

    Se venissero serializzati, l'agente li leggerebbe come il meteo di domani:
    sarebbe lo stesso leakage di prima, entrato da un'altra porta.
    """
    out = queries.serialize_weather(_forecast_row())
    assert set(out) == {"sim_date", "is_forecast", "rain_probability"}
    for vietato in ("rainfall_mm", "temp_min", "temp_max", "humidity_pct", "leaf_wetness_h"):
        assert vietato not in out, f"'{vietato}' trapela dalla riga di previsione"


def test_il_meteo_osservato_invece_espone_tutto():
    out = queries.serialize_weather(_forecast_row(is_forecast=False))
    for atteso in ("rainfall_mm", "temp_min", "temp_max", "humidity_pct", "leaf_wetness_h"):
        assert atteso in out


# --------------------------------------------------------------------------
# 3. Le feature del modello guardano solo all'indietro
# --------------------------------------------------------------------------
def _day(d: date, **kwargs):
    base = dict(
        sim_date=d, rainfall_mm=1.0, humidity_pct=70.0, temp_min=10.0, temp_max=20.0,
        leaf_wetness_h=5.0, pressure_hpa=1012.0, cloud_pct=40.0,
        wind_dir_deg=200.0, wind_speed_kmh=9.0,
        # La forma della giornata, con valori DIVERSI da zero: se restassero a
        # zero il test sul bersaglio passerebbe anche se queste feature venissero
        # lette dal giorno sbagliato, perche' sarebbero uguali ovunque.
        d_pressure_intraday=-2.5, pressure_drop_today=1.8, cloud_evening=65.0,
        cloud_trend=-12.0, dewpoint_depression_pm=3.4, wind_veer=17.0,
        precip_hours_today=6.0, rh_evening_excess=4.2,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_del_giorno_bersaglio_si_usa_solo_la_data():
    """Il bersaglio entra nelle feature unicamente come giorno dell'anno.

    Se un giorno il modello ricevesse anche il METEO del bersaglio, tutte le
    metriche schizzerebbero e sembrerebbe un successo. Qui si verifica che
    l'unica cosa che cambia, cambiando bersaglio, sia il ciclo stagionale.
    """
    storia = [_day(date(2026, 6, i)) for i in range(1, 9)]
    a = weather_model.build_features(storia, date(2026, 6, 9))
    b = weather_model.build_features(storia, date(2026, 12, 9))
    differenti = {k for k in a if a[k] != b[k]}
    assert differenti == {"sin_doy", "cos_doy"}, (
        f"il bersaglio influenza anche {differenti - {'sin_doy', 'cos_doy'}}"
    )


def test_la_previsione_non_e_mai_una_certezza():
    """Una probabilita' esattamente 0 o 1 sarebbe il sintomo di un oracolo."""
    for pioggia in (0.0, 0.5, 5.0, 50.0):
        storia = [_day(date(2026, 6, i), rainfall_mm=pioggia) for i in range(1, 9)]
        p = weather_model.forecast(storia, date(2026, 6, 9))["rain_probability"]
        assert 0.0 < p < 1.0, f"probabilita' degenere {p} con pioggia {pioggia} mm"


# --------------------------------------------------------------------------
# 4. Il nastro non puo' toccare il periodo di addestramento
# --------------------------------------------------------------------------
def test_nessun_giorno_giocabile_cade_nel_periodo_di_addestramento():
    """L'invariante espressa sul campo, non solo sulla finestra."""
    for offset in range(0, 3000, 29):
        today = date(2026, 8, 17) + timedelta(days=offset)
        anchor = weather_tape.anchor_for(today)
        campo = SimpleNamespace(weather_anchor_date=anchor, sim_start_date=today)
        inizio, _ = weather_tape.tape_bounds(campo)
        assert inizio >= weather_tape.TAPE_MIN_DATE
        assert inizio > date(2024, 12, 31), "il gioco toccherebbe i dati di training"


def test_anche_riavvolgendosi_il_nastro_resta_fuori_dal_training():
    """Dopo il riavvolgimento le date devono restare dentro la registrazione."""
    today = date(2026, 8, 17)
    campo = SimpleNamespace(
        weather_anchor_date=weather_tape.anchor_for(today), sim_start_date=today
    )
    inizio, fine = weather_tape.tape_bounds(campo)
    for offset in range(0, 1200, 17):
        reale = weather_tape.real_date_for(campo, today + timedelta(days=offset))
        assert inizio <= reale <= fine
        assert reale > date(2024, 12, 31)
