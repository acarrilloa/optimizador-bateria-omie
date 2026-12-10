"""Tests del PlanificadorGreedy (F3, U3) — escenarios de SPEC §10.3.

Función pura: sin mocks de HA, solo datos. Seed fijo no necesario
(no hay aleatoriedad).
"""

from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from custom_components.optimizador_bateria_omie.planificador import (
    ACCION_AUTOCONSUMO,
    ACCION_CARGA_RED,
    ACCION_MANTENER,
    ACCION_VENTA_RED,
    ESTADO_OK,
    ESTADO_PERFIL_INSUFICIENTE,
    ESTADO_SIN_PRECIOS,
    ESTADO_SIN_TELEMETRIA,
    ParametrosPlanner,
    PlanificadorGreedy,
)
from custom_components.optimizador_bateria_omie.predictor_consumo import (
    PercentilesTramo,
    PrediccionDia,
)

HOY = date(2026, 10, 21)  # miércoles (laborable)
MANANA = HOY + timedelta(days=1)


def _percentiles(p50: float) -> PercentilesTramo:
    return PercentilesTramo(p10=p50 * 0.5, p50=p50, p90=p50 * 1.5)


def _prediccion(
    consumo_w: float = 300.0,
    fv_w: float = 0.0,
    fecha: date = HOY,
    tramos_nulos: int = 0,
) -> PrediccionDia:
    """Predicción con valores constantes y opcionalmente tramos nulos."""
    consumo = [_percentiles(consumo_w)] * 96
    for i in range(tramos_nulos):
        consumo[i] = None
    return PrediccionDia(
        fecha=fecha,
        consumo=consumo,
        fv=[_percentiles(fv_w)] * 96,
        fuente_fv="perfil",
    )


def _precios_constantes(precio: float) -> list[float]:
    return [precio] * 96


def _precios_valle_punta(
    valle: float = 0.08, punta: float = 0.25
) -> list[float]:
    """Noche (0-8h) valle, día punta, tarde-entrada valle parcial."""
    precios = []
    for tramo in range(96):
        hora = tramo // 4
        precios.append(valle if hora < 8 else punta)
    return precios


def _planificador(**overrides) -> PlanificadorGreedy:
    return PlanificadorGreedy(ParametrosPlanner(**overrides))


class TestEstados:
    def test_sin_precios(self):
        plan = _planificador().planificar(
            HOY, [], None, _prediccion(), None, 50.0
        )
        assert plan.estado == ESTADO_SIN_PRECIOS
        assert plan.tramos == []

    def test_sin_telemetria_soc_none(self):
        """Sin SOC real no se inventa un estado inicial."""
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.1), None, _prediccion(), None, None
        )
        assert plan.estado == ESTADO_SIN_TELEMETRIA
        assert plan.tramos == []

    def test_perfil_insuficiente_solo_autoconsumo(self):
        """Más de la mitad de tramos sin predicción → plan trivial."""
        prediccion = _prediccion(tramos_nulos=60)
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, prediccion, None, 50.0
        )
        assert plan.estado == ESTADO_PERFIL_INSUFICIENTE
        assert not any(
            t.accion == ACCION_CARGA_RED for t in plan.tramos
        )
        assert not any(t.accion == ACCION_VENTA_RED for t in plan.tramos)

    def test_tramo_insuficiente_marcado(self):
        """Un tramo aislado sin datos se marca y el plan sigue."""
        prediccion = _prediccion(tramos_nulos=1)
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, prediccion, None, 50.0
        )
        assert plan.estado == ESTADO_OK
        assert plan.tramos[0].insuficiente is True
        assert plan.tramos[1].insuficiente is False


