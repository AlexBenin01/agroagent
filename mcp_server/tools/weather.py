"""Tool MCP: meteo e avanzamento del tempo simulato."""
import queries
from db.session import SessionLocal
from field_engine import advance_field_and_publish
from mcp_app import mcp

MAX_ADVANCE_HOURS = 720


@mcp.tool()
async def get_weather_summary(field_id: str, days_back: int = 7) -> dict:
    """Riassunto meteo REALE degli ultimi N giorni simulati: pioggia cumulata,
    umidità media, range di temperatura e ore di bagnatura fogliare. Include la
    previsione probabilistica per domani (orizzonte 1 giorno)."""
    if not 1 <= days_back <= 30:
        raise ValueError("days_back deve essere tra 1 e 30")
    async with SessionLocal() as session:
        field = await queries.get_field_or_error(session, field_id)
        return await queries.weather_summary(session, field, days_back)


@mcp.tool()
async def advance_simulation_time(field_id: str, hours: int) -> dict:
    """Avanza l'orologio SIMULATO del campo di N ore (1-720). Ricalcola meteo,
    umidità del suolo e rischio malattie, completa i task il cui ends_at_sim
    viene raggiunto e genera gli eventi di campo. Notifica il client via SSE."""
    if not 1 <= hours <= MAX_ADVANCE_HOURS:
        raise ValueError(f"hours deve essere tra 1 e {MAX_ADVANCE_HOURS}")
    # valida il field_id prima di delegare al motore
    async with SessionLocal() as session:
        await queries.get_field_or_error(session, field_id)
    return await advance_field_and_publish(field_id, hours)


@mcp.tool()
async def get_rain_forecast(field_id: str) -> dict:
    """Probabilità che DOMANI piova (>= 1 mm), da un modello statistico
    addestrato su dati meteo reali del Veneto 1996-2024. Orizzonte: 1 giorno.

    Restituisce una probabilità, non un sì/no: 'rain_probability' 0.0-1.0 e
    'climatology_prob', cioè quanto pioverebbe di norma in quel mese. Serve a
    decidere se rimandare un trattamento fungicida, che la pioggia dilaverebbe.
    """
    async with SessionLocal() as session:
        field = await queries.get_field_or_error(session, field_id)
        return await queries.rain_forecast(session, field)


@mcp.tool()
async def get_forecast_skill(field_id: str) -> dict:
    """Quanto sono state affidabili finora le previsioni di pioggia in questa
    partita: quante emesse, azzeccate e sbagliate, più Brier score e Brier
    Skill Score rispetto alla climatologia.

    Il conteggio azzeccate/sbagliate da solo inganna su eventi sbilanciati: il
    Brier Skill Score è il metro corretto, positivo se il modello batte la
    climatologia. Con meno di 30 previsioni verificate la risposta include un
    avviso sulla numerosità.
    """
    async with SessionLocal() as session:
        field = await queries.get_field_or_error(session, field_id)
        return await queries.forecast_skill(session, field)
