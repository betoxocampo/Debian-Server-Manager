# Debian Server Manager

Consulta la salud de tu servidor Debian, revisa incidencias y administra servicios desde la consola o desde un cliente compatible con Model Context Protocol (MCP). Puedes empezar en local y conectar ChatGPT más adelante.

[English](docs/en/README.md) · [Instalación y operación](docs/OPERATIONS.md) · [Catálogo MCP](docs/TOOLS.md) · [Permisos](docs/OPERATIONS.md#permisos-y-acceso-remoto) · [Migración](docs/MIGRATION.md) · [Contribuir con Codex](CONTRIBUTING.md)

**Versión 0.12.4 · Debian 13 amd64 · Python 3.13 · [MIT](LICENSE)**

## Cómo funciona

```mermaid
flowchart LR
    ChatGPT -->|MCP con OAuth| Tunnel[OpenAI Secure MCP Tunnel]
    Tunnel -->|Adaptador local| MCP[DSM MCP]
    Auth0[Auth0] -->|Identidad y claves| MCP
    MCP -->|Lectura| Data[Colectores y telemetría]
    MCP -->|Solicitud con permisos| Broker[Broker local]
    Broker -->|Acciones validadas| OS[Debian y servicios]
    Broker -->|Encargo aprobado| Codex[Codex del propietario]
    OS --> Data
    Console[Consola local] -->|dsm-admin| BrokerOps[Operaciones locales]
    BrokerOps --> OS
    Console -->|dsm| Releases[Versiones de DSM]
```

El túnel, OAuth, Codex, Minecraft con Paper, No-IP, Tailscale y los respaldos externos son opcionales. El instalador inicial usa un socket Unix, activa la telemetría del host y deja la administración remota deshabilitada.

## Primeros pasos

Se requiere Debian 13 amd64 con systemd, Python 3.13 y al menos 512 MiB libres en `/opt` para la comprobación inicial. Reserva espacio adicional para versiones y copias. Si ya utilizas DSM 0.11.0, sigue la [guía de migración](docs/MIGRATION.md).

Para una instalación nueva, empieza en una máquina de prueba. Verifica la procedencia del código y comprueba que nadie más pueda modificarlo antes de ejecutar el instalador como administrador.

```sh
cd debian-server-manager
sudo apt install python3.13-venv ca-certificates curl sqv util-linux
sudo ./install.sh --dry-run
sudo ./install.sh
sudo dsm doctor
sudo dsm status
```

El modo inicial `limited` solo ofrece identificación y estado del túnel. Para habilitar más consultas, sigue los [pasos de configuración](docs/OPERATIONS.md#configuración-duradera) y elige `private` para clientes locales de confianza u `oauth` para acceso autenticado. Consulta el [ejemplo TOML](config/config.example.toml) para ver las opciones.

Se verificó la migración de 0.11.0 a 0.12.1 en Debian y se ensayó la actualización a 0.12.2 en un entorno aislado. Quedan por validar en otro equipo la instalación limpia, la actualización mediante una publicación firmada de DSM y la recuperación tras un corte de energía. Consulta el [alcance de las pruebas](docs/TEST_REPORT.md).

## Qué puedes pedir

| Petición | Herramienta y condiciones |
| --- | --- |
| ¿Cómo está mi servidor Debian? | `debian_health` y `server_dashboard` |
| Muéstrame CPU y RAM de la última hora | `server_dashboard.history`, filtrado por fecha. Hasta 60 muestras con intervalo nominal de 90 s. Puede faltar parte de la hora. |
| ¿Quién está conectado a Minecraft? | `minecraft_server` cuando Paper y la telemetría RCON proporcionan nombres |
| Realiza un respaldo del mundo | `minecraft_admin_critical` con confirmación. Puede parar Paper temporalmente. |
| Comprueba si No-IP está funcionando | `noip_status`, con comprobación DNS si hay nombres configurados |
| Revisa el estado de Tailscale | `tailscale_status` |
| Pídele a Codex que revise este proyecto | `codex_task_start` con el proyecto y confirmación. Empieza en lectura. |
| Comprueba si hay actualizaciones de Debian | `debian_updates` consulta APT. Para el propio DSM usa `sudo dsm update --check` en consola. |

La disponibilidad depende de la instalación y los permisos. Consulta `server_info` para ver el catálogo activo. Una respuesta desconocida no acredita que un servicio esté sano.

## Actualización y recuperación

El [modo automático de GitHub](docs/OPERATIONS.md#distribución-y-actualización) permite instalar versiones revisadas con CI y SHA-256 sin administrar claves. Se activa con `github_auto = true` en el repositorio oficial. El canal clásico conserva la consulta diaria. `sudo dsm recover` trata una activación interrumpida y `sudo dsm rollback` recupera la versión o configuración anterior. Las instantáneas de DSM excluyen los mundos y las credenciales de otros servicios.

El [laboratorio de recuperación de Minecraft](tests/labs/minecraft-recovery/README.md) comprueba la coherencia de la evidencia con datos ficticios. No restaura mundos ni autoriza reinicios.

[Arquitectura](docs/INVENTORY.md) · [Cambios y límites](docs/CHANGELOG.md) · [Pruebas](docs/TEST_REPORT.md) · [Recuperación de OneDrive](docs/RECUPERACION-ONEDRIVE.md) · [Licencia MIT](LICENSE)
