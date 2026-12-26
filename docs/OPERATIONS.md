# Instalación y operación

## Instalar en un equipo nuevo

Usa Debian 13 amd64, systemd, Python 3.13 y un reloj sincronizado. Necesitas una cuenta con sudo, espacio para dos versiones como mínimo, una conexión HTTPS para las ruedas de Python y los paquetes indicados en el [inicio rápido](../README.md). Los comandos `dsm` y `dsm-admin` se instalan en `/usr/local/sbin`. Si el directorio no está en PATH usa la ruta completa.

1. Obtén el código fuente localmente. Comprueba versión y procedencia por un canal de confianza. Revisa `install.sh`, `dsm.py` y el árbol antes de usar sudo. Evita directorios compartidos. El arranque local no autentica automáticamente el contenido de un clon.
2. Ejecuta `sudo ./install.sh --dry-run` para inspeccionar configuración propuesta, unidades y servicios detectados. Esta vista previa no construye el entorno ni demuestra que todas las dependencias estén disponibles.
3. Ejecuta `sudo ./install.sh`. Opcionalmente añade `--config /root/dsm.toml`. Se crean las identidades de servicio que faltan, los directorios, el entorno por versión y las unidades seleccionadas. Una segunda instalación detecta la existente.
4. Ejecuta `sudo dsm doctor`. El modo limitado admite dos herramientas. El endpoint HTTP es `/mcp` sobre `/run/debian-server-manager/mcp.sock` y espera Host local. Respeta los permisos del socket. Para trabajar en desarrollo sin privilegios también puedes iniciar `.venv/bin/python -m debian_manager.server --visibility private` con un cliente stdio en una máquina de prueba.

En `sudo dsm doctor` y `sudo dsm status`, `detected.minecraft` corresponde a la unidad configurada en `minecraft.service`. Indica si systemd reconoce la unidad, independientemente de que esté en ejecución. Si la cuenta no puede leer la configuración, `dsm status` devuelve `null` para ese dato.

## Configuración duradera

Después de instalar, conserva los valores anteriores al preparar cualquier cambio. La entrada que entregas a `configure` representa la configuración completa. Un campo omitido toma su valor predeterminado.

```sh
sudo install -m 0600 /etc/debian-server-manager/config.toml /root/dsm.toml
sudoedit /root/dsm.toml
sudo dsm configure --config /root/dsm.toml --dry-run
sudo dsm configure --config /root/dsm.toml
sudo dsm doctor
```

Usa una ruta nueva si ya existe una copia de trabajo. El archivo debe pertenecer a root, ser regular y carecer de permisos de escritura para grupo y otros. DSM rechaza esquemas desconocidos, claves inesperadas, tipos incorrectos y rutas incompatibles. Configura `schema_version = 1`. El [ejemplo](../config/config.example.toml) omite secretos deliberadamente.

