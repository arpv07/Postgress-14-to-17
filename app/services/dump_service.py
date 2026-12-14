from __future__ import annotations

import hashlib
import logging
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.core.config import get_settings

logger = logging.getLogger(__name__)

PGDMP_MAGIC = b"PGDMP"
UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB chunks

SQL_STRUCTURE_PATTERNS = (
    re.compile(r"\bPostgreSQL database dump\b", re.IGNORECASE),
    re.compile(r"\bCREATE\s+(TABLE|SCHEMA|VIEW|FUNCTION|PROCEDURE|TRIGGER|TYPE|EXTENSION|INDEX|SEQUENCE)\b", re.IGNORECASE),
    re.compile(r"\bALTER\s+TABLE\b", re.IGNORECASE),
    re.compile(r"\bCOPY\s+[\w.\"]+\s+FROM\s+stdin\b", re.IGNORECASE),
    re.compile(r"\bINSERT\s+INTO\b", re.IGNORECASE),
    re.compile(r"\bSET\s+(statement_timeout|lock_timeout|client_encoding|standard_conforming_strings)\b", re.IGNORECASE),
)

UNBALANCED_DOLLAR_QUOTE_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


@dataclass(frozen=True)
class StoredDumpFile:
    job_id: str
    safe_filename: str
    stored_path: Path
    file_size_bytes: int
    sha256: str
    declared_extension: str | None


