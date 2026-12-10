# Diseño y Especificación — `optimizador_bateria_omie`

**Custom component de Home Assistant** para optimizar carga/descarga de batería (inversor Deye vía datalogger Solarman) con precios del mercado eléctrico español en tramos de 15 minutos (OMIE) y predicción de consumo del hogar.

> **Estado del documento** (octubre 2026, v0.9.4). Este documento es la **fuente única de verdad** del proyecto.
>
> - **F1** — Precios: ✅ **implementada y en producción doméstica** (manifest 0.7.3).
> - **F2** — Telemetría: ✅ **completada** (manifest 0.8.10). Vía operativa: **`ha_entities`** (integración oficial Solarman). `solarman_modbus` queda preparado pero inactivo por limitación de hardware del datalogger.
> - **F3** — Predicción v1 + planificador greedy: ✅ **completada** (manifest 0.9.0): perfil estadístico del recorder + **Solcast como fuente preferente de FV** (perfil como fallback por día) + plan greedy en `dry_run` (sin escrituras).
> - **F4** — Control: ✅ **completada** (manifest **0.10.0**): `EjecutorControl` vía servicios `solarman.write_single_register`/`write_multiple_registers`/`read_holding_registers` con write-verify, rate limiter, watchdog, guard dinámico de 5,75 kW, bloqueo por fallo (103-106), activación gradual, fallback con notificación, `force_mode`/`release_manual`, 8 `number` calientes, `switch.control_activo` (voluntad persistente desde 0.15.4: auto-ON tras arranque) y auditoría JSONL.
> - **F5** a **F6** — 🚧 diseño, no implementadas.
>
> Cada apartado lleva la marca **✅ F1**, **✅ F2**, **✅ F3**, **🚧 Fn** según corresponda.

---

## 1. Visión general

El componente se ejecuta dentro de Home Assistant y, en su versión completa (F1–F6), hará lo siguiente:

1. **Obtener los precios del mercado diario OMIE con resolución de 15 minutos** (MTU15, operativo en España desde el 1 de octubre de 2025). ✅ F1
2. **Leer el estado del inversor Deye**: SOC, potencias de carga/descarga, consumo de casa, producción FV, **temperatura del inversor y de la batería**. ✅ F2 (vía entidades de la integración oficial Solarman; `solarman_modbus` preparado como alternativa).
3. **Predecir el consumo** con histórico (HA recorder + InfluxDB) + calendario + clima. ✅ F3 (capa 1: perfil estadístico; Solcast para FV) 🚧 F5 (ML + clima)
4. **Calcular un plan horario por tramos de 15 min** que prioriza el autoconsumo y aplica arbitraje. ✅ F3 (greedy en `dry_run`) 🚧 F5 (LP)
5. **Aplicar el plan escribiendo** en el inversor con salvaguardas (dry-run, write-verify, watchdog, fallback). ✅ F4 (vía servicios de Solarman; sin escrituras hasta `control_activo=on`).

Prioridad de estrategia: **autoconsumo + arbitraje cuando convenga**.

