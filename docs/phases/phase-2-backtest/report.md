# Informe de backtest — 20261218T021812Z_045b12ff

- Partidos en el dataset: 57.804
- Hash del dataset: `9fe4f0111e8a4eca4836fd56c0b0f2de5a3edd536c57f5afaea1a34463df2ec5`
- Modelo 0.1.0 · config `045b12ffdd8d5274` · semilla 20261218 · commit `b6d4fc97829da547824d0f8939cb9db6e9b0435d`
- Validación temporal walk-forward: reajuste cada 7 días; primeras 3 temporadas de cada liga solo para entrenar. Nunca aleatoria.
- Diferencias de log-loss: modelo − referencia (negativo = modelo mejor), IC 95 % bootstrap por partido.

## Veredicto en holdout (temporadas que no intervinieron en ningún ajuste)

Validación (solo para elegir hiperparámetros): 2019-2020, 2020-2021. Holdout: 2021-2022, 2022-2023, 2023-2024, 2024-2025, 2025-2026, 2026-2027.

| Mercado | Referencia | Partidos | LL modelo | LL referencia | Brier modelo | Brier referencia | Modelo − referencia (LL) [IC] | Veredicto |
|---|---|---|---|---|---|---|---|---|
| 1X2 | Pinnacle pre-cierre | 24608 | 1.0068 | 0.9865 | 0.6020 | 0.5885 | +0.0203 [+0.0183, +0.0223] | modelo PEOR que Pinnacle pre-cierre (IC por encima de 0) |
| 1X2 | Pinnacle cierre | 24646 | 1.0068 | 0.9831 | 0.6020 | 0.5863 | +0.0237 [+0.0216, +0.0259] | modelo PEOR que Pinnacle cierre (IC por encima de 0) |
| Goles O/U 2.5 | Pinnacle pre-cierre | 24534 | 0.6821 | 0.6748 | 0.2445 | 0.2410 | +0.0073 [+0.0060, +0.0086] | modelo PEOR que Pinnacle pre-cierre (IC por encima de 0) |
| Goles O/U 2.5 | Pinnacle cierre | 24581 | 0.6821 | 0.6722 | 0.2445 | 0.2398 | +0.0098 [+0.0083, +0.0114] | modelo PEOR que Pinnacle cierre (IC por encima de 0) |
| Tarjetas totales | ingenuo (frecuencia de liga) | 30124 | 0.6247 | 0.6288 | 0.2173 | 0.2192 | -0.0041 [-0.0062, -0.0021] | modelo MEJOR que ingenuo (frecuencia de liga) (IC por debajo de 0) |
| Córners totales | ingenuo (frecuencia de liga) | 30123 | 0.6692 | 0.6708 | 0.2382 | 0.2390 | -0.0016 [-0.0033, +0.0002] | sin diferencia significativa entre modelo y ingenuo (frecuencia de liga) |

## Ajuste de hiperparámetros del modelo de goles (solo validación)

Regla fijada de antemano: mínimo de (log-loss 1X2 + log-loss O/U 2.5) en las temporadas de validación. Valores en uso: prior_sd = 0.25, semivida = 365 días.

| prior_sd | semivida_dias | ll_1x2 | ll_ou25 | objetivo |
|---|---|---|---|---|
| 0.2500 | 365.0000 | 1.0195 | 0.6805 | 1.7001 |
| 0.2500 | 540.0000 | 1.0194 | 0.6808 | 1.7001 |
| 0.3500 | 365.0000 | 1.0184 | 0.6822 | 1.7006 |
| 0.2000 | 540.0000 | 1.0209 | 0.6799 | 1.7008 |
| 0.2500 | 270.0000 | 1.0205 | 0.6806 | 1.7011 |
| 0.3500 | 540.0000 | 1.0189 | 0.6823 | 1.7011 |
| 0.3500 | 270.0000 | 1.0188 | 0.6825 | 1.7013 |
| 0.2000 | 365.0000 | 1.0219 | 0.6796 | 1.7015 |
| 0.2000 | 270.0000 | 1.0236 | 0.6797 | 1.7033 |

## Resumen por mercado (todas las temporadas de test)

