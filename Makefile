.PHONY: up down seed test lint schemas migrate icd10cm
up:        ## start local stack (postgres, hapi-fhir, minio)
	docker compose up -d
down:
	docker compose down
seed:      ## load the unpacked data release into HAPI (http://localhost:8080/fhir) and verify it
	python scripts/load_hapi.py
schemas:
	python scripts/validate_schemas.py
migrate:   ## apply db/migrations/*.sql to the local postgres
	python scripts/migrate.py
icd10cm: migrate  ## download (checksum-verified) and load the CMS ICD-10-CM table
	python scripts/load_icd10cm.py
lint:
	ruff check .
test:
	pytest -q
