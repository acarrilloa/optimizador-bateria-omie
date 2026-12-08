"""Forecaster ML de consumo por tramos de 15 min (F5, RF-05 capa 2).

Dataset de features y entrenamiento con **ridge en numpy puro**
(0.12.1: scikit-learn no publica wheels musl/ARM64 y el HA Yellow no
puede instalarlo; la interfaz pública no cambia). El modelo **nunca
sustituye a ciegas** al perfil
estadístico de F3: se adopta solo si el MAPE del backtest lo mejora
(guardrail de adopción, D-F5.2). Persistencia en
``config/optimizador_bateria_omie/modelo_consumo.joblib`` (fuera de
``custom_components/`` para sobrevivir a HACS).

Features (SPEC RF-05): ``tramo_dia`` (doblete sin/cos para la
periodicidad diaria), ``dia_semana`` (sin/cos), ``es_festivo``,
``temperatura_media`` (opcional, features de clima; NaN si no hay
entidad) y ``consumo_mismo_tramo_{7,14,21,28}d`` (NaN si el histórico
no llega).
"""
# versión 0.18.0

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from custom_components.optimizador_bateria_omie.const import (
    TRAMOS_POR_DIA,
)

_LOGGER = logging.getLogger(__name__)

# 0.18.0 — paso B del diagnóstico F5: la media diaria de temperatura
# planchaba la señal de la aerotermia (dominante del consumo de la
# casa). Features nuevas: temperatura POR TRAMO + grados de
# calentamiento + ``perfil_p50`` (apilamiento: el ML parte del
# perfil y aprende las correcciones) + lags de 1-2 días (régimen
# reciente). El ML estandarizado seguía peor que el perfil (132 vs
# 71 %, 8-dic): déficit de información, no de escala.
LAGS_DIAS = (1, 2, 7, 14, 21, 28)

# Temperatura de referencia de calefacción (°C): por debajo, la
# aerotermia dispara el consumo — linealiza la relación frío→W
GRADOS_REF_C = 16.0

# 0.17.2 — suelo del divisor del MAPE: con ``max(|y|, 1 W)`` los
# tramos de consumo bajo (noche: 50-300 W) disparaban el porcentaje
# (un fallo de 60 W sobre 50 W reales era un 120 %) y la adopción
# ML↔perfil se decidía con una regla rota (MAPE 67/123 %, 4-dic).
# 300 W ≈ carga base típica de la casa: por debajo, el error se mide
# contra la base y no contra casi-cero.
MAPE_DIVISOR_MIN_W = 300.0

# 0.18.0 — versión de features del modelo: cambia con cada alteración
# de COLUMNAS (temperatura por tramo, grados, perfil_p50, lags 1-2 d).
# Los pickles de otra versión se descartan al cargar.
VERSION_MODELO = 2

# Orden fijo de columnas del dataset; los valores faltantes viajan
# como NaN (el ridge los imputa con la media de columna del entrenar)
COLUMNAS = (
    "tramo_sen",
    "tramo_cos",
    "diasem_sen",
    "diasem_cos",
    "es_festivo",
    "temperatura_tramo",
    "grados_calentamiento",
    "perfil_p50",
    *(
        f"consumo_mismo_tramo_{d}d"
        for d in LAGS_DIAS
    ),
)


@dataclass
class EjemploML:
    """Fila del dataset de entrenamiento/predicción."""

    fecha: date
    tramo: int
    features: dict[str, float]
    consumo_w: float | None = None  # None → fila de predicción


@dataclass
class DatasetML:
    """Matriz X/y alineadas con ``COLUMNAS``."""

    x: np.ndarray
    y: np.ndarray
    ejemplos: list[EjemploML]

    def __len__(self) -> int:
        return len(self.ejemplos)


# ─── Features base ───


def _doblete(valor: float, periodo: float) -> tuple[float, float]:
    """Codificación cíclica seno/coseno."""
    angulo = 2.0 * np.pi * valor / periodo
    return float(np.sin(angulo)), float(np.cos(angulo))


def _valor_lag(
    lags: dict[tuple[date, int], float], fecha: date, tramo: int
) -> float:
    """Consumo del mismo tramo hace ``d`` días (NaN si no existe)."""
    valor = lags.get((fecha, tramo))
    return float(valor) if valor is not None else float("nan")


