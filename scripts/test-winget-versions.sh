#!/bin/bash
# Exercise pinned version checks with file fixtures and offline HTTP/Git responses.
set -euo pipefail

script_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
temporary_directory=$(mktemp -d)
trap 'rm -rf -- "$temporary_directory"' EXIT
cd -- "$temporary_directory"

fixture_directory=${PWD//%/%25}
export WINGET_VERSIONS_BASE_URL="file://${fixture_directory// /%20}"
fixture_contents_url='https://fixtures.invalid/contents'
export fixture_sha=1234567890123456789012345678901234567890
export fixture_before=abcdefabcdefabcdefabcdefabcdefabcdefabcd

# Simulate Contents API responses without allowing live HTTP requests.
curl() {
    local url=${*: -1} path
    printf '%s\n' "$url" >> requests
    [[ $url == https://fixtures.invalid/contents/* && -n ${fixture_http:-} ]] || return 2
    if [[ $fixture_http == 200 ]]; then
        path=${url#https://fixtures.invalid/contents/}
        if [[ ${fixture_entry:-file} == directory ]]; then
            printf '[{"type":"file","path":"%s/child"}]' "$path"
        else
            printf '{"type":"file","path":"%s"}' "$path"
        fi
    fi
    printf '\n%s' "$fixture_http"
}

# Emulate only the read-only Git queries used by the CI guard.
git() {
    case "$*" in
        'rev-parse --verify HEAD') printf '%s\n' "$fixture_sha" ;;
        "diff --name-status --no-renames HEAD^1 HEAD -- winget.json" | \
        "diff --name-status --no-renames $fixture_before HEAD -- winget.json")
            printf '%s' "${fixture_diff:-}"
            return "${fixture_diff_exit:-0}"
            ;;
        *) return 128 ;;
    esac
}
export -f curl git

# Write a minimal export containing the supplied package objects.
write_manifest() {
    printf '{"Sources":[{"Packages":[%s]}]}\n' "$1" > winget.json
}

# Check the exit status, diagnostic, and total request attempts for one case.
assert_check() {
    local name=$1 expected_status=$2 expected_line=$3 expected_requests=$4 status=0
    shift 4
    : > requests
    bash "$script_directory/winget-versions.sh" "$@" > output 2>&1 || status=$?
    if [[ $status != "$expected_status" ]] || ! grep -Fq -- "$expected_line" output ||
        [[ $(wc -l < requests) -ne $expected_requests ]]; then
        printf 'FAIL %s: exit %s (expected %s), requests %s (expected %s), expected output: %s\n' \
            "$name" "$status" "$expected_status" "$(wc -l < requests)" "$expected_requests" "$expected_line" >&2
        cat output >&2
        exit 1
    fi
    printf 'PASS %s\n' "$name"
}

installer='{"PackageIdentifier":"Sample.Installer","Version":"2.3.4.0"}'
singleton='{"PackageIdentifier":"9sample.Singleton","Version":"1.2"}'
mkdir -p manifests/s/Sample/Installer/2.3.4.0 manifests/9/9sample/Singleton/1.2
printf 'PackageIdentifier: Sample.Installer\n' > manifests/s/Sample/Installer/2.3.4.0/Sample.Installer.installer.yaml
printf 'PackageIdentifier: 9sample.Singleton\n' > manifests/9/9sample/Singleton/1.2/9sample.Singleton.yaml
write_manifest "$installer,$singleton"
assert_check 'installer and singleton manifests' 0 '9sample.Singleton 1.2: pinned manifest exists' 0 check

write_manifest '{"PackageIdentifier":"Sample/Invalid","Version":"1.2"}'
assert_check 'invalid ID' 1 'Invalid winget package ID' 0 check
write_manifest "$installer,${installer/Sample/sample}"
assert_check 'duplicate ID with different case' 1 'Duplicate winget package ID' 0 check
write_manifest '{"PackageIdentifier":"Sample.Installer"}'
assert_check 'missing version' 1 'Missing or invalid winget Version' 0 check
write_manifest '{"PackageIdentifier":"Sample.Installer","Version":"2.3-beta"}'
assert_check 'invalid version' 1 'Missing or invalid winget Version' 0 check
write_manifest '{"PackageIdentifier":"Sample.Installer","Version":"7"}'
assert_check 'one-component version' 1 'Missing or invalid winget Version' 0 check
write_manifest '{"PackageIdentifier":"Sample.Installer","Version":"2.3.4"}'
assert_check 'different pinned version is missing' 1 'pinned manifest not found' 0 check
mkdir -p manifests/s/Sample/Installer/2.3.4/Sample.Installer.installer.yaml \
    manifests/s/Sample/Installer/2.3.4/Sample.Installer.yaml
assert_check 'file URL rejects a same-named directory' 1 'pinned manifest not found' 0 check

write_manifest "$installer"
WINGET_VERSIONS_BASE_URL=$fixture_contents_url fixture_http=200 \
    assert_check 'HTTP 200 file exists' 0 'pinned manifest exists' 1 check
WINGET_VERSIONS_BASE_URL=$fixture_contents_url fixture_http=200 fixture_entry=directory \
    assert_check 'HTTP 200 directory is not a manifest' 1 'pinned manifest not found' 2 check
WINGET_VERSIONS_BASE_URL=$fixture_contents_url fixture_http=404 assert_check 'HTTP 404 does not retry either manifest path' 1 'pinned manifest not found' 2 check
WINGET_VERSIONS_BASE_URL=$fixture_contents_url fixture_http=503 assert_check 'HTTP 503 retries once and fails' 2 'retry request failed (HTTP 503' 2 check
fixture_diff=$'M\twinget.json' assert_check 'PR change' 0 'pinned manifest exists' 0 check-if-changed pull_request '' "$fixture_sha"
assert_check 'unchanged PR' 0 'skipping pinned version checks' 0 check-if-changed pull_request '' "$fixture_sha"
assert_check 'unknown checkout SHA' 0 'pinned manifest exists' 0 check-if-changed pull_request '' unknown
fixture_diff_exit=128 assert_check 'missing PR parent' 0 'pinned manifest exists' 0 check-if-changed pull_request '' "$fixture_sha"
fixture_diff=$'A\twinget.json' assert_check 'push change' 0 'pinned manifest exists' 0 check-if-changed push "$fixture_before" "$fixture_sha"
assert_check 'unchanged push' 0 'skipping pinned version checks' 0 check-if-changed push "$fixture_before" "$fixture_sha"
assert_check 'missing push before SHA' 0 'pinned manifest exists' 0 check-if-changed push '' "$fixture_sha"
assert_check 'all-zero push before SHA' 0 'pinned manifest exists' 0 check-if-changed push 0000000000000000000000000000000000000000 "$fixture_sha"
fixture_diff=$'M\twinget.json' assert_check 'dispatch change' 0 'pinned manifest exists' 0 check-if-changed workflow_dispatch "$fixture_before" "$fixture_sha"
assert_check 'unchanged dispatch' 0 'skipping pinned version checks' 0 check-if-changed workflow_dispatch "$fixture_before" "$fixture_sha"
fixture_diff_exit=128 assert_check 'unknown push base' 0 'pinned manifest exists' 0 check-if-changed push "$fixture_before" "$fixture_sha"

write_manifest ''
assert_check 'empty package list' 1 'No winget packages' 0 check
: > winget.json
assert_check 'empty manifest file' 1 'Expected one winget manifest' 0 check
mv -- winget.json renamed.json
fixture_diff=$'D\twinget.json' assert_check 'manifest deleted or renamed' 1 'winget.json' 0 check-if-changed pull_request '' "$fixture_sha"