| Mercado | Partidos | LL modelo | LL Pinnacle pre | LL Pinnacle cierre | Modelo − Pinnacle pre | Veredicto | w final [IC] |
|---|---|---|---|---|---|---|---|
| 1X2 | 35428 | 1.0107 | 0.9915 | 0.9881 | +0.0192 [+0.0174, +0.0209] | modelo PEOR que Pinnacle pre-cierre (IC por encima de 0) | 0.00 [0.00, 0.00] |
| Goles O/U 2.5 | 35342 | 0.6816 | 0.6741 | 0.6715 | +0.0076 [+0.0065, +0.0087] | modelo PEOR que Pinnacle pre-cierre (IC por encima de 0) | 0.00 [0.00, 0.00] |
| Tarjetas totales | 41034 | 0.6189 | sin cuotas | sin cuotas | — | vs ingenuo: -0.0043 [-0.0061, -0.0025] — modelo MEJOR que ingenuo (IC por debajo de 0) | no calibrable |
| Córners totales | 41033 | 0.6683 | sin cuotas | sin cuotas | — | vs ingenuo: -0.0014 [-0.0029, -0.0000] — modelo MEJOR que ingenuo (IC por debajo de 0) | no calibrable |

## Mezcla con la línea sharp (w por mercado)

### 1X2

- **w final = 0.00** (IC 95 %: 0.00–0.00), 35428 eventos con Pinnacle pre-cierre.
- Validación anidada (w elegido solo con temporadas anteriores): log-loss mezcla 0.9896 · solo Pinnacle 0.9895 · solo modelo 1.0097. Mezcla − Pinnacle: +0.0001 [+0.0000, +0.0002].
- w elegido en cada temporada (con datos previos): 2020-2021: 0.11, 2021-2022: 0.00, 2022-2023: 0.00, 2023-2024: 0.00, 2024-2025: 0.00, 2025-2026: 0.00
- Log-loss según w: w=0.0: 0.9915, w=0.1: 0.9921, w=0.2: 0.9931, w=0.3: 0.9943, w=0.4: 0.9959, w=0.5: 0.9977, w=0.6: 0.9997, w=0.7: 1.0021, w=0.8: 1.0047, w=0.9: 1.0075, w=1.0: 1.0107

- Mezcla (w final) contra **cierre** de Pinnacle: +0.0036 [+0.0027, +0.0044] → mezcla PEOR que Pinnacle cierre (IC por encima de 0).

### Goles O/U 2.5

- **w final = 0.00** (IC 95 %: 0.00–0.00), 35342 eventos con Pinnacle pre-cierre.
- Validación anidada (w elegido solo con temporadas anteriores): log-loss mezcla 0.6743 · solo Pinnacle 0.6743 · solo modelo 0.6818. Mezcla − Pinnacle: +0.0000 [+0.0000, +0.0000].
- w elegido en cada temporada (con datos previos): 2020-2021: 0.00, 2021-2022: 0.00, 2022-2023: 0.00, 2023-2024: 0.00, 2024-2025: 0.00, 2025-2026: 0.00
- Log-loss según w: w=0.0: 0.6741, w=0.1: 0.6743, w=0.2: 0.6747, w=0.3: 0.6752, w=0.4: 0.6758, w=0.5: 0.6764, w=0.6: 0.6773, w=0.7: 0.6782, w=0.8: 0.6792, w=0.9: 0.6804, w=1.0: 0.6816

- Mezcla (w final) contra **cierre** de Pinnacle: +0.0026 [+0.0019, +0.0032] → mezcla PEOR que Pinnacle cierre (IC por encima de 0).

## Rendimiento por temporada (muestra común con Pinnacle pre-cierre)

**1X2**

| temporada | partidos | ll_modelo | ll_sharp_pre | ll_sharp_cierre |
|---|---|---|---|---|
| 2019-2020 | 5158 | 1.0165 | 1.0034 | 0.9995 |
| 2020-2021 | 5662 | 1.0223 | 1.0023 | 0.9985 |
| 2021-2022 | 5667 | 1.0119 | 0.9931 | 0.9902 |
| 2022-2023 | 5594 | 1.0031 | 0.9859 | 0.9818 |
| 2023-2024 | 5598 | 1.0020 | 0.9782 | 0.9742 |
| 2024-2025 | 5482 | 1.0060 | 0.9853 | 0.9820 |
| 2025-2026 | 2267 | 1.0165 | 0.9949 | 0.9936 |

