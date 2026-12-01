"""Reproduce los resultados a partir de los CSV incluidos o de los originales en custodia."""
import argparse
from pathlib import Path
import platform
from shutil import copyfile, copytree

from analysis import metrics
from apply_revision import revise
from common import PACKAGE, check, json_file, read_json, sha256
from sensitivity import write_sensitivity


def files(root):
    return [p for p in sorted(root.rglob("*")) if p.is_file() and
            p.name != "manifest.json" and ".git" not in p.parts and "__pycache__" not in p.parts]


def manifest(root):
    entries = [{"path":p.relative_to(root).as_posix(),"bytes":p.stat().st_size,"sha256":sha256(p)}
               for p in files(root)]
    json_file(root/"manifest.json",{"schema":"ghaw-replica-package-v1","python":platform.python_version(),
                                   "hash_algorithm":"SHA-256","files":entries})


def verify(root):
    recorded = {r["path"]:r for r in read_json(root/"manifest.json")["files"]}
    present = {p.relative_to(root).as_posix():p for p in files(root)}
    check(set(recorded) == set(present), "Manifest membership differs")
    for name, path in present.items():
        row = recorded[name]
        check(path.stat().st_size == row["bytes"] and sha256(path) == row["sha256"], f"Manifest mismatch: {name}")
    print(f"SHA-256 matches {len(present)} files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=PACKAGE, help="Paquete con los datos y reglas de entrada")
    parser.add_argument("--output", type=Path, help="Carpeta nueva para escribir resultados")
    parser.add_argument("--reclassify", action="store_true", help="Reaplica las reglas sobre una copia de los CSV")
    parser.add_argument("--stage3", type=Path, help="Almacén original de Etapa 3")
    parser.add_argument("--extension", type=Path, help="Almacén original de la ampliación")
    parser.add_argument("--figures", action="store_true", help="Genera figuras con las dependencias de requirements.txt")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-manifest", action="store_true")
    mode.add_argument("--refresh-manifest", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_manifest:
        verify(args.input)
        return
    if args.refresh_manifest:
        manifest(args.input)
        verify(args.input)
        return
    if args.output is None:
        parser.error("indica --output para guardar los resultados fuera del paquete")
    if bool(args.stage3) != bool(args.extension):
        parser.error("--stage3 y --extension se requieren juntos")
    if args.stage3 and args.reclassify:
        parser.error("la reconstrucción desde originales ya incluye la clasificación")
    if args.output.resolve().is_relative_to(args.input.resolve()):
        parser.error("indica una carpeta de salida fuera del paquete de entrada")
    args.output.mkdir(parents=True, exist_ok=False)
    dataset = args.input
    if args.stage3:
        from build_data import build
        from recover_sources import recover
        build(args.stage3, args.extension, args.output)
        for filename in ("functional_rules.csv", "tool_definition_lockfiles.csv"):
            relative = Path("data/metadata") / filename
            copyfile(dataset / relative, args.output / relative)
        recover(args.output, args.stage3, args.extension)
        revise(args.output)
        dataset = args.output
    elif args.reclassify:
        copytree(dataset / "data", args.output / "data")
        revise(args.output)
        dataset = args.output
    corpus, summary = metrics(dataset, args.output)
    write_sensitivity(dataset, args.output, corpus, summary)
    if args.figures:
        from figures import render
        render(args.output, corpus, summary)
    manifest(args.output)
    verify(args.output)


if __name__ == "__main__":
    main()

