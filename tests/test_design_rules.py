"""The code rules ruff and pyright cannot check, as tests.

Each check reads source text and returns what breaks the rule, so a test can run it on the package and on a
sample that shows it finds each form.
"""

import ast
import importlib
import inspect
import pkgutil
import re
import subprocess
import sys

import pytest
from conftest import REPO

import chicago_streets
from chicago_streets.errors import ChicagoStreetsError

PACKAGE = REPO / "src" / "chicago_streets"
# Functions that may exit, read the environment or configure logging: a command's entry point, and the one
# function every main() calls to set logging up.
MAIN = "main"
LOGGING_SETUP = "configure_logging"
LOGGING_CONFIG_CALLS = {"basicConfig", "dictConfig", "fileConfig", "addHandler", "setLevel"}
TODO = re.compile(r"\b(TODO|FIXME|XXX)\b")
ISSUE = re.compile(r"#\d+")
# A path into someone's home directory, but not a URL segment such as `.../sites/x/home/page.html`.
HOME_PATH = re.compile(r"(?:^|[\s\"'`(=:])(?:/home/\w|/Users/\w|~/)")
EMAIL = re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b")
# What reads or writes data: modules (and those inside them), and names such as `pl.read_csv` or `Path.write_text`.
# A constant of a source's module, such as `datasets.pings.MAX_LAG`, reads nothing.
DATA_MODULES = re.compile(
    r"(?!chicago_streets\.datasets\.\w+\.[A-Z][A-Z0-9_]*$)"
    r"(psycopg\w*|adbc_\w+|sqlalchemy|redis|httpx|chicago_streets\.(database|datasets|asks))(\.|$)"
)
# A source, a feature or a module of them, but not a module's constant or what a batch feature is declared with.
STEPS = re.compile(
    r"(?!chicago_streets(\.\w+){2,3}\.[A-Z][A-Z0-9_]*$)"
    r"(?!chicago_streets\.features\.batch\.table\.(span|stored)$)"
    r"chicago_streets\.(datasets|features)(\.|$)"
)
# The leak tests can't see what a query in a feature reads, so only this module of features has any.
FEATURE_TABLE = PACKAGE / "features" / "batch" / "table.py"
DATA_NAMES = re.compile(r"open|(read|scan|write|sink)_\w+")


def package_sources():
    return {path.relative_to(REPO): path.read_text() for path in PACKAGE.rglob("*.py")}


def unfrozen_dataclasses(source):
    """The names of the classes in `source` whose @dataclass is not `frozen=True, kw_only=True`."""
    bad = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            target = call.func if call else decorator
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
            if name != "dataclass":
                continue
            keywords = {k.arg: k.value for k in call.keywords} if call else {}
            if not all(
                isinstance(keywords.get(k), ast.Constant) and keywords[k].value is True for k in ("frozen", "kw_only")
            ):
                bad.append(node.name)
    return bad


def private_module_functions(source):
    """The module-level functions in `source` whose name starts with an underscore."""
    return [
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("_")
    ]


def enclosing_functions(tree):
    """{node: name of the innermost function around it, or None at module level}, for every node in `tree`."""
    owner = {}

    def visit(node, function):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else function
            owner[child] = inner
            visit(child, inner)

    visit(tree, None)
    return owner


