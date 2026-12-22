# Comprobar evidencia de recuperación de Minecraft

Este laboratorio de Linux revisa si los documentos de **una misma generación** concuerdan. No descarga copias, no mide la salud del disco, no inicia Paper y no cambia servicios. No requiere credenciales, red ni paquetes de Python adicionales. No forma parte del instalador de DSM.

## Prueba rápida

Desde esta carpeta, ejecuta `python3 -IB pruebas.py` en una copia desechable con permiso de escritura. La prueba crea y elimina directorios temporales en esta misma carpeta. Los nueve escenarios usan fragmentos ficticios; cada uno comprueba la salida de texto y la de JSON. No necesita ningún mundo ni respaldo real.

## Usar el verificador

Usa un directorio local de confianza para los documentos de entrada. El argumento de generación debe coincidir en todos los archivos (de 1 a 64 letras ASCII, dígitos, guiones o guiones bajos). Este formato de laboratorio no es una exportación nativa de DSM ni una interfaz de autorización.

| Archivo | Datos esperados, además de `generacion` |
| --- | --- |
| `alcance.json` | `requeridos`: lista no vacía de identificadores de los objetos que se esperan. |
| `manifiesto.json` | `objetos`: una fila por objeto con `id`, `bytes` (entero positivo) y `sha256` (64 dígitos hexadecimales en minúsculas). |
| `destino.json` | `sano`, `independiente` y `espacio_suficiente`: tres valores booleanos declarados por quien verificó el destino. |
| `lectura.json` | Sólo en modo `verificar`: `origen` igual a `lectura_externa_completa` y la lista de `objetos` observados para contrastar con el manifiesto. En el ensayo con `--sintetico`, añade `muestras` con texto ASCII ficticio por identificador. |

Cada JSON debe ser un archivo regular de hasta 65 536 bytes. El verificador no solicita material privado y no debes subir esos documentos al repositorio. Los datos sintéticos completos están en `pruebas.py`.

```sh
python3 -IB aceptar.py preflight DIRECTORIO GENERACION
python3 -IB aceptar.py verificar DIRECTORIO GENERACION --json
```

**Interpretación:** salida 0 = los documentos son coherentes en el modo elegido; salida 1 = falta evidencia o es inconsistente. En modo normal se comparan declaraciones de tamaño y digest; no se vuelven a leer los bytes de la copia. `--sintetico` sólo comprueba las muestras ficticias provistas al modo `verificar`. Un resultado favorable siempre conserva `recuperacion_demostrada: false`. No autoriza restaurar, desplegar ni reiniciar. Para acreditar una recuperación haría falta otra prueba de restauración en un medio independiente y sano, sin exponer ni alterar producción.
