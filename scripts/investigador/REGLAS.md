# Investigador de Atalaya: reglas

Busca estrategias solo, cada noche, al estilo StrategyQuant: bloques de indicadores que se combinan, walk-forward y pruebas de robustez.

1. Como mucho 3 plantillas nuevas por noche, en `plantillas/NNN_nombre.json`. El porqué se escribe antes de probar.
2. Una plantilla probada no se cambia ni se borra. Una variante es una plantilla nueva y cuenta como otro intento.
3. Los umbrales de `probar.py` no se relajan para que algo pase.
4. Las pruebas son 2016 a 2025 con walk-forward. 2026 ya se ha visto y solo informa. La única prueba limpia es el simulado, que cuenta desde el alta.
5. Todo queda en `data/investigador/diario.json`, también lo que falla.
6. Solo se publican ficheros con `publicar.sh`: `scripts/investigador`, `data/investigador` e `investigador.html`. No se toca el escáner, el robot ni el generador, ni se ejecutan órdenes.
7. Bloques nuevos en `indicadores.py`, siempre causales (`probar.py --causal`). Los que ya usa una plantilla no se modifican.
8. La búsqueda continua (`continuo.py`, flujo `investigador-continuo.yml`) va aparte, hasta 20 horas al día, y es la única que escribe `continuo.json` y `nasdaq.json`. La tarea nocturna no los toca ni modifica `continuo.py`. Las claves de los bloques que ya existen no se cambian ni se borran: la búsqueda las usa.
9. Desde el 1/1/2027, por decisión de Marcos, no se exige ganar en la mayoría de activos: cada activo tiene su carácter. Una regla puede pasar a simulado solo en los activos donde supera las pruebas por sí misma, con el listón del azar más alto porque son más intentos.
