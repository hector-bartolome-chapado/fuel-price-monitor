"""Manual diagnostics for Proconsi source connectivity and readability."""
from __future__ import annotations

from pathlib import Path

from adapters.dbf_mapping import load_mapping
from adapters.proconsi_dbf import create_snapshot, read_rows, resolve_source_path


REQUIRED_MAPPING_KEYS = [
    "order_id",
    "customer_name",
    "address",
    "city",
    "product",
    "liters",
    "status",
]


class DeliveryDiagnosticsService:
    def __init__(self, config):
        self.config = config

    def run_proconsi_diagnostics(self) -> dict:
        checks = []
        overall_ok = True

        def result(summary):
            return {
                "ok": overall_ok,
                "checks": checks,
                "summary": summary,
            }

        def add_check(code, label, status, detail, extra=None):
            nonlocal overall_ok
            if status == "error":
                overall_ok = False
            checks.append(
                {
                    "code": code,
                    "label": label,
                    "status": status,
                    "detail": detail,
                    "extra": extra or {},
                }
            )

        source_value = self.config.get("PROCONSI_DBF_SOURCE_PATH", "")
        table_name = self.config.get("PROCONSI_DBF_TABLE_NAME", "")
        snapshot_dir = self.config.get("PROCONSI_SNAPSHOT_DIR", "")
        mapping_path = self.config.get("PROCONSI_MAPPING_FILE", "")
        encoding = self.config.get("PROCONSI_DBF_ENCODING", "cp1252")

        if not source_value or not str(source_value).strip():
            add_check(
                "PROCONSI_PATH_NOT_CONFIGURED",
                "Ruta Proconsi",
                "error",
                "La variable PROCONSI_DBF_SOURCE_PATH esta vacia.",
            )
            return result("Diagnostico detenido: falta configurar la ruta Proconsi.")

        source_root = Path(source_value)
        if not source_root.exists():
            add_check(
                "PROCONSI_PATH_NOT_FOUND",
                "Ruta Proconsi",
                "error",
                f"No existe la ruta configurada: {source_value}",
            )
            return result("Diagnostico detenido: la ruta configurada no existe.")
        add_check(
            "PROCONSI_PATH_OK",
            "Ruta Proconsi",
            "ok",
            f"Ruta accesible: {source_root}",
        )

        try:
            resolved_path = resolve_source_path(source_value, table_name)
            add_check(
                "PROCONSI_SOURCE_OK",
                "Archivo origen",
                "ok",
                f"Archivo detectado: {resolved_path.name}",
                {"resolved_path": str(resolved_path)},
            )
        except FileNotFoundError as exc:
            add_check(
                "PROCONSI_FILE_NOT_FOUND",
                "Archivo origen",
                "error",
                str(exc),
            )
            return result("Diagnostico detenido: no se encontro el fichero origen.")
        except Exception as exc:
            add_check(
                "PROCONSI_SOURCE_RESOLVE_FAILED",
                "Archivo origen",
                "error",
                f"No se pudo resolver el origen: {exc}",
            )
            return result("Diagnostico detenido: no se pudo resolver el origen.")

        snapshot_root = Path(snapshot_dir)
        try:
            snapshot_root.mkdir(parents=True, exist_ok=True)
            probe = snapshot_root / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            add_check(
                "PROCONSI_SNAPSHOT_DIR_OK",
                "Carpeta de snapshots",
                "ok",
                f"Se puede escribir en: {snapshot_root}",
            )
        except Exception as exc:
            add_check(
                "PROCONSI_SNAPSHOT_DIR_WRITE_FAILED",
                "Carpeta de snapshots",
                "error",
                f"No se puede escribir en {snapshot_root}: {exc}",
            )
            return result("Diagnostico detenido: no se puede escribir en la carpeta de snapshots.")

        try:
            snapshot_path = create_snapshot(resolved_path, snapshot_dir)
            add_check(
                "PROCONSI_SNAPSHOT_OK",
                "Snapshot local",
                "ok",
                f"Snapshot creado: {snapshot_path.name}",
                {"snapshot_path": str(snapshot_path)},
            )
        except Exception as exc:
            add_check(
                "PROCONSI_SNAPSHOT_COPY_FAILED",
                "Snapshot local",
                "error",
                f"No se pudo copiar el fichero origen: {exc}",
            )
            return result("Diagnostico detenido: no se pudo crear el snapshot local.")

        try:
            rows = read_rows(snapshot_path, encoding=encoding)
            sample_columns = sorted({str(key) for row in rows[:5] for key in row.keys()})
            add_check(
                "PROCONSI_READ_OK",
                "Lectura del fichero",
                "ok",
                f"Lectura correcta. Filas: {len(rows)}",
                {"rows_read": len(rows), "columns": sample_columns},
            )
        except Exception as exc:
            add_check(
                "PROCONSI_READ_FAILED",
                "Lectura del fichero",
                "error",
                f"No se pudo leer el fichero con encoding {encoding}: {exc}",
            )
            return result("Diagnostico detenido: el fichero no se pudo leer.")

        try:
            mapping = load_mapping(mapping_path)
            missing_keys = [key for key in REQUIRED_MAPPING_KEYS if not mapping.get(key)]
            if missing_keys:
                add_check(
                    "PROCONSI_MAPPING_INCOMPLETE",
                    "Mapping de columnas",
                    "error",
                    f"Faltan claves obligatorias en el mapping: {', '.join(missing_keys)}",
                )
                return result("Diagnostico detenido: el mapping esta incompleto.")

            available_columns = {str(col).strip().lower() for col in sample_columns}
            unresolved = []
            for key in REQUIRED_MAPPING_KEYS:
                candidates = mapping.get(key)
                if not isinstance(candidates, (list, tuple)):
                    candidates = [candidates]
                normalized = [str(candidate).strip().lower() for candidate in candidates if candidate]
                if not any(candidate in available_columns for candidate in normalized):
                    unresolved.append(key)

            if unresolved:
                add_check(
                    "PROCONSI_MAPPING_MISMATCH",
                    "Mapping de columnas",
                    "error",
                    f"El fichero no contiene columnas compatibles para: {', '.join(unresolved)}",
                    {"columns": sample_columns},
                )
                return result("Diagnostico detenido: el mapping no coincide con las columnas del fichero.")

            add_check(
                "PROCONSI_MAPPING_OK",
                "Mapping de columnas",
                "ok",
                "Las columnas minimas necesarias estan presentes.",
            )
        except Exception as exc:
            add_check(
                "PROCONSI_MAPPING_LOAD_FAILED",
                "Mapping de columnas",
                "error",
                f"No se pudo cargar o validar el mapping: {exc}",
            )
            return result("Diagnostico detenido: fallo cargando o validando el mapping.")

        return result(
            "Diagnostico completado correctamente."
            if overall_ok
            else "Diagnostico completado con errores."
        )
