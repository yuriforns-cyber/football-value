# ADR 0011 — Escáner automático y cuotas de Winamax

**Problema.** Comparar a mano las cuotas de Winamax es lento y se pierden señales.

**Decisión.** Un escáner (`make scan`, `make scan-loop`) que lee las cuotas a través de OddsPapi, las valora con las mismas funciones que la ficha, guarda las señales en papel y crea avisos. **Nunca apuesta.**

- **Intermediario.** No se conoce una API pública de Winamax y no se lee su web con programas. OddsPapi documenta la casa `winamax.es`.
- **Referencia: Pinnacle, leída en la misma pasada.** La media de football-data (ADR 0003) se publica unas pocas veces por semana: compararla con una cuota de ahora crearía valor falso. Sin referencia completa y simultánea, la cuota no se valora.
- **Solo 1X2 y goles.** En tarjetas y córners no está comprobado que el proveedor cuente igual que Winamax (ADR 0008), y no hay referencia (ADR 0005).
- **Emparejar.** Liga, hora y los dos equipos tienen que coincidir con un partido del Radar. Basta un nombre casi idéntico y otro parecido, o que los dos sean el nuestro con apellido. Si hay duda, el nombre va a `make review` y no se valora.
- **Filtros propios.** Precio sin hora: descartado. EV por encima de `scanner.max_plausible_ev`: sospechoso, descartado. Partido empezado: descartado.
- **Se guarda todo.** `scan_evaluations` conserva también lo descartado, con su motivo, para poder juzgar el umbral.
- **Cuota mensual.** Tope en `sources.oddspapi.monthly_request_limit`. Una pasada gasta 2 peticiones por cada 5 ligas; ligas, equipos y mercados se guardan 30 días. `scan-loop` alarga la espera si no va a llegar a fin de mes.
- **La clave** solo vive en `.env`. El proveedor obliga a mandarla en la dirección, así que ningún error, registro ni aviso incluye esa dirección.

**Descartado.** Leer la web de Winamax con un programa, y apostar automáticamente.

**Comprobado con una clave gratuita (2026-12-25).** El plan incluye `winamax.es` y `pinnacle`, con 250 peticiones al mes. Los torneos 8 (LaLiga) y 17 (Premier) son correctos. La primera pasada, sobre una copia de la base, reconoció 7 de 8 partidos y valoró 35 cuotas, ninguna con señal; el octavo quedó en revisión por los nombres.

**Sin verificar.**
- Que la cuota recibida sea la que enseña Winamax en ese instante: el proveedor da la hora del último cambio que vio, no la de la casa.
- Que sus condiciones permitan guardar cuotas: no lo mencionan.

Si algo deja de coincidir, el escáner se para en vez de adivinar.

**Señal no es beneficio.** La ventaja frente a Winamax no está demostrada: el papel sirve para averiguarlo.
