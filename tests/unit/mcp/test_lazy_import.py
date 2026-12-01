import subprocess
import sys

CODE = (
    "import sys\n"
    "import autobot_flow\n"
    "from autobot_flow import Workflow, tool, ToolError, FlowError\n"
    "import autobot_flow.app.cli, autobot_flow.app.simulate, autobot_flow.app.workflow\n"
    "import autobot_flow.adapters.registry\n"
    "assert 'mcp' not in sys.modules, sorted(m for m in sys.modules if m.startswith('mcp'))\n"
)


def test_base_imports_never_load_the_mcp_package() -> None:
    result = subprocess.run([sys.executable, "-I", "-c", CODE], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
