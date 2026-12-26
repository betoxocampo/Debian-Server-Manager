# Catálogo MCP generado

Repositorio 0.13.0 · 61 herramientas. La versión instalada y los permisos concedidos se desconocen.

Actualiza con `.venv/bin/python -m mcp_docs`. Consulta también la [guía](TOOLS.md).

## Cómo leer el catálogo

El SDK proporciona el nombre, la primera línea del propósito, los tipos, los campos obligatorios, las anotaciones y los scopes OAuth declarados. La modalidad se deduce de read_only_hint y destructive_hint. Una lectura también puede exigir un scope administrativo. Los ejemplos son plantillas con marcadores sin validez operativa. La validación por acción puede exigir campos opcionales.

Los perfiles reflejan registros del repositorio. limited y private carecen de metadatos OAuth. oauth es de lectura y admin añade administración OAuth del propietario. En ejecución influyen las integraciones habilitadas y las opciones de historial y escritura de Codex.

Los requisitos adicionales resumen los controles de administración y del broker. El scope del servicio se obtiene de esta tabla.

| Servicio | Scope adicional |
| --- | --- |
| codex | `admin:codex` |
| debian | `admin:debian` |
| minecraft | `admin:minecraft` |
| noip | `admin:noip` |
| tailscale | `admin:tailscale` |

## Planes críticos

Omite `confirmation_id` para solicitar el plan. Explica el impacto y espera aprobación explícita del propietario en otro turno. Repite los mismos argumentos con `confirmation_id` igual al `request_id` devuelto por los planes administrativos. Para `codex_chat_rename`, `codex_task_start` y `codex_task_continue`, usa el `confirmation_id` devuelto por la nueva vista previa (igual a su `task_id`); en una continuación no reutilices el ID del trabajo anterior. Si aparece `awaiting_console`, hace falta aprobación local. Ante una desconexión consulta el estado antes de reintentar.

## `admin_cancel_request`

Cancela solo un plan pendiente. No detiene trabajos iniciados. Requiere el permiso del servicio.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server
- Parámetros · `request_id` (obligatorio, `string`), `service` (obligatorio, `string`)
- En ejecución · scope del servicio según service
- Ejemplo sintético · `{"request_id": "<sintético>", "service": "<sintético>"}`

## `admin_recent_requests`

Recupera IDs y fases de las últimas 24 h por servicio, con resultados inciertos primero.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server
- Parámetros · `limit` (opcional, `integer`), `service` (obligatorio, `string`)
- En ejecución · scope del servicio según service
- Ejemplo sintético · `{"service": "<sintético>"}`

## `admin_request_status`

Consulta una solicitud por ID. Requiere también el alcance administrativo del servicio de la solicitud.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server
- Parámetros · `request_id` (obligatorio, `string`)
- En ejecución · scope del servicio según solicitud
- Ejemplo sintético · `{"request_id": "<sintético>"}`

## `codex_admin`

Inicia Codex Remote Control.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `action` (obligatorio, `string`)
- Ejemplo sintético · `{"action": "<sintético>"}`

## `codex_admin_critical`

Detiene o reinicia Codex Remote Control. Puede interrumpir sesiones activas.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `action` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`)
- Plan y confirmación: usa como `confirmation_id` el `request_id` del plan
- Ejemplo sintético · `{"action": "<sintético>"}`

## `codex_capabilities`

Consulta modelos y esfuerzos disponibles, cuota, proyectos locales y chats recientes por título.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `limit` (opcional, `integer`), `project` (opcional, `string | null`), `search` (opcional, `string | null`)
- Ejemplo sintético · `{}`

## `codex_chat_list`

Lista chats personales y de DSM en un proyecto. Filtra títulos o consulta archivados.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `archived` (opcional, `boolean`), `cursor` (opcional, `string | null`), `limit` (opcional, `integer`), `project` (opcional, `string | null`), `search` (opcional, `string | null`)
- Ejemplo sintético · `{}`

## `codex_chat_read`

Lee los mensajes del usuario y las respuestas de Codex desde lo más reciente.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `archived` (opcional, `boolean`), `chat_id` (obligatorio, `string`), `cursor` (opcional, `string | null`), `order` (opcional, `string`), `project` (obligatorio, `string`), `turn_id` (opcional, `string | null`)
- Ejemplo sintético · `{"chat_id": "<sintético>", "project": "<sintético>"}`

## `codex_chat_rename`

Cambia el título de un hilo inactivo tras confirmación expresa del propietario en otro turno.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `chat_id` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`), `project` (obligatorio, `string`), `title` (obligatorio, `string`)
- Plan y confirmación: usa como `confirmation_id` el `confirmation_id` de la nueva vista previa (`task_id`)
- Ejemplo sintético · `{"chat_id": "<sintético>", "project": "<sintético>", "title": "<sintético>"}`

