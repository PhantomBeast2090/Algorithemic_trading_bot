"""Tests for Phase 4 agent schemas, role permissions, parameter validation, and LLM adapter."""

from __future__ import annotations

import httpx
import pytest

from agents.llm import (
    LLMUnavailableError,
    NullLLMProvider,
    OpenAICompatibleLLMProvider,
    safe_llm_suggest,
)
from agents.schemas import (
    AgentPermission,
    AgentRole,
    ParameterValidationError,
    build_strategy_from_parameters,
    hypothesis_fingerprint,
    require_permission,
    validate_candidate_parameters,
)
from strategies.registry import available_strategies, get_strategy_spec


def test_role_permissions_enforce_least_privilege() -> None:
    require_permission(AgentRole.ORCHESTRATOR, AgentPermission.PROMOTE_TO_PAPER)
    with pytest.raises(PermissionError):
        require_permission(AgentRole.REPAIR, AgentPermission.PROMOTE_TO_APPROVED)
    with pytest.raises(PermissionError):
        require_permission(AgentRole.RESEARCH, AgentPermission.PROPOSE_VERSION)
    with pytest.raises(PermissionError):
        require_permission(AgentRole.EVALUATION, AgentPermission.PROMOTE_TO_PAPER)


def test_parameter_validation_and_strategy_instantiation() -> None:
    for name in available_strategies():
        spec = get_strategy_spec(name)
        params = dict(spec.parameters_by_profile["balanced"])
        cleaned = validate_candidate_parameters(name, params)
        assert cleaned == params
        strat = build_strategy_from_parameters(name, params)
        assert strat.name == name

    # Reject unknown param, out-of-range, bool-as-int, and invariant violations.
    with pytest.raises(ParameterValidationError, match="Unknown parameter"):
        validate_candidate_parameters("sma_crossover", {"fast": 5, "slow": 20, "bogus": 1})

    with pytest.raises(ParameterValidationError, match="above max"):
        validate_candidate_parameters("sma_crossover", {"fast": 5, "slow": 500})

    with pytest.raises(ParameterValidationError, match="expects int"):
        validate_candidate_parameters("sma_crossover", {"fast": True, "slow": 20})

    with pytest.raises(ParameterValidationError, match="fast .* must be < slow"):
        validate_candidate_parameters("ema_trend_following", {"fast": 25, "slow": 15})

    with pytest.raises(ParameterValidationError, match="exit_period .* must be < entry_period"):
        validate_candidate_parameters("donchian_breakout", {"entry_period": 10, "exit_period": 12})

    with pytest.raises(ParameterValidationError, match="oversold .* must be < exit_rsi"):
        validate_candidate_parameters("rsi_mean_reversion", {"oversold": 47.0, "exit_rsi": 46.0})


def test_hypothesis_fingerprint_is_canonical() -> None:
    f1 = hypothesis_fingerprint("sma_crossover", {"fast": 5, "slow": 20})
    f2 = hypothesis_fingerprint("sma_crossover", {"slow": 20, "fast": 5})
    assert f1 == f2


def test_llm_adapter_handles_success_and_graceful_fallback() -> None:
    assert (
        safe_llm_suggest(
            NullLLMProvider(), system_prompt="sys", user_prompt="usr"
        )
        is None
    )

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Hypothesis text"}}]},
        )

    ok_llm = OpenAICompatibleLLMProvider(
        base_url="http://localhost:11434/v1",
        model="llama3",
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
    )
    assert safe_llm_suggest(ok_llm, system_prompt="s", user_prompt="u") == "Hypothesis text"

    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service unavailable")

    bad_llm = OpenAICompatibleLLMProvider(
        base_url="http://localhost:11434/v1",
        model="llama3",
        http_client=httpx.Client(transport=httpx.MockTransport(err_handler)),
    )
    with pytest.raises(LLMUnavailableError):
        bad_llm.complete(system_prompt="s", user_prompt="u")
    # safe_llm_suggest degrades gracefully to None without raising.
    assert safe_llm_suggest(bad_llm, system_prompt="s", user_prompt="u") is None
