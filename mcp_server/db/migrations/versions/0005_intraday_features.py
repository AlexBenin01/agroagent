"""La forma della giornata: otto colonne ricavate dalle ore.

Il modello di previsione non viene piu' addestrato qui. AgroAgent monta
l'artefatto di Conegliano prodotto e verificato in rain-tomorrow, che dal
passaggio a schema 2 usa 25 feature invece di 17: alle diciassette daily si
aggiungono otto derivate dalla serie oraria.

Sono proprieta' del giorno come le altre, quindi viaggiano per la stessa
strada: Open-Meteo -> `weather_tape` -> `weather_daily` -> le feature. Servono
su entrambe le tabelle perche' il nastro le trasporta e il modello le legge
dalla seconda, che contiene solo i giorni gia' attraversati dall'orologio.

Il default a zero e' lo stesso ripiego che `intraday_features()` applica quando
mancano le ore: una riga senza forma vale come una giornata piatta, che e'
sbagliato ma non e' inventato.

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-23

"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# l'ordine e' quello di weather_tape.INTRADAY_FIELDS
INTRADAY_COLUMNS = (
    "d_pressure_intraday",
    "pressure_drop_today",
    "cloud_evening",
    "cloud_trend",
    "dewpoint_depression_pm",
    "wind_veer",
    "precip_hours_today",
    "rh_evening_excess",
)
TABLES = ("weather_tape", "weather_daily")


def upgrade() -> None:
    for table in TABLES:
        for column in INTRADAY_COLUMNS:
            op.add_column(
                table,
                sa.Column(column, sa.Float(), nullable=False, server_default="0"),
            )


def downgrade() -> None:
    for table in TABLES:
        for column in reversed(INTRADAY_COLUMNS):
            op.drop_column(table, column)