**Goles O/U 2.5**

| temporada | partidos | ll_modelo | ll_sharp_pre | ll_sharp_cierre |
|---|---|---|---|---|
| 2019-2020 | 5152 | 0.6809 | 0.6727 | 0.6702 |
| 2020-2021 | 5656 | 0.6804 | 0.6721 | 0.6694 |
| 2021-2022 | 5662 | 0.6837 | 0.6772 | 0.6738 |
| 2022-2023 | 5575 | 0.6794 | 0.6721 | 0.6708 |
| 2023-2024 | 5576 | 0.6794 | 0.6716 | 0.6680 |
| 2024-2025 | 5462 | 0.6823 | 0.6752 | 0.6729 |
| 2025-2026 | 2259 | 0.6908 | 0.6824 | 0.6808 |

## Tarjetas y córners (sin benchmark de mercado)

football-data no publica cuotas de estos mercados: no hay línea sharp con la que comparar ni con la que calibrar w. El único benchmark posible es un modelo ingenuo (frecuencia de la liga en los 365 días previos).

**Tarjetas totales** — modelo − ingenuo: -0.0043 [-0.0061, -0.0025] → modelo MEJOR que ingenuo (IC por debajo de 0)

| línea | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ingenuo | sesgo_ingenuo |
|---|---|---|---|---|---|---|---|
| 3.5000 | 41034 | 0.6254 | 0.6190 | 0.0064 | 0.6325 | 0.6371 | 0.0024 |
| 4.5000 | 41034 | 0.4490 | 0.4462 | 0.0027 | 0.6528 | 0.6572 | 0.0032 |
| 5.5000 | 41034 | 0.2946 | 0.2930 | 0.0016 | 0.5714 | 0.5753 | 0.0025 |

**Córners totales** — modelo − ingenuo: -0.0014 [-0.0029, -0.0000] → modelo MEJOR que ingenuo (IC por debajo de 0)

| línea | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ingenuo | sesgo_ingenuo |
|---|---|---|---|---|---|---|---|
| 8.5000 | 41033 | 0.6007 | 0.6199 | -0.0192 | 0.6574 | 0.6590 | 0.0012 |
| 9.5000 | 41033 | 0.4912 | 0.5008 | -0.0096 | 0.6872 | 0.6882 | 0.0007 |
| 10.5000 | 41033 | 0.3872 | 0.3861 | 0.0012 | 0.6603 | 0.6620 | 0.0002 |

## Método de de-vig (Pinnacle; log-loss contra el resultado)

**1X2** (configurado: `shin`)

| cuota | método | n | log_loss |
|---|---|---|---|
| closing | multiplicative | 35545 | 0.9884 |
| closing | power | 35545 | 0.9880 |
| closing | shin | 35545 | 0.9881 |
| pre_closing | multiplicative | 35428 | 0.9918 |
| pre_closing | power | 35428 | 0.9914 |
| pre_closing | shin | 35428 | 0.9915 |

**Goles O/U 2.5** (configurado: `multiplicative`)

| cuota | método | n | log_loss |
|---|---|---|---|
| closing | multiplicative | 35472 | 0.6715 |
| closing | power | 35472 | 0.6715 |
| closing | shin | 35472 | 0.6715 |
| pre_closing | multiplicative | 35342 | 0.6741 |
| pre_closing | power | 35342 | 0.6740 |
| pre_closing | shin | 35342 | 0.6740 |

## ¿Qué línea sharp usar cuando no hay Pinnacle? (muestra común)

**1X2**

| comparación | partidos | ll_candidata | ll_pinnacle | diferencia [IC] |
|---|---|---|---|---|
| cierre | 7764 | 0.9855 | 0.9854 | +0.0002 [-0.0006, +0.0009] |
| pre_cierre | 7690 | 0.9980 | 0.9882 | +0.0097 [+0.0063, +0.0130] |
| avg_pre_vs_pinnacle_pre | 35428 | 0.9918 | 0.9915 | +0.0003 [+0.0001, +0.0005] |

**Goles O/U 2.5**

