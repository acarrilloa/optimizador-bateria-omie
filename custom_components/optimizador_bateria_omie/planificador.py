"""Planificador greedy por tramos de 15 min (F3, dry-run).

Función **pura y determinista** (D17): ``planificar()`` no toca HA, no
consulta nada y **nunca escribe en el inversor**. Recorre los tramos de
hoy (+ mañana si hay precios) en orden cronológico con balance SOC y
prioriza: (1) autoconsumo, (2) arbitraje de compra si el tramo es
barato en contexto **y el ciclo compensa contra el máximo de precios
futuro del horizonte** — ``precio/η + margen`` — (0.11.0), (3)
arbitraje de venta solo si el ciclo compensa tras la eficiencia
round-trip **y el tramo es un pico del horizonte** — ``precio >=
máximo futuro``; nunca en el mismo tramo que una carga desde red
(0.11.1) —, (4) mantener. Precio ≤ 0 → carga desde red hasta
``soc_max`` (D9).

0.17.0 — **carga garantizada al amanecer**: regla preferente antes
del arbitraje. En la ventana de madrugada (00:00 a
``fin_ventana_madrugada_h``), con ``precio_max_compra`` como tapa
dura, carga a máxima potencia desde el inicio de la ventana hasta el
SOC objetivo **efectivo**: ``min(soc_objetivo_madrugada, soc_min +
déficit previsto 08:00-14:00 + margen de cobertura)`` — el objetivo se
modula con el pronóstico de la mañana (día suave → menos carga; día
frío con aerotermia → hasta el tope). Para HOY la regla solo aplica a
tramos futuros de una madrugada en curso (plan construido de
madrugada); para MAÑANA aplica a la ventana completa.

``precio_max_compra`` y ``precio_min_venta`` son **guardarraíles de
seguridad absolutos** (0.11.0), no criterios de negocio: si el cap de
compra dispara, el día entero es demasiado caro para cargar aunque el
ciclo compense; el piso de venta solo evita verter a precios ≈ 0 o
negativos (la venta de batería la guarda el ``ciclo_compensa`` y la
regla de pico).

La restricción dura de potencia contratada (D10) limita la carga desde
red: ``min(potencia_max_carga, potencia_contratada − consumo − margen)``,
nunca negativa. Sin precios → ``sin_precios``; perfil insuficiente →
plan trivial de solo-autoconsumo (D18). Nada se inventa.
"""
# versión 0.19.0

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import median

from custom_components.optimizador_bateria_omie.const import (
    CONF_CAPACIDAD_BATERIA_KWH,
    CONF_EFICIENCIA_ROUND_TRIP,
    CONF_FIN_VENTANA_MADRUGADA_H,
    CONF_MARGEN_ARBITRAJE,
    CONF_MARGEN_COBERTURA_WH,
    CONF_MARGEN_POTENCIA,
    CONF_PERMITIR_CARGA_RED,
    CONF_PERMITIR_VENTA_RED,
    CONF_POTENCIA_CONTRATADA,
    CONF_POTENCIA_MAX_CARGA,
    CONF_POTENCIA_MAX_DESCARGA,
    CONF_PRECIO_MAX_COMPRA,
    CONF_PRECIO_MIN_VENTA,
    CONF_SOC_MAX,
    CONF_SOC_MIN,
    CONF_SOC_OBJETIVO_MADRUGADA,
    CONF_VENTANA_COBERTURA_PUNTA_H,
    DEFAULT_CAPACIDAD_BATERIA_KWH,
    DEFAULT_EFICIENCIA_ROUND_TRIP,
    DEFAULT_FIN_VENTANA_MADRUGADA_H,
    DEFAULT_MARGEN_ARBITRAJE,
    DEFAULT_MARGEN_COBERTURA_WH,
    DEFAULT_MARGEN_POTENCIA,
    DEFAULT_PERMITIR_CARGA_RED,
    DEFAULT_PERMITIR_VENTA_RED,
    DEFAULT_POTENCIA_CONTRATADA,
    DEFAULT_POTENCIA_MAX_CARGA,
    DEFAULT_POTENCIA_MAX_DESCARGA,
    DEFAULT_PRECIO_MAX_COMPRA,
    DEFAULT_PRECIO_MIN_VENTA,
    DEFAULT_SOC_MAX,
    DEFAULT_SOC_MIN,
    DEFAULT_SOC_OBJETIVO_MADRUGADA,
    DEFAULT_VENTANA_COBERTURA_PUNTA_H,
    FRACCION_PRECIO_PUNTA,
    HISTERESIS_MADRUGADA_PCT,
    HORA_FIN_MODULACION_MADRUGADA,
    HORA_INICIO_BUSQUEDA_PUNTA,
    MARGEN_TOPE_VENTANA_EUR,
    SUELO_OBJETIVO_MADRUGADA_PCT,
    SUELO_OBJETIVO_PUNTA_PCT,
)
from custom_components.optimizador_bateria_omie.predictor_consumo import (
    TRAMOS_POR_DIA,
    PrediccionDia,
)

