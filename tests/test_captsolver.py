#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"

"""Pytest suite for the OOccupy three-tier CAPTCHA solver package.

Covers config enable/disable logic, lazy-load behavior when the underlying
third-party libraries (stealthhttp, universal-captcha-solver,
playwright-stealth) are not installed, cascade ordering through the
orchestrator (using stubs), and the ``browser_fill`` integration helpers.

No network, no browser, no LLM calls. Safe to run in CI.
"""

# ---------------------------------------------------------------------------
# Pre-populate CAPTCHA_* constants on jobapplyconf if the user hasn't yet
# added the [captcha] section to configuration.ini and the matching
# constants to jobapplyconf.py. Once the real config is in place, these
# fallbacks become no-ops.
# ---------------------------------------------------------------------------
import ooccupy_engine.configs.jobapplyconf as _jcc  # noqa: E402

for _name, _value in {
    "CAPTCHA_ENABLED": True,
    "CAPTCHA_MODE": "auto",
    "CAPTCHA_VOSK_MODEL_PATH": "",
    "CAPTCHA_NATIVE_MAX_RETRIES": 3,
    "CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC": 90.0,
    "CAPTCHA_STEALTH_ENABLED": True,
    "CAPTCHA_STEALTH_EVASIONS": "all",
    "CAPTCHA_MANUAL_FALLBACK_PROMPT": True,
}.items():
    if not hasattr(_jcc, _name):
        setattr(_jcc, _name, _value)

import asyncio  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402

from ooccupy_engine.captsolver import (  # noqa: E402
    BrowserSolveResult,
    CaptchaConfig,
    CaptchaOrchestrator,
    CaptchaOutcome,
    CaptchaPatchReport,
    NativeSolveResult,
    StealthHardener,
    StealthHttpSolver,
    UniversalCaptchaSolver,
    attempt_captcha_cascade,
    prepare_page_with_stealth,
)


# ===== Helpers =====

def _make_config(**overrides: Any) -> CaptchaConfig:
    """Build a ``CaptchaConfig`` with explicit values (avoids INI fallbacks)."""
    defaults: dict[str, Any] = dict(
        enabled=True,
        mode="auto",
        vosk_model_path="",
        native_max_retries=3,
        browser_solver_timeout_sec=90.0,
        stealth_enabled=True,
        stealth_evasions="all",
        manual_fallback_prompt=True,
    )
    defaults.update(overrides)
    return CaptchaConfig(**defaults)


class _FakeChallenge:
    """Stands in for a stealthhttp ``Challenge`` object."""

    def __init__(self, vendor: str = "recaptcha", solvability: str = "solvable"):
        self.vendor = vendor
        self.solvability = solvability


class _FakeNativeResult:
    """Stands in for a stealthhttp native-solve result."""

    def __init__(
        self,
        *,
        success: bool = True,
        token: str = "tok",
        solver: str = "native-v3",
        error: str = "",
    ):
        self.success = success
        self.token = token
        self.solver = solver
        self.error = error


class _FakeBrowserResult:
    """Stands in for a universal-captcha-solver result."""

    def __init__(
        self,
        *,
        ok: bool = True,
        token: str = "tok",
        captcha_type: str = "recaptcha",
        error: str = "",
    ):
        self.ok = ok
        self.token = token
        self.captcha_type = captcha_type
        self.error = error
        self.attempts: list[str] = []
        self.alternatives: list[str] = []


