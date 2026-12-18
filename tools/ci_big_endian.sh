#!/usr/bin/env bash
set -euo pipefail

arch=$1
root=$RUNNER_TEMP/$arch
triple=${arch/ppc/powerpc}-linux-gnu
mkdir -p "$root"
(
  cd "$root"
  packages=(
    python3.14-minimal libpython3.14-minimal libpython3.14-stdlib libpython3.14-dev
    libssl3t64 libexpat1 zlib1g libbz2-1.0 libc6 libdb5.3t64 libffi8 libgcc-s1 liblzma5
    libncursesw6 libreadline8t64 libsqlite3-0 libtinfo6 libuuid1 libzstd1
  )
  apt-get -o Acquire::Retries=3 download "${packages[@]/%/:$arch}"
  for deb in *.deb; do
    dpkg-deb -x "$deb" .
  done
)

# QEMU's -L redirects open("/") to the guest tree, which breaks directory-relative resource lookups.
# Load guest libraries explicitly and keep sys.executable pointing at the wrapper for subprocesses.
python=$root/usr/bin/python
cat >"$python" <<EOF
#!/bin/sh
exec qemu-$arch "$root"/usr/lib64/ld*.so.* --library-path "$root/usr/lib/$triple" \
  --argv0 "$python" "$root/usr/bin/python3.14" "\$@"
EOF
chmod +x "$python"
"$python" -c 'import platform, sys; print(sys.version, platform.machine(), sys.byteorder); assert sys.byteorder == "big"'

cat >"$root/cross.ini" <<EOF
[binaries]
c = '$triple-gcc'
ar = '$triple-ar'
strip = '$triple-strip'
python = '$python'

[host_machine]
system = 'linux'
cpu_family = '$arch'
cpu = '$arch'
endian = 'big'

[built-in options]
c_args = ['-I$root/usr/include/python3.14', '-I$root/usr/include']
EOF
meson setup --cross-file "$root/cross.ini" --buildtype release -Dwork_steps=true "$root/build"
meson compile -C "$root/build" -j 2

site=$root/usr/lib/python3.14/dist-packages
mkdir -p "$site"
# The reachability checks resolve Python sources relative to the checkout.
cp -as "$PWD/src/turbohtml" "$site/"
cp "$root"/build/{_html.*.so,_version.py} "$site/turbohtml/"
printf '%s\n' "$RUNNER_TEMP/deps" >"$site/test.pth"

# Under QEMU, collecting every case in each xdist worker took up to nine minutes before the first test.
# Split by file before collection. The default group picks up new tests.
first=()
second=()
while IFS= read -r -d '' file; do
  case $file in
    tests/conformance/*|tests/_html/fuzz/test_self_test.py) continue ;;
    tests/_html/tokenizer/*|tests/build/*|tests/core/*) group=native-1 ;;
    tests/_html/*) group=native-2 ;;
    tests/css/minify/*|tests/css/select/test_selector.py) group=css-1 ;;
    tests/css/*) group=css-2 ;;
    tests/query/xpath/test_eval.py) group=query-1 ;;
    tests/query/*) group=query-2 ;;
    tests/serialize/*|tests/migration/*|tests/clean/*) group=documents-1 ;;
    tests/extract/*|tests/validate/*) group=documents-2 ;;
    tests/test_fuzz_amplify*|tests/test_bench_worker.py) group=tools-1 ;;
    tests/test_fuzz_*|tests/test_bench_*) group=tools-2 ;;
    tests/tokenizer/*|tests/js/*) group=other-1 ;;
    *) group=other-2 ;;
  esac
  case $group in
    "$SUITE-1") first+=("$file") ;;
    "$SUITE-2") second+=("$file") ;;
  esac
done < <(git ls-files -z 'tests/test_*.py' 'tests/*/test_*.py' 'tests/*_test.py')

run_suite() {
  local tmp=$root/$1
  shift
  if (($# == 0)); then
    echo "No test files assigned to $SUITE in $tmp" >&2
    return 1
  fi
  mkdir -p "$tmp"
  TMPDIR=$tmp "$python" -m pytest -q --no-cov -p no:cacheprovider --durations=10 "$@"
}

run_suite first "${first[@]}" &
pid=$!
run_suite second "${second[@]}"
wait "$pid"
