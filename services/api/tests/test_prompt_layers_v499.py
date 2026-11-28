"""ARCH-08a：Prompt 分层与日常场景工具视图的判据。"""

from __future__ import annotations

from blank_api.services.agent.graph import tool_profile
from blank_api.services.agent.prompts import (
    compose_system_prompt,
    compose_system_prompt_parts,
    compose_system_prompt_parts_sizes,
)
from blank_api.services.agent.router import LIGHT
from blank_api.services.tools.registry import PROFILE_FULL, PROFILE_LEAN


def test_daily_scene_uses_lean_tool_view() -> None:
    assert tool_profile("", daily=True) == PROFILE_LEAN
    assert tool_profile(LIGHT, daily=True) == PROFILE_LEAN


def test_non_daily_scene_keeps_existing_profiles() -> None:
    assert tool_profile("") == PROFILE_FULL
    assert tool_profile(LIGHT) == PROFILE_LEAN


def test_daily_prompt_does_not_carry_coding_instructions() -> None:
    names = [name for name, _glue, _text in compose_system_prompt_parts(None, scene="daily")]
    assert names == ["daily", "style"]
    coding = [name for name, _glue, _text in compose_system_prompt_parts(None, scene="coding")]
    assert "coding" in coding and "daily" not in coding


def test_static_prompt_is_byte_stable_across_calls() -> None:
    first = compose_system_prompt(None, scene="coding")
    second = compose_system_prompt(None, scene="coding")
    assert first == second
    sizes = compose_system_prompt_parts_sizes(None, scene="coding")
    assert sizes["head"] > 0 and sizes["coding"] > 0 and sizes["tail"] > 0
