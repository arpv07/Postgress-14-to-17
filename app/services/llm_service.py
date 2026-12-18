from __future__ import annotations

import json
import re
import time
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field, ValidationError

from app.core.config import get_settings
from app.models.compatibility import CompatibilityReport


class LlmAdvisoryItem(BaseModel):
    object_name: str = Field(..., min_length=1)
    rule_id: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)
    suggested_sql_idea: str = Field(..., min_length=1)
    migration_recommendation: str = Field(..., min_length=1)
    proposal_only: bool = True
    requires_human_review: bool = True


class LlmAdvisoryPayload(BaseModel):
    items: list[LlmAdvisoryItem] = Field(default_factory=list)
    overall_guidance: str = ""


class LlmAdvisoryResult(BaseModel):
    provider_used: str
    model_used: str | None = None
    llm_invoked: bool
    validation_passed: bool
    fallback_reason: str | None = None
    proposal_only: bool = True
    requires_human_review: bool = True
    overall_guidance: str = ""
    items: list[LlmAdvisoryItem] = Field(default_factory=list)


class LLMProvider(Protocol):
    name: str

    def generate_json(self, system_prompt: str, user_prompt: str) -> str:
        ...


class NullLLMProvider:
    name = "none"

    def generate_json(self, system_prompt: str, user_prompt: str) -> str:
        return json.dumps({"items": [], "overall_guidance": "LLM disabled; deterministic rules only."})


class OpenAICompatibleHTTPProvider:
    name = "openai_compatible"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: int = 20,
        name: str = "openai_compatible",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.name = name

    def generate_json(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        for attempt in range(3):
            req = Request(
                url=url,
                data=body_bytes,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
            )
            try:
                with urlopen(req, timeout=self.timeout_seconds) as resp:
                    raw_text = resp.read().decode("utf-8")
                break
            except HTTPError as exc:
                if exc.code not in {429, 500, 502, 503, 504} or attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        parsed = json.loads(raw_text)
        choices = parsed.get("choices") or []


class LLMService:
    """Produces schema-validated LLM migration advisory separate from deterministic rules."""

    SYSTEM_PROMPT = (
        "You are a PostgreSQL 14-to-17 migration advisor. "
        "Return ONLY a valid JSON object matching: "
        '{"overall_guidance": string, "items": [{"object_name": string, "rule_id": string, '
        '"explanation": string, "suggested_sql_idea": string, "migration_recommendation": string, '
        '"proposal_only": true, "requires_human_review": true}]}. '
        "Never claim changes are verified or safe to run automatically without review."
    )

    @staticmethod
    def _extract_json_object(raw: str) -> dict[str, Any]:
        cleaned = raw.strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL | re.IGNORECASE)
        if fenced:
            cleaned = fenced.group(1)
        data = json.loads(cleaned)
        if not isinstance(data, dict):
            raise ValueError("Top-level LLM JSON output must be an object.")
        return data

    @staticmethod
    def _build_deterministic_draft(compat_report: CompatibilityReport) -> LlmAdvisoryPayload:
        items: list[LlmAdvisoryItem] = []
        for finding in compat_report.findings:
            items.append(
                LlmAdvisoryItem(
                    object_name=finding.object_name,
                    rule_id=finding.rule_id,
                    explanation=finding.issue_description,
                    suggested_sql_idea=f"-- Reviewable draft only: {finding.recommended_action}",
                    migration_recommendation=finding.recommended_action,
                    proposal_only=True,
                    requires_human_review=True,
                )
            )
        return LlmAdvisoryPayload(
            items=items,
            overall_guidance=(
                "Generated from deterministic compatibility findings. "
                "All SQL ideas are reviewable proposals and require human/DBA verification."
            ),
        )

    @classmethod
    def generate_advisory(
        cls,
        compat_report: CompatibilityReport,
        *,
        use_llm: bool = True,
        provider: LLMProvider | None = None,
    ) -> LlmAdvisoryResult:
        settings = get_settings()
        fallback_payload = cls._build_deterministic_draft(compat_report)

        if provider is None and (not use_llm or not settings.llm_enabled):
            return LlmAdvisoryResult(
                provider_used="none",
                model_used=None,
                llm_invoked=False,
                validation_passed=True,
                fallback_reason="LLM integration is disabled or not requested; deterministic advisory returned.",
                overall_guidance=fallback_payload.overall_guidance,
                items=fallback_payload.items,
            )

        user_prompt = json.dumps(
            {
                "source_version": compat_report.source_version,
                "target_version": compat_report.target_version,
                "findings": [f.model_dump(mode="json") for f in compat_report.findings],
            }
        )

        provider_chain: list[LLMProvider] = []
        if provider is not None:
            provider_chain.append(provider)
        else:
            supported = {"openai", "openai_compatible", "groq", "openrouter", "gemini"}
            if settings.llm_api_key and settings.llm_provider in supported:
                provider_chain.append(
                    OpenAICompatibleHTTPProvider(
                        base_url=settings.llm_base_url,
                        api_key=settings.llm_api_key,
                        model=settings.llm_model,
                        timeout_seconds=settings.llm_timeout_seconds,
                        name=settings.llm_provider,
                    )
                )
            if (
                settings.llm_fallback_enabled
                and settings.llm_fallback_api_key
                and settings.llm_fallback_provider in supported
            ):
                provider_chain.append(
                    OpenAICompatibleHTTPProvider(
                        base_url=settings.llm_fallback_base_url,
                        api_key=settings.llm_fallback_api_key,
                        model=settings.llm_fallback_model,
                        timeout_seconds=settings.llm_fallback_timeout_seconds,
                        name=settings.llm_fallback_provider,
                    )
                )

        if not provider_chain:
            return LlmAdvisoryResult(
                provider_used=settings.llm_provider,
                model_used=settings.llm_model,
                llm_invoked=False,
                validation_passed=True,
                fallback_reason="No LLM API key configured; returned deterministic advisory fallback.",
                overall_guidance=fallback_payload.overall_guidance,
                items=fallback_payload.items,
            )

        failures: list[str] = []
        for active_provider in provider_chain:
            try:
                raw_output = active_provider.generate_json(cls.SYSTEM_PROMPT, user_prompt)
                parsed_dict = cls._extract_json_object(raw_output)
                validated = LlmAdvisoryPayload.model_validate(parsed_dict)
                enforced_items = [
                    item.model_copy(update={"proposal_only": True, "requires_human_review": True})
                    for item in validated.items
                ]
                return LlmAdvisoryResult(
                    provider_used=active_provider.name,
                    model_used=getattr(active_provider, "model", settings.llm_model),
                    llm_invoked=True,
                    validation_passed=True,
                    fallback_reason=None,
                    proposal_only=True,
                    requires_human_review=True,
                    overall_guidance=validated.overall_guidance,
                    items=enforced_items,
                )
            except (ValueError, KeyError, TypeError, ValidationError, HTTPError, URLError, OSError) as exc:
                failures.append(f"{active_provider.name}: {exc}")

        last_provider = provider_chain[-1]
        return LlmAdvisoryResult(
            provider_used=last_provider.name,
            model_used=getattr(last_provider, "model", settings.llm_model),
            llm_invoked=True,
            validation_passed=False,
            fallback_reason=(
                "LLM providers failed "
                f"({'; '.join(failures)}); used deterministic fallback."
            ),
            proposal_only=True,
            requires_human_review=True,
            overall_guidance=fallback_payload.overall_guidance,
            items=fallback_payload.items,
        )