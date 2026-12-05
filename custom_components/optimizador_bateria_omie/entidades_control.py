"""Entidades de control (F4): switch, numbers calientes y sensor de estado.

- ``SwitchControlActivo``: habilitador de escrituras reales (default
  OFF → dry-run forzado).
- ``NumberParametroPlanner``: los 10 parámetros del plan editables **en
  caliente**: escriben en ``entry.data`` (vía ``async_update_entry``,
  0.12.3) y disparan el recálculo inmediato del plan.
- ``SensorEstadoControl``: diagnóstico con los estados
  ``inactivo`` / ``dry_run`` / ``gradual`` / ``sin_telemetria`` /
  ``activo`` / ``fallback_bloqueado`` (D-F5.3.4).

Ninguna entidad escribe en el inversor por sí misma: todo pasa por el
``EjecutorControl`` y sus salvaguardas.
"""
# versión 0.17.3

import logging
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import UnitOfPower
from homeassistant.helpers.entity import DeviceInfo, EntityCategory

from custom_components.optimizador_bateria_omie.const import (
    ALGORITMO_GREEDY,
    ALGORITMO_LP,
    CONF_ALGORITMO_PLANNER,
    CONF_BLOQUE_MINUTOS,
    CONF_EFICIENCIA_ROUND_TRIP,
    CONF_MARGEN_ARBITRAJE,
    CONF_POTENCIA_MAX_CARGA,
    CONF_POTENCIA_MAX_DESCARGA,
    CONF_PRECIO_EXCEDENTES,
    CONF_PRECIO_MAX_COMPRA,
    CONF_PRECIO_MIN_VENTA,
    CONF_SOC_MAX,
    CONF_SOC_MIN,
    DEFAULT_BLOQUE_MINUTOS,
    DEFAULT_EFICIENCIA_ROUND_TRIP,
    DEFAULT_MARGEN_ARBITRAJE,
    DEFAULT_POTENCIA_MAX_CARGA,
    DEFAULT_POTENCIA_MAX_DESCARGA,
    DEFAULT_PRECIO_EXCEDENTES,
    DEFAULT_PRECIO_MAX_COMPRA,
    DEFAULT_PRECIO_MIN_VENTA,
    DEFAULT_SOC_MAX,
    DEFAULT_SOC_MIN,
    DOMAIN,
    NUMBER_BLOQUE_MINUTOS,
    NUMBER_EFICIENCIA_ROUND_TRIP,
    NUMBER_MARGEN_ARBITRAJE,
    NUMBER_POTENCIA_MAX_CARGA,
    NUMBER_POTENCIA_MAX_DESCARGA,
    NUMBER_PRECIO_EXCEDENTES,
    NUMBER_PRECIO_MAX_COMPRA,
    NUMBER_PRECIO_MIN_VENTA,
    NUMBER_SOC_MAX,
    NUMBER_SOC_MIN,
    SENSOR_ESTADO_CONTROL,
    SENSOR_FORECAST_QUALITY,
    SWITCH_CONTROL_ACTIVO,
    SWITCH_USAR_LP,
)

_LOGGER = logging.getLogger(__name__)


def _device_info() -> DeviceInfo:
    """Dispositivo compartido con F1/F2/F3."""
    return DeviceInfo(
        identifiers={(DOMAIN, "optimizador_bateria_omie")},
        name="Optimizador Batería OMIE",
        manufacturer="Custom Component",
        model="Optimizador Batería OMIE",
    )


