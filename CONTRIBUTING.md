# Desarrollo con Git y Codex

## Una tarea por rama

Desde un chat en el proyecto pide «Implementa el cambio en una rama nueva, compruébalo y abre el PR». Para tareas simultáneas elige Worktree en el nuevo chat o usa estos comandos con un nombre libre.

```sh
git status -sb
git worktree list
git fetch origin
git worktree add --no-track -b codex/mi-tarea ../dsm-mi-tarea origin/main
cd ../dsm-mi-tarea
```

Si el chat ya está en su rama, continúa allí. Con el árbol limpio y sin otro chat basta con `git switch --no-track -c codex/mi-tarea origin/main`. Cada worktree tiene sus archivos y entorno. Comparte referencias y remotos. No copies configuración de producción. Comprueba en privado la identidad de Git antes del primer commit. Usa un correo de privacidad de GitHub o una identidad de contribución autorizada.

## Verificación y PR

1. Tras cambiar archivos de ejecución, actualiza el inventario con `python3 -IB .github/runtime.py` e incluye `.github/runtime.json` en la revisión. En una máquina desechable prepara Python 3.13 y ejecuta [las pruebas aisladas](docs/TEST_REPORT.md#repetir-en-una-máquina-de-laboratorio). Para cambios del instalador ensaya también la reversión en el laboratorio.
2. Revisa `git status --short`, `git diff` y los archivos nuevos. Añade rutas concretas con `git add -- ruta`. Comprueba `git diff --cached`, `git diff --cached --check` y `python3 .github/check_public.py`. Este último lee el índice, incluidos documentos y workflows. Los patrones no cubren todos los datos privados. Una CI posterior al push llega tarde para prevenir una filtración.
3. Haz el commit y revisa `git diff origin/main...HEAD`. En Codex usa `/review` con la rama principal como base. Comprueba el destino, sube con `git push -u origin HEAD` y abre un PR a `main` desde Codex o GitHub.
4. La CI ejecuta **DSM checks** en cada PR y tras integrar. Verifica la revisión del último commit. Si falta, comenta `@codex review` una vez. Corrige en la misma rama mediante commits adicionales. Si aparecen secretos, detén la publicación, avisa en privado y revoca o rota la credencial expuesta antes de coordinar la limpieza.
5. Revisa Files changed, Checks y conversaciones. El propietario puede autorizar «Fusiona el PR revisado si sigue en el mismo SHA y está verde». Usa Squash and merge. Si cambia el SHA, revisa de nuevo. Actualiza una copia limpia de main con `git pull --ff-only`. Conserva las ramas y worktrees con tareas pendientes.

## Configuración del repositorio

- En [Code Review](https://chatgpt.com/settings/code-review) selecciona el repositorio conectado y activa la revisión automática para todos los PR. [Guía de Codex](https://learn.chatgpt.com/docs/third-party/github). La revisión ayuda a decidir y puede no producir comentarios.
- En GitHub protege `main` tras la primera ejecución correcta. Exige PR, conversaciones resueltas, rama actualizada y el check **DSM checks** de GitHub Actions. Aplica la regla a administradores y bloquea eliminación y force push. Con un solo mantenedor usa cero aprobaciones externas obligatorias. La autorización humana de fusión se da en el chat o al fusionar. Con dos mantenedores se puede exigir una aprobación independiente.
- Usa ejecutores alojados por GitHub con permisos de lectura y sin secretos del servidor. Evita ejecutar código de PR en el servidor. No habilites despliegue al fusionar.

## Revertir y desplegar

Para retirar un cambio integrado por squash crea otra rama desde `origin/main`, usa `git revert SHA_DEL_SQUASH` y repite pruebas y PR. Conserva el historial publicado. Si solo falla un PR sin integrar, corrígelo en su rama.

Un despliegue requiere otra autorización, versión identificada, copia verificada y reversión ensayada. Sigue [operaciones](docs/OPERATIONS.md) y [migración](docs/MIGRATION.md). Verifica el canal elegido. El modo GitHub exige rama protegida, commit verificado, revisión de su árbol, CI en ambos commits e inventario SHA-256. El canal clásico exige firma y manifiesto. No uses el ZIP del PR como actualización. Tras una intervención autorizada comprueba `sudo dsm doctor` y `sudo dsm status`. Para una transacción interrumpida considera `sudo dsm recover` y para una versión ya activada `sudo dsm rollback`, previa autorización. Los datos de servicios externos requieren respaldos propios.
