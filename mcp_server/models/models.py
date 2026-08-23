"""Modelli SQLAlchemy — schema definito nel piano tecnico."""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    Float,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base


class Field(Base):
    __tablename__ = "fields"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    rows: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    cols: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    crop_type: Mapped[str] = mapped_column(Text, nullable=False, default="vite")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    simulation_time: Mapped[datetime] = mapped_column(nullable=False)
    # Posizione corrente del riquadro di supervisione dell'agente
    focus_x: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    focus_y: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Modalità di gioco: "normal" | "hard" | "apocalypse"
    difficulty: Mapped[str] = mapped_column(Text, nullable=False, default="normal")
    # Velocità di avanzamento real-time del tempo simulato: 0 = pausa, 1..4 = ore/tick
    time_speed: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Ancoraggio al nastro meteo reale: data reale che corrisponde al giorno
    # simulato di partenza. Il meteo del campo diventa così deterministico.
    weather_anchor_date: Mapped[date] = mapped_column(Date, nullable=False)
    sim_start_date: Mapped[date] = mapped_column(Date, nullable=False)

    cells: Mapped[list["FieldCell"]] = relationship(back_populates="field")


class FieldCell(Base):
    __tablename__ = "field_cells"
    __table_args__ = (UniqueConstraint("field_id", "x", "y", name="uq_field_cell_xy"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    x: Mapped[int] = mapped_column(Integer, nullable=False)
    y: Mapped[int] = mapped_column(Integer, nullable=False)
    soil_moisture: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    soil_temperature: Mapped[float] = mapped_column(Float, nullable=False, default=18.0)
    nutrient_index: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    health_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    disease_risk_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    active_disease_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("disease_catalog.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="healthy")
    last_inspected_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_photo_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    field: Mapped["Field"] = relationship(back_populates="cells")
    active_disease: Mapped["DiseaseCatalog | None"] = relationship()


class WeatherDaily(Base):
    __tablename__ = "weather_daily"
    __table_args__ = (
        UniqueConstraint("field_id", "sim_date", "is_forecast", name="uq_weather_field_date_fc"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    sim_date: Mapped[date] = mapped_column(Date, nullable=False)
    rainfall_mm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    humidity_pct: Mapped[float] = mapped_column(Float, nullable=False, default=60.0)
    temp_min: Mapped[float] = mapped_column(Float, nullable=False)
    temp_max: Mapped[float] = mapped_column(Float, nullable=False)
    is_forecast: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Ore di bagnatura fogliare: per la peronospora conta più della pioggia in sé.
    leaf_wetness_h: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Variabili sinottiche: servono al modello di previsione, che costruisce le
    # sue feature da QUESTA tabella — che contiene solo i giorni già attraversati.
    pressure_hpa: Mapped[float] = mapped_column(Float, nullable=False, default=1013.25)
    cloud_pct: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)
    wind_dir_deg: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    wind_speed_kmh: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # La forma della giornata, ricavata dalle ore in weather_tape.py. Una media
    # giornaliera non distingue "coperto tutto il giorno" da "schiarita, poi si
    # copre", e la seconda dice qualcosa su domani. Ordine e nomi sono quelli di
    # INTRADAY_FIELDS: il modello li legge posizionalmente.
    d_pressure_intraday: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pressure_drop_today: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cloud_evening: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cloud_trend: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    dewpoint_depression_pm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    wind_veer: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    precip_hours_today: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rh_evening_excess: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Valorizzata solo sulle righe di previsione: e' l'uscita del modello.
    rain_probability: Mapped[float | None] = mapped_column(Float, nullable=True)


class WeatherTape(Base):
    """La registrazione meteo reale che il campo riproduce.

    Contiene il futuro della partita, quindi NESSUNA query di gioco deve
    leggerla: il meteo visibile all'agente vive in `weather_daily`, che riceve
    un giorno alla volta man mano che l'orologio simulato lo attraversa.
    """

    __tablename__ = "weather_tape"
    __table_args__ = (
        UniqueConstraint("field_id", "real_date", name="uq_weather_tape_field_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    real_date: Mapped[date] = mapped_column(Date, nullable=False)
    rainfall_mm: Mapped[float] = mapped_column(Float, nullable=False)
    humidity_pct: Mapped[float] = mapped_column(Float, nullable=False)
    temp_min: Mapped[float] = mapped_column(Float, nullable=False)
    temp_max: Mapped[float] = mapped_column(Float, nullable=False)
    leaf_wetness_h: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pressure_hpa: Mapped[float] = mapped_column(Float, nullable=False)
    cloud_pct: Mapped[float] = mapped_column(Float, nullable=False)
    wind_dir_deg: Mapped[float] = mapped_column(Float, nullable=False)
    wind_speed_kmh: Mapped[float] = mapped_column(Float, nullable=False)
    # La forma della giornata, ricavata dalle ore in weather_tape.py. Una media
    # giornaliera non distingue "coperto tutto il giorno" da "schiarita, poi si
    # copre", e la seconda dice qualcosa su domani. Ordine e nomi sono quelli di
    # INTRADAY_FIELDS: il modello li legge posizionalmente.
    d_pressure_intraday: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pressure_drop_today: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cloud_evening: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cloud_trend: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    dewpoint_depression_pm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    wind_veer: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    precip_hours_today: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    rh_evening_excess: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # "open-meteo" oppure "fallback-csv": la provenienza non si nasconde mai
    source: Mapped[str] = mapped_column(Text, nullable=False)


class ForecastLog(Base):
    """Previsioni emesse e loro esito: la verifica è parte del prodotto.

    Ogni riga nasce quando il modello emette una previsione per il giorno dopo,
    e viene chiusa quando quel giorno viene effettivamente attraversato.
    """

    __tablename__ = "forecast_log"
    __table_args__ = (
        UniqueConstraint("field_id", "target_date", name="uq_forecast_log_field_target"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    target_date: Mapped[date] = mapped_column(Date, nullable=False)
    issued_at_sim: Mapped[datetime] = mapped_column(nullable=False)
    rain_probability: Mapped[float] = mapped_column(Float, nullable=False)
    predicted_rain: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # riferimento per il Brier Skill Score: la climatologia del mese
    climatology_prob: Mapped[float] = mapped_column(Float, nullable=False)
    model_version: Mapped[str] = mapped_column(Text, nullable=False)
    # nulle finché il giorno non viene attraversato
    observed_rain: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    observed_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class DiseaseCatalog(Base):
    __tablename__ = "disease_catalog"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    pathogen_type: Mapped[str] = mapped_column(Text, nullable=False)
    crop_type: Mapped[str] = mapped_column(Text, nullable=False, default="vite")
    symptoms_visible: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    favorable_temp_min: Mapped[float] = mapped_column(Float, nullable=False)
    favorable_temp_max: Mapped[float] = mapped_column(Float, nullable=False)
    favorable_humidity_min: Mapped[float] = mapped_column(Float, nullable=False)
    spread_speed: Mapped[str] = mapped_column(Text, nullable=False)
    severity_score: Mapped[int] = mapped_column(Integer, nullable=False)
    treatment_duration_h: Mapped[int] = mapped_column(Integer, nullable=False)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    image_folder: Mapped[str] = mapped_column(Text, nullable=False)


class Checkpoint(Base):
    # "field_checkpoints" per non collidere con la tabella "checkpoints" del
    # checkpointer LangGraph (memoria di thread), nello stesso database
    __tablename__ = "field_checkpoints"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    cell_x: Mapped[int] = mapped_column(Integer, nullable=False)
    cell_y: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False, default="agent")
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class AgentTask(Base):
    __tablename__ = "agent_tasks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    task_type: Mapped[str] = mapped_column(Text, nullable=False)
    cell_x: Mapped[int] = mapped_column(Integer, nullable=False)
    cell_y: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="in_progress")
    started_at_sim: Mapped[datetime] = mapped_column(nullable=False)
    ends_at_sim: Mapped[datetime] = mapped_column(nullable=False)
    completed_at_sim: Mapped[datetime | None] = mapped_column(nullable=True)
    result_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class FieldEvent(Base):
    __tablename__ = "field_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    cell_x: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cell_y: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    sim_time: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class ProductCatalog(Base):
    """Catalogo dei prodotti curativi ordinabili dall'agente."""

    __tablename__ = "product_catalog"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    product_type: Mapped[str] = mapped_column(Text, nullable=False)  # chemical | biological
    # pathogen_type bersaglio (es. "fungus", "oomycete", "phytoplasma") o "any"
    targets: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    delivery_min_h: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    delivery_max_h: Mapped[int] = mapped_column(Integer, nullable=False, default=72)
    efficacy: Mapped[float] = mapped_column(Float, nullable=False, default=0.8)  # 0..1
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class FieldInventory(Base):
    """Stock di un prodotto disponibile in un campo."""

    __tablename__ = "field_inventory"
    __table_args__ = (
        UniqueConstraint("field_id", "product_id", name="uq_inventory_field_product"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_catalog.id"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ProductOrder(Base):
    """Ordine di un prodotto in consegna, con tempo di arrivo in ore simulate."""

    __tablename__ = "product_orders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_catalog.id"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="in_transit")
    ordered_at_sim: Mapped[datetime] = mapped_column(nullable=False)
    arrives_at_sim: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    field_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("fields.id"), nullable=False)
    messages: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )
