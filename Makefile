.PHONY: up down seed test lint schemas
up:        ## start local stack (postgres, hapi-fhir, minio)
	docker compose up -d
down:
	docker compose down
seed:      ## generate synthetic data and load into HAPI (implemented in week 2)
	@echo "TODO: run data/generators and load bundles into HAPI at http://localhost:8080/fhir"
schemas:
	python scripts/validate_schemas.py
lint:
	ruff check .
test:
	pytest -q
