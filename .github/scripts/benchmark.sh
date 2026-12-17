#!/usr/bin/env bash
# Measure the committed adapter on the designated host without mounting the checkout.
set -euo pipefail
umask 077

cd "$(git rev-parse --show-toplevel)"
if [[ $(uname -sm) != 'Darwin arm64' || $(sysctl -n machdep.cpu.brand_string) != 'Apple M2 Pro' ]]; then
    echo 'Use the reference Mac or run the portable rehearsal in docs/java-results.md.' >&2
    exit 1
fi
inputs=(
    .github/workflows/benchmark.yml
    packages/core
    'packages/tracer-java/src/codevis_tracer_java/*.py'
    tests/integration/benchmark_standalone.py
)
if ! git diff --quiet HEAD -- .github/scripts/benchmark.sh "${inputs[@]}"; then
    echo 'Commit the benchmark inputs first. The runner measures HEAD.' >&2
    exit 1
fi

image='catthehacker/ubuntu@sha256:db781e887cc8caf5b0bc42ae9b8101b2a882c8fd1c29070b64d73b3cd5a7fd39'
revision=$(git rev-parse HEAD)
root="$HOME/Backups/codevis"
mkdir -p "$root"
out=$(mktemp -d "$root/adapter-XXXXXXXX")
echo "Benchmark evidence: $out"
DOCKER_HOST="${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}"
export DOCKER_HOST
if [[ $DOCKER_HOST != unix://* || $(docker info --format '{{.Architecture}}') != aarch64 ]]; then
    echo 'Use the local ARM64 Docker Desktop engine.' >&2
    exit 1
fi
docker pull --platform linux/arm64 "$image"
{
    echo "$revision"
    echo "$image"
    sysctl machdep.cpu.brand_string hw.memsize
    sw_vers
    act --version
    docker version --format 'Docker {{.Client.Version}} / {{.Server.Version}}'
    docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image"
} > "$out/host.txt"

# Keep Java binaries, private inputs and the rest of the checkout outside.
git archive "$revision" "${inputs[@]}" | tar -x -C "$out"
cd "$out"
echo '{"local_benchmark": true}' > event.json
status=0
act workflow_dispatch -j adapter -W .github/workflows/benchmark.yml -e event.json \
    -P "ubuntu-latest=$image" --container-architecture linux/arm64 \
    --container-options '--cpus=4 --memory=6g --memory-swap=6g' \
    --container-daemon-socket - --pull=false --bind 2>&1 | tee run.log || status=1
shasum -a 256 host.txt runner.txt samples.jsonl run.log > SHA256SUMS
# A skipped job must not look like a successful benchmark.
python3 - <<'PYTHON'
import json

with open("samples.jsonl", encoding="utf-8") as stream:
    records = [json.loads(line) for line in stream]
for name in ("TupleResult", "RecordResult", "StandaloneResult"):
    rows = [row for row in records if row.get("producer") == name]
    if len(rows) != 13 or rows[-1].get("verdict") != "pass":
        raise SystemExit(f"Missing or unsuccessful result for {name}")
    for index, row in enumerate(rows[:-1]):
        if (
            row["pair"] != index
            or row["warmup"] != (index < 2)
            or list(row["samples"]) != (
                [name, "direct"] if index % 2 else ["direct", name]
            )
        ):
            raise SystemExit(f"Invalid pair {index} for {name}")
        for metric, ratio in (("ns", "time_ratio"), ("bytes", "memory_ratio")):
            direct = row["samples"]["direct"][metric]
            adapted = row["samples"][name][metric]
            if min(direct, adapted) <= 0 or row[ratio] != adapted / direct:
                raise SystemExit(f"Invalid {metric} in pair {index} for {name}")
PYTHON
exit "$status"
