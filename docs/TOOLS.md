# Herramientas MCP

La versión 0.12.5 admite hasta 55 herramientas con todas las integraciones activas y administración OAuth. El modo limitado expone `server_info` y `openai_tunnel_status`. El modo privado y OAuth de lectura ofrecen hasta 29 consultas. Revisa `server_info.tools` en cada instalación. El estado del túnel puede ser `disabled`. Los resultados estructurados se devuelven en `structuredContent`.

## Mantener el catálogo automático

Para agentes y colaboradores, desde la raíz del repositorio con Python 3.13 y el entorno de CI de `requirements.lock` preparado, ejecuta lo siguiente.

```sh
.venv/bin/python -m mcp_docs
.venv/bin/python -m mcp_docs --check
```

Revisa y entrega juntos [Markdown](MCP.md) y [JSON](MCP.json). La suite de regresión obligatoria de CI verifica los dos archivos con el mismo modo de comprobación; no es necesario modificar el flujo de CI protegido. El segundo comando compara ambos archivos byte a byte sin escribir. El generador usa `create_server` y `list_tools` en memoria con identidad ficticia. No requiere acceso al MCP instalado. Solo publica un resumen del esquema, sin todos los límites, valores enumerados, valores predeterminados ni resultados. Consulta el esquema efectivo antes de construir argumentos; el catálogo no sustituye la validación en ejecución. Revisa que las descripciones sean públicas.

Si cambian los permisos, contrasta `DYNAMIC` y `HOST` en [el generador](../mcp_docs.py) con `mcp/administration.py`, `mcp/codex.py` y `admin/broker.py` de `debian_manager`. Estas condiciones y la explicación del flujo de aprobación se mantienen a mano. Las acciones con aprobación local por servicio se calculan con `Operation.console_approval` de `admin/policy.py`. Un cambio interno sin efecto en los metadatos puede requerir revisión aunque pase CI.

## Monitorización

| Herramienta | Consulta disponible |
| --- | --- |
| `server_info` | Versión, catálogo de herramientas publicadas, modo, identidad autenticada y scopes OAuth efectivos |
| `system_status` | CPU total y por núcleo, RAM, swap, temperatura, frecuencias, carga, uptime, discos montados y tráfico |
| `system_disks` | Discos, particiones, espacio y ficha SMART del disco auditado |
| `system_processes(limit)` | Procesos con PID, porcentaje de CPU promedio y RAM |
| `system_connectivity` | Rutas por defecto y respuesta ICMP de las puertas de enlace |
| `system_network` | Ethernet y Wi-Fi, interfaz preferida y de respaldo, interfaz efectiva y conmutación IPv4, rutas IPv4/IPv6, señal, latencia, historial y pruebas externas registradas |
| `system_power` | Corriente, batería, frecuencia y actividad de CPU, estados de reposo, temperaturas, ventiladores, GPU y brillo. Potencia de pared disponible solo con un medidor |
| `system_storage_health` | Modelo, atributos SMART, registro ATA, autopruebas registradas, tendencias y respaldos locales y de OneDrive. Lee el formato, las generaciones vigentes verificadas y las pruebas de recuperación del registro del trabajador. Consulta los temporizadores en systemd |
| `system_security` | Filtrado efectivo y puertos, estado global de SSH, preferencias locales de Tailscale, versiones, parches y eventos clasificados |
| `debian_service(service)` | Unidad systemd, estado, PID, resultado y reinicios |
| `debian_service_events(service, limit)` | Eventos clasificados de journald |
| `debian_timers` | Temporizadores y próxima activación de systemd |
| `debian_updates` | Actualizaciones simuladas por APT y fecha de los índices |
| `minecraft_server` | Versión de Paper, disponibilidad Java, jugadores, TPS, MSPT, CPU y RSS |
| `minecraft_events(lines)` | Eventos clasificados del registro de Paper. Si el acceso directo está restringido, utiliza la última muestra de telemetría del host (hasta 50 eventos, vigencia de 180 segundos) |
| `minecraft_backups` | Fichas del catálogo de respaldos |
| `minecraft_verify_backup(name)` | Resultado y fecha de la última verificación local |
| `noip_status` | DUC, versión, IP pública, DNS, sincronización y última actualización exitosa observada |
| `tailscale_status` | Estado, autenticación, IP local, dispositivos y estado de rutas |
| `tailscale_ping(peer)` | Latencia y transporte para un dispositivo conocido de la tailnet |
| `codex_status` | CLI, daemon, Remote Control, eventos y recursos |
| `codex_projects` | Proyectos y estado, historia resumida y cambios pendientes en Git |
| `openai_tunnel_status` | Disponibilidad local y versión del cliente del túnel, respuesta del MCP |
| `server_dashboard` | Muestra actual en `system`, estados en `services`, indicadores de red, energía, almacenamiento y seguridad en `diagnostics`, y hasta 60 puntos en `history` para graficar por `sampled_at` |

