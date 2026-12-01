# Entorno de reproducción

## Requisitos

La réplica se verificó con **Python 3.12.14 en Windows**. La extracción local, la clasificación y la generación de resultados CSV y JSON usan la biblioteca estándar de Python y pueden ejecutarse sin red. Para generar figuras se requieren las versiones fijadas de Matplotlib y sus dependencias. GitHub CLI se utilizó en la adquisición histórica. [Dependencias de figuras](../requirements.txt) · [Metodología](methodology.md)

Ejecute los comandos desde la raíz del paquete. Cada modo de análisis necesita una carpeta de salida nueva, fuera de la carpeta de entrada.

## Verificar el paquete y regenerar resultados

```shell
python --version
python -B scripts/reproduce.py --verify-manifest
python -B scripts/reproduce.py --output ../replica-resultados
python -B scripts/reproduce.py --reclassify --output ../replica-reclasificada
```

El segundo comando comprueba los tamaños y las huellas SHA-256 de los archivos entregados. La opción `--reclassify` vuelve a aplicar las reglas funcionales sobre una copia de los CSV y genera el análisis en el mismo directorio de salida. Las tablas CSV y JSON están bajo `results/`. [Manifiesto](../manifest.json) · [Programa de réplica](../scripts/reproduce.py)

## Probar el extractor

```shell
python -B scripts/demo_extraction.py
python -B scripts/extract_archive.py RUTA_AL_ZIP --run-key OWNER/REPO:WORKFLOW_ID:RUN_ID:INTENTO --conclusion success --sha256 SHA256_DEL_ZIP --output ../extraccion-local
```

La demostración crea ejemplos temporales para los perfiles estructurado y legado. El segundo comando usa un ZIP disponible localmente y exporta `invocations.csv` y `transitions.csv`. Use la conclusión técnica del intento y sustituya los marcadores por los valores de su registro. [Extractor](../scripts/extract_archive.py) · [Índice de originales](../data/metadata/originals_index.csv)

## Reconstruir el corpus desde custodia

```shell
python -B scripts/reproduce.py --stage3 RUTA_ETAPA3 --extension RUTA_AMPLIACION --output ../replica-desde-originales
```

Este modo requiere acceso a los ZIP preservados y a los comprobantes, inventarios y decisiones de ambos almacenes. Verifica las huellas y reconstruye datos procesados, clasificación y resultados. El paquete público proporciona el índice y los hashes. El equipo investigador conserva los almacenes originales. [Código de reconstrucción](../scripts/build_data.py) · [Procedencia](../data/metadata/provenance.json)

## Generar figuras

Con un entorno Python 3.12 activo, instale las dependencias opcionales y use `--figures`.

```shell
python -m pip install -r requirements.txt
python -B scripts/reproduce.py --figures --output ../replica-con-figuras
```

La instalación de dependencias puede requerir red. Matplotlib usa el backend no interactivo `Agg`. Las figuras se generan bajo `figures/` en el directorio de salida. [Código de figuras](../scripts/figures.py)
