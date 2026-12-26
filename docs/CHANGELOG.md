# Historial de cambios

## 0.13.0

- Búsqueda entre proyectos autorizados por título, coincidencia por palabras y verificación de los directorios y enlaces de worktrees. Consulta de turnos, sesiones cargadas, modelos y cuota.
- Renombrado con confirmación, selección de worktree, títulos al crear encargos y ramas delimitadas por turno. Continuaciones ligadas al directorio y a la cuenta. Recuperación de inicios sin acuse de recibo por identificador del mensaje.
- Paginación de encargos y cursores vinculados a consultas. La telemetría de proyectos descarta rutas externas y evita filtros Git. Se exige identidad verificable para consultar el historial y los encargos.
- Consulta [operación, pruebas y límites de Codex](CODEX.md). No cambia la configuración de servicios, el esquema local ni los permisos del host.

## 0.12.5

- Si la temperatura SMART es inferior al mínimo del ciclo de encendido, DSM consulta el atributo ATA 194 identificado en grados Celsius. Si falta una lectura utilizable, devuelve `null`. Las alertas de lectura y reasignación siguen visibles.
- La consulta del túnel sigue informando de su disponibilidad cuando el proceso no tiene acceso al ejecutable local para consultar su versión.
- El script opcional de recuperación del túnel vuelve a ejecutar la comprobación al iniciarse directamente. Su instalación sigue siendo independiente de DSM.
- Se comprueba que la versión del paquete coincida con los metadatos, las dos portadas, el catálogo y el historial.
- Incluye 0.12.3 y 0.12.4. Consulta la [guía del canal de GitHub](OPERATIONS.md#distribución-y-actualización) y el [informe de pruebas](TEST_REPORT.md).

## 0.12.4 (sin publicación independiente)

- Actualización diaria opcional desde el repositorio oficial por GitHub, con revisión y CI vinculadas al código descargado, inventario SHA-256 y reversión transaccional. Las instalaciones anteriores conservan el canal clásico hasta activar la opción.
- Incluye los cambios de 0.12.3.

## 0.12.3 (sin publicación independiente)

- El MCP exige evidencia de extracción aislada. El trabajador comprueba el espacio antes de descargar y de nuevo antes de extraer. Estas comprobaciones no acreditan un arranque de Paper.
- El lector incluye generaciones retenidas, manifiestos y temporales interrumpidos en la cuota acumulada sin borrarlos. El verificador semanal usa el domingo a las 06:45 UTC.
- Para conservar el destino existente, configura `remote_folder` en el TOML privado de ambos trabajadores. Si se omite, se usa `DSM Backups`. Comprueba la coincidencia de rutas y de la guía aprobada antes de activar el servicio.

## 0.12.2

- El gestor escribe la marca de preparación antes de asignar el nombre de la versión al directorio. Si el proceso se interrumpe en ese paso, se puede reintentar sin sobrescribir directorios desconocidos.
- Si la instalación se interrumpe antes de crear el lanzador, el mensaje de recuperación indica cómo ejecutar la copia de rescate.
- `dsm doctor` distingue entre repositorio configurado y llavero disponible. Tanto el diagnóstico como el estado y la vista previa reconocen el nombre configurado de la unidad de Minecraft.
- El catálogo de sonidos y los eventos clasificados de Paper funcionan con el directorio privado del asistente y la telemetría del host. La cuenta MCP conserva sus permisos actuales.

## 0.12.1

### Instalación y actualización

- DSM organiza el código por versiones y conserva la configuración en `/etc/debian-server-manager/config.toml`. Cada integración se activa por separado.
- El comando `dsm` permite comprobar la instalación, preparar y aplicar cambios, crear instantáneas y recuperar una versión anterior.
- Las actualizaciones verifican un manifiesto firmado, comprueban las dependencias y preparan la nueva versión en un directorio independiente. Un bloqueo evita actualizaciones simultáneas.
- La reversión comprueba la instantánea, el entorno anterior y los archivos que va a restaurar. Si una ruta está ocupada por un archivo ajeno, se detiene para evitar sobrescribirlo.

### Administración y permisos

- El catálogo MCP refleja las integraciones habilitadas. La administración remota está desactivada en instalaciones nuevas.
- Los encargos de Codex empiezan en modo de lectura incluso cuando el propietario dispone de todos los permisos OAuth. El acceso administrativo requiere además una aprobación local de un solo uso.
- Una activación pendiente bloquea la administración remota hasta terminar la recuperación.
- Las operaciones locales de copia y restauración de mundos comprueban la ocupación antes de detener Paper. Si hay jugadores o se desconoce la ocupación, la operación se detiene.

### Compatibilidad

La [migración desde 0.11.0](MIGRATION.md) conserva las bases de datos y la configuración de los servicios externos. Revisa los permisos de Codex y las rutas antes de adoptar una instalación. La versión experimental 0.12.0 utilizaba un inventario distinto y queda fuera de esta ruta de migración.

Consulta los [requisitos y límites comprobados](TEST_REPORT.md) y la [guía de operación](OPERATIONS.md).