class TestVallePunta:
    def test_carga_nocturna_hasta_soc_max(self):
        """Día valle/punta clásico: carga en valle hasta soc_max."""
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, _prediccion(), None, 20.0
        )

        nocturnos = [t for t in plan.tramos if t.hora < "08:00"]
        assert nocturnos[0].accion == ACCION_CARGA_RED
        # Llega a soc_max durante la noche y no sigue cargando
        assert max(t.soc_previsto_pct for t in nocturnos) <= 95.0
        assert any(t.soc_previsto_pct >= 95.0 for t in nocturnos)
        # Los tramos de punta no cargan desde red
        diurnos = [t for t in plan.tramos if t.hora >= "08:00"]
        assert not any(t.accion == ACCION_CARGA_RED for t in diurnos)

    def test_tope_seguridad_precio_max_compra(self):
        """El cap es guardarraíl: valle a 0.6 > tope 0.5 → no carga,
        aunque el ciclo (0.6/η + margen < punta) compensaría."""
        precios = _precios_valle_punta(valle=0.6, punta=0.5)
        plan = _planificador().planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        assert not any(t.accion == ACCION_CARGA_RED for t in plan.tramos)

    def test_carga_en_valle_caro_si_ciclo_compensa(self):
        """Caso de invierno caro (0.11.0): valle a 0.30 y punta a 0.50
        compensa el round-trip → carga nocturna aunque antes el
        umbral fijo (0.09) la bloqueaba."""
        precios = _precios_valle_punta(valle=0.30, punta=0.50)
        plan = _planificador().planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        nocturnos = [t for t in plan.tramos if t.hora < "08:00"]
        assert nocturnos[0].accion == ACCION_CARGA_RED

    def test_no_carga_sin_futuro_rentable(self):
        """Precios descendentes: cada tramo es barato en contexto, pero
        ningún tramo futuro permite recuperar precio/η + margen."""
        precios = [round(0.20 - 0.002 * i, 4) for i in range(96)]
        plan = _planificador(precio_max_compra=0.5).planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        assert not any(t.accion == ACCION_CARGA_RED for t in plan.tramos)

    def test_arbitraje_solo_bajo_la_mediana(self):
        """Rampa: con precios crecientes solo la mitad baja carga."""
        precios = [round(0.05 + 0.002 * i, 4) for i in range(96)]
        # Umbral amplio para que decida la mediana, no el umbral fijo
        plan = _planificador(precio_max_compra=0.5).planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )

        cargas = [t for t in plan.tramos if t.accion == ACCION_CARGA_RED]
        mediana = sorted(precios)[48]
        assert cargas
        assert all(t.precio_referencia_eur_kwh < mediana for t in cargas)
        # La carga llega antes (greedy): primeros tramos
        assert cargas[0].tramo < 48


class TestPrecioNegativo:
    def test_carga_siempre_con_precio_negativo(self):
        """Precio ≤ 0 → CARGA_RED incluso por encima del umbral."""
        precios = _precios_constantes(-0.05)
        plan = _planificador(precio_max_compra=-1.0).planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        assert any(t.accion == ACCION_CARGA_RED for t in plan.tramos)
        # Carga hasta soc_max
        assert any(t.soc_previsto_pct >= 95.0 for t in plan.tramos)


class TestSocInicial:
    def test_soc_cero_carga_y_no_descarga_bajo_min(self):
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, _prediccion(), None, 0.0
        )
        assert plan.tramos[0].soc_previsto_pct >= 0.0

    def test_soc_maximo_no_carga(self):
        """Con la batería llena no hay carga desde red ni autoconsumo."""
        prediccion = _prediccion(consumo_w=300.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, prediccion, None, 95.0
        )
        nocturno = plan.tramos[0]
        assert nocturno.accion != ACCION_CARGA_RED
        assert nocturno.potencia_carga_red_w == 0.0

    def test_soc_medio_autoconsumo_sin_arbitraje(self):
        """Precio constante sin ciclo posible → solo autoconsumo."""
        plan = _planificador().planificar(
            HOY,
            _precios_constantes(0.2),
            None,
            _prediccion(consumo_w=1000.0),
            None,
            50.0,
        )
        assert plan.tramos[0].accion == ACCION_AUTOCONSUMO
        # Sin carga desde red (0.2 > umbral) ni venta (sin ciclo)
        assert not any(t.accion == ACCION_CARGA_RED for t in plan.tramos)
        assert not any(t.accion == ACCION_VENTA_RED for t in plan.tramos)


