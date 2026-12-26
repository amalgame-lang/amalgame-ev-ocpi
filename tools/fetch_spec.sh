#!/bin/bash
# Fetch the OCPI specification text the data model is extracted from
# (tools/extract_model.py) into spec-src/ (git-ignored: the text is
# CC BY-ND 4.0, see SPEC.md). Source: github.com/ocpi/ocpi, branches
#   release-2.1.1-bugfixes   (Markdown)
#   release-2.2.1-bugfixes   (AsciiDoc)
#   2.3.0/release/core       (AsciiDoc)
# The branches move with errata: model/*.json is committed, and
# runtime/Amalgame_Ev_Ocpi_Model.h records its sha256; regenerate and
# review the diff after a fetch.
set -eu
cd "$(dirname "$0")/.."
get() {   # get <ref> <path> <dest>
    curl -fsSL -H "Accept: application/vnd.github.raw" \
        "https://api.github.com/repos/ocpi/ocpi/contents/$2?ref=$1" -o "$3"
}
mkdir -p spec-src/211 spec-src/221 spec-src/230
for f in types version_information_endpoint credentials mod_locations mod_sessions mod_cdrs \
         mod_tariffs mod_tokens mod_commands status_codes transport_and_format; do
    get release-2.1.1-bugfixes "$f.md" "spec-src/211/$f.md"
done
for f in types version_information_endpoint credentials mod_locations mod_sessions mod_cdrs \
         mod_tariffs mod_tokens mod_commands mod_charging_profiles status_codes transport_and_format; do
    get release-2.2.1-bugfixes "$f.asciidoc" "spec-src/221/$f.asciidoc"
    get 2.3.0/release/core "$f.asciidoc" "spec-src/230/$f.asciidoc"
done
get 2.3.0/release/core copyright.asciidoc spec-src/230/copyright.asciidoc
echo "spec-src/ ready: python3 tools/extract_model.py && python3 tools/gen.py"
