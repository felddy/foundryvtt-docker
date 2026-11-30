#!/bin/bash

# Usage: foundry-status [--idle]
# Example: docker compose exec -T foundry foundry-status --idle
set -o pipefail

usage="Usage: foundry-status [--idle | --help]"
case "$#:${1-}" in
  0: | 1:--idle) ;;
  1:--help)
    echo "${usage}"
    echo "Print the local Foundry status as JSON."
    echo "With --idle, print nothing and exit 0 for an empty active world,"
    echo "1 for connected users, or 2 when the state cannot be determined."
    exit 0
    ;;
  *)
    echo "${usage}" >&2
    exit 2
    ;;
esac

# Resolve the installed symlink so this works from any working directory.
script_dir=$(dirname "$(realpath "$0")")

# curl appends the HTTP code as a second JSON value. Feed the body directly
# to jq so Bash cannot discard embedded NUL bytes before validation.
result=$(
  "${script_dir}/request_status.sh" --show-error --max-time 5 --write-out $'\n%{http_code}\n' \
    | jq --compact-output --slurp --arg mode "${1-}" '
      if .[-1] < 200 or .[-1] >= 300 then
        error("Foundry status request returned HTTP \(.[-1])")
      elif length != 2 or (.[0] | type) != "object" then
        error("expected one Foundry status object")
      else .[0] end
      | if $mode != "--idle" then .
        elif .active != true or (.world | type != "string" or length == 0) then
          error("cannot confirm an active world")
        elif (.users | type != "number" or (isfinite | not) or . < 0 or floor != .) then
          error("cannot determine the connected user count")
        else .users == 0 end
    '
) || exit 2

if [[ ${1-} == --idle ]]; then
  [[ ${result} == true ]]
else
  printf '%s\n' "${result}"
fi
