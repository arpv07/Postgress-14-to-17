from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from app.core.config import get_settings
from app.models.ir import (
    IRColumn,
    IRConstraint,
    IRDatabaseMetadata,
    IRDependency,
    IRExtension,
    IRIndex,
    IRRoutine,
    IRTable,
    IRTrigger,
    IRView,
    NormalizedDatabaseIR,
)


class DiscoveryError(Exception):
    """Raised when database discovery cannot read or process a dump input."""


class DiscoveryAgent:
    """
    Extracts PostgreSQL database objects from dump files into a versioned
    NormalizedDatabaseIR without executing untrusted SQL.
    """

    SCHEMA_RE = re.compile(
        r"CREATE\s+SCHEMA(?:\s+IF\s+NOT\s+EXISTS)?\s+(?:(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_\$]*)))(?:\s+AUTHORIZATION\s+[^\s;]+)?\s*;",
        re.IGNORECASE,
    )
    EXTENSION_RE = re.compile(
        r"CREATE\s+EXTENSION(?:\s+IF\s+NOT\s+EXISTS)?\s+"
        r"(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_$]*))"
        r"(?:\s+WITH)?(?:\s+SCHEMA\s+(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_$]*)))?"
        r"(?:\s+VERSION\s+'([^']+)')?"
        r"(?:\s+SCHEMA\s+(?:\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_$]*)))?\s*;",
        re.IGNORECASE,
    )
    TABLE_BLOCK_RE = re.compile(
        r"CREATE\s+(?:UNLOGGED\s+|TEMP(?:ORARY)?\s+)?TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+([^\s(]+)\s*\((.*?)\)\s*(?:INHERITS\s*\([^)]*\)\s*)?(?:WITH\s*\([^)]*\)\s*)?(?:TABLESPACE\s+[^\s;]+\s*)?;",
        re.IGNORECASE | re.DOTALL,
    )
    VIEW_RE = re.compile(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+)?VIEW\s+([^\s(]+)\s+AS\s+(.*?);",
        re.IGNORECASE | re.DOTALL,
    )
    ROUTINE_RE = re.compile(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(FUNCTION|PROCEDURE)\s+([^\s(]+)\s*\(([^)]*)\)\s*(?:RETURNS\s+([^\s]+(?:\s+[^\s]+)?)\s*)?(.*?)LANGUAGE\s+([A-Za-z0-9_]+)",
        re.IGNORECASE | re.DOTALL,
    )
    TRIGGER_RE = re.compile(
        r"CREATE\s+(?:CONSTRAINT\s+)?TRIGGER\s+([^\s]+)\s+(BEFORE|AFTER|INSTEAD\s+OF)\s+([A-Z,\s]+?)\s+ON\s+([^\s]+)\s+FOR\s+EACH\s+(ROW|STATEMENT)\s+EXECUTE\s+(?:FUNCTION|PROCEDURE)\s+([^\s;]+)\s*;",
        re.IGNORECASE | re.DOTALL,
    )
    INDEX_RE = re.compile(
        r"CREATE\s+(UNIQUE\s+)?INDEX(?:\s+CONCURRENTLY)?(?:\s+IF\s+NOT\s+EXISTS)?\s+([^\s]+)\s+ON\s+(?:ONLY\s+)?([^\s(]+)(?:\s+USING\s+([A-Za-z0-9_]+))?\s*\(([^)]+)\)\s*;",
        re.IGNORECASE | re.DOTALL,
    )
    ALTER_ADD_CONSTRAINT_RE = re.compile(
        r"ALTER\s+TABLE\s+(?:ONLY\s+)?([^\s]+)\s+ADD\s+CONSTRAINT\s+([^\s]+)\s+(PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK)\s*([^;]+);",
        re.IGNORECASE | re.DOTALL,
    )
    PG_VERSION_COMMENT_RE = re.compile(r"Dumped\s+from\s+database\s+version\s+([0-9.]+)", re.IGNORECASE)
    PG_DUMP_VERSION_RE = re.compile(r"pg_dump\s+version\s+([0-9.]+)", re.IGNORECASE)
    ENCODING_RE = re.compile(r"SET\s+client_encoding\s*=\s*'([^']+)'", re.IGNORECASE)

    @staticmethod
    def _split_qualified_name(raw_name: str, default_schema: str = "public") -> tuple[str, str]:
        cleaned = raw_name.strip().strip('"')
        if "." in cleaned:
            parts = cleaned.split(".", 1)
            return parts[0].strip('"'), parts[1].strip('"')
        return default_schema, cleaned

    @staticmethod
    def _statement_end(sql_text: str, start: int) -> int:
        """Index just past the next ';' that is not inside a quoted or $$ body."""
        for token in re.finditer(r"'(?:[^']|'')*'|(\$[A-Za-z_]*\$).*?\1|;", sql_text[start:], re.DOTALL):
            if token.group(0) == ";":
                return start + token.end()
        return len(sql_text)

    @staticmethod
    def _split_top_level_commas(body: str) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        in_single = False
        in_double = False

        i = 0
        while i < len(body):
            ch = body[i]
            if ch == "'" and not in_double:
                in_single = not in_single
                buf.append(ch)
            elif ch == '"' and not in_single:
                in_double = not in_double
                buf.append(ch)
            elif not in_single and not in_double:
                if ch == "(":
                    depth += 1
                    buf.append(ch)
                elif ch == ")":
                    depth = max(0, depth - 1)
                    buf.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(buf).strip())
                    buf = []
                else:
                    buf.append(ch)
            else:
                buf.append(ch)
            i += 1

        tail = "".join(buf).strip()
        if tail:
            parts.append(tail)
        return parts

    @classmethod
    def _parse_columns_and_inline_constraints(
        cls,
        schema_name: str,
        table_name: str,
        table_body: str,
    ) -> tuple[list[IRColumn], list[IRConstraint]]:
        columns: list[IRColumn] = []
        constraints: list[IRConstraint] = []
        position = 1

        for item in cls._split_top_level_commas(table_body):
            upper = item.lstrip().upper()
            if upper.startswith(("CONSTRAINT ", "PRIMARY KEY", "FOREIGN KEY", "UNIQUE ", "CHECK ")):
                cname: str | None = None
                ctype = "OTHER"
                c_match = re.match(r"^CONSTRAINT\s+([^\s]+)\s+(.*)\$", item, re.IGNORECASE | re.DOTALL)
                rest = item
                if c_match:
                    cname = c_match.group(1).strip('"')
                    rest = c_match.group(2).strip()
                rest_upper = rest.upper()
                if rest_upper.startswith("PRIMARY KEY"):
                    ctype = "PRIMARY KEY"
                elif rest_upper.startswith("FOREIGN KEY"):
                    ctype = "FOREIGN KEY"
                elif rest_upper.startswith("UNIQUE"):
                    ctype = "UNIQUE"
                elif rest_upper.startswith("CHECK"):
                    ctype = "CHECK"

                ref_table: str | None = None
                ref_match = re.search(r"\bREFERENCES\s+([^\s(]+)", rest, re.IGNORECASE)
                if ref_match:
                    ref_table = ref_match.group(1).strip('"')

                constraints.append(
                    IRConstraint(
                        name=cname,
                        constraint_type=ctype,
                        schema_name=schema_name,
                        table_name=table_name,
                        definition=item.strip(),
                        referenced_table=ref_table,
                    )
                )
                continue

            tokens = item.split()
            if len(tokens) >= 2:
                col_name = tokens[0].strip('"')
                remainder = item[len(tokens[0]) :].strip()
                # Extract data type before column constraint keywords
                dtype_match = re.match(
                    r"^([A-Za-z0-9_.\s]+?(?:\([^)]*\))?(?:\s+varying|\s+without\s+time\s+zone|\s+with\s+time\s+zone)?)(?=\s+(?:NOT\s+NULL|NULL|DEFAULT|CONSTRAINT|PRIMARY|UNIQUE|CHECK|REFERENCES)\b|\$)",
                    remainder,
                    re.IGNORECASE,
                )
                data_type = dtype_match.group(1).strip() if dtype_match else tokens[1]
                nullable = not bool(re.search(r"\bNOT\s+NULL\b", remainder, re.IGNORECASE))
                default_match = re.search(r"\bDEFAULT\s+(.+?)(?=\s+(?:NOT\s+NULL|NULL|CONSTRAINT|PRIMARY|UNIQUE|CHECK|REFERENCES)\b|\$)", remainder, re.IGNORECASE)
                default_val = default_match.group(1).strip() if default_match else None

                columns.append(
                    IRColumn(
                        name=col_name,
                        data_type=data_type,
                        nullable=nullable,
                        default=default_val,
                        ordinal_position=position,
                    )
                )
                position += 1

        return columns, constraints

    @classmethod
    def extract_from_sql_text(
        cls,
        sql_text: str,
        *,
        project_id: str,
        input_id: str,
        job_id: str | None,
        source_version: str = "14",
        target_version: str = "17",
        dump_format: str = "plain_sql",
    ) -> NormalizedDatabaseIR:
        schemas_set: set[str] = {"public"}
        tables: list[IRTable] = []
        views: list[IRView] = []
        routines: list[IRRoutine] = []
        triggers: list[IRTrigger] = []
        extensions: list[IRExtension] = []
        dependencies: list[IRDependency] = []

        detected_pg_ver = None
        ver_match = cls.PG_VERSION_COMMENT_RE.search(sql_text) or cls.PG_DUMP_VERSION_RE.search(sql_text)
        if ver_match:
            detected_pg_ver = ver_match.group(1)

        enc_match = cls.ENCODING_RE.search(sql_text)
        encoding = enc_match.group(1) if enc_match else None

        for m in cls.SCHEMA_RE.finditer(sql_text):
            sname = (m.group(1) or m.group(2) or "").strip()
            if sname:
                schemas_set.add(sname)

        for m in cls.EXTENSION_RE.finditer(sql_text):
            ename = (m.group(1) or m.group(2) or "").strip()
            eschema = (m.group(3) or m.group(4) or "").strip() or None
            ever = (m.group(5) or "").strip() or None
            if eschema:
                schemas_set.add(eschema)
            extensions.append(
                IRExtension(
                    name=ename,
                    schema_name=eschema,
                    version=ever,
                    definition=m.group(0).strip(),
                )
            )
            dependencies.append(
                IRDependency(
                    source_type="extension",
                    source_name=ename,
                    target_type="schema",
                    target_name=eschema or "public",
                    relationship="requires_extension",
                )
            )

        table_map: dict[tuple[str, str], IRTable] = {}
        for m in cls.TABLE_BLOCK_RE.finditer(sql_text):
            raw_tname = m.group(1)
            body = m.group(2)
            t_schema, t_name = cls._split_qualified_name(raw_tname)
            schemas_set.add(t_schema)
            cols, inline_cons = cls._parse_columns_and_inline_constraints(t_schema, t_name, body)
            tbl = IRTable(
                schema_name=t_schema,
                name=t_name,
                columns=cols,
                constraints=inline_cons,
                raw_definition=m.group(0).strip(),
            )
            table_map[(t_schema, t_name)] = tbl
            tables.append(tbl)
            dependencies.append(
                IRDependency(
                    source_type="table",
                    source_name=f"{t_schema}.{t_name}",
                    target_type="schema",
                    target_name=t_schema,
                    relationship="belongs_to_schema",
                )
            )
            for c in inline_cons:
                if c.referenced_table:
                    dependencies.append(
                        IRDependency(
                            source_type="table",
                            source_name=f"{t_schema}.{t_name}",
                            target_type="table",
                            target_name=c.referenced_table,
                            relationship="references_table",
                        )
                    )

        for m in cls.ALTER_ADD_CONSTRAINT_RE.finditer(sql_text):
            t_schema, t_name = cls._split_qualified_name(m.group(1))
            cname = m.group(2).strip('"')
            ctype = re.sub(r"\s+", " ", m.group(3).upper()).strip()
            c_body = m.group(4).strip()
            ref_match = re.search(r"\bREFERENCES\s+([^\s(]+)", c_body, re.IGNORECASE)
            ref_table = ref_match.group(1).strip('"') if ref_match else None
            constraint_obj = IRConstraint(
                name=cname,
                constraint_type=ctype,
                schema_name=t_schema,
                table_name=t_name,
                definition=m.group(0).strip(),
                referenced_table=ref_table,
            )
            if (t_schema, t_name) in table_map:
                table_map[(t_schema, t_name)].constraints.append(constraint_obj)
            if ref_table:
                dependencies.append(
                    IRDependency(
                        source_type="table",
                        source_name=f"{t_schema}.{t_name}",
                        target_type="table",
                        target_name=ref_table,
                        relationship="references_table",
                    )
                )

        for m in cls.INDEX_RE.finditer(sql_text):
            is_unique = bool(m.group(1))
            idx_name = m.group(2).strip('"')
            t_schema, t_name = cls._split_qualified_name(m.group(3))
            idx_type = (m.group(4) or "btree").lower()
            idx_obj = IRIndex(
                name=idx_name,
                schema_name=t_schema,
                table_name=t_name,
                index_type=idx_type,
                unique=is_unique,
                definition=m.group(0).strip(),
            )
            if (t_schema, t_name) in table_map:
                table_map[(t_schema, t_name)].indexes.append(idx_obj)
            dependencies.append(
                IRDependency(
                    source_type="index",
                    source_name=f"{t_schema}.{idx_name}",
                    target_type="table",
                    target_name=f"{t_schema}.{t_name}",
                    relationship="references_table",
                )
            )

        for m in cls.VIEW_RE.finditer(sql_text):
            full_stmt = m.group(0).strip()
            is_mat = bool(re.match(r"CREATE\s+(?:OR\s+REPLACE\s+)?MATERIALIZED\s+VIEW", full_stmt, re.IGNORECASE))
            v_schema, v_name = cls._split_qualified_name(m.group(1))
            schemas_set.add(v_schema)
            views.append(
                IRView(
                    schema_name=v_schema,
                    name=v_name,
                    materialized=is_mat,
                    definition=full_stmt,
                )
            )
            dependencies.append(
                IRDependency(
                    source_type="view",
                    source_name=f"{v_schema}.{v_name}",
                    target_type="schema",
                    target_name=v_schema,
                    relationship="belongs_to_schema",
                )
            )

        for m in cls.ROUTINE_RE.finditer(sql_text):
            rtype = m.group(1).upper()
            r_schema, r_name = cls._split_qualified_name(m.group(2))
            schemas_set.add(r_schema)
            ret_type = (m.group(4) or "").strip() or None
            lang = m.group(6).strip().lower()
            routines.append(
                IRRoutine(
                    schema_name=r_schema,
                    name=r_name,
                    routine_type=rtype,
                    language=lang,
                    return_type=ret_type,
                    definition=sql_text[m.start() : cls._statement_end(sql_text, m.end())].strip(),
                )
            )
            dependencies.append(
                IRDependency(
                    source_type=rtype.lower(),
                    source_name=f"{r_schema}.{r_name}",
                    target_type="schema",
                    target_name=r_schema,
                    relationship="belongs_to_schema",
                )
            )

        for m in cls.TRIGGER_RE.finditer(sql_text):
            trg_name = m.group(1).strip('"')
            timing = re.sub(r"\s+", " ", m.group(2).upper()).strip()
            events = [e.strip().upper() for e in m.group(3).split("OR")]
            t_schema, t_name = cls._split_qualified_name(m.group(4))
            func_ref = m.group(6).strip()
            triggers.append(
                IRTrigger(
                    name=trg_name,
                    schema_name=t_schema,
                    table_name=t_name,
                    timing=timing,
                    events=events,
                    function_name=func_ref,
                    definition=m.group(0).strip(),
                )
            )
            dependencies.append(
                IRDependency(
                    source_type="trigger",
                    source_name=f"{t_schema}.{trg_name}",
                    target_type="table",
                    target_name=f"{t_schema}.{t_name}",
                    relationship="references_table",
                )
            )
            dependencies.append(
                IRDependency(
                    source_type="trigger",
                    source_name=f"{t_schema}.{trg_name}",
                    target_type="function",
                    target_name=func_ref,
                    relationship="calls_function",
                )
            )

        limitations = [
            "Database dumps do not reliably include cluster-wide roles, tablespaces, postgresql.conf settings, or installed extension binaries.",
            "Static SQL extraction identifies declared objects in the dump text and may omit objects created dynamically at runtime.",
        ]

        return NormalizedDatabaseIR(
            project_id=project_id,
            input_id=input_id,
            job_id=job_id,
            metadata=IRDatabaseMetadata(
                source_version=source_version,
                target_version=target_version,
                detected_source_pg_version=detected_pg_ver,
                dump_format=dump_format,
                encoding=encoding,
                source_type="database_dump",
                extraction_method="static_sql_parse",
            ),
            schemas=sorted(schemas_set),
            tables=tables,
            views=views,
            routines=routines,
            triggers=triggers,
            extensions=extensions,
            dependencies=dependencies,
            unknowns_and_limitations=limitations,
        )

    @classmethod
    def run_on_dump_file(
        cls,
        dump_path: Path,
        detected_format: str,
        *,
        project_id: str,
        input_id: str,
        job_id: str | None,
        source_version: str = "14",
        target_version: str = "17",
    ) -> NormalizedDatabaseIR:
        if not dump_path.exists() or not dump_path.is_file():
            raise DiscoveryError(f"Dump file not found at path: {dump_path}")

        if detected_format == "plain_sql":
            try:
                sql_text = dump_path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise DiscoveryError(f"Unable to decode plain SQL dump as UTF-8: {exc}") from exc

            return cls.extract_from_sql_text(
                sql_text,
                project_id=project_id,
                input_id=input_id,
                job_id=job_id,
                source_version=source_version,
                target_version=target_version,
                dump_format="plain_sql",
            )

        if detected_format == "custom":
            settings = get_settings()
            binary = shutil.which(settings.pg_restore_binary) or settings.pg_restore_binary
            try:
                proc = subprocess.run(
                    [binary, "-s", "-f", "-", str(dump_path)],
                    capture_output=True,
                    text=True,
                    timeout=settings.pg_restore_timeout_seconds,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise DiscoveryError(
                    f"'{settings.pg_restore_binary}' is not available to extract schema DDL from custom dump."
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise DiscoveryError("Timed out running pg_restore schema extraction.") from exc

            if proc.returncode != 0:
                err_msg = (proc.stderr or "").strip() or "pg_restore schema extraction failed."
                raise DiscoveryError(f"Custom dump schema extraction failed: {err_msg}")