class TestAutoconsumo:
    def test_deficit_descarga_bateria(self):
        """Consumo 1000 W sin FV → descarga hasta cubrir el déficit."""
        prediccion = _prediccion(consumo_w=1000.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.2), None, prediccion, None, 80.0
        )
        tramo = plan.tramos[0]
        assert tramo.accion == ACCION_AUTOCONSUMO
        assert tramo.potencia_bateria_w == pytest.approx(1000.0)

    def test_excedente_carga_bateria(self):
        """FV 2000 W > consumo 500 W → carga el excedente."""
        prediccion = _prediccion(consumo_w=500.0, fv_w=2000.0)
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.2), None, prediccion, None, 20.0
        )
        tramo = plan.tramos[0]
        assert tramo.accion == ACCION_AUTOCONSUMO
        assert tramo.potencia_bateria_w == pytest.approx(-1500.0)

    def test_respeto_soc_minimo(self):
        """La descarga de autoconsumo nunca baja de soc_min."""
        prediccion = _prediccion(consumo_w=5000.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.2), None, prediccion, None, 16.0
        )
        assert all(t.soc_previsto_pct >= 15.0 for t in plan.tramos)


class TestRestriccionPotencia:
    def test_restriccion_5750_con_consumo_alto(self):
        """Consumo previsto 5,5 kW → potencia de carga desde red 0 W."""
        prediccion = _prediccion(consumo_w=5500.0, fv_w=0.0)
        precios = _precios_valle_punta()
        plan = _planificador().planificar(
            HOY, precios, None, prediccion, None, 20.0
        )
        nocturno = [
            t for t in plan.tramos if t.accion == ACCION_CARGA_RED
        ]
        assert nocturno == []  # no hay margen bajo 5750 W
        # y la potencia de carga desde red queda a 0 (nunca negativa)
        assert all(t.potencia_carga_red_w == 0.0 for t in plan.tramos)

    def test_carga_limitada_por_restriccion(self):
        """Consumo 3 kW → carga desde red ≤ 5750−3000−300 = 2450 W."""
        prediccion = _prediccion(consumo_w=3000.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, prediccion, None, 20.0
        )
        cargas = [
            t.potencia_carga_red_w
            for t in plan.tramos
            if t.accion == ACCION_CARGA_RED
        ]
        assert cargas
        assert max(cargas) <= 2450.0 + 1e-9


class TestVenta:
    def test_venta_deshabilitada(self):
        prediccion = _prediccion(consumo_w=0.0, fv_w=3000.0)
        plan = _planificador(permitir_venta_red=False).planificar(
            HOY, _precios_constantes(0.25), None, prediccion, None, 95.0
        )
        assert not any(t.accion == ACCION_VENTA_RED for t in plan.tramos)
        assert "venta a red deshabilitada" in plan.motivos

    def test_venta_excedente_por_encima_del_minimo(self):
        """Batería llena + excedente + precio ≥ mínimo → venta."""
        prediccion = _prediccion(consumo_w=0.0, fv_w=3000.0)
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.25), None, prediccion, None, 95.0
        )
        tramo = plan.tramos[0]
        assert tramo.accion == ACCION_VENTA_RED
        assert tramo.potencia_venta_red_w == pytest.approx(3000.0)

    def test_ciclo_sin_compensar_no_vende_bateria(self):
        """Spread < margen + pérdida η → no descarga batería a red.

        Compra a 0.08, η 0.88 → venta mínima = 0.08/0.88 + 0.015
        ≈ 0.1058. Con precio de venta 0.10 < 0.1058 no compensa.
        """
        precios = _precios_valle_punta(valle=0.08, punta=0.10)
        prediccion = _prediccion(consumo_w=300.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, precios, None, prediccion, None, 20.0
        )
        assert not any(t.accion == ACCION_VENTA_RED for t in plan.tramos)

    def test_ciclo_compensado_vende(self):
        """Spread amplio (compra 0.08, venta 0.25) → venta viable."""
        precios = _precios_valle_punta(valle=0.08, punta=0.25)
        prediccion = _prediccion(consumo_w=300.0, fv_w=0.0)
        plan = _planificador(precio_min_venta=0.15).planificar(
            HOY, precios, None, prediccion, None, 20.0
        )
        assert any(t.accion == ACCION_VENTA_RED for t in plan.tramos)

    def test_venta_solo_en_pico_del_horizonte(self):
        """0.11.1: comprado barato de noche (0.10), la venta no puede
        ocurrir en valle aunque supere compra/η+margen: espera al pico
        del día (0.40), donde la energía ya no vale más guardada."""
        precios = _precios_valle_punta(valle=0.10, punta=0.40)
        prediccion = _prediccion(consumo_w=300.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, precios, None, prediccion, None, 20.0
        )
        ventas = [t for t in plan.tramos if t.accion == ACCION_VENTA_RED]
        # Vende sí o sí en el arranque de la punta (08:00)
        assert ventas
        assert all(t.hora >= "08:00" for t in ventas)

    def test_no_importa_y_verte_en_el_mismo_tramo(self):
        """0.11.1: CARGA_RED y VENTA_RED son excluyentes — nada de
        comprar de red para verter a red en el mismo tramo."""
        precios = [round(0.10 + 0.003 * i, 4) for i in range(96)]
        prediccion = _prediccion(consumo_w=300.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY, precios, None, prediccion, None, 50.0
        )
        for t in plan.tramos:
            assert not (
                t.potencia_carga_red_w > 0 and t.potencia_venta_red_w > 0
            )