_LOGGER = logging.getLogger(__name__)

ACCION_AUTOCONSUMO = "AUTOCONSUMO"
ACCION_CARGA_RED = "CARGA_RED"
ACCION_VENTA_RED = "VENTA_RED"
ACCION_MANTENER = "MANTENER"

ESTADO_OK = "ok"
ESTADO_SIN_PRECIOS = "sin_precios"
ESTADO_PERFIL_INSUFICIENTE = "perfil_insuficiente"
ESTADO_SIN_TELEMETRIA = "sin_telemetria"

DELTA_T_H = 0.25  # tramo de 15 min
FRACCION_TRAMOS_INSUFICIENTES = 0.5


@dataclass
class ParametrosPlanner:
    """Parámetros editables del planificador (todos por reconfigure)."""

    permitir_carga_red: bool = DEFAULT_PERMITIR_CARGA_RED
    permitir_venta_red: bool = DEFAULT_PERMITIR_VENTA_RED
    precio_max_compra: float = DEFAULT_PRECIO_MAX_COMPRA
    precio_min_venta: float = DEFAULT_PRECIO_MIN_VENTA
    margen_arbitraje: float = DEFAULT_MARGEN_ARBITRAJE
    soc_min: float = DEFAULT_SOC_MIN
    soc_max: float = DEFAULT_SOC_MAX
    potencia_max_carga: float = DEFAULT_POTENCIA_MAX_CARGA
    potencia_max_descarga: float = DEFAULT_POTENCIA_MAX_DESCARGA
    potencia_contratada: float = DEFAULT_POTENCIA_CONTRATADA
    margen_potencia: float = DEFAULT_MARGEN_POTENCIA
    eficiencia_round_trip: float = DEFAULT_EFICIENCIA_ROUND_TRIP
    capacidad_bateria_kwh: float = DEFAULT_CAPACIDAD_BATERIA_KWH
    # 0.17.0 — carga garantizada al amanecer
    soc_objetivo_madrugada: float = DEFAULT_SOC_OBJETIVO_MADRUGADA
    fin_ventana_madrugada_h: int = DEFAULT_FIN_VENTANA_MADRUGADA_H
    margen_cobertura_wh: float | None = DEFAULT_MARGEN_COBERTURA_WH
    # 0.19.0 — cobertura garantizada de la punta de tarde
    ventana_cobertura_punta_h: int = DEFAULT_VENTANA_COBERTURA_PUNTA_H

    @classmethod
    def desde_entry(cls, entry) -> "ParametrosPlanner":
        """Parámetros desde ``entry.data`` con defaults (M3)."""
        data = entry.data
        return cls(
            permitir_carga_red=data.get(
                CONF_PERMITIR_CARGA_RED, DEFAULT_PERMITIR_CARGA_RED
            ),
            permitir_venta_red=data.get(
                CONF_PERMITIR_VENTA_RED, DEFAULT_PERMITIR_VENTA_RED
            ),
            precio_max_compra=data.get(
                CONF_PRECIO_MAX_COMPRA, DEFAULT_PRECIO_MAX_COMPRA
            ),
            precio_min_venta=data.get(
                CONF_PRECIO_MIN_VENTA, DEFAULT_PRECIO_MIN_VENTA
            ),
            margen_arbitraje=data.get(
                CONF_MARGEN_ARBITRAJE, DEFAULT_MARGEN_ARBITRAJE
            ),
            soc_min=data.get(CONF_SOC_MIN, DEFAULT_SOC_MIN),
            soc_max=data.get(CONF_SOC_MAX, DEFAULT_SOC_MAX),
            potencia_max_carga=data.get(
                CONF_POTENCIA_MAX_CARGA, DEFAULT_POTENCIA_MAX_CARGA
            ),
            potencia_max_descarga=data.get(
                CONF_POTENCIA_MAX_DESCARGA, DEFAULT_POTENCIA_MAX_DESCARGA
            ),
            potencia_contratada=data.get(
                CONF_POTENCIA_CONTRATADA, DEFAULT_POTENCIA_CONTRATADA
            ),
            margen_potencia=data.get(
                CONF_MARGEN_POTENCIA, DEFAULT_MARGEN_POTENCIA
            ),
            eficiencia_round_trip=data.get(
                CONF_EFICIENCIA_ROUND_TRIP, DEFAULT_EFICIENCIA_ROUND_TRIP
            ),
            capacidad_bateria_kwh=data.get(
                CONF_CAPACIDAD_BATERIA_KWH, DEFAULT_CAPACIDAD_BATERIA_KWH
            ),
            soc_objetivo_madrugada=float(data.get(
                CONF_SOC_OBJETIVO_MADRUGADA,
                DEFAULT_SOC_OBJETIVO_MADRUGADA,
            )),
            fin_ventana_madrugada_h=int(data.get(
                CONF_FIN_VENTANA_MADRUGADA_H,
                DEFAULT_FIN_VENTANA_MADRUGADA_H,
            )),
            margen_cobertura_wh=data.get(
                CONF_MARGEN_COBERTURA_WH, DEFAULT_MARGEN_COBERTURA_WH
            ),
            ventana_cobertura_punta_h=int(data.get(
                CONF_VENTANA_COBERTURA_PUNTA_H,
                DEFAULT_VENTANA_COBERTURA_PUNTA_H,
            )),
        )