def is_main_guard(node):
    """True for `if __name__ == "__main__":`."""
    test = node.test if isinstance(node, ast.If) else None
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def attribute_name(node):
    """`exit` for `sys.exit`, `environ` for `os.environ`; None for anything that isn't an attribute or name."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def calls_outside(source, names, allowed):
    """(line, name) for each call of one of `names`, or use of `os.environ`, outside a function in `allowed`.

    A module-level `if __name__ == "__main__":` block counts as `main`.
    """
    tree = ast.parse(source)
    owner = enclosing_functions(tree)
    guarded = {id(n) for guard in tree.body if is_main_guard(guard) for n in ast.walk(guard)}
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = attribute_name(node.func)
        elif isinstance(node, ast.Attribute) and node.attr == "environ":
            name = "environ"
        else:
            continue
        if name in names and owner.get(node) not in allowed and not (MAIN in allowed and id(node) in guarded):
            bad.append((node.lineno, name))
    return sorted(set(bad))


def loggers_not_by_module_name(source):
    """Lines that call `getLogger` with anything but `__name__`, outside the logging set-up function."""
    tree = ast.parse(source)
    owner = enclosing_functions(tree)
    bad = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and attribute_name(node.func) == "getLogger"):
            continue
        by_module = len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "__name__"
        if not by_module and owner.get(node) != LOGGING_SETUP:
            bad.append(node.lineno)
    return bad


def todos_without_an_issue(text):
    """The line numbers in `text` with a TODO, FIXME or XXX that cites no issue (`#43`)."""
    return [n for n, line in enumerate(text.splitlines(), 1) if TODO.search(line) and not ISSUE.search(line)]


def personal_details(text):
    """(line number, what) for each home-directory path or email address in `text`."""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        found += [(n, "home path")] * bool(HOME_PATH.search(line)) + [(n, "email")] * bool(EMAIL.search(line))
    return found


def imports(source):
    """(line, dotted name) for each module or name `source` imports: `from a import b` gives `a.b`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            # A relative import is read as one from the top of the package.
            parts = ["chicago_streets"] * bool(node.level) + [node.module] * bool(node.module)
            found += [(node.lineno, ".".join([*parts, alias.name])) for alias in node.names]
    return found


def data_access(source):
    """(line, name) for each import that reads or writes data, and each use of a name that does."""
    names = [
        (node.lineno, attribute_name(node))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute | ast.Name)
    ]
    bad = [(line, name) for line, name in imports(source) if DATA_MODULES.match(name)]
    bad += [(line, name) for line, name in imports(source) if DATA_NAMES.fullmatch(name.rpartition(".")[2])]
    return sorted({*bad, *((line, name) for line, name in names if DATA_NAMES.fullmatch(name))})


def test_every_dataclass_is_frozen_and_keyword_only():
    # Frozen: a function it is passed to can't change it. Keyword-only: a call can't swap two same-typed fields.
    bad = [f"{path}: {name}" for path, source in package_sources().items() for name in unfrozen_dataclasses(source)]
    assert bad == []


def test_the_dataclass_check_finds_each_form():
    source = """
import dataclasses
from dataclasses import dataclass
@dataclass
class A: pass
@dataclass(frozen=True)
class B: pass
@dataclasses.dataclass(kw_only=True)
class C: pass
@dataclass(frozen=True, kw_only=True)
class D: pass
"""
    assert unfrozen_dataclasses(source) == ["A", "B", "C"]


def test_no_module_level_function_has_a_leading_underscore():
    bad = [f"{path}: {name}" for path, source in package_sources().items() for name in private_module_functions(source)]
    assert bad == []


def test_the_underscore_check_skips_methods_and_nested_functions():
    source = """
def _helper(): pass
async def _fetch(): pass
def public():
    def _inner(): pass
class A:
    def _method(self): pass
"""
    assert private_module_functions(source) == ["_helper", "_fetch"]


def test_only_main_exits_and_reads_the_environment():
    bad = [
        f"{path}:{line} {name}"
        for path, source in package_sources().items()
        for line, name in calls_outside(source, {"exit", "environ", "getenv"}, {MAIN})
    ]
    assert bad == []


def test_only_main_configures_logging():
    bad = [
        f"{path}:{line} {name}"
        for path, source in package_sources().items()
        for line, name in calls_outside(source, LOGGING_CONFIG_CALLS, {MAIN, LOGGING_SETUP})
    ]
    bad += [
        f"{path}:{line} getLogger"
        for path, source in package_sources().items()
        for line in loggers_not_by_module_name(source)
    ]
    assert bad == []


