# ADR 0012 — Tenis: ganador del partido

**Problema.** Ampliar a tenis sin repetir el error de fiarse de un modelo que no mejora al mercado.

**Decisión.** Elo general y Elo por superficie, con peso extra al mejor de 5 sets (`footvalue/tennis/`). Se mide año a año contra el mercado sin margen, con pesos estimados solo con años anteriores. El modelo únicamente entra en el precio si la **mezcla mejora al mercado** con el intervalo entero por debajo de 0; si no, el precio es el del mercado. Sin cuotas de referencia, no hay precio.

- **Datos.** Ficheros anuales de tennis-data.co.uk. La web responde 403 a los programas y no se intenta esquivarlo: los descarga el usuario en `data/manual/tennis` y ejecuta `make tennis`.
- **Sin fuga.** Los partidos de un día se predicen todos antes de aprender de ninguno. El modelo es simétrico, así que el orden ganador-perdedor del fichero no revela nada.
- **Retiradas y walkover** no enseñan ni puntúan.

**Sin verificar.**
- No se ha medido con datos reales: aún no hay ficheros. Las pruebas usan partidos simulados.
- Los nombres de las columnas salen de lo que se sabe de esa web, no de un fichero leído. Si falta alguna, se dice cuál.
- Las reglas de Winamax cuando un jugador se retira.

**Límites.** No hay cuotas históricas de Winamax en tenis, el escáner no lo cubre y sus cuentas no se guardan en papel.
