#!/bin/bash
echo "Running Synthea via Docker to generate baseline patient pool..."

# Create target output directory inside data
mkdir -p ./raw_synthea

# Run official Synthea docker image and mount the raw_synthea folder
docker run --rm -v "$(pwd)/raw_synthea:/output" syntheateam/synthea -p 120

echo "Synthea generation complete!"