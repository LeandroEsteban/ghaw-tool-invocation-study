# Metodología

## Diseño y preguntas

Estudio observacional de workflows públicos de GitHub Agentic Workflows. La unidad primaria fue el intento de ejecución, identificado por repositorio, workflow, run e intento de Actions. La unidad instrumental fue una invocación explícita atribuible al agente. Se distinguieron la conclusión técnica del intento, el desenlace de la invocación y el cumplimiento de la tarea. El cumplimiento de la tarea quedó sin evaluar.

- **RQ1.** ¿Qué herramientas invocan los agentes en GitHub Agentic Workflows, con qué frecuencia y qué patrones secuenciales de uso se observan en ejecuciones reales?
- **RQ2.** ¿Qué diferencias se observan en los patrones de invocación de herramientas entre ejecuciones de GitHub Agentic Workflows con conclusión técnica exitosa y fallida?

## Selección y adquisición

Se usó GHAW-H v0.1.2 como marco de adoptantes tempranos. Se cotejaron las rutas de los workflows compilados con los identificadores de GitHub Actions. Se cribaron 86 repositorios y se seleccionaron 25 con cobertura analítica. La ventana de creación comprendió del 1 de septiembre de 2026 a las 00:00 al 29 de noviembre de 2026 a las 23:00 UTC. El criterio temporal exigió que el intento estuviera completado al corte. La muestra combinó un lote principal, suplementos y un sondeo dirigido. Los intentos históricos del piloto se excluyeron de la ampliación. [Procedencia y criterio temporal](../data/metadata/provenance.json) · [Lotes de adquisición](../results/general/acquisition_batches.csv)

En el piloto, `gh run list` permitió identificar runs mediante `databaseId` y `gh run download` recuperó artefactos `agent`. En la ampliación, `gh api --method GET` se usó para enumerar runs, cruzar trabajos y metadatos por intento y recuperar por ID el ZIP del artefacto `agent`. Se registraron 10.300 ejecuciones enumeradas, 454 intentos de adquisición y 346 ZIP preservados. El índice enlaza cada artefacto con su intento y huella SHA-256. [Inventario de intentos](../data/processed/runs.csv) · [Índice de originales](../data/metadata/originals_index.csv) · [Conclusiones por cohorte](../results/general/conclusions_by_cohort.csv)

## Extracción y clasificación

En el perfil estructurado, el parser vinculó solicitudes del asistente, inicios y finalizaciones mediante `toolCallId` y cotejó la sesión con `events.jsonl`. En el perfil legado reconoció cabeceras explícitas de herramientas en `agent-stdio.log`. Los registros RPC y del gateway fueron evidencia auxiliar. Las invocaciones fallidas o con desenlace desconocido se conservaron cuando había evidencia de atribución. [Código del parser](../scripts/study_sources/avance4_session.py) · [Invocaciones extraídas](../data/processed/tool_invocations.csv)

La identidad se estableció por proveedor, tipo de interfaz y nombre. Los nombres enmascarados se recuperaron reproduciendo el SHA-256 a partir de la clave de interfaz observada. Se asignaron categorías funcionales a partir de esquemas conservados y referencias técnicas. Las categorías analíticas son `Retrieval`, `Processing/Execution`, `Modification` y `Control`. `Unclassified` identifica los casos con evidencia funcional insuficiente. [Identidades recuperadas](../data/metadata/identity_recovery.csv) · [Reglas funcionales](../data/metadata/functional_rules.csv)

## Frecuencias y transiciones

Para RQ1 se calcularon conteos y proporciones agrupadas, además de estimaciones con igual peso por intento y por repositorio. La diversidad es el número de herramientas distintas en cada intento. El análisis de secuencias exigió dos solicitudes consecutivas de una sola herramienta dentro del mismo intento y segmento. La primera debía finalizar antes de la solicitud siguiente. Se verificaron 701 pares en 61 intentos. La matriz normalizada divide el conteo de cada par por el total de pares que tienen el mismo origen. El orden entre solicitudes de varias herramientas se estudió por separado. [Frecuencias de RQ1](../results/rq1/frequencies/) · [Matrices de RQ1](../results/rq1/transitions/) · [Análisis de lotes](../results/rq1/sequences/batch_analysis.json)

## Comparación entre conclusiones técnicas

RQ2 requirió actividad instrumental observable y, para fallos, evidencia de que la conclusión fallida ocurrió después de iniciada la actividad instrumental. Se formaron estratos con el mismo repositorio, workflow, disparador, perfil instrumental y SHA del blob del lockfile en el commit ejecutado. Cada estrato incluyó ambas conclusiones. La cohorte reunió 16 éxitos y 10 fallos en 10 estratos. El análisis secuencial de RQ2 usó los seis estratos con pares verificables en ambas conclusiones. Se compararon distribuciones agrupadas y diferencias de medianas por estrato, calculadas como fallo menos éxito. [Comparabilidad de candidatos](../data/metadata/rq2_candidate_comparability.csv) · [Comparaciones](../results/rq2/comparisons/)

## Alcance e interpretación

La cobertura depende de la disponibilidad de los artefactos, el perfil de traza y el muestreo. Los contrastes se interpretan de forma descriptiva para los intentos observados. Se verificaron huellas, claves y consistencia de los conteos. La adjudicación humana independiente sigue pendiente. [Calidad por intento](../data/processed/data_quality.csv) · [Sensibilidad](../results/rq1/frequencies/sensitivity_overview.csv) · [Entorno de reproducción](environment.md)