def test_the_main_checks_find_each_form():
    source = """
import logging, os, sys
TOKEN = os.environ["X"]
logger = logging.getLogger(__name__)
other = logging.getLogger("httpx")
def run():
    sys.exit(1)
    os.getenv("Y")
    logging.basicConfig()
def configure_logging():
    logging.getLogger("httpx").setLevel(logging.WARNING)
def main():
    os.environ.get("Z")
    logging.basicConfig()
    return 0
if __name__ == "__main__":
    sys.exit(main())
"""
    exits = calls_outside(source, {"exit", "environ", "getenv"}, {MAIN})
    logging_calls = calls_outside(source, LOGGING_CONFIG_CALLS, {MAIN, LOGGING_SETUP})
    assert (exits, logging_calls, loggers_not_by_module_name(source)) == (
        [(3, "environ"), (7, "exit"), (8, "getenv")],
        [(9, "basicConfig")],
        [5],
    )


@pytest.mark.parametrize("package", ["features", "evaluation"])
def test_only_datasets_reads_data_to_model_with(package):
    # A feature gets its inputs as arguments, so a training set, a live request and a test can each give it theirs.
    bad = [
        f"{path.relative_to(REPO)}:{line} {name}"
        for path in (PACKAGE / package).rglob("*.py")
        if path != FEATURE_TABLE
        for line, name in data_access(path.read_text())
    ]
    assert bad == []


def test_the_data_access_check_finds_each_form():
    source = """
import psycopg, adbc_driver_postgresql.dbapi
import polars as pl
from sqlalchemy import text
from redis.asyncio import Redis
import httpx as http
from chicago_streets import contracts, database, datasets
from chicago_streets.datasets.pings import MAX_LAG, pings
from ..datasets import pings
from polars import read_csv as load
def feature(pings, path):
    pl.scan_parquet("x")
    reader = pl.read_database_uri
    pings.sink_parquet("x")
    pings.collect().write_csv("x")
    path.read_text()
    path.write_bytes(b"")
    path.open()
    open("x")
    return pings.select(pl.col("read_at"), open_at="x")
"""
    assert data_access(source) == [
        (2, "adbc_driver_postgresql.dbapi"),
        (2, "psycopg"),
        (4, "sqlalchemy.text"),
        (5, "redis.asyncio.Redis"),
        (6, "httpx"),
        (7, "chicago_streets.database"),
        (7, "chicago_streets.datasets"),
        (8, "chicago_streets.datasets.pings.pings"),
        (9, "chicago_streets.datasets.pings"),
        (10, "polars.read_csv"),
        (12, "scan_parquet"),
        (13, "read_database_uri"),
        (14, "sink_parquet"),
        (15, "write_csv"),
        (16, "read_text"),
        (17, "write_bytes"),
        (18, "open"),
        (19, "open"),
    ]


def imported_steps(source):
    """(line, name) for each import from `features` or `datasets` that isn't a module's constant."""
    return [(line, name) for line, name in imports(source) if STEPS.match(name)]


def test_steps_import_no_other_step():
    # Sources and features meet in a pipeline, on contracts, so either can be swapped without the other knowing.
    bad = [
        f"{path.relative_to(REPO)}:{line} {name}"
        for package in ("datasets", "features")
        for path in (PACKAGE / package).rglob("*.py")
        for line, name in imported_steps(path.read_text())
    ]
    assert bad == []


def test_the_step_check_finds_each_form():
    source = """
from chicago_streets import contracts, features
from chicago_streets.datasets.pings import MAX_LAG, pings
from chicago_streets.features.streaming.recent_speed import WINDOW, recent_speed
from chicago_streets.features.batch.table import REACH, add_day, span, stored
import chicago_streets.datasets.pings
from ..features import recent_speed
"""
    assert imported_steps(source) == [
        (2, "chicago_streets.features"),
        (3, "chicago_streets.datasets.pings.pings"),
        (4, "chicago_streets.features.streaming.recent_speed.recent_speed"),
        (5, "chicago_streets.features.batch.table.add_day"),
        (6, "chicago_streets.datasets.pings"),
        (7, "chicago_streets.features.recent_speed"),
    ]


