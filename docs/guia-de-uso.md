# Guía de uso: cómo encontrar valor con las cuotas de Winamax

La app no adivina resultados. Lo que hace es **comparar la cuota de Winamax con el precio "justo" del mercado**. Si Winamax paga más de lo que vale de verdad la apuesta, hay valor (EV positivo). Todo lo demás (stake, semáforo, bloqueos) sirve para que apuestes solo cuando la ventaja es real y con la cantidad adecuada.

> Idea clave: el backtest demostró que el modelo propio **no** mejora a las casas profesionales (w = 0). Por eso el precio justo sale de las **cuotas de referencia** que tú introduces. **Sin cuotas de referencia, la app no sirve para 1X2 ni para goles.**

---

## 0. Antes del primer día (una sola vez)

1. **Pon tu bankroll real** en `config.yaml`:
   ```yaml
   bankroll:
     initial: 5000.0   # ← cámbialo por el dinero que dedicas de verdad a esto
   ```
   El stake sugerido se calcula sobre esta cifra (como máximo el 2 % por apuesta).
2. **Comprueba el mínimo de Winamax.** `staking.min_stake` está a 1 € (sin verificar).
3. Si Winamax te limita la cuenta algún día, regístralo en la página **Riesgo** → «Estado de la cuenta» → `limited` y pon el stake máximo que te deja. La app recortará los stakes a esa cifra.

## 1. Rutina diaria

Abre **Git Bash** (o PowerShell; estos dos comandos funcionan en ambos):

```bash
cd ~/football-value
make daily
```

`make daily` descarga los resultados nuevos, liquida las apuestas terminadas, revisa la salud de los datos y hace una copia de seguridad. Mientras Understat esté caído saldrá `health=FALLO` por esa fuente: es normal y no afecta a los precios (los goles esperados tienen peso 0 en la configuración actual).

Después abre la app:

```bash
make ui
```

y entra en http://localhost:8501. Deja esa ventana abierta mientras la uses: si la cierras, la app se para. Para cerrarla tú, pulsa `Ctrl + C`.

### Radar: qué partidos mirar

La página **Radar** te ahorra ir partido por partido. Descarga sola los próximos partidos de tus ligas y calcula, para cada apuesta, la **cuota mínima** que tendría que pagar Winamax para que haya valor.

1. Entra en **Radar** y elige **1X2 y goles** o **Tarjetas**.
2. Ten Winamax abierto al lado y compara. Ejemplo: si en «Local» pone **2,36** y Winamax paga **2,20**, no hay valor. Si paga **2,40**, sí puede haberlo.
3. Cuando Winamax pague **eso o más**, ve a **Ficha de partido** y rellénala con la cuota de Winamax y la **media actual** de un comparador (apartados 2 y 3). **La ficha es la que decide**: usa cuotas del momento y tiene en cuenta tu bankroll y los bloqueos.

Lo que debes saber:

- **La app no lee Winamax.** La comparación la haces tú, a ojo.
- **Las cuotas medias no son en directo.** Arriba pone cuándo se actualizaron. Si han pasado muchas horas, o hay noticias de bajas, el mínimo puede haber cambiado.
- **Si Winamax paga muchísimo más que el mínimo, desconfía:** casi siempre es que ha salido una noticia y la media se ha quedado vieja.
- **Lo normal es encontrar poco o nada.** No bajes el listón por eso.
- **Tarjetas:** el precio es solo del modelo, así que ve con prudencia. Tarda unos segundos la primera vez con cada liga. El árbitro puede salir «sin publicar» hasta poco antes del partido.
- **«—»** significa que ninguna cuota admitida daría señal.

## 2. Conseguir las cuotas (el paso más importante)

Para cada partido necesitas **dos juegos de cuotas, tomados en el mismo momento**:

| Qué | De dónde | Para qué |
|---|---|---|
| **Tu casa** | Winamax | Es la cuota que cobrarías |
| **Referencia** | La **media del mercado** de un comparador de cuotas (la fila "media"/"average", **no** la máxima). Si solo tienes Pinnacle, también vale: en el backtest su precio es prácticamente igual que la media. | Es el precio "justo" contra el que se mide Winamax |

Reglas:

- **Copia las cuotas tal cual, con margen.** La app le quita el margen ella sola. No las ajustes tú.
- **Referencia de todas las selecciones o de ninguna.** En 1X2, las 3 (local, empate, visitante); en goles, las 2 (más y menos).
- **Misma línea.** Si en Winamax miras más/menos de 2,5 goles, la referencia también tiene que ser la de 2,5.
- **Que no pase el tiempo entre una y otra.** Si apuntas Winamax por la mañana y la referencia por la tarde, el valor puede ser falso.
- **Si puedes, que la media no incluya a Winamax.** Si la incluye, el valor que verás será algo menor de lo real (es el lado prudente, no pasa nada grave).

