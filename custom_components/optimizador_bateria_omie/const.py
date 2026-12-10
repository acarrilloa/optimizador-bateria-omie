"""Constantes para el componente Optimizador Batería OMIE."""
# versión 0.10.0

DOMAIN = "optimizador_bateria_omie"

# Store de validación de familia (probe_registers): hass.storage
# genera <key>.json bajo .storage/
STORE_KEY_PROBE = f"{DOMAIN}/probe"
VERSION_STORE_PROBE = 1

# Señal dispatcher al cambiar el estado de validación
SIGNAL_VALIDACION_CAMBIADA = f"{DOMAIN}_validacion_cambiada"

# --- Telemetría Solarman (F2) ---
CONF_IP = "ip"
CONF_PUERTO = "puerto"
CONF_SERIE = "serie"
CONF_TELEMETRY_SOURCE = "telemetry_source"
CONF_INTERVALO_TELEMETRIA = "intervalo_telemetria_s"

# Configuración de entidades externas (telemetry_source: ha_entities)
CONF_ENTITY_ID_SOC_BATERIA = "entity_id_soc_bateria"
CONF_ENTITY_ID_POTENCIA_BATERIA = "entity_id_potencia_bateria"
CONF_ENTITY_ID_CORRIENTE_BATERIA = "entity_id_corriente_bateria"
CONF_ENTITY_ID_CONSUMO_CASA = "entity_id_consumo_casa"
CONF_ENTITY_ID_PRODUCCION_FV = "entity_id_produccion_fv"
CONF_ENTITY_ID_TEMP_INVERSOR = "entity_id_temp_inversor"
CONF_ENTITY_ID_TEMP_BATERIA = "entity_id_temp_bateria"

# Fuentes de telemetría (unificado con config_flow.py)
TELEMETRY_SOURCE_MODBUS = "solarman_modbus"
TELEMETRY_SOURCE_HA_ENTITIES = "ha_entities"

# Defaults de conexión (D10): editables en el config flow
DEFAULT_IP = "192.168.1.76"
DEFAULT_PUERTO = 8899
DEFAULT_SERIE = "3178171873"  # String para consistencia con el config_flow
DEFAULT_TELEMETRY_SOURCE = TELEMETRY_SOURCE_MODBUS
DEFAULT_INTERVALO_TELEMETRIA = 30

# Corriente de batería vía ha_entities (deuda #10, confirmada por el
# usuario): convención Deye −carga / +descarga
DEFAULT_ENTITY_ID_CORRIENTE_BATERIA = "sensor.inversor_battery_current"

# Servicio probe_registers (F2)
SERVICE_PROBE_REGISTERS = "probe_registers"
TOLERANCIA_PROBE_PCT = 2.0

