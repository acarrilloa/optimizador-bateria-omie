# PLAN — Cobertura garantizada de la punta de tarde (0.19.0)

**Objetivo**: la batería debe llegar al arranque de la punta de tarde con
SOC suficiente para afrontar todo el bloque caro sin comprar a precio
punta. Ayer (9-dic) la punta de 18:00-21:00 (0,44-0,48 €/kWh) encontró
la batería al 66 %: tocó el suelo (20 %) hacia las 20:00 y el tramo
20:00-22:00 salió entero de red cara. El llano previo (0,24-0,26) no
cargó por el filtro de mediana (la mediana del día queda ~0,26-0,30 y
el llano es marginal). El arbitraje oportunista no reserva; hay que
garantizar.

**Simetría con 0.17.0**: la garantía de madrugada asegura el arranque
del día; esta asegura la parte más cara del día. Mismos patrones:
regla preferente antes del arbitraje, objetivo modulado por el
pronóstico, suelo del 50 %, histéresis del 2 %, tapa dura de
`precio_max_compra`, casa-en-red durante el tramo de carga.

## Diseño

### 1. Nuevo parámetro (const.py + config_flow + translations)

- `ventana_cobertura_punta_h` (int 0-12, **default 6**; **0 =
  desactivada**): horas antes del arranque de la punta en las que la
  garantía puede recargar. Con default 6 y una punta típica a las
  18:00, la ventana abre a las 12:00 (llano+FV del mediodía).

Solo un parámetro nuevo — la detección de la punta y los umbrales son
constantes, no knobs:

- `FRACCION_PRECIO_PUNTA = 0.90`: tramo «de punta» si su precio ≥
  90 % del máximo del día (en efectivo, no OMIE).
- `HORA_INICIO_BUSQUEDA_PUNTA = 16`: la punta se busca a partir de las
  16:00 (la de madrugada ya la cubre su propia garantía).
- `SUELO_OBJETIVO_PUNTA_PCT = 50.0`: suelo del objetivo (lección
  0.17.1: el pronóstico puede fallar a la baja).
- `MARGEN_TOPE_VENTANA_EUR = 0.02`: margen sobre el precio mínimo de la
  ventana que define el tope de la carga «barata».

### 2. Detección del bloque punta (helper en planificador.py)

`_bloque_punta(precios, primer_tramo)` → `(inicio, fin)` o `None`:

- Rango de búsqueda: tramos del día desde `max(16·4, primer_tramo)`
  hasta el fin del día. Para HOY, `primer_tramo = tramo_actual_hoy`
  (la punta pasada no interesa — lección 0.18.1); para MAÑANA, 0.
- `max_precio` = máximo del rango; si el rango está vacío → `None`.
- Bloque punta = tramos con `precio >= 0.90 · max_precio`; el bloque
  es el intervalo `[primero, último]` de esos tramos.

### 3. Objetivo modulado (helper `soc_objetivo_punta_efectivo`)

Simétrico al de madrugada, con el bloque punta como ventana de
necesidad:

- `necesidad_wh` = Σ `max(0, consumo_p50 − fv_p50) · 0.25 h` sobre los
  tramos **del bloque punta**.
- `objetivo = clamp(soc_min + 100·(necesidad + margen_cobertura) /
  capacidad, suelo_50, soc_max)` — sin tope configurable de usuario:
  el tope es `soc_max` (la necesidad de la punta manda; el usuario
  regula por `margen_cobertura_wh`).
- Invierno con aerotermia (déficit 4-5 kW × 3-6 h > 15 kWh) → objetivo
  = `soc_max`; día suave → módula hacia abajo, nunca bajo 50.

### 4. Regla preferente (1.6) en el bucle del greedy

> Si `ventana_cobertura_punta_h > 0` Y el tramo está en la ventana
> `[inicio_punta − ventana_h, inicio_punta)` Y `permitir_carga_red` Y
> `precio <= precio_max_compra` Y SOC proyectado <
> `objetivo − histéresis_2 %` Y **`precio <= tope_ventana`** →
> `carga_red = potencia_carga_red_max(consumo)`, `descarga_auto = 0`
> (casa sale de red), acción `CARGA_RED`.

**`tope_ventana` = precio mínimo de la ventana + 0,02 €/kWh**: la
carga garantizada solo dispara en los tramos baratos de la ventana,
no desde su inicio — el 9-dic habría esperado al llano de 15:00
(0,24) en vez de cargar a 0,31. Esto evita el «cronológico ciego» de
la madrugada (allí aceptable: el valle nocturno es plano).