| comparación | partidos | ll_candidata | ll_pinnacle | diferencia [IC] |
|---|---|---|---|---|
| cierre | 7736 | 0.6752 | 0.6753 | -0.0000 [-0.0005, +0.0005] |
| pre_cierre | 7324 | 0.6776 | 0.6769 | +0.0007 [-0.0003, +0.0017] |
| avg_pre_vs_pinnacle_pre | 35342 | 0.6742 | 0.6741 | +0.0002 [+0.0000, +0.0003] |

## Ablaciones (efecto de cada variable fuera de muestra)

Diferencia de log-loss variante − modelo en uso (negativo = la variante mejora). Regla: la decisión se toma con **validación**; el holdout solo confirma.

| variante | mercado | validación [IC] | holdout [IC] |
|---|---|---|---|
| con_descanso | 1X2 | +0.0006 [+0.0001, +0.0011] | +0.0005 [+0.0002, +0.0007] |
| con_descanso | Goles O/U 2.5 | +0.0000 [-0.0001, +0.0001] | +0.0000 [-0.0001, +0.0001] |
| tarjetas_sin_offset_faltas | Tarjetas totales | -0.0006 [-0.0012, +0.0001] | -0.0008 [-0.0013, -0.0004] |
| córners_con_ritmo | Córners totales | +0.0015 [+0.0004, +0.0026] | +0.0012 [+0.0006, +0.0017] |
| con_xg_0.5 | 1X2 | +0.0000 [+0.0000, +0.0000] | +0.0000 [-0.0001, +0.0001] |
| con_xg_0.5 | Goles O/U 2.5 | +0.0000 [+0.0000, +0.0000] | -0.0000 [-0.0001, +0.0001] |

## Calibración por segmentos

Sesgo = probabilidad media − frecuencia observada (uno contra el resto en 1X2).

**1X2 — por liga**

| league | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| B1 | 5595 | 0.3333 | 0.3333 | 0.0000 | 0.5838 | 0.5751 | 0.0000 |
| D1 | 5958 | 0.3333 | 0.3333 | 0.0000 | 0.5823 | 0.5708 | 0.0000 |
| D2 | 5757 | 0.3333 | 0.3333 | 0.0000 | 0.6142 | 0.6080 | 0.0000 |
| E0 | 7470 | 0.3333 | 0.3333 | 0.0000 | 0.5733 | 0.5634 | 0.0000 |
| E1 | 10710 | 0.3333 | 0.3333 | 0.0000 | 0.6121 | 0.6054 | 0.0000 |
| F1 | 6546 | 0.3333 | 0.3333 | 0.0000 | 0.5869 | 0.5766 | 0.0000 |
| F2 | 6582 | 0.3333 | 0.3333 | 0.0000 | 0.6185 | 0.6082 | 0.0000 |
| G1 | 4347 | 0.3333 | 0.3333 | 0.0000 | 0.5628 | 0.5501 | 0.0000 |
| I1 | 7431 | 0.3333 | 0.3333 | 0.0000 | 0.5770 | 0.5649 | 0.0000 |
| I2 | 7047 | 0.3333 | 0.3333 | 0.0000 | 0.6227 | 0.6127 | 0.0000 |
| N1 | 5712 | 0.3333 | 0.3333 | 0.0000 | 0.5563 | 0.5448 | 0.0000 |
| P1 | 5958 | 0.3333 | 0.3333 | 0.0000 | 0.5548 | 0.5414 | 0.0000 |
| SC0 | 4092 | 0.3333 | 0.3333 | 0.0000 | 0.5576 | 0.5463 | 0.0000 |
| SP1 | 7398 | 0.3333 | 0.3333 | 0.0000 | 0.5794 | 0.5681 | 0.0000 |
| SP2 | 8883 | 0.3333 | 0.3333 | 0.0000 | 0.6178 | 0.6090 | 0.0000 |
| T1 | 6798 | 0.3333 | 0.3333 | 0.0000 | 0.5876 | 0.5726 | 0.0000 |

**1X2 — por selección**

| selection | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| away | 35428 | 0.3065 | 0.3056 | 0.0009 | 0.5666 | 0.5536 | 0.0010 |
| draw | 35428 | 0.2601 | 0.2639 | -0.0038 | 0.5714 | 0.5679 | -0.0059 |
| home | 35428 | 0.4333 | 0.4305 | 0.0028 | 0.6312 | 0.6164 | 0.0048 |

**1X2 — por rango_cuota_pinnacle**

