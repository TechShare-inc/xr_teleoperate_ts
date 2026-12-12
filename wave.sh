#!/usr/bin/env bash
set -eu
exec "$(dirname -- "$0")/integrations/sharpa/tools/wave.sh" "$@"
