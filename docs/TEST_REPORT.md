# Pruebas de Debian Server Manager

## DSM 0.13.0

El 26 de diciembre de 2026 se ejecutaron **228 pruebas** con éxito en Debian 13 y Python 3.13. Se usó un directorio temporal con espacio suficiente para los límites de respaldo de las pruebas. Se comprobaron el catálogo generado, las dependencias, el inventario SHA-256 y el índice público.

El [laboratorio de Codex](CODEX.md) utilizó App Server 0.180.0, un proveedor de respuestas local y un hogar desechable para probar escritura, aislamiento, renombrado, ramas por turno, continuación, recuperación, indicaciones y cancelación. En el daemon del propietario se verificaron la búsqueda y lectura paginada de un hilo personal sin reanudarlo, los turnos, los modelos, las ventanas de cuota, las sesiones, los worktrees y una sesión efímera sin inferencia. La validación no acredita sincronización de historiales almacenados solo en otros equipos.

## DSM 0.12.5

El 25 de diciembre de 2026 se ejecutaron **193 pruebas** con éxito en Debian 13 amd64 y Python 3.13. Las 29 dependencias se instalaron en un entorno nuevo con los hashes de `requirements.lock`. `pip check` terminó sin conflictos. La suite se ejecutó sin privilegios, con el código de solo lectura, red privada y sockets limitados a Unix.

| Comprobación | Resultado |
| --- | --- |
| Actualización y reversión | Con los árboles de 0.12.4 y 0.12.5, el gestor activó ambas versiones en orden y restauró la primera. Se contrastaron los inventarios SHA-256 y los bytes de la configuración. Se simularon el host y los servicios. |
| SMART | Una lectura por debajo del mínimo del ciclo usa el atributo de temperatura en grados Celsius si es válido. Se conserva un cero coherente y se rechazan contadores empaquetados. |
| Túnel | El script invocado directamente consulta la unidad. Con el cliente local inaccesible, el estado HTTP y el informe de seguridad siguen disponibles. |
| Distribución | Se comprueban la versión documentada, los enlaces locales, el inventario de ejecución y el flujo de CI fijado. Las pruebas del canal GitHub usan respuestas simuladas. |

La extracción de un respaldo verifica archivos y estructura. Para comprobar el arranque y la compatibilidad del mundo se necesita un ensayo independiente, como el de la [migración a Paper 26.4.1](PAPER-26.4.1.md). La suite no cubre un corte eléctrico real ni una instalación limpia en otro equipo.

## Evidencia histórica de DSM 0.12.2

| Comprobación | Resultado |
| --- | --- |
| Suite de regresión en Debian 13 amd64 | 168 pruebas superadas de instalación simulada, protocolo, permisos, integraciones y material público |
| Firma OpenPGP con el verificador de DSM y sqv | Aceptó metadatos públicos de Debian 13 y rechazó una copia modificada |
| Python 3.13 y MCP 2.3.0 en Debian 13 amd64 | Construcción del servidor y pruebas de protocolo satisfactorias |
| Instalación temporal de las 29 dependencias fijadas por SHA-256 | `pip check` satisfactorio |
| `systemd-analyze verify` sobre raíz temporal con destinos y ejecutables simulados | 5 unidades básicas y 18 con opciones, salida 0 |
| Catálogo instalado simulado | Oculta integraciones opcionales. Perfil completo de 55 herramientas |
| Sonda local de salud | Inicialización MCP contra un proceso de prueba en socket Unix temporal |

Las pruebas se ejecutaron sin privilegios, con restricciones de lectura, escritura y ejecución y con sockets de red externos bloqueados. Se usaron datos sintéticos y sockets Unix. También se revisan los enlaces locales de la documentación y se buscan indicios de credenciales en los archivos públicos. No se usaron mundos reales.

Las pruebas de ciclo de vida usan un árbol de archivos y transacciones reales en un directorio temporal. El host, las cuentas y la activación de servicios se simulan. Comprueban repetición de instalación, preservación de contenido y permisos, adopción, reversión, configuración incompleta, contención, archivos alterados, recuperación de una transacción pendiente, entradas de tar rechazadas, manifiesto y rechazo de firma simulado, selección de integraciones y aprobación local vinculada. La revisión por patrones de material público no garantiza ausencia de cualquier secreto.

## Regresiones incorporadas en la publicación 0.12.2

Tres pruebas adicionales cubren la consulta de salud con monitores opcionales desactivados, la recuperación de un turno finalizado cuando falla la lectura de mensajes y el tamaño de las respuestas de estado y cambios con texto Unicode. Usan datos sintéticos y no requieren una cuenta de Codex.

## Cambios comprobados en 0.12.2