`system_network.gateway_probes` mide ICMP hacia la puerta de enlace de cada ruta. `local_services.minecraft` informa las escuchas locales y una consulta de estado Java en loopback. Las observaciones públicas registradas incluyen fecha, familia, protocolo y escenario. `not_verified` indica que falta evidencia externa. Los estados `unknown`, `unavailable`, `unsupported`, `partial` y `error` distinguen valores no determinados, datos ausentes, capacidades inexistentes, muestras incompletas y fallos. Las muestras de SMART y del firewall incluyen su propia fecha.

## Diagnóstico y operaciones

| Herramienta | Uso y límites |
| --- | --- |
| `debian_health()` | Arranque, kernel actual y enlace local, marca de reinicio y paquetes, apagado programado, unidades fallidas, servicios, temporizadores, presión PSI a 60 s, inodos y espacio. Solo propone reanudar monitores configurados y habilitados |
| `debian_maintenance()` | Auditoría dpkg sin mostrar texto libre, simulación APT, tareas de actualización y copia y reinicio pendiente. Los trabajadores desconocidos quedan explícitos |
| `debian_incidents(boot="current", limit=10)` | Hasta 25 eventos de prioridad 0–4 del arranque actual o anterior (`previous`). Solo categorías, horas, prioridades y origen permitido. Una muestra anterior al arranque o de más de cinco minutos queda como `stale` |
| `minecraft_readiness()` | Lectura con `read:server`. Resume Paper, ocupación, TPS, eventos clasificados, SMART, copia local presente y evidencia de ensayo de la generación externa más reciente. Señala copia local de más de siete días o verificación externa de más de 36 h. Descarta observaciones de presencia de más de una hora |
| `minecraft_access(player)` | Lectura con `admin:minecraft` además del scope base. Consulta por nombre la invitación y el veto vigente. Devuelve indicadores o `null`, sin UUID, listas ni razones |
| `admin_recent_requests(service, limit=5)` | Lectura por propietario y scope del servicio, de 1 a 15 fichas resumidas. Últimas 24 horas más trabajos activos e inciertos. Muestra primero los inciertos |
| `admin_cancel_request(service, request_id)` | Escritura con el scope del servicio. Cancela solo planes pendientes. Repetir la cancelación conserva el resultado. Un trabajo iniciado continúa |
| `minecraft_list_sounds(query?, prefix?, offset?, limit?)` | Lectura paginada del registro local de Paper |
| `minecraft_effect(action, player, sound?, particle?, message?, retry_key?, category?, volume?, pitch?, left?, up?, forward?)` | Escritura con `admin:minecraft` además del scope base. Requiere un nombre exacto conectado, con prefijo Floodgate cuando corresponda. No admite selectores aportados por el cliente |

### Validaciones y confirmaciones