class SwitchControlActivo(SwitchEntity):
    """Habilitador de las escrituras reales del executor.

    Desde 0.15.4 la voluntad es persistente: tras un arranque el
    control se auto-activa salvo que el apagado fuese voluntario
    (queda notificado y persiste) o un fallback (intervención humana).
    """

    _attr_unique_id = SWITCH_CONTROL_ACTIVO
    _attr_name = "Control activo"
    _attr_has_entity_name = True
    _attr_icon = "mdi:play-circle-outline"

    def __init__(self, ejecutor) -> None:
        """Inicializa con el EjecutorControl."""
        self._ejecutor = ejecutor

    @property
    def device_info(self) -> DeviceInfo:
        """Dispositivo compartido."""
        return _device_info()

    @property
    def is_on(self) -> bool:
        """Estado del habilitador."""
        return self._ejecutor.control_activo

    async def async_turn_on(self, **kwargs) -> None:
        """Habilita las escrituras reales (bajo salvaguardas)."""
        await self._ejecutor.async_set_control_activo(True)

    async def async_turn_off(self, **kwargs) -> None:
        """Fuerza el dry-run (ninguna escritura)."""
        await self._ejecutor.async_set_control_activo(False)


def escribir_parametro_caliente(hass, entry, clave: str, valor) -> None:
    """Escribe un parámetro en ``entry.data`` vía API de HA (0.12.3).

    HA convirtió ``entry.data`` en un ``MappingProxyType`` inmutable:
    la mutación in-place del hack D16 levanta ``'mappingproxy' object
    does not support item assignment``. La vía oficial es
    ``hass.config_entries.async_update_entry`` con una copia del
    mapping (sin disparar recarga de la integración).

    ``hass`` se recibe por argumento (INFORME_switch_lp): el atributo
    ``ConfigEntry.hass`` era una API interna eliminada en HA 2026.11
    — las entidades usan su ``self.hass`` heredado de la plataforma.
    """
    datos = dict(entry.data)
    datos[clave] = valor
    hass.config_entries.async_update_entry(entry, data=datos)


class SwitchUsarLP(SwitchEntity):
    """Selección en caliente del planner: LP (ON) o greedy (OFF, D-F5.2).

    Nomenclatura de comportamiento (0.17.3), no de motor: ON = «coste
    mínimo» (LP: reparte la carga por los tramos más baratos del día;
    en la madrugada arranca tarde pero completa), OFF = «carga
    temprana» (greedy: la carga garantizada arranca a las 00:00).
    Conmuta ``entry.data["algoritmo_planificador"]`` y recalcula el
    plan al instante; si el LP fallara, el CoordinadorPlan recurre al
    greedy solo (nada que hacer aquí).
    """

    _attr_unique_id = SWITCH_USAR_LP
    _attr_name = "Coste mínimo (LP)"
    _attr_has_entity_name = True
    _attr_icon = "mdi:math-compass"

    def __init__(self, entry, coordinador_plan) -> None:
        """Inicializa con la entrada y el CoordinadorPlan."""
        self._entry = entry
        self._coordinador_plan = coordinador_plan

    @property
    def device_info(self) -> DeviceInfo:
        """Dispositivo compartido."""
        return _device_info()

    @property
    def is_on(self) -> bool:
        return (
            self._entry.data.get(CONF_ALGORITMO_PLANNER, ALGORITMO_GREEDY)
            == ALGORITMO_LP
        )

    async def async_turn_on(self, **kwargs) -> None:
        """Conmuta a LP y recalcula (≤ 1 s esperado con CBC)."""
        escribir_parametro_caliente(
            self.hass, self._entry, CONF_ALGORITMO_PLANNER, ALGORITMO_LP
        )
        await self._coordinador_plan.async_recalcular("algoritmo_lp")
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        """Vuelve al greedy y recalcula."""
        escribir_parametro_caliente(
            self.hass, self._entry, CONF_ALGORITMO_PLANNER, ALGORITMO_GREEDY
        )
        await self._coordinador_plan.async_recalcular("algoritmo_greedy")
        self.async_write_ha_state()