# --- Predicción y planificador (F3) ---
CONF_VENTANA_HISTORICO = "ventana_historico_dias"
CONF_PERMITIR_CARGA_RED = "permitir_carga_red"
CONF_PERMITIR_VENTA_RED = "permitir_venta_red"
CONF_PRECIO_MAX_COMPRA = "precio_max_compra"
CONF_PRECIO_MIN_VENTA = "precio_min_venta"
CONF_PRECIO_EXCEDENTES = "precio_excedentes"  # factor 0-1 sobre precio de importación
CONF_MARGEN_ARBITRAJE = "margen_arbitraje"
CONF_SOC_MIN = "soc_min"
CONF_SOC_MAX = "soc_max"
CONF_POTENCIA_MAX_CARGA = "potencia_max_carga"
CONF_POTENCIA_MAX_DESCARGA = "potencia_max_descarga"
# F5.2 (21-nov-2026): puntos de arranque de la carga desde red del
# Deye (AND: V batería < 228 Y SOC < 229). El datalogger Solarman los
# re-empuja tras reinicios; el executor los sanea antes de cada
# CARGA_RED. Si el 229 rebota en la instalación, configurarlo a 90
# para cero churn (adenda F5.2).
CONF_ARRANQUE_CARGA_RED_SOC = "arranque_carga_red_soc"
CONF_ARRANQUE_CARGA_RED_V = "arranque_carga_red_v"
# F6/A (24-nov-2026): tabla ToU del "Programa 1" como actuador real.
# Con 248=1 (auto-restaurado por firmware) los amperajes solos
# producen "float": la energía por batería la gobierna la tabla
# 250-279. `actuador_tou` a False conserva el esquema v0.14.x.
CONF_ACTUADOR_TOU = "actuador_tou"
CONF_SOC_STOP_CARGA_DEFAULT = "soc_stop_carga_default"
CONF_MAX_TABLAS_TOU_HORA = "max_tablas_tou_hora"
CONF_DESCARGA_MINIMA_BACKUP_A = "descarga_minima_backup_a"
# F6/B (24-nov-2026): check de cobertura periódico (caso de uso U1):
# si el SOC real más el FV previsto no cubren el consumo hasta el
# próximo tramo CARGA_RED del plan, replan inmediato.
CONF_MARGEN_COBERTURA_WH = "margen_cobertura_wh"
CONF_FACTOR_RITMO = "factor_ritmo_descarga"
CONF_POTENCIA_CONTRATADA = "potencia_contratada"
CONF_MARGEN_POTENCIA = "margen_potencia"
CONF_EFICIENCIA_ROUND_TRIP = "eficiencia_round_trip"
CONF_DESVIACION_SOC_REPLAN = "desviacion_soc_replan_pct"
CONF_FESTIVOS_LOCALES = "festivos_locales"
CONF_CAPACIDAD_BATERIA_KWH = "capacidad_bateria_kwh"
CONF_ENTITY_ID_PREVISION_FV_HOY = "entity_id_prevision_fv_hoy"
CONF_ENTITY_ID_CLIMA = "entity_id_clima"  # weather.* AEMET (F5-U5)
CONF_ENTITY_ID_TEMP_HISTORICO = "entity_id_temp_historico"  # sensor temps (F5-U5)
CONF_ENTITY_ID_PREVISION_FV_MANANA = "entity_id_prevision_fv_manana"

# 0.17.0 — carga garantizada al amanecer: SOC objetivo al fin de la
# ventana de madrugada, modulado por el déficit previsto de la mañana
# (08:00-14:00, HORA_FIN_MODULACION_MADRUGADA). 0 = desactivado.
CONF_SOC_OBJETIVO_MADRUGADA = "soc_objetivo_madrugada"
CONF_FIN_VENTANA_MADRUGADA_H = "fin_ventana_madrugada_h"
DEFAULT_SOC_OBJETIVO_MADRUGADA = 95
DEFAULT_FIN_VENTANA_MADRUGADA_H = 8
HORA_FIN_MODULACION_MADRUGADA = 14
# Histéresis del mantenimiento del piso: el AUTOCONSUMO nocturno roe
# ~0,5 %/tramo el SOC; sin holgura, la garantía re-cargaría en cada
# paso de descarga (oscilación carga/descarga con pérdida de η)
HISTERESIS_MADRUGADA_PCT = 2.0
# 0.17.1 — suelo del objetivo modulado: con un forecast de consumo al
# 67 % de error (incidente 4-dic: objetivo ~30-40 % y aerotermia real
# a 2,6 kW), la modulación hacia abajo puede dejar la madrugada corta.
# El suelo nunca supera al propio objetivo configurado.
SUELO_OBJETIVO_MADRUGADA_PCT = 50.0

# 0.19.0 — cobertura garantizada de la punta de tarde: recarga en la
# ventana previa al bloque punta del día (precio >= 90 % del máximo
# desde las 16:00) hasta cubrir el déficit previsto del bloque. La
# carga solo dispara en los tramos baratos de la ventana (precio <=
# mínimo de la ventana + MARGEN_TOPE_VENTANA_EUR), con rescate de
# última hora a cualquier precio bajo la tapa dura. 0 = desactivada.
CONF_VENTANA_COBERTURA_PUNTA_H = "ventana_cobertura_punta_h"
DEFAULT_VENTANA_COBERTURA_PUNTA_H = 6
FRACCION_PRECIO_PUNTA = 0.90
HORA_INICIO_BUSQUEDA_PUNTA = 16
SUELO_OBJETIVO_PUNTA_PCT = 50.0
MARGEN_TOPE_VENTANA_EUR = 0.02

