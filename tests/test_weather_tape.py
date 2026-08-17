"""Il nastro meteo: finestra, ancoraggio, mappatura sim->reale, riavvolgimento.

Include l'invariante che protegge tutto il progetto: nessun giorno giocabile
puo' cadere nel periodo su cui il modello di previsione e' stato addestrato.
"""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

import config
import weather_tape


def _field(anchor: date, sim_start: date = date(2026, 1, 1)):
    return SimpleNamespace(weather_anchor_date=anchor, sim_start_date=sim_start)


def _anchored(today: date):
    """Campo creato 'oggi', con l'ancoraggio che sceglierebbe la factory."""
    return _field(weather_tape.anchor_for(today))


# --------------------------------------------------------------------------
# Finestra
# --------------------------------------------------------------------------
def test_la_finestra_contiene_esattamente_365_giorni():
    """[oggi-365, oggi-7] ne conterrebbe 359: l'inizio va a -371."""
    start, end = weather_tape.tape_window(date(2026, 8, 17))
    assert (end - start).days + 1 == weather_tape.TAPE_DAYS
    assert end == date(2026, 8, 17) - timedelta(days=weather_tape.ARCHIVE_LAG_DAYS)


def test_la_finestra_evita_la_coda_preliminare_dell_archivio():
    today = date(2026, 8, 17)
    _, end = weather_tape.tape_window(today)
    assert (today - end).days == weather_tape.ARCHIVE_LAG_DAYS


# --------------------------------------------------------------------------
# Invariante anti-leakage
# --------------------------------------------------------------------------
def test_invariante_rispettata_oggi():
    weather_tape.check_invariant(date.today())


def test_invariante_violata_se_il_nastro_tocca_il_periodo_di_training():
    """Nel 2025 la finestra ricadrebbe nel 2024: deve fallire, non avvisare."""
    with pytest.raises(weather_tape.TapeError, match="INVARIANTE VIOLATA"):
        weather_tape.check_invariant(date(2025, 6, 1))


def test_il_primo_giorno_ammissibile_e_esatto():
    """Il confine e' stretto: un giorno prima fallisce, quel giorno passa."""
    first_ok = weather_tape.TAPE_MIN_DATE + timedelta(
        days=weather_tape.TAPE_DAYS - 1 + weather_tape.ARCHIVE_LAG_DAYS
    )
    weather_tape.check_invariant(first_ok)
    start, _ = weather_tape.tape_window(first_ok)
    assert start == weather_tape.TAPE_MIN_DATE
    with pytest.raises(weather_tape.TapeError):
        weather_tape.check_invariant(first_ok - timedelta(days=1))


def test_ogni_ancoraggio_generabile_sta_dopo_il_periodo_di_training():
    """L'invariante che il gioco deve mantenere per sempre."""
    for offset in range(0, 4000, 37):
        today = date(2026, 8, 17) + timedelta(days=offset)
        assert weather_tape.anchor_for(today) > date(2024, 12, 31)


# --------------------------------------------------------------------------
# Ancoraggio e mappatura
# --------------------------------------------------------------------------
def test_l_ancoraggio_lascia_spazio_alla_storia_iniziale():
    today = date(2026, 8, 17)
    start, _ = weather_tape.tape_window(today)
    anchor = weather_tape.anchor_for(today)
    assert (anchor - start).days == config.WEATHER_HISTORY_DAYS - 1


def test_il_giorno_zero_cade_sull_ancoraggio():
    field = _field(date(2025, 8, 17), sim_start=date(2026, 3, 1))
    assert weather_tape.real_date_for(field, date(2026, 3, 1)) == date(2025, 8, 17)


def test_la_mappatura_avanza_di_pari_passo():
    field = _field(date(2025, 8, 17), sim_start=date(2026, 3, 1))
    for offset in (1, 15, 100, 200):
        got = weather_tape.real_date_for(field, date(2026, 3, 1) + timedelta(days=offset))
        assert got == date(2025, 8, 17) + timedelta(days=offset)


