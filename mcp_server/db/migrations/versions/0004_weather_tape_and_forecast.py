"""nastro meteo reale, bagnatura fogliare e registro delle previsioni

Il gioco smette di generare il meteo e riproduce una registrazione reale
(Open-Meteo Archive / ERA5). Tre cambiamenti:

1. `weather_tape` — la registrazione, 365 giorni per campo. Contiene il futuro
   della partita, quindi nessuna query di gioco la legge.
2. `weather_daily` guadagna la bagnatura fogliare e le variabili sinottiche che
   alimentano il modello di previsione, piu' la probabilita' prevista sulle
   righe di forecast.
3. `forecast_log` — previsioni emesse ed esito osservato, per misurare in
   partita l'affidabilita' del modello.

`fields` guadagna l'ancoraggio temporale che lega giorno simulato e data reale.
Entrambe le colonne sono NOT NULL: il database viene ricreato da zero.

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-17

"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fields", sa.Column("weather_anchor_date", sa.Date(), nullable=False))
    op.add_column("fields", sa.Column("sim_start_date", sa.Date(), nullable=False))

    op.add_column(
        "weather_daily",
        sa.Column("leaf_wetness_h", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column(
        "weather_daily",
        sa.Column("pressure_hpa", sa.Float(), nullable=False, server_default="1013.25"),
    )
    op.add_column(
        "weather_daily",
        sa.Column("cloud_pct", sa.Float(), nullable=False, server_default="50"),
    )
    op.add_column(
        "weather_daily",
        sa.Column("wind_dir_deg", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column(
        "weather_daily",
        sa.Column("wind_speed_kmh", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column("weather_daily", sa.Column("rain_probability", sa.Float(), nullable=True))

    op.create_table(
        "weather_tape",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("field_id", sa.dialects.postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("fields.id"), nullable=False),
        sa.Column("real_date", sa.Date(), nullable=False),
        sa.Column("rainfall_mm", sa.Float(), nullable=False),
        sa.Column("humidity_pct", sa.Float(), nullable=False),
        sa.Column("temp_min", sa.Float(), nullable=False),
        sa.Column("temp_max", sa.Float(), nullable=False),
        sa.Column("leaf_wetness_h", sa.Float(), nullable=False, server_default="0"),
        sa.Column("pressure_hpa", sa.Float(), nullable=False),
        sa.Column("cloud_pct", sa.Float(), nullable=False),
        sa.Column("wind_dir_deg", sa.Float(), nullable=False),
        sa.Column("wind_speed_kmh", sa.Float(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.UniqueConstraint("field_id", "real_date", name="uq_weather_tape_field_date"),
    )
    op.create_index("ix_weather_tape_field_date", "weather_tape", ["field_id", "real_date"])

    op.create_table(
        "forecast_log",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("field_id", sa.dialects.postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("fields.id"), nullable=False),
        sa.Column("target_date", sa.Date(), nullable=False),
        sa.Column("issued_at_sim", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rain_probability", sa.Float(), nullable=False),
        sa.Column("predicted_rain", sa.Boolean(), nullable=False),
        sa.Column("climatology_prob", sa.Float(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column("observed_rain", sa.Boolean(), nullable=True),
        sa.Column("observed_mm", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("field_id", "target_date", name="uq_forecast_log_field_target"),
    )


def downgrade() -> None:
    op.drop_table("forecast_log")
    op.drop_index("ix_weather_tape_field_date", table_name="weather_tape")
    op.drop_table("weather_tape")
    for column in ("rain_probability", "wind_speed_kmh", "wind_dir_deg",
                   "cloud_pct", "pressure_hpa", "leaf_wetness_h"):
        op.drop_column("weather_daily", column)
    op.drop_column("fields", "sim_start_date")
    op.drop_column("fields", "weather_anchor_date")