class NumberParametroPlanner(NumberEntity):
    """Parámetro del plan editable en caliente (escribe entry.data).

    Mutación in-place de ``entry.data`` + recálculo inmediato del plan
    (D16): HA no ofrece API oficial para parámetros en caliente y así
    la entrada no se recrea; los valores también quedan persistidos al
    pasar por ``reconfigure``.
    """

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        entry,
        coordinador_plan,
        clave: str,
        nombre: str,
        unique_id: str,
        minimo: float,
        maximo: float,
        paso: float,
        default: float,
        unidad: str | None = None,
        ejecutor=None,
    ) -> None:
        """Inicializa el number con su parámetro del plan."""
        self._entry = entry
        self._coordinador_plan = coordinador_plan
        self._ejecutor = ejecutor
        self._clave = clave
        self._default = default
        self._attr_name = nombre
        self._attr_unique_id = unique_id
        self._attr_native_min_value = minimo
        self._attr_native_max_value = maximo
        self._attr_native_step = paso
        if unidad:
            self._attr_native_unit_of_measurement = unidad

    @property
    def device_info(self) -> DeviceInfo:
        """Dispositivo compartido."""
        return _device_info()

    @property
    def native_value(self) -> float:
        """Valor actual del parámetro (entry.data o default)."""
        return float(self._entry.data.get(self._clave, self._default))

    async def async_set_native_value(self, valor: float) -> None:
        """Escribe en entry.data y recalcula el plan inmediato.

        La escritura usa ``async_update_entry`` (0.12.2):
        ``entry.data`` es inmutable desde HA 2026.x. Con ``soc_min`` y
        ``control_activo`` ON, además reescribe los
        límites 217/218 del inversor (0.11.6): el plan y el registro
        real (visible en la entidad Solarman ``battery_low_soc``)
        quedan sincronizados sin esperar a la reactivación.
        """
        escribir_parametro_caliente(
            self.hass, self._entry, self._clave, round(float(valor), 6)
        )
        _LOGGER.info(
            "Parámetro %s = %s (en caliente); recalculando el plan",
            self._clave,
            valor,
        )
        await self._coordinador_plan.async_recalcular("number")
        if (
            self._clave == CONF_SOC_MIN
            and self._ejecutor is not None
        ):
            await self._ejecutor.async_actualizar_limites_soc()


def crear_numbers(entry, coordinador_plan, ejecutor=None) -> list[
    NumberParametroPlanner
]:
    """Las 10 entidades number de los parámetros del plan (F4 + F5.3)."""
    definiciones = [
        (
            CONF_PRECIO_MAX_COMPRA, "Precio máximo de compra",
            NUMBER_PRECIO_MAX_COMPRA, 0.0, 1.0, 0.005,
            DEFAULT_PRECIO_MAX_COMPRA, "€/kWh",
        ),
        (
            CONF_PRECIO_MIN_VENTA, "Precio mínimo de venta",
            NUMBER_PRECIO_MIN_VENTA, 0.0, 1.0, 0.005,
            DEFAULT_PRECIO_MIN_VENTA, "€/kWh",
        ),
        (
            CONF_MARGEN_ARBITRAJE, "Margen de arbitraje",
            NUMBER_MARGEN_ARBITRAJE, 0.0, 0.1, 0.001,
            DEFAULT_MARGEN_ARBITRAJE, "€/kWh",
        ),
        (
            CONF_SOC_MIN, "SOC mínimo",
            NUMBER_SOC_MIN, 5.0, 50.0, 1.0,
            DEFAULT_SOC_MIN, "%",
        ),
        (
            CONF_SOC_MAX, "SOC máximo",
            NUMBER_SOC_MAX, 50.0, 100.0, 1.0,
            DEFAULT_SOC_MAX, "%",
        ),
        (
            CONF_POTENCIA_MAX_CARGA, "Potencia máxima de carga",
            NUMBER_POTENCIA_MAX_CARGA, 0.0, 6900.0, 50.0,
            DEFAULT_POTENCIA_MAX_CARGA, UnitOfPower.WATT,
        ),
        (
            CONF_POTENCIA_MAX_DESCARGA, "Potencia máxima de descarga",
            NUMBER_POTENCIA_MAX_DESCARGA, 0.0, 6900.0, 50.0,
            DEFAULT_POTENCIA_MAX_DESCARGA, UnitOfPower.WATT,
        ),
        (
            CONF_EFICIENCIA_ROUND_TRIP, "Eficiencia round-trip",
            NUMBER_EFICIENCIA_ROUND_TRIP, 70.0, 95.0, 1.0,
            DEFAULT_EFICIENCIA_ROUND_TRIP, "%",
        ),
        (
            CONF_PRECIO_EXCEDENTES, "Factor de precio de excedentes",
            NUMBER_PRECIO_EXCEDENTES, 0.0, 1.0, 0.005,
            DEFAULT_PRECIO_EXCEDENTES, "factor",
        ),
        (
            CONF_BLOQUE_MINUTOS, "Minutos de bloque de compromiso",
            NUMBER_BLOQUE_MINUTOS, 15.0, 120.0, 15.0,
            DEFAULT_BLOQUE_MINUTOS, "min",
        ),
    ]
    return [
        NumberParametroPlanner(
            entry,
            coordinador_plan,
            clave,
            nombre,
            unique_id,
            minimo,
            maximo,
            paso,
            default,
            unidad,
            ejecutor,
        )
        for (
            clave,
            nombre,
            unique_id,
            minimo,
            maximo,
            paso,
            default,
            unidad,
        ) in definiciones
    ]


