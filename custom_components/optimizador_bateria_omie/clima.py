"""Features de clima para el forecaster ML (F5-U5, RF-05).

Dos fuentes opcionales y configurables por *Reconfigurar*:
- ``entity_id_clima``: entidad ``weather.*`` de la AEMET — su atributo
  ``forecast`` (formato estándar de HA) da la **temperatura media
  prevista** de un día (hoy/mañana para las features de predicción).
- ``entity_id_temp_historico``: sensor de temperatura de la AEMET —
  su history del recorder da las **medias diarias históricas** para las
  features de entrenamiento.

Sin configurar (o sin datos), las features de temperatura viajan
como NaN y ``HistGradientBoosting`` las ignora (máscara de U2).
"""
# versión 0.18.0

import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from custom_components.optimizador_bateria_omie.const import (
    TRAMOS_POR_DIA,
)

_LOGGER = logging.getLogger(__name__)


def temperatura_media_prevista(
    hass: Any, entity_id: str, fecha: date
) -> float | None:
    """Media de las temperaturas del ``forecast`` de ``fecha``.

    ``None`` si la entidad no existe, no está disponible, no tiene
    ``forecast`` o no hay periodos de esa fecha.
    """
    if not entity_id:
        return None
    estado = hass.states.get(entity_id)
    if estado is None or estado.state in ("unavailable", "unknown"):
        return None
    prevision = (estado.attributes or {}).get("forecast") or []
    valores: list[float] = []
    for periodo in prevision:
        try:
            momento = datetime.fromisoformat(str(periodo.get("datetime")))
        except (TypeError, ValueError):
            continue
        if momento.date() != fecha:
            continue
        temperatura = periodo.get("temperature")
        if isinstance(temperatura, (int, float)):
            valores.append(float(temperatura))
    if not valores:
        return None
    return sum(valores) / len(valores)


def temperaturas_previstas_por_tramo(
    hass: Any, entity_id: str, fecha: date
) -> dict[int, float]:
    """Temperatura prevista (°C) por tramo 0-95 de ``fecha``.

    0.18.0 (paso B): el forecast horario (``forecast_hourly``, AEMET)
    da la temperatura de CADA tramo — la señal real de la aerotermia.
    Si la entidad solo ofrece el forecast diario, su temperatura se
    replica a todos los tramos (mejor que NaN: los grados de
    calentamiento siguen distinguiendo días fríos).
    """
    if not entity_id:
        return {}
    estado = hass.states.get(entity_id)
    if estado is None or estado.state in ("unavailable", "unknown"):
        return {}
    atributos = estado.attributes or {}

    # Forecast horario: una temperatura por hora (4 tramos cada una)
    horaria: dict[int, float] = {}
    for periodo in atributos.get("forecast_hourly") or []:
        try:
            momento = datetime.fromisoformat(
                str(periodo.get("datetime"))
            ).astimezone()
        except (TypeError, ValueError):
            continue
        if momento.date() != fecha:
            continue
        temperatura = periodo.get("temperature")
        if isinstance(temperatura, (int, float)):
            tramo_hora = momento.hour * 4 + momento.minute // 15
            horaria[tramo_hora] = float(temperatura)
    por_tramo: dict[int, float] = {}
    for tramo_hora, temperatura in horaria.items():
        for i in range(4):
            if tramo_hora + i < TRAMOS_POR_DIA:
                por_tramo[tramo_hora + i] = temperatura
    if por_tramo:
        return por_tramo

    # Fallback diario: temperatura del día replicada a los 96 tramos
    media = temperatura_media_prevista(hass, entity_id, fecha)
    if media is None:
        return {}
    return {tramo: media for tramo in range(TRAMOS_POR_DIA)}


def _consultar_recorder(hass, entity_id, inicio, fin) -> list:
    """Consulta bloqueante al recorder (se ejecuta en el executor)."""
    # pylint: disable=import-outside-toplevel
    from homeassistant.components.recorder import history

    datos = history.get_significant_states(hass, inicio, fin, [entity_id])
    return datos.get(entity_id, [])


def temperaturas_diarias(hass, entity_id: str, dias: int) -> dict:
    """Medias diarias (°C) de los últimos ``dias`` días desde el
    recorder de HA — bloqueante: usar con ``async_add_executor_job``.

    Estados no numéricos o vacíos se descartan; sin ``entity_id``
    devuelve ``{}``. Aislada como función para que los tests la
    sustituyan sin tocar la base de datos real.
    """
    if not entity_id:
        return {}
    return _temperaturas_recorder(hass, entity_id, dias, por_tramo=False)


def temperaturas_por_tramo(
    hass, entity_id: str, dias: int
) -> dict[tuple[date, int], float]:
    """Temperatura (°C) por ``(fecha, tramo)`` de los últimos
    ``dias`` días, desde el recorder — bloqueante: executor job.

    0.18.0 (paso B): el histórico por tramo es la señal real de la
    aerotermia para entrenar; sin ``entity_id`` devuelve ``{}``.
    """
    if not entity_id:
        return {}
    return _temperaturas_recorder(hass, entity_id, dias, por_tramo=True)


def _temperaturas_recorder(
    hass, entity_id: str, dias: int, por_tramo: bool
):
    fin = datetime.now(tz=UTC)
    inicio = fin - timedelta(days=dias)
    try:
        estados = _consultar_recorder(hass, entity_id, inicio, fin)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning(
            "Histórico de temperatura no disponible: %s", err
        )
        return {}
    por_dia: defaultdict[date, list[float]] = defaultdict(list)
    por_dia_tramo: defaultdict[tuple[date, int], list[float]] = (
        defaultdict(list)
    )
    for estado in estados:
        try:
            valor = float(estado.state)
        except (TypeError, ValueError):
            continue
        momento = getattr(estado, "last_updated", None)
        if momento is None:
            continue
        local = momento.astimezone()
        por_dia[local.date()].append(valor)
        por_dia_tramo[
            (local.date(), local.hour * 4 + local.minute // 15)
        ].append(valor)
    if por_tramo:
        return {
            clave: sum(valores) / len(valores)
            for clave, valores in por_dia_tramo.items()
            if valores
        }
    return {
        dia: sum(valores) / len(valores)
        for dia, valores in por_dia.items()
        if valores
    }
