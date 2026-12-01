"""Keep the website and wiki in step with the Python code."""

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

import autobot_flow
from autobot_flow.authority.policy import Policy
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, check_plan
from autobot_flow.spec.values import FlowError

ROOT = Path(__file__).resolve().parents[3]
SITE = ROOT / "site"
WIKI = ROOT / "docs" / "wiki"
CASES: dict[str, list[dict[str, Any]]] = json.loads(
    (SITE / "cases.json").read_text(encoding="utf-8")
)
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js isn't installed")


def run_node(*arguments: str) -> str:
    assert NODE is not None
    done = subprocess.run(
        [NODE, *arguments], cwd=ROOT, capture_output=True, encoding="utf-8", timeout=60
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize("case", CASES["policy"])
def test_python_rules_match_the_site_cases(case: dict[str, Any]) -> None:
    config = WorkflowConfig(goal="Test", autonomy=case["label"], rules=case["rules"])
    decision = Policy(config).decide(case["action"], case["effect"], case["risk"], case["args"])
    assert {"outcome": decision.outcome, "reason": decision.reason} == case["expect"]


@pytest.mark.parametrize("case", CASES["plans"], ids=lambda case: case["name"])
def test_python_plan_checks_match_the_site_cases(case: dict[str, Any]) -> None:
    messages: list[str] = []
    try:
        check_plan(
            FlowPlan.model_validate(case["plan"]), tools=set(case["tools"]), models={"default"}
        )
    except FlowError as exc:
        messages = [problem.message.split(";")[0] for problem in exc.problems]
    assert messages == case["expect"]


@needs_node
def test_javascript_matches_the_site_cases() -> None:
    script = """
        const assert = require("node:assert");
        const { decide, checkPlan } = require("./site/engine.js");
        const cases = require("./site/cases.json");
        for (const item of cases.policy) assert.deepStrictEqual(decide(item), item.expect);
        for (const item of cases.plans) {
          assert.deepStrictEqual(checkPlan(item.plan, item.tools), item.expect);
        }
        console.log(cases.policy.length + cases.plans.length);
    """
    assert int(run_node("-e", script)) == len(CASES["policy"]) + len(CASES["plans"])


@needs_node
def test_timetable_and_recovery_demos() -> None:
    script = """
        const { timetable, recover } = require("./site/engine.js");
        const step = (id, minutes, after) => ({ id, minutes, after });
        const times = timetable([step("c", 2, ["a", "b"]), step("a", 4, []), step("b", 3, [])]);
        const moments = ["before", "recorded", "changed", "saved"].map(recover);
        console.log(JSON.stringify({ times, moments }));
    """
    result = json.loads(run_node("-e", script))
    assert result["times"]["c"] == {"start": 4, "end": 6}
    assert [moment["automatic"]["times"] for moment in result["moments"]] == [1, 1, 2, 1]
    assert [moment["autobot"]["times"] for moment in result["moments"]] == [1, 1, 1, 1]
    assert [moment["autobot"]["asks"] for moment in result["moments"]] == [False, True, True, False]


@needs_node
def test_the_wiki_comparison_matches_the_site() -> None:
    page = (WIKI / "Comparison.md").read_text(encoding="utf-8")
    assert run_node("scripts/make_comparison.js") == page


class _Page(HTMLParser):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.links: list[str] = []
        self.loads: list[str] = []
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "a":
            self.links.append(values["href"])
        elif tag == "link":
            self.loads.append(values["href"])
        elif "src" in values:
            self.loads.append(values["src"])


def test_site_pages_load_only_local_files_and_their_links_work() -> None:
    pages = {path.name: _Page(path) for path in SITE.glob("*.html")}
    assert set(pages) == {"index.html", "docs.html"}
    for name, page in pages.items():
        assert len(page.ids) == len(set(page.ids))
        for file in page.loads:
            assert (SITE / file).is_file(), file
        for link in page.links:
            if link.startswith("https://"):
                continue
            target, _, anchor = link.partition("#")
            target = {"": name, "./": "index.html"}.get(target, target)
            assert target in pages, link
            assert not anchor or anchor in pages[target].ids, link
    style = (SITE / "style.css").read_text(encoding="utf-8")
    assert "url(" not in style and "@import" not in style


def test_wiki_and_repo_links_work() -> None:
    pages = {path.stem: path.read_text(encoding="utf-8") for path in WIKI.glob("*.md")}
    repo = r"https://github\.com/rupakc/autobot-flow/(?:blob|tree)/main/([^)#\"\s]+)"
    for name, text in pages.items():
        for link in re.findall(r"\]\(([^)]+)\)", text):
            if link.startswith("https://"):
                continue
            target, _, anchor = link.partition("#")
            assert target in pages, f"{name}: {link}"
            headings = re.findall(r"^#+ (.+)$", pages[target], re.MULTILINE)
            anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
            assert not anchor or anchor in anchors, f"{name}: {link}"
    html = [path.read_text(encoding="utf-8") for path in SITE.glob("*.html")]
    for path in re.findall(repo, "\n".join([*pages.values(), *html])):
        assert (ROOT / path).exists(), path


def test_install_commands_use_this_version() -> None:
    version = autobot_flow.__version__
    wheel = f"/v{version}/autobot_flow-{version}-py3-none-any.whl"
    for path in (
        ROOT / "README.md",
        SITE / "index.html",
        SITE / "docs.html",
        WIKI / "Getting-Started.md",
    ):
        text = path.read_text(encoding="utf-8")
        assert wheel in text
        assert len(re.findall(r"autobot_flow-[\d.]+-py3", text)) == text.count(wheel)