class TestSignoDeye:
    def test_convencion_mas_descarga_menos_carga(self):
        prediccion_carga = _prediccion(consumo_w=500.0, fv_w=2000.0)
        plan = _planificador().planificar(
            HOY, _precios_constantes(0.2), None, prediccion_carga, None, 20.0
        )
        assert plan.tramos[0].potencia_bateria_w < 0  # carga → negativo

        prediccion_descarga = _prediccion(consumo_w=1000.0, fv_w=0.0)
        plan = _planificador().planificar(
            HOY,
            _precios_constantes(0.2),
            None,
            prediccion_descarga,
            None,
            80.0,
        )
        assert plan.tramos[0].potencia_bateria_w > 0  # descarga → positivo


class TestManana:
    def test_sin_precios_manana_plan_solo_hoy(self):
        plan = _planificador().planificar(
            HOY,
            _precios_valle_punta(),
            None,
            _prediccion(),
            _prediccion(fecha=MANANA),
            20.0,
        )
        assert plan.estado == ESTADO_OK
        assert len(plan.tramos) == 96

    def test_con_precios_manana_192_tramos(self):
        plan = _planificador().planificar(
            HOY,
            _precios_valle_punta(),
            _precios_valle_punta(),
            _prediccion(),
            _prediccion(fecha=MANANA),
            20.0,
        )
        assert len(plan.tramos) == 192
        fechas = {t.fecha for t in plan.tramos}
        assert fechas == {HOY, MANANA}
        # El SOC continúa entre días (sin reset)
        assert plan.tramos[96].soc_previsto_pct >= (
            plan.tramos[95].soc_previsto_pct - 10.0
        )


class TestAhorro:
    def test_ahorro_estimado_coherente(self):
        """ahorro = coste_sin − coste_con, y cargar barato ahorra."""
        plan = _planificador().planificar(
            HOY, _precios_valle_punta(), None, _prediccion(), None, 20.0
        )
        assert plan.ahorro_estimado_eur == pytest.approx(
            plan.coste_sin_plan_eur - plan.coste_con_plan_eur, abs=1e-4
        )
        # Con consumo constante y carga en valle, el plan ahorra
        assert plan.ahorro_estimado_eur > 0

    def test_parametros_desde_entry(self):
        """M3: los parámetros se leen con entry.data.get(clave, default)."""
        entry = MagicMock()
        entry.data = {
            "permitir_carga_red": False,
            "precio_max_compra": 0.05,
        }
        params = ParametrosPlanner.desde_entry(entry)
        assert params.permitir_carga_red is False
        assert params.precio_max_compra == 0.05
        # Defaults para las claves ausentes
        assert params.soc_min == 15.0
        assert params.capacidad_bateria_kwh == 15.36