## `codex_chat_turns`

Consulta estados, tiempos e identificadores de turnos sin reanudar el chat.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `archived` (opcional, `boolean`), `chat_id` (obligatorio, `string`), `cursor` (opcional, `string | null`), `limit` (opcional, `integer`), `order` (opcional, `string`), `project` (obligatorio, `string`)
- Ejemplo sintético · `{"chat_id": "<sintético>", "project": "<sintético>"}`

## `codex_models`

Lista modelos visibles, esfuerzos, valores predeterminados y excepciones de autorización.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `limit` (opcional, `integer`), `offset` (opcional, `integer`)
- Ejemplo sintético · `{}`

## `codex_project_create`

Crea una carpeta privada en la raíz de proyectos por petición expresa y devuelve su ruta.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `project` (obligatorio, `string`)
- Ejemplo sintético · `{"project": "<sintético>"}`

## `codex_projects`

Lista proyectos visibles y sus estados Git, commits y número de cambios pendientes.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `codex_quota`

Consulta ventanas de cuota, reinicios y uso agregado de la cuenta activa sin consumir créditos.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `codex_sessions`

Consulta chats cargados, actividad y esperas visibles en el daemon de Debian.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `limit` (opcional, `integer`), `project` (opcional, `string | null`), `search` (opcional, `string | null`)
- Ejemplo sintético · `{}`

## `codex_status`

Consulta versión y estado de la CLI, App Server Daemon y Remote Control.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `codex_task_cancel`

Cancela un plan de DSM o interrumpe solo su turno activo. No revierte archivos editados.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `task_id` (obligatorio, `string`)
- Ejemplo sintético · `{"task_id": "<sintético>"}`

## `codex_task_changes`

Consulta el diff acotado y las pruebas informadas por Codex. Puede faltar evidencia.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `task_id` (obligatorio, `string`)
- Ejemplo sintético · `{"task_id": "<sintético>"}`

## `codex_task_continue`

Continúa un trabajo terminado de DSM o añade indicaciones al turno activo sin cambiar su modelo.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `confirmation_id` (opcional, `string | null`), `effort` (opcional, `string`), `explicit_astra_override` (opcional, `boolean`), `host_admin` (opcional, `boolean | null`), `model` (opcional, `string | null`), `prompt` (obligatorio, `string`), `task_id` (obligatorio, `string`)
- En ejecución · host_admin exige todos los scopes administrativos y habilitación local
- Plan y confirmación: usa como `confirmation_id` el `confirmation_id` de la nueva vista previa (`task_id`)
- Aprobación en consola · host_admin
- Ejemplo sintético · `{"prompt": "<sintético>", "task_id": "<sintético>"}`

## `codex_task_list`

Recupera encargos recientes de DSM por proyecto, con sus IDs y fases, sin exponer prompts.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `cursor` (opcional, `string | null`), `limit` (opcional, `integer`), `project` (opcional, `string | null`), `search` (opcional, `string | null`), `state` (opcional, `string | null`)
- Ejemplo sintético · `{}`

## `codex_task_start`

Prepara un encargo local. Sin chat abre hilo nuevo, con chat toma su contexto en una rama.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `chat_id` (opcional, `string | null`), `confirmation_id` (opcional, `string | null`), `create_project` (opcional, `boolean`), `effort` (opcional, `string`), `explicit_astra_override` (opcional, `boolean`), `mode` (opcional, `string | null`), `model` (opcional, `string | null`), `project` (obligatorio, `string`), `prompt` (obligatorio, `string`), `through_turn` (opcional, `string | null`), `title` (opcional, `string | null`), `worktree_id` (opcional, `string | null`)
- En ejecución · host_admin exige todos los scopes administrativos y habilitación local
- Plan y confirmación: usa como `confirmation_id` el `confirmation_id` de la nueva vista previa (`task_id`)
- Aprobación en consola · host_admin
- Ejemplo sintético · `{"project": "<sintético>", "prompt": "<sintético>"}`

## `codex_task_status`

Consulta progreso, modelo, uso, duración y respuesta final. No repitas trabajos inciertos.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `task_id` (obligatorio, `string`)
- Ejemplo sintético · `{"task_id": "<sintético>"}`

