from __future__ import annotations

import json
import re
from pathlib import Path

from app.core.config import get_settings
from app.models.ir import NormalizedDatabaseIR


class IRService:
    """Persists and loads versioned NormalizedDatabaseIR artifacts."""

    @staticmethod
    def _safe_segment(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "_", value)

    @classmethod
    def artifact_path(cls, project_id: str, input_id: str, version_tag: str = "v1") -> Path:
        settings = get_settings()
        safe_proj = cls._safe_segment(project_id)
        safe_inp = cls._safe_segment(input_id)
        safe_ver = cls._safe_segment(version_tag)
        return settings.artifacts_dir / safe_proj / safe_inp / f"ir_{safe_ver}.json"

    @classmethod
    def save_ir(
        cls,
        ir: NormalizedDatabaseIR,
        version_tag: str = "v1",
    ) -> Path:
        target = cls.artifact_path(ir.project_id, ir.input_id, version_tag=version_tag)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = ir.model_dump(mode="json")
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return target

    @classmethod
    def load_ir(cls, artifact_path: Path) -> NormalizedDatabaseIR:
        raw = json.loads(artifact_path.read_text(encoding="utf-8"))
        return NormalizedDatabaseIR.model_validate(raw)