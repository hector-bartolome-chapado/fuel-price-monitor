"""Read Proconsi source files through a local snapshot."""
from __future__ import annotations

import datetime as dt
import shutil
from datetime import datetime
from pathlib import Path


class TolerantDbfFieldParser:
    """Adapter placeholder; real base class is injected lazily when dbfread is available."""


def _build_tolerant_parser(field_parser_base):
    class _TolerantFieldParser(field_parser_base):
        def parseD(self, field, data):
            if data.strip(b" \x00\x30") == b"":
                return None
            try:
                return dt.date(int(data[:4]), int(data[4:6]), int(data[6:8]))
            except ValueError:
                return None

        def parseT(self, field, data):
            if data.strip(b" \x00") == b"":
                return None
            try:
                return super().parseT(field, data)
            except ValueError:
                return None

        def parseF(self, field, data):
            cleaned = data.strip().strip(b"*\x00")
            if not cleaned:
                return None
            try:
                return float(cleaned)
            except ValueError:
                return None

        def parseN(self, field, data):
            cleaned = data.strip().strip(b"*\x00")
            if not cleaned:
                return None
            try:
                return int(cleaned)
            except ValueError:
                try:
                    return float(cleaned.replace(b",", b"."))
                except ValueError:
                    return None

    return _TolerantFieldParser


def resolve_source_path(source_path: str, table_name: str = "") -> Path:
    if not source_path or not str(source_path).strip():
        raise FileNotFoundError("PROCONSI_DBF_SOURCE_PATH no esta configurado")
    root = Path(source_path)
    if not root.exists():
        raise FileNotFoundError(f"Ruta Proconsi no encontrada: {source_path}")
    if root.is_file():
        return root

    candidates = []
    if table_name:
        raw_name = table_name.strip()
        candidates.extend(
            [
                root / raw_name,
                root / f"{raw_name}.dbf",
                root / f"{raw_name}.xls",
                root / f"{raw_name}.xlsx",
                root / f"{raw_name.upper()}.DBF",
                root / f"{raw_name.upper()}.XLS",
                root / f"{raw_name.upper()}.XLSX",
                root / f"{raw_name.lower()}.dbf",
                root / f"{raw_name.lower()}.xls",
                root / f"{raw_name.lower()}.xlsx",
            ]
        )
    for candidate in candidates:
        if candidate.exists():
            return candidate

    allowed = []
    for pattern in ("*.dbf", "*.DBF", "*.xls", "*.XLS", "*.xlsx", "*.XLSX"):
        allowed.extend(root.glob(pattern))
    files = sorted(set(allowed), key=lambda path: path.stat().st_mtime, reverse=True)
    if not files:
        raise FileNotFoundError(f"No se encontrÃ³ ningÃºn DBF o Excel en {source_path}")
    return files[0]


def create_snapshot(source_path: Path, snapshot_dir: str) -> Path:
    snapshot_root = Path(snapshot_dir)
    snapshot_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    destination = snapshot_root / f"{source_path.stem}-{stamp}{source_path.suffix}"
    shutil.copy2(source_path, destination)
    if source_path.suffix.lower() == ".dbf":
        # Some DBF tables depend on sidecar memo/index files with the same stem.
        # Copy the common companions next to the snapshot so dbfread can open it.
        for suffix in (".fpt", ".FPT", ".dbt", ".DBT", ".mdx", ".MDX"):
            sidecar = source_path.with_suffix(suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, snapshot_root / f"{source_path.stem}-{stamp}{sidecar.suffix}")
    return destination


def read_rows(snapshot_path: Path, encoding: str = "cp1252") -> list[dict]:
    suffix = snapshot_path.suffix.lower()
    if suffix == ".dbf":
        try:
            from dbfread import DBF
            from dbfread.field_parser import FieldParser
        except ImportError as exc:
            raise RuntimeError(
                "Dependencia faltante: instala 'dbfread' en la venv para leer ficheros DBF"
            ) from exc
        table = DBF(
            str(snapshot_path),
            load=True,
            encoding=encoding,
            parserclass=_build_tolerant_parser(FieldParser),
            char_decode_errors="ignore",
        )
        return [dict(row) for row in table]
    if suffix in {".xls", ".xlsx"}:
        try:
            import pandas as pd
        except ImportError as exc:
            raise RuntimeError(
                "Dependencia faltante: instala 'pandas' en la venv para leer ficheros Excel"
            ) from exc
        df = pd.read_excel(snapshot_path)
        df = df.where(pd.notnull(df), None)
        return df.to_dict(orient="records")
    raise ValueError(f"Formato de fichero no soportado: {snapshot_path.suffix}")