@dataclass
class PlanTramo:
    """Decisión del plan para un tramo de 15 min."""

    fecha: date
    tramo: int  # 0–95 (reloj pared local)
    hora: str  # "HH:MM"
    accion: str
    # Convención Deye: +descarga / −carga
    potencia_bateria_w: float
    potencia_carga_red_w: float
    potencia_venta_red_w: float
    soc_previsto_pct: float  # SOC al final del tramo
    precio_referencia_eur_kwh: float
    ahorro_tramo_eur: float  # coste sin plan − coste con plan
    insuficiente: bool = False  # consumo previsto sin datos (D6)


@dataclass
class Plan:
    """Plan completo del horizonte (hoy + mañana si hay precios)."""

    tramos: list[PlanTramo] = field(default_factory=list)
    estado: str = ESTADO_OK
    motivos: list[str] = field(default_factory=list)
    coste_sin_plan_eur: float = 0.0
    coste_con_plan_eur: float = 0.0
    ahorro_estimado_eur: float = 0.0


def _mediana(precios: list[float]) -> float:
    """Mediana de los precios de un día (contexto de barato/caro)."""
    return median(precios) if precios else 0.0


def soc_objetivo_madrugada_efectivo(
    p: ParametrosPlanner, prediccion: PrediccionDia
) -> float | None:
    """0.17.0: SOC objetivo al fin de la ventana de madrugada.

    ``min(soc_objetivo_madrugada, soc_min + déficit previsto
    08:00-14:00 + margen de cobertura)``: el tope es la preferencia del
    usuario y la necesidad de la mañana (consumo − FV previsto, en
    tramos con déficit) modula hacia abajo — día suave y soleado →
    menos carga; día frío con aerotermia → hasta el tope. 0.17.1 —
    **suelo del 50 %** (nunca por encima del objetivo configurado):
    con un forecast con grandes errores, la modulación hacia abajo
    podía dejar la madrugada corta (incidente 4-dic). ``None`` si la
    garantía está desactivada (objetivo 0 o ventana 0).
    """
    if p.soc_objetivo_madrugada <= 0 or p.fin_ventana_madrugada_h <= 0:
        return None
    inicio = min(p.fin_ventana_madrugada_h * 4, TRAMOS_POR_DIA)
    fin = min(HORA_FIN_MODULACION_MADRUGADA * 4, TRAMOS_POR_DIA)
    capacidad_wh = p.capacidad_bateria_kwh * 1000.0
    necesidad_wh = 0.0
    for i in range(inicio, fin):
        c = prediccion.consumo[i]
        f = prediccion.fv[i] if prediccion.fv else None
        consumo = c.p50 if c is not None else 0.0
        fv = f.p50 if f is not None else 0.0
        if consumo - fv > 0:
            necesidad_wh += (consumo - fv) * DELTA_T_H
    margen = p.margen_cobertura_wh
    if margen is None:
        margen = 0.2 * p.capacidad_bateria_kwh * 1000.0
    objetivo_necesidad = (
        p.soc_min
        + 100.0 * (necesidad_wh + float(margen)) / capacidad_wh
    )
    suelo = min(
        SUELO_OBJETIVO_MADRUGADA_PCT, p.soc_objetivo_madrugada
    )
    return max(
        min(p.soc_objetivo_madrugada, objetivo_necesidad), suelo
    )