class _FakePool:
    """Stub for ``stealthhttp.solving.SolverPool``."""

    def __init__(self, result: Any):
        self._result = result
        self.calls = 0

    def solve_challenge(self, challenge: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return self._result


class _FakePage:
    """Minimal Playwright page handle for orchestrator/patch tests."""

    def __init__(self) -> None:
        self.hardened = False


class _StubNativeSolver:
    """Stub for ``StealthHttpSolver`` — always available, returns canned."""

    def __init__(self, result: NativeSolveResult):
        self._result = result
        self.calls = 0

    def is_available(self) -> bool:
        return True

    def solve_from_response(self, **kwargs: Any) -> NativeSolveResult:
        self.calls += 1
        return self._result


class _StubBrowserSolver:
    """Stub for ``UniversalCaptchaSolver`` — always available, returns canned."""

    def __init__(self, result: BrowserSolveResult, *, available: bool = True):
        self._result = result
        self._available = available
        self.calls = 0

    def is_available(self) -> bool:
        return self._available

    async def solve_page(self, page: Any) -> BrowserSolveResult:
        self.calls += 1
        return self._result


class _StubHardener:
    """Stub for ``StealthHardener`` — records how many times it ran."""

    def __init__(self, *, available: bool = True):
        self._available = available
        self.calls = 0

    def is_available(self) -> bool:
        return self._available

    async def harden(self, page: Any, *, force: bool = False) -> bool:
        self.calls += 1
        page.hardened = True
        return True

# ===== CaptchaConfig =====

def test_captcha_config_defaults() -> None:
    """``CaptchaConfig()`` builds cleanly using module-level defaults."""
    cfg = CaptchaConfig()
    assert isinstance(cfg.enabled, bool)
    assert cfg.enabled is _jcc.CAPTCHA_ENABLED
    assert cfg.mode in ("auto", "native_only", "browser_only", "disabled")


def test_captcha_config_mode_auto() -> None:
    cfg = _make_config(mode="auto")
    assert cfg.native_enabled() is True
    assert cfg.browser_enabled() is True


def test_captcha_config_mode_native_only() -> None:
    cfg = _make_config(mode="native_only")
    assert cfg.native_enabled() is True
    assert cfg.browser_enabled() is False


def test_captcha_config_mode_browser_only() -> None:
    cfg = _make_config(mode="browser_only")
    assert cfg.native_enabled() is False
    assert cfg.browser_enabled() is True


def test_captcha_config_mode_disabled() -> None:
    cfg = _make_config(mode="disabled")
    assert cfg.native_enabled() is False
    assert cfg.browser_enabled() is False


def test_captcha_config_enabled_false_blocks_both() -> None:
    cfg = _make_config(enabled=False, mode="auto")
    assert cfg.native_enabled() is False
    assert cfg.browser_enabled() is False


# ===== StealthHttpSolver (Tier 1) =====

def test_stealth_http_solver_unavailable_when_native_disabled() -> None:
    """``browser_only`` mode disables the native tier."""
    solver = StealthHttpSolver(_make_config(mode="browser_only"))
    assert solver.is_available() is False


def test_stealth_http_solver_solve_returns_error_when_unavailable() -> None:
    """Calling ``solve_from_response`` when unavailable returns a clean error."""
    solver = StealthHttpSolver(_make_config(mode="browser_only"))
    result = solver.solve_from_response(
        status_code=200, headers={}, body=b"", url="https://x"
    )
    assert result.solved is False
    assert "unavailable" in result.error.casefold()


def test_stealth_http_solver_solve_success_with_stubs() -> None:
    """With stubbed ``_identify`` + ``_pool`` the wrapper reports solved=True."""
    solver = StealthHttpSolver(_make_config(mode="auto"))
    solver._available = True  # bypass lazy import
    solver._identify = lambda sc, h, b, u: _FakeChallenge(vendor="recaptcha")
    solver._pool = _FakePool(_FakeNativeResult(
        success=True, token="abc", solver="native-v3"
    ))

    result = solver.solve_from_response(
        status_code=200, headers={}, body=b"", url="https://x"
    )
    assert result.solved is True
    assert result.token == "abc"
    assert result.solver == "native-v3"
    assert result.vendor == "recaptcha"
    assert result.attempted is True


def test_stealth_http_solver_solve_failure_sets_attempted() -> None:
    """A solver result of ``success=False`` becomes a failure with error text."""
    solver = StealthHttpSolver(_make_config(mode="auto"))
    solver._available = True
    solver._identify = lambda *a: _FakeChallenge()
    solver._pool = _FakePool(_FakeNativeResult(success=False, error="blocked"))

    result = solver.solve_from_response(
        status_code=200, headers={}, body=b"", url="https://x"
    )
    assert result.solved is False
    assert result.error == "blocked"
    assert result.attempted is True


def test_stealth_http_solver_no_challenge_returns_clean_error() -> None:
    """``identify`` returning None means "nothing to solve" (not attempted)."""
    solver = StealthHttpSolver(_make_config(mode="auto"))
    solver._available = True
    solver._identify = lambda *a: None
    solver._pool = _FakePool(None)

    result = solver.solve_from_response(
        status_code=200, headers={}, body=b"", url="https://x"
    )
    assert result.solved is False
    assert "no challenge" in result.error.casefold()
    assert result.attempted is False


# ===== UniversalCaptchaSolver (Tier 2) =====

def test_universal_solver_unavailable_when_disabled() -> None:
    """``native_only`` mode disables the browser tier."""
    solver = UniversalCaptchaSolver(_make_config(mode="native_only"))
    assert solver.is_available() is False


@pytest.mark.asyncio
async def test_universal_solver_solve_page_success() -> None:
    """A successful ``solve_captcha`` result becomes solved=True."""
    solver = UniversalCaptchaSolver(_make_config(mode="auto"))
    solver._available = True

    async def fake_solve(page: Any) -> _FakeBrowserResult:
        return _FakeBrowserResult(ok=True, token="tok", captcha_type="recaptcha")

    solver._solve_captcha = fake_solve
    result = await solver.solve_page(_FakePage())
    assert result.solved is True
    assert result.token == "tok"
    assert result.captcha_type == "recaptcha"


@pytest.mark.asyncio
async def test_universal_solver_solve_page_failure() -> None:
    """A ``ok=False`` result is propagated with its error message."""
    solver = UniversalCaptchaSolver(_make_config(mode="auto"))
    solver._available = True

    async def fake_solve(page: Any) -> _FakeBrowserResult:
        return _FakeBrowserResult(ok=False, error="all strategies failed")

    solver._solve_captcha = fake_solve
    result = await solver.solve_page(_FakePage())
    assert result.solved is False
    assert result.error == "all strategies failed"


@pytest.mark.asyncio
async def test_universal_solver_timeout() -> None:
    """A ``TimeoutError`` from the solver produces an error, not a crash."""
    solver = UniversalCaptchaSolver(_make_config(mode="auto"))
    solver._available = True

    async def raises_timeout(page: Any) -> _FakeBrowserResult:
        raise asyncio.TimeoutError("simulated")

    solver._solve_captcha = raises_timeout
    result = await solver.solve_page(_FakePage())
    assert result.solved is False
    assert "timeout" in result.error.casefold()


@pytest.mark.asyncio
async def test_universal_solver_handles_exception() -> None:
    """An arbitrary exception is captured, not propagated."""
    solver = UniversalCaptchaSolver(_make_config(mode="auto"))
    solver._available = True

    async def boom(page: Any) -> _FakeBrowserResult:
        raise RuntimeError("boom")

    solver._solve_captcha = boom
    result = await solver.solve_page(_FakePage())
    assert result.solved is False
    assert "boom" in result.error


# ===== StealthHardener (Tier 3) =====

def test_stealth_hardener_unavailable_when_disabled() -> None:
    hardener = StealthHardener(_make_config(stealth_enabled=False))
    assert hardener.is_available() is False


@pytest.mark.asyncio
async def test_stealth_hardener_harden_success() -> None:
    """``harden`` calls the underlying stealth_async and returns True."""
    hardener = StealthHardener(_make_config(stealth_enabled=True))
    hardener._available = True

    async def fake_stealth(page: Any) -> None:
        page.hardened = True

    hardener._stealth_async = fake_stealth
    page = _FakePage()
    ok = await hardener.harden(page)
    assert ok is True
    assert page.hardened is True


@pytest.mark.asyncio
async def test_stealth_hardener_returns_false_when_unavailable() -> None:
    hardener = StealthHardener(_make_config(stealth_enabled=False))
    ok = await hardener.harden(_FakePage())
    assert ok is False


# ===== CaptchaOrchestrator (cascade logic) =====

@pytest.mark.asyncio
async def test_orchestrator_native_solves_stops_cascade() -> None:
    """Native success returns immediately — browser tier never runs."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))
    orch._native = _StubNativeSolver(NativeSolveResult(
        solved=True, token="tok", solver="native-v3", vendor="recaptcha"
    ))
    orch._browser = _StubBrowserSolver(BrowserSolveResult())
    orch._hardener = _StubHardener()

    outcome = await orch.solve(
        http_response={"status_code": 200, "headers": {}, "body": b"", "url": "https://x"},
        page=_FakePage(),
    )
    assert outcome.solved is True
    assert outcome.tier_used == "native"
    assert outcome.tiers_attempted == ["native"]
    assert orch._browser.calls == 0


@pytest.mark.asyncio
async def test_orchestrator_native_fails_browser_solves() -> None:
    """Native failure escalates to the browser tier."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))
    orch._native = _StubNativeSolver(NativeSolveResult(solved=False, error="no challenge"))
    orch._browser = _StubBrowserSolver(BrowserSolveResult(solved=True, token="tok2"))
    orch._hardener = _StubHardener()

    outcome = await orch.solve(
        http_response={"status_code": 200, "headers": {}, "body": b"", "url": "https://x"},
        page=_FakePage(),
    )
    assert outcome.solved is True
    assert outcome.tier_used == "browser"
    assert outcome.tiers_attempted == ["native", "browser"]


@pytest.mark.asyncio
async def test_orchestrator_stealth_retry_solves() -> None:
    """When Tier 2 fails, Tier 3 hardens and retries the browser solver."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))
    orch._native = _StubNativeSolver(NativeSolveResult(solved=False))

    class _RetryBrowser:
        def __init__(self) -> None:
            self.calls = 0

        def is_available(self) -> bool:
            return True

        async def solve_page(self, page: Any) -> BrowserSolveResult:
            self.calls += 1
            if self.calls == 1:
                return BrowserSolveResult(solved=False, error="first attempt failed")
            return BrowserSolveResult(solved=True, token="tok3")

    orch._browser = _RetryBrowser()  # type: ignore[assignment]
    orch._hardener = _StubHardener(available=True)

    outcome = await orch.solve(
        http_response={"status_code": 200, "headers": {}, "body": b"", "url": "https://x"},
        page=_FakePage(),
    )
    assert outcome.solved is True
    assert outcome.tier_used == "stealth_retry"
    assert outcome.tiers_attempted == ["native", "browser", "stealth_retry"]
    assert orch._hardener.calls == 1


@pytest.mark.asyncio
async def test_orchestrator_all_tiers_fail() -> None:
    """When every tier fails, solved=False and error reflects the failure."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))
    orch._native = _StubNativeSolver(NativeSolveResult(solved=False, error="native failed"))
    orch._browser = _StubBrowserSolver(BrowserSolveResult(solved=False, error="browser failed"))
    orch._hardener = _StubHardener(available=False)

    outcome = await orch.solve(
        http_response={"status_code": 200, "headers": {}, "body": b"", "url": "https://x"},
        page=_FakePage(),
    )
    assert outcome.solved is False
    assert "native" in outcome.tiers_attempted
    assert "browser" in outcome.tiers_attempted
    assert "stealth_retry" not in outcome.tiers_attempted


@pytest.mark.asyncio
async def test_orchestrator_disabled_skips_all_tiers() -> None:
    """Disabled config attempts zero tiers."""
    cfg = _make_config(enabled=False, mode="disabled", stealth_enabled=False)
    orch = CaptchaOrchestrator(cfg)
    orch._native = _StubNativeSolver(NativeSolveResult(solved=True))
    orch._browser = _StubBrowserSolver(BrowserSolveResult(solved=True))
    orch._hardener = _StubHardener(available=True)

    outcome = await orch.solve(
        http_response={"status_code": 200, "headers": {}, "body": b"", "url": "https://x"},
        page=_FakePage(),
    )
    assert outcome.solved is False
    assert outcome.tiers_attempted == []


@pytest.mark.asyncio
async def test_orchestrator_harden_page_returns_false_when_disabled() -> None:
    cfg = _make_config(stealth_enabled=False)
    orch = CaptchaOrchestrator(cfg)
    result = await orch.harden_page(_FakePage())
    assert result is False


# ===== browser_fill_captcha_patch helpers =====

@pytest.mark.asyncio
async def test_prepare_stealth_returns_false_when_disabled() -> None:
    """``prepare_page_with_stealth`` short-circuits when captcha is disabled."""
    orch = CaptchaOrchestrator(_make_config(enabled=False))
    assert await prepare_page_with_stealth(_FakePage(), orch) is False


@pytest.mark.asyncio
async def test_attempt_cascade_not_detected_returns_empty_report() -> None:
    """``captcha_detected=False`` skips the orchestrator entirely."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))
    report = await attempt_captcha_cascade(
        _FakePage(), orch, captcha_detected=False
    )
    assert report.detected is False
    assert report.solved is False
    assert report.tiers_attempted == []


@pytest.mark.asyncio
async def test_attempt_cascade_disabled_returns_error_report() -> None:
    """When the solver is disabled, the report says so without invoking solve."""
    orch = CaptchaOrchestrator(_make_config(enabled=False))
    report = await attempt_captcha_cascade(
        _FakePage(), orch, captcha_detected=True
    )
    assert report.detected is True
    assert report.error == "captcha solver disabled"


@pytest.mark.asyncio
async def test_attempt_cascade_propagates_outcome() -> None:
    """The patch helper copies ``CaptchaOutcome`` fields into the report."""
    orch = CaptchaOrchestrator(_make_config(mode="auto"))

    fixed = CaptchaOutcome(
        solved=True,
        tier_used="browser",
        token="tok-from-solver",
        vendor="recaptcha",
        solver="universal-captcha-solver",
        tiers_attempted=["browser"],
    )

    async def fake_solve(**kwargs: Any) -> CaptchaOutcome:
        return fixed

    orch.solve = fake_solve  # type: ignore[method-assign]

    report = await attempt_captcha_cascade(
        _FakePage(), orch, captcha_detected=True
    )
    assert report.detected is True
    assert report.solved is True
    assert report.tier_used == "browser"
    assert report.token == "tok-from-solver"
    assert report.vendor == "recaptcha"
    assert report.solver == "universal-captcha-solver"
    assert report.tiers_attempted == ["browser"]


def test_captcha_patch_report_defaults() -> None:
    """``CaptchaPatchReport`` builds cleanly with all defaults."""
    report = CaptchaPatchReport()
    assert report.detected is False
    assert report.solved is False
    assert report.tier_used == ""
    assert report.tiers_attempted == []


# ===== Standalone runner =====
if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))