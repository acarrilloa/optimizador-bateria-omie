"""Tests del planificador LP (F5-U3)."""

from datetime import date
from types import SimpleNamespace

import pytest

from custom_components.optimizador_bateria_omie.planificador import (
    ACCION_CARGA_RED,
    ACCION_VENTA_RED,
    ESTADO_OK,
    ESTADO_SIN_PRECIOS,
    ESTADO_SIN_TELEMETRIA,
    ParametrosPlanner,
    PlanificadorGreedy,
)
from custom_components.optimizador_bateria_omie.planner_lp import (
    ErrorPlannerLP,
    PlanificadorLP,
)
from custom_components.optimizador_bateria_omie.predictor_consumo import (
    PercentilesTramo,
)

HOY = date(2026, 11, 10)
MANANA = HOY + date.resolution  # +1 día


def _percentiles(p50: float) -> PercentilesTramo:
    return PercentilesTramo(p10=p50 * 0.5, p50=p50, p90=p50 * 1.5)


def _prediccion(consumo_w=300.0, fv_w=0.0, fecha=HOY):
    return SimpleNamespace(
        fecha=fecha,
        consumo=[_percentiles(consumo_w)] * 96,
        fv=[_percentiles(fv_w)] * 96,
    )


def _precios_valle_punta(valle=0.08, punta=0.25):
    return [valle if t // 4 < 8 else punta for t in range(96)]


def _lp(**overrides) -> PlanificadorLP:
    return PlanificadorLP(ParametrosPlanner(**overrides))


class TestEstados:
    def test_sin_telemetria(self):
        plan = _lp().planificar(
            HOY, _precios_valle_punta(), None, _prediccion(), None, None
        )
        assert plan.estado == ESTADO_SIN_TELEMETRIA

    def test_sin_precios(self):
        plan = _lp().planificar(
            HOY, [], None, _prediccion(), None, 50.0
        )
        assert plan.estado == ESTADO_SIN_PRECIOS


class TestPlanLP:
    def test_valle_punta_clasico(self):
        """Carga barato de noche, sirve la casa de día: el LP debe
        costar lo mismo o menos que el greedy."""
        precios = _precios_valle_punta()
        prediccion = _prediccion()
        lp = _lp().planificar(
            HOY, precios, None, prediccion, None, 20.0
        )
        greedy = PlanificadorGreedy(ParametrosPlanner()).planificar(
            HOY, precios, None, prediccion, None, 20.0
        )

        assert lp.estado == ESTADO_OK
        assert len(lp.tramos) == 96
        # Óptimo global: nunca peor que el greedy
        assert lp.coste_con_plan_eur <= greedy.coste_con_plan_eur + 1e-6
        # Se carga en valle (SOC sube de noche)
        nocturnos = [t for t in lp.tramos if t.hora < "08:00"]
        assert max(t.soc_previsto_pct for t in nocturnos) > 20.0
        # SOC dentro de límites en todo el horizonte
        assert all(15.0 <= t.soc_previsto_pct <= 95.0 for t in lp.tramos)

    def test_horizonte_con_manana(self):
        lp = _lp().planificar(
            HOY, _precios_valle_punta(),
            _precios_valle_punta(), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert len(lp.tramos) == 192
        assert "horizonte incluye mañana" in lp.motivos

    def test_importacion_limitada_por_potencia_contratada(self):
        precios = _precios_valle_punta(valle=0.02)
        plan = _lp().planificar(
            HOY, precios, None, _prediccion(), None, 10.0
        )
        # La carga por tramo no puede exceder potencia_max_carga ni
        # la restricción dura de importación
        for tramo in plan.tramos:
            assert tramo.potencia_carga_red_w <= 5000.0 + 1e-6

    def test_nunca_importa_y_verte_en_el_mismo_tramo(self):
        precios = [0.05 if t // 4 < 8 else 0.40 for t in range(96)]
        fv_dia = [0.0 if t // 4 < 8 else 1200.0 for t in range(96)]
        prediccion = SimpleNamespace(
            fecha=HOY,
            consumo=[_percentiles(300.0) for _ in range(96)],
            fv=[
                PercentilesTramo(p10=f, p50=f, p90=f) for f in fv_dia
            ],
        )
        plan = _lp().planificar(
            HOY, precios, None, prediccion, None, 90.0
        )
        for tramo in plan.tramos:
            carga = tramo.potencia_carga_red_w
            venta = tramo.potencia_venta_red_w
            assert not (carga > 25.0 and venta > 25.0)

    def test_guardarail_precio_max_compra(self):
        """Todo el día por encima del tope de seguridad → sin carga."""
        precios = [0.55] * 96
        plan = _lp().planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        assert not any(
            t.accion == ACCION_CARGA_RED for t in plan.tramos
        )

    def test_piso_minimo_venta_bloquea_barato(self):
        """Piso 0.05: no se vierte con precio 0.04."""
        precios = [0.04] * 96
        fv = [1000.0] * 96
        prediccion = SimpleNamespace(
            fecha=HOY,
            consumo=[_percentiles(100.0)] * 96,
            fv=[PercentilesTramo(p10=f, p50=f, p90=f) for f in fv],
        )
        plan = _lp(precio_min_venta=0.05).planificar(
            HOY, precios, None, prediccion, None, 95.0
        )
        assert not any(
            t.accion == ACCION_VENTA_RED for t in plan.tramos
        )

    def test_consume_solo_scn_negativo(self):
        """Precio ≤ 0: el LP debe aprovechar para cargar gratis."""
        precios = [-0.02] * 96
        plan = _lp(precio_max_compra=0.0).planificar(
            HOY, precios, None, _prediccion(), None, 20.0
        )
        assert any(t.accion == ACCION_CARGA_RED for t in plan.tramos)
        assert max(t.soc_previsto_pct for t in plan.tramos) >= 94.0

    def test_soc_minimo_respetado(self):
        precios = [0.30] * 96
        plan = _lp().planificar(
            HOY, precios, None, _prediccion(consumo_w=600.0), None, 30.0
        )
        assert all(
            t.soc_previsto_pct >= 15.0 - 1e-6 for t in plan.tramos
        )


class TestFalloLP:
    def test_infactible_lanza_error(self, monkeypatch):
        """Solver roto → ErrorPlannerLP (el coordinador caerá al greedy)."""
        import pulp

        def _solve_roto(self, solver):
            return None

        monkeypatch.setattr(pulp.LpProblem, "solve", _solve_roto)
        with pytest.raises(ErrorPlannerLP):
            _lp().planificar(
                HOY, _precios_valle_punta(), None, _prediccion(), None, 20.0
            )
class TestRealismoFisico0152:
    """0.15.2: η round-trip en la cadena de SOC y cap de exportación.

    Antes la cadena era sin pérdidas: el LP planeaba cargas en punta
    para revender al tramo siguiente con margen de 0,25 c€/kWh (una
    pérdida real del 12 % con rt=88) y ventas superiores al corte
    físico del inversor (245 = 5000 W)."""

    RT = 88.0  # eficiencia_round_trip de ParametrosPlanner por defecto

    def test_micro_margen_no_cicla_bateria(self):
        """Margen 0,005 €/kWh < coste round-trip (~13,6 %): ninguna
        carga-para-vender; el plan se queda quieto y ahorra 0."""

        # precios constantes salvo un +0,005 en el tramo 1
        precios = [0.40] * 96
        precios[1] = 0.405
        prediccion = _prediccion(consumo_w=0.0, fv_w=0.0)
        plan = _lp().planificar(HOY, precios, None, prediccion, None, 50.0)

        assert plan.estado == ESTADO_OK
        assert plan.coste_con_plan_eur >= plan.coste_sin_plan_eur - 1e-6
        acciones = {t.accion for t in plan.tramos}
        assert ACCION_CARGA_RED not in acciones
        assert ACCION_VENTA_RED not in acciones

    def test_sin_perdidas_ciclar_seria_rentable(self):
        """Control del test anterior: SIN η el micro-ciclo daba ganancia
        — verificar que la η aplicada hace el ciclo inviable."""
        import math

        eta = math.sqrt(self.RT / 100.0)
        # comprar a 0,40 y revender a eta**2 * 0,405 ≈ 0,356 < 0,40
        assert (eta ** 2) * 0.405 < 0.40

    def test_soc_previsto_refleja_eta_al_cargar(self):
        """Cargar 5000 W en un tramo sube el SOC previsto η·(no el 100 %):
        Δ = 5000·0,25·η / (15360·3600...) en puntos de SOC."""
        import math

        # valle 8 h, luego punta: el plan carga de madrugada
        plan = _lp().planificar(
            HOY, _precios_valle_punta(), None, _prediccion(), None, 20.0
        )
        assert plan.estado == ESTADO_OK
        eta = math.sqrt(self.RT / 100.0)
        subidas = [
            plan.tramos[i + 1].soc_previsto_pct
            - plan.tramos[i].soc_previsto_pct
            for i in range(len(plan.tramos) - 1)
            if plan.tramos[i].accion == ACCION_CARGA_RED
        ]
        # toda subida por tramo de carga a tope debe ser ≤ η·máximo
        delta_max = 5000.0 * 0.25 * eta / (15.36 * 1000.0) * 100.0
        assert subidas
        assert max(subidas) <= delta_max + 0.02  # tolerancia redondeo

    def test_exportacion_tapada_alInversor(self):
        """FV 8000 W con consumo 0: exportación planificada ≤ 5000 W
        (el 245 físico; el resto se recorta/curtail)."""
        prediccion = _prediccion(consumo_w=0.0, fv_w=8000.0)
        plan = _lp().planificar(
            HOY, _precios_valle_punta(), None, prediccion, None, 50.0
        )

        assert plan.estado == ESTADO_OK
        ventas = [
            t.potencia_venta_red_w
            for t in plan.tramos
            if t.accion == ACCION_VENTA_RED
        ]
        assert ventas  # hay venta de excedente
        assert max(ventas) <= 5000.0 + 1e-6

    def test_valor_residual_evita_vertido_al_final(self):
        """0.15.2: sin valor residual, el LP vercía la batería hasta
        soc_min en los últimos tramos por delantar el fin del
        horizonte, aunque el precio fuese mísero."""
        precios = [0.13] * 96
        precios[70] = 0.30  # pico aislado
        prediccion = _prediccion(consumo_w=0.0, fv_w=0.0)
        plan = _lp().planificar(HOY, precios, None, prediccion, None, 50.0)

        assert plan.estado == ESTADO_OK
        # El pico de 0,30 se aprovecha; el resto de la reserva NO se
        # vierte a 0,13 (residual η·0,30 ≈ 0,28 > 0,13 de venta)
        final = plan.tramos[-1].soc_previsto_pct
        assert final > 30.0


class TestCargaGarantizadaLP0170:
    """0.17.0 — restricción ``soc >= objetivo`` al fin de la ventana
    de madrugada: el LP carga aunque no haya arbitraje, repartiendo
    en los tramos más baratos que cumplen la garantía."""

    def test_lp_carga_para_cumplir_objetivo(self):
        """Precios constantes (sin arbitraje posible): el LP solo
        carga porque la garantía lo exige, y al fin de la ventana el
        SOC previsto cumple el objetivo modulado."""
        precios = [0.20] * 96
        plan = _lp(
            soc_min=20.0, margen_cobertura_wh=1250.0
        ).planificar(
            HOY, list(precios), list(precios), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert plan.estado == ESTADO_OK
        cargas = [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
        assert cargas, "la garantía obliga a cargar sin arbitraje"
        # 0.17.1: suelo del 50 % — la necesidad modulada (~39,9 %)
        # queda por debajo; el LP cumple el suelo al fin de ventana
        fin_ventana = next(
            t for t in plan.tramos
            if t.fecha == MANANA and t.tramo == 31  # 07:45
        )
        assert fin_ventana.soc_previsto_pct >= 49  # ≥ suelo − 1

    def test_lp_sin_objetivo_no_carga_sin_arbitraje(self):
        """Con la garantía desactivada y precios constantes: nada de
        carga (contraste del test anterior)."""
        precios = [0.20] * 96
        plan = _lp(soc_objetivo_madrugada=0).planificar(
            HOY, list(precios), list(precios), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert plan.estado == ESTADO_OK
        assert not [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]


class TestProyeccionHonestas0181:
    """0.18.1 — tramos PASADOS de hoy congelados al SOC real.

    Sin el congelado, el LP replaneaba el día completo con el SOC
    actual en el tramo 0: cargaba en el valle YA transcurrido y la
    proyección llegaba al tope aunque la batería real estuviera por
    la mitad (misma ficción que el greedy, corregida en 0.18.1).
    """

    def test_pasados_congelados_y_futuro_carga(self):
        from datetime import datetime
        from unittest.mock import patch

        class _Reloj1255:
            @staticmethod
            def now(tz=None):
                return datetime(2026, 11, 10, 12, 55).astimezone()

        # Pasado caro + valle futuro 13:00-16:00 + punta
        precios = [0.30] * 52 + [0.08] * 12 + [0.30] * 32
        with patch(
            "custom_components.optimizador_bateria_omie.planner_lp"
            ".datetime",
            _Reloj1255,
        ):
            plan = _lp(soc_objetivo_madrugada=0).planificar(
                HOY, precios, None, _prediccion(), None, 20.0,
            )
        assert plan.estado == ESTADO_OK
        # 12:55 → tramo 51 en curso: los tramos 0..50 son pasados
        pasados = [t for t in plan.tramos if t.tramo < 51]
        assert len(pasados) == 51
        # Congelados: sin carga ni venta y SOC plano al valor real
        assert all(t.potencia_carga_red_w == 0 for t in pasados)
        assert all(t.potencia_venta_red_w == 0 for t in pasados)
        assert all(
            abs(t.soc_previsto_pct - 20.0) < 0.01 for t in pasados
        )
        # Motivo con el recuento de tramos congelados
        assert any("51 tramos pasados" in m for m in plan.motivos)
        # El futuro barato SÍ carga desde el SOC real
        futuros = [t for t in plan.tramos if t.tramo >= 52]
        cargas = [
            t for t in futuros if t.accion == ACCION_CARGA_RED
        ]
        assert cargas, "el valle futuro debe programar carga"
        assert cargas[0].soc_previsto_pct < 35.0


class TestCoberturaPuntaLP0190:
    """0.19.0 — restricción LP de cobertura de la punta de tarde."""

    def test_lp_carga_para_cubrir_punta(self):
        """Llano == mediana (sin arbitraje): el LP solo carga porque
        la cobertura lo exige, y llega al objetivo al arranque de la
        punta (18:00, bloque al 90 % del máximo del día)."""
        precios = [0.48 if 18 <= t // 4 < 21 else 0.24 for t in range(96)]
        plan = _lp(soc_objetivo_madrugada=0).planificar(
            HOY, list(precios), list(precios), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert plan.estado == ESTADO_OK
        cargas = [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
        assert cargas, "la cobertura obliga a cargar sin arbitraje"
        arranque = next(
            t for t in plan.tramos
            if t.fecha == MANANA and t.tramo == 71  # 17:45
        )
        # objetivo efectivo: suelo del 50 % − histéresis de redondeo
        assert arranque.soc_previsto_pct >= 49.0

    def test_lp_dia_plano_sin_cobertura(self):
        """Precios constantes: la restricción no se impone (perdería
        η_rt) y el LP no carga sin arbitraje ni garantías."""
        precios = [0.20] * 96
        plan = _lp(soc_objetivo_madrugada=0).planificar(
            HOY, list(precios), list(precios), _prediccion(),
            _prediccion(fecha=MANANA), 20.0,
        )
        assert plan.estado == ESTADO_OK
        assert not [
            t for t in plan.tramos
            if t.fecha == MANANA and t.accion == ACCION_CARGA_RED
        ]
