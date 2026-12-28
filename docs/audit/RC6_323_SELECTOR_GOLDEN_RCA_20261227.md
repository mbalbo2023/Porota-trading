# RC6 #323 — RCA del golden del selector nativo (2026-12-27)

Ámbito fuente y QA sintético. No se cambia ningún productor, contrato de
admisión, configuración de host ni código de mercado. Sin contacto con host,
sin acreditación de runtime.

## ERROR y reproducción

El test `test_real_native_selector_golden_without_retired_runtime` produjo
`7a13f32…` en lugar de `65d7b0fe…` en el primer corte. Se reprodujo exactamente
en el SHA base `e165197d8fa7f3a0d93a962341ee821dce4edc91`. El retiro posterior
no causó el fallo. El RCA anterior queda preservado con su resultado RED.

En un checkout aislado `a5476b85124450c5e185a18746e7774a81a570a4` se ejecutó
la misma fixture y se reprodujeron los **cinco hashes GOLDEN originales**.
El archivo del test en ese checkout y el candidato previo al fix comparten
el blob Git `6d0180cf25b49a7e4cc4a03d7ec3fa4f9285cedc`.

## RCA causal y comparación independiente

Se compararon objetos proyectados completos y payloads de preopen congelados
de los cinco cortes. Entre `52d92dbfc1c3e4b315a1972458b28f47b3e55887`
(política V1) y `49a5c60b540e977aa98f3a13fbe1231a27223401` (V2), el único
campo distinto de los cinco objetos es `runtime_configuration`. Cálculo
independiente con JSON estricto:

- Runtime V1: `1c07ae643f27813944cb8cfeccbb18f9b7b3a318602465134d7e1ddf305a2e56`.
- Runtime V2: `821a438909f37cf4f1c9d8268fdc0befb2d67b7a22766cc013c5594c2417da27`.
- Checkpoint V1: `0a1b05a882736baa914a133400fa5d5fe6bb828b04df7d17bba834a834602884`.
- Checkpoint V2: `8a7ba91145880c4deb757aaff18d6a08fae16ba94dd30bb8d32f0f8227ccec74`.

El GOLDEN original precedía también al cambio de routing/ranking de
`16ce634d930a37a0c6273b7b95d8e16d757455f6` y
`98fbfeb1c33b78210845ecbc0c9a394752a69985`: política de familias V4,
fuente de identidad IOL REST, etiquetas de observación (sin admisión) y
versión de hipótesis `WS-PERF-03-TRADEABILITY-v2`→`v3`. El diff exacto de
cada payload congelado es: versión, modo, evaluación, versión de hipótesis,
hash de configuración y digest correspondiente. Ninguna fila, fecha,
reloj, puntaje, umbral ni regla matemática cambió. Hash preopen anterior
`37ed949be580347ce7cf217567969b00ece1f6a4a9f8b389ee06f2d2285b4c36`, nuevo
`e819bd47add64285dd5c0c1b7caa18a41b0e8d7145ca12f892ca0d2303d1f548`;
config fingerprint anterior
`0db2e5e8bd276e7579f7f359f1ce9c75295ad05d5ced943c162b45de5748de60`, nuevo
`420076f28611d1bbc4f2d4a97c80abbbed02b9fabe3b742e5c76608a19fdec15`.
La source policy V2 proviene de `62d507279e2e753c75828a96c942d1d3ffb31540`,
que impide reutilizar checkpoints de autoridad retirada.

Una transformación independiente **hacia adelante** de cada objeto original
aplicó únicamente estos cambios de versión/etiqueta y recalculó hashes
anidados por JSON canónico. Obtuvo igualdad estructural exacta de los cinco
objetos completos y de los payloads congelados actuales. Así se derivaron los
hashes nuevos, sin copiar ciegamente resultados actuales:

| Corte UTC | GOLDEN original | Derivación independiente actual |
|---|---|---|
| 13:20:00 | `65d7b0fe6af8e5497cfea8fab84870ce1c03fe97906b983672e3d0b530326a3c` | `7a13f32fa0e12b7fd93046db7060fac38d4e7123f3ee4863afdc18d44d678edf` |
| 13:30:01 | `2caf165f32f8a8c7a393886129164efaec661b978ffb6de9f1a9be09063e6e16` | `25cbe26e15d0b17e7bc2a2de6a8eb2e63a84b70b97ff5a5066838848d7b07829` |
| 13:30:31 | `9ae2d8e5bd4fce36db1938d4c000eb927d0af67a5443c410b72d0987ca597f98` | `56a2a24fa9bb61af05ddfede22ea38b5395d37f7f29d1514ee062fc4dc2c26ce` |
| 13:31:01 | `925300ad2e41a374faba88e77f80cd784e11b385705fe0ed61b117dcffb49dec` | `d3c7ab0b3219d6b0bb3636aad46d92f96af2b26b1ef9aa4521551a87d6c3eb92` |
| 13:31:31 | `6ff7fc2d64316b8b87526a43496f40a7caaf919306301d08f18eb3f9a636cade` | `3d76ba55a4bc31c2b3ae6395daa86251a9632cb6f670bfc24c5e8e531700cde2` |

SHA-256 de los recibos locales completos de comparación: origen
`30bf8e4de8b16c9545bbbbb3f1a4dd48dfaf55240f2e4c832a74bb1a3a53eed7`,
actual `39c92f2d8773f450b7879896e40233544f82d92a93186e93babb5e66db0275e0`,
recibo de transformación hacia adelante
`09d77804a0a07ac191d5c70e27689806e531f6ba01160cdaa8ea9a260ce9152d`.

## FIX → GUARD → TEST

No se altera el productor. El test conserva los cinco GOLDEN originales y
además exige los cinco digests derivados. Por corte verifica la configuración
V2 de manera independiente y el hash de cada payload de preopen con su
contenido. Invierte **únicamente** las transiciones revisadas en una copia de
prueba y comprueba que recupera el GOLDEN antiguo. No publica un reporte con
el contrato antiguo. Conserva las verificaciones de normalización, fuente,
puntero activo, cero órdenes y no autoridad.

La nueva regresión prueba fallo ante configuración y proveedor alterados, y
que una variación de conteo o de hipótesis matemática con preopen re-firmado
sigue rompiendo la paridad histórica. Las dos únicas spans revisadas del guard
son el helper QA y el test existente; las otras huellas no se alteran.

Resultado local: **14 pruebas PASS** de selector nativo y aislamiento, cero
fallos/errores/skips; cinco cortes con paridad doble. Verificación del guard:
scope legítimo PASS; mutación del helper y reutilización de su referencia
fuera del scope rechazadas. No es validación de mercado ni de runtime.