class SensorEstadoControl(SensorEntity):
    """Diagnóstico del estado del control (D12)."""

    _attr_unique_id = SENSOR_ESTADO_CONTROL
    _attr_name = "Estado de control"
    _attr_has_entity_name = True
    _attr_icon = "mdi:shield-check"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, ejecutor) -> None:
        """Inicializa con el EjecutorControl."""
        self._ejecutor = ejecutor

    @property
    def device_info(self) -> DeviceInfo:
        """Dispositivo compartido."""
        return _device_info()

    async def async_added_to_hass(self) -> None:
        """Repinta cuando el executor cambia de estado."""
        self._cancelar = self._ejecutor.async_registrar_callback(
            self.async_write_ha_state
        )

    async def async_will_remove_from_hass(self) -> None:
        """Cancela la suscripción al executor."""
        cancelar = getattr(self, "_cancelar", None)
        if cancelar is not None:
            cancelar()

    @property
    def native_value(self) -> str | None:
        """Estado visible (D-F5.3.4): ver ``_actualizar_estado``."""
        return self._ejecutor.estado

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Detalle del executor (motivo, fallos, escrituras, modo manual)."""
        return self._ejecutor.estado_detalle


class SensorForecastQuality(SensorEntity):
    """Diagnóstico del forecaster ML de consumo (F5-U2).

    Estado: MAPE del backtest del ML o ``sin_modelo``. Atributos:
    comparación con el perfil (guardrail D-F5.2), fuente activa y
    tamaño del último entrenamiento.
    """

    _attr_unique_id = SENSOR_FORECAST_QUALITY
    _attr_name = "Forecast quality"
    _attr_has_entity_name = True
    _attr_icon = "mdi:chart-box-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, predictor) -> None:
        """Inicializa con el PredictorConsumo."""
        self._predictor = predictor

    @property
    def device_info(self) -> DeviceInfo:
        """Dispositivo compartido."""
        return _device_info()

    @property
    def native_value(self) -> Any:
        """MAPE del backtest del ML o ``sin_modelo``."""
        mape = self._predictor.metricas_ml.get("mape_ml")
        return round(float(mape), 2) if mape is not None else "sin_modelo"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Métricas del último reentrenamiento."""
        metricas = dict(self._predictor.metricas_ml)
        metricas["fuente_consumo"] = self._predictor.fuente_consumo_activa
        return {
            key: valor for key, valor in metricas.items() if valor is not None
        }