def test_la_storia_iniziale_e_dentro_il_nastro():
    """I 7 giorni precedenti l'inizio devono esistere nella registrazione."""
    field = _anchored(date(2026, 8, 17))
    field.sim_start_date = date(2026, 3, 1)
    start, end = weather_tape.tape_bounds(field)
    for offset in range(-(config.WEATHER_HISTORY_DAYS - 1), 1):
        real = weather_tape.real_date_for(field, date(2026, 3, 1) + timedelta(days=offset))
        assert start <= real <= end


def test_la_mappatura_attraversa_correttamente_mesi_e_anni():
    field = _field(date(2025, 12, 28), sim_start=date(2026, 6, 15))
    assert weather_tape.real_date_for(field, date(2026, 6, 19)) == date(2026, 1, 1)
    assert weather_tape.real_date_for(field, date(2026, 6, 18)) == date(2025, 12, 31)


# --------------------------------------------------------------------------
# Riavvolgimento
# --------------------------------------------------------------------------
def test_il_nastro_si_riavvolge_invece_di_uscire_dai_bordi():
    field = _anchored(date(2026, 8, 17))
    field.sim_start_date = date(2026, 3, 1)
    start, end = weather_tape.tape_bounds(field)
    for offset in range(0, 900, 13):
        real = weather_tape.real_date_for(field, date(2026, 3, 1) + timedelta(days=offset))
        assert start <= real <= end, f"giorno {offset} fuori dal nastro"


def test_dopo_un_giro_completo_si_torna_al_punto_di_partenza():
    field = _anchored(date(2026, 8, 17))
    field.sim_start_date = date(2026, 3, 1)
    first = weather_tape.real_date_for(field, date(2026, 3, 1))
    later = weather_tape.real_date_for(
        field, date(2026, 3, 1) + timedelta(days=weather_tape.TAPE_DAYS)
    )
    assert first == later


def test_il_riavvolgimento_viene_segnalato_solo_quando_avviene():
    field = _anchored(date(2026, 8, 17))
    field.sim_start_date = date(2026, 3, 1)
    playable = weather_tape.TAPE_DAYS - config.WEATHER_HISTORY_DAYS
    assert not weather_tape.is_rewound(field, date(2026, 3, 1))
    assert not weather_tape.is_rewound(field, date(2026, 3, 1) + timedelta(days=playable))
    assert weather_tape.is_rewound(field, date(2026, 3, 1) + timedelta(days=playable + 1))


# --------------------------------------------------------------------------
# Nastro di riserva
# --------------------------------------------------------------------------
def test_il_csv_di_riserva_copre_il_nastro_e_si_riallinea():
    start, _ = weather_tape.tape_window(date(2026, 8, 17))
    rows = weather_tape._load_fallback_csv(start, start + timedelta(days=364))
    assert len(rows) == weather_tape.TAPE_DAYS
    assert rows[0]["real_date"] == start
    assert rows[-1]["real_date"] == start + timedelta(days=weather_tape.TAPE_DAYS - 1)
    for name in weather_tape.WEATHER_FIELDS:
        assert all(isinstance(r[name], float) for r in rows), f"{name} non numerico"


def test_il_csv_di_riserva_ha_valori_fisicamente_sensati():
    start, _ = weather_tape.tape_window(date(2026, 8, 17))
    rows = weather_tape._load_fallback_csv(start, start + timedelta(days=364))
    assert all(r["rainfall_mm"] >= 0 for r in rows), "pioggia negativa: sensore rotto"
    assert all(0 <= r["humidity_pct"] <= 100 for r in rows)
    assert all(0 <= r["leaf_wetness_h"] <= 24 for r in rows)
    assert all(r["temp_max"] >= r["temp_min"] for r in rows)
    assert all(900 <= r["pressure_hpa"] <= 1100 for r in rows)