## 3. Rellenar la «Ficha de partido»

1. **Dry-run:** viene **apagado**, y así todo lo que aceptes o rechaces **se guarda**. Para practicar, **actívalo tú** antes de empezar (y otra vez si recargas la página). Apágalo cuando vayas a apostar de verdad.
2. **Liga** y **Casa** = `winamax`.
3. **Local** y **Visitante:** los nombres salen como los escribe football-data (por ejemplo, "Man United", "Ath Madrid", "Betis").
4. **Fecha: la fecha real del partido.** Es importante: si pones otra, cuando se descargue el resultado no se juntará con tu apuesta y no se liquidará sola.
5. **Hora** (opcional) y **Árbitro** (opcional; solo afecta a tarjetas, así que ponlo si apuestas tarjetas).
6. Pestañas de mercado:
   - **1X2:** las 3 cuotas de Winamax + las 3 de referencia.
   - **Goles O/U:** línea 2,5. Más/menos de Winamax + referencia.
   - **Tarjetas:** elige la línea (3,5 / 4,5 / 5,5) y pon solo las cuotas de Winamax. No hay referencia de mercado para tarjetas: el precio es solo del modelo. Ya aplica el reglamento de Winamax (amarilla 1, roja 2). La probabilidad se corrige con la frecuencia reciente de la liga; al desplegar la selección verás también la del modelo sin corregir.
   - **Córners:** desactivado para apostar (el modelo no es fiable aquí). Puedes mirar el precio, pero nunca dará señal.
   - No hace falta rellenar todas las selecciones de Winamax: pon solo las que te interesen.
7. Pulsa **«Calcular ficha»**. **Si después cambias cualquier dato (cuota, equipo, fecha…), vuelve a pulsarlo:** hasta entonces, la tabla de abajo sigue mostrando el cálculo anterior.

## 4. Leer el resultado

Las candidatas salen **ordenadas de más valor a menos**. Para cada una:

| Columna | Qué significa |
|---|---|
| **Cuota justa** | Lo que debería pagar la apuesta sin margen. Si Winamax paga más, hay valor. |
| **EV** | Ganancia esperada por cada euro apostado. +4 % = 4 céntimos por euro, a la larga. |
| **EV encogido** | El EV después de descontar el "espejismo": cuando buscas valor tiendes a elegir justo los casos en que el precio estaba mal medido. Este es el número que manda. |
| **Umbral** | El mínimo exigido: 3 % en 1X2 y goles, 5 % en tarjetas. |
| **Stake €** | Cuánto apostar (Kelly al 25 %, con todos los topes de riesgo aplicados). |
| **Señal** | **APOSTAR** solo si el EV encogido supera el umbral, la cuota está en rango y no hay bloqueos. |
| **Semáforo** | Lo fiable que es el precio (ver abajo). |

**Semáforo:**

- 🟢 **Verde:** hay muchos datos de los dos equipos y el modelo está de acuerdo con el mercado.
- 🟠 **Ámbar:** hay pocos datos, o el modelo y el mercado discrepan un poco, o el mercado no tiene referencia (tarjetas).
- 🔴 **Rojo:** muy pocos datos, **o faltan las cuotas de referencia**, o el modelo y el mercado discrepan mucho. Si sale rojo con APOSTAR, normalmente el mercado sabe algo (bajas, alineaciones, rotaciones). **Revisa las noticias antes de apostar.**

**Regla práctica para empezar:**

1. Solo **APOSTAR** con semáforo 🟢 o 🟠.
2. Con 🔴 y APOSTAR, apuesta solo si has revisado bajas y alineaciones y no encuentras el motivo de la discrepancia.
3. Nunca apuestes 1X2 ni goles **sin** cuotas de referencia.
4. Tarjetas: con prudencia. Esta temporada hay menos tarjetas de lo habitual en **Serie A, Serie B y Primeira Liga**, y el modelo puede pasarse en el "más".

### Ejemplo real (probado en esta instalación)

Arsenal – Chelsea, cuotas inventadas:

- Winamax 1X2: 2,30 / 3,40 / 3,30. Referencia: 2,15 / 3,50 / 3,60.
- Resultado para **Local @ 2,30**: cuota justa 2,199 · EV +4,6 % · EV encogido +4,0 % · umbral 3 % · **stake 44 €** · **APOSTAR** · semáforo 🔴 ("modelo y mercado discrepan 14,2 %").
- Cómo leerlo: Winamax paga más que el mercado, así que hay valor. Pero el modelo opina muy distinto del mercado, así que **antes de apostar mira las bajas** del partido.

## 5. Decidir y registrar (con Dry-run desactivado)

Abre la candidata (pulsa sobre ella):

- **Aceptar:** pon en «Stake real» lo que **de verdad** has apostado en Winamax y pulsa Aceptar. Se guardan tu cuota, la referencia, el precio del modelo y tu decisión.
  - Si al ir a apostar la cuota de Winamax ha bajado, **vuelve a calcular la ficha con la cuota nueva** antes de aceptar. El valor puede haber desaparecido.
- **Rechazar:** si la app dice APOSTAR pero tú no apuestas, **recházala con su motivo** (alineación dudosa, la cuota se ha movido…). No es burocracia: la página Evaluación te dirá después si tus vetos te hacen ganar o perder dinero.

### Señales en papel (se guardan solas)

Al pulsar «Calcular ficha» con el **Dry-run apagado**, la app guarda sus señales de valor en la página **Señales en papel**. No tienes que aceptar nada y **no es dinero**: no cambia tu bankroll, tus topes ni la página Evaluación. Sirve para saber si el detector acierta, apuestes o no.

- **Cada señal cuenta 1 unidad**, con la cuota exacta y la hora en que se calculó.
- **Manda la primera cuota.** Si recalculas el mismo partido, no se duplica ni se cambia.
- **Solo antes del partido.** Si ya ha empezado o ya tiene resultado, no se guarda.
- **También se guardan las que la app frena por riesgo** (bloqueos o topes agotados), con el motivo. La cuota tenía valor aunque no tocara apostarla.
- **Si te equivocas al teclear una cuota**, anúlala en esa página con un motivo y recalcula la ficha. No se borra: queda contada como anulada.
- **El Radar no guarda señales**, porque no conoce la cuota de tu casa.

Qué mirar: compara **EV previsto** con **yield real**, y fíjate en el **CLV**. Con menos de 500 señales liquidadas por mercado, no saques conclusiones.

## 6. Después del partido

- **Liquidación automática:** `make daily` (o el botón «Liquidar pendientes» en **Evaluación**) cierra las apuestas y las señales en papel cuando football-data publica el resultado. No es inmediato: puede tardar unos días. El botón solo usa los resultados ya descargados; `make daily` además descarga los nuevos.
- **Liquidación a mano** en **Historial** (id de la decisión + resultado) en estos casos:
  - tarjetas en Inglaterra o Escocia con una roja y la línea cerca del total;
  - una apuesta que no se liquida sola (casi siempre porque la fecha estaba mal).
- **Cuota de cierre de Winamax** (opcional, en Historial): apúntala justo antes del inicio si quieres medir tu CLV contra Winamax. Para tarjetas es la única forma de medirlo.

## 7. Cómo saber si funciona

En la página **Evaluación**:

- **El CLV es el indicador que importa.** Compara la cuota que cogiste con la de cierre sin margen. Si es **positivo de forma sostenida**, tienes ventaja real, aunque las ganancias tarden en notarse.
- **Ganancias y yield:** con pocas apuestas son pura suerte. La app avisa de que **no es concluyente hasta unas 500 apuestas por mercado** (meses).
- Si el CLV medio de tus últimas 100 apuestas es ≤ 0, la app **se bloquea sola** (stop por CLV): es la señal de que algo no funciona.

### Página «Validación»

Responde a «¿esto gana dinero?» con dos pestañas que no se mezclan:

- **Histórico (simulado):** qué habría pasado desde 2021 con cuotas reales de cada casa. No incluye Winamax, porque no existen sus cuotas antiguas. Para actualizarla: `make validate` (un minuto, no descarga nada), después de un `make backtest`.
- **Señales reales:** lo que tu app ha detectado de verdad, con la cuota de ese momento.

Mira primero el **nivel de evidencia**, no la rentabilidad. Un +20 % con 50 apuestas no significa nada. 🟢 Rentable exige al menos 500 apuestas y todo el margen por encima de cero; hoy no lo cumple ninguna combinación. 🔵 Prometedor quiere decir que coge mejor cuota que la de cierre, pero aún no está demostrado que gane.

Si un partido se aplaza o se cancela, márcalo en **Señales en papel** (la app detecta sola los aplazados cuando ya se han jugado).

## 8. Protecciones automáticas (página Riesgo)

