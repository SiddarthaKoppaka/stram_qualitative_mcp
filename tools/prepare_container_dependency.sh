#!/bin/sh
set -eu

expected_commit=4a44c7d4b844bd276ff66c4be202be8fa2b77f3f
source_path=${1:-../stram_data}
archive_path=$(mktemp -d)
trap 'rm -rf "$archive_path"' EXIT

git -C "$source_path" cat-file -e "$expected_commit^{commit}"
git -C "$source_path" archive "$expected_commit" | tar -x -C "$archive_path"
install -d -m 0755 vendor
uv build --wheel --out-dir vendor "$archive_path"
test -f vendor/stram_data-1.16.0-py3-none-any.whl
sha256sum vendor/stram_data-1.16.0-py3-none-any.whl
