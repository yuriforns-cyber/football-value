# Recuperación: levantar el sistema desde cero en otra máquina

## Requisitos

Python ≥ 3.11, GNU Make y git. Unos 1,5 GB libres: la base ocupa ~400 MB y cada copia otro tanto.

## Opción A: con copia de seguridad (recomendada)

Lo que no está en git hay que llevarlo a mano: `data/backups/` (la última copia: `.json`, `.sqlite` y `_raw.tar.gz`) y tu `.env`. Si usas tenis, también `data/manual/tennis/`.

```bash
git clone <tu-repo> football-value
```

```bash
cd football-value && make setup
```

Copia `data/backups/` y `.env` a la nueva máquina y después:

```bash
make restore
```

`restore` comprueba el sha256 y la integridad de la copia, aparta la base actual (no la borra) y restaura el crudo que falte, sin sobrescribir el que ya exista.

```bash
make health
```

## Opción B: sin copia

```bash
make setup
```

```bash
make ingest
```

Se reconstruye todo lo que sigue publicado en football-data (unos 8 minutos). **No se recupera:**
- las versiones intermedias de la temporada en curso que ya no están en la fuente;
- lo cargado desde Understat o API-Football si esas fuentes cambian o caen;
- tus CSV de `data/manual/` (no están en git);
- las decisiones y apuestas registradas (Fases 3-5).

Por eso conviene hacer `make backup` con frecuencia.

## Comprobaciones después de recuperar

| Comando | Qué esperar |
|---|---|
| `make check-config` | "Configuración válida" |
| `make test` | Todos los tests en verde |
| `make health` | Sin ERROR, salvo las fuentes que ya sabes que están caídas o sin clave |
| `make coverage` | Los mismos partidos por liga y temporada que antes |
