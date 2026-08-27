.PHONY: up down logs lab lab-down reset test

up:
	docker compose up -d --build

down:
	docker compose down --remove-orphans

logs:
	docker compose logs -f sync-backend sync-frontend

lab:
	docker compose --profile lab up -d --build

lab-down:
	docker compose --profile lab down --remove-orphans

reset:
	docker compose --profile lab down -v --remove-orphans
	docker compose --profile lab up -d --build

test:
	python -m pytest -q tests/test_sync_logic.py
