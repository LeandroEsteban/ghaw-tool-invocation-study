# Diccionario de datos

## Formatos y claves

Los CSV usan UTF-8, coma como separador y punto decimal. Conviene importar los identificadores de GitHub y los SHA como texto para preservar su precisión. Un campo vacío indica un valor ausente o no aplicable. En los conteos por intento, `zero_verified_screen` distingue un cero verificado de una ejecución con cobertura insuficiente.

- `run_key` identifica un intento con `repository:workflow_id:run_id:run_attempt`. `workflow_key` usa el repositorio y el ID del workflow, o su ruta de catálogo cuando el ID está ausente.
- `invocation_id` identifica una invocación. `from_id` y `to_id` enlazan dos invocaciones con el mismo `run_key` y segmento.
- `tool` es la clave técnica que se conserva para unir tablas. `tool_name` muestra el nombre recuperado y `canonical` identifica la interfaz como proveedor, tipo y nombre. `category_original` conserva la clasificación previa y `category` contiene la aplicada al análisis.

## Datos procesados

| Archivo | Unidad y campos principales |
| --- | --- |
| [repositories.csv](../data/processed/repositories.csv) | Repositorio seleccionado. Orden del catálogo, alcance y cobertura. |
| [workflows.csv](../data/processed/workflows.csv) | Workflow. Ruta, ID, motor y cobertura. `listing_reached_1000` señala un posible truncamiento del listado. |
| [runs.csv](../data/processed/runs.csv) | Intento de adquisición. Conclusión técnica, origen, artefacto, cobertura y pertenencia a las cohortes. `rq1`, `rq1_order`, `rq2` y `rq2_order` indican inclusión. |
| [tool_invocations.csv](../data/processed/tool_invocations.csv) | Invocación observable, incluida la evidencia diagnóstica. `request_line`, `line` y `complete_line` localizan solicitud, inicio y finalización cuando existen. `record_order` es el orden en la traza, `segment` la división intrasesión y `batch_size` el tamaño de la solicitud. |
| [tool_transitions.csv](../data/processed/tool_transitions.csv) | Par de invocaciones. `basis` identifica la evidencia de orden y `order_verified` señala los pares comprobados. La inclusión analítica requiere la marca de cohorte en `runs.csv`. |
| [tool_classification.csv](../data/processed/tool_classification.csv) | Herramienta. Nombre, procedencia, categoría, conteos por cohorte, evidencia y estado de revisión. |
| [excluded_runs.csv](../data/processed/excluded_runs.csv) | Intento enumerado que quedó fuera de una o ambas preguntas. Incluye razones de exclusión y verificaciones de comparabilidad. |
| [failure_classification.csv](../data/processed/failure_classification.csv) | Intento con conclusión `failure`. Causa observada, etapa y localizador de evidencia. |
| [data_quality.csv](../data/processed/data_quality.csv) | Intento. Estado del artefacto, cobertura, verificación de integridad e indicadores de revisión. |

`conclusion` corresponde al intento de Actions. `invocation_outcome` corresponde a la llamada observada. `task_outcome` registra que el cumplimiento de la tarea del agente quedó sin evaluar.

## Metadatos

| Archivo | Contenido |
| --- | --- |
| [provenance.json](../data/metadata/provenance.json) | Revisión y atribución del catálogo, ventana temporal, huellas de fuentes y alcance. |
| [originals_index.csv](../data/metadata/originals_index.csv) | Identificadores, tamaños, huellas y rutas relativas al almacén de custodia. |
| [artifact_member_inventory.csv](../data/metadata/artifact_member_inventory.csv) | Presencia de miembros del ZIP y conteos de registros del gateway y RPC. Los conteos de infraestructura tienen una unidad distinta de las invocaciones atribuibles. |
| [trace_version_inventory.csv](../data/metadata/trace_version_inventory.csv) | Versiones observadas del motor, sesión, firewall y CLI cuando estuvieron disponibles. |
| [identity_recovery.csv](../data/metadata/identity_recovery.csv) | Correspondencia de claves con nombres y localizadores de traza, catálogo MCP y esquemas. |
| [functional_rules.csv](../data/metadata/functional_rules.csv) | Reglas por identidad canónica, categoría propuesta, descripción y fuente de evidencia. |
| [tool_definition_lockfiles.csv](../data/metadata/tool_definition_lockfiles.csv) | Registro de dos consultas puntuales de lockfiles y sus hashes. |
| [request_batches.csv](../data/metadata/request_batches.csv) | Solicitud estructurada de una o más herramientas, miembros y tamaño. |
| [ordered_batch_boundaries.csv](../data/metadata/ordered_batch_boundaries.csv) | Límite comprobado entre dos solicitudes consecutivas. |
| [temporal_links_within_batch.csv](../data/metadata/temporal_links_within_batch.csv) | Relaciones de finalización antes del inicio dentro de un lote. En este corpus solo se conserva el encabezado. |
| [shell_purpose_restricted.csv](../data/metadata/shell_purpose_restricted.csv) | Subconjunto con evidencia suficiente para evaluar el propósito de comandos de shell. |
| [rq2_evidence.csv](../data/metadata/rq2_evidence.csv) | Enlaces entre un éxito y un fallo dentro del mismo estrato. Un intento puede aparecer en varios enlaces y cuenta una vez en el análisis. |
| [rq2_candidate_comparability.csv](../data/metadata/rq2_candidate_comparability.csv) | Candidatos de RQ2 y existencia de una conclusión opuesta antes y después de exigir igualdad de configuración. |
| [historical_extraction_control.csv](../data/metadata/historical_extraction_control.csv) | Controles de extracción de la etapa previa para la reconstrucción histórica. |
| [pilot_run_ids.json](../data/metadata/pilot_run_ids.json) | IDs de los intentos del piloto para excluirlos de la ampliación. |

## Resultados

- `general/` reúne inventarios, tamaños de cohorte, conclusiones, lotes y exclusiones. [Resultados generales](../results/general/)
- `rq1/` reúne frecuencias, estadísticas por intento o repositorio, secuencias, matrices y sensibilidad. `count` es un conteo. `share_pooled`, `share_equal_run` y `share_equal_repository` son proporciones de 0 a 1 con distinta ponderación. [RQ1](../results/rq1/)
- `rq2/` reúne frecuencias separadas por conclusión y comparaciones por estrato. `delta_failure_minus_success` es la mediana en fallos menos la mediana en éxitos para la métrica indicada. [RQ2](../results/rq2/)

En una matriz de transiciones, `from` y `to` son origen y destino. `p_to_given_from` divide el conteo de una celda por `origin_total`. Una fila sin pares de origen queda sin probabilidad condicional. `global_share` divide el conteo por todos los pares de la cohorte. [Ejemplo de matriz larga](../results/rq1/transitions/tool_long.csv)
