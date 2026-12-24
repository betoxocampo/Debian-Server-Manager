# Recuperación de copias externas

Esta guía genérica es para instalaciones nuevas en evaluación. Conserva la guía aprobada que acompaña a un archivo existente. El lector compara la guía recuperada con la copia local revisada y puede rechazar una modificación de un solo byte.

1. Identifica el trabajador instalado, su versión, remoto, espacio de nombres, horario, rutas, credenciales y generaciones verificadas. Guarda el inventario fuera de la copia pública. No cambies los destinos ni autorices de nuevo una cuenta operativa.
2. Conserva fuera del servidor una copia cifrada y probada de las claves y la configuración necesarias. Una autorización de rclone y su contraseña local tienen funciones diferentes. El cifrado de la configuración local no garantiza que todos los archivos remotos estén cifrados.
3. Selecciona una generación verificada. Comprueba el manifiesto y los SHA-256 frente a una referencia de confianza. Descarga en un entorno temporal aislado sin acceso a producción. Rechaza enlaces, rutas absolutas y rutas que escapen del destino.
4. Verifica en una copia desconectada mundos, dimensiones, propietarios y permisos. Comprueba por separado los datos de acceso, plugins, archivos del servidor y secretos. Un archivo de mundos o un inventario Debian por sí solo no reconstruye todo el host.
5. Antes de sustituir datos reales, acuerda una ventana, guarda el estado actual y prueba el regreso a ese estado. Evita ejecutar instrucciones procedentes de respaldos o logs. Reanuda la rotación únicamente cuando la recuperación esté verificada.

## Nuevos trabajadores independientes

El instalador de DSM no publica ni sustituye estos trabajadores. Los scripts de referencia para `/opt/dsm-backup` y `/opt/dsm-backup-reader` requieren un archivo privado `/etc/dsm-backup/settings.toml` de root, modo 0600, basado en [el ejemplo](../config/backup.example.toml). Revisa también temporizadores, rutas, unidad `minecraft.service`, remotos heredados y remoto cifrado `dsm-recovery`. El lector necesita el mismo módulo del trabajador y la misma guía aprobada junto a cada copia. Los horarios de las plantillas se expresan en UTC.

No uses una configuración de ejemplo sobre archivos anteriores. Ensaya la retención y la restauración aislada con destinos de prueba. La copia de acceso tiene controles distintos y queda excluida del lector de proyectos. El propietario debe autorizar por separado cualquier operación de nube.

## Ensayo temporal en la nube

Usa una máquina efímera privada autorizada, independiente del host, con espacio suficiente y sin puertos entrantes públicos. Evita transferir archivos de OAuth, credenciales rclone o el respaldo de acceso. Se requiere un canal privado de entrega de una sola generación verificada. Un ejecutor público de CI sin ese canal no es un destino apropiado. Si falta, registra únicamente la comprobación de integridad.

Contrasta tamaño y SHA-256, valida las rutas y extrae solo el mundo. Verifica level.dat, regiones y dimensiones. Aísla la red antes de iniciar Paper compatible con un usuario sin privilegios, sin secretos, plugins de producción ni acceso al host. Compara zonas conocidas con un cliente local y comprueba guardado, apagado y nueva carga sin regeneración. Conserva evidencia sin identificadores privados y elimina el entorno efímero. Un arranque sin comprobar el mundo existente no acredita recuperación jugable.