def _bloque_punta(
    precios: list[float], primer_tramo: int
) -> tuple[int, int] | None:
    """0.19.0: bloque punta del día (tramos >= 90 % del máximo).

    Busca desde ``HORA_INICIO_BUSQUEDA_PUNTA`` (la madrugada tiene su
    propia garantía) hasta el fin del día; ``primer_tramo`` excluye
    los tramos ya pasados de HOY (0.18.1). Devuelve ``(inicio, fin)``
    — primero y último tramo que superan el umbral — o ``None`` si
    no hay rango o el máximo es 0.
    """
    inicio_busqueda = max(HORA_INICIO_BUSQUEDA_PUNTA * 4, primer_tramo)
    rango = range(inicio_busqueda, len(precios))
    if not rango:
        return None
    max_precio = max(precios[t] for t in rango)
    if max_precio <= 0:
        return None
    umbral = FRACCION_PRECIO_PUNTA * max_precio
    tramos_punta = [t for t in rango if precios[t] >= umbral]
    if not tramos_punta:
        return None
    return tramos_punta[0], tramos_punta[-1]


def soc_objetivo_punta_efectivo(
    p: ParametrosPlanner,
    prediccion: PrediccionDia,
    bloque: tuple[int, int] | None,
) -> float | None:
    """0.19.0: SOC objetivo al arranque del bloque punta.

    ``clamp(soc_min + déficit previsto del bloque + margen, suelo
    50 %, soc_max)``: sin tope configurable — la necesidad de la
    punta manda y el usuario regula por ``margen_cobertura_wh``. El
    suelo replica la lección 0.17.1 (el forecast puede fallar a la
    baja). ``None`` si la cobertura está desactivada o sin bloque.
    """
    if p.ventana_cobertura_punta_h <= 0 or bloque is None:
        return None
    inicio, fin = bloque
    capacidad_wh = p.capacidad_bateria_kwh * 1000.0
    necesidad_wh = 0.0
    for i in range(inicio, fin + 1):
        c = prediccion.consumo[i]
        f = prediccion.fv[i] if prediccion.fv else None
        consumo = c.p50 if c is not None else 0.0
        fv = f.p50 if f is not None else 0.0
        if consumo - fv > 0:
            necesidad_wh += (consumo - fv) * DELTA_T_H
    margen = p.margen_cobertura_wh
    if margen is None:
        margen = 0.2 * p.capacidad_bateria_kwh * 1000.0
    objetivo_necesidad = (
        p.soc_min
        + 100.0 * (necesidad_wh + float(margen)) / capacidad_wh
    )
    suelo = min(SUELO_OBJETIVO_PUNTA_PCT, p.soc_max)
    return max(min(objetivo_necesidad, p.soc_max), suelo)