**Filtro de rentabilidad** (añadido en la implementación): cubrir la
punta con batería cargada a `p` cuesta `p/η_rt` por kWh servido —
solo compensa si `p < precio_mín_bloque · η_rt`. En un día de precios
planos la cobertura pierde η y **no aplica** (la garantía tampoco
tapa con el objetivo; sin tramos rentables en la ventana el objetivo
pasa a `None` y no se publica motivo). En el LP este pre-check evita
además infactibilidades cuando el guardarraíl de precio bloquea toda
la carga de la ventana.

**Rescate de última hora**: si el tramo está en la última hora antes
de la punta y aún `soc < objetivo − histéresis`, la carga dispara a
cualquier precio dentro de la tapa dura (`precio_max_compra`) y del
filtro de rentabilidad: mejor 0,31 garantizado que una punta a 0,48
descubierta.

Al pasar el plan a `motivos`: «cobertura punta HH:MM: objetivo X %».

### 5. LP (planner_lp.py)

Restricción por día del horizonte:
`soc[offsets[d] + inicio_punta] >= objetivo` — igual que la de
madrugada; el solver reparte la carga en los tramos más baratos de la
ventana por sí solo (no necesita tope_ventana ni rescate).

### 6. Interacciones verificadas en diseño

- **Con la garantía de madrugada**: ventanas disjuntas (la de
  madrugada 00:00-08:00, esta abre a las ≥10:00). Si la madrugada
  dejó la batería llena y el FV del mediodía la mantiene arriba, la
  regla no dispara (`soc >= objetivo`): costo cero.
- **Con el arbitraje (2/3)**: la regla 1.6 va antes y marca
  `carga_red > 0`; el arbitraje no duplica. La venta (3) nunca
  coexiste con `CARGA_RED` (0.11.1).
- **Con días planos (fin de semana todo-valle)**: la punta relativa
  existe igual (máx ~0,30 vs valle ~0,22); la garantía cubre el
  bloque caro del día — deseable.
- **Executor**: sin cambios — `CARGA_RED` ya está implementado.

## Archivos a tocar

| Archivo | Cambio |
|---|---|
| `const.py` | 1 CONF/DEFAULT + 4 constantes |
| `planificador.py` | helpers `_bloque_punta`, `soc_objetivo_punta_efectivo`, regla 1.6, motivo |
| `planner_lp.py` | restricción de cobertura por día |
| `config_flow.py` | opción en reconfigure |
| `translations/es.json` + `strings.json` | etiqueta del campo |
| `tests/test_planificador.py` | clase `TestCoberturaPunta0190`: detección, carga en el llano barato (no a 0,31), rescate de última hora, tapa `precio_max_compra`, suelo 50, `ventana=0` desactiva, MAÑANA también, HOY sin tramos pasados |
| `tests/test_planner_lp.py` | restricción LP |
| `tests/test_config_flow.py` | nuevo campo |
| `manifest.json`, `README.md`, `SPEC.md` | versión 0.19.0 |

## Riesgos

1. **Sobre-asignación con FV del mediodía**: si el pronóstico de FV
   subestima y el mediodía real llena la batería, la regla no dispara
   (guard de SOC) — sin costo. Si sobreestima, el rescate de última
   hora cubre.
2. **Pronóstico de consumo erróneo a la baja** (lección 0.17.1): el
   suelo del 50 % mantiene un mínimo de cobertura.
3. **Detección frágil con picos de un solo tramo**: un pico aislado
   (un tramo caro) hace bloque de un tramo y déficit pequeño →
   objetivo bajo → sin garantía real. Aceptado de momento: el
   patrón del usuario es un bloque de punta de horas, no picos.
4. **Tope de ventana con precios planos**: ventana toda al mismo
   precio → `tope = precio + 0,02` dispara en toda la ventana:
   cronológico clásico, comportamiento correcto.

## Verificación

`./.venv/Scripts/python.exe -m pytest -q` (496 + nuevos) y
`-m ruff check .` en verde. Reproducción del 9-dic como test: precios
valle madrugada + llano 0,24-0,26 + punta 0,48, plan a las 12:00 →
`CARGA_RED` desde 15:00 hasta objetivo ≥ 85 %, sin carga a 0,31.
