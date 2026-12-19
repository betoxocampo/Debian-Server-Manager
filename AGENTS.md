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
