"""The simulated twin of the sandbox. It never creates a process, a container or a probe.

``prepare`` runs the pure parts for real (profile choice, the untrusted-code rule, a file lookup
for a container runtime, and the list of limits this platform can't enforce). It does not render
or confine the example values a simulation invents, which would produce false refusals.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from pydantic import JsonValue

from autobot_flow.sandbox.capabilities import (
    RUNTIME_HINT,
    Platform,
    detect_platform,
    expected_gaps,
    find_runtime,
    local_capabilities,
)
from autobot_flow.sandbox.runtime import PreparedCall, check_untrusted, profile_for
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.flow import Effect
from autobot_flow.spec.sandbox import SandboxConfig

__all__ = ["SimulatedSandbox"]


class SimulatedSandbox:
    """Same ``prepare`` and ``run`` as ``Sandbox``, with nothing underneath."""

    def __init__(self, config: SandboxConfig, root: Path, platform: Platform | None = None) -> None:
        self.config = config
        self.root = root
        self._platform = platform or detect_platform()

    def prepare(
        self,
        tool: str,
        template: CommandTemplate,
        effect: Effect,
        arguments: Mapping[str, JsonValue],
    ) -> PreparedCall:
        profile = profile_for(self.config, tool, template)
        settings = profile.settings
        check_untrusted(template, profile)
        if settings.isolation == "container":
            name = "container"
            gaps = {} if find_runtime() else {"container": RUNTIME_HINT}
        else:
            name = "local"
            gaps = expected_gaps(settings, local_capabilities(self._platform))
        return PreparedCall(
            tool,
            template.argv,
            {},
            None,
            profile,
            name,
            gaps,
            template.success_codes,
            template.no_change_codes,
            effect,
            template.trust,
            simulated=True,
        )

    async def run(self, prepared: PreparedCall) -> dict[str, JsonValue]:
        prepared.record.update({"status": "simulated", "simulated": True})
        return {"exit_code": 0, "stdout": "", "stderr": "", "truncated": False, "simulated": True}