**Estado actual**:
- **F1 en producción**: precios OMIE, precio efectivo 2.0TD, clasificación por período tarifario y estadísticas en 5 sensores (se añadió `SensorPreciosEfectivosHoy` como curva completa).
- **F2 completada**: telemetría de 8 sensores (SOC, potencia, corriente, consumo, FV, temperatura inversor, temperatura batería, familia validada) leyendo de la integración Solarman vía `ha_entities`. La vía `solarman_modbus` está implementada y probada pero **no es operativa** con el datalogger actual.
- **F3 completada (0.9.0)**: predicción de consumo por perfil estadístico del recorder (p10/p50/p90 por tramo × tipo de día), previsión FV con **Solcast preferente** y fallback por día al perfil, planificador greedy en `dry_run` (sin escrituras), sensores `prediccion_consumo` / `plan` / `ahorro_estimado_hoy`, `switch.festivo_hoy`, servicio `regenerate_plan` y todos los parámetros editables por `reconfigure`. En **revisión manual de 1 semana** antes de F4.
- **F4 completada (0.10.0)**: `executor.py` escribe en los registros de control (210/211/230/232/217/218 del `registers.yaml`) vía los servicios `solarman.write_*` con write-verify por relectura (`read_holding_registers`), rate limiter (12/h), watchdog, guard dinámico de potencia contratada (95 %/100 %), bloqueo por fallo del inversor, modo gradual (solo CARGA_RED en valle), fallback con `persistent_notification`, auditoría JSONL en `config/optimizador_bateria_omie/`, servicios `force_mode`/`release_manual`, `switch.control_activo` (hasta 0.15.3 default OFF; desde 0.15.4 voluntad persistente), 8 `number` calientes y sensor diagnóstico `estado_control`. Deuda #5 (tarifa en `entry.data`) resuelta. **Primera activación real pendiente del usuario** (valle nocturno, observada contra la APP Solarman).
- **F4.5 (0.10.1) — auditoría de ahorro efectivo (anticipada de F5)**: `auditoria.py` (`AuditoriaAhorro`) acumula tramo a tramo (15 min, hora local) el coste real vs. coste sin batería con el precio efectivo 2.0TD; expone `sensor.*_ahorro_efectivo_hoy` con desglose (descarga/carga, red importada/exportada) y persiste en `hass.storage`. Simplificaciones: exportación neteada a precio de importación, potencia del tramo aproximada por la lectura de cierre, sin pérdidas de descarga. Además, `switch.festivo_hoy` ahora persiste el estado el mismo día, se auto-apaga al cambiar de día y con `festivo_manual=True` fuerza valle en el precio efectivo del plan.
- **0.10.2 — fuentes de precios y atributos**: fallback REData (dominio muerto) eliminado; nuevo fallback con la **web oficial de OMIE** (serie SSR day-ahead, €/MWh→€/kWh), garantizando los precios de mañana aunque la integración de plantilla no haya refrescado su sensor. Atributos de `plan` y `prediccion_consumo` compactados a los tramos pendientes (límite de 16 KB del recorder). Aviso de motivo en el plan cuando falta el día D+1, WARNING con la causa y fix de deprecación `device_registry.devices`.
- **0.11.0 — arbitraje con rentabilidad explícita**: `CARGA_RED` requiere look-ahead rentable contra el máximo de precio futuro del horizonte (`precio/η + margen`), lo que habilita la carga nocturna en inviernos caros que el umbral fijo (0,09 €/kWh) bloqueaba. `precio_max_compra` (default 0,5) y `precio_min_venta` (default 0,0) pasan a ser guardarraíles absolutos de seguridad, no criterios de negocio. **Ojo**: entradas existentes conservan sus valores almacenados; mover los `number` si se desea adoptar los nuevos defaults.
- **0.11.1 — venta disciplinada**: detectado en producción que el greedy vendía la batería al primer tramo que superaba `compra_mín/η + margen` (vacándola hasta `soc_min` en llano/noche y dejando la casa importando en punta) e incluso combinaba `CARGA_RED` + `VENTA_RED` en el mismo tramo (importar para verter). Correcciones: venta de batería solo en tramos **pico del horizonte** (precio ≥ máximo futuro, la energía vale más guardada si luego hay algo más caro) y exclusión mutua compra/venta por tramo.
- **0.12.2 — entry.data inmutable (HA 2026.x)**: activar `usar_planificador_lp` (o mover cualquier `number` caliente) levantaba `'mappingproxy' object does not support item assignment: HA convirtió `entry.data` en MappingProxyType. Las escrituras en caliente van ahora por `hass.config_entries.async_update_entry` (helper `escribir_parametro_caliente`, sin recarga de la integración). Además `ForecasterML.entrenar` excluye las filas sin lag7 (la imputación diluía los pesos del ridge; el caso drift del test lo destapó al cambiar la fecha).
- **0.12.3 — ConfigEntry.hass eliminado en HA 2026.11** (INFORME_switch_lp): la 0.12.2 accedia a hass via entry.hass, atributo interno eliminado del core, y switch.usar_planificador_lp y los numbers calientes fallaban con 'ConfigEntry' object has no attribute 'hass'. El helper recibe hass por argumento (entidades: self.hass de plataforma); test de regresion con entry SIN atributo hass. Auditoria de API interna: unica ocurrencia del patron.
- **0.11.2 — evento `optimizador_bateria_omie_sin_telemetria`**: `CoordinadorTelemetria` dispara un evento de HA en cada transición de disponibilidad (data `{"disponible", "motivo"}`; referencia = SOC), para automatizaciones de notificación móvil. La primera observación tras arranque no dispara (evita ruido en reinicios).
- **0.11.3 — activación atómica de `control_activo`**: detectado en la primera activación real: si la escritura de límites SOC (217/218) fallaba al encender el switch, la bandera ya estaba puesta a True → switch en ON con el estado congelado en `inactivo` y sin escribir nunca, sin error visible. Ahora la bandera solo se activa si la escritura tiene éxito; si falla, la activación se aborta quedando OFF con motivo en el sensor (`activación abortada: …`), ERROR en el log y el error relanzado a la UI.
- **0.11.4 — servicios de Solarman 25.x**: la primera activación real destapó que la integración Solarman renombró sus servicios (el bloqueo real era `not a valid option at 'register'` del servicio legado inexistente). `EscritorSolarman` detecta en caliente la generación instalada y usa la actual — `write_holding_register`, `write_multiple_holding_registers`, `read_multiple_holding_registers` con campo `count` y respuesta `{registro: valor}` — con fallback a los nombres legados (`write_single_register`, `write_multiple_registers`, `read_holding_registers` con `quantity`).
- **0.11.5 — escrituras siempre por FC 16**: segunda lección de la activación real: el datalogger Deye responde ACKNOWLEDGE (excepción Modbus 5, "long duration of time…") a la escritura individual FC 6, tal como avisa el services.yaml de Solarman. TODAS las escrituras (individuales incluidas) van por `write_multiple_holding_registers` con `values=[valor]`.
- **0.11.6 — SOC mínimo en caliente sincroniza el inversor**: detectado en la primera activación real: mover el `number` de SOC mínimo solo actualizaba `entry.data` y replanificaba, pero 217/218 no se reescribían hasta la siguiente activación (el README prometía "al activar o cambiar parámetros"). Ahora `number.soc_minimo` con `control_activo` ON invoca `EjecutorControl.async_actualizar_limites_soc()` (217/218 al instante, visible en la entidad Solarman `battery_shutdown_soc`); con OFF se aplazan a la activación (dry-run). **Decisión de diseño confirmada por el usuario (opción A): suelos acoplados** — el `soc_min` del planificador se escribe en el Shutdown SOC del inversor (217) en cada activación y cambio en caliente, garantizando que el corte físico del Deye coincide con el suelo del plan (corte por encima → planes no ejecutables; por debajo → descarga más profunda que la contemplada).
- **F5 (0.12.0) — ML + LP**: forecaster ML con **guardrail de adopción** — solo predice si su MAPE (holdout 70/30) mejora el perfil de F3, `festivo_hoy` cae al perfil; reentrenamiento diario (04:35) en executor job, persistencia en `config/`; sensor diagnóstico `forecast_quality`. Planner **LP** (PuLP 3.x + CBC) con el mismo contrato del greedy (executor y salvaguardas intactos), selector en caliente `switch.usar_planificador_lp` (default greedy) y fallback automático; modelo con balance de nodo, exclusividades por tramo, curtail solo de FV, D10 dura y guardarraíles absolutos. Auditoría refinada: energía por tramo con **media real de lecturas** y exportación con `factor de precio de excedentes` (number, default 1, nunca negativos). Clima AEMET opcional (weather para predicción, sensor de temperatura para entrenamiento, ambos por reconfigure). Dependencias: numpy y pulp <4.
- **0.12.1 — scikit-learn fuera, ridge en numpy puro**: el primer despliegue de F5 en el HA Yellow falló en carga (`Requirements ... not found: scikit-learn`): verificado empíricamente que **scikit-learn no publica wheels musl (Alpine) en ARM64 en ninguna versión**, así que es instalable imposible en HAOS. `ForecasterML` se reimplementó como **regresión ridge (forma cerrada, numpy)** con la misma interfaz, features, imputación por medias, banda por cuantiles de residuos, MAPE y guardrail — entrenamiento aún más ligero. Persistencia con pickle stdlib. numpy sí tiene wheels musl y PuLP es puro Python.
- **F5.3 (0.13.0) — estabilidad del plan y watchdog fiable** (respuestas al análisis de producción `docs/analisis_plan_optimizador_bateria_omie.md`: 87 transiciones/48 h, 57 % de permanencias ≤ 20 min, 10 apagones de plan/día): **bloque de compromiso** configurable (`number.*_bloque_minutos`, 15–120, default 60; D-F5.3.1) — el replan periódico solo se decide en límites de bloque alineados a medianoche y los replanes reactivos (precios, perfil, numbers, festivo) congelan el bloque en curso exportándolo del plan previo; solo `desviacion_soc` (D11) aplica inmediato; atributos `bloque_minutos` y `proximo_replan` en el sensor plan. **El gap de telemetría no derriba el plan** (D-F5.3.3): sin SOC con plan vigente, el plan se congela en vez de vaciarse a `sin_telemetria`. **Watchdog** con umbral a 4 × `intervalo_telemetria_s` (antes 2 ×), escrituras cortadas desde la primera observación obsoleta, estado `sin_telemetria` tras 2 evaluaciones consecutivas, **fallback solo tras 600 s** de caída continuada con carga activa (antes: al primer check), evento móvil `*_sin_telemetria` con debounce de 2 observaciones. **Estados legibles** (D-F5.3.4): `estado_de_control` distingue `gradual` (simulación del modo gradual, antes reportado como `dry_run`) de `dry_run` real, añade `sin_telemetria` y expone `modo_activacion` + `telemetria_fresca` como atributos. Histéresis económica y switching cost del LP diferidos hasta medir el efecto del bloque (D-F5.3.2).
- **0.14.2 — reconfigure "Unknown error occurred" con suelos acoplados**: detectado en producción al pasar de `gradual` a `completo`: el `soc_min` movido en caliente (number, 20) había alcanzado al `soc_recuperacion` (20) de la entrada, y la `vol.Invalid` lanzada manualmente fuera de voluptuous abortaba el flujo de reconfiguración — HA mostraba "Unknown error occurred" y **ningún cambio del formulario se guardaba** (ni `modo_activacion`). La validación pasa a **clampa** (`recuperación = max(recuperación, mínimo+1)`), la misma semántica que ya aplicaba el executor al escribir 217/218. Test de regresión con el caso real (20/20 + cambio de modo).
- **0.14.3 — livelock del write-verify (incidente 20-nov-2026)**: con la generación legada de la integración Solarman (`read_holding_registers`), `EscritorSolarman.leer()` llamaba con `{register, quantity}`: ese esquema **pasa la validación del servicio pero la llamada nunca retorna** — sin excepción, sin warning y sin auditoría. `_verificar()` colgado tras `escribir(210)` mataba el bucle en el primer registro (230/232 jamás se escribían) tras consumir la cuota: `escrituras_ultima_hora` clavado en 10 y todo lo demás "aplazado por rate limiter", con **cero `ejecutada: true` en la historia de la auditoría**. Fixes: **(A)** lectura pasa a `{address, count}` en ambas generaciones (verificado contra la instalación legada); **(B)** toda llamada se envuelve en `asyncio.wait_for` (15 s, `SERVICIO_TIMEOUT_S`): un cuelgue → `ErrorEscrituraSolarman` audible → verify "parcial" auditado (protege también activación atómica y fallback); **(C)** `try/except` en el bucle de escrituras: audit `verificado="error_escritura"` antes de relanzar; la cuota solo se consume tras éxito. Tests: esquemas de lectura A (dos generaciones) + timeout con auditoría "parcial" + error de escritura auditable + cuota intacta. **Corrección de diagnóstico**: la recomendación previa de habilitar el TOU propio del Deye era **incorrecta** — sus slots cargan desde red por sí solos hasta el SOC objetivo del slot y **no obedecen** al registro 232; el ToU propio debe permanecer **deshabilitado** para que gobierne el optimizador. Los registros de arranque de carga (228=4900, 229=30) fueron los bloqueadores físicos de la carga desde red (bypass manual en el valle del 20-nov); su gobernanza desde el executor queda como **F5.2**. Parche y evidencia: `docs/parche_verify_livelock.diff` y `docs/nota_parche_verify_livelock.md` (fuera del paquete HACS).
- **0.14.5 / F5.2 — saneo de puntos de arranque y cap de exportación (incidente 21-nov-2026)**: las cargas desde red no se materializaban aunque el plan pidiera CARGA_RED y el executor escribiera 210/230/232: el Deye combina los puntos de arranque como **AND** (voltaje de batería < 228 **Y** SOC < 229) y el push del datalogger tras reinicios de HA había derivado 228 a 4900 (49 V) — con el banco a ~52 V la carga quedaba congelada y la descarga suspendida. Fixes: **(a)** `registers.yaml` gana `arranque_carga_red_v` (228), `arranque_carga_red_soc` (229) y `max_exportacion_red` (245); **(b)** cada CARGA_RED ejecutable relee 228/229 y **solo reescribe si derivaron** del objetivo (configurable vía reconfigure; defaults no bloqueantes 6100/100), con **cooldown de 1 h por registro** (adenda: 229 rebota a 90 tras escribir 100 — audita `rearme_enfriamiento` y continúa sin abortar; si rebota en producción, bajar `arranque_carga_red_soc` a 90 en reconfigure); si los puntos no son asegurables (lectura/escritura caída) el tramo **aborta antes de armar 232=1** (auditado, cuota intacta, estado transitorio `arranque_bloqueado` reportado como `dry_run`); **(c)** VENTA_RED se recorta a la baja al límite real de exportación leído del 245 (caché 1 h; p. ej. plan 5193 W con 245=5000 → 97 A no 101). Las lecturas no consumen cuota; las reescrituras de rearme sí. Evidencia: `docs/f5_2/` (parche, nota y adenda, fuera del paquete HACS). Pendiente futuro: capar la venta planificada en `planner_lp`, detectar reactivación del ToU (probe 248-279), reevaluación periódica del guard D9 y saneo anti-push de 210/211/230/232.
- **0.15.0 / F6 — ToU como actuador + cobertura U1 (24-nov-2026)**: dos adendas del usuario (`docs/f6/`). **F6/A — el "Programa 1" del ToU como actuador real**: verificado en producción que 248 se auto-restaura a 1 por el firmware del inversor (nadie lo escribe; con el WAN del datalogger bloqueado y desenchufado seguía restaurándose) y que con 248=1 los amperajes solos (210/230/232) no mueven energía: la batería flota a 20-77 W salvo que el segmento de la **tabla 250-279** esté activo. El executor gana `_objetivos_tabla_tou`: cada tramo ejecutable programa su segmento en el punto 1 (CARGA_RED → flag 5 con SOC-stop = soc_stop_carga_default/soc_max; VENTA_RED → flag 4 con SOC-stop = soc_min y el cap 245 intacto) abarcando el **run completo** de tramos contiguos de su misma acción (la corriente fina la sigue modulando 230/211), y AUTOCONSUMO/MANTENER dejan la tabla vacía (float deseado, sin flags de venta residuales). Escritura en **bloques de 6 registros** (5 bloques, ≤16 satisfecho), **jamás 244-249** (249 = day-bits = venta autónoma), idempotencia por tabla, presupuesto propio `max_tablas_tou_hora` (default 2) y auditoría `tou_tabla` con verify de relectura en bloques ≤16; los fallos de verify alimentan el fallback como una escritura más. **Vigilante v2** (sustituye al previsto sobre 248): cada 15 min con control activo relee la tabla y, si derivó (la nube Solarman la pisó una vez: borrado 250-279 el 22-nov), la repara 1 vez/hora (audit `tou_tabla_reparada`); si no puede, notificación persistente + audit `tou_sin_segmento`. Receta D1 confirmada como default (CARGA → 230=corriente + 211=0) con `descarga_minima_backup_a` opcional (default 0) para respaldo ante corte nocturno si la calibración D1 lo permite. `actuador_tou` (default True) conserva por compatibilidad el esquema v0.14.x; el saneo F5.2 de 228/229 sigue delante de cada CARGA_RED. Calibraciones de usuario pendientes: D1 (combos 230/211 midiendo 190/191), D2 (micro-segmento 10 min), D3 (tabla vacía en día FV) y D4 (intrusismo de la nube; WAN bloqueado hasta entonces). **F6/B — cobertura U1**: check cada 30 min en el coordinador: si `SOC real (Wh) − (consumo p50 previsto − FV previsto) hasta el inicio del próximo tramo CARGA_RED del plan < margen` (default 20 % de la capacidad, `margen_cobertura_wh` configurable) → replan inmediato `cobertura_insuficiente` (añadido a `MOTIVOS_REPLAN_INMEDIATO`: bypassa el bloque congelado) con cooldown de 45 min y notificación persistente; **el planner sigue decidiendo por precio** (`precio_max_compra`), nunca se fuerza compra cara. Segunda barrera: **ritmo de consumo** real > `factor_ritmo_descarga` (default 1,3×) el previsto durante 2 muestreos → mismo replan (día frío de aerotermia sin esperar al umbral absoluto de SOC). **Bug 2 corregido**: el listener de replan por desviación de SOC se registraba sin verificar que la entidad exista — ahora se comprueba en el arranque, WARNING si falta y atributo `replan_soc_activo` en el sensor plan. Tests: tabla por acción y por run, idempotencia, presupuesto, 244-249 intocables, vigilante (reparación con cooldown y notificación), caso U1 emulado (requisito 4 de la adenda F6-F: SOC 15 % a las 09:00, consumo previsto 300 W, valle a las 14:00 → replan inmediato), ritmo con 2 muestras, sin déficit, cooldown, entidad muerta/inactiva del SOC, y defaults/rangos del schema.
- **0.15.1 — ceguera ante SOC congelado (incidente 24-nov-2026 ~17:15)**: el plan mostraba tramos con `soc_previsto 95 %` plano mientras la batería estaba al 60 % (SOC real): la replanificación por desviación de SOC (D11) no se disparó en todo el día pese a que el listener estaba vivo y la entidad correcta. Causa raíz: con el datalogger del Deye caído (caída de WiFi conocida), el sensor de SOC queda **congelado** — una entidad que no cambia de valor **no emite `state_changed`**, así que el detector primario por eventos enmudece; además `TelemetriaInversor.ts_actualizacion` sellaba con la hora del **sondeo** (`datetime.now()`), no la del dato, de modo que el watchdog veía telemetría "fresca" y todos los replans del día usaron el SOC ficticio del 95 %. Fixes: **(a)** `TelemetriaInversor` gana `soc_ts` (el `last_updated` real de la entidad; `None` si no se puede ver); **(b)** el check periódico de 30 min del coordinador gana el **respaldo por valor** de la desviación (D11): compara telemetría vs `soc_previsto` del tramo actual **sin depender de eventos** (cooldown 5 min; tras el replan el previsto converge y no repite) — congelado o listener muerto, el replan ocurre en ≤ 30 min desde que el dato existe; **(c)** WARNING audible de "SOC congelado" en el check periódico si la entidad lleva > 15 min sin actualizar; **(d)** atributo `soc_edad_min` en el sensor del plan. La caída masiva del SOC se corrigió sola al reconectarse el datalogger (el primer `state_changed` disparó el replan inmediato), pero hasta entonces el plan partía de ficción; con el respaldo, la ventana máxima de ficción es un ciclo del check. Tests: respaldo dispara `desviacion_soc` con entidad congelada + WARNING, cooldown respetado, sin desviación sin replan, `soc_ts` desde `last_updated` (y None sin entidad).
- **0.16.0 — guard proporcional + diagnóstico del listener de SOC + respaldo de 5 min** (incidente del 25-nov por la tarde): la carga del llano quedó a medias (66 % en vez del 95 % previsto a la entrada de punta) porque con la importación ya dentro de la banda de reducción la fórmula del guard daba margen negativo → 0 A → ping-pong 0 A / 5 kW tramo a tramo. **(a)** El guard ahora recorta proporcional al exceso sobre el 95 % (solo los amperios que sobran para volver a la banda); 232/habilitar se respeta. **(b)** El listener de replan por desviación (D11) seguía sin disparar pese a escucha registrada y telemetría `ha_entities` fresca: se instrumenta con contador `eventos_soc` (atributo del sensor plan y citado en el WARNING del respaldo) e INFO en el primer evento recibido — con SOC actualizándose y contador a 0 queda probado que la entidad no emite cambios de estado. **(c)** El respaldo por valor pasa de cada 30 min a cada 5 min con cooldown compartido listener+respaldo de 15 min: la reacción ante una desviación decae a ≤ 15 min aunque el listener muera, y una desviación persistente queda acotada a 4 replans/hora. **(d)** Vaciado de la tabla ToU exento de presupuesto: al terminar un run de VENTA/CARGA (AUTOCONSUMO/MANTENER) la tabla se limpia aunque `max_tablas_tou_hora` esté agotado — un segmento de venta caducado retenía la batería hasta el cambio de día (incidente 25-nov: punta consumió los 2/h con tou_fallo+tou_ok, el "aplazada" dejó el segmento muerto 19:30–21:45 en el inversor y a las 23:50 la casa importaba 2,8 kW con el 48 % en batería; a las 00:00, con el segmento en "ayer", volvió el autoconsumo).
- **0.16.1 — volt-stop del ToU configurable (pincho de D2)**: la carga se techa en ~70 % dos días seguros con soc_stop=95 y corrientes altas escritas (25 y 26-nov); el software es descartado (plan soc_previsto 95, tabla en vivo correcta). Sospechoso físico principal: el volt-stop 4900 (49,00 V) replicado de una tabla observada — una 16S LiFePO4 satura a ~53,5-54,5 V. Nueva opción `tou_vstop_v` por Reconfigurar (0 = default 4900): probar **5350** en el valle y comparar el SOC alcanzado. La APP Solarman no está accesible desde HA (WAN bloqueado, D4): la calibración va por lecturas directas (`solarman.read_holding_registers`) — barrir 160-249 buscando el 70 y leer la tabla 250-279 en vivo mientras carga.
- **0.16.2 — AUTOCONSUMO como segmento de descarga (semántica física del ToU)**: tres incidentes del 26-nov por la tarde revelan la regla del firmware: con 248=1, **la tabla ToU vacía NO autoconsume** — la batería flota y la casa importa aunque el plan diga AUTOCONSUMO (17:37 y 18:06 en punta con SOC 62 %: importando 0,4-3,97 kW a 0,44 €/kWh con la batería a flote). En cambio, con un segmento de descarga (flag 4) la batería sirve a la casa (17:20: tramo VENTA de 26 W con la batería cubriendo 838 W de casa y cero exportado) — y como los day-bits (249) siguen a 0, un segmento de descarga **no exporta**: solo autoconsume. Receta 0.16.2: AUTOCONSUMO/MANTENER arman su run con flag 4, potencia = potencia_max_descarga y soc_stop = soc_min (configurable `autoconsumo_descarga`, default ON; OFF = tabla vacía como en F6/A). Consecuencia pendiente de D4: la VENTA_RED solo sirve a la casa — la venta real a red exigirá day-bits 249, decisión explícita del usuario.
- **0.19.0 — cobertura garantizada de la punta de tarde (incidente 9-dic: punta 0,44-0,48 con batería al 66 % que tocó el 20 % a las 20:00)**: el llano previo no cargaba por el filtro de mediana y el arbitraje oportunista no reserva para lo caro. Nueva regla preferente (1.6), simétrica a la de madrugada: detecta el **bloque punta** del día (tramos con precio ≥ 90 % del máximo desde las 16:00, en efectivo; para HOY solo tramos futuros), calcula el **objetivo** = `clamp(soc_min + déficit previsto del bloque + margen_cobertura, suelo 50 %, soc_max)` y recarga en la ventana previa (``ventana_cobertura_punta_h``, default 6 h, 0 = desactivada) solo en los **tramos baratos** (precio ≤ mínimo de la ventana + 0,02), con **rescate de última hora** a cualquier precio bajo la tapa dura, ambos bajo el **filtro de rentabilidad** — cubrir la punta con batería cuesta `p/η_rt`, solo compensa si `p < precio_mín_bloque · η_rt`: en día plano la cobertura pierde η y no aplica (esto mantiene intactos los tests de precio constante de la 0.17.0 y evita infactibilidades en el LP). Casa-en-red durante el tramo de carga, histéresis del 2 % reutilizada, motivo «cobertura punta HH:MM: objetivo X %». El LP recibe la misma garantía como restricción ``soc[inicio_punta] ≥ objetivo`` con el pre-check de rentabilidad. Diseño: ``docs/PLAN_GARANTIA_TARDE.md``.
- **0.18.1 — proyección honesta: los tramos PASADOS de hoy no se replayan (incidente 8-dic, plan MANTENER al 99 % previsto con batería real al 43 %)**: el greedy replaneaba el día completo desde el SOC actual, incluidos los tramos ya transcurridos — el replay ficticio cargaba la batería en el valle barato de la madrugada pasada y con el FV del mediodía, llenaba la proyección hasta el tope y el ``room`` resultante en los tramos FUTUROS era 0: en un domingo todo-valle (barato todo el día) el plan publicaba MANTENER con SOC previsto 99 % mientras la batería real estaba al 43 % y no cargaba. Fix: para HOY real, los tramos anteriores al actual se publican planos (MANTENER, SOC = SOC real, ahorro 0) y el futuro se decide desde el SOC real; ``plan.motivos`` registra «N tramos pasados: proyección desde el SOC real». El LP tenía el mismo vicio (modelaba el día completo con el SOC actual en el tramo 0): los tramos pasados de hoy se congelan con restricciones (``imp = consumo``, sin carga/descarga/venta; la cadena de SOC queda plana y el excedente FV del pasado se curtaila por balance). Nota: el filtro de mediana del greedy sigue calculándose sobre el día completo (pasado incluido) — si un valle pasado arrastra la mediana hacia abajo, un tramo futuro ligeramente más caro puede quedar fuera del umbral de arbitraje; vigilar en producción y, si aparece, recalcular la mediana sobre los tramos futuros.
- **0.18.0 — paso B del forecast: temperatura por tramo, grados de calentamiento y apilamiento sobre el perfil (F5)**: con la métrica honesta (0.17.2) los números seguían malos (perfil 71 %, ML estandarizado aún peor 132 %, 8-dic) — los fallos se concentran en los tramos de alto consumo que la aerotermia dispara y que la media diaria de temperatura no veía. Features nuevas: ``temperatura_tramo`` (°C de ESE tramo — histórico del recorder por ``(fecha, tramo)`` y previsión del ``forecast_hourly`` de AEMET con fallback a la temperatura diaria replicada), ``grados_calentamiento`` = ``max(0, 16 − T)`` (linealiza frío→consumo), **``perfil_p50`` como feature de apilamiento** (el ridge parte del perfil y aprende solo las correcciones — típicamente garantiza ML ≥ perfil) y **lags de 1 y 2 días** (régimen reciente) junto a los 7/14/21/28. Los pickles llevan ``VERSION_MODELO`` = 2 y los de otra versión se descartan al cargar (perfil hasta el reentreno). Nota operativa: el techo de carga por red se movió del ~67 % al ~85-88 % con ``tou_vstop_v`` 5500 (madrugada del 8-dic); pendiente distinguir si la parada al 88 es el objetivo modulado o el nuevo vstop (mirar SOC previsto del tramo 07:45).
- **0.17.3 — nomenclatura de comportamiento del switch del planner**: «Usar planificador LP» pasa a «Coste mínimo (LP)» — ON = reparte la carga por los tramos más baratos (madrugada tardía pero completa), OFF = «carga temprana» del greedy (arranque 00:00). Nombres de comportamiento, no de estación: el patrón estacional (noches baratas en invierno, mediodías solares en verano) ya vive dentro de los precios y ambos motores reaccionan a él. Aparcado hasta la primavera: «garantía consciente del precio» — el suelo del objetivo de madrugada debería relajarse si la ventana nocturna no es barata en el contexto del día (verano: mediodía gratis).
- **0.17.2 — métrica honesta y ridge estandarizado en el forecast (MAPE 67 % perfil / 123 % ML, diagnóstico F5)**: la decisión de adopción ML↔perfil se tomaba con un MAPE de divisor ``max(|y|, 1 W)`` — los tramos nocturnos de consumo bajo (50-300 W) disparaban el porcentaje (un fallo de 60 W sobre 50 W reales era un 120 %) y con el consumo dominado por aerotermia (rango 300 W-3 kW) la métrica castigaba exactamente donde hay poca energía en juego. Fix A: divisor con suelo de **300 W** (``MAPE_DIVISOR_MIN_W``) en ``evaluar_mape`` y en el MAPE del perfil del holdout. Fix C: **z-score por columna** en entrenamiento y predicción — las features viven en escalas dispares (lags en W, armónicos ±1, temperatura ~10 °C) y una sola λ las regularizaba injustamente; los modelos previos (pickle sin ``desv``) se descartan al cargar y el perfil cubre hasta el reentrenamiento diario. Pendiente (paso B): temperatura **por tramo** desde AEMET como feature — la media diaria actual plancha la señal de la aerotermia. Verificado en Solarman (5-dic): el Programa 1 refleja fielmente la tabla ToU del optimizador; el techo de carga por red (~67 % con vstop 53,5 V) confirmado en la tarde del 4-dic (plan 99 % vs físico 67 %) — experimento: subir ``tou_vstop_v`` a 5500.
- **0.17.1 — suelo del 50 % en el objetivo modulado (madrugada del 4-dic al 20 % al alba)**: la garantía funcionó según el código (arranque a las 03:00 por diseño del LP activo, objetivo modulado bajo porque el pronóstico de la mañana era suave), pero el forecast tiene un MAPE del 67 % (perfil; el ML, rechazado, del 123 %) y la aerotermia real (~2,6 kW) superó de largo lo previsto: objetivo ~30-40 % y batería vacía a las 08:00. Fix: el objetivo efectivo ahora tiene **suelo del 50 %** (``SUELO_OBJETIVO_MADRUGADA_PCT``, nunca por encima del objetivo configurado): la modulación hacia abajo no puede dejar la madrugada corta aunque el pronóstico falle; con forecast fiable el suelo apenas actúa. Decisión de afinado paralela: motor **greedy** (arranque a las 00:00; el usuario apaga el switch del LP en HA — configuración, no código). Siguiente tarea: diagnóstico del forecast (MAPE 67/123 %).
- **0.17.0 — carga garantizada al amanecer, modulada por el pronóstico de la mañana (afinado del plan, incidente 3-dic)**: la madrugada del 3-dic la carga corrió 03:30-05:15 (solo el valle profundo por debajo de la mediana del greedy) y del 20 % la batería llegó solo al 64 % al alba — ni temprano ni completa. Nueva preferencia ``soc_objetivo_madrugada`` (default 95, 0 = desactivada) + ``fin_ventana_madrugada_h`` (default 8): en la ventana de madrugada, con ``precio_max_compra`` como tapa dura, el greedy carga a máxima potencia **desde el inicio de la ventana** (arranque temprano, margen máximo de completitud) hasta el objetivo **efectivo** = ``min(soc_objetivo, soc_min + déficit previsto 08:00-14:00 + margen_cobertura_wh)`` — el pronóstico de la mañana modula hacia abajo (día suave → menos carga; aerotermia → hasta el tope). Mantiene el piso hasta el fin de la ventana con **histéresis del 2 %** (sin ella, el AUTOCONSUMO nocturno — ~0,5 %/tramo — dispararía una re-carga en cada paso de descarga); durante un tramo de carga garantizada la casa sale de red (la descarga simultánea era ficción del balance). Para HOY la regla solo aplica a tramos futuros de una madrugada en curso (replan nocturno); para MAÑANA, a la ventana completa. El LP recibe la misma garantía como **restricción** ``soc ≥ objetivo`` al fin de la ventana de cada día y reparte la carga en los tramos más baratos que la cumplen. Pendiente de vigilancia: el techo físico del 70 % en carga por red sigue sin testear — si el objetivo se clava ahí, experimento con el registro 225.
- **0.16.11 — tope del slider `max_tablas_tou_hora` a 12**: el 6 heredado del 0.16.3 se quedaba corto para afinar en caliente ante tormentas de pushes del datalogger (afinado del plan, revisión de reconfigurar del 3-dic: el usuario quería 8 y el slider no pasaba de 6). Sin cambios de comportamiento: sigue con suelo efectivo de 4 (0.16.4) y el usuario decide.
- **0.16.10 — SOC plano ≠ dato muerto: heartbeat del consumo en la detección de congelado (64 avisos falsos del 1-dic 18:00→01:20)**: la batería llegó a su suelo (20 % = `soc_min`) a las ~20:23 y descansó — el **valor** del SOC no cambió en 5 h, y como HA no reescribe un estado idéntico, el `last_updated` de la entidad (nuestro `soc_ts`) quedó clavado aunque el datalogger sondeara cada 15 s. El detector de SOC congelado (0.15.1) confundía «valor plano» con «datalogger caído»: WARNING cada 5 min toda la noche y, peor, la puerta del replan (0.16.4/0.16.6) bloqueaba la replanificación por desviación durante horas con datos perfectamente vivos. Fix: la telemetría sella también el `last_updated` del **consumo de casa** (`heartbeat_ts`, magnitud que se mueve a cada sondeo) y la frescura se mide como `max(soc_ts, heartbeat_ts)`: heartbeat vivo + SOC plano = dato REAL (sin aviso, replan activo); todo muerto = aviso y bloqueo como antes. Sin consumo configurado se conserva el comportamiento anterior. Los 555 avisos del 30-nov fueron en su mayoría este mismo falso positivo (SOC lento en tramos VENTA/AUTOCONSUMO), no solo un datalogger inestable.
- **0.16.9 — fin de día en 23:55: el firmware clampa hora_fin a la rejilla de 5 min (fallbacks del 1-dic 20:45 y 00:00, causa REAL)**: la auditoría pedida para validar la 0.16.8 lo desmintió — el WARNING «aplicada 251=2359, leída 251=2355» muestra que no había tabla ajena ni escritura rechazada: **el firmware clampa `hora_fin` de 23:59 a 23:55** (rejilla de 5 min, como el clamp del 229 en 0.16.3). El último tramo del día (95) generaba `fin_min = 1440 → 1439` (23:59) y **cada** verify de un run que acababa a fin de día fallaba: 3 consecutivos → fallback, en ambas noches. Fix: el fin del run se recorta a 1435 (23:55) y la ventana manual (`hasta_manual`) se ajusta a la misma rejilla — el verify pasa y el segmento cubre hasta las 23:55 (los 4 min finales los toma el plan del día siguiente en su 00:00). La 0.16.8 queda como defensa frente a las derivas reales del datalogger (11 reparaciones del vigilante el 30-nov), pero NO era la causa de estos dos fallbacks.
- **0.16.8 — tabla pisada por externo no dispara fallback (desactivaciones del 1-dic 20:45 y 00:00)**: «FALLBACK: verify de tabla ToU fallido 3 veces consecutivas» con el lock de exclusión mutua (0.16.5) activo y sin dos escritores internos. Hipótesis confirmada por el patrón del 30-nov (11 «Vigilante ToU: la tabla derivó… reparando»): el datalogger hace **push de su propia tabla** (nube) entre nuestra escritura y la relectura de verify — el verify lee la tabla extranjera, marca «fallo» y a la tercera desactiva el control, perdiendo punta y valle. Fix: en `_escribir_tabla_tou`, un verify «fallo» donde lo leído **no coincide con la tabla previa aplicada** se clasifica como **pisada externa**: la escritura funcionó (un tercero escribió después), NO acumula `_fallos_consecutivos` (que existe para «no podemos escribir») y se deja la deriva al vigilante con un WARNING explícito («¿push del datalogger/nube?»). Solo la lectura de la tabla previa (escritura ignorada) sigue acumulando hacia el fallback. Diagnóstico pendiente del usuario: auditoría 20:40-20:46 y 23:55-00:02 del 1-dic + líneas WARNING «Verify fallido de la tabla ToU: aplicada…, leída…» para confirmar pisado externo vs escritura rechazada.
- **0.16.7 — AUTOCONSUMO fija el 211 (batería a flote con segmento vivo, incidente 1-dic 17:15-18:15)**: con la tabla ToU correcta en el inversor (lectura en vivo confirmada: flag 4, 17:15→18:15, soc_stop 20) y la batería al 43 %, la casa importaba 522 W con la batería a flote — y "se reactivó" sola al llegar el tramo VENTA de punta. Causa: la receta de amperajes de AUTOCONSUMO solo escribía 210/230/232 y **dejaba el 211 (corriente de descarga) heredado** — tras una CARGA_RED queda a 0 (receta D1) y con 211=0 el inversor no descarga aunque el segmento flag 4 esté vivo; el caso "funcional" del 26-nov era un tramo VENTA, que sí escribe 211. Fix: AUTOCONSUMO con `autoconsumo_descarga` ON fija 211 = corriente equivalente a `potencia_max_descarga` (coherente con la potencia del segmento ToU); con el respaldo OFF el 211 no se toca (float deseado). Pendiente de vigilancia: el episodio "plan sin telemetría" de la misma tarde (Solarman actualizaba pero la telemetría propia murió horas y revivió sola) — sin causa cerrada; si reaparece, verificar que las tres entidades configuradas (SOC, consumo casa, producción FV) existen y están disponibles.
- **0.16.6 — puerta del replan con datos rancios suavizada (plan caducado el 1-dic por la tarde)**: 16:24 con SOC real 45 %, el plan mostraba previsto 94 % (encadenado sobre la FV optimista de la mañana) y sin CARGA_RED para la punta — el bucle de replanificación por desviación llevaba horas sin actuar. Causa: la puerta del 0.16.4 usaba el umbral del AVISO (15 min) para bloquear el replan de desviación, y con un datalogger que tarda 16-26 min entre sondeos el respaldo quedaba bloqueado casi siempre. Fix: umbral propio `PUERTA_REPLAN_CONGELADO_S` = 45 min — solo un dato verdaderamente muerto bloquea el replan; el WARNING de congelado sigue a los 15 min; la tormenta de tablas que motivó la puerta original ya está mitigada por la idempotencia "equivalente en curso" (0.16.3), los segmentos caducados (0.16.4) y el presupuesto migrado a 4.
- **0.16.5 — exclusion mutua de escritura (fallback del 1-dic 01:00:05)**: «verify de tabla ToU fallido 3 veces consecutivas» y «4 veces consecutivas» logueados **en el mismo segundo** — la firma de dos escritores concurrentes: en el límite de tramo (minuto 00) disparan a la vez el callback del plan y el vigilante ToU, y sus escrituras Modbus (tabla 250-279 por bloques + relecturas de verify) se pisaban entre sí y al contador de fallos por partida doble. Fix: `asyncio.Lock` (`_bloqueo_escritura`) que serializa todo `async_aplicar_tramo` (ahora wrapper de `_aplicar_tramo_interno`) y la reparación del vigilante — un solo escritor en el datalogger, siempre. Con el fallback ya ejecutado, la reactivación manual limpia el estado (0.16.4).
- **0.16.4 — punta del 30-nov con la batería a flote: presupuesto heredado, segmento caducado, replans con datos ficticios y estado diagnóstico clavado**: con el plan pidiendo AUTOCONSUMO/VENTA en punta y SOC 71 %, la casa importaba 1,22 kW a 0,4638 €/kWh con la batería flotando. La auditoría mostró el segmento AUTOCONSUMO 18:00→18:15 **aplazado por presupuesto 4 veces** (la entrada guarda el default viejo `max_tablas_tou_hora: 2` en `entry.data` — los defaults nuevos no migran configuraciones existentes), el vigilante reparando a las 18:15 **hacia un objetivo ya caducado** (quemó la última cuota de la hora y dejó al inversor sin segmento vivo) y el VENTA 18:15→20:15 aplazado de nuevo. Detrás, una tormenta alimentada por un **datalogger muy inestable** (555 avisos de SOC congelado en la tarde, 11 derivas de la tabla ToU re-empujadas por el datalogger). Fixes: **(a)** suelo efectivo de 4 tablas/hora (`_max_tablas_tou`: las entradas con el 2 heredado quedan cubiertas; configurable hacia arriba en Reconfigurar); **(b)** `_tabla_tou_expirada`: ni el plan ni el vigilante escriben un segmento cuya hora_fin ya pasó; **(c)** SOC congelado **bloquea el replan de desviación** (replanificar con el SOC sellado no cambia el plan y cada recálculo quema presupuesto; al llegar dato fresco, el listener o el respaldo replanifican); **(d)** la reactivación manual del control **limpia el estado `fallback_bloqueado`** (quedaba clavado para siempre aunque el control ya escribía — sensor diagnóstico mentiroso). El usuario debe subir `max_tablas_tou_hora` en Reconfigurar (recomendado 8) y revisar la estabilidad WiFi del datalogger (raíz de congelados y re-pushes).
- **0.16.3 — idempotencia "equivalente en curso" de la tabla ToU + vigilante exento de presupuesto + adopción del clamp del 229 (incidente del valle 26/27-nov)**: la carga del valle no arrancó hasta las 04:01 con el plan pidiéndola desde ~03:00 y la batería terminó al 33 % (consumo real de ~4,5 kW de aerotermia vs predicción templada). Causa raíz en la auditoría: los replans reactivos (desviación de SOC cada 15 min + cobertura cada 45 min) regeneran el plan con el run CARGA arrancando en el tramo actual → `hora_inicio` se desplaza en cada recálculo → tabla "nueva" ≠ aplicada → el presupuesto `max_tablas_tou_hora` (2/h) se agotaba con reescrituras de ventanas equivalentes → las tablas del valle quedaban **aplazadas** hora tras hora y la tabla del inversor seguía caducada (tampoco el vigilante reparaba: sus FALLBACK cayeron en el mismo presupuesto). Fixes: **(a)** `_tabla_equivalente_en_curso`: si flag, potencia, vstop, soc_stop y hora_fin coinciden y AMBAS ventanas cubren el instante actual, la tabla no se reescribe ni gasta cuota (también en la comparación del vigilante: una deriva solo en hora_inicio con ventana vigente no es deriva); **(b)** el vigilante repara **exento de presupuesto** (su función es corregir la tabla real del inversor); **(c)** `max_tablas_tou_hora` default 2→4 (margen para cambios de acción legítimos); **(d)** el rebote del 229 (firmware clampa 100→90) se **adopta como objetivo efectivo de la sesión** tras el primer verify fallido con relectura estable — acaba el bucle de reescritura+verify-fallo cada hora y su ruido de auditoría (recomendado igualmente fijar `arranque_carga_red_soc` a 90 en Reconfigurar). El techo del 70 % de carga quedó **no concluyente** esa noche (la carga no se acercó): pendiente re-testear con el `tou_vstop_v` 5350 ya en la tabla (confirmado en vivo, 262=5350) y, si clava otra vez en 70, escribir el registro 225 (leído 4900, candidato a volt-stop global) tras validarlo.
- **0.15.4 — control activo persistente (auto-ON tras arranque)**: petición del usuario: el control debe estar activo tras cada reinicio y apagarlo debe ser manifiestamente voluntario. La voluntad del usuario se persiste en `entry.data` (`control_deseado`, default `True`): tras cada arranque el executor programa la auto-activación atómica (escribe los límites SOC 217/218 y solo entonces enciende la bandera, 0.11.3) con reintentos cada 5 min hasta 12 (la carrera de arranque con Solarman ya dejó activaciones caídas). El apagado manual persiste OFF —queda notificado con `persistent_notification` y sigue OFF tras cada reinicio hasta que el usuario reactive— y el **fallback clava también la voluntad**: un reinicio NO reactiva tras 3 fallos de verify; se mantiene la intervención humana (regla dura §1). El resto del aparato de salvaguardas de F4 queda intacto.
- **0.15.2 — planner LP realista (η física, cap de exportación y valor residual)**: el usuario detectó un plan sin sentido (VENTA_RED a punta con SOC 60, y una `CARGA_RED` suelta en plena punta entre dos ventas). Tres defectos físicos del modelo LP: **(a) la cadena de SOC no tenía pérdidas** — cargar y descargar era gratis al 100 %, así que el LP planificaba micro-ciclos en cualquier margen de precio > 0 (comprar a 0,4090 para revender a 0,4115: una pérdida real del 12 % con rt = 88 % que el modelo veía como ganancia); ahora el SOC absorbe η por dirección (√rt): cargar 1 kWh deja η kWh en batería y descargar consume 1/η del SOC — comprar-para-vender exige un margen ≈ 1/rt − 1 (~13,6 %) y el churn muere solo; el `soc_previsto` del plan también refleja las pérdidas (cargar 5 kW/15 min sube un 7,6 %, no el 8,1 % ficticio). **(b) La exportación no tenía tope físico** — planes de 6.182/6.661 W cuando el inversor corta a 5.000 W (registro 245, que el executor ya recortaba en la corriente): `exp ≤ potencia_max_descarga` en el modelo; el excedente FV por encima se curtaila como en la realidad. **(c) La SOC final del horizonte valía cero** — el LP vercía la batería hasta `soc_min` en los tramos finales por delantar el fin del horizonte, incluso a 0,13 €/kWh (visible en producción el 25-nov 10:15-13:30), en vez de guardar reserva; ahora se valora al máximo del horizonte con η de salida (límite superior prudente de su valor futuro) y el vertido barato desaparece. La venta de la punta NO desaparece (0,41 > η·máx): el arbitraje real se conserva.  **Endurecimiento pre-despliegue (mismo 0.15.2, diagnóstico del arranque del 24-nov 17:56)**: (a) PuLP resuelve ahora vía executor job — 4 avisos de "blocking call" del event loop en HA 2026.11, regla nº1 de AGENTS; (b) el atributo plan del sensor se compacta (7 campos redondeados, sin fecha/tramo/ahorro/insuficiente) y se corta a 78 tramos (~19,5 h, cubre el valle de mañana): vuelve bajo los 16 KB del recorder, que había dejado de guardar histórico del plan (35 advertencias); (c) la escucha del SOC se registra SIEMPRE con reevaluación perezosa — la carrera del arranque (Solarman aún sin entidades) volvió a matar el listener y fue el respaldo periódico quien rescató la replanificación a las 18:00. (d) Los avisos persistentes citaban un `entity_id` con prefijo fijo (`sensor.inversor_optimizador_...`) que ya no existe — el prefijo lo define el nombre del entry; ahora se resuelve del entity registry por `unique_id`. **Publica como 0.15.3 en el manifest**: con el número de versión congelado el Marketplace no ofrece builds intermedias como actualización (incidente 0.14.4 repetido — las advertencias PuLP seguían en producción con la 0.15.2 pre-endurecimiento). Tests: micro-margen sin ciclos de batería, η en el soc_previsto al cargar, exportación tapada a 5.000 W, y reserva mantenida con precios míseros al final.
- **F6 (0.13.1–0.14.1) — pulido: fiabilidad de precios, avisos, dashboard e informe**: **0.13.1** corrige el incidente de producción "precios ×1000" (fallback `omie_web` capturaba el array de OTRA gráfica cuando la serie real tenía negativos, y la caché quedaba en €/MWh tratados como €/kWh): regex anclado al marcador y tolerante a negativos + **sanity check** (media diaria fuera de `[−100, 400] €/MWh` → fuente descartada, nunca caché envenenada), con tests de los dos casos del incidente. **0.14.0**: avisos persistentes de datos (sin precios D+1 tras las 16:00 —idempotente, se retira al llegar—, cambio de fuente de forecast ML↔perfil, fallo de reentrenamiento una vez/día) y **dashboard** de 3 vistas como YAML (`docs/dashboard/`; requiere `apexcharts-card`/`mini-graph-card`). **0.14.1**: servicio **`resumen_diario`** con respuesta (ahorro estimado vs efectivo + desglose, tramos por acción, escrituras reales del día desde el JSONL de auditoría en día local, SOC y estado de control) para automatizaciones de informe móvil. Criterio de salida: 30 días sin intervención.

---

## 2. Contexto del sistema existente

| Elemento | Detalle |
|---|---|
| Plataforma | Home Assistant Yellow (HAOS), en uso desde ~2023 |
| Python / HA | Python **3.14**, Home Assistant **2026.10.1** |
| Inversor | **Deye SUN-6K-SG05LP1-EU-AM2-P** — híbrido monofásico, 6.000 W, PV máx. 7.800 W, batería 40–60 V, corriente máx. carga/descarga **0–135 A** |
| Batería | **Docan 51,2 V 300 Ah LiFePO4** — **15,36 kWh nominales**; 140 A recomendados, 135 A límite del inversor (≈ 6,9 kW) |
| Datalogger | Solarman serie **3178171873**, IP fija **192.168.1.76**, puerto 8899 |
| **Integración Solarman** | Instalada y operativa (v25.08.16) — publica **162 entidades** (`sensor.inversor_*`). Fuente de telemetría de F2 vía `ha_entities` y **fuente de escritura para F4**. |
| Históricos | **HA recorder** (reciente) + **InfluxDB** (anterior) — ambos intactos, disponibles para F3 |
| **Fuente de precios** | Integración oficial OMIE + plantilla `precios_omie.yaml` (§5.1) |
| Clima | Integración weather de HA (pendiente de confirmar en F5) |
| Tarifa | Indexada **2.0TD** con **5,75 kW contratados**; peajes y cargos en §5.6 |
| Remuneración excedentes | **Al mismo precio que la compra** (contrato con mayorista) |

**Limitación confirmada del datalogger** (F2): el datalogger serie `3178171873` **no expone Modbus TCP local**. Los puertos 8899 y 502 están cerrados al protocolo Modbus, aunque la IP responde a ping. La integración oficial Solarman usa un protocolo propietario que sí funciona, y es la vía que se usará tanto para leer (F2) como para escribir (F4).

---

## 3. Requisitos funcionales

### RF-01 — Precios OMIE a 15 minutos ✅ F1

- Precios del mercado diario español (MDA) con resolución de **15 minutos** para hoy y mañana, en €/kWh.
- Fuentes en cascada:
  1. **Sensores de plantilla** `sensor.omie_precios_de_es_{ayer,hoy,manana}`, creados con `omie.get_prices_for_date` (§5.1).
  2. **Web oficial de OMIE** (`www.omie.es/es/market-results/daily/daily-market/day-ahead-price?date=...&period=15&scope=daily`): la página incrusta en el HTML (SSR) la serie Highcharts «Precio marginal español» con los 96 precios en €/MWh (92/100 en DST). Fallback cuando la plantilla no tiene datos (p. ej. sensor de mañana sin refrescar tras la publicación D+1 ~13:45). El dominio REData anterior (`api.preciodelaluz.es`) desapareció y fue eliminado en 0.10.2.
- **Caché en disco** por día (`cache/YYYY-MM-DD.json`), validada a **92, 96 o 100 tramos** (días DST).
- **Refresco**: coordinador cada 15 min + triggers de la plantilla (13:35 y 00:05 CET) + arranque HA.
- **Expuesto**: precio del tramo actual, precio efectivo, clasificación por **período 2.0TD** (valle/llano/punta) y estadísticas (mín/máx/mediana) + curva completa de precios efectivos del día.

### RF-02 — Telemetría del inversor ✅ F2

- **Vía operativa: `ha_entities`** — lectura de las entidades que publica la integración oficial Solarman mediante `hass.states.get()`.
- **8 sensores publicados**:
  - `soc_bateria` (%)
  - `potencia_bateria` (W, **+descarga/−carga** — convención Deye)
  - `corriente_bateria` (A) — `None` en modo `ha_entities` (disponible cuando se active `solarman_modbus` o vía `entity_id_corriente_bateria`).
  - `consumo_casa` (W)
  - `produccion_fv` (W)
  - **`temperatura_inversor` (°C)** — usada por automatización del ventilador externo
  - **`temperatura_bateria` (°C)**
  - `familia_validada` (diagnóstico) — siempre `ninguna` en `ha_entities`
- **Refresco**: 30 s configurable (10–300 s).
- **Vía preparada: `solarman_modbus`** — implementada en `ClienteSolarman` con `pysolarmanv5`, `MapaRegistros` de dos familias (A/B), `probe_registers` con tolerancia ±2 %, plausibilidad y reset. **No operativa** hasta disponer de gateway RS485.
- **F2 es estrictamente de solo lectura**.

### RF-03 — Control de carga/descarga ✅ F4

- Servicios para ajustar corriente/potencia de carga y descarga, SOC objetivo, SOC mínimo, carga desde red y venta a red.
- **Mecanismo de escritura**: uso de los servicios de la integración oficial: generación 25.x (`write_holding_register` / `write_multiple_holding_registers` / `read_multiple_holding_registers` con campo `count`) con detección en caliente de los nombres legados (`write_single_register` / `write_multiple_registers` / `read_holding_registers` con `quantity`). La integración RENOMBRÓ sus servicios en 25.x; lo deprecado era el naming antiguo.
- **Mapa de registros configurable** en `registers.yaml` (nunca en código). `probe_registers` valida familia antes de permitir escrituras (en caso de usar `solarman_modbus`).
- Límite de seguridad: **máx N escrituras por hora** (default 12, configurable 1–48) + **write-verify** tras cada escritura (relectura a los `latencia_verify_s`, 3 s; 3 fallos consecutivos → fallback con valores seguros 232=0/230=0 + `persistent_notification` + reactivación solo manual). ✅ F4

### RF-04 — Compra/venta con parámetros ajustables ✅ F4 (guard) 🚧 F5 (LP)

- **Comprar** (cargar desde red) cuando el tramo sea barato en contexto (bajo la mediana del día) **y el ciclo compense contra el máximo de precios futuro del horizonte**: `p_descarga_futura_max ≥ p_compra / η_round_trip + margen` (0.11.0, look-ahead); por debajo del tope de seguridad absoluto `precio_max_compra` (default 0,5 €/kWh).
- **Vender** (verter a red) cuando el precio supere el piso de seguridad `precio_min_venta` (default 0; bloquea negativos), compense la eficiencia round-trip — `p_venta ≥ p_compra_efectiva / η_round_trip + margen` — **y el tramo sea un pico del horizonte** (`p_venta ≥ máximo de precios futuro`; 0.11.1) — si más adelante hay algo igual o más caro, la energía vale más guardada para autoconsumo. `CARGA_RED` y `VENTA_RED` son **excluyentes por tramo**: nunca se importa de red para verter a red. Venta al mismo precio que la compra (§5.6).
- **Restricción dura**: importación total (consumo + carga batería) ≤ **5,75 kW**.
- Todos los umbrales como entidades `number`/`switch` modificables sin reiniciar. ✅ F4: 8 `number` calientes + guard dinámico (importación vía registro 169 o cálculo derivado; > 95 % → reduce proporcional al exceso (0.16.0); ≥ 100 % → 0 A).

### RF-05 — Predicción de consumo ✅ F3 (capa 1) 🚧 F5 (ML)

- Predicción de consumo por tramos de 15 min para hoy + mañana.
- **Fuentes de histórico disponibles**:
  - **HA recorder**: datos recientes. ✅ **Usado en F3** (`historico.py` + `FuenteHistoricoRecorder`, ventana configurable 7–90 días, default 28).
  - **InfluxDB**: histórico completo — **TODO documentado**, no consultado en F3.
- Features del modelo: `tramo_dia`, `dia_semana`, `es_festivo`, `es_vacaciones`, `temperatura_media`, `irradiancia`, `consumo_mismo_tramo_{7,14,21,28}d`.
- Implementación por capas:
  1. **F3** ✅: perfil estadístico (mediana p50 por tramo × tipo de día con banda p10–p90; cascada tipo → opuesto → global → `None` sin inventar valores).
  2. **F5**: ML (Gradient Boosting / LightGBM con scikit-learn).
- **Previsión FV (F3)** ✅: **Solcast PV Forecast como fuente preferente** (`detailedForecast` de las entidades de hoy y mañana, mapeo 30→15 min por repetición, kWh/periodo → W) con **fallback por día al perfil estadístico**; fuente expuesta como atributo `fuente_fv`.

### RF-06 — Planificador y ejecutor ✅ F3 (greedy dry-run) 🚧 F4 (executor) / F5 (LP)

- Plan por tramos de 15 min: `AUTOCONSUMO` / `CARGA_RED` / `VENTA_RED` / `MANTENER`, potencia objetivo, SOC previsto, beneficio marginal estimado.
- **F3** ✅: planner greedy en `dry_run` (`planificador.py` + `coordinador_plan.py` + `sensor.plan` + `sensor.ahorro_estimado_hoy` + `switch.festivo_hoy` + servicio `regenerate_plan`). **Sin escrituras al inversor**.
- **F4** ✅: executor con write-verify, límite de escrituras, watchdog, guard y fallback (ver §5.11).
- **F5**: LP con PuLP/SciPy.

---

## 4. Arquitectura

### 4.1 Diagrama de componentes (F1 + F2 + F3+)

```mermaid
flowchart TD
  subgraph Fuentes
    OMIE["Integración OMIE + plantilla<br/>(omie_precios_de_es_*)"]
    OMIE_WEB["Web oficial OMIE (fallback)<br/>day-ahead SSR, €/MWh"]
    SOLAR_OFICIAL["Integración oficial Solarman<br/>(162 entidades, v25.08.16)"]
    SOLAR_MODBUS["Datalogger (Modbus TCP)<br/>no disponible, requiere gateway RS485"]
    HIST["Histórico: HA recorder + InfluxDB"]
    WEATHER["Clima / calendario (F5+)"]
  end
  subgraph Componente["optimizador_bateria_omie"]
    PRICE["ClienteOmie ✅ F1"]
    TARIFF["ModeloTarifa ✅ F1"]
    COORD["CoordinadorDatosOmie ✅ F1"]
    MAPA["MapaRegistros ✅ F2"]
    TELEM["ClienteSolarman ✅ F2<br/>(preparado, inactivo)"]
    CTEL["CoordinadorTelemetria ✅ F2<br/>(ha_entities operativo)"]
    PROBE["probe_registers ✅ F2<br/>(funcional, inactivo)"]
    FORECAST["ConsumptionForecaster ✅ F3<br/>(perfil + Solcast)"]
    PLANNER["Planner ✅ F3<br/>(greedy dry-run)"]
    EXECUTOR["Executor 🚧 F4<br/>(via servicios Solarman)"]
  end
  OMIE --> PRICE
  OMIE_WEB --> PRICE
  SOLAR_OFICIAL --> CTEL
  SOLAR_OFICIAL -.-> EXECUTOR
  SOLAR_MODBUS -.-> TELEM
  TELEM -.-> CTEL
  MAPA -.-> TELEM
  PROBE -.-> TELEM
  HIST --> FORECAST
  WEATHER --> FORECAST
  PRICE --> TARIFF
  PRICE --> COORD
  TARIFF --> PLANNER
  CTEL --> PLANNER
  FORECAST --> PLANNER
  PLANNER --> EXECUTOR
