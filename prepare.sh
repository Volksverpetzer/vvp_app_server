#!/bin/bash
# Set the version that /info reports: ./prepare.sh 1.9.0
#
# perl instead of `sed -i`: macOS' BSD sed reads `-i -e` as a backup suffix
# and has no `\s`, so it silently left the version unchanged (1.8.1 shipped
# reporting 1.8.0).
set -euo pipefail

version=${1:?usage: ./prepare.sh <version>}
file="$(dirname "$0")/vvp_app_server/__init__.py"

echo "Prepare Version: $version"
VERSION="$version" perl -pi -e 's/^__version__\s*=\s*".*"/__version__ = "$ENV{VERSION}"/' "$file"

if ! grep -qx "__version__ = \"$version\"" "$file"; then
    echo "error: $file was not updated" >&2
    exit 1
fi
cat "$file"
