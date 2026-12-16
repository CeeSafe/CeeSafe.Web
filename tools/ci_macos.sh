#!/bin/sh
# CeeSafe.Web's CI steps on macOS arm64 (.buildkite/pipeline.yml; any Mac with the command line tools and Homebrew can
# run it). The steps are those of .github/workflows/ci.yml's macos-15 jobs: change both together.
#
#   sh tools/ci_macos.sh tests     layering, docs/api, check/fmt/doc, the tests (native, interpreted), the examples
#   sh tools/ci_macos.sh sweeps    the tests with ASan and UBSan, the allocation sweep, the cancellation sweep
#
# The compiler is the release that ci.yml pins (CEESAFE_VERSION), checked against its SHA256SUMS and kept in out/ci/:
# an installed ceesafec is neither used nor changed. Logs go to out/ci/. No credential is read.
set -eu
cd "$(dirname "$0")/.."
part=${1:-}
case "$part" in tests | sweeps) ;; *) echo "usage: sh tools/ci_macos.sh tests|sweeps" >&2; exit 2 ;; esac
[ "$(uname -s) $(uname -m)" = "Darwin arm64" ] || { echo "ci_macos.sh: not macOS on arm64" >&2; exit 2; }
rm -rf out/ci
mkdir -p out/ci/bin
sw_vers
cc --version | head -1

echo "--- The released ceesafec that ci.yml pins"
version=$(sed -n 's/^  CEESAFE_VERSION: \(v[0-9.]*\).*/\1/p' .github/workflows/ci.yml)
[ -n "$version" ] || { echo "ci_macos.sh: no CEESAFE_VERSION in ci.yml" >&2; exit 1; }
from=https://github.com/CeeSafe/CeeSafe/releases/download/$version
for file in ceesafec-osx-arm64.tar.gz SHA256SUMS; do
    curl -fsSL --retry 5 --retry-all-errors -o "out/ci/$file" "$from/$file"
done
(cd out/ci && grep ' ceesafec-osx-arm64.tar.gz$' SHA256SUMS | shasum -a 256 -c - && tar -xzf ceesafec-osx-arm64.tar.gz -C bin)
PATH="$PWD/out/ci/bin:$PATH"
export PATH
[ "$(command -v ceesafec)" = "$PWD/out/ci/bin/ceesafec" ]
[ "$(ceesafec --version)" = "ceesafec ${version#v}" ]
ceesafec --version

echo "--- OpenSSL"
brew list openssl@3 > /dev/null 2>&1 || brew install openssl@3
"$(brew --prefix openssl@3)/bin/openssl" version

# Runs a step with its output in out/ci/<name>.log, and shows the log's end; a failure is kept for the exit status, so
# that the later steps still run.
failed=0
step() {
    name=$1
    shift
    echo "+++ $name: $*"
    if "$@" > "out/ci/$name.log" 2>&1; then echo "$name: ok"; else echo "$name: FAILED"; failed=1; fi
    tail -n 30 "out/ci/$name.log"
}

if [ "$part" = sweeps ]; then
    step sanitizers-alloc python3 tools/run_tests.py --jobs 0 --no-interp --sanitize --alloc-sweep
    step cancel python3 tools/run_tests.py --jobs 0 --no-interp --sanitize --no-native --cancel-sweep
    exit "$failed"
fi

packages() {
    for p in packages/*/; do
        echo "== $p"
        (cd "$p" && ceesafec fetch && git diff --exit-code -- ceesafe.lock && ceesafec check && ceesafec fmt --check &&
            ceesafec doc --missing) || return 1
    done
}
echo_example() {
    (cd examples/echo && ceesafec fetch && git diff --exit-code -- ceesafe.lock && ceesafec check &&
        ceesafec build -o out/echo)
}
bound() { (cd packages/web_http1 && ceesafec test --cflag -DCEE_POLLS=1 --filter bound); }
isolated() {
    (cd examples/http1 && ceesafec fetch && git diff --exit-code -- ceesafe.lock && ceesafec build) &&
        python3 tools/isolated_check.py
}
step layers python3 tools/check_layers.py
step api python3 tools/api_check.py
step roots python3 tools/update_roots.py --check
step packages packages
step tests python3 tools/run_tests.py --jobs 0 --timeout 600
step echo echo_example
step bound bound
step isolated isolated
exit "$failed"
