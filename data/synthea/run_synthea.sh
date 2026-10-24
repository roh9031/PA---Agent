#!/bin/bash
# Regenerate the Synthea pool used by this project (see README.md). Run from data/synthea/.
# Requires Java 17+ and synthea-with-dependencies.jar build bd8a52b (sha256 in README.md).
set -euo pipefail
cd "$(dirname "$0")"

java -jar synthea-with-dependencies.jar \
  -s 1792640124438 -cs 1792640124438 \
  -r 20261022 -e 20261022 \
  -p 5000 \
  --exporter.baseDirectory=./raw_synthea/ \
  Massachusetts

echo "Synthea generation complete: ./raw_synthea/fhir"