DEFAULT_VENTANA_HISTORICO = 28
# Evento de disponibilidad de telemetría (0.11.2): data = {disponible, motivo}
EVENT_SIN_TELEMETRIA = f"{DOMAIN}_sin_telemetria"
# Tramos de 15 min por día (F5: compartido ML/LP/perfil; en const para
# evitar importaciones circulares predictor ↔ forecast_ml)
TRAMOS_POR_DIA = 96

# Fuentes de predicción de consumo (F5) y sensor de calidad
FUENTE_CONSUMO_ML = "ml"
FUENTE_CONSUMO_PERFIL = "perfil"
SENSOR_FORECAST_QUALITY = f"{DOMAIN}_forecast_quality"

# Algoritmo de planificación (F5-U3): greedy | lp
CONF_ALGORITMO_PLANNER = "algoritmo_planificador"
ALGORITMO_GREEDY = "greedy"
ALGORITMO_LP = "lp"
SWITCH_USAR_LP = f"{DOMAIN}_usar_planificador_lp"
DEFAULT_PERMITIR_CARGA_RED = True
DEFAULT_PERMITIR_VENTA_RED = True
# Guardarraíles de seguridad (0.11.0): el negocio lo decide la
# rentabilidad del ciclo (look-ahead) y el margen de arbitraje;
# estos umbrales solo evitan comprar a precios disparados o verter
# excedente a precios negativos.
DEFAULT_PRECIO_MAX_COMPRA = 0.5
DEFAULT_PRECIO_MIN_VENTA = 0.0
DEFAULT_PRECIO_EXCEDENTES = 1.0
DEFAULT_MARGEN_ARBITRAJE = 0.015
DEFAULT_SOC_MIN = 15.0
DEFAULT_SOC_MAX = 95.0
DEFAULT_POTENCIA_MAX_CARGA = 5000.0
DEFAULT_POTENCIA_MAX_DESCARGA = 5000.0
DEFAULT_ARRANQUE_CARGA_RED_SOC = 100
# 61,00 V > tensión máxima del banco (≈53 V): la condición de arranque
# por voltaje (228) queda siempre satisfecha; la llave real es 232.
DEFAULT_ARRANQUE_CARGA_RED_V = 6100
# F6/A: flags ToU observados (5=carga, 4=venta, 0=segmento inactivo).
TOU_FLAG_INACTIVO = 0
TOU_FLAG_VENTA = 4
TOU_FLAG_CARGA = 5
# Volt-stop observado en la tabla que cargó a 4-5 kW (49,00 V);
# se replica en los puntos activos hasta pasar D2 de calibración.
# 0.16.1: CONFIGURABLE por Reconfigurar — sospechoso del techo
# del 70 % (una 16S LiFePO4 satura a ~53,5-54,5 V, no a 49);
# probar con 5350 y comparar el SOC alcanzado en el valle.
TOU_VSTOP_DEFAULT = 4900
CONF_TOU_VSTOP_V = "tou_vstop_v"  # 0.01 V; 0/vacío = default
DEFAULT_ACTUADOR_TOU = True
# 0.16.2: en ToU (248=1) la tabla vacía NO autoconsume — la batería
# flota y la casa importa (incidentes 26-nov 17:37 y 18:06 en
# punta). Un segmento de descarga (flag 4) deja servir la casa
# desde batería sin exportar (day-bits 249 a 0). Con el respaldo
# activo, AUTOCONSUMO/MANTENER arman su run con soc_stop=soc_min.
CONF_AUTOCONSUMO_DESCARGA = "autoconsumo_descarga"
DEFAULT_AUTOCONSUMO_DESCARGA = True
# None = sin configurar → cae a soc_max del entry (D14/0.15.0)
DEFAULT_SOC_STOP_CARGA_DEFAULT = None
# 0.16.3: 2/h se quedaba corto en noches de replans reactivos (el
# valle del 26-nov no llegó al inversor hasta las 04:01); con la
# idempotencia "equivalente en curso" la presión cae, pero sobra
# margen para cambios de acción legítimos
DEFAULT_MAX_TABLAS_TOU_HORA = 4
# 0 = receta D1 pura (211=0 durante CARGA); si D1 confirma que la
# carga funciona igual con 211≠0, subir da respaldo ante corte de red
DEFAULT_DESCARGA_MINIMA_BACKUP_A = 0
# F6/B: margen de cobertura (None = 20 % de capacidad_bateria_kwh)
DEFAULT_MARGEN_COBERTURA_WH = None
DEFAULT_FACTOR_RITMO = 1.3
DEFAULT_POTENCIA_CONTRATADA = 5750.0
DEFAULT_MARGEN_POTENCIA = 300.0
DEFAULT_EFICIENCIA_ROUND_TRIP = 88  # % (entero: el validador exige int)
DEFAULT_DESVIACION_SOC_REPLAN = 10.0
DEFAULT_FESTIVOS_LOCALES: list[str] = []
DEFAULT_CAPACIDAD_BATERIA_KWH = 15.36
DEFAULT_ENTITY_ID_PREVISION_FV_HOY = (
    "sensor.solcast_pv_forecast_forecast_today"
)
DEFAULT_ENTITY_ID_PREVISION_FV_MANANA = (
    "sensor.solcast_pv_forecast_forecast_tomorrow"
)

