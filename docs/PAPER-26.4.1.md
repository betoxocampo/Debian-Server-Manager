# Migración de Paper 26.3 a 26.4.1

Registro del 25 de diciembre de 2026. Se conserva OpenJDK 25 y el transporte NetherNet con autenticación Floodgate.

| Componente | Versión anterior | Compilación oficial verificada | SHA-256 del JAR nuevo |
|---|---|---|---|
| Paper | 26.3 #273 | [26.4.1 #90 beta](https://fill.papermc.io/v3/projects/paper/versions/26.4.1/builds/90) | `4fe63c65668d856c61fb827bdeaaad4388b3ef42a5ee7be0b49bf7aebe0dc52d` |
| Geyser Spigot | 2.12.2 #1338 | [2.13.0 #1354](https://download.geysermc.org/v2/projects/geyser/versions/2.13.0/builds/1354) | `be88bd8c130b20482ce9f420219cc73123efb6c5daf46ce581a0dce669b51973` |
| Floodgate Spigot | 2.2.5 #141 | [2.2.5 #143](https://download.geysermc.org/v2/projects/floodgate/versions/2.2.5/builds/143) | `139e2cf7fbe5cc58f2533c1fc560395cbf1b7cd304667c6b19537e1486c628f1` |
| ViaVersion | 5.13.0 | [5.13.2](https://github.com/ViaVersion/ViaVersion/releases/tag/5.13.2) | `89272f936bc2248a0329a35962f1d8ef56ce0fb4f1bab203ecb6145502f4dc00` |

## Recuperación y ensayo

Se compararon los SHA-256 de los archivos antes y después de capturar el servidor y sus unidades. Se excluyeron logs y grabaciones temporales del perfilador. La descarga del archivo cifrado externo coincidió con el original. Se extrajo el archivo en un directorio privado y se verificó cada archivo contra el manifiesto. El ensayo usó un espacio de red separado, sin acceso al árbol de producción. Se arrancó la versión anterior, se migró la copia, se guardó y se volvió a cargar. Se compararon los registros de jugadores, los permisos de acceso y la clave de Floodgate. Se revisaron los sectores y los datos comprimidos de las regiones de las tres dimensiones.

[Paper 26.4](https://papermc.io/news/26-4/) integra las opciones de Bukkit y Spigot en la configuración global y por mundo. Los originales quedan en `config/legacy-backup/`. La entrada obsoleta de alias remitía a `commands.yml`. Geyser avisó de sugerencias de comandos limitadas por Brigadier. ViaVersion permite clientes más recientes. Los clientes Java antiguos necesitan actualizarse para entrar sin ViaBackwards.

Para revertir, detener Minecraft y separar el árbol migrado. Recuperar el árbol completo anterior con sus propietarios, modos, plugins, configuraciones, políticas de acceso y mundos de la misma generación. Verificar las sumas y arrancar la versión original. Nunca abrir un mundo migrado con Paper 26.3. El archivo anterior a la migración queda fuera de la rotación automática. Sus datos de ubicación y verificación se conservan en privado.

## Resultado en producción

Se detuvo únicamente Minecraft sin jugadores y se conservó el árbol detenido antes del cambio. La instalación nueva arrancó y aceptó consultas Java de estado con protocolo 779. La señalización NetherNet respondió HTTP 200 con protocolo 2259 y autenticación en línea. Los plugins se activaron y se conservaron las políticas de acceso y los archivos de jugadores. Las consultas de estado no acreditan una sesión autenticada de juego. Se mantuvieron las unidades y los temporizadores existentes.