# Each imports only the ones before it, so none knows a source, a feature or what runs a pipeline.
LAYERS = ["errors", "contracts", "pipeline", "join", "asks"]


@pytest.mark.parametrize("layer", LAYERS)
def test_a_layer_imports_only_the_ones_before_it(layer):
    before = {f"chicago_streets.{name}" for name in LAYERS[: LAYERS.index(layer)]}
    ours = {name for _, name in imports((PACKAGE / f"{layer}.py").read_text()) if name.startswith("chicago_streets")}
    assert {name.rpartition(".")[0] for name in ours} <= before


def loaded_after(code):
    """The modules a new Python has loaded once it has run `code`."""
    command = [sys.executable, "-c", f"{code}\nimport sys\nprint(*sys.modules)"]
    return set(subprocess.run(command, capture_output=True, text=True, check=True).stdout.split())


def test_importing_a_sources_constant_loads_no_other_source():
    loaded = loaded_after("from chicago_streets.datasets.pings import MAX_LAG")
    sources = {name for name in loaded if name.startswith("chicago_streets.datasets.")}
    assert sources == {"chicago_streets.datasets.pings"}


def test_the_ingest_image_needs_nothing_from_the_orchestration_group():
    # The image is built without the group. It runs `ingest`, and `labels` by hand.
    code = """
import importlib, pkgutil
from chicago_streets import ingest, labels
for package in (ingest, labels):
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        importlib.import_module(info.name)
"""
    loaded = loaded_after(code)
    assert "chicago_streets.ingest.bus_tracker.poller" in loaded
    assert {name.partition(".")[0] for name in loaded} & {"dagster", "hamilton", "pandas"} == set()


def test_every_exception_derives_from_the_package_base():
    # Importing every module also shows that none does work at import time: none needs the environment.
    bad = []
    for info in pkgutil.walk_packages(chicago_streets.__path__, "chicago_streets."):
        module = importlib.import_module(info.name)
        for name, value in inspect.getmembers(module, inspect.isclass):
            defined_here = value.__module__ == module.__name__
            if defined_here and issubclass(value, BaseException) and not issubclass(value, ChicagoStreetsError):
                bad.append(f"{module.__name__}.{name}")
    assert bad == []


def test_every_todo_cites_an_issue():
    paths = [*PACKAGE.rglob("*.py"), *(REPO / "tests").glob("*.py")]
    bad = [
        f"{p.relative_to(REPO)}:{n}"
        for p in paths
        if p.name != __file__.split("/")[-1]
        for n in todos_without_an_issue(p.read_text())
    ]
    assert bad == []


def test_the_todo_check_needs_an_issue_number():
    assert todos_without_an_issue("x = 1  # TODO: retry\ny = 2  # TODO(#43): retry\nz = 3  # FIXME later") == [1, 3]


def test_no_tracked_file_holds_a_home_path_or_an_email():
    # The repo is public: nothing personal goes in it.
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    bad = []
    for name in files:
        path = REPO / name
        if name == "uv.lock" or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        bad += [f"{name}:{line} {what}" for line, what in personal_details(text)]
    assert bad == []


def test_the_personal_details_check_finds_paths_and_emails_but_not_urls():
    # Built from parts, so this file doesn't hold what the scan looks for.
    home, tilde, at = "/" + "home", "~" + "/", "@" + "example.com"
    text = f"see {home}/alice/key\nopen {tilde}notes\nhttps://example.org/sites/x{home}/page.html\nmail a.b{at}\n"
    assert personal_details(text) == [(1, "home path"), (2, "home path"), (4, "email")]
