# agent-team

Motor híbrido y determinista de **orquestación de equipos de agentes** en Python 3.11+ (**cero dependencias externas**) + plantillas portables de roles, contratos y GitHub Actions.

Combina lo mejor de *"Workflow as Code"* y el aislamiento real con **`git worktree`**: tu directorio de trabajo principal nunca se toca mientras el equipo planifica, implementa en paralelo, verifica con comandos reales, escala automáticamente tras fallos y revisa con contexto fresco.

---

## Qué incluye

- **Arquitectura de 3 niveles optimizada en tokens (sin perder calidad):**
  - **Líder fijo (`lead`, modelo frontera):** recibe solo un árbol compacto agrupado por carpeta e historial recortado; si necesita leer archivos grandes delega primero en un **worker explorador barato (`scout`)** en solo lectura; nunca escribe código ni revisa diffs.
  - **Workers dinámicos (`worker`, modelo barato):** el líder crea tantos workers especializados en paralelo (`max_parallel = 6` por defecto, con `worker_role` y `scope_files` disjuntos) como convenga en `git worktree` aislados, dándoles varios intentos con verificación objetiva (`escalate_after = 3`).
  - **Revisor + Escalador fijo (`reviewer` + `escalator`, modelo intermedio):** revisa **una sola vez** el diff integrado final (`review_mode = "auto" | "final"`) tras compactar y filtrar lockfiles/minificados/ruido, usa re-revisión incremental sobre el diff mínimo tras ajustes, y rescata workers bloqueados sin gastar tokens del modelo frontera.
- **3 topologías configurables (presets):**
  1. **`lead-workers`**: `lead` frontera (con `scout` barato opcional) descompone en DAG dinámico -> `worker` baratos en paralelo en `git worktree` aislados -> verificación objetiva (`verify.commands`) -> escalado automático a `escalator` intermedio -> 1 revisión final integrada (`reviewer`) -> rama `agent-team/<run-id>/integration`.
  2. **`pipeline`**: flujo secuencial determinista `spec -> implement -> verify -> review` con bucle acotado de corrección y escalado.
  3. **`tournament`** (*best-of-N*): ejecuta varios candidatos/modelos en paralelo sobre el mismo objetivo en worktrees separados, corre la verificación en cada uno y un juez (`judge`) con contexto limpio elige la rama ganadora.
- **Agnóstico de proveedor (CLIs + APIs HTTP + Mock):**
  - **Adaptador `cli`**: presets para `antigravity` (`agy`), `claude`, `codex`, `opencode`, `aider` o cualquier comando headless personalizado.
  - **Adaptador `http`**: llamadas directas vía `urllib` (sin SDKs externos) a APIs compatibles con OpenAI (`openai`, `openrouter`, `ollama`, `gemini`) y API nativa de `anthropic`, incluyendo protocolo seguro de edición de archivos para roles `worker`/`escalator`.
  - **Adaptador `mock` (`--dry-run`)**: valida el flujo completo, DAG, worktrees y commits sin gastar tokens.
- **Plantillas portables (`agent-team init`)**: instala `.agent-team/team.toml`, roles editables en `.agent-team/roles/*.md`, esquema JSON de tareas, `AGENTS.md` y `.github/workflows/agent-team.yml` en cualquier repositorio.
- **Chat Web local (`agent-team ui`, cero dependencias extra):**
  - Interfaz limpia de **2 columnas** centrada en la conversación (barra lateral con estado en vivo de agentes/tareas y chat principal a ancho completo, con razonamiento, herramientas y tokens desplegables dentro de cada mensaje).
  - **Orquestación automática desde `#equipo`**: pide cualquier cambio, feature o arreglo en `#equipo` y el `lead` crea automáticamente el plan y lanza las tareas en paralelo en `git worktree` aislados; si solo preguntas o conversas responde en chat normal, y también soporta `@agente`, `@todos` y chats directos 1-a-1.
  - **Selector de modelos y cuentas estilo OpenBot**: panel oscuro de 2 columnas enfocado en **Antigravity (`agy`)** y **OpenCode** con rail vertical de cuentas (insignias `1`, `2`, `3` para multicuentas, punto ámbar si falta sesión y botón `+` para añadir perfiles aislados), buscador de modelos en vivo con botones radio y selector de **Esfuerzo** abajo (`Auto / Bajo / Medio / Alto / Extra alto / Máximo`). Los tres roles de **Equipo fijo** (**Líder**, **Revisor / Escalador** y **Plantilla workers**) comparten exactamente la misma barra superior con el menú de modelos, mientras **Workers dinámicos** muestra el contador y estado en tiempo real de cada worker creado por el líder.
  - **Cambio de proyecto sin reiniciar** desde la barra superior: proyectos recientes, repos hermanos y explorador de carpetas con detección de git / `team.toml`.
  - **Abrir desde GitHub sin configurar agentes**: si no existe un `team.toml` del proyecto ni uno global, el repo se abre y puedes consultar su estado. Elige un modelo para el Líder para habilitar el chat y las tareas. Esa primera selección se guarda solo en ese proyecto.
