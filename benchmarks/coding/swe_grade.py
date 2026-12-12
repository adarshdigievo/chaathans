"""Grade a SWE-bench patch in the publisher's offline Linux image with its pinned evaluator."""

import argparse
import hashlib
import io
import json
import subprocess
import tarfile
import uuid
from pathlib import Path

from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS
from swebench.harness.grading import get_eval_report, get_logs_eval
from swebench.harness.test_spec.create_scripts import make_eval_script_list
from swebench.harness.test_spec.test_spec import TestSpec


def spec_for(case):
    repo, version, base = (case[k] for k in ("repo", "version", "base_commit"))
    spec = MAP_REPO_VERSION_TO_SPECS[repo][version]
    commands = make_eval_script_list(case, spec, "testbed", "/testbed", base, case["test_patch"])
    return TestSpec(instance_id=case["instance_id"], repo=repo, version=version, env_script_list=[],
                    repo_script_list=[], eval_script_list=commands, arch="x86_64", language="py",
                    FAIL_TO_PASS=json.loads(case["FAIL_TO_PASS"]), PASS_TO_PASS=json.loads(case["PASS_TO_PASS"]),
                    docker_specs=spec.get("docker_specs", {}), namespace="swebench")


def evaluate(case, patch, output, image):
    spec = spec_for(case)
    if "@sha256:" not in image or image.split("@")[0] != spec.instance_image_key.split(":")[0]:
        raise ValueError("Supply the matching publisher image pinned by digest.")
    output.mkdir(parents=True, exist_ok=False)
    script = spec.eval_script.encode()
    packet = io.BytesIO()
    with tarfile.open(fileobj=packet, mode="w") as tar:
        for name, value in (("eval.sh", script), ("submission.patch", patch)):
            header = tarfile.TarInfo(name)
            header.size = len(value)
            tar.addfile(header, io.BytesIO(value))
    command = """set -eu
cd /testbed
git merge-base --is-ancestor "$1" HEAD
mkdir /tmp/chaathans-eval
tar -xf - -C /tmp/chaathans-eval
if test -s /tmp/chaathans-eval/submission.patch; then git apply --whitespace=nowarn /tmp/chaathans-eval/submission.patch; fi
echo CHAATHANS_PATCH_APPLIED
exec /bin/bash /tmp/chaathans-eval/eval.sh"""
    options = ["--env", "PYTEST_ADDOPTS=-rA"] if case["instance_id"] == "sphinx-doc__sphinx-9711" else []
    name = "chaathans-grade-" + uuid.uuid4().hex
    args = ["docker", "run", "--rm", "--name", name, "-i", "--platform", "linux/amd64", "--network", "none",
            "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "3200m",
            "--cpus", "2", *options, "--entrypoint", "/bin/bash", image, "-c", command, "sh", case["base_commit"]]
    log = output / "test.log"
    with log.open("wb") as handle:
        try:
            proc = subprocess.run(args, input=packet.getvalue(), stdout=handle, stderr=subprocess.STDOUT, timeout=1800)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
            raise
    if b"CHAATHANS_PATCH_APPLIED\n" not in log.read_bytes().splitlines(keepends=True):
        raise RuntimeError("Image startup, revision verification or patch application failed. See test.log.")
    tests, parsed = get_logs_eval(spec, str(log))
    if not parsed or not tests:
        raise RuntimeError("The evaluator did not produce test results. This trial cannot be scored.")
    pred = {"instance_id": case["instance_id"], "model_name_or_path": "candidate", "model_patch": patch.decode()}
    verdict = get_eval_report(spec, pred, str(log), include_tests_status=True)[case["instance_id"]]
    result = {"instance": case["instance_id"], "base": case["base_commit"], "image_digest": image,
              "eval_script_sha256": hashlib.sha256(script + json.dumps(options).encode()).hexdigest(),
              "patch_sha256": hashlib.sha256(patch).hexdigest(), "exit": proc.returncode, "official": verdict}
    (output / "verdict.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=Path)
    parser.add_argument("patch", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(evaluate(json.loads(args.case.read_text()), args.patch.read_bytes(), args.output, args.image)["official"]["resolved"])
