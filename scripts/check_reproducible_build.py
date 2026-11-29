"""The image must not depend on the time it was built.

Checks, each finding with file and line:

- every `pip install` in a tracked `Dockerfile*` has `--no-compile` and is
  followed in the same `RUN` by `python -m compileall` with
  `--invalidation-mode unchecked-hash` or `checked-hash`; a `compileall`
  without one of these writes the source modification time into the `.pyc`
  header;
- every stage that runs `pip` or `useradd` declares `ARG SOURCE_DATE_EPOCH`
  before its first `RUN`, so the steps that write a date use the commit time;
- `make image` passes `--build-arg SOURCE_DATE_EPOCH`;
- the release workflow's build step passes `SOURCE_DATE_EPOCH` as build
  argument and as environment variable and exports with
  `rewrite-timestamp=true`.

Usage:
    uv run python scripts/check_reproducible_build.py [--dockerfile FILE ...]

Without `--dockerfile` every tracked or new Dockerfile, the Makefile and
.github/workflows/release.yml are read.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 1024 * 1024
ARG_NAME = "SOURCE_DATE_EPOCH"
BUILD_ACTION = "docker/build-push-action"

_INSTRUCTION = re.compile(r"^\s*(?P<word>[A-Za-z]+)(?:\s+(?P<rest>.*))?$", re.DOTALL)
_HEREDOC = re.compile(r"<<-?\s*[\"']?(?P<end>[A-Za-z_][A-Za-z0-9_]*)[\"']?")
_PIP_INSTALL = re.compile(r"\bpip[0-9.]*\s+install\b")
_COMPILEALL = re.compile(r"\bpython[0-9.]*\s+-m\s+compileall\b")
_HASH_MODE = re.compile(r"--invalidation-mode(?:=|\s+)(?:unchecked-hash|checked-hash)\b")
# One shell command ends at a separator; the check of a command's options
# looks at that command only.
_SEPARATOR = re.compile(r"&&|\|\||[;|\n]")
_USERADD = re.compile(r"\b(?:useradd|adduser|groupadd|addgroup)\b")
_ARG = re.compile(rf"^(?:{ARG_NAME})(?:=.*)?$")
_MAKE_RULE = re.compile(r"^(?P<target>[A-Za-z0-9_.-]+)\s*:(?!=)")


@dataclass(frozen=True)
class Instruction:
    line: int
    word: str
    rest: str


def _display(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def instructions(text: str) -> list[Instruction]:
    """Logical instructions with the line they start on.

    Continuation lines (`\\` at the end) are joined, comment lines inside a
    continuation are dropped as Docker does, a heredoc body belongs to its
    instruction. The escape directive is not supported (backslash only).
    """
    lines = text.splitlines()
    result: list[Instruction] = []
    index = 0
    while index < len(lines):
        start = index
        line = lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [line]
        while parts[-1].endswith("\\") and index < len(lines):
            parts[-1] = parts[-1][:-1]
            following = lines[index]
            index += 1
            if following.lstrip().startswith("#"):
                parts.append("\\")
                continue
            parts.append(following)
        joined = " ".join(p for p in parts if p != "\\")
        for heredoc in _HEREDOC.finditer(joined):
            body: list[str] = []
            while index < len(lines) and lines[index].strip() != heredoc["end"]:
                body.append(lines[index])
                index += 1
            index += 1
            joined += "\n" + "\n".join(body)
        found = _INSTRUCTION.match(joined)
        if found is None:
            continue
        result.append(Instruction(start + 1, found["word"].upper(), (found["rest"] or "").strip()))
    return result


def _command(rest: str) -> str:
    """The shell text of a RUN: options removed, exec form joined."""
    words = rest
    while words.startswith("--"):
        _, _, words = words.partition(" ")
        words = words.lstrip()
    if words.startswith("["):
        try:
            parsed = json.loads(words)
        except json.JSONDecodeError:
            return words
        if isinstance(parsed, list):
            return " ".join(str(p) for p in parsed)
    return words


def _segment(command: str, start: int) -> str:
    """The one shell command that starts at `start`."""
    end = _SEPARATOR.search(command, start)
    return command[start : end.start() if end else len(command)]


def _check_run(command: str, where: str) -> list[str]:
    problems: list[str] = []
    for pip in _PIP_INSTALL.finditer(command):
        if "--no-compile" not in _segment(command, pip.start()).split():
            problems.append(
                f"{where}: pip install without --no-compile writes timestamp-based byte code"
            )
        elif not _COMPILEALL.search(command, pip.end()):
            problems.append(
                f"{where}: pip install --no-compile is not followed by python -m compileall"
                " in the same RUN"
            )
    for compileall in _COMPILEALL.finditer(command):
        if not _HASH_MODE.search(_segment(command, compileall.start())):
            problems.append(
                f"{where}: compileall without --invalidation-mode unchecked-hash or"
                " checked-hash writes the source modification time"
            )
    return problems


def check_dockerfile(path: Path, root: Path = REPO_ROOT) -> list[str]:
    name = _display(path, root)
    if path.stat().st_size > MAX_BYTES:
        return [f"{name}: larger than {MAX_BYTES} bytes"]
    problems: list[str] = []
    stage: list[Instruction] = []
    stages: list[list[Instruction]] = []
    for instruction in instructions(path.read_text(encoding="utf-8")):
        if instruction.word == "FROM":
            stage = []
            stages.append(stage)
        stage.append(instruction)
    for instructions_of_stage in stages:
        runs = [i for i in instructions_of_stage if i.word == "RUN"]
        for run in runs:
            problems.extend(_check_run(_command(run.rest), f"{name}:{run.line}"))
        needs_arg = any(
            _PIP_INSTALL.search(_command(r.rest)) or _USERADD.search(_command(r.rest)) for r in runs
        )
        if not needs_arg:
            continue
        first_run = runs[0]
        declared = any(
            i.word == "ARG" and i.line < first_run.line and _ARG.match(i.rest)
            for i in instructions_of_stage
        )
        if not declared:
            problems.append(
                f"{name}:{first_run.line}: ARG {ARG_NAME} is not declared before the first RUN"
                " of the stage, which runs pip or useradd"
            )
    return problems


def check_makefile(path: Path, root: Path = REPO_ROOT) -> list[str]:
    """`make image` passes the commit time as build argument."""
    name = _display(path, root)
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, start=1):
        rule = _MAKE_RULE.match(line)
        if rule is None or rule["target"] != "image":
            continue
        recipe: list[str] = []
        for following in lines[number:]:
            if not following.startswith("\t") and not (recipe and recipe[-1].endswith("\\")):
                break
            recipe.append(following)
        if f"--build-arg {ARG_NAME}=" in " ".join(recipe):
            return []
        return [f"{name}:{number}: make image does not pass --build-arg {ARG_NAME}"]
    return [f"{name}: no rule for the target image"]


def _value(node: yaml.Node) -> Any:
    return yaml.safe_load(yaml.serialize(node))


def _mapping(node: yaml.Node | None) -> dict[str, yaml.Node]:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {str(k.value): v for k, v in node.value if isinstance(k, yaml.ScalarNode)}


def _has_env(*nodes: yaml.Node | None) -> bool:
    return any(ARG_NAME in _mapping(_mapping(n).get("env")) for n in nodes)


def check_release_workflow(path: Path, root: Path = REPO_ROOT) -> list[str]:
    """The release builds with the commit time and rewrites layer timestamps."""
    name = _display(path, root)
    document = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    problems: list[str] = []
    steps_seen = 0
    for job in _mapping(_mapping(document).get("jobs")).values():
        steps = _mapping(job).get("steps")
        if not isinstance(steps, yaml.SequenceNode):
            continue
        for step in steps.value:
            fields = _mapping(step)
            uses = fields.get("uses")
            if not isinstance(uses, yaml.ScalarNode) or not uses.value.startswith(BUILD_ACTION):
                continue
            steps_seen += 1
            label = _value(fields["name"]) if "name" in fields else BUILD_ACTION
            where = f"{name}:{step.start_mark.line + 1}: step '{label}'"
            with_ = _mapping(fields.get("with"))
            build_args = str(_value(with_["build-args"])) if "build-args" in with_ else ""
            if not re.search(rf"^\s*{ARG_NAME}=\S", build_args, re.MULTILINE):
                problems.append(f"{where} does not pass {ARG_NAME} as build argument")
            if not _has_env(document, job, step):
                problems.append(f"{where} does not set {ARG_NAME} in its environment")
            outputs = str(_value(with_["outputs"])) if "outputs" in with_ else ""
            if "rewrite-timestamp=true" not in outputs.replace(" ", ""):
                problems.append(f"{where} does not export with rewrite-timestamp=true")
    if steps_seen == 0:
        problems.append(f"{name}: no {BUILD_ACTION} step")
    return problems


def tracked_dockerfiles(root: Path = REPO_ROOT) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "*Dockerfile*"],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [root / line for line in out.splitlines() if line and (root / line).is_file()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--dockerfile", action="append", type=Path, default=[])
    args = parser.parse_args(argv)
    problems: list[str] = []
    if args.dockerfile:
        files: list[Path] = args.dockerfile
        for path in files:
            problems.extend(check_dockerfile(path))
        what = f"{len(files)} Dockerfile(s)"
    else:
        files = tracked_dockerfiles()
        for path in files:
            problems.extend(check_dockerfile(path))
        problems.extend(check_makefile(REPO_ROOT / "Makefile"))
        problems.extend(check_release_workflow(REPO_ROOT / ".github" / "workflows" / "release.yml"))
        what = f"{len(files)} Dockerfile(s), Makefile, release workflow"
    for problem in problems:
        print(problem)
    if problems:
        print(f"check-reproducible: {len(problems)} finding(s)")
        return 1
    print(f"check-reproducible: ok ({what})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