class PlanificadorGreedy:
    """Planificador greedy determinista (RF-06, capa F3)."""

    def __init__(self, parametros: ParametrosPlanner) -> None:
        """Inicializa con los parámetros editables del reconfigure."""
        self.p = parametros

    # ─── Utilidades de balance ───

    def _delta_soc_pct(self, potencia_w: float) -> float:
        """Cambio de SOC (%) de una potencia constante durante un tramo."""
        capacidad_wh = self.p.capacidad_bateria_kwh * 1000
        return potencia_w * DELTA_T_H / capacidad_wh * 100

    def _potencia_carga_red_max(self, consumo_previsto_w: float) -> float:
        """Restricción dura D10: nunca negativa."""
        return max(
            0.0,
            min(
                self.p.potencia_max_carga,
                self.p.potencia_contratada
                - consumo_previsto_w
                - self.p.margen_potencia,
            ),
        )

    def _room_carga_w(self, soc: float) -> float:
        """Potencia que llena la batería hasta soc_max en un tramo."""
        return (
            (self.p.soc_max - soc)
            * self.p.capacidad_bateria_kwh
            * 1000
            / DELTA_T_H
        )

    def _disponible_descarga_w(self, soc: float) -> float:
        """Potencia que vacía hasta soc_min en un tramo."""
        return (
            (soc - self.p.soc_min)
            * self.p.capacidad_bateria_kwh
            * 1000
            / DELTA_T_H
        )

    # ─── Núcleo ───

    def planificar(
        self,
        fecha: date,
        precios_hoy: list[float],
        precios_manana: list[float] | None,
        prediccion_hoy: PrediccionDia,
        prediccion_manana: PrediccionDia | None,
        soc_actual: float | None,
    ) -> Plan:
        """Calcula el plan del horizonte (hoy + mañana si hay precios).

        ``precios_*`` son los precios efectivos €/kWh por tramo (0–95).
        ``soc_actual`` es el SOC real de telemetría (``None`` → estado
        ``sin_telemetria``, no se inventa un SOC inicial).
        """
        if soc_actual is None:
            _LOGGER.warning("Plan sin SOC real de telemetría")
            return Plan(estado=ESTADO_SIN_TELEMETRIA)
        if not precios_hoy:
            _LOGGER.warning("Plan sin precios de hoy")
            return Plan(estado=ESTADO_SIN_PRECIOS)

        dias = [(fecha, precios_hoy, prediccion_hoy, True)]
        if precios_manana and prediccion_manana is not None:
            dias.append(
                (
                    prediccion_manana.fecha,
                    precios_manana,
                    prediccion_manana,
                    False,
                )
            )

        # Perfil insuficiente (D18): mayoría de tramos de consumo sin datos
        insuficientes_hoy = sum(
            1 for c in prediccion_hoy.consumo if c is None
        )
        solo_autoconsumo = (
            insuficientes_hoy
            >= FRACCION_TRAMOS_INSUFICIENTES * TRAMOS_POR_DIA
        )

        eta = max(self.p.eficiencia_round_trip, 1.0) / 100.0
        plan = Plan()
        if solo_autoconsumo:
            plan.estado = ESTADO_PERFIL_INSUFICIENTE
            plan.motivos.append(
                f"{insuficientes_hoy} tramos sin predicción de consumo: "
                "plan trivial de solo-autoconsumo"
            )

        # Look-ahead de rentabilidad (0.11.0): para cada posición del
        # horizonte, ``sup[i]`` es el máximo de los precios de las
        # posiciones estrictamente posteriores. Cargar a ``precio``
        # solo compensa si ese máximo permite descargar después por
        # encima de ``precio / eta + margen`` (mismo criterio que el
        # ``ciclo_compensa`` de la venta, D9.3).
        precios_horizonte = [
            p for _, precios_dia, _, _ in dias for p in precios_dia
        ]
        n_horizonte = len(precios_horizonte)
        sup_futuro = [float("-inf")] * (n_horizonte + 1)
        for i in range(n_horizonte - 1, -1, -1):
            sup_futuro[i] = max(sup_futuro[i + 1], precios_horizonte[i])

        soc = float(soc_actual)
        precio_compra_ciclo: float | None = None  # mínimo de CARGA_RED
        tramo_global = 0
        # 0.17.0 — para HOY la garantía solo aplica a tramos futuros
        # de una madrugada en curso (plan construido de madrugada);
        # una fecha HOY distinta de la real (tests) no la activa
        ahora = datetime.now().astimezone()
        hoy_real = ahora.date()
        tramo_actual_hoy = ahora.hour * 4 + ahora.minute // 15
        tramos_pasados = 0
        for fecha_dia, precios, prediccion, es_hoy in dias:
            mediana_dia = _mediana(precios)
            objetivo_madrugada = soc_objetivo_madrugada_efectivo(
                self.p, prediccion
            )
            # 0.19.0 — cobertura de la punta de tarde: bloque punta,
            # objetivo modulado y ventana de recarga previa
            bloque_punta = _bloque_punta(
                precios,
                tramo_actual_hoy
                if (es_hoy and fecha_dia == hoy_real)
                else 0,
            )
            objetivo_punta = soc_objetivo_punta_efectivo(
                self.p, prediccion, bloque_punta
            )
            ventana_punta_inicio: int | None = None
            tope_ventana_punta: float | None = None
            tope_economico_punta: float | None = None
            rescate_punta_inicio: int | None = None
            if objetivo_punta is not None and bloque_punta is not None:
                ventana_punta_inicio = max(
                    bloque_punta[0]
                    - self.p.ventana_cobertura_punta_h * 4,
                    0,
                )
                precios_ventana = [
                    precios[t]
                    for t in range(
                        ventana_punta_inicio, bloque_punta[0]
                    )
                ]
                # Rentabilidad: cubrir la punta con batería cargada
                # a p cuesta p/η_rt por kWh servido — solo compensa
                # si p < precio_mín_bloque · η_rt. En un día plano
                # (ratio 1) la cobertura pierde η y no aplica.
                precio_bloque_min = min(
                    precios[bloque_punta[0]:bloque_punta[1] + 1]
                )
                tope_economico_punta = precio_bloque_min * (
                    self.p.eficiencia_round_trip / 100.0
                )
                if precios_ventana and any(
                    p <= tope_economico_punta for p in precios_ventana
                ):
                    tope_ventana_punta = min(
                        min(precios_ventana)
                        + MARGEN_TOPE_VENTANA_EUR,
                        tope_economico_punta,
                    )
                    rescate_punta_inicio = max(
                        bloque_punta[0] - 4, ventana_punta_inicio
                    )
                else:
                    # sin ningún tramo rentable en la ventana no hay
                    # cobertura posible (no es un día de punta)
                    objetivo_punta = None
            if objetivo_punta is not None and bloque_punta is not None:
                plan.motivos.append(
                    f"cobertura punta "
                    f"{bloque_punta[0] // 4:02d}:"
                    f"{(bloque_punta[0] % 4) * 15:02d}: "
                    f"objetivo {round(objetivo_punta)} %"
                )
            for tramo in range(len(precios)):
                tramo_global += 1
                precio = precios[tramo]
                consumo_p = prediccion.consumo[tramo]
                # 0.18.1 — proyección honesta: los tramos PASADOS de hoy
                # no se replayan. El replay ficticio (cargar en el valle
                # barato de la madrugada ya transcurrida, FV del
                # mediodía...) llenaba la proyección hasta el tope y
                # bloqueaba la carga real con la batería al 43 %
                # (domingo 8-dic: plan MANTENER con SOC previsto 99).
                # El pasado se publica plano y el futuro se decide
                # desde el SOC real.
                if (
                    es_hoy
                    and fecha_dia == hoy_real
                    and tramo < tramo_actual_hoy
                ):
                    tramos_pasados += 1
                    plan.tramos.append(
                        PlanTramo(
                            fecha=fecha_dia,
                            tramo=tramo,
                            hora=(
                                f"{tramo // 4:02d}:{(tramo % 4) * 15:02d}"
                            ),
                            accion=ACCION_MANTENER,
                            potencia_bateria_w=0.0,
                            potencia_carga_red_w=0.0,
                            potencia_venta_red_w=0.0,
                            soc_previsto_pct=round(soc, 2),
                            precio_referencia_eur_kwh=precio,
                            ahorro_tramo_eur=0.0,
                            insuficiente=consumo_p is None,
                        )
                    )
                    continue
                fv_p = prediccion.fv[tramo] if prediccion.fv else None
                consumo = consumo_p.p50 if consumo_p else 0.0
                fv = fv_p.p50 if fv_p else 0.0
                deficit = consumo - fv

                carga_auto = 0.0
                descarga_auto = 0.0
                carga_red = 0.0
                descarga_red = 0.0
                accion = ACCION_MANTENER

                # (1) Autoconsumo siempre (D9)
                if deficit > 0:
                    descarga_auto = min(
                        deficit,
                        self.p.potencia_max_descarga,
                        self._disponible_descarga_w(soc),
                    )
                    accion = (
                        ACCION_AUTOCONSUMO if descarga_auto > 0 else accion
                    )
                elif deficit < 0:
                    excedente = -deficit
                    carga_auto = min(
                        excedente,
                        self.p.potencia_max_carga,
                        self._room_carga_w(soc),
                    )
                    accion = (
                        ACCION_AUTOCONSUMO if carga_auto > 0 else accion
                    )

                # (1.5) 0.17.0 — carga garantizada al amanecer: regla
                # preferente (por delante del filtro de mediana), solo
                # en la ventana de madrugada y con la tapa dura de
                # precio. Cronológica desde el inicio de la ventana:
                # arranque temprano y margen máximo de completitud.
                # Mantiene el piso hasta el fin de la ventana (el
                # AUTOCONSUMO nocturno roe el SOC) con histéresis del
                # 2 %: sin ella re-cargaría en cada paso de descarga.
                # Durante el tramo de carga la casa sale de red: la
                # batería no puede cargar y descargar a la vez (la
                # descarga simultánea del (1) es ficción del balance).
                if (
                    objetivo_madrugada is not None
                    and self.p.permitir_carga_red
                    and carga_red == 0
                    and tramo < self.p.fin_ventana_madrugada_h * 4
                    and (
                        not es_hoy
                        or (
                            fecha_dia == hoy_real
                            and tramo >= tramo_actual_hoy
                        )
                    )
                    and precio <= self.p.precio_max_compra
                    and soc
                    < objetivo_madrugada - HISTERESIS_MADRUGADA_PCT
                ):
                    descarga_auto = 0.0
                    carga_red = max(
                        0.0,
                        min(
                            self._potencia_carga_red_max(consumo),
                            self._room_carga_w(soc),
                        ),
                    )
                    accion = (
                        ACCION_CARGA_RED if carga_red > 0
                        else ACCION_MANTENER
                    )

                # (1.6) 0.19.0 — cobertura garantizada de la punta de
                # tarde: recarga en los tramos baratos de la ventana
                # previa al bloque punta (precio <= mínimo de la
                # ventana + margen), con rescate de última hora. En
                # ambos casos bajo el tope de rentabilidad (cargar
                # solo si cuesta menos que servir la punta por
                # batería: precio < precio_mín_bloque · η_rt) y la
                # tapa dura. El 9-dic la punta (0,44-0,48) encontró
                # la batería al 66 %: el llano previo no cargaba por
                # el filtro de mediana y el arbitraje oportunista no
                # reserva para la punta.
                if (
                    objetivo_punta is not None
                    and self.p.permitir_carga_red
                    and carga_red == 0
                    and ventana_punta_inicio is not None
                    and ventana_punta_inicio <= tramo < bloque_punta[0]
                    and (
                        not es_hoy
                        or (
                            fecha_dia == hoy_real
                            and tramo >= tramo_actual_hoy
                        )
                    )
                    and precio <= self.p.precio_max_compra
                    and precio <= tope_economico_punta
                    and soc
                    < objetivo_punta - HISTERESIS_MADRUGADA_PCT
                    and (
                        precio <= tope_ventana_punta
                        or tramo >= rescate_punta_inicio
                    )
                ):
                    descarga_auto = 0.0
                    carga_red = max(
                        0.0,
                        min(
                            self._potencia_carga_red_max(consumo),
                            self._room_carga_w(soc),
                        ),
                    )
                    accion = (
                        ACCION_CARGA_RED if carga_red > 0
                        else ACCION_MANTENER
                    )

                # (2/3) Arbitraje (no en plan trivial de autoconsumo)
                if not solo_autoconsumo:
                    if (
                        precio <= 0
                        and self.p.permitir_carga_red
                        and carga_red == 0
                    ):
                        # Precio ≤ 0: cargar siempre, sin umbral (D9.4)
                        carga_red = min(
                            self._potencia_carga_red_max(consumo),
                            self._room_carga_w(soc) - carga_auto
                            if carga_auto > 0
                            else self._room_carga_w(soc),
                        )
                        carga_red = max(0.0, carga_red)
                        accion = (
                            ACCION_CARGA_RED if carga_red > 0 else accion
                        )
                    elif (
                        self.p.permitir_carga_red
                        and precio > 0
                        and precio <= self.p.precio_max_compra
                        and precio < mediana_dia
                        # Rentabilidad del ciclo contra el horizonte
                        and (
                            sup_futuro[tramo_global]
                            >= precio / eta + self.p.margen_arbitraje
                        )
                        and carga_red == 0
                    ):
                        # Barato en contexto del día y ciclo rentable
                        carga_red = max(
                            0.0,
                            min(
                                self._potencia_carga_red_max(consumo),
                                self._room_carga_w(soc),
                            ),
                        )
                        accion = (
                            ACCION_CARGA_RED if carga_red > 0 else accion
                        )

                    # Venta: excedente FV directo (sin pérdida de ciclo)
                    # o batería comprada si el ciclo compensa (D9.3).
                    # 0.11.1: (a) nunca en el mismo tramo que CARGA_RED
                    # — nada de importar para verter en red — y (b) la
                    # batería solo se vende en tramos de pico del
                    # horizonte (precio >= máximo futuro): si luego hay
                    # algo igual o más caro, la energía vale más
                    # guardada para el autoconsumo.
                    excedente_sin_cargar = max(
                        0.0, -deficit - carga_auto
                    )
                    venta_disponible = self._disponible_descarga_w(
                        soc
                    ) - descarga_auto
                    puede_vender = (
                        self.p.permitir_venta_red
                        and precio >= self.p.precio_min_venta
                        and carga_red == 0
                    )
                    ciclo_compensa = (
                        precio_compra_ciclo is not None
                        and precio
                        >= precio_compra_ciclo / eta
                        + self.p.margen_arbitraje
                    )
                    venta_potencia = 0.0
                    if puede_vender and excedente_sin_cargar > 0:
                        venta_potencia += excedente_sin_cargar
                    if (
                        puede_vender
                        and ciclo_compensa
                        and venta_disponible > 0
                        and excedente_sin_cargar == 0
                        and precio >= sup_futuro[tramo_global]
                    ):
                        venta_potencia += min(
                            venta_disponible,
                            self.p.potencia_max_descarga,
                        )
                    if venta_potencia > 0:
                        descarga_red = min(
                            venta_potencia,
                            self.p.potencia_max_descarga,
                        )
                        accion = ACCION_VENTA_RED

                if carga_red > 0 and precio_compra_ciclo is None:
                    precio_compra_ciclo = precio
                elif carga_red > 0:
                    precio_compra_ciclo = min(
                        precio_compra_ciclo, precio
                    )

                carga_total = carga_auto + carga_red
                descarga_total = descarga_auto + descarga_red
                soc = min(
                    self.p.soc_max,
                    max(
                        self.p.soc_min,
                        soc
                        + self._delta_soc_pct(
                            carga_total - descarga_total
                        ),
                    ),
                )

                # Coste del tramo: flujo de red = consumo − FV + carga −
                # descarga (positivo = compra; venta al mismo precio)
                kwh = DELTA_T_H / 1000
                flujo_red = consumo - fv + carga_total - descarga_total
                coste_sin = (consumo - fv) * kwh * precio
                coste_con = flujo_red * kwh * precio

                plan.tramos.append(
                    PlanTramo(
                        fecha=fecha_dia,
                        tramo=tramo,
                        hora=f"{tramo // 4:02d}:{(tramo % 4) * 15:02d}",
                        accion=accion or ACCION_MANTENER,
                        potencia_bateria_w=descarga_total - carga_total,
                        potencia_carga_red_w=carga_red,
                        potencia_venta_red_w=descarga_red,
                        soc_previsto_pct=round(soc, 2),
                        precio_referencia_eur_kwh=precio,
                        ahorro_tramo_eur=round(coste_sin - coste_con, 6),
                        insuficiente=consumo_p is None,
                    )
                )
                plan.coste_sin_plan_eur += coste_sin
                plan.coste_con_plan_eur += coste_con

            if not es_hoy:
                plan.motivos.append("horizonte incluye mañana")

        if tramos_pasados > 0:
            plan.motivos.append(
                f"{tramos_pasados} tramos pasados: proyección "
                "desde el SOC real (0.18.1)"
            )

        plan.coste_sin_plan_eur = round(plan.coste_sin_plan_eur, 4)
        plan.coste_con_plan_eur = round(plan.coste_con_plan_eur, 4)
        plan.ahorro_estimado_eur = round(
            plan.coste_sin_plan_eur - plan.coste_con_plan_eur, 4
        )
        if not self.p.permitir_venta_red:
            plan.motivos.append("venta a red deshabilitada")
        return plan

    def tramo_actual(self, plan: Plan, fecha: date, indice: int) -> (
        PlanTramo | None
    ):
        """Tramo del plan correspondiente a una fecha e índice."""
        for tramo in plan.tramos:
            if tramo.fecha == fecha and tramo.tramo == indice:
                return tramo
        return None