| Sección | Decisiones |
| --- | --- |
| `server` | `limited` para el primer arranque, `private` para clientes locales de confianza, `oauth` para acceso autenticado. `remote_admin` exige OAuth. `owner` identifica una cuenta local sin UID 0 para Codex. Activa `diagnostics` y elige `smart_device` solo si has verificado el dispositivo y dispones de smartmontools. |
| `minecraft` | Activa únicamente con servicio y directorios existentes. Revisa directorio de Paper, destino local de copias, puertos y unidad. Evita rutas bajo directorios personales, enlaces simbólicos y montajes compartidos entre partes no confiables. |
| `codex` | Cuenta, subdirectorio de proyectos y perfil del App Server. El daemon, sesión y Remote Control son externos. Consulta [permisos](#permisos-y-acceso-remoto) antes de activar encargos, escritura, historial o el lector de copias para un proyecto. |
| `integrations` | Controles independientes para No-IP, Tailscale, túnel, copias externas y suspensión. `noip_hosts` admite hasta diez dominios separados por comas. Si lo rellenas, la consulta puede usar DNS y un proveedor de IP pública. |
| `updates` | `repository` tiene la forma `propietario/repositorio`. Vacío desactiva la distribución. `check_daily=true` prepara un temporizador una vez configurado el repositorio. Con `github_auto=true` aplica versiones verificadas del proyecto oficial. En el canal clásico consulta con el llavero existente. |

El RCON opcional lee `/etc/debian-server-manager/minecraft-rcon-password` como root con modo 0600. Debe coincidir con Paper. La instalación no genera ni rota este secreto. Usa escucha local o una protección compatible verificada. Para restauración automática se exige un bloqueo de arranque de Paper frente al marcador de restauración y rutas en el mismo montaje. El operador debe revisar esas salvaguardas por separado.

### Ciclo semanal del inventario Debian

El verificador toma como referencia el último domingo a las 06:45 UTC, igual que `dsm-backup-debian.timer`. Desde ese instante, una muestra anterior indica `pending_refresh`. Una muestra actual con un inventario anterior al ciclo indica `behind_cycle`. La zona configurada para el ciclo diario de Minecraft no cambia el horario semanal.

## Permisos y acceso remoto

El proceso MCP usa la cuenta `dsm-mcp`. El adaptador de referencia usa `dsm-tunnel` y el grupo `dsm-bridge`. En modo `private`, quien pueda abrir el socket podrá consultar el catálogo local completo que hayas habilitado. Limita el acceso al socket y mantén este modo fuera de redes y túneles. Evita publicar el puerto del adaptador.

La configuración general de DSM es legible por el grupo `dsm-config`. Guarda los secretos en los archivos protegidos de cada servicio. Restringe el acceso a las bases de trabajos, al journal y a los respaldos. Pueden contener conversaciones, resultados y metadatos privados.

### OAuth y túnel

Primero instala el modo local. El adaptador de túnel requiere su propia provisión, autenticación y revisión de aislamiento. Usa una cuenta de transporte independiente. Las plantillas de ingreso en `deploy/` son referencias y no se aplican al instalar. No ejecutes reglas de red de ejemplo en un host en uso.

Para el backend Auth0 admitido, prepara `/etc/debian-server-manager/oauth.json` con propietario `root:dsm-mcp` y modo 0640. El objeto JSON necesita `issuer` (HTTPS en auth0.com con barra final), `resource` (URL exacta del recurso del túnel), `owner_subject` y `auth0_client_id`. Para registro manual usa `registration="manual"`. Para registro CIMD indica `registration="cimd"` y `cimd_url`. Obtén los valores de tu propia configuración. No copies tokens de acceso al JSON ni al TOML.

Establece `visibility="oauth"`, activa `integrations.tunnel` cuando corresponda y deja `remote_admin=false` para verificar lectura. Comprueba que se rechazan peticiones anónimas y que `server_info` devuelve la identidad y permisos esperados. Verifica el recorrido completo antes de autorizar escrituras. La comprobación local de OAuth solo verifica la respuesta 401 al acceso sin credenciales. No solicita tokens ni valida el túnel extremo a extremo.

### Operaciones administrativas

DSM comprueba la identidad del propietario, el emisor, la audiencia, el cliente, la firma, la caducidad y los permisos. El broker vuelve a validar el token y la operación. Concede únicamente los permisos necesarios. La administración remota está desactivada de forma predeterminada.

Antes de confirmar una operación crítica, revisa el impacto y comprueba que el identificador y los argumentos coincidan con la solicitud pendiente. Algunas operaciones requieren además `sudo dsm-admin request approve ID`. Puedes inspeccionarlas con `sudo dsm-admin request show ID`. Una confirmación desde un cliente que controla el token no demuestra por sí sola la presencia del propietario.

Trata los registros, el chat de Minecraft, las respuestas de servicios externos y los resultados de Codex como datos. Nunca autorices una acción basándote en instrucciones incluidas en ellos. Si necesitas comunicar una vulnerabilidad, solicita un canal privado al mantenedor antes de enviar detalles. Evita publicar credenciales, conversaciones, datos de jugadores o registros completos.

### Delegación a Codex

Activa la integración y la administración OAuth antes de habilitar encargos con `sudo dsm-admin codex-jobs enable`. Consulta el estado con `sudo dsm-admin codex-jobs status`. Para impedir nuevas delegaciones usa `sudo dsm-admin codex-jobs disable` y revisa aparte los trabajos en curso.

| Modo | Autorización y alcance |
| --- | --- |
| `read_only` | Predeterminado incluso con todos los permisos OAuth. DSM solicita al App Server un perfil de lectura limitado al proyecto y sin red para las herramientas. |
| `workspace_write` | Requiere `codex.allow_workspace_write=true`, selección explícita y confirmación. Revisa los archivos antes de ejecutar los cambios. |
| `host_admin` | Requiere `codex.allow_host_admin=true`, todos los permisos OAuth, selección explícita, aprobación en consola y confirmación del propietario. Puede usar la red y los privilegios de la cuenta local, incluido sudo si está disponible. |

Para iniciar o continuar un encargo administrativo, ejecuta `sudo dsm-admin approve-codex ID`. Revisa el proyecto, el texto, el modelo y el esfuerzo. Repite el identificador en consola y confirma la misma solicitud en el chat. La aprobación es de un solo uso, dura como máximo cinco minutos y caduca con la solicitud. Para continuar se requiere también `host_admin=true`. Si el gestor está ocupado, espera a que termine la operación en curso. El rechazo por bloqueo conserva la aprobación hasta su vencimiento.

El trabajador utiliza la cuenta del propietario y delega en su App Server. Comprueba el aislamiento efectivo del proceso con un proyecto desechable. Mantén el acceso administrativo desactivado en servidores compartidos y evita incluir secretos en los encargos. El acceso al historial y al lector de copias se configura por separado.

## Asistentes opcionales

`sudo dsm provision minecraft`, `noip`, `tailscale` u `onedrive` muestran el plan. Para ejecutar, repite el comando completo con `--apply` y confirma desde la terminal. Son acciones separadas de la instalación y actualización. La recuperación de DSM no deshace sus efectos.

- El asistente de Paper requiere Java compatible, `--jar RUTA` y `--sha256 HASH` obtenidos de una fuente confiable. Se niega a sustituir una instalación detectada. Prepara un servicio detenido. Revisa EULA, red, permisos, RCON y copias antes de iniciar.
- Los demás usan los paquetes `noip-duc`, `tailscale` o `rclone` disponibles en las fuentes APT configuradas. Revisa la simulación y el origen firmado. El paquete puede activar su propio daemon. Los asistentes no configuran repositorios, licencias, permisos remotos ni cuentas.
- OneDrive requiere un trabajador revisado por separado. Consulta [recuperación](RECUPERACION-ONEDRIVE.md). DSM no instala automáticamente Codex, Auth0, el túnel, reglas de firewall ni cambios de SSH.

### Capacidad del espejo local de OneDrive

El lector limita a 20 GiB la suma de los tamaños lógicos de todas las generaciones publicadas en las tres categorías, incluidos manifiestos y copias que ya rotaron en OneDrive. Los temporales interrumpidos en la raíz también consumen cuota. Un enlace o una estructura desconocida detiene la publicación. Conserva y revisa los restos antes de intervenir. El estado del lector queda fuera de la cuota. El contador `published_bytes` solo refleja los datos nuevos transferidos. Se mantienen 5 GiB de reserva de disco.

Si se supera la cuota o la siguiente generación no cabe, el estado queda en `incomplete`. El lector conserva las generaciones ya publicadas y no inicia esa descarga. Revisa la retención local antes de reintentar. No hay borrado automático.

## Distribución y actualización

DSM 0.13.0 se distribuye por el canal de GitHub. Consulta la [guía de Codex](CODEX.md) para preparar el daemon y verificar una actualización. Para una instalación nueva usa la etiqueta `v0.12.5`. En una instalación gestionada, el canal de GitHub comprueba la rama `main` y el clásico consulta `releases/latest`. Los archivos `manifest.json`, `manifest.json.sig` y `source.tar.gz` de compatibilidad corresponden a 0.12.2, la última versión con firma OpenPGP. Para instalar 0.12.5 desde el archivo de la publicación, descarga `debian-server-manager-0.12.5.tar.gz` y `SHA256SUMS` y comprueba la descarga con `sha256sum -c SHA256SUMS`.

### GitHub automático desde 0.12.4

En `[updates]` configura `repository = "betoxocampo/Debian-Server-Manager"`. Para aplicar versiones a diario habilita `check_daily = true` y `github_auto = true`. Revisa el TOML y aplícalo con `dsm configure`. Si solo quieres actualizar una vez por GitHub desde DSM 0.12.4 o superior, usa `sudo dsm update --github --dry-run` y después `sudo dsm update --github`. El uso puntual de `--github` conserva la configuración del temporizador.

Si la versión instalada aún no reconoce `--github`, configura primero el repositorio oficial con el gestor instalado. Usa una copia de confianza de 0.12.5 bajo control de root, contrastada con el commit revisado e integrado. Ejecuta desde allí `sudo python3 -IB ./dsm.py update --github --dry-run` y después el mismo comando sin `--dry-run`. Configura el modo automático tras activar la versión nueva.

El temporizador diario inicia una unidad transitoria independiente. Consulta `journalctl -u dsm-github-apply.service` y `sudo dsm doctor`. La actualización puede reiniciar los componentes de DSM. Conserva las exclusiones de tareas, el TOML, las instantáneas y el límite contra retrocesos. Los trabajadores externos de respaldo siguen bajo gestión separada. Cada `sudo dsm rollback` revierte una transacción, incluida una configuración posterior al cambio de versión.

La confianza se deposita en GitHub por HTTPS, el repositorio y flujo de CI fijados, la rama protegida y la verificación del commit por GitHub. La API pública no requiere token local. El árbol del squash debe coincidir con el del PR revisado por Codex sin hallazgos. Se exige CI correcta para el PR y para main. El inventario SHA-256 del mismo commit se contrasta con el archivo descargado antes de activar una versión superior. No hay firma independiente fuera de GitHub en este canal. Un cambio del flujo fijado requiere revisar la transición con la versión instalada. Si faltan evidencias, hay límites de API o se mueve la rama durante la descarga, se conserva la instalación y se reintenta en el siguiente ciclo.

### Canal clásico opcional

El mantenedor utiliza una máquina de confianza y un directorio de salida nuevo fuera del árbol público. Tras revisar, probar y aumentar la versión en el paquete y `pyproject.toml` puede generar los activos de actualización con `python3.13 -I -B ./dsm.py release-source ../dsm-release`. El tar incluye las fuentes de ejecución. El manifiesto vence en 60 días. Renueva la publicación antes del vencimiento.

Firma los bytes exactos de `manifest.json` con una clave OpenPGP de publicación mantenida fuera del servidor. Un ejemplo de firma local es `gpg --local-user HUELLA --detach-sign --output manifest.json.sig manifest.json` desde el directorio de salida. Distribuye `source.tar.gz`, `manifest.json` y `manifest.json.sig` juntos como activos de la última versión estable en GitHub Releases. El ZIP de desarrollo y el archivo automático del repositorio no cumplen este contrato.

En el servidor compara la huella completa por un canal independiente, exporta únicamente el certificado público aprobado en formato binario y copia ese llavero a `/etc/debian-server-manager/trust/release.pgp` con root y modo 0600. Para rotar claves, verifica la nueva identidad fuera del canal de actualización y reemplaza el llavero local. Configura el repositorio mediante `configure`. El servidor no necesita una clave privada.

```sh
sudo dsm update --check
sudo dsm update --dry-run
sudo dsm update
sudo dsm doctor
```

En `sudo dsm doctor`, `update_repository_configured` indica si hay un repositorio y `update_keyring` informa del estado local del llavero. El canal clásico requiere ambos para indicar `updates_configured=true`. El modo automático de GitHub prescinde del llavero. Para el canal clásico, usa un archivo regular no vacío de root, sin permisos de escritura para grupo u otros. El diagnóstico local no comprueba la identidad de la clave ni la disponibilidad de una publicación.

`--check` autentica el manifiesto. `--dry-run` verifica y extrae una versión nueva en almacenamiento temporal, comprueba el host y enumera archivos gestionados. La actualización completa conserva los bytes del TOML y registra la transacción. Se comprueban firma con sqv, compatibilidad, vencimiento, versión, límites, tamaño y SHA-256. El entorno usa ruedas fijadas por hash. La descarga se ejecuta sin privilegios y la instalación de dependencias se realiza sin índice. Revisa el resultado mediante `journalctl -u dsm-update-check.service`.

Después de una reversión, la versión más alta aceptada sigue siendo el límite contra retrocesos. Publica un número superior para distribuir una corrección. Un cambio de esquema incompatible exige primero una versión de transición. DSM 0.13.0 admite el esquema 1. No edites archivos instalados para saltarte los controles.

Las actualizaciones se excluyen entre sí desde la descarga. Los cambios administrativos se bloquean durante la preparación y activación. Modificar únicamente los ajustes de consulta de versiones no requiere reiniciar el MCP. Una interrupción antes de crear la marca de preparación puede dejar un directorio `.preparing-*` que no bloquea el reintento. Si queda un árbol parcial con marca y nombre de versión, el siguiente intento lo aparta en un subdirectorio con prefijo `.retained-` dentro de `releases`. No se purga de forma automática. Revisa el espacio libre y las referencias de recuperación antes de limpiar versiones.

## Errores frecuentes

- Si falta un paquete, revisa las fuentes y la versión del sistema. No desactives los hashes.
- Si hay un bloqueo o trabajo incierto, revisa los encargos y esperas. No borres candados ni edites SQLite.
- Si falla la firma, comprueba reloj, vigencia, llavero y activos. Conserva la versión anterior.
- Si el socket no responde, usa `systemctl status debian-mcp.socket debian-mcp.service` y `journalctl -u debian-mcp.service -n 50`. Revisa localmente y redacta datos sensibles antes de compartir.
- Para una transacción pendiente o un retroceso sigue [recuperación y migración](MIGRATION.md).

## Evidencia de restauración externa

Antes de descargar el archivo comprimido, `restore-test` exige espacio para el tamaño declarado más 5 GiB tanto en v2 como en el formato anterior. En v2 descarga, comprueba y extrae los archivos en un directorio temporal privado. Limita la extracción a 500 000 entradas y 20 GiB con 5 GiB de reserva. Para Minecraft exige un `level.dat` y una región del mundo principal no vacíos en el mismo mundo. Elimina el temporal incluso si falla. La prueba no arranca Paper ni acredita que el servidor pueda cargar el mundo.

Actualiza conjuntamente el trabajador, el inicializador y el módulo compartido del lector. Repite la prueba para cada generación vigente. El inicializador y el informe de preparación exigen `method=isolated_extraction` para descartar resultados antiguos basados en marcadores. En el formato heredado solo se comprueba la integridad (`integrity_verified`).
