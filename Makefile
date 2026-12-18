# footvalue — comandos reproducibles. Uso: make help
PYTHON ?= python3
VENV   ?= .venv
PY     := $(VENV)/bin/python
PIP    := $(VENV)/bin/pip

.DEFAULT_GOAL := help
.PHONY: help setup check-python venv install env check-config init-db test clean

help: ## Muestra esta ayuda
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

setup: check-python venv install env check-config init-db ## Crea entorno, instala dependencias y base vacía
	@echo "Setup completado."

check-python: ## Verifica Python >= 3.11
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Se requiere Python >= 3.11 (usa PYTHON=python3.11)")'

venv: ## Crea el entorno virtual
	@test -x $(PY) || $(PYTHON) -m venv $(VENV)

install: venv ## Instala dependencias fijadas y el paquete en modo editable
	$(PIP) install --quiet --upgrade pip
	$(PIP) install --quiet -r requirements.txt
	$(PIP) install --quiet --no-deps -e .

env: ## Crea .env a partir de .env.example si no existe
	@test -f .env || (cp .env.example .env && echo "Creado .env desde .env.example: rellena tus claves.")

check-config: ## Valida config.yaml
	$(PY) -m footvalue check-config

init-db: ## Crea o migra la base de datos (idempotente)
	$(PY) -m footvalue init-db

test: ## Ejecuta los tests
	$(PY) -m pytest

clean: ## Borra cachés (no toca datos ni base de datos)
	find . -path ./$(VENV) -prune -o -type d \( -name __pycache__ -o -name .pytest_cache -o -name '*.egg-info' \) -print -exec rm -rf {} +
