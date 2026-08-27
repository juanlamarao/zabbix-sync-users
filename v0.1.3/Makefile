.PHONY: up down reset logs ps build seed

up:
	docker compose up -d --build

build:
	docker compose build

down:
	docker compose down

reset:
	docker compose down -v --remove-orphans
	docker compose up -d --build

logs:
	docker compose logs -f --tail=150

ps:
	docker compose ps

seed:
	docker compose run --rm lab-seed
