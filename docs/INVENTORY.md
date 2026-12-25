# Arquitectura e inventario

| Componente | Responsabilidad |
| --- | --- |
| `debian_manager/server.py` y `mcp/` | Transporte stdio o HTTP en socket Unix, catálogo, esquemas y peticiones al broker |
| `collectors/` | Debian, sistema, red, energía, almacenamiento, seguridad y publicación periódica de telemetría |
| `integrations/` | Adaptadores independientes para Paper y RCON, Codex, No-IP, Tailscale y túnel |
| `integrations/codex/jobs.py` | Recupera el estado de turnos sin reenviar prompts y limita el tamaño de las respuestas de estado y cambios sin modificar los datos guardados |
| `admin/` | Consola, broker de operaciones permitidas, validación, solicitudes persistentes y suspensión opcional |
| `security/` | Autenticación OAuth, vinculación al propietario y aprobaciones locales |
| `config/` y `core/` | Configuración TOML tipada, validadores y utilidades de procesos |
| `lifecycle/` | Instalación, inventario, detección de la versión antigua, entorno, transacciones y actualizaciones desde GitHub o mediante manifiesto firmado |
| `deploy/` | Lanzadores, unidades y componentes opcionales. Solo los nombres seleccionados por `lifecycle.host.render` se aplican al servidor |
| `config/` en la raíz | Ejemplos públicos sin credenciales |
| `tests/` | Pruebas de regresión, protocolo y transacciones. Los pilotos de laboratorio son optativos |
| `.github/` y `CONTRIBUTING.md` | Control del índice, pruebas en GitHub y revisión de cambios. Quedan fuera de la actualización del servidor |

El ZIP de desarrollo y las actualizaciones cumplen funciones distintas. El actualizador solo admite módulos Python del gestor, la licencia, el bloqueo de dependencias, el ejemplo principal, los dos lanzadores, el punto de entrada y las plantillas de unidades gestionadas. Los trabajadores externos, reglas de ingreso y adaptadores de transporte quedan fuera de la actualización.

## Propiedad de los archivos

| Ruta | Contenido y ciclo de vida |
| --- | --- |
| `/opt/debian-server-manager/releases/VERSION` | Fuentes y entorno aislado por versión, propiedad de root. El enlace `current` señala la versión activa y `rescue` mantiene código de recuperación |
| `/etc/debian-server-manager` | `config.toml` de root y grupo `dsm-config` con modo 0640. Trust, OAuth, interruptor local de Codex y RCON se mantienen separados |
| `/var/lib/debian-server-manager` | Informes y catálogos. `installation/` guarda la versión activa, el límite de versión, hashes y la transacción pendiente |
| `/var/lib/dsm-admin` y `/var/lib/dsm-codex` | Bases anteriores de solicitudes y trabajos. Permanecen en su sitio |
| `/run/debian-server-manager` | Sockets, bloqueos y autorizaciones locales temporales |
| `/var/backups/debian-server-manager/updates` | Instantáneas privadas de archivos gestionados, con sumas por archivo y una suma separada del inventario. Detectan daños accidentales. La cuenta root controla tanto los archivos como las sumas |
| `/etc/systemd/system` y `/usr/local/sbin` | Unidades seleccionadas de DSM, `dsm` y `dsm-admin` |
| journal de systemd | Diagnóstico y auditoría. DSM no necesita su propio directorio de logs |

Las tareas del host publican hasta 60 muestras de CPU y memoria. Si Minecraft está habilitado, el colector del host clasifica hasta 50 eventos del registro de Paper y publica hora, nivel y categoría en la muestra temporal de Minecraft. El texto original del registro queda fuera de la muestra. Las tareas de diagnóstico y las del propietario son opcionales. El broker valida el token y la operación, comparte el bloqueo administrativo y delega los encargos al trabajador de la cuenta local. Los trabajos del propietario y las operaciones administrativas conservan bases distintas.

La instalación no controla la cuenta de No-IP, las claves de Tailscale, el daemon de Codex, los binarios y datos de Paper, el cliente del túnel, la autenticación en la nube ni los trabajadores externos de copias. Tampoco gestiona las políticas de red, SSH, suspensión o recuperación particulares de cada máquina. Un administrador puede integrar servicios ya existentes sin transferir a DSM la propiedad de sus datos.