class DumpUploadError(Exception):
    """Raised when an uploaded dump violates size or file-handling constraints."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class DumpService:
    """
    Safely stores uploaded PostgreSQL dumps, detects formats by content,
    and performs non-executing integrity and structural checks.
    """

    @staticmethod
    def _sanitize_filename(filename: str | None) -> tuple[str, str | None]:
        raw_name = Path(filename or "uploaded_dump").name
        # Strip control characters and path separators
        cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._")
        if not cleaned:
            cleaned = "dump_input"
        suffix = Path(raw_name).suffix.lower() or None
        return cleaned, suffix

    @staticmethod
    def _resolve_safe_target_path(base_dir: Path, job_id: str, cleaned_name: str) -> Path:
        base_resolved = base_dir.resolve()
        job_dir = (base_resolved / job_id).resolve()
        if base_resolved not in job_dir.parents:
            raise DumpUploadError("Invalid storage path resolved.", status_code=400)
        target = (job_dir / cleaned_name).resolve()
        if job_dir not in target.parents:
            raise DumpUploadError("Invalid file path resolved.", status_code=400)
        return target

    @classmethod
    async def save_upload(
        cls,
        upload: UploadFile,
        project_id: str,
    ) -> StoredDumpFile:
        settings = get_settings()
        cleaned_name, declared_ext = cls._sanitize_filename(upload.filename)
        job_id = str(uuid.uuid4())
        project_root = settings.dump_storage_dir / project_id
        project_root.mkdir(parents=True, exist_ok=True)
        target_path = cls._resolve_safe_target_path(project_root, job_id, cleaned_name)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        hasher = hashlib.sha256()
        total_bytes = 0

        try:
            with target_path.open("wb") as out_file:
                while True:
                    chunk = await upload.read(UPLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > settings.max_dump_size_bytes:
                        raise DumpUploadError(
                            f"Uploaded file exceeds maximum allowed size of "
                            f"{settings.max_dump_size_bytes} bytes.",
                            status_code=413,
                        )
                    hasher.update(chunk)
                    out_file.write(chunk)
        except DumpUploadError:
            shutil.rmtree(target_path.parent, ignore_errors=True)
            raise
        except Exception as exc:
            shutil.rmtree(target_path.parent, ignore_errors=True)
            logger.exception("Failed saving uploaded dump for project %s", project_id)
            raise DumpUploadError("Failed to store uploaded file.", status_code=500) from exc
        finally:
            await upload.close()

        return StoredDumpFile(
            job_id=job_id,
            safe_filename=cleaned_name,
            stored_path=target_path,
            file_size_bytes=total_bytes,
            sha256=hasher.hexdigest(),
            declared_extension=declared_ext,
        )

    @staticmethod
    def _detect_format(path: Path, size_bytes: int) -> str:
        if size_bytes == 0 or not path.exists():
            return "empty"

        with path.open("rb") as f:
            header = f.read(64)

        if header.startswith(PGDMP_MAGIC):
            return "custom"

        # Check if content looks like valid UTF-8/ASCII text without NUL bytes
        try:
            sample = path.read_bytes()[:65536]
            text = sample.decode("utf-8")
        except UnicodeDecodeError:
            return "unknown"

        if "\x00" in text:
            return "unknown"

        if any(pattern.search(text) for pattern in SQL_STRUCTURE_PATTERNS):
            return "plain_sql"

        # Allow plain SQL scripts that use standard SQL comments or statements
        stripped = text.lstrip()
        if stripped.startswith("--") or stripped.startswith("/*"):
            return "plain_sql"

        return "unknown"

    @staticmethod
    def _inspect_custom_dump(path: Path) -> dict[str, Any]:
        settings = get_settings()
        binary = shutil.which(settings.pg_restore_binary) or settings.pg_restore_binary

        try:
            proc = subprocess.run(
                [binary, "-l", str(path)],
                capture_output=True,
                text=True,
                timeout=settings.pg_restore_timeout_seconds,
                check=False,
            )
        except FileNotFoundError:
            return {
                "passed": False,
                "toc_count": None,
                "check": {
                    "name": "pg_restore_toc_inspection",
                    "status": "warning",
                    "detail": (
                        f"'{settings.pg_restore_binary}' executable not found; "
                        "header matched PGDMP custom format but archive TOC could not be verified."
                    ),
                },
                "warning": (
                    "pg_restore utility is unavailable in the runtime environment; "
                    "archive integrity could not be confirmed beyond the PGDMP header."
                ),
                "error": None,
            }
        except subprocess.TimeoutExpired:
            return {
                "passed": False,
                "toc_count": None,
                "check": {
                    "name": "pg_restore_toc_inspection",
                    "status": "failed",
                    "detail": "pg_restore -l timed out while inspecting archive.",
                },
                "warning": None,
                "error": "Timed out while running pg_restore -l on custom dump.",
            }

        if proc.returncode != 0:
            stderr_clean = (proc.stderr or "").strip() or "pg_restore -l returned non-zero status."
            return {
                "passed": False,
                "toc_count": None,
                "check": {
                    "name": "pg_restore_toc_inspection",
                    "status": "failed",
                    "detail": stderr_clean,
                },
                "warning": None,
                "error": f"Custom dump integrity check failed: {stderr_clean}",
            }

        toc_lines = [
            line.strip()
            for line in (proc.stdout or "").splitlines()
            if line.strip() and not line.lstrip().startswith(";")
        ]
        return {
            "passed": True,
            "toc_count": len(toc_lines),
            "check": {
                "name": "pg_restore_toc_inspection",
                "status": "passed",
                "detail": f"pg_restore -l succeeded with {len(toc_lines)} TOC entries.",
            },
            "warning": None,
            "error": None,
        }

    @staticmethod
    def _inspect_plain_sql(path: Path) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        errors: list[str] = []

        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            return {
                "passed": False,
                "checks": [
                    {
                        "name": "utf8_decoding",
                        "status": "failed",
                        "detail": f"File is not valid UTF-8 text: {exc}",
                    }
                ],
                "warnings": warnings,
                "errors": ["Plain SQL dump is not valid UTF-8 text."],
            }

        checks.append(
            {
                "name": "utf8_decoding",
                "status": "passed",
                "detail": "File decoded cleanly as UTF-8.",
            }
        )

        # Strip line comments (--) outside quoted strings in a lightweight pass
        lines = content.splitlines()
        non_comment_lines = [
            line for line in lines if line.strip() and not line.lstrip().startswith("--")
        ]

        has_ddl_or_dml = any(
            re.search(
                r"\b(CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|COPY|SET|SELECT|BEGIN|COMMIT)\b",
                line,
                re.IGNORECASE,
            )
            for line in non_comment_lines
        )

        if not has_ddl_or_dml:
            errors.append(
                "Plain SQL file contains no recognizable SQL DDL/DML/session statements."
            )
            checks.append(
                {
                    "name": "sql_statement_presence",
                    "status": "failed",
                    "detail": "No SQL statements detected in non-comment lines.",
                }
            )
        else:
            checks.append(
                {
                    "name": "sql_statement_presence",
                    "status": "passed",
                    "detail": "Recognizable SQL statements detected.",
                }
            )

        # Basic check for unclosed dollar-quoting blocks ($$ ... $$ or $tag$ ... $tag$)
        dollar_tags = UNBALANCED_DOLLAR_QUOTE_RE.findall(content)
        tag_counts: dict[str, int] = {}
        for tag in dollar_tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
        unclosed_tags = [tag for tag, count in tag_counts.items() if count % 2 != 0]

        if unclosed_tags:
            warnings.append(
                f"Potentially unclosed dollar-quoting delimiter(s) detected: {', '.join(unclosed_tags)}."
            )
            checks.append(
                {
                    "name": "dollar_quote_balance",
                    "status": "warning",
                    "detail": f"Odd count for delimiter(s): {', '.join(unclosed_tags)}.",
                }
            )
        else:
            checks.append(
                {
                    "name": "dollar_quote_balance",
                    "status": "passed",
                    "detail": "Dollar-quoting delimiters appear balanced.",
                }
            )

        return {
            "passed": len(errors) == 0,
            "checks": checks,
            "warnings": warnings,
            "errors": errors,
        }

    @classmethod
    def validate_stored_dump(cls, stored: StoredDumpFile) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        errors: list[str] = []
        toc_count: int | None = None

        exists_ok = stored.stored_path.exists() and stored.stored_path.is_file()
        checks.append(
            {
                "name": "file_existence_and_readability",
                "status": "passed" if exists_ok else "failed",
                "detail": "File exists and is readable." if exists_ok else "Stored file missing.",
            }
        )
        if not exists_ok:
            errors.append("Stored dump file is missing or unreadable.")

        detected_format = cls._detect_format(stored.stored_path, stored.file_size_bytes)
        checks.append(
            {
                "name": "content_format_detection",
                "status": "passed" if detected_format in {"custom", "plain_sql"} else "failed",
                "detail": f"Detected format by content inspection: {detected_format}.",
            }
        )

        if (
            stored.declared_extension == ".dump"
            and detected_format == "plain_sql"
        ):
            warnings.append(
                "File has a '.dump' extension but its content is plain SQL text rather than a PostgreSQL custom archive."
            )
        elif (
            stored.declared_extension == ".sql"
            and detected_format == "custom"
        ):
            warnings.append(
                "File has a '.sql' extension but its content is a PostgreSQL custom archive (PGDMP)."
            )

        if detected_format == "empty":
            errors.append("Uploaded file is empty (0 bytes).")
        elif detected_format == "unknown":
            errors.append(
                "Unsupported or unrecognized dump format. Expected PostgreSQL custom archive (PGDMP) or plain SQL."
            )
        elif detected_format == "custom":
            pg_result = cls._inspect_custom_dump(stored.stored_path)
            checks.append(pg_result["check"])
            toc_count = pg_result["toc_count"]
            if pg_result["warning"]:
                warnings.append(pg_result["warning"])
            if pg_result["error"]:
                errors.append(pg_result["error"])
        elif detected_format == "plain_sql":
            sql_result = cls._inspect_plain_sql(stored.stored_path)
            checks.extend(sql_result["checks"])
            warnings.extend(sql_result["warnings"])
            errors.extend(sql_result["errors"])

        is_valid = len(errors) == 0 and detected_format in {"custom", "plain_sql"}

        return {
            "is_valid": is_valid,
            "detected_format": detected_format,
            "declared_extension": stored.declared_extension,
            "file_size_bytes": stored.file_size_bytes,
            "sha256": stored.sha256,
            "toc_entries_count": toc_count,
            "restore_validity_guaranteed": False,
            "checks": checks,
            "warnings": warnings,
            "errors": errors,
            "limitations_note": (
                "Static/structural validation does not execute SQL and cannot guarantee "
                "full PostgreSQL restore validity or capture cluster-wide settings, roles, "
                "or extension binaries omitted from a database dump."
            ),
        }