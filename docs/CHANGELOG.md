# Historial de cambios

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