# Servicios (F2/F3/F4)
SERVICE_PROBE_REGISTERS = "probe_registers"
SERVICE_REGENERATE_PLAN = "regenerate_plan"
SERVICE_FORCE_MODE = "force_mode"
SERVICE_RELEASE_MANUAL = "release_manual"
SERVICE_RESUMEN_DIARIO = "resumen_diario"  # F6-U3

# Acciones válidas del modo manual (F4, D13)
ACCIONES_MANUALES = (
    "AUTOCONSUMO",
    "CARGA_RED",
    "VENTA_RED",
    "MANTENER",
)

# --- Control (F4) ---
CONF_DEVICE_ID_SOLARMAN = "device_id_solarman"
CONF_VOLTAJE_BATERIA_NOMINAL = "voltaje_bateria_nominal"
CONF_SOC_RECUPERACION = "soc_recuperacion"
CONF_LATENCIA_VERIFY_S = "latencia_verify_s"
CONF_VERIFY_TOLERANCIA = "verify_tolerancia"
CONF_MAX_ESCRITURAS_HORA = "max_escrituras_hora"
CONF_ENTITY_ID_POTENCIA_RED = "entity_id_potencia_red"
CONF_ENTITY_IDS_FALLO = "entity_ids_fallo"
CONF_MODO_ACTIVACION = "modo_activacion"

DEFAULT_DEVICE_ID_SOLARMAN = ""
DEFAULT_VOLTAJE_BATERIA_NOMINAL = 51.2
DEFAULT_SOC_RECUPERACION = 20.0
DEFAULT_LATENCIA_VERIFY_S = 3
DEFAULT_VERIFY_TOLERANCIA = 0
DEFAULT_MAX_ESCRITURAS_HORA = 12
DEFAULT_MODO_ACTIVACION = "gradual"

MODO_ACTIVACION_GRADUAL = "gradual"
MODO_ACTIVACION_COMPLETO = "completo"

# Umbrales del guard dinámico de potencia contratada (fracción)
GUARD_REDUCCION = 0.95
GUARD_CORTE = 1.0

# Fallos de verify consecutivos que disparan el fallback
FALLOS_VERIFY_FALLBACK = 3