| Regla | Qué hace |
|---|---|
| Máximo por apuesta | 2 % del bankroll |
| Máximo apostado al día | 10 % del bankroll |
| Máximo por partido / equipo / liga / mercado | 3 % / 4 % / 6 % / 8 % (evita apostar varias veces a lo mismo) |
| Stop diario / semanal | Bloquea si pierdes un 5 % en el día o un 10 % en la semana |
| Caída máxima | Bloquea si caes un 20 % desde el máximo |
| Enfriamiento | 24 h de pausa tras 8 pérdidas seguidas |
| **Kill switch** | Botón para bloquearlo todo tú mismo. Úsalo si tienes un mal día o dudas del sistema. |

Los **máximos** recortan el stake (a 0 € si ya no queda margen). Los **stops, la caída máxima, el enfriamiento y el kill switch** bloquean: el stake pasa a 0 € y la ficha muestra el motivo. **No te los saltes** apostando por tu cuenta.

## 9. Funciones opcionales

### Escáner de Winamax y avisos

Lee las cuotas de Winamax, las compara con Pinnacle en ese momento y guarda las señales **en papel**. Nunca apuesta. Cubre 1X2 y goles de LaLiga y Premier; tarjetas y córners siguen a mano.

1. Crea tú una cuenta gratuita en `oddspapi.io` y copia tu clave.
2. Abre el fichero `.env` y añade `ODDSPAPI_KEY=` seguido de la clave. No la pongas en ningún otro sitio.
3. Comprueba que todo cuadra:
   ```bash
   make scan-setup
   ```
4. Comprueba que en `config.yaml`, apartado `scanner`, pone `enabled: true`.
5. Déjalo funcionando en una ventana abierta (se para con Ctrl+C):
   ```bash
   make scan-loop
   ```

Con el plan gratuito salen unas 4 pasadas al día, así que verás algunas señales tarde. Antes de apostar, comprueba siempre que Winamax sigue pagando la cuota mínima que dice el aviso.

**Avisos en Telegram** (opcional): crea tu bot con BotFather, pon `TELEGRAM_BOT_TOKEN=` y `TELEGRAM_CHAT_ID=` en `.env` y activa `alerts.telegram.enabled`.

### Página «Oportunidades»

Es la que tienes que mirar cada día si usas el escáner. Enseña lo que encontró en Winamax o te dice que no hay nada, que es lo normal.

1. Deja funcionando `make scan-loop`, o pulsa **Escanear ahora** en la página **Escáner**.
2. Abre **Oportunidades**. Para cada apuesta verás la cuota de Winamax, la cuota justa, la diferencia de probabilidad, el EV y la fiabilidad.
3. En **Analizar un partido** tienes todas sus cuotas, la forma de los equipos, los enfrentamientos, el descanso y el árbitro.
4. Antes de apostar, comprueba en Winamax que la cuota sigue siendo la misma o mayor, y mira tú las bajas: la app no tiene datos de lesiones ni de alineaciones.

Los mercados nuevos (hándicap, ambos marcan, goles por equipo...) se guardan **solo en papel**: el cálculo está comprobado, pero no que se gane dinero. Los que ponen «solo orientativo» no son recomendaciones. Una vez al mes, `make validate-markets` vuelve a comprobar los cálculos.

### En directo

Una vez, `make inplay-backtest`. Después, en la página **En directo**, escribe las cuotas de antes del partido, el minuto y el marcador. Es información: no da señales, y solo está comprobado al descanso.

### Tenis

Descarga con tu navegador los ficheros anuales de `tennis-data.co.uk` (al menos 5 años seguidos), guárdalos en `data/manual/tennis` y ejecuta `make tennis`. Te dirá si el modelo mejora al mercado; si no lo mejora, no se usa.

### Contraseña

En la página **Acceso** puedes crear un usuario. Protege la pantalla de la app, no los ficheros del ordenador.

## Errores típicos que hay que evitar

1. Poner como referencia la **cuota máxima** en vez de la media.
2. Tomar las cuotas de Winamax y de referencia en **momentos distintos**.
3. Poner una **fecha** de partido equivocada.
4. Aceptar con una cuota que **ya no existe** en Winamax, o cambiar un dato y no volver a pulsar «Calcular ficha».
5. No registrar los **rechazos**: sin ellos no sabrás si tu criterio suma o resta.
6. Juzgar el sistema por los resultados de **una o dos semanas**.
7. Apostar más de lo que dice el stake "porque está clarísimo".

> La decisión final es siempre tuya. Apuesta solo dinero que te puedas permitir perder.