| rango_cuota | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| (1.0, 1.5] | 5334 | 0.6528 | 0.7598 | -0.1071 | 0.5752 | 0.5393 | -0.0174 |
| (1.5, 2.0] | 11330 | 0.5008 | 0.5601 | -0.0593 | 0.6976 | 0.6810 | -0.0048 |
| (2.0, 3.0] | 25904 | 0.3868 | 0.3890 | -0.0022 | 0.6731 | 0.6641 | 0.0035 |
| (3.0, 5.0] | 49834 | 0.2755 | 0.2645 | 0.0110 | 0.5798 | 0.5740 | -0.0002 |
| (5.0, 1000.0] | 13882 | 0.1817 | 0.1276 | 0.0540 | 0.3874 | 0.3724 | 0.0047 |

**Goles O/U 2.5 — por liga**

| league | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| B1 | 1865 | 0.5530 | 0.5539 | -0.0009 | 0.6826 | 0.6776 | 0.0070 |
| D1 | 1930 | 0.5958 | 0.6062 | -0.0104 | 0.6592 | 0.6522 | -0.0168 |
| D2 | 1920 | 0.5619 | 0.5859 | -0.0241 | 0.6839 | 0.6751 | -0.0226 |
| E0 | 2478 | 0.5342 | 0.5488 | -0.0147 | 0.6789 | 0.6735 | -0.0004 |
| E1 | 3569 | 0.4631 | 0.4660 | -0.0029 | 0.6900 | 0.6835 | 0.0064 |
| F1 | 2173 | 0.5076 | 0.5274 | -0.0198 | 0.6872 | 0.6775 | -0.0121 |
| F2 | 2194 | 0.4140 | 0.4353 | -0.0212 | 0.6872 | 0.6772 | -0.0059 |
| G1 | 1449 | 0.4320 | 0.4576 | -0.0256 | 0.6822 | 0.6764 | -0.0037 |
| I1 | 2476 | 0.5229 | 0.5226 | 0.0002 | 0.6850 | 0.6789 | -0.0023 |
| I2 | 2349 | 0.4448 | 0.4436 | 0.0012 | 0.6935 | 0.6859 | 0.0034 |
| N1 | 1899 | 0.5893 | 0.5866 | 0.0027 | 0.6691 | 0.6618 | 0.0043 |
| P1 | 1986 | 0.4709 | 0.4854 | -0.0145 | 0.6831 | 0.6747 | -0.0004 |
| SC0 | 1364 | 0.4879 | 0.5264 | -0.0385 | 0.6821 | 0.6767 | -0.0202 |
| SP1 | 2461 | 0.4642 | 0.4600 | 0.0042 | 0.6765 | 0.6699 | 0.0091 |
| SP2 | 2961 | 0.3880 | 0.4016 | -0.0136 | 0.6723 | 0.6627 | -0.0012 |
| T1 | 2268 | 0.5296 | 0.5348 | -0.0053 | 0.6875 | 0.6770 | 0.0047 |

**Goles O/U 2.5 — por línea**

| line | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| 2.5000 | 35342 | 0.4930 | 0.5031 | -0.0101 | 0.6816 | 0.6741 | -0.0021 |

**Goles O/U 2.5 — por rango_cuota_pinnacle**

| rango_cuota | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| (1.0, 1.5] | 2541 | 0.6515 | 0.7029 | -0.0514 | 0.6193 | 0.6062 | -0.0207 |
| (1.5, 2.0] | 16621 | 0.5393 | 0.5562 | -0.0168 | 0.6898 | 0.6826 | -0.0052 |
| (2.0, 3.0] | 15950 | 0.4221 | 0.4184 | 0.0038 | 0.6835 | 0.6765 | 0.0046 |
| (3.0, 5.0] | 230 | 0.3151 | 0.3391 | -0.0241 | 0.6466 | 0.6406 | -0.0340 |

**Tarjetas totales — por liga**

