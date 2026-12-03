# PLAN — Carga garantizada al amanecer + LP (0.17.0)

**Objetivo**: la batería debe llegar cada madrugada al SOC objetivo (95 %)
cargada desde la red dentro de la ventana nocturna, con arranque
temprano. Hoy el greedy solo carga donde su filtro «precio < mediana»
ve ganancia marginal: el 3-dic cargó 03:30–05:15 (valle profundo de
0,22 €/kWh) y del 20 % solo llegó al 64 % — ni temprano ni completa.

**Decisiones del usuario** (3-dic): ambas estrategias; objetivo 95 %.

## Diseño

### 1. Nuevos parámetros (const.py + config_flow + translations)

- `soc_objetivo_madrugada` (int 0–100, **default 95**; 0 = desactivado):
  SOC que la batería debe alcanzar dentro de la ventana.
- `fin_ventana_madrugada_h` (int 0–12, **default 8**): hora local de fin
  de la ventana de carga garantizada (2.0TD: valle 00:00–08:00
  laborables; fines de semana todo el día es barato y la ventana sigue
  siendo válida).

Los defaults aplican sin reconfigurar (lección 0.16.4: los defaults
nuevos no migran entradas existentes, pero `entry.data.get` con default
sí cubre a esta instalación).

### 2. Greedy (planificador.py)

Regla preferente en el bucle, ANTES del arbitraje (2/3):

> Si `soc_objetivo_madrugada > 0` Y el tramo pertenece a una ventana de
> madrugada (hora de inicio < `fin_ventana_madrugada_h`) Y
> `precio <= precio_max_compra` (tapa de seguridad, dura) Y
> `permitir_carga_red` Y SOC proyectado < objetivo →
> `carga_red = potencia_carga_red_max(consumo)`, acción `CARGA_RED`.

- **Cronológica desde el inicio de la ventana** (00:00): arranque
  temprano y margen máximo de completitud si el guard recorta potencia
  (8 h de ventana para ~3 h de carga a 5 kW).
- **Mantiene el piso hasta el fin de la ventana** con histéresis del
  2 % (``HISTERESIS_MADRUGADA_PCT``): el AUTOCONSUMO nocturno roe
  ~0,5 %/tramo; sin holgura la garantía re-cargaría en cada paso de
  descarga (oscilación carga/descarga con pérdida de η, detectada en
  los tests).
- **Durante un tramo de carga garantizada la casa sale de red**:
  la descarga simultánea del autoconsumo era una ficción del balance
  (la batería no puede cargar y descargar a la vez; receta D1).
- Al llegar al objetivo la regla cede y vuelve el comportamiento
  normal (el resto de la madrugada puede seguir operando el arbitraje).
- La ventana aplica a cada día del horizonte (hoy si el plan se
  construye de madrugada, y siempre mañana).

### 3. LP (planner_lp.py)

Restricción por día del horizonte: `soc[índice_fin_ventana + 1] >=
soc_objetivo_madrugada`, solo para días cuyo fin de ventana está en el
futuro del horizonte. El LP elige los tramos más baratos que cumplen
la garantía (carga más tarde que el greedy pero a menor coste); el
greedy garantiza con el margen máximo. Ambos cumplen el objetivo, cada
uno según su filosofía.

### 4. Sin cambios en el executor

Los tramos `CARGA_RED` se ejecutan igual; el run largo de madrugada
(00:00→~03:00) es UNA tabla ToU (hora_inicio 0, hora_fin 300, potencia
máxima del run, soc_stop = soc_max 95, flag 5): una escritura, sin
presión de presupuesto.

## Archivos

| Archivo | Cambio |
|---|---|
| `const.py` | 2 claves CONF + 2 defaults |
| `planificador.py` | `ParametrosPlanner` + regla preferente greedy |
| `planner_lp.py` | restricción de SOC objetivo por día |
| `config_flow.py` | 2 sliders (0–100 y 0–12) |
| `translations/es.json` | etiquetas |
| `tests/test_planificador.py` | greedy: carga desde 00:00 aunque el precio supere la mediana; para en el objetivo; respeta `precio_max_compra`; 0 = desactivado |
| `tests/` (LP) | la restricción fuerza carga suficiente antes del fin de ventana con valle tardío |
| `SPEC.md` | changelog + diseño resumido |
| `manifest.json`, `README.md` | 0.17.0 |

## Riesgos y consideraciones

1. **Coste de la garantía (greedy)**: cargar 00:00–03:00 a ~0,26 €/kWh
   en vez de 03:30–06:00 a ~0,22 cuesta ~0,3–0,5 €/noche. Es el precio
   de la preferencia elegida; el LP lo minimiza al elegir los tramos
   más baratos que aún cumplen.
2. **Techo físico del 70 % PENDIENTE**: sigue sin testearse si la carga
   por red se techa en 70 % con vstop 5350 (la noche del 3-dic llegó a
   64 % por decisión del plan, no del techo). Si el techo existe, el
   objetivo de 95 % clavará en 70 → primera noche lo sabremos; si
   clava, siguiente paso: experimento con el registro 225.
3. **FV del día siguiente**: con la batería llena al amanecer, la FV
   del mediodía llenará el margen restante (95→100 % real) o se
   venderá; posible refinamiento futuro: relajar el objetivo si la FV
   prevista de mañana excede el margen (no en v1).
4. **Precio > `precio_max_compra` en la ventana**: la garantía se
   suspende en ese tramo (tapa dura); nunca compra cara.
5. **Replans reactivos**: la regla se re-evalúa con el SOC real en
   cada replan; una carga interrumpida retoma desde el SOC real.

## Verificación

`./.venv/Scripts/python.exe -m pytest -q` (481 + nuevos) y
`./.venv/Scripts/python.exe -m ruff check .` en verde. No se empuja
sin «empuja». Tras desplegar: primera madrugada de observación — SOC al
alba, tabla ToU escrita (auditoría) y comportamiento del techo 70 %.