# Estados del sensor diagnóstico de control (F4, D12; F5.3, D-F5.3.4)
ESTADO_CONTROL_INACTIVO = "inactivo"
ESTADO_CONTROL_DRY_RUN = "dry_run"
ESTADO_CONTROL_GRADUAL = "gradual"
ESTADO_CONTROL_ACTIVO = "activo"
ESTADO_CONTROL_SIN_TELEMETRIA = "sin_telemetria"
ESTADO_CONTROL_FALLBACK_BLOQUEADO = "fallback_bloqueado"

# --- Estabilidad del plan y watchdog (F5.3) ---
# Bloque de compromiso (D-F5.3.1): el plan periódico solo se redecide
# en límites de bloque (alineados a medianoche); el bloque en curso se
# congela salvo replan por seguridad (desviacion_soc).

# Voluntad persistente de control (0.15.4): el switch guarda la
# intención del usuario en entry.data; tras cada arranque el control
# se auto-activa salvo apagado voluntario o fallback previo.
CONF_CONTROL_DESEADO = "control_deseado"
DEFAULT_CONTROL_DESEADO = True
AUTO_ACTIVACION_REINTENTOS = 12
AUTO_ACTIVACION_INTERVALO_S = 300
NOTIFICACION_CONTROL_OFF = f"{DOMAIN}_control_desactivado"
CONF_BLOQUE_MINUTOS = "bloque_minutos"
DEFAULT_BLOQUE_MINUTOS = 60  # 15–120, múltiplos de 15
NUMBER_BLOQUE_MINUTOS = f"{DOMAIN}_bloque_minutos"
# Watchdog de telemetría (D-F5.3.3): umbral a 4 × intervalo (el jitter
# del polling de Solarman supera 2 × intervalo a diario) y se exige
# más de una observación consecutiva antes de declarar la caída;
# las escrituras se cortan desde la PRIMERA observación obsoleta.
MULTIPLICADOR_WATCHDOG = 4
DEBOUNCE_TELEMETRIA = 2
TIMEOUT_TELEMETRIA_S = 600  # timeout mayor antes del fallback con carga activa

# Avisos persistentes de datos (F6-U1): a partir de esta hora local se
# avisa si aún no hay precios de mañana (publicación D+1 ~13:45).
HORA_AVISO_SIN_PRECIOS_MANANA = 16
NOTIFICACION_SIN_PRECIOS_MANANA = f"{DOMAIN}_sin_precios_manana"
NOTIFICACION_ML_ADOPCION = f"{DOMAIN}_ml_adopcion"
NOTIFICACION_ML_REENTRENAMIENTO = f"{DOMAIN}_ml_reentrenamiento"

# --- Tarifa desde entry.data (F4, deuda #5) ---
# Defaults = valores confirmados de la tarifa 2.0TD (antes hardcodeados en tarifa.py)
CONF_PEAYE_ACCESO_PUNTA = "peaje_acceso_punta"
CONF_PEAYE_ACCESO_LLANO = "peaje_acceso_llano"
CONF_PEAYE_ACCESO_VALLE = "peaje_acceso_valle"
CONF_CARGO_SISTEMA_PUNTA = "cargo_sistema_punta"
CONF_CARGO_SISTEMA_LLANO = "cargo_sistema_llano"
CONF_CARGO_SISTEMA_VALLE = "cargo_sistema_valle"
CONF_IMPUESTO_ELECTRICO_PCT = "impuesto_electrico_pct"
CONF_IVA_PCT = "iva_pct"
CONF_APLICAR_IMPUESTOS_PRECIO = "aplicar_impuestos_precio"

DEFAULT_PEAYE_ACCESO_PUNTA = 0.033261
DEFAULT_PEAYE_ACCESO_LLANO = 0.016409
DEFAULT_PEAYE_ACCESO_VALLE = 0.000077
DEFAULT_CARGO_SISTEMA_PUNTA = 0.064292
DEFAULT_CARGO_SISTEMA_LLANO = 0.012858
DEFAULT_CARGO_SISTEMA_VALLE = 0.003215
DEFAULT_IMPUESTO_ELECTRICO_PCT = 0.051127
DEFAULT_IVA_PCT = 0.21
DEFAULT_APLICAR_IMPUESTOS_PRECIO = True

