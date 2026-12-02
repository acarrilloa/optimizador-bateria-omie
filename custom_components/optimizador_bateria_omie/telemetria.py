"""Telemetría del inversor: dataclass, Store de validación y coordinador."""
# versión 0.16.10

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from custom_components.optimizador_bateria_omie.const import (
    CONF_ENTITY_ID_CONSUMO_CASA,
    CONF_ENTITY_ID_CORRIENTE_BATERIA,
    CONF_ENTITY_ID_POTENCIA_BATERIA,
    CONF_ENTITY_ID_PRODUCCION_FV,
    CONF_ENTITY_ID_SOC_BATERIA,
    CONF_ENTITY_ID_TEMP_BATERIA,
    CONF_ENTITY_ID_TEMP_INVERSOR,
    CONF_INTERVALO_TELEMETRIA,
    CONF_TELEMETRY_SOURCE,
    DEBOUNCE_TELEMETRIA,
    DEFAULT_ENTITY_ID_CORRIENTE_BATERIA,
    EVENT_SIN_TELEMETRIA,
    SIGNAL_VALIDACION_CAMBIADA,
    STORE_KEY_PROBE,
    TELEMETRY_SOURCE_MODBUS,
    VERSION_STORE_PROBE,
)
from custom_components.optimizador_bateria_omie.mapa_registros import (
    ErrorMapaRegistros,
    MapaRegistros,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class TelemetriaInversor:
    """Telemetría instantánea del inversor.

    Convención de signos Deye (D16): ``potencia_bateria`` es
    **+descarga / −carga** en W; ``corriente_bateria`` igual (A).
    Una magnitud ``None`` significa "no disponible o sin dirección
    en el mapa de la familia"; nunca se inventan valores.
    """

    soc: float | None
    potencia_bateria: float | None
    corriente_bateria: float | None
    consumo_casa: float | None
    produccion_fv: float | None
    temperatura_inversor: float | None
    temperatura_bateria: float | None
    ts_actualizacion: datetime
    # 0.15.1: ``last_updated`` de la entidad de SOC (UTC). Detecta el
    # SOC congelado por caída del datalogger: ``ts_actualizacion`` es
    # la hora del SONDEO y no distingue un valor viejo repetido.
    soc_ts: datetime | None = None
    # 0.16.10: HA no reescribe un estado idéntico, así que una batería
    # descansando en su suelo (SOC plano) deja ``soc_ts`` clavado
    # aunque el pipeline esté vivo. El ``last_updated`` del consumo de
    # casa (magnitud que se mueve a cada sondeo) es la señal real de
    # vida: con él fresco, un SOC plano es un dato REAL y no un
    # datalogger caído (falso «SOC congelado» del 1-dic 18:00→01:20).
    heartbeat_ts: datetime | None = None


class GestorValidacion:
    """Gestiona el estado de validación de familia en ``hass.storage``.

    Persiste ``{"familia", "probe_addr", "probe_funcion",
    "ultima_validacion_ts"}`` (D13) y emite la señal
    ``SIGNAL_VALIDACION_CAMBIADA`` en cada cambio para que el sensor
    diagnóstico se repinte.
    """

    def __init__(self, hass: HomeAssistant, store: Store | None = None) -> None:
        """Inicializa el gestor; ``store`` es inyectable para tests."""
        self.hass = hass
        self._store = store or Store(
            hass, VERSION_STORE_PROBE, STORE_KEY_PROBE
        )
        self.estado: dict = {}

    async def async_cargar(self) -> dict:
        """Carga el estado persistido (vacío si no hay nada)."""
        datos = await self._store.async_load()
        self.estado = datos or {}
        return self.estado

    async def async_guardar(self, datos: dict) -> None:
        """Persiste el estado de validación y notifica el cambio."""
        self.estado = dict(datos)
        await self._store.async_save(self.estado)
        async_dispatcher_send(self.hass, SIGNAL_VALIDACION_CAMBIADA)

    async def async_borrar(self) -> None:
        """Borra la validación (familia a "ninguna") y notifica."""
        self.estado = {}
        await self._store.async_save({})
        async_dispatcher_send(self.hass, SIGNAL_VALIDACION_CAMBIADA)

    async def async_revalidar(self, mapa: MapaRegistros) -> dict:
        """Revalidación al arranque (m1).

        Si la familia del Store ya no existe en el mapa o su
        ``probe_addr`` difiere del YAML actual, se invalida y se
        requiere un nuevo ``probe_registers``.
        """
        datos = await self.async_cargar()
        familia = datos.get("familia") if datos else None
        if not familia:
            return datos

        try:
            addr_actual = mapa.probe(familia)["addr"]
        except ErrorMapaRegistros:
            _LOGGER.warning(
                "La familia %s ya no existe en el mapa de registros: "
                "validación invalidada",
                familia,
            )
            await self.async_borrar()
            return {}

        if datos.get("probe_addr") != addr_actual:
            _LOGGER.warning(
                "probe_addr cambió (Store: %s, YAML: %s): la familia %s "
                "queda invalidada; ejecuta de nuevo probe_registers",
                datos.get("probe_addr"), addr_actual, familia,
            )
            await self.async_borrar()
            return {}

        return datos

    @property
    def familia(self) -> str | None:
        """Familia validada actual (``None`` si no hay validación)."""
        return self.estado.get("familia") or None


class CoordinadorTelemetria(DataUpdateCoordinator[TelemetriaInversor]):
    """Coordinador de telemetría del inversor (intervalo configurable)."""

    def __init__(
        self,
        hass: HomeAssistant,
        cliente,
        gestor: GestorValidacion,
        entry,
    ) -> None:
        """Inicializa el coordinador de telemetría.

        ``cliente`` es un ``ClienteSolarman`` (o ``None`` si la fuente
        es ``ha_entities``); nunca se instancia aquí.
        """
        intervalo = entry.data.get(CONF_INTERVALO_TELEMETRIA, 30)
        super().__init__(
            hass,
            _LOGGER,
            name="Optimizador Batería OMIE Telemetría",
            update_interval=timedelta(seconds=intervalo),
            config_entry=entry,
        )
        self._cliente = cliente
        self._gestor = gestor
        self._telemetry_source = entry.data.get(
            CONF_TELEMETRY_SOURCE, TELEMETRY_SOURCE_MODBUS
        )
        # Última disponibilidad conocida (0.11.2): para disparar el
        # evento solo en las transiciones, no en cada ciclo
        self._telemetria_disponible: bool | None = None
        # Observaciones no disponibles consecutivas (D-F5.3.3): los
        # gaps transitorios de Solarman (< debounce) no declinan la
        # caída ni disparan el evento
        self._no_disponibles_consecutivas = 0

    @property
    def cliente(self):
        """Cliente Solarman asociado (None si la fuente es ha_entities)."""
        return self._cliente

    def _evaluar_disponibilidad(self, datos) -> None:
        """Dispara el evento ``EVENT_SIN_TELEMETRIA`` en transiciones.

        ``soc`` es la referencia de disponibilidad: sin él el plan entra
        en ``sin_telemetria`` aunque otras magnitudes lleguen. El
        evento lleva ``{"disponible": bool, "motivo": str}`` para que
        automatizaciones de notificación (móvil) alerten de la caída y
        de la recuperación del inversor.

        Debounce (D-F5.3.3): la caída se declara tras 2 observaciones
        no disponibles consecutivas; la recuperación, con la primera
        lectura buena. Los gaps transitorios de Solarman no generan
        eventos falsos.
        """
        disponible = datos is not None and datos.soc is not None
        if disponible:
            self._no_disponibles_consecutivas = 0
        else:
            self._no_disponibles_consecutivas += 1
            if self._no_disponibles_consecutivas < DEBOUNCE_TELEMETRIA:
                return
        # La primera observación no dispara evento: al arrancar HA la
        # telemetría ya puede estar caída y avisar de "disponible"
        # tras cada reinicio sería ruido
        if self._telemetria_disponible is None:
            self._telemetria_disponible = disponible
            return
        if disponible == self._telemetria_disponible:
            return
        self._telemetria_disponible = disponible
        self.hass.bus.async_fire(
            EVENT_SIN_TELEMETRIA,
            {
                "disponible": disponible,
                "motivo": (
                    f"telemetría disponible (SOC {datos.soc} %)"
                    if disponible
                    else "SOC no disponible: entities Solarman sin "
                    "datos o inversor desconectado (¿WiFi?)"
                ),
            },
        )
        if disponible:
            _LOGGER.info("Telemetría recuperada (%s)", EVENT_SIN_TELEMETRIA)
        else:
            _LOGGER.warning(
                "Telemetría perdida: inversor sin datos (%s)",
                EVENT_SIN_TELEMETRIA,
            )

    async def _async_update_data(self) -> TelemetriaInversor:
        """Actualiza la telemetría según la fuente configurada."""
        if self._telemetry_source == TELEMETRY_SOURCE_MODBUS:
            # C5: guard ANTES de tocar Modbus
            datos = await self._gestor.async_cargar()
            familia = datos.get("familia") if datos else None
            if familia is None:
                raise UpdateFailed(
                    "Sin familia validada. Ejecuta "
                    "optimizador_bateria_omie.probe_registers con el SOC "
                    "actual de la APP Solarman, o revisa "
                    "sensor.optimizador_bateria_omie_familia_validada."
                )
            telemetria = await self._cliente.leer_telemetria(familia)
            self._evaluar_disponibilidad(telemetria)
            return telemetria
        telemetria = self._leer_de_ha_entities()
        self._evaluar_disponibilidad(telemetria)
        return telemetria

    def _leer_de_ha_entities(self) -> TelemetriaInversor:
        """Lee la telemetría de entidades de HA existentes.

        Estados no numéricos o entidades ausentes dejan la magnitud a
        ``None``; nunca se inventan valores.
        """

        def _valor(clave: str, default: str = "") -> float | None:
            entity_id = self.config_entry.data.get(clave, default)
            if not entity_id:
                _LOGGER.debug("Sin entity_id configurado para '%s'", clave)
                return None
            estado = self.hass.states.get(entity_id)
            if estado is None or estado.state in ("unknown", "unavailable"):
                return None
            try:
                return float(estado.state)
            except (TypeError, ValueError):
                _LOGGER.warning("Estado no numérico en %s: %r", entity_id, estado.state)
                return None

        def _ts_entidad(clave: str) -> datetime | None:
            """Last_updated de la entidad (None si no se puede ver)."""
            entity_id = self.config_entry.data.get(clave, "")
            if not entity_id:
                return None
            estado = self.hass.states.get(entity_id)
            return None if estado is None else estado.last_updated

        return TelemetriaInversor(
            soc=_valor(CONF_ENTITY_ID_SOC_BATERIA),
            potencia_bateria=_valor(CONF_ENTITY_ID_POTENCIA_BATERIA),
            corriente_bateria=_valor(
                CONF_ENTITY_ID_CORRIENTE_BATERIA,
                DEFAULT_ENTITY_ID_CORRIENTE_BATERIA,
            ),
            consumo_casa=_valor(CONF_ENTITY_ID_CONSUMO_CASA),
            produccion_fv=_valor(CONF_ENTITY_ID_PRODUCCION_FV),
            temperatura_inversor=_valor(CONF_ENTITY_ID_TEMP_INVERSOR),
            temperatura_bateria=_valor(CONF_ENTITY_ID_TEMP_BATERIA),
            ts_actualizacion=datetime.now(tz=UTC),
            soc_ts=_ts_entidad(CONF_ENTITY_ID_SOC_BATERIA),
            heartbeat_ts=_ts_entidad(CONF_ENTITY_ID_CONSUMO_CASA),
        )