## `codex_worktrees`

Enumera worktrees de Codex verificados y sus identificadores para codex_task_start.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:codex
- Parámetros · `limit` (opcional, `integer`), `offset` (opcional, `integer`), `project` (obligatorio, `string`)
- Ejemplo sintético · `{"project": "<sintético>"}`

## `debian_admin`

Actualiza índices sin instalar paquetes o recupera monitorización de Debian.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:debian
- Parámetros · `action` (obligatorio, `string`), `monitor` (opcional, `string | null`)
- Ejemplo sintético · `{"action": "<sintético>"}`

## `debian_admin_critical`

Actualiza paquetes, reinicia, apaga o suspende Debian con despertar automático.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:debian
- Parámetros · `action` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`), `duration_minutes` (opcional, `integer | null`), `packages` (opcional, `array<string> | null`)
- Plan y confirmación: usa como `confirmation_id` el `request_id` del plan
- Aprobación en consola · apt_upgrade, poweroff
- Ejemplo sintético · `{"action": "<sintético>"}`

## `debian_health`

Consulta arranque y kernel, avisos de reinicio, unidades, temporizadores, fallos, inodos y presión de recursos.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `debian_incidents`

Muestra avisos y errores clasificados del kernel y servicios permitidos del arranque actual o anterior.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `boot` (opcional, `string`), `limit` (opcional, `integer`)
- Ejemplo sintético · `{}`

## `debian_maintenance`

Revisa dpkg, simula APT y consulta trabajos y reinicio pendiente sin cambiar el host.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `debian_service`

Consulta estado systemd, código de salida y reinicios del servicio seleccionado.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `service` (obligatorio, `string`)
- Ejemplo sintético · `{"service": "<sintético>"}`

## `debian_service_events`

Consulta eventos clasificados de journald para un servicio permitido.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `limit` (opcional, `integer`), `service` (obligatorio, `string`)
- Ejemplo sintético · `{"service": "<sintético>"}`

## `debian_timers`

Lista tareas programadas con temporizadores de systemd.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `debian_updates`

Simula las actualizaciones APT con los índices locales y muestra sus fechas.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `minecraft_access`

Comprueba por nombre exacto la lista de invitados y los vetos guardados de Paper.

- Modalidad inferida · lectura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:minecraft
- Parámetros · `player` (obligatorio, `string`)
- Ejemplo sintético · `{"player": "<sintético>"}`

## `minecraft_admin`

Inicia Paper, guarda el mundo en vivo, gestiona jugadores y anuncios.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:minecraft
- Parámetros · `action` (obligatorio, `string`), `message` (opcional, `string | null`), `name` (opcional, `string | null`), `player` (opcional, `string | null`), `reason` (opcional, `string | null`), `retry_key` (opcional, `string | null`)
- Ejemplo sintético · `{"action": "<sintético>"}`

## `minecraft_admin_critical`

Detiene o reinicia Paper, crea un respaldo o restaura un mundo. Restore exige nombre exacto y aprobación en consola.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:minecraft
- Parámetros · `action` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`), `name` (opcional, `string | null`)
- Plan y confirmación: usa como `confirmation_id` el `request_id` del plan
- Aprobación en consola · restore
- Ejemplo sintético · `{"action": "<sintético>"}`

## `minecraft_backups`

Lista respaldos del mundo y su verificación registrada.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `minecraft_effect`

Envía un efecto a un único jugador conectado por nombre exacto, incluido el prefijo de Floodgate.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:minecraft
- Parámetros · `action` (obligatorio, `string`), `category` (opcional, `string | null`), `forward` (opcional, `number | null`), `left` (opcional, `number | null`), `message` (opcional, `string | null`), `particle` (opcional, `string | null`), `pitch` (opcional, `number | null`), `player` (obligatorio, `string`), `retry_key` (opcional, `string | null`), `sound` (opcional, `string | null`), `up` (opcional, `number | null`), `volume` (opcional, `number | null`)
- Ejemplo sintético · `{"action": "<sintético>", "player": "<sintético>"}`

## `minecraft_events`

Consulta eventos clasificados del registro reciente de Paper.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `lines` (opcional, `integer`)
- Ejemplo sintético · `{}`

## `minecraft_list_sounds`

Busca IDs de Paper por fragmento y prefijo. Usa next_offset para continuar.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `limit` (opcional, `integer`), `offset` (opcional, `integer`), `prefix` (opcional, `string`), `query` (opcional, `string`)
- Ejemplo sintético · `{}`