| league | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| B1 | 6618 | 0.4221 | 0.4045 | 0.0176 | 0.6374 | 0.6409 | 0.0070 |
| D1 | 6774 | 0.3783 | 0.3890 | -0.0107 | 0.6296 | 0.6301 | 0.0003 |
| D2 | 6831 | 0.4746 | 0.4815 | -0.0069 | 0.6454 | 0.6443 | 0.0033 |
| E0 | 8427 | 0.3267 | 0.3458 | -0.0191 | 0.5835 | 0.5974 | -0.0113 |
| E1 | 12345 | 0.3236 | 0.3327 | -0.0091 | 0.5854 | 0.5908 | -0.0051 |
| F1 | 7389 | 0.3854 | 0.3822 | 0.0032 | 0.6132 | 0.6224 | 0.0056 |
| F2 | 7626 | 0.4004 | 0.3860 | 0.0144 | 0.6211 | 0.6260 | 0.0015 |
| G1 | 5292 | 0.6200 | 0.6062 | 0.0138 | 0.6300 | 0.6332 | 0.0039 |
| I1 | 8427 | 0.5004 | 0.4730 | 0.0274 | 0.6265 | 0.6361 | 0.0166 |
| I2 | 8487 | 0.5944 | 0.5964 | -0.0021 | 0.6237 | 0.6288 | 0.0110 |
| N1 | 6630 | 0.2416 | 0.2498 | -0.0081 | 0.5402 | 0.5365 | -0.0009 |
| P1 | 6801 | 0.6167 | 0.6127 | 0.0040 | 0.6399 | 0.6348 | -0.0001 |
| SC0 | 4956 | 0.3534 | 0.3477 | 0.0057 | 0.5944 | 0.6012 | -0.0042 |
| SP1 | 8466 | 0.5692 | 0.5432 | 0.0260 | 0.6425 | 0.6543 | 0.0074 |
| SP2 | 10293 | 0.5834 | 0.5945 | -0.0111 | 0.6347 | 0.6380 | 0.0012 |
| T1 | 7740 | 0.5187 | 0.4942 | 0.0245 | 0.6620 | 0.6589 | 0.0085 |

**Córners totales — por liga**

| league | n | p_modelo | frecuencia | sesgo_modelo | ll_modelo | ll_ref | sesgo_ref |
|---|---|---|---|---|---|---|---|
| B1 | 6615 | 0.5213 | 0.5353 | -0.0140 | 0.6761 | 0.6741 | 0.0015 |
| D1 | 6774 | 0.4860 | 0.5047 | -0.0187 | 0.6733 | 0.6782 | -0.0019 |
| D2 | 6831 | 0.5461 | 0.5512 | -0.0051 | 0.6698 | 0.6680 | -0.0039 |
| E0 | 8427 | 0.5572 | 0.5709 | -0.0137 | 0.6633 | 0.6653 | 0.0041 |
| E1 | 12345 | 0.5415 | 0.5494 | -0.0079 | 0.6706 | 0.6699 | 0.0005 |
| F1 | 7389 | 0.4686 | 0.4708 | -0.0022 | 0.6727 | 0.6725 | -0.0003 |
| F2 | 7626 | 0.4220 | 0.4205 | 0.0014 | 0.6645 | 0.6642 | -0.0012 |
| G1 | 5292 | 0.3711 | 0.3879 | -0.0168 | 0.6532 | 0.6517 | -0.0054 |
| I1 | 8427 | 0.4982 | 0.4876 | 0.0106 | 0.6655 | 0.6729 | 0.0109 |
| I2 | 8487 | 0.4895 | 0.5021 | -0.0125 | 0.6792 | 0.6749 | 0.0037 |
| N1 | 6630 | 0.5379 | 0.5557 | -0.0178 | 0.6714 | 0.6701 | 0.0022 |
| P1 | 6801 | 0.5164 | 0.5154 | 0.0010 | 0.6673 | 0.6737 | 0.0072 |
| SC0 | 4956 | 0.5614 | 0.5924 | -0.0311 | 0.6530 | 0.6616 | -0.0081 |
| SP1 | 8466 | 0.4532 | 0.4661 | -0.0129 | 0.6639 | 0.6729 | -0.0027 |
| SP2 | 10293 | 0.4318 | 0.4411 | -0.0092 | 0.6673 | 0.6649 | -0.0036 |
| T1 | 7740 | 0.4784 | 0.4897 | -0.0113 | 0.6732 | 0.6756 | 0.0034 |

## Curvas de fiabilidad

![1X2](reliability_match_odds_1x2.png)

![Goles O/U 2.5](reliability_total_goals.png)

![Tarjetas totales](reliability_total_cards.png)

![Córners totales](reliability_total_corners.png)
