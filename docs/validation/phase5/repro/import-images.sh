#!/usr/bin/env bash
# Import the locally assembled rootfs tarballs under the tags the PLE kit expects.
# These are NON-OFFICIAL substitutes (label p5.substitute=true).
set -euo pipefail
B=/home/user/p5/build
export PATH=/home/user/p5/venv-uv/bin:$PATH
TAG=$(cd /home/user/ple-benchmark && uv run python -c "
import hashlib
from kit import build, stack
env = stack.build_env()
recipe = (build.BUILDER_DIR / 'Dockerfile').read_bytes() + env['DOCKER_DEFAULT_PLATFORM'].encode()
print(f'{stack.BUILDER_REPO}:{hashlib.sha256(recipe).hexdigest()[:16]}')")
echo "kit builder tag: $TAG"

ctx=$(mktemp -d "$B/img/ctx.XXXX"); mv "$B/img/slim.tar" "$ctx/rootfs.tar"
cat > "$ctx/Dockerfile" <<'EOF'
FROM scratch
ADD rootfs.tar /
ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8
LABEL p5.substitute="true" p5.for="python:3.12-slim"
CMD ["python3"]
EOF
docker build -q -t python:3.12-slim "$ctx"; mv "$ctx/rootfs.tar" "$B/img/slim.tar"; rm -rf "$ctx"

ctx=$(mktemp -d "$B/img/ctx.XXXX"); mv "$B/img/builder.tar" "$ctx/rootfs.tar"
{
  cat <<'EOF'
FROM scratch
ADD rootfs.tar /
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
LABEL p5.substitute="true" p5.for="kit/builder/Dockerfile"
EOF
  # the ENV block of the kit's builder Dockerfile, verbatim
  sed -n '/^ENV PATH=/,/HOME=\/tmp\/build-home/p' /home/user/ple-benchmark/kit/builder/Dockerfile
  echo 'CMD ["bash"]'
} > "$ctx/Dockerfile"
cat "$ctx/Dockerfile"
docker build -q -t "$TAG" "$ctx"; mv "$ctx/rootfs.tar" "$B/img/builder.tar"; rm -rf "$ctx"
docker image ls --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}'
echo "--- smoke checks"
docker run --rm python:3.12-slim bash -c 'id; python3 --version; python -c "import ssl,sqlite3; print(ssl.OPENSSL_VERSION)"; command -v git curl gcc || echo "no git/curl/gcc (as in slim)"'
docker run --rm "$TAG" bash -c 'uv --version; node --version; git --version; gcc --version | head -1; uv python list --only-installed; /opt/harness/python/*/bin/python3 --version'
echo "--- network from a default-bridge container (needed by the install step)"
docker run --rm "$TAG" bash -c 'git ls-remote https://github.com/Hemansh2633B/hermes-agent refs/heads/ple/v1.0.8 && curl -sS -o /dev/null -w "pypi %{http_code}\n" https://pypi.org/simple/pip/ && curl -sS -o /dev/null -w "files %{http_code}\n" -I https://files.pythonhosted.org/'
