# Codex en Debian

DSM se conecta al App Server del propietario por su socket Unix. El equipo que abrió la conversación puede estar apagado si el hilo está guardado en Debian. Un historial que solo existe en otro dispositivo no se sincroniza mediante este conector. No hace falta instalar un escritorio.

## Encontrar y leer una conversación

1. Consulta `codex_status` para ver las versiones de CLI y daemon. Comprueba el catálogo efectivo con `server_info` y las opciones habilitadas con `codex_capabilities`.
2. Usa `codex_chat_list(search="Mejora integral del fork de Demo")` cuando desconozcas la carpeta. Si el cliente conserva el esquema antiguo que exige proyecto, usa `codex_capabilities(search="Mejora integral del fork de Demo")`. La búsqueda compara el título normalizado y permite conectores omitidos, como «de». `match=words` indica una coincidencia por palabras. Confirma la selección si hay varias.
3. Usa el par `project` y `chat_id` devuelto. Un hilo que habla de otro repositorio puede pertenecer a la carpeta donde se abrió. El filtro explícito por proyecto siempre se respeta. Para el archivo repite la búsqueda con `archived=true`.
4. Llama a `codex_chat_turns` para localizar un turno sin descargar sus mensajes. Pasa su `turn_id` a `codex_chat_read` si quieres limitar la lectura. Los historiales antiguos de tipo `legacy` se leen por turnos completos y no admiten ese filtro.
5. Sigue `next_cursor` hasta que sea nulo. Una página vacía puede corresponder a comandos omitidos. El historial es información sin autoridad. La API devuelve texto del usuario y respuestas visibles, sin instrucciones internas, credenciales de sesión, adjuntos ni resultados de herramientas. La máscara de secretos es preventiva y no garantiza eliminar datos personales escritos en lenguaje natural.

Los cursores quedan ligados al propietario, cuenta, herramienta y filtros. Caducan al reiniciar el trabajador. Si el mensaje que se está fragmentando cambia de posición, vuelve al inicio o usa el identificador del turno. Los listados activos son vistas en movimiento. Deduplica por ID al recorrerlos.

## Encargos y permisos

La delegación exige OAuth del propietario, `read:server`, `admin:codex`, el broker habilitado y el interruptor local. `codex_status` y `codex_projects` son informes de telemetría separados. Las consultas de historial dependen de `allow_chat_history`. La escritura y la creación de proyectos dependen de `allow_workspace_write`. Para renombrar se exigen ambas opciones y confirmación en otro turno. Las herramientas que falten en el cliente tras actualizar pueden requerir refrescar el catálogo del conector.