def construir_ejemplo(
    fecha: date,
    tramo: int,
    festivos: set[date],
    lags: dict[tuple[date, int], float],
    temperatura_tramo: float | None = None,
    perfil_p50: float | None = None,
    consumo_w: float | None = None,
) -> EjemploML:
    """Fila de dataset para un tramo de un día.

    ``lags`` mapea ``(fecha, tramo) → consumo W`` del histórico; para
    los lags de ``LAGS_DIAS`` se consulta ``(fecha - d, tramo)``.

    0.18.0: ``temperatura_tramo`` es la temperatura (°C) prevista o
    real de ESE tramo (no la media del día) y ``perfil_p50`` el p50
    del perfil para (tipo de día, tramo) — apilamiento: el ridge
    parte del perfil y aprende las correcciones (clima, régimen).
    """
    tramo_sen, tramo_cos = _doblete(tramo, TRAMOS_POR_DIA)
    diasem_sen, diasem_cos = _doblete(fecha.weekday(), 7)
    temperatura = (
        float(temperatura_tramo)
        if temperatura_tramo is not None
        else float("nan")
    )
    features: dict[str, float] = {
        "tramo_sen": tramo_sen,
        "tramo_cos": tramo_cos,
        "diasem_sen": diasem_sen,
        "diasem_cos": diasem_cos,
        "es_festivo": 1.0 if fecha in festivos else 0.0,
        "temperatura_tramo": temperatura,
        "grados_calentamiento": (
            max(0.0, GRADOS_REF_C - temperatura)
            if temperatura_tramo is not None
            else float("nan")
        ),
        "perfil_p50": (
            float(perfil_p50)
            if perfil_p50 is not None
            else float("nan")
        ),
    }
    for dias in LAGS_DIAS:
        features[f"consumo_mismo_tramo_{dias}d"] = _valor_lag(
            lags, fecha - timedelta(days=dias), tramo
        )
    return EjemploML(
        fecha=fecha, tramo=tramo, features=features, consumo_w=consumo_w
    )


def indice_lags(muestras: list) -> dict[tuple[date, int], float]:
    """Indexa ``Muestra`` del recorder por ``(fecha local, tramo)``."""
    indice: dict[tuple[date, int], float] = {}
    for muestra in muestras:
        fecha_local = muestra.ts_utc.astimezone().date()
        tramo = _tramo_de(muestra.ts_utc.astimezone())
        indice[(fecha_local, tramo)] = muestra.valor_w
    return indice


def _tramo_de(momento: datetime) -> int:
    """Índice 0-95 del tramo de 15 min en hora local."""
    return momento.hour * 4 + momento.minute // 15


def construir_dataset(
    muestras: list,
    festivos: set[date],
    temperaturas: dict[tuple[date, int], float] | None = None,
    perfil_p50_de=None,
) -> DatasetML:
    """Dataset de entrenamiento desde las muestras del recorder.

    Una fila por muestra con su ``consumo_w`` como objetivo; los lags
    faltantes, las temperaturas ausentes y el p50 del perfil viajan
    como NaN (el modelo los tolera).

    0.18.0: ``temperaturas`` mapea ``(fecha, tramo) → °C`` (por
    tramo) y ``perfil_p50_de(fecha, tramo) → float | None`` aporta el
    p50 del perfil estadístico (apilamiento).
    """
    temperaturas = temperaturas or {}
    lags = indice_lags(muestras)
    ejemplos = [
        construir_ejemplo(
            fecha.date(),
            _tramo_de(fecha),
            festivos,
            lags,
            temperatura_tramo=temperaturas.get((fecha.date(), _tramo_de(fecha))),
            perfil_p50=(
                perfil_p50_de(fecha.date(), _tramo_de(fecha))
                if perfil_p50_de is not None
                else None
            ),
            consumo_w=muestra.valor_w,
        )
        for fecha, muestra in (
            (m.ts_utc.astimezone(), m) for m in muestras
        )
    ]
    return _empaquetar(ejemplos)


def _empaquetar(ejemplos: list[EjemploML]) -> DatasetML:
    """Ejemplos → X (float32) / y ordenados por ``COLUMNAS``."""
    if not ejemplos:
        return DatasetML(
            x=np.empty((0, len(COLUMNAS)), dtype=np.float32),
            y=np.empty(0, dtype=np.float32),
            ejemplos=[],
        )
    x = np.array(
        [
            [ejemplo.features[col] for col in COLUMNAS]
            for ejemplo in ejemplos
        ],
        dtype=np.float32,
    )
    y = np.array(
        [ejemplo.consumo_w or float("nan") for ejemplo in ejemplos],
        dtype=np.float32,
    )
    return DatasetML(x=x, y=y, ejemplos=ejemplos)


