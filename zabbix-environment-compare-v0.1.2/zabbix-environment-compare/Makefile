.PHONY: up down lab lab-down lab-reset logs lab-logs test

LAB_SERVICES=compare-zbx1-db compare-zbx1-server compare-zbx1-web compare-zbx2-db compare-zbx2-server compare-zbx2-web compare-lab-seed

up:
	docker compose up -d --build compare-backend compare-frontend

down:
	docker compose down

lab:
	docker compose --profile lab up -d --build

lab-down:
	docker compose --profile lab stop $(LAB_SERVICES)

lab-reset:
	docker compose --profile lab down -v --remove-orphans
	docker compose --profile lab up -d --build

logs:
	docker compose logs -f compare-backend compare-frontend

lab-logs:
	docker compose --profile lab logs -f compare-lab-seed compare-zbx1-web compare-zbx2-web

test:
	python -m pytest -q
