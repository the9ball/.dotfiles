#!/bin/bash
# Check that the pinned winget manifests exist on winget-pkgs master.
set -euo pipefail

manifest_path=winget.json
github_contents_url=https://api.github.com/repos/microsoft/winget-pkgs/contents
base_url=${WINGET_VERSIONS_BASE_URL:-$github_contents_url}

# Return success when CI must check; uncertainty deliberately requires a check.
needs_check() {
    local event=$1 before=$2 sha=$3 base changes
    [[ $sha =~ ^[0-9a-f]{40}$ && $sha == "$(git rev-parse --verify HEAD 2>/dev/null)" ]] || return 0
    case "$event" in
        pull_request) base='HEAD^1' ;;
        push|workflow_dispatch)
            [[ $before =~ ^[0-9a-f]{40}$ && $before != 0000000000000000000000000000000000000000 ]] || return 0
            base=$before
            ;;
        *) return 0 ;;
    esac
    # Treat renames as a deletion and addition so either endpoint is detected.
    changes=$(git diff --name-status --no-renames "$base" HEAD -- "$manifest_path") || return 0
    [[ -n $changes ]]
}

# Return 0 for a manifest file, 1 for an absent/non-file path, and 2 for a failed request.
check_manifest_path() {
    local manifest=$1 url="$base_url/$1" fixture_path stage response status curl_exit entry_exit
    local -a headers=()
    if [[ $base_url == file://* ]]; then
        # Fixture paths use file URLs, but curl's success does not establish a regular file.
        fixture_path=${base_url#file://}
        fixture_path=${fixture_path//%20/ }
        fixture_path=${fixture_path//%25/%}
        if [[ $fixture_path =~ ^/[A-Za-z]:/ ]]; then
            fixture_path=${fixture_path:1}
        fi
        [[ -f "$fixture_path/$manifest" ]]
        return
    fi
    if [[ $base_url == "$github_contents_url" ]]; then
        url+='?ref=master'
        if [[ -n ${GH_TOKEN:-} ]]; then
            headers=(-H "Authorization: Bearer $GH_TOKEN")
        fi
    fi
    for stage in first retry; do
        curl_exit=0
        response=$(curl -q --silent --show-error --connect-timeout 10 --max-time 20 \
            --proto '=https' --write-out $'\n%{http_code}' "${headers[@]}" "$url") || curl_exit=$?
        status=${response##*$'\n'}
        status=${status%$'\r'}
        if [[ $curl_exit == 0 && $status == 200 ]]; then
            entry_exit=0
            # A Contents API directory response is an array even when it has one entry.
            jq -es --arg path "$manifest" '
                length == 1 and (.[0] | if type == "object" then .type == "file" and .path == $path else false end)
            ' <<< "${response%$'\n'*}" > /dev/null || entry_exit=$?
            case "$entry_exit" in
                0|1) return "$entry_exit" ;;
            esac
        elif [[ $curl_exit == 0 && $status == 404 ]]; then
            return 1
        fi
        printf '%s: %s request failed (HTTP %s, curl exit %s)\n' "$manifest" "$stage" "$status" "$curl_exit" >&2
    done
    return 2
}

# Validate every ID and version before building any URL, then check the exact pinned paths.
check_versions() {
    local packages package_id version manifest status
    # Validate the whole manifest, including case-insensitive ID uniqueness,
    # before emitting TSV values for use as URL path segments.
    packages=$(jq -bers '
      if length != 1 then error("Expected one winget manifest") else .[0] end
      | [.Sources[].Packages[]] as $packages
      | if ($packages | length) == 0 then error("No winget packages") else $packages end
      | if all(.[]; .PackageIdentifier | type == "string" and
          test("\\A[A-Za-z0-9][A-Za-z0-9_+-]*(\\.[A-Za-z0-9][A-Za-z0-9_+-]*)+\\z"))
        then . else error("Invalid winget package ID") end
      | if ([.[].PackageIdentifier | ascii_downcase] | unique | length) == length
        then . else error("Duplicate winget package ID") end
      | if all(.[]; .Version | type == "string" and test("\\A[0-9]+(\\.[0-9]+){1,3}\\z"))
        then . else error("Missing or invalid winget Version") end
      | .[] | [.PackageIdentifier, .Version] | @tsv
    ' "$manifest_path") || return 1

    while IFS=$'\t' read -r package_id version; do
        # Keep the ID's case everywhere except the first path segment.
        manifest="manifests/$(printf '%s' "${package_id:0:1}" | LC_ALL=C tr '[:upper:]' '[:lower:]')/${package_id//./\/}/$version/$package_id"
        status=0
        check_manifest_path "$manifest.installer.yaml" || status=$?
        if [[ $status == 1 ]]; then
            status=0
            check_manifest_path "$manifest.yaml" || status=$?
        fi
        if [[ $status == 1 ]]; then
            printf '%s %s: pinned manifest not found\n' "$package_id" "$version" >&2
        fi
        [[ $status == 0 ]] || return "$status"
        printf '%s %s: pinned manifest exists\n' "$package_id" "$version"
    done <<< "$packages"
}

case "$*" in
    check) check_versions ;;
    *)
        if [[ $# == 4 && $1 == check-if-changed ]]; then
            if needs_check "$2" "$3" "$4"; then
                check_versions
            else
                echo 'winget.json unchanged; skipping pinned version checks'
            fi
        else
            echo 'Usage: winget-versions.sh check | check-if-changed <event> <before> <sha>' >&2
            exit 2
        fi
        ;;
esac