Ocho pruebas nuevas cubren interrupciones antes de publicar la marca de preparación, conservación de directorios desconocidos, recuperación sin lanzador, detección de una unidad de Paper personalizada, requisitos del llavero y lectura de eventos y sonidos con permisos restringidos. Los registros de prueba incluyen enlaces, una tubería y datos caducados.

Además se comprobó la lectura de eventos clasificados y sonidos con dos identidades sin privilegios y un directorio sintético de Paper con modo 0750. Se ensayó el paso de 0.12.1 a 0.12.2 y la reversión con los archivos de ambas versiones y configuración local intacta. Se simularon los servicios, la descarga y la verificación de firma.

## Actualizaciones y recuperación

Se ensayó el recorrido de la interfaz de actualización desde la consulta hasta la reversión, con el host, el transporte y la firma simulados. Se verificaron las unidades generadas desde un archivo temporal de actualización ya extraído. Una prueba independiente utilizó la firma separada de los metadatos públicos Release de Debian trixie y su llavero público. Esta última ejercitó la llamada real a sqv y no constituye una publicación firmada de DSM.

Los casos nuevos cubren daños en el inventario y la versión anterior, un intérprete ausente, un conflicto al recuperar una unidad y una interrupción simulada justo antes de confirmar la transacción. También comprueban la conservación de la autorización de Codex ante contención, el bloqueo de escrituras pendientes, el estado de unidades inactivas y los controles de ocupación de Paper en consola. Las pruebas de fallo de proceso no miden la durabilidad de un sistema de archivos tras una pérdida física de energía.

## Adopción de una instalación existente

En un servidor Debian 13 amd64 se adoptó una instalación 0.11.0 con DSM 0.12.1 tras verificar respaldos y ensayar la reversión con servicios simulados. Se comprobó que el instalador aplaza la activación cuando la telemetría está ocupada. Se comprobaron las unidades activas, los temporizadores, la renovación de los informes, la integridad de las bases de datos y la conservación de los archivos protegidos. Se verificaron las instantáneas de ambas instalaciones sin revertir el servidor.

El catálogo se verificó localmente con la cuenta de servicio. El número de herramientas varía según la configuración. La sonda local comprobó el rechazo del acceso anónimo bajo OAuth. En una verificación de solo lectura del 21 de diciembre de 2026, un cliente autenticado por OAuth consultó el servicio a través del túnel. El servicio respondió como DSM 0.12.2 y permitió leer un hilo real autorizado de Codex. La continuación de encargos se verificó únicamente con datos sintéticos, no con un hilo real.

## Repetir en una máquina de laboratorio

Utiliza una instancia aislada sin datos personales, servicios reales ni acceso a la red de producción. Prepara las dependencias y limita después la red y el sistema de archivos para que las sondas de consulta solo vean el laboratorio.

Reserva al menos 3 GiB libres en el sistema de archivos del directorio temporal. Las pruebas de copias de mundos sintéticos conservan un margen de 2 GiB.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --no-deps --require-hashes -r requirements.lock
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

## Límites

Faltan una instalación limpia en otra máquina, la retirada de unidades reales y la recuperación tras pérdida de alimentación. Se publicó [DSM v0.12.2](https://github.com/betoxocampo/Debian-Server-Manager/releases/tag/v0.12.2), con código fuente, manifiesto y firma separada. La etiqueta de la publicación (`9cdacc4`) y el commit de `main` auditado (`c5c4378`) tienen el mismo árbol de archivos, pero son commits distintos. Esta revisión no verificó la identidad de firma por un canal independiente ni vinculó el proceso instalado a un commit exacto. La consulta OAuth por túnel no valida todas las autenticaciones externas ni permisos administrativos de Codex en producción. Tampoco se verificaron los asistentes de APT ni la instalación de Paper en producción. Los pilotos opcionales de `tests/` no forman parte de la suite. No se ha establecido un mínimo fiable de CPU o memoria. El umbral inicial de 512 MiB libres en `/opt` es una comprobación preventiva. Las generaciones y los datos de servicios requieren espacio adicional.

## Validación de cambios

La [CI](../.github/workflows/ci.yml) ejecuta la suite en Ubuntu con Python 3.13 y los paquetes fijados. La prueba de versión sin marcador crea el directorio simulado con modo 0700 para ejercitar el rechazo por falta de marcador incluso con umask 0002. La comprobación del índice Git se ejecuta por separado antes de publicar. Una ejecución en GitHub no acredita la instalación en Debian.

En GitHub Actions, [DSM checks en `main` para `c5c4378`](https://github.com/betoxocampo/Debian-Server-Manager/actions/runs/50637040409) ejecutó 171 pruebas con éxito. La [CI del PR #3](https://github.com/betoxocampo/Debian-Server-Manager/actions/runs/50637781959) ejecutó 174. Las tres pruebas adicionales se incorporaron a `main` en `454ee21`; este cambio sólo agregó pruebas y no forma parte del árbol de la publicación `v0.12.2`.