def predecir_features(
    fecha: date,
    festivos: set[date],
    lags: dict[tuple[date, int], float],
    temperaturas: dict[int, float] | None = None,
    perfil_p50_de=None,
) -> np.ndarray:
    """Matriz de features de los 96 tramos de ``fecha`` (predicción).

    0.18.0: ``temperaturas`` mapea ``tramo → °C`` previsto de ese
    tramo del día ``fecha``; ``perfil_p50_de(tramo)`` el p50 del
    perfil para el tipo de día.
    """
    temperaturas = temperaturas or {}
    ejemplos = [
        construir_ejemplo(
            fecha, tramo, festivos, lags,
            temperatura_tramo=temperaturas.get(tramo),
            perfil_p50=(
                perfil_p50_de(tramo) if perfil_p50_de is not None else None
            ),
        )
        for tramo in range(TRAMOS_POR_DIA)
    ]
    return _empaquetar(ejemplos).x


# Ruta estándar del modelo (sobrevive a actualizaciones de HACS)
def ruta_modelo_por_defecto(hass) -> Path:
    """``config/optimizador_bateria_omie/modelo_consumo.joblib``."""
    return (
        Path(hass.config.config_dir)
        / "optimizador_bateria_omie"
        / "modelo_consumo.joblib"
    )


# ─── Modelo (F5-U2) ───