# Fuentes de la previsión FV (F3, D8)
FUENTE_FV_SOLCAST = "solcast"
FUENTE_FV_PERFIL = "perfil"
FUENTE_FV_NONE = "none"

# Configuración por defecto (F1)
DEFAULT_FUENTE_PRIORITARIA = "omie"
DEFAULT_USAR_CACHE = True
DEFAULT_DIAS_CACHE = 7

# Unique IDs de sensores (prefijados con el dominio para evitar colisiones)
SENSOR_PRECIO_ACTUAL = f"{DOMAIN}_precio_actual"
SENSOR_PRECIO_EFECTIVO = f"{DOMAIN}_precio_efectivo"
SENSOR_PRECIO_CLASIFICACION = f"{DOMAIN}_precio_clasificacion"
SENSOR_PRECIO_ESTADISTICAS = f"{DOMAIN}_precio_estadisticas"
SENSOR_FAMILIA_VALIDADA = f"{DOMAIN}_familia_validada"
SENSOR_SOC_BATERIA = f"{DOMAIN}_soc_bateria"
SENSOR_POTENCIA_BATERIA = f"{DOMAIN}_potencia_bateria"
SENSOR_CORRIENTE_BATERIA = f"{DOMAIN}_corriente_bateria"
SENSOR_CONSUMO_CASA = f"{DOMAIN}_consumo_casa"
SENSOR_PRODUCCION_FV = f"{DOMAIN}_produccion_fv"
# Nuevos unique_ids para temperatura
SENSOR_TEMPERATURA_INVERSOR = f"{DOMAIN}_temperatura_inversor"
SENSOR_TEMPERATURA_BATERIA = f"{DOMAIN}_temperatura_bateria"

# Unique IDs de F3 (predicción, plan, ahorro estimado y festivo)
SENSOR_PREDICCION_CONSUMO = f"{DOMAIN}_prediccion_consumo"
SENSOR_PLAN = f"{DOMAIN}_plan"
SENSOR_AHORRO_ESTIMADO_HOY = f"{DOMAIN}_ahorro_estimado_hoy"
SWITCH_FESTIVO_HOY = f"{DOMAIN}_festivo_hoy"

# Unique IDs de F4 (control)
SWITCH_CONTROL_ACTIVO = f"{DOMAIN}_control_activo"
SENSOR_ESTADO_CONTROL = f"{DOMAIN}_estado_control"
NUMBER_PRECIO_MAX_COMPRA = f"{DOMAIN}_precio_max_compra"
NUMBER_PRECIO_MIN_VENTA = f"{DOMAIN}_precio_min_venta"
NUMBER_PRECIO_EXCEDENTES = f"{DOMAIN}_precio_excedentes"
NUMBER_MARGEN_ARBITRAJE = f"{DOMAIN}_margen_arbitraje"
NUMBER_SOC_MIN = f"{DOMAIN}_soc_min"
NUMBER_SOC_MAX = f"{DOMAIN}_soc_max"
NUMBER_POTENCIA_MAX_CARGA = f"{DOMAIN}_potencia_max_carga"
NUMBER_POTENCIA_MAX_DESCARGA = f"{DOMAIN}_potencia_max_descarga"
NUMBER_EFICIENCIA_ROUND_TRIP = f"{DOMAIN}_eficiencia_round_trip"

# Atributos
ATTR_MIN = "min"
ATTR_MAX = "max"
ATTR_MEDIANA = "mediana"
ATTR_FUENTE = "fuente"
ATTR_TS_ACTUALIZACION = "ts_actualizacion"

# Festivos nacionales España: tuplas (mes, día)
FESTIVOS_ESPANA = {
    (1, 1),   # Año Nuevo
    (1, 6),   # Día de Reyes
    (5, 1),   # Fiesta del Trabajo
    (8, 15),  # Asunción de la Virgen
    (10, 12), # Fiesta Nacional de España
    (11, 1),  # Todos los Santos
    (12, 6),  # Día de la Constitución
    (12, 8),  # Inmaculada Concepción
    (12, 25), # Navidad
}