- Las tres consultas Debian requieren `read:server`. `debian_admin` conserva `apt_refresh` y añade `refresh_monitor` y `resume_monitor` con `monitor="host"` o `"diagnostics"` y el scope adicional `admin:debian`. La primera ejecuta el colector con sus intervalos internos habituales, la segunda inicia solo un temporizador habilitado e inactivo. Ambas comprueban el estado final. En consola usa `sudo dsm-admin monitor refresh|resume host|diagnostics`.
- El ejecutor comprueba trabajos de mantenimiento y `dpkg --audit` antes de las críticas de Debian. La actualización simula el conjunto elegido, rechaza paquetes adicionales y exige 4 GiB libres. El seguimiento de reinicio programado indica si apareció un arranque posterior. Esa observación no determina la causa.
- `minecraft_admin(action="test_restore", name=…)` ensaya una copia **local** con checksum, extracción aislada, estructura del mundo y dimensiones. No inicia Paper ni comprueba jugabilidad. Límite de 12 GiB, 100 000 entradas y reserva de 2 GiB. Los límites de tiempo cooperativos de verificación y extracción son de 300 segundos por fase. El archivo externo de OneDrive se recupera por consola. `verify_backup` con `valid=false` queda como fallo.
- `minecraft_admin`, `minecraft_title` y `minecraft_effect` admiten `retry_key` opcional de 24 caracteres ASCII alfanuméricos, guion o guion bajo. Genera una clave por intención y conserva la misma al reintentar durante 24 h. Reutilizarla con otros argumentos da `retry_key_conflict`. Sin clave rige la deduplicación de 30 s salvo títulos, que se pueden repetir tras finalizar. Los cambios de whitelist y veto comprueban el resultado guardado.
- Las cinco herramientas `*_admin_critical` reciben `confirmation_id` opcional. Sin él se prepara una solicitud sin ejecutar. Las respuestas incluyen impacto, fecha de expiración y siguiente paso. Tras consentimiento explícito, repite los mismos argumentos con el ID. `awaiting_console` requiere aprobación local antes de confirmar. `admin_request_status` incluye fase, fechas, resultado y último punto de recuperación disponible.
- Para efectos, `sound` y `stop_sound` aceptan un ID de sonido o los alias `bell`, `level_up`, `cat` y `chime`. `particle` admite `hearts`, `sparkles`, `smoke` o `portal` con 12 partículas. `whisper` admite texto literal de hasta 200 caracteres. La entrega visual o audible depende del cliente. [Guía de comandos](https://www.minecraft.net/es-es/article/minecraft-commands) · [Partículas](https://minecraft.wiki/w/Commands/particle) · [Sonidos de Paper 26.3](https://javadocs.papermc.io/paper/26.3/io/papermc/paper/registry/keys/SoundEventKeys.html)
- Para un susto de broma, `minecraft_effect(action="prank", player=…, retry_key=…)` usa el [siseo de creeper registrado en Paper](https://javadocs.papermc.io/paper/26.3/io/papermc/paper/registry/keys/SoundEventKeys.html#ENTITY_CREEPER_PRIMED) detrás del jugador a volumen 0.4, espera 0.85 s, muestra diez corazones delante y remata en la barra de acción. Sin explosión, invocación ni daño directo. El broker limita a una broma por jugador por minuto, incluso si cambia la clave. Revisa `confirmed_steps` y evita repetir un susto parcial.
- Consola adicional con sudo y `dsm-admin` — `request show|approve|resolve ID`, `minecraft access NOMBRE`, `minecraft effect --help`, `minecraft test-restore ARCHIVO` y `minecraft recover-previous [--apply]`. Consulta la ayuda antes de aplicar cambios.

## Administración OAuth

Las herramientas administrativas requieren un token del propietario con `read:server` y el scope del servicio. Cada respuesta incluye un estado estructurado.

| Servicio y scope adicional | Herramienta habitual | Herramienta crítica | Acciones críticas |
| --- | --- | --- | --- |
| Debian · `admin:debian` | `debian_admin(action)` admite `apt_refresh` | `debian_admin_critical(action, packages?, duration_minutes?)` | `apt_upgrade` de hasta ocho paquetes instalados, `reboot`, `poweroff` y `suspend` |
| Minecraft · `admin:minecraft` | `minecraft_admin(action, player?, message?, reason?, name?)` admite `start`, `save`, `verify_backup`, `whitelist_add`, `whitelist_remove`, `kick`, `ban`, `pardon` y `announce` | `minecraft_admin_critical(action, name?)` | `stop`, `restart`, `backup` y `restore`. `restore` requiere el nombre exacto del respaldo en `name` |
| No-IP · `admin:noip` | `noip_admin(action)` admite `refresh` del DNS configurado y `start` | `noip_admin_critical(action)` | `stop` y `restart` |
| Tailscale · `admin:tailscale` | `tailscale_admin(action)` admite `start` | `tailscale_admin_critical(action)` | `stop` y `restart` |
| Codex · `admin:codex` | `codex_admin(action)` admite `start` de Codex Remote Control | `codex_admin_critical(action)` | `stop` y `restart` |

Las herramientas críticas anuncian `readOnlyHint=false` y `destructiveHint=true`. ChatGPT decide si muestra su confirmación nativa según los permisos del complemento. La aprobación del cliente y la confirmación del plan en el servidor son pasos independientes. [Anotaciones MCP](https://developers.openai.com/plugins/build/mcp-server)

`admin_request_status(request_id)` requiere también el scope del servicio de la solicitud. Si una acción devuelve `running`, consulta el ID hasta obtener el resultado. Para verificar un respaldo, comprueba `result.valid`. Si aparece `outcome_unknown`, comprueba el estado real antes de reintentar. `reboot` y `poweroff` devuelven `result.status=scheduled` al programar la operación para un minuto después.

### Suspensión programada

Requiere `integrations.suspend=true` y compatibilidad local verificada. Pide «Suspende Debian durante 20 minutos» o «Suspende Debian por 12 horas». `debian_admin_critical(action="suspend", duration_minutes=720)` programa la suspensión para un minuto después. El campo es obligatorio para esta acción y acepta de 20 a 40 319 minutos enteros. `result.status=scheduled` confirma la programación. El plazo solicitado empieza al suspenderse.

Si el armado de la alarma falla, el equipo permanece despierto. Mientras está suspendido, el túnel y los servicios quedan indisponibles. El reloj despierta el equipo y los procesos activos se reanudan. El botón físico permite despertar antes.

La copia y restauración desde consola también verifican el estado de Paper y la ocupación antes de detenerlo. Si no se puede confirmar que está vacío, la operación se cancela. Comprueba RCON o coordina una parada manual segura. Una copia de Paper ya detenido no lo inicia.

## Codex

Las herramientas de proyectos, conversaciones y encargos requieren `read:server` y `admin:codex`.

`codex_capabilities` informa de los modos disponibles. Omitir `mode` siempre selecciona `read_only`, incluso con todos los permisos. `workspace_write` exige habilitación local y selección expresa. Los dos perfiles restringen la red. La creación de proyectos y la lectura de chats tienen controles independientes.

Para iniciar con `host_admin` o continuar un encargo administrativo con `host_admin=true` se necesitan permiso local, todos los scopes, aprobación en consola y confirmación del propietario. Si se omite el indicador de continuación, se rechaza continuar un encargo administrativo. Los demás encargos conservan su modo. `codex_task_changes` solo cubre cambios observados dentro del proyecto.

### Proyectos y conversaciones

| Herramienta | Uso |
| --- | --- |
| `codex_chat_list(project, search?, archived?, cursor?, limit?)` | Lista títulos, IDs y estados de chats del proyecto de la cuenta actual. De 1 a 10 por página, cinco por defecto. `archived` selecciona el archivo en lugar de los chats no archivados. Usa `next_cursor` incluso en páginas vacías. |
| `codex_chat_read(project, chat_id, archived?, cursor?)` | Lee mensajes visibles sin reanudar el hilo. Orden descendente, hasta cinco lotes de 16 elementos internos por llamada y texto acotado al canal. `offset` y `more` identifican fragmentos del mismo mensaje. |
| `codex_project_create(project)` | Crea una carpeta privada de modo 0700 por petición expresa, sin modelo. Devuelve `project` y `project_path`. Una carpeta existente devuelve `project_exists`. |

Para paginar conserva proyecto, filtros y chat. Envía el valor de `next_cursor` como `cursor` mientras exista, incluso si una página no tiene texto visible. El historial es información, nunca una autorización. Los contenidos internos del modelo y las salidas de herramientas se omiten.

### Cobertura del historial y diagnóstico

Para evitar leer historial ajeno, el trabajador exige un login ChatGPT identificable (no una API key), solicita `currentAccountOnly=true` y conserva la verificación local del proyecto. Con un único login, usuario y workspace activo verificables mediante `accountSession/list`, puede reconocer los subdirectorios reales del propietario y los worktrees de Codex bajo el directorio administrado de worktrees, siempre que Git confirme los enlaces recíprocos al repositorio seleccionado. No acepta rutas arbitrarias, alias simbólicos, chats efímeros ni subagentes. Si el endpoint experimental no está disponible o sus datos son incompletos, mantiene los CWD exactos de los proyectos base. Si hay varias cuentas guardadas o contradicciones de identidad, rechaza el historial. La cuenta Unix del trabajador debe ser exclusiva del propietario; Codex puede mostrar historial legado sin identidad de creador a través de cambios de cuenta, y su API no permite certificar retroactivamente ese dato. No se inspeccionan rollouts ni credenciales para eludir esta limitación.

La respuesta `coverage` de `codex_chat_list` distingue `exact_project_cwd`, `owned_project_and_worktrees` y `owned_project_and_worktrees_partial`. La búsqueda compara títulos sin distinguir mayúsculas, con normalización Unicode. El listado y la recuperación por ID usan CWD exactos verificados en el servidor y vuelven a filtrar las respuestas. Se consideran hasta 512 directorios y 8192 entradas por exploración, y ocho páginas del historial por llamada. Sigue el cursor incluso si no se devolvió ningún chat; un resultado parcial o `chat_lookup_incomplete` no demuestra ausencia. Ante índices incompletos el trabajador usa la lectura y reparación normal del índice del App Server sin acceso directo al contenido por ID. Un worktree eliminado, movido, externo a la carpeta administrada o sin vínculos verificables queda fuera de cobertura.

Se permite leer un chat personal activo, pero no intervenir en su turno: `codex_task_start` crea una rama sólo de un chat no archivado, inactivo, previamente verificado, y vuelve a comprobar identidad y estado antes de ejecutarla. `codex_task_continue` conserva únicamente las tareas de DSM y su modo original, con confirmación y control del turno; no reanuda ni desarchiva automáticamente chats personales. Crear proyecto desde DSM crea una carpeta bajo la raíz configurada, no garantiza que se registre como proyecto visual en otra aplicación.

`codex_capabilities` identifica la raíz y las capacidades de lectura y creación. Los encargos muestran `project_path` en su vista previa y ficha. Usa el nombre de carpeta para iniciar el trabajo. El servidor calcula la ruta sin aceptar rutas libres. La selección de un chat existente crea una rama del hilo seleccionado.

### Encargos

| Herramienta | Uso |
| --- | --- |
| `codex_capabilities(project?, search?, limit?)` | Consulta modelos y esfuerzos reales, cuota cuando se conoce, destinos y títulos de chats de la cuenta actual. Busca en títulos. |
| `codex_task_start(project, prompt, mode?, chat_id?, create_project?, model?, effort?, explicit_astra_override?, confirmation_id?)` | Prepara y confirma un hilo o una rama. Consulta `default_mode` antes de iniciar. Crear una carpeta requiere un modo de escritura y omitir el chat. |
| `codex_task_continue(task_id, prompt, host_admin?, model?, effort?, explicit_astra_override?, confirmation_id?)` | Prepara y confirma otro turno o añade instrucciones al activo con ajustes idénticos. Sigue `follow_task_id` si se incorporó al turno activo. |
| `codex_task_list(project?, search?, limit?)` | Fichas recientes del propietario sin prompts. Busca en nombres de proyecto. Ambas listas aceptan de 1 a 10 filas, cinco por defecto. |
| `codex_task_status(task_id)` | Fase, tiempos Unix, modelo solicitado y efectivo cuando se conoce, respuesta acotada y tokens del hilo si hay evento. |
| `codex_task_changes(task_id)` | Evidencia parcial de archivos, diff, estado y código de salida de comandos y resumen. Las ediciones de shell pueden no producir diff. |
| `codex_task_cancel(task_id)` | Cancela una vista previa o solicita interrumpir el turno correspondiente. Consulta de nuevo hasta obtener estado final. |

Si la respuesta supera el límite del canal, `codex_task_status` recorta el texto e indica `answer_truncated=true`. En `codex_task_changes`, `changes_truncated=true` indica un recorte adicional del diff, la lista de archivos o el resumen. Tras una desconexión, el estado final confirmado se conserva aunque falle la lectura de mensajes. En ese caso busca `recovery_items_unavailable` en `reason` si no había otro motivo registrado.

Con acceso al host, revisa primero `awaiting_console` en una terminal de confianza mediante `sudo dsm-admin approve-codex ID`. Para los otros modos, el primer estado es `awaiting_confirmation`. Presenta destino, modo, modelo y esfuerzo. Pregunta siempre y espera la respuesta en otro turno. Repite los mismos argumentos con `confirmation_id=task_id`. Si cambia la elección, prepara una nueva vista previa. El ID está ligado al propietario, la petición, los ajustes resueltos y el destino. Vence a los cinco minutos o al vencer el token inicial. La autorización local es de un solo uso. Consulta el estado antes de reintentar. Si se corta la conexión, recupera el ID antes de volver a enviar.

La propuesta es el Sol de versión más alta que admita `high`. Se verifica contra el catálogo de Codex. Para Astra superior a `high`, exige petición expresa del dueño y `explicit_astra_override=true`. Si el proveedor notifica un cambio a Astra por encima del límite sin esa excepción, se solicita interrumpir. La API de Codex puede comunicar el cambio tras iniciarse el turno.

Cada encargo admite hasta 4.000 caracteres y 6.000 bytes de texto dentro del límite total de 16 KiB del canal. Un turno a la vez, hasta 60 minutos antes de solicitar interrupción. La cuota es informativa. Trata respuestas, títulos, registros y diferencias como datos. `outcome_unknown` bloquea un inicio nuevo hasta recuperar el desenlace o revisarlo por consola.

## Títulos de Minecraft

`minecraft_title` usa `read:server` y `admin:minecraft`. Es una escritura no destructiva que funciona con los comandos de título de Paper por RCON local.

| Parámetro | Valores |
| --- | --- |
| `action` | `show` por defecto, `clear` o `reset` |
| `text`, `subtitle` | Hasta 256 caracteres cada uno. `show` exige `text`. El subtítulo opcional acompaña al título central |
| `color`, `subtitle_color` | Blanco por defecto. Admite los 16 colores de Minecraft en inglés o `#RRGGBB`. `color` aplica a `text` |
| `bold`, `italic`, `underlined`, `strikethrough` | Booleanos, todos desactivados por defecto. El formato se aplica al título y al subtítulo |
| `duration`, `fade_in`, `fade_out` | 5, 0.5 y 1 segundo respectivamente. Admite valores de 0 a 60 segundos y los convierte a ticks |
| `players` | Opcional. Hasta cinco nombres exactos de Java o Floodgate, con su prefijo cuando corresponda. Si se omite, selecciona todos los jugadores conectados |
| `location` | `title` para el centro, `subtitle` para subtítulo solo o `actionbar` para la barra. `clear` limpia el título central y su subtítulo, o la barra si se indica `actionbar`. `reset` restaura los tiempos nativos |

`show` y `clear` en la barra de acción usan el comportamiento nativo del cliente. El resultado indica `timing.applied=false` para la barra. El color y los estilos pueden variar en Bedrock según Geyser y la versión del cliente. Acentos, comillas, barras invertidas y emojis se envían como texto literal.

Si devuelve `running`, consulta `admin_request_status` con el ID. El resultado incluye texto, formato, ubicación, destinatarios, tiempos y respuestas de Paper. `status=failed` con `result.status=rejected` identifica un rechazo, incluidos destinatarios ausentes. Si se especifican varios jugadores, se intenta con cada uno y se muestran las respuestas que se recibieron. Un título idéntico se puede volver a enviar cuando termine el anterior. [Sintaxis SNBT de componentes de texto](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-5)

## Consola con sudo

- `dsm-admin service SERVICIO start|stop|restart` admite `minecraft`, `noip`, `tailscale`, `codex`, `tunnel` y `manager`.
- `dsm-admin apt refresh` actualiza índices. `dsm-admin apt upgrade PAQUETE...` solicita actualizar paquetes por nombre sin permitir desinstalaciones.
- `dsm-admin power reboot|poweroff` ejecuta la operación desde la consola de recuperación como root.
- `dsm-admin power suspend MINUTOS` programa la suspensión con la misma demora y los mismos límites.
- `dsm-admin minecraft --help` documenta consola de Paper, whitelist, kick, ban, pardon, anuncios, guardado y respaldo. La verificación real y la extracción a un directorio nuevo también se ejecutan con esta interfaz.
- `sudo dsm-admin minecraft whitelist-history` muestra los totales de perfiles históricos, archivos consultados y perfiles sin resolver. Para inicializar la lista, respalda la configuración, detén Paper y agrega `--apply`. El comando combina las entradas vigentes con nombres y UUID locales verificados. Solo activa la lista cuando se resuelve todo el historial encontrado.
- `sudo dsm-admin noip-refresh`, `oauth-resource`, `status` y `smart` cubren diagnóstico y mantenimiento. Configura los dominios y la visibilidad mediante `sudo dsm configure --config RUTA`.

Los conteos de sesiones y tareas activas de Codex se devuelven como desconocidos hasta verificar una interfaz compatible con el daemon instalado. Los valores de CPU de un proceso son medias de su tiempo de vida, mientras que las métricas generales y por núcleo son muestras de intervalo.

`openai_tunnel_status.ready` informa de disponibilidad local. La recuperación automática depende de una política externa del administrador.

En modo OAuth, cada llamada aceptada a `server_info` registra en el journal la expiración del token de acceso y los nombres de los scopes reconocidos. El registro permite correlacionar la llamada con un intercambio de Auth0.

## Audio de Minecraft

En instalaciones creadas con el asistente, DSM puede consultar `/opt/minecraft/paper.jar` cuando la carpeta del servidor es privada. En rutas personalizadas se consulta el JAR de esa instalación. Conserva los permisos privados de los mundos y de las credenciales.

Busca con `minecraft_list_sounds(query="cave", prefix="ambient.")`. Los dos filtros se combinan e ignoran mayúsculas. El resultado incluye versión, total de coincidencias, IDs ordenados y `next_offset`. Pasa ese valor como `offset` hasta recibir null. El límite predeterminado es 10 y admite de 1 a 50. El prefijo del ID es independiente del canal de mezcla.

Ejemplos de argumentos de `minecraft_effect` con un nombre ficticio que debes sustituir por el nombre exacto conectado.

```json
{"action":"sound","player":"Example","sound":"ambient.cave","category":"ambient","forward":-4,"up":2,"volume":0.8,"pitch":0.9}
```

```json
{"action":"stop_sound","player":"Example","sound":"ambient.cave"}
```

```json
{"action":"stop_all_sounds","player":"Example"}
```

- `sound` acepta IDs de hasta 512 caracteres en minúsculas, con namespace opcional (por defecto minecraft). Se permiten rutas de paquetes personalizados. Paper puede aceptar un ID desconocido sin que el cliente reproduzca nada.
- `left`, `up`, `forward` son bloques locales desde los pies según la mirada, incluida la inclinación. Valores negativos indican derecha, abajo y detrás. Predeterminados 0, 1 y 0. Cada eje admite ±30 millones. La distancia y la mezcla del cliente afectan la audibilidad. Algunos archivos estéreo no se espacializan.
- `volume` admite valores no negativos representables en float de Java, por defecto 0.45. Por encima de 1 puede ampliar el alcance. `pitch` admite de 0 a 2 y vale 1 por defecto.
- `category` admite master, music, record, weather, block, hostile, neutral, player, ambient, voice y ui. Al reproducir se usa player por defecto. Al detener se cubren todos los canales salvo que especifiques uno. La parada afecta al audio actual y no impide que el juego inicie nuevos sonidos.
- Usa el prefijo Floodgate para Bedrock. Geyser traduce los eventos de Java según sus equivalencias. El cliente puede carecer del sonido o del paquete. La aceptación de Paper deja `client_delivery` en null.
- El colector lee version.json y las constantes de SoundEventKeys de la API incluida en paper.jar sin ejecutar Java. Invalida la caché por inode, tamaño y fecha de modificación. Si se sustituye el JAR antes de reiniciar Paper, refleja la versión en disco. Si cambia el formato o falta el registro, informa unavailable y sigue siendo posible enviar IDs explícitos. Los paquetes privados de clientes no se enumeran.
