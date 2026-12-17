# SPDX-License-Identifier: MPL-2.0
"""Verify the checks workflow derives its job matrix from the flake's checks.

The workflow must keep its security boundaries while running one job per
flake check: pinned actions, the evaluated pull request head, no cache
publication from pull requests, no import from derivation, KVM only for the
checks that require it, and no change to the repository.

The test runs inside CI and outside it. A tool it needs is missing skips
the case outside CI and fails it inside CI, so a missing tool cannot make
CI pass a case it never ran.

The test detects regressions in the workflow. It does not stand in the way
of a change that edits the workflow and this test together; that belongs in
review.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / ".github" / "workflows" / "checks.yml"

BEGIN_MARKER = "# BEGIN discover-checks"
END_MARKER = "# END discover-checks"

# The workflow must keep using the actions this repository already pinned.
PINNED_ACTIONS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "cachix/install-nix-action@3dc140bfc76c49fbd4dd958429132e3746bcb086",
    "cachix/cachix-action@982fc1dcbd6f7b2fc2fffb14df5755bd482f4a1d",
}

# The test refuses to run inside a policy run it started itself.
POLICY_DEPTH = "SKAL_WORKFLOW_POLICY_DEPTH"

IN_CI = os.environ.get("CI") == "true" or os.environ.get("GITHUB_ACTIONS") == "true"


def policy_depth():
    """Return how many policy runs led to this process."""
    try:
        return int(os.environ.get(POLICY_DEPTH, "0"))
    except ValueError:
        return 0


def inside_nix_build():
    """Return True when the test runs inside a Nix build.

    A Nix build has no network, so the cases that evaluate the flake cannot
    run there. They run in the CI job that invokes this test.
    """
    return "NIX_BUILD_TOP" in os.environ


def require_tool(name):
    """Return the path of a tool a case needs.

    Outside CI a missing tool skips the case. Inside CI it fails the case,
    so CI cannot pass a case it never ran.
    """
    path = shutil.which(name)
    if path is None:
        if IN_CI:
            raise AssertionError(f"{name} is required in CI")
        raise unittest.SkipTest(f"{name} is required for this case")
    return path


def has_unescaped(text, character):
    """Return True when the character appears without a backslash before it."""
    index = text.find(character)
    while index != -1:
        if index == 0 or text[index - 1] != "\\":
            return True
        index = text.find(character, index + 1)
    return False


def table_cells(row):
    """Return the cells of a markdown table row, honouring escaped pipes."""
    cells = []
    current = ""
    escaped = False
    for character in row:
        if escaped:
            current += character
            escaped = False
        elif character == "\\":
            current += character
            escaped = True
        elif character == "|":
            cells.append(current)
            current = ""
        else:
            current += character
    cells.append(current)
    return cells


def nix_string(name):
    """Return the name as a Nix string literal."""
    escaped = (
        name.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def setUpModule():
    """Refuse a nested run so the test cannot recurse into itself."""
    if policy_depth() > 0:
        raise unittest.SkipTest("the policy test already runs in this process tree")


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def step_blocks(text):
    """Split the workflow into the block of every step it declares."""
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if re.match(r"^      - ", line)]
    blocks = []
    for position, start in enumerate(starts):
        end = len(lines)
        for index in range(start + 1, len(lines)):
            if re.match(r"^  \S", lines[index]) or re.match(r"^      - ", lines[index]):
                end = index
                break
        blocks.append("\n".join(lines[start:end]))
    return blocks


def discover_source():
    """Return the Python program the discovery step runs."""
    text = workflow_text()
    if BEGIN_MARKER not in text or END_MARKER not in text:
        raise AssertionError("the workflow has no marked discovery program")
    block = text[text.index(BEGIN_MARKER):text.index(END_MARKER)]
    lines = block.splitlines()
    starts = [
        index
        for index, line in enumerate(lines)
        if line.strip().startswith("python3 - <<")
    ]
    if not starts:
        raise AssertionError("the discovery step runs no embedded Python program")
    source = []
    for line in lines[starts[0] + 1:]:
        if line.strip() == "PY":
            return textwrap.dedent("\n".join(source))
        source.append(line)
    raise AssertionError("the embedded Python program has no terminator")


def discover_module():
    """Load the embedded Python program without running it."""
    namespace = {"__name__": "discover_checks"}
    exec(compile(discover_source(), "discover-checks.py", "exec"), namespace)
    return namespace


def flake_check_names():
    """Return the checks the flake declares as {system: [check names]}."""
    return {
        system: sorted(checks)
        for system, checks in flake_derivations().items()
    }


def flake_derivations():
    """Return {system: {check: drvPath}} for the flake's checks."""
    completed = subprocess.run(
        [
            "nix",
            "eval",
            "--json",
            "--apply",
            "checks: builtins.mapAttrs (system: cs: builtins.mapAttrs "
            '(name: drv: drv.drvPath or "") cs) checks',
            "path:.#checks",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"nix eval failed: {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def derivation_features(drv_paths):
    """Return {drvPath: [feature, ...]} for the given derivations."""
    if not drv_paths:
        return {}
    completed = subprocess.run(
        ["nix", "derivation", "show", *sorted(drv_paths)],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"nix derivation show failed: {completed.stderr.strip()}")
    payload = json.loads(completed.stdout)
    entries = payload.get("derivations", payload)
    features = {}
    for path in drv_paths:
        entry = entries.get(path) or entries.get(os.path.basename(path))
        if not isinstance(entry, dict):
            raise AssertionError(f"nix derivation show did not report {path}")
        environment = entry.get("env", {})
        features[path] = environment.get("requiredSystemFeatures", "").split()
    return features


class WorkflowBoundaries(unittest.TestCase):
    """The workflow keeps the boundaries the repository relies on."""

    def test_actions_are_pinned_to_commit_sha(self):
        used = re.findall(r"uses:\s*(\S+)", workflow_text())
        self.assertTrue(used)
        for action in used:
            self.assertRegex(action, r"^[^@\s]+@[0-9a-f]{40}$", action)
        self.assertEqual(set(used), PINNED_ACTIONS)

    def test_pull_request_target_is_not_used(self):
        text = workflow_text()
        self.assertNotIn("pull_request_target", text)
        self.assertIn("pull_request:", text)

    def test_checkout_evaluates_the_pull_request_head(self):
        blocks = [
            block
            for block in step_blocks(workflow_text())
            if "actions/checkout@" in block
        ]
        self.assertEqual(len(blocks), 4)
        for block in blocks:
            self.assertIn(
                "ref: ${{ github.event.pull_request.head.sha || github.sha }}", block
            )
            self.assertIn(
                "repository: ${{ github.event.pull_request.head.repo.full_name "
                "|| github.repository }}",
                block,
            )
            self.assertIn("persist-credentials: false", block)

    def test_cache_publication_is_limited_to_trusted_pushes(self):
        text = workflow_text()
        blocks = step_blocks(text)
        publish = [block for block in blocks if "cachix/cachix-action@" in block]
        self.assertEqual(len(publish), 1)
        block = publish[0]
        self.assertIn(
            "if: github.event_name == 'push' && github.ref == 'refs/heads/main'", block
        )
        self.assertIn("authToken: ${{ secrets.CACHIX_AUTH_TOKEN }}", block)
        self.assertIn("skipPush: ${{ secrets.CACHIX_AUTH_TOKEN == '' }}", block)
        # The write token must not be reachable from any other step.
        lines = text.splitlines()
        token = [index for index, line in enumerate(lines) if "CACHIX_AUTH_TOKEN" in line]
        publish_line = next(
            index for index, line in enumerate(lines) if "cachix/cachix-action@" in line
        )
        self.assertTrue(token)
        for index in token:
            self.assertTrue(publish_line - 1 <= index <= publish_line + 8, index)

    def test_every_nix_configuration_forbids_import_from_derivation(self):
        blocks = [
            block
            for block in step_blocks(workflow_text())
            if "cachix/install-nix-action@" in block
        ]
        self.assertEqual(len(blocks), 4)
        for block in blocks:
            self.assertIn("allow-import-from-derivation = false", block)
            self.assertIn("extra-substituters = https://skal.cachix.org", block)

    def test_kvm_is_opened_only_for_checks_that_require_it(self):
        blocks = [
            block for block in step_blocks(workflow_text()) if "/dev/kvm" in block
        ]
        self.assertEqual(len(blocks), 1)
        self.assertIn("if: matrix.kvm", blocks[0])
        self.assertIn("test -c /dev/kvm", blocks[0])
        self.assertIn("sudo chmod 0666 /dev/kvm", blocks[0])

    def test_matrix_comes_from_the_evaluated_flake(self):
        text = workflow_text()
        self.assertIn("fromJson(needs.discover.outputs.matrix)", text)
        self.assertIn("path:.#checks", text)
        self.assertIn("fail-fast: false", text)

    def test_workflow_does_not_change_the_repository(self):
        text = workflow_text()
        for forbidden in (
            "git commit",
            "git push",
            "git tag",
            "git merge",
            "git rebase",
            "git reset",
            "git apply",
            "git am",
        ):
            self.assertNotIn(forbidden, text)

    def test_build_step_uses_the_quoted_attribute_selector(self):
        blocks = [
            block
            for block in step_blocks(workflow_text())
            if "nix build -L --show-trace" in block
        ]
        self.assertEqual(len(blocks), 1)
        block = blocks[0]
        self.assertIn("CHECK: ${{ matrix.attributePath }}", block)
        self.assertIn('"path:.#$CHECK"', block)

    def test_claimed_features_come_from_the_matrix(self):
        blocks = [
            block
            for block in step_blocks(workflow_text())
            if "cachix/install-nix-action@" in block and "matrix.features" in block
        ]
        self.assertEqual(len(blocks), 1)
        self.assertIn("system-features = ${{ join(matrix.features, ' ') }}", blocks[0])

    def test_every_claimed_feature_is_one_the_runner_provides(self):
        supported = set(discover_module()["SUPPORTED_FEATURES"])
        claims = re.findall(r"^\s*system-features = (.+)$", workflow_text(), re.M)
        self.assertTrue(claims)
        for claim in claims:
            claim = claim.strip()
            if claim.startswith("${{"):
                # The matrix job claims what its check requires.
                continue
            for feature in claim.split():
                with self.subTest(feature=feature):
                    self.assertIn(feature, supported)

    def test_policy_test_runs_in_ci_and_gates_the_checks(self):
        text = workflow_text()
        self.assertIn("python3 tests/test-checks-workflow.py", text)
        self.assertNotIn("continue-on-error", text)
        # The policy job must run before any check builds.
        needs = re.search(r"^  checks:\n(?:.*\n)*?    needs: \[(.*)\]$", text, re.M)
        self.assertIsNotNone(needs)
        self.assertIn("policy", needs.group(1))

    def test_policy_job_checks_its_dependencies(self):
        blocks = [
            block
            for block in step_blocks(workflow_text())
            if "command -v" in block
        ]
        self.assertEqual(len(blocks), 1)
        block = blocks[0]
        for tool in ("python3", "nix", "yq"):
            self.assertIn(tool, block)


class MatrixDiscovery(unittest.TestCase):
    """The discovery program turns the evaluated flake into a job matrix."""

    def setUp(self):
        self.module = discover_module()

    def test_unsafe_check_names_are_rejected(self):
        for name in ('with"quote', "with\nnewline", "with\ttab", "with\x00nul", "with\rreturn"):
            with self.subTest(name=name):
                with self.assertRaises(SystemExit):
                    self.module["build_matrix"](
                        {"x86_64-linux": {name: "/nix/store/x.drv"}}, {}
                    )

    def test_an_empty_check_name_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.module["build_matrix"]({"x86_64-linux": {"": "/nix/store/x.drv"}}, {})

    def test_valid_nix_names_are_supported(self):
        names = (
            "with space",
            "with/slash",
            "with+plus",
            "with=equals",
            "with.dot",
            "with\\backslash",
            "with#hash",
            "with$dollar",
            "with;semicolon",
            "with`backtick`",
            "with'quote'",
            "withé",
        )
        for name in names:
            with self.subTest(name=name):
                entries = self.module["build_matrix"](
                    {"x86_64-linux": {name: "/nix/store/x.drv"}}, {}
                )
                self.assertEqual(len(entries), 1)
                selector = entries[0]["attributePath"]
                self.assertTrue(selector.startswith('checks."x86_64-linux"."'))
                self.assertTrue(selector.endswith('"'))
                # Whatever the URL layer reserves is percent encoded.
                for character in selector[len('checks."x86_64-linux"."'):-1]:
                    self.assertRegex(character, r"^[A-Za-z0-9\-._~!$&'()*+,;=:@/%]$")

    def test_system_without_a_runner_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.module["build_matrix"](
                {"riscv64-linux": {"check": "/nix/store/x.drv"}}, {}
            )

    def test_check_without_a_derivation_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.module["build_matrix"]({"x86_64-linux": {"check": ""}}, {})

    def test_no_checks_are_rejected(self):
        with self.assertRaises(SystemExit):
            self.module["build_matrix"]({}, {})
        with self.assertRaises(SystemExit):
            self.module["build_matrix"]({"x86_64-linux": {}}, {})

    def test_more_checks_than_the_fan_out_bound_are_rejected(self):
        limit = self.module["MAX_CHECKS"]
        checks = {f"check-{index}": "/nix/store/x.drv" for index in range(limit + 1)}
        with self.assertRaises(SystemExit):
            self.module["build_matrix"]({"x86_64-linux": checks}, {})
        accepted = {f"check-{index}": "/nix/store/x.drv" for index in range(limit)}
        self.assertEqual(
            len(self.module["build_matrix"]({"x86_64-linux": accepted}, {})), limit
        )

    def test_kvm_requirement_selects_the_runner_and_timeout(self):
        entries = self.module["build_matrix"](
            {"x86_64-linux": {"vm": "/nix/store/vm.drv"}},
            {"/nix/store/vm.drv": ["kvm", "nixos-test"]},
        )
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertTrue(entry["kvm"])
        self.assertIn("kvm", entry["features"])
        self.assertIn("nixos-test", entry["features"])
        self.assertEqual(entry["runner"], "ubuntu-24.04")
        self.assertEqual(entry["timeoutMinutes"], 120)

    def test_plain_check_needs_no_kvm(self):
        entries = self.module["build_matrix"](
            {"x86_64-linux": {"plain": "/nix/store/plain.drv"}},
            {"/nix/store/plain.drv": []},
        )
        entry = entries[0]
        self.assertFalse(entry["kvm"])
        self.assertNotIn("kvm", entry["features"])
        self.assertEqual(entry["timeoutMinutes"], 30)


class DerivationFeatures(unittest.TestCase):
    """The required system features are read from the derivation safely."""

    def setUp(self):
        self.module = discover_module()

    def payload(self, entries, wrapper=True):
        """Return a `nix derivation show` payload for the given entries."""
        if wrapper:
            return {"version": 4, "derivations": entries}
        return entries

    def test_wrapper_and_bare_payloads_are_accepted(self):
        entries = {"abc.drv": {"env": {"requiredSystemFeatures": "kvm nixos-test"}}}
        for wrapper in (True, False):
            with self.subTest(wrapper=wrapper):
                payload = self.payload(entries, wrapper)
                self.assertEqual(
                    self.module["derivation_entries"](payload), entries
                )

    def test_entries_keyed_by_basename_or_full_path_are_accepted(self):
        path = "/nix/store/abc-name.drv"
        for key in ("abc-name.drv", path):
            with self.subTest(key=key):
                self.module["run_nix"] = lambda *arguments, key=key: json.dumps(
                    self.payload({key: {"env": {}}})
                )
                features = self.module["required_features"]({path: []})
                self.assertEqual(features[path], [])

    def test_missing_derivation_fails_closed(self):
        path = "/nix/store/abc-name.drv"
        self.module["run_nix"] = lambda *arguments: json.dumps(
            self.payload({"other.drv": {"env": {}}})
        )
        with self.assertRaises(SystemExit):
            self.module["required_features"]({path: []})

    def test_required_features_are_read_from_the_environment(self):
        path = "/nix/store/abc-name.drv"
        self.module["run_nix"] = lambda *arguments: json.dumps(
            self.payload(
                {"abc-name.drv": {"env": {"requiredSystemFeatures": "kvm nixos-test"}}}
            )
        )
        features = self.module["required_features"]({path: []})
        self.assertEqual(features[path], ["kvm", "nixos-test"])

    def test_unsupported_system_feature_fails_closed(self):
        with self.assertRaises(SystemExit):
            self.module["supported_features"](["kvm", "not-a-runner-feature"])

    def test_injected_system_feature_fails_closed(self):
        for injected in (
            "allow-import-from-derivation = true",
            "kvm\nallow-import-from-derivation = true",
            "kvm extra-substituters = https://example.invalid",
        ):
            with self.subTest(injected=injected):
                with self.assertRaises(SystemExit):
                    self.module["supported_features"](injected.split())

    def test_claimed_features_stay_within_the_supported_set(self):
        entries = self.module["build_matrix"](
            {"x86_64-linux": {"vm": "/nix/store/vm.drv"}},
            {"/nix/store/vm.drv": ["kvm", "nixos-test"]},
        )
        supported = set(self.module["SUPPORTED_FEATURES"])
        for entry in entries:
            with self.subTest(entry=entry["check"]):
                self.assertTrue(set(entry["features"]) <= supported)
                for feature in entry["features"]:
                    self.assertNotIn("=", feature)
                    self.assertNotIn(" ", feature)
                    self.assertNotIn("\n", feature)


class AttributeSelectors(unittest.TestCase):
    """Check names reach Nix as quoted attribute selectors."""

    def setUp(self):
        self.module = discover_module()

    def test_dotted_names_are_quoted(self):
        selector = self.module["attribute_selector"]("x86_64-linux", "foo.bar")
        self.assertEqual(selector, 'checks."x86_64-linux"."foo.bar"')

    def test_plain_names_are_quoted(self):
        selector = self.module["attribute_selector"]("x86_64-linux", "single-node")
        self.assertEqual(selector, 'checks."x86_64-linux"."single-node"')

    def test_matrix_entries_carry_the_selector(self):
        entries = self.module["build_matrix"](
            {"x86_64-linux": {"foo.bar": "/nix/store/x.drv"}},
            {"/nix/store/x.drv": []},
        )
        self.assertEqual(
            entries[0]["attributePath"], 'checks."x86_64-linux"."foo.bar"'
        )


class MatrixCoversTheFlake(unittest.TestCase):
    """The generated matrix covers every check the flake declares."""

    def setUp(self):
        require_tool("nix")
        if inside_nix_build():
            raise unittest.SkipTest("the flake cannot be evaluated inside a build")

    def run_discovery(self, directory=None):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "discover-checks.py"
            script.write_text(discover_source(), encoding="utf-8")
            output = Path(temporary) / "github-output"
            output.write_text("", encoding="utf-8")
            summary = Path(temporary) / "github-summary"
            summary.write_text("", encoding="utf-8")
            environment = dict(os.environ)
            environment["GITHUB_OUTPUT"] = str(output)
            environment["GITHUB_STEP_SUMMARY"] = str(summary)
            environment["NIX_CONFIG"] = "allow-import-from-derivation = false"
            environment[POLICY_DEPTH] = str(policy_depth() + 1)
            completed = subprocess.run(
                [sys.executable, str(script)],
                cwd=directory or REPO,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                completed.returncode, 0, f"{completed.stdout}\n{completed.stderr}"
            )
            written = output.read_text(encoding="utf-8")
            matrix = None
            count = None
            for line in written.splitlines():
                name, _, value = line.partition("=")
                if name == "matrix":
                    matrix = json.loads(value)
                elif name == "count":
                    count = int(value)
            self.assertIsNotNone(matrix)
            return matrix, count, summary.read_text(encoding="utf-8")

    def test_matrix_covers_every_declared_check(self):
        matrix, count, summary = self.run_discovery()
        declared = flake_check_names()
        expected = {
            (system, check)
            for system, checks in declared.items()
            for check in checks
        }
        produced = {
            (entry["system"], entry["check"]) for entry in matrix["include"]
        }
        self.assertEqual(produced, expected)
        self.assertEqual(count, len(expected))
        for check in expected:
            self.assertIn(check[1], summary)

    def test_the_workflow_refers_to_checks_only_through_the_matrix(self):
        text = workflow_text()
        # The discovery evaluates the whole checks output and the build step
        # uses the selector the matrix carries, so no check is named in the
        # file itself.
        self.assertIn("path:.#checks", text)
        self.assertIn('"path:.#$CHECK"', text)
        self.assertNotIn("path:.#checks.", text)

    def test_the_summary_escapes_markdown(self):
        names = ("with|pipe", "with<angle>", "with*star", "with`tick`", "with\\slash")
        with tempfile.TemporaryDirectory() as directory:
            entries = "".join(
                f'    checks.x86_64-linux.{nix_string(name)} '
                "= derivation {\n"
                '      name = "probe";\n'
                '      system = "x86_64-linux";\n'
                '      builder = "/bin/sh";\n'
                '      args = [ "-c" "touch $out" ];\n'
                "    };\n"
                for name in names
            )
            Path(directory, "flake.nix").write_text(
                "{\n"
                '  description = "policy test fixture";\n'
                "  outputs = { self }: {\n"
                f"{entries}"
                "  };\n"
                "}\n",
                encoding="utf-8",
            )
            _, _, summary = self.run_discovery(directory)
            for name in names:
                with self.subTest(name=name):
                    # The raw name would break the table or the rendering.
                    self.assertNotIn(name, summary)
            self.assertFalse(has_unescaped(summary, "<"))
            self.assertFalse(has_unescaped(summary, ">"))
            for row in summary.splitlines():
                if not row.startswith("|"):
                    continue
                with self.subTest(row=row):
                    # Header, separator and every row keep five cells.
                    self.assertEqual(len(table_cells(row)), 7)

    def test_matrix_entries_are_complete(self):
        matrix, _, _ = self.run_discovery()
        for entry in matrix["include"]:
            with self.subTest(entry=entry["check"]):
                self.assertEqual(
                    set(entry),
                    {
                        "attributePath",
                        "check",
                        "features",
                        "kvm",
                        "name",
                        "runner",
                        "system",
                        "timeoutMinutes",
                    },
                )
                self.assertIn(entry["check"].lower(), entry["name"].lower())
                self.assertIn(entry["system"], entry["name"])
                self.assertRegex(entry["runner"], r"^[A-Za-z0-9][A-Za-z0-9.-]*$")
                self.assertTrue(
                    entry["attributePath"].startswith(
                        f'checks."{entry["system"]}"."'
                    )
                )
                self.assertTrue(entry["attributePath"].endswith('"'))
                self.assertIsInstance(entry["kvm"], bool)
                self.assertIsInstance(entry["timeoutMinutes"], int)

    def test_virtual_machine_checks_are_classified(self):
        matrix, _, _ = self.run_discovery()
        classified = {
            (entry["system"], entry["check"]): entry["kvm"]
            for entry in matrix["include"]
        }
        derivations = flake_derivations()
        paths = {
            path
            for checks in derivations.values()
            for path in checks.values()
        }
        features = derivation_features(paths)
        for system, checks in derivations.items():
            for check, path in checks.items():
                with self.subTest(check=check):
                    self.assertEqual(
                        classified[(system, check)], "kvm" in features.get(path, [])
                    )

    def test_every_selector_resolves(self):
        matrix, _, _ = self.run_discovery()
        for entry in matrix["include"]:
            with self.subTest(entry=entry["check"]):
                completed = subprocess.run(
                    ["nix", "eval", "--raw", f"path:.#{entry['attributePath']}.drvPath"],
                    cwd=REPO,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_exotic_check_names_resolve(self):
        names = (
            "foo.bar",
            "with space",
            "with\\backslash",
            "with/slash",
            "withé",
            "with%percent",
            "with%5Cliteral",
            "with?question",
            "with#hash",
            "with^caret",
            "with`tick",
            "with~tilde",
            "with:colon",
            "with@at",
            "with*star",
            "with[bracket]",
        )
        with tempfile.TemporaryDirectory() as directory:
            entries = "".join(
                f'    checks.x86_64-linux.{nix_string(name)} '
                "= derivation {\n"
                '      name = "probe";\n'
                '      system = "x86_64-linux";\n'
                '      builder = "/bin/sh";\n'
                '      args = [ "-c" "touch $out" ];\n'
                "    };\n"
                for name in names
            )
            Path(directory, "flake.nix").write_text(
                "{\n"
                '  description = "policy test fixture";\n'
                "  outputs = { self }: {\n"
                f"{entries}"
                "  };\n"
                "}\n",
                encoding="utf-8",
            )
            matrix, count, _ = self.run_discovery(directory)
            self.assertEqual(count, len(names))
            found = {entry["check"]: entry for entry in matrix["include"]}
            self.assertEqual(set(found), set(names))
            for name, entry in found.items():
                with self.subTest(name=name):
                    self.assertTrue(
                        entry["attributePath"].startswith('checks."x86_64-linux"."')
                    )
                    self.assertTrue(entry["attributePath"].endswith('"'))
                    completed = subprocess.run(
                        [
                            "nix",
                            "eval",
                            "--raw",
                            f"path:.#{entry['attributePath']}.drvPath",
                        ],
                        cwd=directory,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertTrue(completed.stdout.strip().endswith(".drv"))


class WorkflowIsValidYaml(unittest.TestCase):
    def setUp(self):
        self.yq = require_tool("yq")

    def test_workflow_parses(self):
        completed = subprocess.run(
            [self.yq, "-o=json", ".jobs | keys", str(WORKFLOW)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        jobs = json.loads(completed.stdout)
        self.assertIn("evaluate", jobs)
        self.assertIn("discover", jobs)
        self.assertIn("policy", jobs)
        self.assertIn("checks", jobs)


if __name__ == "__main__":
    unittest.main()
