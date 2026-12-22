#!/usr/bin/env bash
# Reproducible Phase 6.5 deterministic-runtime acceptance. Requires Docker,
# uv, Git, Python 3.14, the pinned PLE checkout, and the Hermes source checkout.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLE_BENCHMARK="${PLE_BENCHMARK:-$ROOT/ple-benchmark}"
HERMES_PIN="${HERMES_PIN:-$ROOT/hermes-pin}"
OUT="${OUT:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/hermes-ple-phase6.5}"
MODEL_PROXY_URL="${MODEL_PROXY_URL:-http://127.0.0.1:4010}"
MODEL_PROXY_KEY="${MODEL_PROXY_KEY:-phase65-scripted-runtime-key}"
PORT="${FAKE_MODEL_PORT:-4010}"
PYTHON="${PYTHON:-python3.14}"
WORK="$OUT/kit-work"
MODEL_LOG="$OUT/model-requests.jsonl"
IMAGE_LOG="$OUT/kit-build.log"
CHECK_LOG="$OUT/kit-check.log"
PHASE=preflight

mkdir -p "$OUT"
on_error() {
  rc=$?
  echo "::error title=Phase 6.5 runtime failed::phase=$PHASE exit=$rc command=${BASH_COMMAND}"
  case "$PHASE" in
    kit-validate) log="$OUT/kit-validate.log" ;;
    kit-build) log="$IMAGE_LOG" ;;
    kit-check) log="$CHECK_LOG" ;;
    *) log="" ;;
  esac
  if [[ "$PHASE" == t1-t10-runtime && -s "$OUT/runtime/phase6.5-runtime-results.json" ]]; then
    python - "$OUT/runtime/phase6.5-runtime-results.json" >"$OUT/failure-detail.txt" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
print(json.dumps({"accepted": r.get("accepted"), "missing": r.get("missing_result_ids"),
                  "results": [{k: x.get(k) for k in ("id", "result", "observed", "checks")}
                              for x in r.get("results", []) if x.get("result") != "PASS"]},
                 separators=(",", ":")))
PY
    detail="$(python -c 'import pathlib,sys; s=pathlib.Path(sys.argv[1]).read_text(errors="replace"); print(s.replace("%","%25").replace("\r","%0D").replace("\n","%0A").replace(":","%3A"))' "$OUT/failure-detail.txt")"
    echo "::error title=Runtime result summary::$detail"
  elif [[ -n "$log" && -s "$log" ]]; then
    tail -n 30 "$log" >"$OUT/failure-detail.txt"
    detail="$(python -c 'import pathlib,sys; s=pathlib.Path(sys.argv[1]).read_text(errors="replace"); print(s.replace("%","%25").replace("\r","%0D").replace("\n","%0A").replace(":","%3A"))' "$OUT/failure-detail.txt")"
    echo "::error title=Acceptance failure detail::$detail"
  fi
  printf '{"phase":"%s","exit_code":%d}\n' "$PHASE" "$rc" >"$OUT/runner-failure.json"
  exit "$rc"
}
trap on_error ERR
fail() {
  echo "::error title=Phase 6.5 preflight failed::$*"
  printf '{"phase":"preflight","error":"%s"}\n' "$*" >"$OUT/runner-failure.json"
  exit 2
}
command -v docker >/dev/null || fail "missing Docker Engine"
command -v uv >/dev/null || fail "missing uv"
command -v git >/dev/null || fail "missing git"
command -v "$PYTHON" >/dev/null || fail "missing Python executable: $PYTHON"
PHASE=python-version
"$PYTHON" -c 'import sys; assert sys.version_info >= (3, 14), sys.version'
PHASE=checkout-validation
[[ -f "$PLE_BENCHMARK/kit/__main__.py" ]] || fail "PLE kit not found: $PLE_BENCHMARK"
[[ -d "$HERMES_PIN/.git" ]] || fail "Hermes source checkout not found: $HERMES_PIN"
PIN="$(git -C "$HERMES_PIN" rev-parse HEAD)"
[[ "$PIN" == a6a705983d77be85fa50121eb5f7768f4f6c321d ]] || fail "wrong Hermes pin: $PIN"

{
  echo "date_utc=$(date -u +%FT%TZ)"
  echo "python=$($PYTHON --version 2>&1)"
  echo "uv=$(uv --version)"
  echo "git=$(git --version)"
  echo "docker=$(docker --version)"
  echo "ple_commit=$(git -C "$PLE_BENCHMARK" rev-parse HEAD)"
  echo "hermes_commit=$PIN"
  echo "disk=$(df -h "$ROOT" | tail -1)"
  echo "docker_images_before=$(docker image ls --format '{{.Repository}}:{{.Tag}} {{.ID}}')"
} | tee "$OUT/environment.txt"
PHASE=environment-report
docker info >"$OUT/docker-info.txt"