- **Estado persistente y reanudable (`resume`)**: cada ejecución guarda `run.json`, prompts exactos, salidas y diffs en `.agent-team/runs/<run-id>/`.

---

## Instalación

Requiere **Python 3.11+** y **Git** (y `gh` solo si quieres usar `--open-pr`).

```bash
# Opción 1: con uv (recomendado)
uv tool install git+https://github.com/jgongar10/agent-team.git

# Opción 2: desde clon local en modo editable
git clone https://github.com/jgongar10/agent-team.git
cd agent-team
pip install -e .
```

---

## Inicio rápido en cualquier proyecto

```bash
cd /ruta/a/tu/proyecto

# 1. Abre el menú interactivo paso a paso:
#    - Dentro de un proyecto Git: guarda en .agent-team/team.toml
agent-team setup
#    - O como perfil global reutilizable (~/.config/agent-team/team.toml):
agent-team setup --global
# (también funciona con `agent-team menu` o `agent-team init --interactive`)

# 2. O si prefieres generar la plantilla por defecto sin preguntas:
agent-team init

# 3. Prueba el flujo completo (DAG + git worktrees + integración) sin gastar tokens
agent-team run "Añadir módulo de utilidades" --dry-run

# 4. Ejecuta de verdad con tu configuración de .agent-team/team.toml
agent-team run "Implementar autenticación JWT con tests" --preset lead-workers

# 5. Inspecciona el estado y los commits generados en la rama de integración
agent-team status
git diff HEAD..agent-team/<run-id>/integration
```

---

## Configuración (`.agent-team/team.toml`)

Puedes mezclar libremente CLIs locales y APIs HTTP asignando cada rol al agente que prefieras:

```toml
[team]
preset = "lead-workers"   # "lead-workers" | "pipeline" | "tournament"
base_ref = "HEAD"
max_parallel = 3
max_attempts = 4
escalate_after = 2        # Intentos 1..2 -> worker; 3..4 -> escalator
review_enabled = true
auto_merge_integration = true

[verify]
commands = ["pytest -q"]
timeout_seconds = 300

[roles]
lead = "frontier_cli"
spec = "frontier_cli"
worker = "fast_cli"
escalator = "frontier_cli"
reviewer = "reviewer_api"
judge = "reviewer_api"

[tournament]
candidates = ["fast_cli", "frontier_cli"]

[agents.frontier_cli]
adapter = "cli"
preset = "claude"

[agents.fast_cli]
adapter = "cli"
preset = "codex"

[agents.reviewer_api]
adapter = "http"
preset = "openrouter"
model = "anthropic/claude-sonnet-4"
```

Consulta todos los presets incluidos ejecutando:

```bash
agent-team presets
```

---

## Cómo funciona el aislamiento y el escalado

```text
Tu repo (rama actual intacta)
 └── .agent-team/worktrees/<run-id>/
      ├── _integration/      (rama: agent-team/<run-id>/integration)
      ├── task-a/            (worker en paralelo) ──▶ verify ──▶ review ──▶ merge a _integration
      ├── task-b/            (worker en paralelo) ──▶ verify falla x2
      │                                                 └──▶ escalator (modelo frontera + diff + log)
      │                                                       └──▶ verify OK ──▶ review ──▶ merge
      └── task-c/            (depends_on: [task-a, task-b], nace ya sobre _integration actualizado)
```

- Si dos tareas en paralelo producen un conflicto al fusionarse en `_integration`, el motor aborta el merge limpiamente, actualiza el worktree de la tarea a la última integración y pasa el conflicto exacto al siguiente intento/escalado.
- Si una ejecución se interrumpe, ejecuta `agent-team resume <run-id>` para continuar solo las tareas pendientes.