class TestCargaGarantizada0170:
    """0.17.0 — carga garantizada al amanecer, modulada por el
    pronóstico de la mañana (déficit 08:00-14:00 + margen de
    cobertura). Incidente del 3-dic: carga 03:30-05:15 (solo el valle
    profundo bajo la mediana) y batería al 64 % al alba."""

    @staticmethod
    def _tramos_de(plan, fecha, accion=ACCION_CARGA_RED):
        return [
            t for t in plan.tramos
            if t.fecha == fecha and t.accion == accion
        ]

    def test_manana_carga_desde_medianoche_sobre_mediana(self):
        """Precios constantes (precio == mediana: el arbitraje NO
        carga) y mañana con déficit matinal: la garantía sí carga
        desde las 00:00 hasta el objetivo modulado."""
        plan = _planificador(
            soc_min=20.0, margen_cobertura_wh=1250.0
        ).planificar(
            HOY, _precios_constantes(0.25), _precios_constantes(0.25),
            _prediccion(), _prediccion(fecha=MANANA), 20.0,
        )
        cargas = self._tramos_de(plan, MANANA)
        # 0.17.1: la necesidad modulada (~39,9 %) cae bajo el suelo
        # del 50 % → objetivo efectivo 50: carga desde medianoche y
        # mantiene el piso (histéresis 2 %) hasta el fin de la ventana
        assert cargas, "la garantía carga aunque precio == mediana"
        assert cargas[0].tramo == 0  # desde medianoche: temprano
        assert all(t.tramo < 32 for t in cargas)  # dentro de la ventana
        fin_ventana = next(
            t for t in plan.tramos
            if t.fecha == MANANA and t.tramo == 31  # 07:45
        )
        assert fin_ventana.soc_previsto_pct >= 48  # ≥ objetivo − 2
        # HOY (fecha fija ≠ hoy real): la garantía no aplica
        assert not self._tramos_de(plan, HOY)

    def test_manana_fria_sube_al_tope(self):
        """Consumo matinal alto (aerotermia 08:00-14:00): el objetivo
        modulado supera el tope → carga hasta el 95 % dentro de la
        ventana."""
        consumo = [_percentiles(300.0)] * 96
        for i in range(32, 56):  # 08:00-14:00
            consumo[i] = _percentiles(2000.0)
        prediccion_manana = PrediccionDia(
            fecha=MANANA,
            consumo=consumo,
            fv=[_percentiles(0.0)] * 96,
            fuente_fv="perfil",
        )
        plan = _planificador(
            soc_min=20.0, margen_cobertura_wh=1250.0
        ).planificar(
            HOY, _precios_constantes(0.25), _precios_constantes(0.25),
            _prediccion(), prediccion_manana, 20.0,
        )
        cargas = self._tramos_de(plan, MANANA)
        assert cargas[0].tramo == 0
        assert cargas[-1].tramo < 32  # dentro de la ventana (08:00)
        assert max(
            t.soc_previsto_pct
            for t in plan.tramos if t.fecha == MANANA
        ) >= 94.0  # llegó al tope

    def test_desactivada_como_antes(self):
        """soc_objetivo_madrugada = 0: sin garantía, el filtro de
        mediana manda (precio == mediana → sin carga)."""
        plan = _planificador(soc_objetivo_madrugada=0).planificar(
            HOY, _precios_constantes(0.25), _precios_constantes(0.25),
            _prediccion(), _prediccion(fecha=MANANA), 20.0,
        )
        assert not self._tramos_de(plan, MANANA)

    def test_tapa_de_precio_suspende_garantia(self):
        """precio > precio_max_compra: la garantía nunca compra cara."""
        plan = _planificador(
            margen_cobertura_wh=1250.0, precio_max_compra=0.2
        ).planificar(
            HOY, _precios_constantes(0.25), _precios_constantes(0.25),
            _prediccion(), _prediccion(fecha=MANANA), 20.0,
        )
        assert not self._tramos_de(plan, MANANA)

    def test_hoy_durante_madrugada_garantia_en_curso(self):
        """Plan construido a las 03:00 de HOY (replan nocturno): la
        garantía aplica a los tramos futuros de la madrugada en curso,
        no a los pasados."""

        class _Reloj0300:
            @staticmethod
            def now(tz=None):
                return datetime(2026, 10, 21, 3, 0).astimezone()

        with patch(
            "custom_components.optimizador_bateria_omie.planificador"
            ".datetime",
            _Reloj0300,
        ):
            plan = _planificador(
                soc_min=20.0, margen_cobertura_wh=1250.0
            ).planificar(
                HOY, _precios_constantes(0.25), None, _prediccion(),
                None, 20.0,
            )
        cargas = self._tramos_de(plan, HOY)
        assert cargas, "la madrugada en curso debe seguir cargando"
        assert cargas[0].tramo == 12  # 03:00: tramo en curso
        assert cargas[-1].tramo < 32


