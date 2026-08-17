"""Dinamica di infezione: bagnatura fogliare e due processi distinti.

Col meteo reale la bagnatura fogliare supera le 10 ore in blocchi di giorni
consecutivi. Con un solo tasso di infezione l'esito diventava bimodale — o
campo sano, o campo perso — perche' il contagio dal vicino saturava il rischio.
Questi test congelano la separazione fra infezione primaria e secondaria e la
taratura misurata con scripts/calibrate_disease.py.
"""
from types import SimpleNamespace

import pytest

import field_engine as fe


def _cell(soil_moisture: float = 0.5):
    return SimpleNamespace(soil_moisture=soil_moisture, x=0, y=0)


def _disease(tmin: float = 15.0, tmax: float = 25.0):
    return SimpleNamespace(favorable_temp_min=tmin, favorable_temp_max=tmax)


NORMAL = fe.DIFFICULTY_PROFILES["normal"]


# --------------------------------------------------------------------------
# Bagnatura fogliare
# --------------------------------------------------------------------------
def test_la_bagnatura_fogliare_governa_il_rischio_a_gradini():
    """Le soglie a 6 e 10 ore vengono dalla letteratura viticola."""
    args = (_cell(), _disease(), )
    asciutto = fe._weather_risk(*args, 2.0, 20.0)
    media = fe._weather_risk(*args, 7.0, 20.0)
    alta = fe._weather_risk(*args, 12.0, 20.0)
    assert asciutto < media < alta
    assert media - asciutto == pytest.approx(0.2)
    assert alta - asciutto == pytest.approx(0.3)


def test_la_bagnatura_fogliare_e_condizione_necessaria():
    """In giornata asciutta non deve poter succedere niente, mai.

    Suolo saturo, temperatura ideale e una cella malata accanto: il rischio
    ambientale sale a 0.65, sopra WEATHER_RISK_FLOOR. Senza velo d'acqua sulla
    foglia le spore pero' non germinano, quindi la probabilita' resta zero.
    """
    risk = fe._weather_risk(_cell(soil_moisture=0.95), _disease(), 0.0, 20.0)
    assert risk > fe.WEATHER_RISK_FLOOR, "il caso interessante e' proprio questo"
    assert fe._infection_probability(risk, 0.0, True, NORMAL, 24) == 0.0
    # appena sotto la soglia di bagnatura ancora niente, appena sopra si parte
    assert fe._infection_probability(risk, fe.LEAF_WETNESS_LOW_H - 0.1, True, NORMAL, 24) == 0.0
    assert fe._infection_probability(risk, fe.LEAF_WETNESS_LOW_H, True, NORMAL, 24) > 0.0


def test_la_temperatura_fuori_range_riduce_il_rischio():
    caldo_giusto = fe._weather_risk(_cell(), _disease(), 12.0, 20.0)
    troppo_freddo = fe._weather_risk(_cell(), _disease(), 12.0, 2.0)
    assert caldo_giusto - troppo_freddo == pytest.approx(0.3)


# --------------------------------------------------------------------------
# I due processi
# --------------------------------------------------------------------------
def test_l_infezione_secondaria_e_molto_piu_probabile_della_primaria():
    """E' la separazione che ha eliminato l'esito bimodale."""
    risk = fe._weather_risk(_cell(0.9), _disease(), 14.0, 20.0)
    primaria = fe._infection_probability(risk, 14.0, False, NORMAL, 24)
    secondaria = fe._infection_probability(risk, 14.0, True, NORMAL, 24)
    assert 0 < primaria < secondaria
    assert secondaria / primaria == pytest.approx(
        fe.SECONDARY_INFECTION_RATE / fe.PRIMARY_INFECTION_RATE
    )


def test_l_infezione_spontanea_e_possibile():
    """Prima della revisione il massimo raggiungibile era esattamente 0.85, che
    non e' > 0.85: l'infezione senza vicino infetto era impossibile."""
    risk = fe._weather_risk(_cell(0.9), _disease(), 14.0, 20.0)
    assert fe._infection_probability(risk, 14.0, False, NORMAL, 24) > 0


def test_la_probabilita_e_proporzionale_alla_durata_del_tick():
    """Avanzare 24 ore in un colpo o in quattro da 6 deve equivalersi."""
    risk = fe._weather_risk(_cell(0.9), _disease(), 14.0, 20.0)
    intero = fe._infection_probability(risk, 14.0, True, NORMAL, 24)
    quarto = fe._infection_probability(risk, 14.0, True, NORMAL, 6)
    assert quarto == pytest.approx(intero / 4)


def test_la_difficolta_scala_la_probabilita():
    risk = fe._weather_risk(_cell(0.9), _disease(), 14.0, 20.0)
    valori = [
        fe._infection_probability(risk, 14.0, True, fe.DIFFICULTY_PROFILES[d], 24)
        for d in ("normal", "hard", "apocalypse")
    ]
    assert valori[0] < valori[1] < valori[2]


def test_la_probabilita_resta_una_probabilita():
    for moisture in (0.1, 0.5, 0.95):
        for wetness in (0.0, 6.0, 12.0, 24.0):
            for neighbor in (False, True):
                risk = fe._weather_risk(_cell(moisture), _disease(), wetness, 20.0)
                p = fe._infection_probability(risk, wetness, neighbor, fe.DIFFICULTY_PROFILES["apocalypse"], 24)
                assert 0.0 <= p <= 1.0


# --------------------------------------------------------------------------
# Rischio mostrato all'agente
# --------------------------------------------------------------------------
def test_il_vicino_infetto_alza_il_rischio_mostrato():
    args = (_cell(0.9), _disease(), 14.0, 20.0)
    solo = fe._disease_risk(*args, False)
    con_vicino = fe._disease_risk(*args, True)
    assert con_vicino > solo
    assert con_vicino <= 1.0


def test_la_taratura_misurata_non_viene_cambiata_per_sbaglio():
    """Questi valori vengono da scripts/calibrate_disease.py, non a occhio.

    Misurati su 4 stagioni di 60 giorni col focolaio iniziale del gioco e
    nessun intervento: 'normal' 23.5% di celle infettate (bersaglio 15-35%),
    'hard' 64%, 'apocalypse' 96%. Cambiarli senza rimisurare falsa il gioco.
    """
    assert fe.PRIMARY_INFECTION_RATE == 0.002
    assert fe.SECONDARY_INFECTION_RATE == 0.08
    assert fe.WEATHER_RISK_FLOOR == 0.6