---

## Comandos del CLI

| Comando | Descripción |
| :--- | :--- |
| `agent-team setup` / `menu` | Menú rápido de 4 pasos con selector de modelos en vivo (+ `--global` y menú avanzado opcional) |
| `agent-team init [ruta]` | Inicializa `.agent-team/team.toml`, roles, `AGENTS.md` y GitHub Action (`-i` abre el menú) |
| `agent-team doctor` | Verifica `git`, `gh`, configuración, binarios CLI y variables de entorno |
| `agent-team ui` / `web` | Abre el chat Web local con `#equipo` (worktrees automáticos), chats 1-a-1, estados en vivo y diff/merge |
| `agent-team tui` | Abre la versión de terminal conectada al mismo servidor, historial y cola. |
| `agent-team run "<objetivo>"` | Lanza una ejecución (`--preset`, `--dry-run`, `--max-parallel`, `--no-review`, `--open-pr`, `--cleanup`) |
| `agent-team resume <run-id>` | Reanuda una ejecución interrumpida o parcialmente completada |
| `agent-team status [run-id]` | Muestra resumen, estado por tarea, intentos, escalados y rama |
| `agent-team list` | Lista todas las ejecuciones guardadas en el repositorio |
| `agent-team cleanup <run-id>` | Elimina los worktrees temporales (`--delete-branches` borra también las ramas) |
| `agent-team presets` | Lista los presets de orquestación, CLI y HTTP disponibles |

---

## Ejecución asíncrona en GitHub Actions

Al ejecutar `agent-team init` se crea `.github/workflows/agent-team.yml`. Permite:
- Disparar el equipo etiquetando un Issue con **`agent-team`**.
- Lanzar ejecuciones manuales desde la pestaña **Actions** (`workflow_dispatch`) eligiendo `goal`, `preset` y `dry_run`.
- Abrir automáticamente un **Draft PR** con la tabla de tareas, intentos y verificación sin tocar nunca `main` directamente.

Configura en los *Secrets* del repositorio destino las claves que uses (`OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) y, mientras este repo sea privado, un PAT de solo lectura en `AGENT_TEAM_REPO_TOKEN`.

---

## Desarrollo y tests

```bash
python3 -m unittest discover -s tests -v
```


### Chat en terminal

Con el servidor local de Agent Team iniciado, ejecuta:

```bash
agent-team tui
```

Si aún no hay servidor, inicia `agent-team ui --repo . --no-open` en otra terminal.
Para usar otro puerto, indica el mismo `--port` en ambos comandos. Con
`agent-team tui --check` puedes confirmar la conexión sin abrir la interfaz.

- **Tab / Mayús+Tab** o clic en un canal: cambia entre el equipo y los chats de agentes.
- **Enter** envía. **Ctrl+O** añade una línea sin enviar. Las flechas, Inicio, Fin y Supr editan el borrador.
  El texto pegado de varias líneas no se envía hasta que pulses Enter.
- **F2 / Ctrl+D** detiene el canal actual sin vaciar la cola. **F4** abre la cola; selecciona
  un mensaje y pulsa Supr para retirarlo con confirmación.
- **F3** muestra las ejecuciones, **F5** abre el diff y **F6** permite reintentar un fallo
  desde la lista de ejecuciones, con confirmación y sin fusionar ni publicar.
- **/find texto** busca en el historial disponible del canal; **/find** limpia el filtro.
  **RePág / AvPág** recorre el historial.
- **/run descripción** lanza explícitamente una tarea del equipo en worktrees,
  sin fusionar ni publicar cambios automáticamente. El chat normal del equipo no lanza tareas.
- **F1** muestra la ayuda, **Esc** vuelve al chat desde un panel y **F10** cierra solo la interfaz.
- Si se corta la conexión, el borrador se mantiene mientras la terminal siga abierta
  y el cliente no reenvía mensajes por su cuenta. Si quedó un envío sin confirmar,
  revisa el historial antes de pulsar **Ctrl+U** para desbloquearlo.

Las respuestas aparecen en directo cuando el adaptador emite texto incremental;
cuando no lo hace, se muestra su estado y la respuesta completa al terminar.

El cliente usa el servidor local y su configuración existente. No instala ni sustituye Magna.