class TestProyeccionHonestas0181:
    """0.18.1 — los tramos PASADOS de hoy no se replayan.

    Reproducción del bug de producción del 8-dic: plan construido a
    mediodía con valle barato ya transcurrido; el replay ficticio
    llenaba la proyección al tope (SOC previsto 99 % con la batería
    real al 43 %) y el room nulo impedía cargar de verdad.
    """

    def test_pasados_planos_y_futuro_carga(self):
        class _Reloj1255:
            @staticmethod
            def now(tz=None):
                return datetime(2026, 10, 21, 12, 55).astimezone()

        # Pasado caro (00:00-13:00, ya transcurrido) + valle futuro
        # 13:00-16:00 + punta el resto: el futuro barato debe cargar
        precios = [0.30] * 52 + [0.08] * 12 + [0.30] * 32
        with patch(
            "custom_components.optimizador_bateria_omie.planificador"
            ".datetime",
            _Reloj1255,
        ):
            plan = _planificador().planificar(
                HOY, precios, None, _prediccion(), None, 20.0,
            )
        # 12:55 → tramo 51 en curso: los tramos 0..50 son pasados
        pasados = [t for t in plan.tramos if t.tramo < 51]
        assert len(pasados) == 51
        assert all(t.accion == ACCION_MANTENER for t in pasados)
        assert all(t.potencia_carga_red_w == 0 for t in pasados)
        assert all(t.potencia_venta_red_w == 0 for t in pasados)
        # Proyección plana al SOC real, sin la carga ficticia del valle
        assert all(
            abs(t.soc_previsto_pct - 20.0) < 0.01 for t in pasados
        )
        # El motivo deja rastro de la proyección honesta
        assert any("51 tramos pasados" in m for m in plan.motivos)
        # El futuro barato SÍ carga desde el SOC real
        futuros = [t for t in plan.tramos if t.tramo >= 52]
        assert any(t.accion == ACCION_CARGA_RED for t in futuros)
        carga = next(
            t for t in futuros if t.accion == ACCION_CARGA_RED
        )
        assert carga.tramo >= 52
        # La carga futura parte del SOC real (20 %), no del tope
        # ficticio del replay: primer tramo de carga ≈ 20 + 1 tramo
        assert carga.soc_previsto_pct < 35.0

    def test_fecha_pasada_no_toca_pasados(self):
        """Fecha del plan ≠ hoy real (tests deterministas con fechas
        fijas pasadas): sin congelado, el día completo se replanea
        como antes de 0.18.1."""
        plan = _planificador().planificar(
            MANANA, _precios_valle_punta(), None, _prediccion(
                fecha=MANANA
            ), None, 20.0,
        )
        assert not any("tramos pasados" in m for m in plan.motivos)
        nocturno0 = plan.tramos[0]
        assert nocturno0.accion == ACCION_CARGA_RED


