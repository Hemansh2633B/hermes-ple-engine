#!/usr/bin/env bash
# Build CPython from official GitHub sources against the host's (Debian 12) runtime
# libraries. uv-managed CPython (python-build-standalone) and the python:3.12-slim
# image cannot be downloaded in the validation sandbox. Headers are generated from
# the upstream sources matching each runtime library's version.
set -euo pipefail
B=/home/user/p5/build
S=$B/src; D=$B/deps; DL=$B/dl; mkdir -p "$S" "$D/include" "$D/lib" "$DL"
LIB=/usr/lib/x86_64-linux-gnu
ts() { date -u +%H:%M:%SZ; }
fetch() { # repo ref dir
  [ -d "$S/$3" ] && return 0
  curl -sSfL -o "$DL/$3.tar.gz" "https://codeload.github.com/$1/tar.gz/refs/$2"
  mkdir -p "$S/$3"; tar -xzf "$DL/$3.tar.gz" -C "$S/$3" --strip-components=1
  echo "$1 $2 sha256=$(sha256sum "$DL/$3.tar.gz" | cut -c1-16)"
}
fetch openssl/openssl tags/openssl-3.0.20 openssl
fetch libffi/libffi tags/v3.4.4 libffi
fetch madler/zlib tags/v1.2.13 zlib
fetch sqlite/sqlite tags/version-3.40.1 sqlite
fetch tukaani-project/xz tags/v5.4.1 xz
fetch python/cpython-source-deps tags/bzip2-1.0.8 bzip2
fetch python/cpython tags/v3.14.6 cpython314
fetch python/cpython tags/v3.12.16 cpython312

echo "[$(ts)] headers"
if [ ! -f $D/include/openssl/ssl.h ]; then
  # Debian's OpenSSL build options, so feature macros match the system libssl.so.3
  (cd $S/openssl && ./Configure linux-x86_64 no-idea no-mdc2 no-rc5 no-zlib no-ssl3 no-ssl3-method \
     enable-rfc3779 enable-cms no-capieng no-rdrand >/dev/null && make -s build_generated >/dev/null)
  cp -r $S/openssl/include/openssl $D/include/
fi
ln -sf $LIB/libssl.so.3 $D/lib/libssl.so; ln -sf $LIB/libcrypto.so.3 $D/lib/libcrypto.so
python3 - "$S/libffi" "$D/include" <<'PY'
import pathlib, re, sys
src, inc = map(pathlib.Path, sys.argv[1:3])
h = (src / "include/ffi.h.in").read_text()
vals = {"VERSION": "3.4.4", "TARGET": "X86_64", "HAVE_LONG_DOUBLE": "1",
        "HAVE_LONG_DOUBLE_VARIANT": "0", "FFI_EXEC_TRAMPOLINE_TABLE": "0",
        "FFI_VERSION_STRING": "3.4.4", "FFI_VERSION_NUMBER": "30404"}
h = re.sub(r"@(\w+)@", lambda m: vals[m.group(1)], h)
(inc / "ffi.h").write_text(h)
(inc / "ffitarget.h").write_text((src / "src/x86/ffitarget.h").read_text())
PY
ln -sf $LIB/libffi.so.8 $D/lib/libffi.so
(cd $S/zlib && ./configure >/dev/null) && cp $S/zlib/zlib.h $S/zlib/zconf.h $D/include/
ln -sf /lib/x86_64-linux-gnu/libz.so.1 $D/lib/libz.so
cp $S/bzip2/bzlib.h $D/include/; ln -sf /lib/x86_64-linux-gnu/libbz2.so.1.0 $D/lib/libbz2.so
sed -e 's/--VERS--/3.40.1/' -e 's/--VERSION-NUMBER--/3040001/' -e 's/--SOURCE-ID--/upstream version-3.40.1/' \
  $S/sqlite/src/sqlite.h.in > $D/include/sqlite3.h
cp $S/sqlite/src/sqlite3ext.h $D/include/; ln -sf $LIB/libsqlite3.so.0 $D/lib/libsqlite3.so
cp -r $S/xz/src/liblzma/api/lzma.h $S/xz/src/liblzma/api/lzma $D/include/
ln -sf /lib/x86_64-linux-gnu/liblzma.so.5 $D/lib/liblzma.so

build_py() { # srcdir prefix destdir
  echo "[$(ts)] CPython $(basename "$1") -> $2"
  rm -rf "$B/obj-$(basename "$1")" "$3"; mkdir -p "$B/obj-$(basename "$1")"
  cd "$B/obj-$(basename "$1")"
  CPPFLAGS="-I$D/include" LDFLAGS="-L$D/lib" \
  ZLIB_CFLAGS="-I$D/include" ZLIB_LIBS="-L$D/lib -lz" \
  BZIP2_CFLAGS="-I$D/include" BZIP2_LIBS="-L$D/lib -lbz2" \
  LIBLZMA_CFLAGS="-I$D/include" LIBLZMA_LIBS="-L$D/lib -llzma" \
  LIBFFI_CFLAGS="-I$D/include" LIBFFI_LIBS="-L$D/lib -lffi" \
  LIBSQLITE3_CFLAGS="-I$D/include" LIBSQLITE3_LIBS="-L$D/lib -lsqlite3" \
    "$1/configure" --prefix="$2" --with-openssl="$D" >configure.log 2>&1
  make -s -j2 >make.log 2>&1 || { tail -30 make.log; exit 1; }
  make -s install DESTDIR="$3" >install.log 2>&1
  grep -A8 -E "Failed to build|missing|Following modules built" make.log | head -20 || true
  "$3$2/bin/python3" -c 'import sys, ssl, sqlite3, ctypes, zlib, bz2, lzma, hashlib; print(sys.version.split()[0], ssl.OPENSSL_VERSION, "sqlite", sqlite3.sqlite_version)' \
    || { echo "import check failed for $1"; exit 1; }
  cd "$B"
}
build_py "$S/cpython314" /opt/harness/python/cpython-3.14.6-linux-x86_64-gnu "$B/py314"
build_py "$S/cpython312" /usr/local "$B/py312"
echo "[$(ts)] done"
