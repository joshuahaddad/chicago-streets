"""What the compiler refuses in a pipeline: each mistake is added to a copy of the workspace and must not compile.

    . ~/unindexed/blood/env.sh && python3 blood/parity/refusals.py

Python finds the same mistakes when `Block.compile` runs, when polars does, or never. The seconds are those of
`blood check` with the rest of the workspace already checked, as in an edit.
"""

import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WORKSPACE = Path(__file__).parents[1]

READS = "RecentSpeed.Reads.of(p)"
ASKED = "cs.pipeline.Times<cs.pipeline.Asked>"
# A name, the diagnostic's code, and the mistake.
MISTAKES = [
    ("asks joined at when the bus was there, not when they are asked", "type_mismatch", """
        fn oops(t: RecentSpeed, vid: [cs.frame.Id<cs.datasets.Bus>], p: cs.datasets.PingTable) -> Vec<u32> {
            cs.pipeline.as_of(t, vid, p.tmstmp)
        }"""),
    ("a feature known from when it happened, not from when it was committed", "type_mismatch", """
        struct Leaky { vid: Vec<u32>, tmstmp: cs.pipeline.Times<cs.pipeline.Happened> }
        impl cs.pipeline.Feature for Leaky {
            fn max_age() -> i64 { 1 }
            fn reach() -> i64 { 1 }
            fn known_at(t: Self) -> view cs.pipeline.Times<cs.pipeline.Known> { t.tmstmp }
        }"""),
    ("a route's speed joined by bus", "type_mismatch", f"""
        fn oops(t: RouteSpeed, vid: [cs.frame.Id<cs.datasets.Bus>], at: {ASKED}) -> Vec<u32> {{
            cs.pipeline.as_of(t, vid, at)
        }}"""),
    ("a step that reads a column it doesn't declare", "unknown_field", f"""
        fn oops(p: cs.datasets.PingTable) -> u64 {{ {READS}.rt.len() }}"""),
    ("a step given another step's table", "type_mismatch", """
        fn oops(t: RouteSpeed) -> RecentSpeed { recent_speed(RecentSpeed.Reads.of(t)) }"""),
    ("a table with no key", "derive_attr", """
        @derive(cs.pipeline.Table)
        struct Keyless { fps: Vec<f64>, known_at: cs.pipeline.Times<cs.pipeline.Known> }"""),
    ("a feature with no reach", "type_mismatch", """
        struct Short { known_at: cs.pipeline.Times<cs.pipeline.Known> }
        impl cs.pipeline.Feature for Short {
            fn max_age() -> i64 { 1 }
            fn known_at(t: Self) -> view cs.pipeline.Times<cs.pipeline.Known> { t.known_at }
        }"""),
    ("a source that nothing provides", "missing_provider", """
        test "oops" {
            let span = cs.pipeline.Span { start: 0, end: 1 }
            provide { RecentSpeeds.Live } { assert RecentSpeeds.known(span)?.vid.len() == 0 }
        }"""),
    ("two features that read each other", "provider_cycle", """
        layer A: RecentSpeeds needs { RouteSpeeds } {
            fn known(span: cs.pipeline.Span) -> RecentSpeed fails { cs.datasets.Unread } {
                RouteSpeeds.known(span)?
                fail cs.datasets.Unread { source: "", reason: "" }
            }
        }
        layer B: RouteSpeeds needs { RecentSpeeds } {
            fn known(span: cs.pipeline.Span) -> RouteSpeed fails { cs.datasets.Unread } {
                RecentSpeeds.known(span)?
                fail cs.datasets.Unread { source: "", reason: "" }
            }
        }
        test "oops" {
            provide { A, B } { RecentSpeeds.known(cs.pipeline.Span { start: 0, end: 1 })? }
        }"""),
]  # fmt: skip


def check(workspace: Path) -> tuple[str, float]:
    start = time.perf_counter()
    done = subprocess.run(["blood", "check"], cwd=workspace, capture_output=True, text=True)
    return done.stdout + done.stderr, time.perf_counter() - start


def main() -> int:
    wrong = 0
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "blood"
        shutil.copytree(WORKSPACE, copy, ignore=shutil.ignore_patterns(".blood*"))
        said, took = check(copy)
        print(f"{took:5.2f} s  first check, of it all: {said.strip().splitlines()[-1]}")
        if "ok: check" not in said:
            return 1
        mistake = copy / "src/chicago_streets/features/mistake.blood"
        for name, code, source in MISTAKES:
            mistake.write_text(f"namespace cs.features\n{source}\n")
            said, took = check(copy)
            refused = re.findall(r"(?:rejected|unsupported) ([\w ]+): (.*?)(?: \(cs| at src|$)", said, re.MULTILINE)
            codes = [found for found, _ in refused]
            wrong += code not in codes
            print(f"{took:5.2f} s  {name}:")
            for found, why in refused or [("NOT REFUSED", said)]:
                print(f"           {found}: {why}{'' if found == code else f' (not {code})'}")
    return wrong


if __name__ == "__main__":
    sys.exit(main())