class TestCoberturaPunta0190:
    """0.19.0 — cobertura garantizada de la punta de tarde.

    Reproducción del 9-dic: la punta 18:00-21:00 (0,48) encontró la
    batería al 66 % porque el llano previo (0,24) no superaba el
    filtro de mediana. Con la garantía, el llano recarga hasta el
    objetivo; en día plano (cargar = comprar la punta) no aplica
    porque pierde η_rt.
    """

    @staticmethod
    def _precios_punta_tarde(
        llano: float = 0.24, punta: float = 0.48
    ) -> list[float]:
        """Llano casi todo el día + punta 18:00-21:00: el arbitraje
        no dispara (llano == mediana), solo la garantía."""
        return [
            punta if 18 <= t // 4 < 21 else llano for t in range(96)
        ]

    def test_carga_en_ventana_hasta_objetivo(self):
        precios = self._precios_punta_tarde()
        plan = _planificador(
            soc_objetivo_madrugada=0
        ).planificar(
            HOY, precios, precios, _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        cargas = [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
        # La ventana [12:00, 18:00) recarga; fuera de ella nada
        assert cargas, "la cobertura debe recargar en la ventana"
        assert all(48 <= t.tramo < 72 for t in cargas)
        # SOC al arranque de la punta >= objetivo − histéresis
        # (objetivo efectivo: suelo del 50 %)
        arranque = next(
            t for t in plan.tramos
            if t.fecha == MANANA and t.tramo == 71
        )
        assert arranque.soc_previsto_pct >= 48.0
        # El motivo documenta el objetivo
        assert any("cobertura punta 18:00" in m for m in plan.motivos)

    def test_desactivada_con_ventana_0(self):
        """ventana_cobertura_punta_h = 0: sin garantía el llano
        (precio == mediana) no carga — comportamiento 0.17.x."""
        precios = self._precios_punta_tarde()
        plan = _planificador(
            soc_objetivo_madrugada=0, ventana_cobertura_punta_h=0
        ).planificar(
            HOY, precios, precios, _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert not [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
        assert not any("cobertura punta" in m for m in plan.motivos)

    def test_dia_plano_no_compensa(self):
        """Precios constantes: cubrir la punta con batería cuesta
        p/η_rt > p — la cobertura no aplica (y el arbitraje tampoco,
        precio == mediana)."""
        plan = _planificador(
            soc_objetivo_madrugada=0
        ).planificar(
            HOY, _precios_constantes(0.25),
            _precios_constantes(0.25), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert not [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
        assert not any("cobertura punta" in m for m in plan.motivos)

    def test_tapa_dura_de_precio_bloquea(self):
        precios = self._precios_punta_tarde()
        plan = _planificador(
            soc_objetivo_madrugada=0, precio_max_compra=0.2
        ).planificar(
            HOY, precios, precios, _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert not [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]

    def test_rescate_de_ultima_hora(self):
        """Ventana mayormente cara (0,40 > tope barato) con solo un
        valle corto: el rescate de la última hora carga a 0,40 (por
        debajo del tope económico 0,48·η) si el objetivo no llegó."""
        precios = [0.24] * 96
        for t in range(56, 96):  # 14:00 en adelante más caro
            precios[t] = 0.40
        for t in range(72, 84):  # punta 18:00-21:00
            precios[t] = 0.48
        plan = _planificador(
            soc_objetivo_madrugada=0
        ).planificar(
            HOY, precios, precios, _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        rescates = [
            t for t in plan.tramos
            if t.fecha == MANANA
            and t.accion == ACCION_CARGA_RED
            and t.tramo >= 68  # última hora antes de la punta
        ]
        assert rescates, "el rescate debe cargar en la última hora"
        assert all(
            abs(t.precio_referencia_eur_kwh - 0.40) < 1e-9
            for t in rescates
        )

    def test_objetivo_al_tope_con_aerotermia(self):
        """Consumo de punta alto (3 kW × 3 h): el objetivo modulado
        sube casi al tope — la ventana carga hasta ~91 %."""
        consumo = [_percentiles(300.0)] * 96
        for i in range(72, 84):  # 18:00-21:00 aerotermia
            consumo[i] = _percentiles(3000.0)
        prediccion = PrediccionDia(
            fecha=MANANA, consumo=consumo,
            fv=[_percentiles(0.0)] * 96, fuente_fv="perfil",
        )
        precios = self._precios_punta_tarde()
        plan = _planificador(
            soc_objetivo_madrugada=0
        ).planificar(
            HOY, precios, precios, _prediccion(), prediccion, 20.0,
        )
        ventana = [
            t for t in plan.tramos
            if t.fecha == MANANA and 48 <= t.tramo < 72
        ]
        assert max(t.soc_previsto_pct for t in ventana) >= 90.0

    def test_hoy_solo_tramos_futuros(self):
        """Plan a las 12:55 de HOY real: la cobertura no toca los
        tramos pasados (0.18.1) y carga en el llano futuro."""

        class _Reloj1255:
            @staticmethod
            def now(tz=None):
                return datetime(2026, 10, 21, 12, 55).astimezone()

        precios = self._precios_punta_tarde()
        with patch(
            "custom_components.optimizador_bateria_omie.planificador"
            ".datetime",
            _Reloj1255,
        ):
            plan = _planificador(
                soc_objetivo_madrugada=0
            ).planificar(
                HOY, precios, None, _prediccion(), None, 20.0,
            )
        cargas = [
            t for t in plan.tramos if t.accion == ACCION_CARGA_RED
        ]
        assert cargas, "la cobertura debe recargar en el llano futuro"
        # 12:55 → tramo 51 en curso (cuenta como futuro): solo la
        # ventana de cobertura, nada del pasado congelado (0.18.1)
        assert all(51 <= t.tramo < 72 for t in cargas)
