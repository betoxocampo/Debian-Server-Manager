# Adopción de DSM 0.11.0 y recuperación

Esta guía cubre la adopción de DSM 0.11.0 en instalaciones clásicas situadas en `/opt/debian-server-manager`. La adopción se verificó con DSM 0.12.1. Antes de intervenir en un servidor en uso, ensaya el procedimiento y verifica que puedes restaurar una copia íntegra.

Si ya tienes una instalación gestionada desde 0.12.1, sigue la [guía de actualización](OPERATIONS.md#distribución-y-actualización). Para pasar a 0.12.5 desde una versión anterior a 0.12.4, utiliza el procedimiento de transición al canal de GitHub.

La versión experimental 0.12.0 utilizaba otro inventario y otras instantáneas. Si lo probaste, utiliza una réplica de laboratorio limpia antes de continuar.

## Qué puede cambiar

- DSM pasa a usar `config.toml` y versiones independientes. El instalador conserva el árbol anterior, los archivos de entorno, OAuth, el interruptor de Codex y las bases SQLite. Sustituye solo las unidades seleccionadas del gestor y sus lanzadores. Crea el grupo de lectura de configuración y otros directorios o identidades ausentes. No borra cuentas al revertir.
- Las operaciones administrativas quedan bloqueadas mientras se prepara y activa el entorno. Durante la activación se pueden interrumpir brevemente las solicitudes MCP y los procesos activos del broker y del trabajador de Codex. No se programa la parada de Paper, SSH, Tailscale, No-IP, el túnel ni el daemon personal de Codex. No hay garantía de continuidad de una petición en curso.
- Aunque el propietario tenga todos los scopes, los encargos nuevos empiezan en lectura. Para conservar la escritura, lectura de chats, acceso al lector de copias, suspensión o administración del host hay que seleccionarlos expresamente. El modo de host exige además aprobación en consola en cada turno administrativo. Revisa [los permisos](OPERATIONS.md#permisos-y-acceso-remoto).
- Los programas externos y las políticas particulares siguen en su ubicación anterior. No retires el árbol antiguo. Unidades, adaptadores o tareas programadas externas pueden seguir dependiendo de él. La primera reversión también restaura la política de permisos anterior.

## Antes de autorizar

1. Ensaya en una máquina desechable con cuentas y datos sintéticos. Prueba restauración de archivos, adopción, versión posterior firmada, caída durante activación, reinicio y reversión. Contrasta el inventario de archivos de DSM en cada transición.
2. En el host autorizado, mantén una segunda sesión SSH independiente y acceso de rescate. Revisa espacio, reloj, usuarios y grupos, unidades activas y habilitadas, drop-ins, sockets, temporizadores y rutas. Anota qué archivos son de DSM. Revisa diferencias entre el código instalado y las fuentes. Detente ante destinos ambiguos, servicios con otro nombre o cambios locales que no se hayan trasladado.
3. Prepara una copia completa cifrada fuera del árbol de desarrollo y una segunda copia independiente. Incluye versiones, configuración, permisos, ACL, atributos extendidos, unidades y drop-ins, lanzadores, informes, bases, claves y datos de las integraciones. Usa una instantánea coherente o herramientas de copia en caliente de cada servicio, incluida la API de respaldo SQLite. Para mundos activos coordina la ventana de copia con el administrador de Paper. No uses una copia de archivos abiertos como única evidencia.
4. Verifica el manifiesto con `sha256sum -c SHA256SUMS` en el directorio de respaldo y restaura en un destino vacío aislado. Comprueba propietarios, ACL, bases y contenido. La copia del repositorio y `dsm backup` por separado no cumplen este requisito.
5. No continúes si hay trabajos, solicitudes pendientes, restauraciones, copias, actualizaciones de paquetes o suspensiones programadas. Suspende las nuevas solicitudes por acuerdo con los operadores. No fuerces el desbloqueo.

## Preparar la propuesta

Desde la raíz de la copia verificada, en la máquina autorizada de ensayo, genera un archivo candidato privado. Usa una ruta inexistente. Los valores detectados son privados.

```sh
sudo ./install.sh --adopt --dry-run
sudo ./install.sh --adopt --dry-run | sudo /usr/bin/python3 -I -c '
import json, os, sys
os.umask(0o077)
candidate = json.load(sys.stdin)["candidate"]
with open("/root/dsm-adoption.toml", "x") as f:
    f.write(candidate)
'
sudoedit /root/dsm-adoption.toml
sudo ./install.sh --adopt --config /root/dsm-adoption.toml --dry-run
```

El lector obtiene literales del código 0.11.0 sin ejecutarlo y consulta marcadores y unidades convencionales. El resultado es una propuesta. Ante una visibilidad ausente, ajustes duplicados o un interruptor administrativo ambiguo, la importación se detiene. Identifica primero la política efectiva del servicio anterior. La detección de la telemetría del propietario no autoriza encargos. El asistente exige conservar propietario, visibilidad y estado de la administración remota. Comprueba por separado perfil y directorio de proyectos, historial, permisos, nombres DNS, puertos, directorios, integración de copias, dispositivo SMART y reglas de red. El lector de copias para Codex solo se concede al nombre de proyecto seleccionado en `codex.backup_reader_project`.

## Cambiar de versión

Solo después de aprobar el impacto, la copia y la propuesta, y con la consola de rescate disponible, ejecuta los siguientes comandos.

```sh
sudo ./install.sh --adopt --config /root/dsm-adoption.toml
sudo dsm doctor
sudo dsm version
sudo dsm status
systemctl is-active debian-mcp.socket ssh.service tailscaled.service openai-tunnel.service
```

Ajusta las últimas unidades al inventario. Comprueba una consulta MCP autenticada, rechazo anónimo, catálogo, lectura predeterminada y ausencia de permisos adicionales. Compara PID o ID de invocación de servicios externos, sesiones, permisos, configuración y huellas de archivos que deben permanecer inmutables. Verifica que las muestras vuelven a aparecer, que los historiales siguen presentes y que los trabajadores de copias conservan sus generaciones y guía. No fuerces escrituras en un mundo real para comprobar el despliegue.

## Recuperación

El gestor verifica el inventario y las sumas de la instantánea. Si la versión de destino es gestionada, comprueba también su árbol de fuentes y las importaciones básicas del intérprete anterior. Una ruta ocupada por un archivo ajeno impide la reversión automática. No elimines una versión, su entorno ni sus instantáneas sin revisar las referencias activas y de recuperación.

| Situación | Acción |
| --- | --- |
| Descarga interrumpida antes de activar | Corrige la conectividad, revisa el espacio y repite `sudo dsm update`. El árbol en preparación sigue separado. |
| Existe `pending.json` | Revisa `journalctl -u dsm-recover.service` y ejecuta `sudo dsm recover`. El servicio de arranque solo está disponible después de habilitarlo. |
| Activación terminada con un problema posterior | Detén nuevas solicitudes, asegúrate de que no haya trabajos en curso y ejecuta `sudo dsm rollback`. Revisa la versión recuperada y las unidades. |
| Falta el lanzador o falla el enlace activo | Si existe el intérprete de rescate verificado, usa `sudo /usr/bin/python3 -I -B /opt/debian-server-manager/rescue/dsm.py recover`. Si la transacción ya terminó, usa `rollback` en lugar de `recover`. |
| Copia dañada, esquema inesperado o recuperación incompleta | No elimines el registro pendiente. Desde la consola de rescate, restaura solo los archivos afectados desde la copia íntegra ensayada, conserva metadatos, ejecuta `sudo systemctl daemon-reload` y recupera las unidades de DSM según el inventario. |

Si vuelves a 0.11.0 puede desaparecer `dsm`. Comprueba `systemctl status debian-mcp.socket debian-mcp.service`, el MCP anterior y cada integración desde la segunda sesión. Si vuelves a una versión gestionada o a una configuración anterior, revisa `sudo dsm doctor`. Ninguno de estos comandos recupera cambios hechos dentro de servicios externos por operaciones administrativas independientes.
