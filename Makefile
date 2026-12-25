# footvalue — comandos reproducibles. Uso: make help
VENV   ?= .venv
# En Windows (Git Bash + make) el venv usa Scripts/ y python.exe.
ifeq ($(OS),Windows_NT)
# 3.13 y no "py -3": las versiones fijadas en requirements.txt no existen para 3.15.
PYTHON ?= py -3.13
PY     := $(VENV)/Scripts/python.exe
# Fuerza UTF-8 en consola y ficheros (Windows usa cp1252 por defecto).
export PYTHONUTF8 := 1
export PYTHONIOENCODING := utf-8
else
PYTHON ?= python3
PY     := $(VENV)/bin/python
endif
# pip vía "python -m pip": en Windows pip.exe no puede actualizarse a sí mismo.
PIP    := $(PY) -m pip

.DEFAULT_GOAL := help
.PHONY: help setup check-python venv install env check-config init-db test clean \
        ingest ingest-reparse coverage review api-football-leagues health backup restore backtest \
        calibrate-value quote kill unkill account risk-status ui \
        evaluate challenger book-closing daily scan scan-loop scan-setup inplay-backtest tennis \
        validate validate-markets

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

ingest: ## Descarga y carga todas las fuentes (reanudable; ARGS="--leagues E0 --seasons 2024-2025")
	$(PY) -m footvalue ingest $(ARGS)

ingest-reparse: ## Marca el crudo para volver a parsear (ARGS="--source football_data")
	$(PY) -m footvalue ingest-reparse $(ARGS)

coverage: ## Informe de cobertura de datos en reports/ingest_coverage.csv
	$(PY) -m footvalue coverage

review: ## Cola de revisión de entidades (ARGS="confirm <id> <id_interno>" | "new <id>" | "reject <id>")
	$(PY) -m footvalue review $(or $(ARGS),list)

api-football-leagues: ## Sugiere api_football_id para config.yaml (necesita API_FOOTBALL_KEY)
	$(PY) -m footvalue api-football-leagues

health: ## Salud del pipeline (fuentes sin datos, errores); sale con 1 si hay problemas graves
	$(PY) -m footvalue health

backup: ## Copia verificada de la base y del crudo, con restauración de prueba
	$(PY) -m footvalue backup

restore: ## Restaura la última copia (o FILE=data/backups/footvalue_....json); aparta la base actual
	$(PY) -m footvalue restore $(if $(FILE),--file $(FILE),)

backtest: ## Backtest temporal, w por mercado e informe en reports/backtest/ (ARGS="--leagues E0")
	$(PY) -m footvalue backtest $(ARGS)

calibrate-value: ## Calibra el encogimiento del EV y los umbrales por mercado
	$(PY) -m footvalue calibrate-value

quote: ## Valora una candidata, dry-run (ARGS="--market match_odds_1x2 --selection home --odds 2.2 --league E0 --sharp-odds 2.1,3.4,3.6")
	$(PY) -m footvalue quote $(ARGS)

kill: ## KILL SWITCH: bloquea toda propuesta de stake (REASON="motivo")
	$(PY) -m footvalue kill --reason "$(REASON)"

unkill: ## Desactiva el kill switch (REASON="motivo")
	$(PY) -m footvalue unkill --reason "$(REASON)"

account: ## Estado de una cuenta (ARGS="--bookmaker winamax --status limited --max-stake 15")
	$(PY) -m footvalue account $(ARGS)

risk-status: ## Bankroll, cuentas y bloqueos activos
	$(PY) -m footvalue risk-status

ui: ## Abre la interfaz (ficha de decisión, historial, riesgo) en http://localhost:8501
	$(PY) -m streamlit run footvalue/ui/app.py --server.headless true --server.address localhost --browser.gatherUsageStats false

evaluate: ## Liquida lo pendiente e informe de CLV, ROI, yield, drawdown y vetos (reports/evaluation/)
	$(PY) -m footvalue evaluate $(ARGS)

challenger: ## Compara una config candidata con la actual fuera de muestra (CONFIG=ruta.yaml)
	$(PY) -m footvalue challenger $(CONFIG) $(ARGS)

book-closing: ## Cuota de cierre de tu casa para una decisión (ARGS="<id> <cuota>")
	$(PY) -m footvalue book-closing $(ARGS)

daily: ## Tarea diaria con reintentos: ingesta, liquidación, informe, salud y copia
	$(PY) -m footvalue daily

scan: ## Escáner, una pasada: cuotas de Winamax contra la referencia (papel y avisos; nunca apuesta)
	$(PY) -m footvalue scan

scan-loop: ## Escáner que se repite solo hasta que lo pares con Ctrl+C
	$(PY) -m footvalue scan --loop

scan-setup: ## Comprueba tu clave de OddsPapi, las ligas y los mercados
	$(PY) -m footvalue scan-setup

validate: ## Mide la rentabilidad histórica por casa, mercado y liga (no descarga nada)
	$(PY) -m footvalue validate

validate-markets: ## Comprueba los cálculos de hándicap, ambos marcan, goles por equipo...
	$(PY) -m footvalue validate-markets

inplay-backtest: ## Ajusta y mide el cálculo en directo (al descanso)
	$(PY) -m footvalue inplay-backtest

tennis: ## Lee tus ficheros de data/manual/tennis, ajusta el modelo de tenis y lo mide
	$(PY) -m footvalue tennis

test: ## Ejecuta los tests
	$(PY) -m pytest

clean: ## Borra cachés (no toca datos ni base de datos)
	find . -path ./$(VENV) -prune -o -type d \( -name __pycache__ -o -name .pytest_cache -o -name '*.egg-info' \) -print -exec rm -rf {} +