## `minecraft_readiness`

Resume Paper, ocupación, eventos, disco y recuperación local y externa. Es diagnóstico, no autorización.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `minecraft_server`

Consulta estado de Paper, disponibilidad Java, jugadores, métricas y versión cuando estén disponibles.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `minecraft_title`

Muestra o borra títulos de Minecraft para todos o jugadores concretos. Admite subtítulo, color y estilo.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:minecraft
- Parámetros · `action` (opcional, `string`), `bold` (opcional, `boolean`), `color` (opcional, `string`), `duration` (opcional, `number`), `fade_in` (opcional, `number`), `fade_out` (opcional, `number`), `italic` (opcional, `boolean`), `location` (opcional, `string`), `players` (opcional, `array<string> | null`), `retry_key` (opcional, `string | null`), `strikethrough` (opcional, `boolean`), `subtitle` (opcional, `string | null`), `subtitle_color` (opcional, `string`), `text` (opcional, `string | null`), `underlined` (opcional, `boolean`)
- Ejemplo sintético · `{}`

## `minecraft_verify_backup`

Consulta el resultado de la verificación local registrada para un respaldo.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `name` (obligatorio, `string`)
- Ejemplo sintético · `{"name": "<sintético>"}`

## `noip_admin`

Actualiza el DNS ya configurado o inicia el cliente DUC.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:noip
- Parámetros · `action` (obligatorio, `string`)
- Ejemplo sintético · `{"action": "<sintético>"}`

## `noip_admin_critical`

Detiene o reinicia el cliente DUC de No-IP.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:noip
- Parámetros · `action` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`)
- Plan y confirmación: usa como `confirmation_id` el `request_id` del plan
- Ejemplo sintético · `{"action": "<sintético>"}`

## `noip_status`

Comprueba No-IP DUC y compara la IP pública con DNS de los hostnames configurados.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `openai_tunnel_status`

Consulta el servicio del túnel, su versión y la disponibilidad de sus componentes.

- Modalidad inferida · lectura
- Perfiles · limited, private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `server_dashboard`

Devuelve métricas y servicios para tablas e indicadores. Grafica history por sampled_at con los porcentajes de CPU y RAM.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `server_info`

Describe el MCP, la identidad de la sesión y los permisos OAuth concedidos.

- Modalidad inferida · lectura
- Perfiles · limited, private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_connectivity`

Consulta rutas por defecto e interfaces de salida del host.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_disks`

Lista discos, particiones, capacidad y disponibilidad de SMART.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_network`

Consulta interfaces, enlace, rutas IPv4/IPv6, latencia local, historial y evidencia externa registrada.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_power`

Consulta alimentación, batería, CPU, sensores y estado energético de la GPU.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_processes`

Lista procesos y consumo con CPU media desde que se inició cada proceso.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `limit` (opcional, `integer`)
- Ejemplo sintético · `{}`

## `system_security`

Consulta filtrado efectivo, sockets, SSH, Tailscale, versiones, parches y eventos clasificados.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_status`

Consulta CPU y núcleos, RAM, swap, temperaturas, frecuencia, carga, uptime y red.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `system_storage_health`

Consulta SMART detallado, su evolución y el estado de los respaldos.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`

## `tailscale_admin`

Inicia tailscaled.

- Modalidad inferida · escritura
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:tailscale
- Parámetros · `action` (obligatorio, `string`)
- Ejemplo sintético · `{"action": "<sintético>"}`

## `tailscale_admin_critical`

Detiene o reinicia tailscaled. Puede cortar la conexión de la tailnet.

- Modalidad inferida · administrativa crítica
- Perfiles · admin
- Scopes OAuth declarados · read:server, admin:tailscale
- Parámetros · `action` (obligatorio, `string`), `confirmation_id` (opcional, `string | null`)
- Plan y confirmación: usa como `confirmation_id` el `request_id` del plan
- Aprobación en consola · stop
- Ejemplo sintético · `{"action": "<sintético>"}`

## `tailscale_ping`

Mide latencia y tipo de ruta a un dispositivo conocido de tailnet.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · `peer` (obligatorio, `string`)
- Ejemplo sintético · `{"peer": "<sintético>"}`

## `tailscale_status`

Consulta autenticación operativa, IP local, dispositivos y estado de Tailscale.

- Modalidad inferida · lectura
- Perfiles · private, oauth, admin
- Scopes OAuth declarados · read:server
- Parámetros · ninguno
- Ejemplo sintético · `{}`