class ForecasterML:
    """Modelo de consumo por tramo: ridge en numpy puro (0.12.1).

    F5-U2 lo implementó con ``HistGradientBoostingRegressor``
    (scikit-learn), pero scikit-learn **no publica wheels musl
    (Alpine/ARM64)** y el HA Yellow no puede instalarlo — se
    reimplementa con **regresión ridge (forma cerrada, numpy)** con las
    MISMAS features, banda por cuantiles de residuos, MAPE de backtest
    y persistencia. La interfaz pública no cambia; el guardrail de
    adopción (D-F5.2) sigue decidiendo ML vs perfil por MAPE.

    Los NaN de features se imputan con la media de columna del
    entrenamiento (guardada para predicción). El entrenamiento es
    **bloqueante** (CPU): el llamador debe wrappear con
    ``hass.async_add_executor_job`` (AGENTS §1).
    """

    LAMBDA = 1.0  # regularización ridge (intercepto sin penalizar)

    def __init__(self, ruta_modelo=None) -> None:
        self._ruta_modelo = ruta_modelo
        self._pesos: np.ndarray | None = None
        self._medias_columnas: np.ndarray | None = None
        self._desv_columnas: np.ndarray | None = None
        self._offset_p10 = 0.0
        self._offset_p90 = 0.0
        self.metricas: dict = {}

    # ─── Estado ───

    @property
    def entrenado(self) -> bool:
        """¿Hay modelo cargado/entrenado?"""
        return self._pesos is not None

    @property
    def adoptado(self) -> bool:
        """¿El ML superó al perfil estadístico (guardrail D-F5.2)?"""
        return bool(self.metricas.get("adoptado"))

    # ─── Preparación de matrices ───

    def _preparar(self, x: "np.ndarray") -> "np.ndarray":
        """NaN → media de columna y z-score por columna (0.17.2).

        La estandarización centró-el ridge: las features viven en
        escalas dispares (lags en W, armónicos ±1, temperatura ~10 °C)
        y una sola λ las regulariza injustamente — el modelo apenas
        podía contra el perfil (MAPE 123 vs 67 %, 4-dic). NaN → 0
        equivale a imputar la media en el espacio estandarizado.
        """
        x = np.atleast_2d(np.asarray(x, dtype=np.float64)).copy()
        if self._medias_columnas is None or self._desv_columnas is None:
            return np.nan_to_num(x, nan=0.0)
        x = (x - self._medias_columnas) / self._desv_columnas
        return np.nan_to_num(x, nan=0.0)

    @staticmethod
    def _con_intercepto(x: "np.ndarray") -> "np.ndarray":
        n = x.shape[0]
        return np.hstack([np.ones((n, 1)), x])

    # ─── Entrenamiento / evaluación ───

    def entrenar(self, dataset: DatasetML) -> None:
        """Ajusta el ridge y la banda con el dataset dado.

        Las filas cuyo ``consumo_mismo_tramo_7d`` falta (primeros 7
        días de la ventana) van imputadas y **diluyen el ajuste**
        hacia pesos basura; se excluyen del entrenamiento cuando
        quedan suficientes filas válidas (≥ 200).
        """
        if len(dataset) == 0:
            raise ValueError("Dataset vacío")
        x = np.asarray(dataset.x, dtype=np.float64)
        y = np.asarray(dataset.y, dtype=np.float64)

        columna_lag7 = COLUMNAS.index("consumo_mismo_tramo_7d")
        filas_con_lag7 = ~np.isnan(x[:, columna_lag7])
        if filas_con_lag7.sum() >= 200:
            x = x[filas_con_lag7]
            y = y[filas_con_lag7]

        # 0.17.2 — medias y desviaciones por columna (solo valores
        # válidos) para el z-score de ``_preparar``: entrenamiento y
        # predicción deben estandarizar igual
        medias = np.zeros(x.shape[1])
        desvs = np.ones(x.shape[1])
        for j in range(x.shape[1]):
            validos = x[:, j][~np.isnan(x[:, j])]
            if validos.size:
                medias[j] = validos.mean()
                desvs[j] = max(float(validos.std()), 1e-9)
        self._medias_columnas = medias
        self._desv_columnas = desvs
        x = self._preparar(x)

        xd = self._con_intercepto(x)
        d = xd.shape[1]
        regularizacion = self.LAMBDA * np.eye(d)
        regularizacion[0, 0] = 0.0  # intercepto sin penalizar
        try:
            self._pesos = np.linalg.solve(
                xd.T @ xd + regularizacion, xd.T @ y
            )
        except np.linalg.LinAlgError as err:
            raise ValueError(f"Ridge sin solución: {err}") from err

        residuos = y - xd @ self._pesos
        self._offset_p10 = float(np.quantile(residuos, 0.10))
        self._offset_p90 = float(np.quantile(residuos, 0.90))
        self.metricas["n_entrenamiento"] = len(dataset)

    def evaluar_mape(self, dataset: DatasetML) -> float | None:
        """MAPE % del dataset dado (None sin modelo o sin datos).

        0.17.2: divisor con suelo ``MAPE_DIVISOR_MIN_W`` (300 W) — el
        suelo de 1 W anterior hacía que los tramos nocturnos de bajo
        consumo dominaran la métrica y la decisión de adopción.
        """
        if self._pesos is None or len(dataset) == 0:
            return None
        yhat = self.predecir_array(dataset.x)
        y = np.asarray(dataset.y, dtype=np.float64)
        divisor = np.maximum(np.abs(y), MAPE_DIVISOR_MIN_W)
        return float(np.mean(np.abs(y - yhat) / divisor) * 100.0)

    def predecir_array(self, x: np.ndarray) -> np.ndarray:
        """p50 (W) por fila; banda disponible como offsets."""
        if self._pesos is None:
            raise RuntimeError("ForecasterML sin entrenar")
        xd = self._con_intercepto(self._preparar(x))
        return xd @ self._pesos

    @property
    def banda(self) -> tuple[float, float]:
        """Offsets (p10, p90) de la banda aditiva."""
        return self._offset_p10, self._offset_p90

    # ─── Persistencia (bloqueante: usar executor job) ───

    def guardar(self) -> None:
        """Serializa pesos, imputación, banda y métricas (pickle stdlib)."""
        if self._ruta_modelo is None or self._pesos is None:
            return
        import pickle

        self._ruta_modelo.parent.mkdir(parents=True, exist_ok=True)
        with open(self._ruta_modelo, "wb") as fichero:
            pickle.dump(
                {
                    "version": VERSION_MODELO,
                    "pesos": self._pesos,
                    "medias": self._medias_columnas,
                    "desv": self._desv_columnas,
                    "offset_p10": self._offset_p10,
                    "offset_p90": self._offset_p90,
                    "metricas": dict(self.metricas),
                },
                fichero,
            )

    def cargar(self) -> bool:
        """Restaura modelo+banda+métricas; False si no existe.

        0.17.2: los modelos previos a la estandarización (sin
        ``desv``) quedan descartados — sus pesos viven en el espacio
        sin estandarizar y no sirven con la predicción nueva; el
        perfil cubre hasta el reentrenamiento diario (04:35).
        0.18.0: además de la estandarización, la versión de features
        debe coincidir (``VERSION_MODELO``).
        """
        if self._ruta_modelo is None or not self._ruta_modelo.exists():
            return False
        import pickle

        with open(self._ruta_modelo, "rb") as fichero:
            datos = pickle.load(fichero)
        if (
            "desv" not in datos
            or datos.get("version") != VERSION_MODELO
        ):
            _LOGGER.warning(
                "Modelo ML de otra versión de features/escala: "
                "descartado; perfil hasta el próximo reentrenamiento"
            )
            return False
        self._pesos = datos["pesos"]
        self._medias_columnas = datos["medias"]
        self._desv_columnas = datos["desv"]
        self._offset_p10 = datos["offset_p10"]
        self._offset_p90 = datos["offset_p90"]
        self.metricas = datos.get("metricas", {})
        return True