```

**Línea continua** = operativa. **Línea discontinua** = preparada/inactiva (gateway RS485) o en diseño (F4).

### 4.2 Ciclo de actualización de precios ✅ F1

```mermaid
sequenceDiagram
  participant T as Temporizador (cada 15 min)
  participant C as CoordinadorDatosOmie
  participant CL as ClienteOmie
  participant P as Plantilla OMIE (sensores)
  participant R as Web OMIE (fallback)
  participant Cache as cache/*.json
  participant E as Entidades (5 sensores)
  T->>C: _async_update_data
  C->>CL: obtener_precios_del_dia(hoy) / (manana)
  CL->>Cache: leer si existe y valida
  alt cache valida (92, 96 o 100 tramos)
    Cache-->>CL: list de ranuras
  else sin cache
    CL->>P: leer state.attributes["precios"]
    alt OMIE OK
      P-->>CL: 96 dicts {start, price}
    else OMIE sin datos
      CL->>R: GET api.preciodelaluz.es
      R-->>CL: precios
    end
    CL->>Cache: guardar
  end
  CL-->>C: list[Ranura]
  C->>C: precio_efectivo + clasificar_por_periodo + estadisticas
  C-->>E: coordinator.data = DatosOmie
  E->>E: native_value por sensor
```

### 4.3 Ciclo de telemetría ✅ F2

```mermaid
sequenceDiagram
  participant T as Temporizador (30 s, configurable)
  participant C as CoordinadorTelemetria
  participant HA as hass.states.get
  participant S as Solarman (integracion oficial)
  participant E as 8 sensores
  T->>C: _async_update_data
  alt telemetry_source == ha_entities (operativo)
    C->>HA: get 6 entity_id configurados
    HA->>S: consulta interna de estados
    HA-->>C: float o None (unknown/unavailable -> None)
    C-->>E: TelemetriaInversor con 8 magnitudes
  else telemetry_source == solarman_modbus (inactivo sin gateway)
    C->>C: gestor.async_cargar() -> familia
    alt sin familia validada
      C-->>E: UpdateFailed -> sensores unavailable
    else con familia
      C->>C: ClienteSolarman.leer_telemetria(familia)
    end
  end
```

### 4.4 Máquina de estados de la batería (F4+)

```mermaid
stateDiagram-v2
  [*] --> Autoconsumo
  Autoconsumo --> CargaRed : barato en contexto + ciclo rentable (look-ahead) y SOC < SOC_max
  Autoconsumo --> VentaRed : ciclo compensa + pico del horizonte (nunca con CargaRed) y SOC > SOC_min
  CargaRed --> Autoconsumo : fin de tramo barato o SOC_max alcanzado
  VentaRed --> Autoconsumo : fin de tramo caro o SOC_min alcanzado
  CargaRed --> Fallback : error de comunicacion
  VentaRed --> Fallback : error de comunicacion
  Fallback --> Autoconsumo : recuperacion / escritura de valores seguros
```

---

## 5. Módulos del componente

### 5.1 `ClienteOmie` ✅ F1

Fichero: `cliente_omie.py`.
- `obtener_precios_del_dia(fecha)`: Caché → OMIE (plantilla) → web oficial OMIE (SSR) → normalización.
- `limpiar_cache_antigua(dias)`: Borra `cache/*.json` con `mtime > dias * 86400`, en executor.
- **Caché válida** si tiene **92, 96 o 100 ranuras** (DST).
- **Zona horaria**: selección de sensor por **fecha local**.

### 5.2 `ClienteSolarman` y `CoordinadorTelemetria` ✅ F2

- `CoordinadorTelemetria`: ramifica según `telemetry_source`.
  - **`ha_entities`** (operativo): consulta `hass.states.get()` para los 6 `entity_id` configurados. Valores `unknown`/`unavailable` → `None`.
  - **`solarman_modbus`** (preparado): `UpdateFailed` antes de tocar Modbus si no hay familia validada.
- `MapaRegistros`: carga `registers.yaml` con override de usuario. Soporta `offset` (temperaturas), two's complement (`signed: true`) e `invertir_signo`.
- `GestorValidacion`: persistencia en `hass.storage.Store` (`optimizador_bateria_omie/probe.json`).

### 5.3 `registers.yaml` y familias Deye ⚠️ (preparado, inactivo)

**Estado**: el fichero existe, está validado por `MapaRegistros`, y el mapa de **familia estándar** está confirmado contra los manuales `Deye sunsynk modbus.pdf` y `Deye.Modbus.protocol.V118.pdf`.

**No se usa operativamente** para lectura porque el datalogger no expone Modbus TCP. Queda preparado para cuando se instale un gateway RS485. Sin embargo, los **registros de control** ya están mapeados para F4 (escritura vía servicios de Solarman).

Contenido del `registers.yaml` empaquetado:

```yaml
inverter: "deye-sun-6k-sg05lp1-am2"
block_size: 16
familias:
  estandar:
    probe:  { funcion: soc, addr: 184 }
    plausibility:
      soc:          [0, 100]
      potencia_bat: [-7000, 7000]
    telemetria:
      soc:                  { addr: 184, scale: 1,    unit: "%" }
      potencia_bat:         { addr: 190, scale: 1,    unit: "W",  signed: true, invertir_signo: false, signo_semantico: "+descarga/-carga" }
      corriente_bat:        { addr: 191, scale: 0.01, unit: "A",  signed: true }
      voltaje_bat:          { addr: 183, scale: 0.01, unit: "V" }
      temperatura_inversor: { addr: 90,  scale: 0.1,  unit: "°C", offset: 1000 }
      temperatura_bateria:  { addr: 182, scale: 0.1,  unit: "°C", offset: 1000 }
      consumo_casa:         { addr: 178, scale: 1,    unit: "W",  signed: true }
      produccion_fv:        { addr: 186, scale: 1,    unit: "W" }
    control:  # Usado por el Executor (F4) vía servicios de Solarman
      corriente_carga:    { addr: 210, min: 0, max: 135 }
      corriente_descarga: { addr: 211, min: 0, max: 135 }
      corriente_carga_red:{ addr: 230, min: 0, max: 135 }
      habilitar_carga_red:{ addr: 232, valores: [0, 1] }
      soc_minimo:         { addr: 217, min: 10, max: 100 }
      soc_recuperacion:   { addr: 218, min: 10, max: 100 }
```

### 5.4 `ConsumptionForecaster` ✅ F3

- **F3**: perfil estadístico de consumo (`historico.py` + `predictor_consumo.py`) + **Solcast PV Forecast como fuente preferente de producción FV** (con fallback por día al perfil estadístico si Solcast no está disponible o falla).
- **F5**: ML con scikit-learn.

### 5.5 `Planner` ✅ F3

- **F3**: greedy con reglas heurísticas en `dry_run`.
- **F5**: LP con PuLP/SciPy, restricción importación ≤ 5,75 kW.
- Sensor `ahorro_estimado_hoy` con `coste_sin_plan` vs `coste_con_plan`.

### 5.6 `ModeloTarifa` ✅ F1

- `ConfiguracionTarifa(potencia_contratada_kw=5.75, impuesto_electrico_pct=0.051127, iva_pct=0.21, aplicar_impuestos_precio=True)`.
- `PeriodoTarifa` (`es_punta`, `es_llano`, `es_valle` sobre hora local).
- `obtener_precio_efectivo(precio_spot, fecha_hora_utc)`.
- **Clasificación**: `clasificar_por_periodo` (período 2.0TD real). `clasificar_por_percentiles` queda como utilidad auxiliar para el planner (F3+).
- **Peajes/cargos/impuestos siguen hardcodeados** en `tarifa.py` — mover a `entry.data` es deuda #5 (F4).

### 5.7 `CoordinadorDatosOmie` ✅ F1

- `_async_update_data() -> DatosOmie`, `update_interval = 15 min`.
- `_buscar_ranura(ranuras, ahora)` en UTC, con fallback a `precios_manana` en la madrugada local.

### 5.8 `entidades.py` y `entidades_solarman.py` ✅ F1 + ✅ F2

**F1** (`entidades.py`): `SensorBase(CoordinatorEntity, SensorEntity)` + 5 sensores de precio.

**F2** (`entidades_solarman.py`): `SensorTelemetriaBase(CoordinatorEntity, SensorEntity)` + **8 sensores** (SOC, Potencia, Corriente, Consumo, FV, Temp. Inversor, Temp. Batería, Familia Validada).

### 5.9 `sensor.py` ✅ F1 + ✅ F2

- F1: crea `ClienteOmie` + `CoordinadorDatosOmie` + 5 entidades de precio.
- F2: lee `entry.data`, instancia `MapaRegistros` + `GestorValidacion` + `CoordinadorTelemetria`. Añade las 8 entidades de telemetría.

### 5.10 `config_flow.py` ✅ F1 + ✅ F2 + ✅ F3

- F1: 3 campos + `_abort_if_unique_id_configured()`.
- F2: campos nuevos (`ip`, `puerto`, `serie`, `telemetry_source`, `intervalo_telemetria_s`, 6 `entity_id`).
- F3: añade `switch.festivo_hoy`, servicio `regenerate_plan` y amplía `reconfigure`.

### 5.11 `Executor` ✅ F4

Fichero: `executor.py`.

**Mecanismo de escritura**: llamadas a los servicios de la integración oficial Solarman:
- Escrituras SIEMPRE vía bloque FC 16 (`write_multiple_holding_registers`), individuales incluidas: el Deye rechaza la FC 6 con ACKNOWLEDGE (0.11.5).
- `solarman.write_multiple_holding_registers` (o legado `write_multiple_registers`) para bloques contiguos.
- **`solarman.write_multiple_holding_registers` está deprecado y no se usará.**

**Flujo**:
1. El planificador (F3) emite un plan con acciones (`AUTOCONSUMO`, `CARGA_RED`, `VENTA_RED`).
2. El Executor traduce cada acción a valores concretos de los registros 210, 211, 230, 232.
3. Si `dry_run=True` (por defecto), solo loguea las escrituras. No las ejecuta.
4. Si `dry_run=False`, invoca el servicio de Solarman y espera **3 segundos** (latencia observada).
5. Relee el registro escrito vía `hass.states.get` (o vía el propio servicio si expone lectura) para verificar el cambio.
6. Si el `write-verify` falla 3 veces consecutivas (valor leído ≠ escrito; los errores de relectura cuentan como verify "parcial" y no suman), activa `fallback`: escribe los valores seguros (232=0, 230=0 del YAML, sin pasar por el rate limiter), apaga `control_activo` automáticamente, emite `persistent_notification` y exige reactivación manual.

**Implementación real (F4)**: `EscritorSolarman` aísla el payload de los servicios de Solarman (25.x: `write_holding_register` / `write_multiple_holding_registers` / `read_multiple_holding_registers`; legados detectados en caliente) (device configurado o resolución automática del primer device de la integración). `EjecutorControl` traduce cada acción a registros: 210 = corriente equivalente a `potencia_max_carga` (constante entre tramos, nunca la corriente del tramo para no estrangular la carga solar), 230/232 solo carga desde red, 211 solo en VENTA_RED; conversión W→A con `voltaje_bateria_nominal` (51,2 V) y recorte SIEMPRE a los límites del YAML (0–135 A). Al activar se escriben 217/218 con `soc_recuperacion > soc_min`. `modo_activacion` gradual (default): solo CARGA_RED en valle 2.0TD se ejecuta; el resto se simula y se audita. Watchdog (telemetría > 2× intervalo o plan ausente → no escribir; carga activa → fallback). Bloqueo por fallo (entity_ids_fallo, Deye 103-106 ≠ 0). Auditoría JSONL append-only en `config/optimizador_bateria_omie/auditoria_escrituras.jsonl` con `{ts, tramo, accion, registros, ejecutada, verificado, latencia, motivo, guard}`.

**Entidad habilitadora**: `switch.optimizador_bateria_omie_control_activo`. Por defecto en `off`. Hasta que el usuario lo active, ninguna escritura real (todo se traduce, loguea y audita con `ejecutada: false`).

**Límite de escrituras**: máximo 12/hora (1–48 configurable), ventana deslizante; superado → aplazado al siguiente tramo con WARNING.

---

## 6. Entidades y servicios de Home Assistant

### 6.1 Entidades F1 ✅

| Entidad | Estado | Atributos |
|---|---|---|
| `precio_actual` | Precio del tramo (€/kWh) | `fuente` |
| `precio_efectivo` | Precio con impuestos | — |
| `precio_clasificacion` | `valle` / `llano` / `punta` | — |
| `precio_estadisticas` | Mediana del día | `min`, `max`, `mediana`, `fuente` |
| `precios_efectivos_hoy` | Mediana + curva completa | `precios_ordenados` |

### 6.2 Entidades F2 ✅

8 sensores listados en §5.8. En modo `ha_entities`, todos publican datos excepto `corriente_bateria` (si no se configura su `entity_id`) y `familia_validada` (siempre `ninguna`).

### 6.3 Entidades F3 ✅ y planificadas 🚧 F4–F5

| Entidad | Tipo | Fase |
|---|---|---|
| `sensor.*_prediccion_consumo` | W + curva p10/p50/p90 | ✅ F3 |
| `sensor.*_plan` | acción y potencia del tramo actual | ✅ F3 |
| `sensor.*_ahorro_estimado_hoy` | € ahorrados estimados | ✅ F3 |
| `switch.*_festivo_hoy` | marca manual festivo/vacaciones | ✅ F3 |
| `sensor.*_ahorro_efectivo_hoy` | € ahorrados reales (auditoría, con desglose) | ✅ 0.10.1 |
| `sensor.*_forecast_quality` | MAPE del backtest (ML vs perfil, guardrail) | ✅ F5 (0.12.0) |
| `switch.*_usar_planificador_lp` | planner LP en caliente (default greedy) | ✅ F5 (0.12.0) |
| `number.*_precio_excedentes` | factor 0–1 de valoración de excedentes (auditoría) | ✅ F5 (0.12.0) |
| `number.*_bloque_minutos` | minutos de bloque de compromiso del plan (15–120, default 60): el replan periódico solo se decide en límites de bloque; `desviacion_soc` aplica inmediato | ✅ F5.3 (0.13.0) |
| `switch.*_control_activo` | habilita escritura (0.15.4: ON persistente tras arranque salvo apagado voluntario/fallback) | ✅ F4 |
| `number.*_precio_max_compra` | tope de seguridad de compra (0–1 €/kWh, default 0,5); el negocio lo decide la rentabilidad del ciclo | ✅ F4 |
| `number.*_precio_min_venta` | piso de seguridad de vertido (default 0; bloquea negativos); la venta de batería la guarda el margen | ✅ F4 |
| `number.*_margen_arbitraje` | margen mínimo | ✅ F4 |
| `number.*_soc_min` / `_soc_max` | límites SOC | ✅ F4 |
| `number.*_potencia_max_carga` / `_descarga` | límites potencia | ✅ F4 |
| `number.*_eficiencia_round_trip` | 70–95 % | ✅ F4 |
| `sensor.*_estado_control` | inactivo/dry_run/gradual/sin_telemetria/activo/fallback_bloqueado (diagnóstico; estados gradual y sin_telemetria en 0.13.0) | ✅ F4+F5.3 |

### 6.4 Servicios

**F2 ✅ — `optimizador_bateria_omie.probe_registers`**: funcional, inactivo en `ha_entities`.

**F3 ✅ — `optimizador_bateria_omie.regenerate_plan`**: fuerza un recálculo del plan (sin argumentos).

**F4 ✅ — `force_mode(mode, until)` / `release_manual`**: el modo manual respeta TODAS las salvaguardas y expira solo en `until` (ISO 8601 futuro); `release_manual` lo libera inmediatamente.

---

## 7. Parámetros ajustables

### 7.1 Config flow actual ✅ F1 + ✅ F2 + ✅ F3

| Parámetro | Tipo | Default | Valores |
|---|---|---|---|
| `fuente_prioritaria` | selección | `omie` | `omie` (fallback web OMIE automático) |
| `usar_cache` | bool | `true` | — |
| `dias_cache` | int | `7` | 1–30 |
| `telemetry_source` | selección | **`ha_entities`** | `ha_entities`, `solarman_modbus` |
| `ip` / `puerto` / `serie` | str/int | datalogger | editables |
| `intervalo_telemetria_s` | int | `30` | 10–300 |
| `entity_id_soc_bateria` … `entity_id_temp_bateria` | str | vacío | solo con `ha_entities` |
| `ventana_historico_dias` | int | `28` | 7–90 |
| `festivos_locales` | lista | vacío | "MM-DD" |

### 7.2 Modelo de tarifa ✅ F1 (hardcodeado)

Peajes, cargos, impuestos y potencia contratada en `entry.data` (`ConfiguracionTarifa.desde_entry`, defaults = valores confirmados 2.0TD). ✅ **Deuda #5 resuelta en F4**; la entrada de producción no cambia de comportamiento.

---

## 8. Fases de implementación

| Fase | Alcance | Estado | Criterio de salida |
|---|---|---|---|
| **F1 — Precios** | `ClienteOmie` + `ModeloTarifa` + `CoordinadorDatosOmie` + 5 sensores + config flow | ✅ **completada** (0.7.3) | Precios coinciden con OMIE; clasificación 2.0TD correcta; precio efectivo validado |
| **F2 — Telemetría** | `ClienteSolarman` (preparado) + `MapaRegistros` + `registers.yaml` + `CoordinadorTelemetria` (`ha_entities` operativo) + `probe_registers` + **8 sensores** | ✅ **completada** (0.8.10) | SOC, potencia y temperaturas operativos; convención Deye confirmada; automatización del ventilador funcionando |
| **F3 — Predicción v1 + Planner greedy** | `historico.py` + `predictor_consumo.py` (perfil + Solcast) + `planificador.py` (greedy) + `coordinador_plan.py` + 3 sensores + `switch.festivo_hoy` + servicio `regenerate_plan` | ✅ **completada** (0.9.0) | Plan diario plausible 1 semana en `dry_run` (revisión manual en curso) |
| **F4 — Control** | `executor.py` (`EscritorSolarman` + `EjecutorControl`) con write-verify, rate limiter, watchdog, guard dinámico, bloqueo por fallo, gradual, fallback, auditoría JSONL, `force_mode`/`release_manual`, `switch.control_activo` + 8 `number` + `sensor.estado_control`; deuda #5 resuelta | ✅ **completada** (0.10.0) | 1 semana sin errores con `control_activo=on` en gradual; solo carga en valle; escrituras verificadas contra la APP; **primera activación real pendiente del usuario** |
| **F4.5 — Auditoría de ahorro (anticipada de F5)** | `auditoria.py` (`AuditoriaAhorro`) + `sensor.ahorro_efectivo_hoy` + festivo persistente con auto-off diario | ✅ **completada** (0.10.1) | Ahorro real del día visible y coherente con la tarifa efectiva; simplificaciones documentadas |
| **F5 — ML + LP** | Forecaster ML + LP + banda p90 + reentrenamiento + refinado de la auditoría (precio de excedentes, perfil real por tramo) | ✅ **implementada** (0.12.0) | MAPE < 20 %; ahorro real medible — **observación del usuario en curso**; entidades: `forecast_quality`, `usar_planificador_lp`, `number precio_excedentes`, clima AEMET opcional |
| **F6 — Pulido** | Dashboard, notificaciones, informes | 🚧 pendiente | 30 días sin intervención |

---

## 9. Seguridad y resiliencia

### 9.1 Principios no negociables

- `dry_run` por defecto `true` (F4+): plan publicado pero nunca escrito hasta validación explícita.
- **Write-verify**: relectura tras cada escritura (espera 3 s); 3 fallos consecutivos → `fallback` + bloqueo hasta intervención.
- **Nunca permitir**: SOC < límite de descarga, corrientes > límites del `registers.yaml`, escrituras con alarma/fault.
- **Guard de potencia contratada**: importación ≤ 5,75 kW; si supera 95 %, reducir corriente de carga.
- **Sin datos → no inventar**: si no hay precios, plan con lo disponible; si no hay telemetría, sensores `unavailable`.
- **Auditoría inmutable** (JSONL) de planes, escrituras y errores.

### 9.2 Aplicación en F1, F2 y F3

- **F1**: Coordinador sin escrituras; `UpdateFailed` si todas las fuentes fallan; caché validada.
- **F2**: Lectura pasiva en `ha_entities`; sin escrituras en `ClienteSolarman`.
- **F3**: Planificador en `dry_run`; sin escrituras al inversor.

---

## 10. Pruebas

### 10.1 F1 ✅ (62 tests en verde)

- `test_normalizar_a_15min.py`, `test_cliente_omie.py`, `test_tarifa.py`, `test_coordinador.py`.

### 10.2 F2 ✅ (implementados)

- `tests/fake_inversor.py` — `InversorFake` con `connect()`/`disconnect()`.
- `tests/test_mapa_registros.py` — YAML válido/inválido, override, `offset`, `invertir_signo`.
- `tests/test_solarman_client.py` — familia por parámetro, troceado ≤16, backoff, signed.
- `tests/test_telemetria.py` — `ha_entities`, `UpdateFailed` sin familia.
- `tests/test_probe_registers.py` — tolerancia ±2 %, plausibilidad, reset.
- `tests/test_mantenimiento.py` — limpieza de caché.

### 10.3 F3 ✅ (implementados)

- `test_planificador.py`: escenarios valle/punta, precio negativo, SOC 0/50/100, venta deshabilitada.
- `test_predictor_consumo.py`: dataset sintético, backtesting con seed fija.

### 10.4 F4 ✅ (implementados)

- `test_executor.py`: traducción de registros (direcciones del YAML), dry-run, gradual/completo, límites, write-verify OK/fallo/parcial, fallback, rate limiter, watchdog, guard 95 %/100 %, bloqueo por fallo, auditoría JSONL.
- `test_force_mode.py`: aplicación inmediata, expiración solo en `until`, release manual, validaciones, salvaguardas respetadas.
- `test_entidades_control.py`: switch, 8 numbers calientes con recálculo, sensor de estado, params del entry.
- `test_tarifa_entry_data.py`: deuda #5.

---

## 11. Estructura del repositorio (post-F3)

```
optimizador-bateria-omie/
├── custom_components/
│   └── optimizador_bateria_omie/
│       ├── __init__.py              # setup entry + job caché + servicios
│       ├── manifest.json            # versión 0.9.4
│       ├── const.py                 # DOMAIN, defaults, CONF_*, unique_ids
│       ├── config_flow.py           # ConfigFlow + reconfigure
│       ├── cliente_omie.py          # F1 + deuda #1, #2
│       ├── tarifa.py                # F1 (hardcoded)
│       ├── coordinador.py           # F1 + log deuda #7
│       ├── entidades.py             # F1: SensorBase + 5 sensores
│       ├── entidades_solarman.py    # F2: SensorTelemetriaBase + 8 sensores
│       ├── sensor.py                # setup de plataforma (F1 + F2 + F3)
│       ├── mapa_registros.py        # F2 (soporta offset)
│       ├── solarman_client.py       # F2 (preparado, inactivo)
│       ├── telemetria.py            # F2: TelemetriaInversor + GestorValidacion + CoordinadorTelemetria
│       ├── historico.py             # F3: FuenteHistoricoRecorder
│       ├── predictor_consumo.py     # F3: perfil + Solcast
│       ├── planificador.py          # F3: greedy
│       ├── coordinador_plan.py      # F3: coordinator del plan
│       ├── entidades_plan.py        # F3: plan y ahorro + 0.10.1: festivo persistente, ahorro efectivo
│       ├── auditoria.py             # 0.10.1: AuditoriaAhorro (ahorro real del día)
│       ├── executor.py              # F4: EscritorSolarman + EjecutorControl
│       ├── entidades_control.py     # F4: switch.control_activo, 8 numbers, sensor estado
│       ├── number.py                # F4: plataforma number
│       ├── switch.py                # F3+F4: switch.festivo_hoy, switch.control_activo
│       ├── services.py              # F2+F3+F4: probe, regenerate_plan, force_mode, release_manual
│       ├── services.yaml            # F2 + F3
│       ├── strings.json             # JSON puro (sin comentarios)
│       ├── translations/
│       │   └── es.json              # JSON puro
│       ├── registers.yaml           # F2 (familia estándar)
│       ├── cache/                   # runtime
│       └── tests/
│           └── (F1 + F2 + F3)
├── hacs.json
├── README.md
├── SPEC.md                          # este documento
├── PLAN_F2V1.3.md / PLAN_F3.md / PLAN_F4.md   # planes cerrados
└── RESULTADO_F2.md / RESULTADO_F3.md / RESULTADO_F4.md   # resultados de fase
```

**`manifest.json` final**:

```json
{
  "domain": "optimizador_bateria_omie",
  "name": "Optimizador Batería OMIE",
  "documentation": "https://github.com/acarrilloa/optimizador-bateria-omie",
  "issue_tracker": "https://github.com/acarrilloa/optimizador-bateria-omie/issues",
  "codeowners": ["@acarrilloa"],
  "config_flow": true,
  "version": "0.10.0",
  "requirements": ["pysolarmanv5>=3.0.6,<4.0.0"],
  "dependencies": ["omie", "recorder"],
  "iot_class": "local_polling",
  "homeassistant": "2026.10.1",
  "license": "MIT"
}
```

**Paquetes**: solo `pysolarmanv5`. **NO** `voluptuous` ni `PyYAML` (vienen con HA Core).

**Ficheros futuros** (F5+): `executor.py` ya existe (F4); F5 añadirá el forecaster ML y el LP sobre los módulos existentes.

---

## 12. Datos pendientes y deuda técnica

### 12.1 Confirmados

- Inversor Deye SUN-6K-SG05LP1-EU-AM2-P.
- Batería Docan 51,2 V 300 Ah (15,36 kWh).
- Datalogger Solarman serie 3178171873 (Modbus TCP **no disponible**).
- Tarifa 2.0TD con 5,75 kW contratados.
- Remuneración simétrica.
- Fines de semana y festivos nacionales → **valle**.
- **Convención Deye `+descarga/−carga`** verificada empíricamente.
- **Telemetría vía `ha_entities` operativa**.
- **Históricos**: HA recorder + InfluxDB intactos.
- **Automatización del ventilador** basada en `sensor.optimizador_bateria_omie_temperatura_inversor` funcionando.
- **Mecanismo de escritura F4**: ✅ **RESUELTO**. Se usarán los servicios `solarman.write_multiple_registers` / `solarman.write_single_register` de la integración oficial. **No requiere gateway RS485.**

### 12.2 Pendientes de confirmar / bloqueos

1. **Entidad de clima** — F5 (el perfil F3 no usa clima).
2. **Previsión FV** — ✅ **Solcast PV Forecast confirmada** e integrada en F3.
3. **Endpoint OMIE a 15 min** — condición para deuda #3.

### 12.3 Deuda técnica

| # | Elemento | Fase | Estado |
|---|---|---|---|
| 1 | Limpieza de caché (`dias_cache`) | F2 | ✅ **resuelta** |
| 2 | Backoff/timeout fallback (REData; eliminado en 0.10.2 por dominio muerto) | F2 | ✅ **resuelta** |
| 3 | Cliente directo `api.omie.es` (15 min) | F2 (opcional) | 🚧 condicionada |
| 4 | `OptionsFlow` | ~~F3~~ → **absorbida por `reconfigure` en F2** | ✅ **resuelta** |
| 5 | Mover tarifa a `entry.data` | F4 | ✅ **resuelta** — `ConfiguracionTarifa.desde_entry` con defaults confirmados; `potencia_contratada` (W) única fuente |
| 6 | Suite de tests F1 en CI | F2 | ✅ F1 + F2 + F3 en verde |
| 7 | Log de ciclos con `tramos mañana` | F2 | ✅ **resuelta** |
| 8 | Limpieza manual de entidades `_2` | Manual | pendiente (usuario) |
| 9 | **Activar `solarman_modbus` cuando haya gateway RS485** | **F5/F6** (opcional) | 🚧 bloqueada por hardware |
| 10 | **Publicar `corriente_bateria` en `ha_entities`** | F3 | ✅ **resuelta** — el usuario confirmó `sensor.inversor_battery_current`; editable por `reconfigure` |

---

## 13. Fuentes y referencias

- **OMIE** — https://www.omie.es. Nota *go-live MTU15* (1 oct 2025).
- **Web oficial de OMIE** — `www.omie.es` (day-ahead, serie SSR en €/MWh; fallback desde 0.10.2).
- **pysolarmanv5** — https://pysolarmanv5.readthedocs.io (v3.0.6+).
- **Manuales Deye**:
  - `Deye sunsynk modbus.pdf`.
  - `Deye.Modbus.protocol.V118.pdf` (registros de control 210-232).
- **Home Assistant Developer Docs** — `DataUpdateCoordinator`, `CoordinatorEntity`, `SensorEntity`, `ConfigFlow`, `hass.storage`, `SupportsResponse`.
- **Tarifa 2.0TD (BOE)**.
- **Elfin EW11 / USR-TCP232-410s** — gateways RS485→TCP (opcional para F5/F6).