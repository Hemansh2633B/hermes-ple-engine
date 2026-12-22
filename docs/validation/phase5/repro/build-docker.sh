#!/usr/bin/env bash
# Build the Docker Engine stack from official GitHub sources (all vendored), for
# the Phase 5 validation sandbox. Docker Hub / download.docker.com / apt are not
# reachable there, so prebuilt engine packages cannot be installed.
set -euo pipefail
B=/home/user/p5/build
export GOROOT=$B/gowheel/go GOTOOLCHAIN=local GOPROXY=off GOFLAGS=-mod=vendor
export GOCACHE=$B/gocache GOPATH=$B/gopath PATH=$B/gowheel/go/bin:$PATH
OUT=$B/out; mkdir -p "$OUT"
ts() { date -u +%H:%M:%SZ; }

echo "[$(ts)] verify Go std sources against golang/go tag go1.27.5"
curl -sSfL -o $B/dl/go-src.tar.gz https://codeload.github.com/golang/go/tar.gz/refs/tags/go1.27.5
rm -rf $B/src/go && mkdir -p $B/src/go && tar -xzf $B/dl/go-src.tar.gz -C $B/src/go --strip-components=1
python3 - "$B/src/go/src" "$GOROOT/src" <<'PY'
import hashlib, pathlib, sys
ref, got = map(pathlib.Path, sys.argv[1:3])
n = bad = missing = 0
for f in (p for p in got.rglob("*.go") if p.is_file()):
    r = ref / f.relative_to(got)
    if not r.exists():
        missing += 1; continue
    n += 1
    if hashlib.sha256(f.read_bytes()).digest() != hashlib.sha256(r.read_bytes()).digest():
        bad += 1; print("differs:", f.relative_to(got))
print(f"go std: {n} .go files compared, {bad} differ, {missing} only in wheel (generated files)")
PY

echo "[$(ts)] libseccomp headers (runtime libseccomp 2.5.4 is already installed)"
SC=$B/seccomp; mkdir -p $SC/include $SC/lib
sed -e 's/@VERSION_MAJOR@/2/' -e 's/@VERSION_MINOR@/5/' -e 's/@VERSION_MICRO@/4/' \
  $B/src/libseccomp/include/seccomp.h.in > $SC/include/seccomp.h
cp $B/src/libseccomp/include/seccomp-syscalls.h $SC/include/
ln -sf /usr/lib/x86_64-linux-gnu/libseccomp.so.2 $SC/lib/libseccomp.so
cat > $SC/pkg-config <<EOF
#!/bin/sh
# minimal pkg-config shim: only libseccomp is asked for
for a in "\$@"; do case \$a in
  --cflags) echo "-I$SC/include" ;;
  --libs) echo "-L$SC/lib -lseccomp" ;;
  --modversion) echo 2.5.4 ;;
  --exists|--atleast-version*) exit 0 ;;
esac; done
EOF
chmod +x $SC/pkg-config

echo "[$(ts)] runc"
(cd $B/src/runc && CGO_ENABLED=1 PKG_CONFIG=$SC/pkg-config go build -tags "seccomp urfave_cli_no_docs" \
  -ldflags "-X main.version=1.6.1 -X main.gitCommit=v1.6.1" -o $OUT/runc .)
echo "[$(ts)] containerd"
(cd $B/src/containerd && CGO_ENABLED=1 go build -tags "no_btrfs no_devmapper" \
  -ldflags "-X github.com/containerd/containerd/v2/version.Version=v2.4.3" \
  -o $OUT/ ./cmd/containerd ./cmd/containerd-shim-runc-v2 ./cmd/ctr)
echo "[$(ts)] dockerd + docker-proxy"
(cd $B/src/moby && CGO_ENABLED=1 go build -tags "exclude_graphdriver_btrfs exclude_graphdriver_devicemapper" \
  -ldflags "-X github.com/moby/moby/v2/dockerversion.Version=29.10.2 -X github.com/moby/moby/v2/dockerversion.GitCommit=docker-v29.10.2" \
  -o $OUT/ ./cmd/dockerd ./cmd/docker-proxy)
echo "[$(ts)] docker CLI"
(cd $B/src/cli && cp vendor.mod go.mod && { [ ! -f vendor.sum ] || cp vendor.sum go.sum; } && CGO_ENABLED=0 go build \
  -ldflags "-X github.com/docker/cli/cli/version.Version=29.10.2 -X github.com/docker/cli/cli/version.GitCommit=v29.10.2" \
  -o $OUT/docker ./cmd/docker)
echo "[$(ts)] buildx"
(cd $B/src/buildx && CGO_ENABLED=0 go build \
  -ldflags "-X github.com/docker/buildx/version.Version=v0.39.1 -X github.com/docker/buildx/version.Package=github.com/docker/buildx" \
  -o $OUT/docker-buildx ./cmd/buildx)
echo "[$(ts)] done"; ls -la $OUT; $OUT/runc --version | head -3; $OUT/containerd --version; $OUT/dockerd --version; $OUT/docker --version; $OUT/docker-buildx version
