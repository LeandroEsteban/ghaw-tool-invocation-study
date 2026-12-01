# Patrones de Invocación de Herramientas en GitHub Agentic Workflows

**Lian Canio** y **Leandro Matamoros** · Universidad de La Frontera, Temuco, Chile.

Paquete de réplica de un estudio observacional sobre el uso de herramientas por agentes en ejecuciones públicas de GitHub Actions. Contiene los datos procesados de 25 repositorios, los scripts de extracción y análisis y los resultados que respaldan el paper.

## Preguntas de investigación

- **RQ1.** ¿Qué herramientas invocan los agentes en GitHub Agentic Workflows, con qué frecuencia y qué patrones secuenciales de uso se observan en ejecuciones reales?
- **RQ2.** ¿Qué diferencias se observan en los patrones de invocación de herramientas entre ejecuciones de GitHub Agentic Workflows con conclusión técnica exitosa y fallida?

## Corpus y principales resultados

Se enumeraron **10.300 ejecuciones** en 25 repositorios, se registraron 454 intentos de adquisición y se preservaron 346 ZIP. RQ1 incluyó **141 intentos de 34 workflows**. El piloto de la Etapa 2 se mantuvo como muestra separada. [Resumen del corpus](results/general/summary.json) · [Cobertura por repositorio](results/general/repository_coverage.csv)

- **RQ1.** Se observaron **3.902 invocaciones de 44 herramientas**. `shell` fue la más frecuente (1.171, 30,01 %). La categoría Retrieval representó el 61,35 % del total de llamadas. Se verificaron **701 transiciones en 61 intentos**. El par más frecuente fue `shell → shell` (338, 48,22 % de los pares). [Frecuencias](results/rq1/frequencies/) · [Transiciones](results/rq1/transitions/)
- **RQ2.** Se compararon **16 éxitos y 10 fallos en 10 estratos**. Las medianas agrupadas fueron de 19 y 46,5 invocaciones, respectivamente. La mediana de las diferencias dentro de cada estrato, fallo menos éxito, fue de **−0,5 invocaciones**. Estas cifras describen la conclusión técnica de Actions en la muestra observada. [Contraste agrupado y estratificado](results/rq2/comparisons/grouped_vs_stratified.csv)

## Estructura del repositorio

| Carpeta | Contenido |
| --- | --- |
| [`data/`](data/) | Ejecuciones, invocaciones, clasificaciones, reglas y metadatos de procedencia. |
| [`docs/`](docs/) | Diccionario de datos, entorno de reproducción y metodología. |
| [`results/`](results/) | Resultados de RQ1 y RQ2 en CSV y JSON. |
| [`scripts/`](scripts/) | Extracción de trazas, clasificación y reproducción del análisis. |

## Reproducción rápida

Desde la raíz del paquete, con **Python 3.12**, ejecute:

```shell
python -B scripts/reproduce.py --verify-manifest
python -B scripts/reproduce.py --reclassify --output ../replica-resultados
```

El primer comando verifica la integridad del paquete. El segundo reaplica la clasificación sobre una copia de los CSV y escribe los resultados en una carpeta nueva. La guía incluye la prueba del extractor, la reconstrucción desde custodia y la generación opcional de figuras. [Entorno y comandos completos](docs/environment.md)

## Tablas del paper y archivos fuente

Los identificadores T01–T10 corresponden a las tablas preparadas para el estudio ampliado. Los enlaces apuntan a sus datos fuente.

| Tabla | Archivo de resultados |
| --- | --- |
| T01. Composición y cobertura del corpus | [Resumen del corpus](results/general/summary.json) |
| T02. Herramientas más frecuentes en RQ1 | [Frecuencias por herramienta](results/rq1/frequencies/by_tool.csv) |
| T03. Composición funcional en RQ1 | [Frecuencias por categoría y ponderación](results/rq1/frequencies/by_category.csv) |
| T04. Estadísticos descriptivos de RQ1 | [Estadísticos por intento](results/rq1/by_repository/statistics_global.csv) |
| T05. Transiciones de herramientas más frecuentes | [Matriz de transiciones en formato largo](results/rq1/transitions/tool_long.csv) |
| T06. Estadísticos por conclusión técnica en RQ2 | [Éxitos](results/rq2/success/descriptive_statistics.csv) · [Fallos](results/rq2/failure/descriptive_statistics.csv) |
| T07. Diferencias de invocaciones por estrato | [Comparaciones dentro de cada estrato](results/rq2/comparisons/within_stratum_differences.csv) |
| T08. Composición funcional por conclusión en RQ2 | [Diferencias de frecuencia agrupada, filas de categoría](results/rq2/comparisons/group_frequency_differences.csv) |
| T09. Etapas del fallo en los intentos adquiridos | [Fallos por etapa y tipo](results/rq2/failure_analysis/by_stage_and_type.csv) |
| T10. Cobertura analítica por repositorio | [Cobertura por repositorio](results/general/repository_coverage.csv) |

## Registros originales, depósito y licencia

El equipo investigador mantiene los ZIP y las trazas originales en custodia. El índice público conserva los identificadores de los artefactos, sus referencias y sus huellas SHA-256. La extracción histórica completa requiere acceso a los almacenes de la Etapa 3 y de la ampliación. [Índice de originales](data/metadata/originals_index.csv)

El DOI verificado corresponde al depósito histórico de la Etapa 2. El DOI de la versión ampliada está pendiente de incorporación. [Piloto en Zenodo](https://doi.org/10.5281/zenodo.23186301)

El catálogo fuente GHAW-H se distribuye bajo CC BY 4.0. La licencia del código y de los datos derivados de este paquete está pendiente de confirmación por los autores. [Atribución y procedencia](data/metadata/provenance.json) · [Catálogo GHAW-H](https://doi.org/10.5281/zenodo.22084012) · [Licencia CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

[Diccionario de datos](docs/data-dictionary.md) · [Entorno](docs/environment.md) · [Metodología](docs/methodology.md)
