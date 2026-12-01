import pytest
from pydantic import ValidationError

from autobot_flow.spec.config import WorkflowConfig, load_config
from autobot_flow.spec.values import FlowError


def cfg(**mcp):
    return {"goal": "g", "mcp": mcp}


def test_goal_only_config_has_no_servers():
    assert WorkflowConfig.model_validate({"goal": "g"}).mcp == {}


def test_stdio_and_http_servers_load(tmp_path):
    path = tmp_path / "autobot.yaml"
    path.write_text(
        "goal: g\n"
        "mcp:\n"
        "  tracker:\n"
        "    command: [uvx, tracker-mcp]\n"
        "    env_from: [TRACKER_TOKEN]\n"
        "    timeout: 60\n"
        "    facts:\n"
        "      'get_*': {effect: read, risk: low}\n"
        "  docs:\n"
        "    url: https://mcp.example.com/mcp\n"
        "    headers_from: {Authorization: DOCS_AUTH}\n"
    )
    config = load_config(path)
    assert config.mcp["tracker"].command == ["uvx", "tracker-mcp"]
    assert config.mcp["tracker"].expose == ["*"]
    assert config.mcp["tracker"].facts["get_*"].effect == "read"
    assert config.mcp["docs"].timeout == 120.0


@pytest.mark.parametrize(
    "server",
    [
        {},  # neither
        {"command": ["a"], "url": "https://x.example/mcp"},  # both
        {"command": []},
        {"command": ["a", ""]},
        {"url": "http://example.com/mcp"},  # plain http, not local
        {"url": "ftp://example.com/mcp"},
        {"command": ["a"], "headers_from": {"X": "Y"}},
        {"url": "https://x.example/mcp", "env_from": ["A"]},
        {"command": ["a"], "env_from": ["not a name"]},
        {"url": "https://x.example/mcp", "headers_from": {"bad header": "A"}},
        {"url": "https://x.example/mcp", "headers_from": {"X": "not a name"}},
        {"command": ["a"], "timeout": 0},
        {"command": ["a"], "timeout": 4000},
        {"command": ["a"], "expose": []},
        {"command": ["a"], "extra": 1},
    ],
)
def test_bad_servers_are_rejected(server):
    with pytest.raises(Exception) as caught:
        WorkflowConfig.model_validate(cfg(tracker=server))
    assert caught.type.__name__ in {"ValidationError", "FlowError"}


@pytest.mark.parametrize("name", ["Tracker", "a.b", "1a", "", "x" * 33, "a b"])
def test_bad_server_names_are_rejected(name):
    with pytest.raises(ValidationError):
        WorkflowConfig.model_validate(cfg(**{name: {"command": ["a"]}}))


def test_http_to_localhost_is_allowed():
    for url in ("http://localhost:8000/mcp", "http://127.0.0.1:8000/mcp", "http://[::1]:8/mcp"):
        assert WorkflowConfig.model_validate(cfg(s={"url": url})).mcp["s"].url == url


def test_env_from_holds_names_round_trips_and_dumps_no_secret(monkeypatch):
    monkeypatch.setenv("TRACKER_TOKEN", "secret-value-123")
    config = WorkflowConfig.model_validate(cfg(t={"command": ["a"], "env_from": ["TRACKER_TOKEN"]}))
    assert config.mcp["t"].env_from == ["TRACKER_TOKEN"]
    dumped = config.model_dump_json()
    assert "secret-value-123" not in dumped
    assert WorkflowConfig.model_validate_json(dumped) == config


def test_bad_url_forms_are_rejected_without_leaking():
    for url in (
        "https://u:p@x.example/mcp",
        "https:///mcp",
        "https://x.example:99999/mcp",
        "https://x y/mcp",
    ):
        with pytest.raises(ValidationError) as caught:
            WorkflowConfig.model_validate(cfg(s={"url": url}))
        text = str(caught.value) + repr(caught.value.errors(include_input=False, include_url=False))
        for leaked in (url, url.removeprefix("https://"), "x.example", "u:p", "x y", "99999"):
            assert leaked not in text


def test_integer_timeout_is_accepted():
    assert (
        WorkflowConfig.model_validate(cfg(s={"command": ["a"], "timeout": 60})).mcp["s"].timeout
        == 60.0
    )


def test_url_server_rejects_cwd_and_env():
    for extra in ({"cwd": "/tmp"}, {"env": {"A": "b"}}):
        with pytest.raises(ValidationError):
            WorkflowConfig.model_validate(cfg(s={"url": "https://x.example/mcp", **extra}))


def test_flow_error_from_load_config(tmp_path):
    path = tmp_path / "autobot.yaml"
    path.write_text("goal: g\nmcp:\n  Bad: {command: [a]}\n")
    with pytest.raises(FlowError):
        load_config(path)