# The endpoint is a deterministic protocol stand-in, not a model and not a
# competition credential. It listens on the host and the PLE kit routes the
# container request through host.docker.internal and its scoped egress exception.
PHASE=model-startup
"$PYTHON" "$ROOT/docs/validation/phase5/repro/fake_model.py" \
  --port "$PORT" --log "$MODEL_LOG" --key "$MODEL_PROXY_KEY" \
  >"$OUT/fake-model.stdout.log" 2>"$OUT/fake-model.stderr.log" &
FAKE_PID=$!
cleanup() {
  kill "$FAKE_PID" 2>/dev/null || true
  wait "$FAKE_PID" 2>/dev/null || true
}
trap cleanup EXIT
"$PYTHON" - "$PORT" <<'PY'
import socket, sys, time
port = int(sys.argv[1])
for _ in range(80):
  try:
    with socket.create_connection(("127.0.0.1", port), timeout=.25):
      break
  except OSError:
    time.sleep(.25)
else:
  raise SystemExit(f"scripted model failed to listen on port {port}")
PY

export PLE_BENCHMARK HERMES_PIN PLE_SUBMISSION="$ROOT"
# `uv run --project` selects the PLE dependency environment but doesn't install
# its source tree as a package; add it explicitly so `python -m kit` resolves.
export PYTHONPATH="$PLE_BENCHMARK${PYTHONPATH:+:$PYTHONPATH}"
export MODEL_PROXY_URL MODEL_PROXY_KEY

# Run the official kit against the exact source tree. The build follows the
# submission's unmodified install command, including uv sync --locked --python
# 3.14, pin assertion, extras, thinking patch, and plugin packaging.
PHASE=kit-validate
uv run --project "$PLE_BENCHMARK" --python 3.14 python -m kit validate "$ROOT" \
  2>&1 | tee "$OUT/kit-validate.log"
PHASE=kit-build
uv run --project "$PLE_BENCHMARK" --python 3.14 python -m kit build "$ROOT" \
  --work "$WORK" --rebuild 2>&1 | tee "$IMAGE_LOG"
IMAGE="$(sed -n 's/.*serve image \([^[:space:]]*\).*/\1/p' "$IMAGE_LOG" | tail -1)"
[[ -n "$IMAGE" ]] || { echo "could not identify built serve image" >&2; exit 3; }
echo "$IMAGE" > "$OUT/serve-image.txt"

# kit check exercises its own scripted smoke and MCP tasks. All model responses
# come from fake_model.py; the key is disposable local test data.
PHASE=kit-check
uv run --project "$PLE_BENCHMARK" --python 3.14 python -m kit check "$ROOT" \
  --work "$WORK" 2>&1 | tee "$CHECK_LOG"

# Expanded t1-t10 suite uses the exact production serve command. No source
# monkeypatch, D1 wrapper, --frozen install, or source-tree substitution.
PHASE=t1-t10-runtime
uv run --project "$PLE_BENCHMARK" --python 3.14 python \
  "$ROOT/scripts/runtime_acceptance.py" \
  --image "$IMAGE" --model-log "$MODEL_LOG" --out "$OUT/runtime" \
  2>&1 | tee "$OUT/runtime-run.log"
SUMMARY="$OUT/runtime/phase6.5-runtime-results.json"
if [[ -s "$SUMMARY" ]]; then
  evidence="$(python - "$SUMMARY" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
print(json.dumps({"accepted": r.get("accepted"),
                  "first_model_request": r.get("first_model_request"),
                  "results": [{"id": x.get("id"), "result": x.get("result")}
                              for x in r.get("results", [])]}, separators=(",", ":")))
PY
)"
  evidence="$(python -c 'import sys; s=sys.argv[1]; print(s.replace("%","%25").replace("\r","%0D").replace("\n","%0A").replace(":","%3A"))' "$evidence")"
  echo "::notice title=Runtime evidence summary::$evidence"
fi

# Preserve the final image inventory and versioned acceptance result.
PHASE=artifact-finalization
docker image ls --format '{{.Repository}}:{{.Tag}} {{.ID}}' >"$OUT/docker-images-after.txt"
cp "$OUT/runtime/phase6.5-runtime-results.json" "$OUT/phase6.5-runtime-results.json"
echo "Runtime acceptance artifacts: $OUT"