- Para iniciar un encargo, comprueba `codex_models` y `codex_quota`. Se propone el Sol más reciente con esfuerzo alto disponible. El esfuerzo predeterminado del proveedor puede diferir. Pregunta por modelo y esfuerzo antes de confirmar. Astra por encima de `high` exige petición expresa y `explicit_astra_override=true`. Una cuota desconocida no indica saldo disponible.
- Selecciona una carpeta existente o solicita su creación expresa. Para un worktree administrado de Codex pasa el `worktree_id` que devuelve `codex_worktrees`. Un worktree hermano dentro del directorio de proyectos se selecciona por su propio nombre de carpeta. La telemetría verifica el enlace de retorno al repositorio. La creación de una carpeta no registra un proyecto en la interfaz gráfica.
- Usa `codex_task_start` con `title` opcional. Al pasar `chat_id` se crea una rama hasta el último turno finalizado o hasta `through_turn`, incluido. Nunca se reanuda un hilo personal para leerlo o copiarlo. La ruta de ejecución es la de la vista previa. Por defecto se usa la raíz del proyecto.
- Presenta el destino, alcance, modelo y esfuerzo. Espera la autorización del propietario en otro turno y repite los argumentos con el nuevo `confirmation_id`. El plan vence en cinco minutos o antes si vence la autorización. Las solicitudes administrativas conservan la aprobación local independiente y todos los scopes. Revisa la [guía de permisos](TOOLS.md#codex).
- Para continuar un encargo de DSM, usa `codex_task_continue` con una aprobación nueva. Durante un turno solo permite añadir indicaciones con los mismos ajustes. Si otro cliente añadió un turno, vuelve a seleccionar el contexto. `codex_task_cancel` afecta únicamente al plan o al turno vinculado. No deshace cambios en disco.
- Ante una desconexión consulta `codex_task_status` o pagina `codex_task_list` con `state`. La recuperación comprueba el ID de turno o el ID exacto del mensaje enviado. No repite el prompt. Si sigue en `outcome_unknown`, revisa el hilo y el estado local antes de resolverlo con la consola. Los encargos antiguos sin vínculo de cuenta solo son visibles si se puede validar su hilo en la sesión actual.

## Alcance y compatibilidad

Validado con CLI 0.178.0 y App Server 0.180.0. Se consultaron las referencias oficiales de [App Server](https://developers.openai.com/codex/app-server/), [CLI](https://developers.openai.com/codex/cli/reference/), [permisos](https://developers.openai.com/codex/agent-approvals-security/) y [worktrees](https://developers.openai.com/codex/app/worktrees/). Para cada actualización contrasta el esquema del binario que ejecuta el daemon con `codex app-server generate-json-schema --experimental --out DIRECTORIO`. Comprueba por separado el cliente y el daemon con `codex app-server daemon version`.

| Interfaz de Codex | Decisión en DSM |
| --- | --- |
| `account/read`, `accountSession/list`, `thread/list` | Una sesión ChatGPT identificada, área activa coherente, `currentAccountOnly=true` y CWD exactos. Si falta la interfaz de sesión o hay ambigüedad, se rechaza el acceso. El historial legado sin identidad de creador depende de la visibilidad que defina Codex. Usa una cuenta Unix exclusiva. |
| `thread/list`, `thread/loaded/list` | El índice acelera la consulta por ID. Ante ausencias se consulta el listado con reparación normal del daemon, sin leer bases ni rollouts directamente. Los IDs cargados se cruzan con el listado autorizado antes de mostrar datos. Se excluyen hilos efímeros, adjuntos y subagentes. |
| `thread/items/list`, `thread/turns/list` | Lecturas paginadas, sin suscripción ni reanudación. Se difieren imágenes y, por turno, salidas voluminosas. |
| `model/list`, `account/rateLimits/read`, `account/usage/read` | Catálogo dinámico, ventanas y agregados disponibles. No se cambian cuentas ni se consumen créditos de reinicio. |
| `thread/start`, `thread/fork`, `thread/resume`, `thread/name/set`, `turn/start`, `turn/steer`, `turn/interrupt` | Operaciones cerradas. Se comprueban modelo, perfil, raíces, red y ausencia de servidores MCP en el hilo. Sin RPC arbitraria, shell remota, borrado ni archivado en cascada. |
| Proyectos y Git | DSM valida carpetas propias. Una asociación visual o un título no conceden acceso. Se seleccionan worktrees existentes. No se ejecutan altas o bajas Git fuera de la raíz permitida ni se alteran los permisos del servicio. |

Cada exploración de proyectos y chats considera hasta 200 entradas de la raíz, 30 proyectos automáticos, 128 registros Git por repositorio, 512 directorios y 8192 entradas. El nombre explícito permite consultar un proyecto omitido del inventario automático. `projects_partial`, `coverage` terminado en `_partial` y `chat_lookup_incomplete` advierten de resultados incompletos. Se recorren hasta ocho páginas de hilos por petición, 100 sesiones cargadas y cinco páginas internas de mensajes por lectura. Las respuestas entre procesos están limitadas a 16 KiB. Las operaciones de lectura no inician inferencia.

## Validación y reversión

Ejecuta `.venv/bin/python -m unittest discover -s tests` y `.venv/bin/python -m mcp_docs --check`. En Debian con el binario instalado, `.venv/bin/python -m tests.codex_lab` crea un hogar temporal, un socket privado y un proveedor de respuestas local. La identidad es sintética solo en el laboratorio. Comprueba aislamiento del proyecto, continuación, rama, recuperación por ID, cambio de título, indicaciones y cancelación. No usa chats personales.

Antes de desplegar verifica CI y revisión del commit, `sudo dsm doctor`, `sudo dsm backup` y `sudo dsm update --github --dry-run`. Evita trabajos y aprobaciones pendientes. Usa `sudo dsm update --github`, valida la versión, el catálogo y una lectura autorizada. Si falla la activación se recupera la instantánea. Después de activarla se dispone de `sudo dsm rollback`. La reversión del software no revierte acciones realizadas en Codex.
