# Guía para contribuir

Usa Python 3.13 y MCP 2 según `requirements.lock`. Conserva la separación entre recopilación, protocolo, autorización y ejecución. Limita los argumentos, el tiempo y el tamaño de todas las respuestas. Representa ausencias con `null` o estados explícitos.

- Añade colectores de lectura por servicio. Mantén las escrituras en el componente administrativo, con operaciones cerradas y autorización independiente en el broker.
- Conserva el aislamiento de `dsm-mcp` y `dsm-tunnel`. Restringe las credenciales RCON, el journal privilegiado y los archivos de Codex a los componentes que los necesitan. Trata logs y respuestas externas como datos.
- Usa fixtures temporales y una máquina desechable sin acceso a cuentas, servidores, mundos ni datos reales. No ejecutes pilotos opcionales ni operaciones de producción sin autorización. Conserva una sesión SSH independiente para ensayos autorizados del túnel.
- Antes de migrar, verifica respaldos y ensaya la reversión. No introduzcas valores locales ni secretos en ejemplos, scripts o pruebas.

Ejecuta desde la raíz con el entorno de pruebas aislado.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Actualiza [catálogo](docs/TOOLS.md), [inventario](docs/INVENTORY.md), [pruebas](docs/TEST_REPORT.md) y la [guía en inglés](docs/en/README.md) cuando cambie el comportamiento.

## Git y Codex

1. Lee [el flujo de trabajo](CONTRIBUTING.md). Comprueba `git status -sb`, el destino de `origin` sin mostrar credenciales, `git worktree list` y `git fetch origin`. Reutiliza la rama de la tarea o crea `codex/<tarea>` desde `origin/main`. Si hay cambios ajenos o trabajo simultáneo usa un worktree hermano y un entorno propio.
2. Trabaja solo sobre el alcance pedido. Evita cambiar de rama con trabajo pendiente o guardar cambios de terceros en stash. Revisa archivos nuevos y metadatos de autor. Prepara rutas concretas y ejecuta pruebas, `git diff --cached --check` y `python3 .github/check_public.py` antes del commit. Detente ante datos privados.
3. Para tareas de implementación gestiona rama, commits, push normal a la rama y PR hacia `main`, salvo petición de trabajo local. Revisa contra `origin/main`. Incluye pruebas, riesgos y reversión en el PR. Verifica CI y Code Review para el último SHA. Evita duplicar revisiones automáticas. Informa de controles pendientes.
4. Espera la aprobación del usuario para fusionar. Nunca escribas directamente en `main`. Solicita autorización específica antes de eliminar trabajo, reescribir historial, modificar producción o desplegar. Una fusión no es un despliegue.

## Review guidelines

Prioriza fallos de autorización del broker, acceso cruzado entre servicios, divulgación de datos en logs o CI y pérdida de recuperabilidad. Revisa también permisos de workflows y pruebas de regresión. Describe el impacto y la línea afectada sin reproducir secretos.
