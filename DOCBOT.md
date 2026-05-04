# Skill: DocBot — Documentación técnica automática

Esta skill enseña a Windsurf (Cascade) **cuándo y cómo** usar el servidor
MCP `docbot` para generar documentación técnica de código a varios
niveles (fragmento, archivo, carpeta o repositorio entero) en formato
**Markdown + Mermaid**.

## Cuándo activar esta skill

Usa el MCP `docbot` siempre que el usuario:

- Pida "documenta esta función / clase / módulo".
- Pida "documenta este archivo / carpeta / repo / proyecto".
- Pida "explícame qué hace este código" o "explícame la arquitectura".
- Pida un README para el proyecto o un nuevo módulo.
- Pida un diagrama (flowchart, classDiagram, sequenceDiagram, erDiagram,
  stateDiagram, graph TD…) de algo del código.
- Pida ver "mi uso" o "mis estadísticas" del bot.
- Vaya a hacer un commit/PR de código nuevo sin docstrings.

Si la petición es ambigua ("¿qué hace esto?") y hay código seleccionado o
visible en el editor, **prefiere los tools del MCP sobre responder con
conocimiento propio**: el output queda registrado en el log del equipo.

## Herramientas disponibles

| Herramienta | Cuándo usarla |
|---|---|
| `documentar_codigo(codigo, lenguaje)` | Una función / clase / snippet concreto. Genera docstrings + tabla de parámetros + ejemplos. |
| `explicar_codigo(codigo, nivel)` | Onboarding o entender código heredado. `nivel` ∈ {principiante, intermedio, avanzado}. |
| `documentar_archivo(ruta, contenido, lenguaje)` | Un fichero entero (≤ ~800 líneas). Devuelve Markdown con un diagrama Mermaid embebido. |
| `documentar_carpeta(nombre_carpeta, arbol, archivos_clave)` | Un módulo / carpeta coherente, máx ~10 archivos clave ya filtrados por Cascade. |
| `documentar_repo(nombre, descripcion, arbol, modulos_principales, lenguajes)` | Repo entero. Genera doc de proyecto con varios diagramas (arquitectura, datos, flujo). |
| `generar_diagrama_mermaid(tipo, descripcion, contexto_codigo)` | Cuando el usuario sólo quiere el diagrama suelto, sin la doc completa. |
| `generar_readme(descripcion, lenguaje)` | README rápido a partir de una descripción libre, sin árbol ni código. |
| `mis_estadisticas()` | Ver cuántas peticiones lleva el dev este mes. |

## Niveles de documentación

| Nivel | Qué prepara Cascade antes de llamar | Tool a usar | Output esperado |
|---|---|---|---|
| Fragmento | Selección o función/clase aislada | `documentar_codigo` / `explicar_codigo` | Docstrings + tabla de parámetros |
| Archivo | Lee el fichero íntegro con la herramienta de read | `documentar_archivo` | Markdown con 1 diagrama Mermaid |
| Carpeta | Genera árbol (`tree -L 2`) + lee 5-10 archivos clave | `documentar_carpeta` | Markdown con `graph TD` de dependencias |
| Repo | Árbol completo + descripción extraída de README/package.json | `documentar_repo` | Doc de proyecto con flowchart, erDiagram y sequenceDiagram |
| Sólo diagrama | Descripción + (opcional) código de contexto | `generar_diagrama_mermaid` | Bloque Mermaid puro |

## Plantilla Markdown obligatoria

Cuando ensambles o apliques la salida de cualquier tool de nivel
≥ archivo, respeta esta estructura:

- Un único `#` con el nombre del archivo / módulo / proyecto.
- Para repos: tabla de contenidos enlazada justo debajo del `#`.
- Secciones siempre en `##` (no saltes directamente a `###`).
- Bloques de código SIEMPRE con lenguaje (` ```python `, ` ```bash `…).
- **Al menos un bloque ` ```mermaid ` por documento** de nivel ≥ archivo.
- Los diagramas se incluyen *dentro* del documento, no como adjunto
  separado.

## Catálogo Mermaid (set extendido)

Elige el tipo de diagrama según lo que muestres:

| Tipo | Cuándo | Ejemplo de uso |
|---|---|---|
| `flowchart LR` / `flowchart TB` | Arquitectura, flujos de proceso, decisiones | Componentes de un sistema, pipeline de datos |
| `classDiagram` | Clases, herencia, métodos, relaciones OOP | Modelo de dominio, jerarquía de clases |
| `sequenceDiagram` | Llamadas entre servicios, protocolo, request/response | Flujo de login, MCP handshake |
| `erDiagram` | Modelo de BD, relaciones N:M, cardinalidades | Esquema SQL, entidades de dominio persistidas |
| `stateDiagram-v2` | Máquinas de estado, ciclo de vida | Estados de un pedido, lifecycle de un job |
| `graph TD` | Dependencias entre módulos, árbol de carpetas, grafos genéricos | Mapa de imports, jerarquía de archivos |

**Reglas Mermaid de obligado cumplimiento** (si las saltas, los
diagramas no renderizan):

- IDs de nodos sin espacios. Usa camelCase o snake_case (`userService`,
  `user_service`, no `User Service`).
- Labels con paréntesis, corchetes o ":" siempre entre comillas dobles:
  `A["Process (main)"]`, `B["Step 1: init"]`.
- Aristas con label especial entre comillas: `A -->|"O(1) lookup"| B`.
- Nunca uses `end`, `subgraph`, `graph` o `flowchart` como IDs.
- En subgraphs: `subgraph id [Label]` (id sin espacios + label entre `[]`).
- **No uses** `style`, `classDef`, `:::clase` ni colores explícitos
  (rompen el modo oscuro de Cursor / Windsurf).
- No uses `click` ni HTML entities (`&lt;`, `&gt;`, `&amp;`).
- En `sequenceDiagram` declara los participantes con `participant`.
- En `erDiagram` usa la cardinalidad: `A ||--o{ B : "label"`.

## Reglas de uso

1. **Pasa siempre el código completo** de la función o clase a
   `documentar_codigo`, no fragmentos parciales.
2. **Indica el lenguaje** explícitamente (`python`, `javascript`,
   `typescript`, `java`...) cuando lo pida el tool.
3. Cuando un tool devuelva docstrings dentro de un bloque de código,
   **aplícalos al fichero original** usando edit, no los pegues como
   texto en el chat.
4. Si recibes un error `API key inválida`, recuerda al usuario que debe
   registrarse en `https://<tu-servicio>.onrender.com/register`.
5. No envíes claves, secretos ni datos personales como argumento de las
   herramientas: el contenido se loguea en el servidor.
6. Para archivos > 800 líneas, **trocea** y llama a `documentar_codigo`
   por bloque, luego ensambla manualmente el Markdown final con la
   plantilla de la sección anterior.
7. Para carpetas, **filtra antes** de llamar al tool: ignora
   `node_modules`, `.venv`, `.git`, `dist`, `build`, snapshots de tests,
   binarios y fixtures grandes. Pasa máximo ~10 ficheros clave.
8. Para repos, genera el árbol con
   `tree -L 3 -I "node_modules|.venv|.git|dist|build"` (o equivalente
   por SO) y pásalo como string en el campo `arbol`.
9. **Siempre incluye al menos un diagrama Mermaid** en docs de nivel
   archivo o superior. Si la salida del tool no lo trae, llama a
   `generar_diagrama_mermaid` y pégalo.
10. Si el usuario pide "solo el diagrama", usa
    `generar_diagrama_mermaid` directamente: NO uses los tools de
    documentación completa (es más caro en tokens).

## Flujos ideales por nivel

### Decisión rápida

```mermaid
flowchart TD
    User["Usuario pide doc"] --> Decide{"Nivel?"}
    Decide -->|fragmento| T1["documentar_codigo"]
    Decide -->|archivo| T2["documentar_archivo"]
    Decide -->|carpeta| T3["documentar_carpeta"]
    Decide -->|repo| T4["documentar_repo"]
    Decide -->|"solo diagrama"| T5["generar_diagrama_mermaid"]
    T1 & T2 & T3 & T4 & T5 --> Apply["Cascade aplica/escribe<br/>Markdown + Mermaid"]
```

### Flujo "documenta esta función"

```
Usuario: "Documenta la clase UserRepository de users.py"

Cascade:
1. Lee users.py
2. Llama documentar_codigo(codigo=<clase>, lenguaje="python")
3. Recibe docstrings dentro de un bloque de código
4. Aplica los docstrings al fichero original con edit
5. Confirma al usuario qué se ha modificado
```

### Flujo "documenta este archivo"

```
Usuario: "Documenta server.py"

Cascade:
1. Lee server.py íntegro
2. Si > 800 líneas → trocea por secciones y usa documentar_codigo
3. Si ≤ 800 líneas → llama a:
     documentar_archivo(ruta="server.py",
                        contenido=<archivo>,
                        lenguaje="python")
4. Crea/actualiza docs/server.md con la respuesta tal cual
   (ya viene con su diagrama Mermaid)
5. Confirma al usuario el path del documento generado
```

### Flujo "documenta esta carpeta"

```
Usuario: "Documenta la carpeta src/auth"

Cascade:
1. Genera árbol: tree -L 2 src/auth
2. Filtra archivos relevantes (ignora tests masivos, fixtures…)
3. Lee 5-10 archivos clave y arma:
     archivos_clave = [
         {"ruta": "src/auth/jwt.py",     "contenido": "..."},
         {"ruta": "src/auth/service.py", "contenido": "..."},
         ...
     ]
4. Llama a:
     documentar_carpeta(nombre_carpeta="src/auth",
                        arbol=<tree>,
                        archivos_clave=<lista>)
5. Escribe el resultado en src/auth/README.md
6. Confirma al usuario el path
```

### Flujo "documenta este repo"

```
Usuario: "Documenta el proyecto entero con diagramas"

Cascade:
1. Lee README.md / package.json / pyproject.toml para extraer
   descripción y lenguajes principales
2. Genera árbol: tree -L 3 -I "node_modules|.venv|.git|dist|build"
3. Identifica 4-8 módulos principales (carpetas top-level relevantes)
4. Llama a:
     documentar_repo(nombre="MiProyecto",
                     descripcion="...",
                     arbol=<tree>,
                     modulos_principales=["src/api", "src/db", ...],
                     lenguajes=["python", "typescript"])
5. Escribe el resultado en docs/ARCHITECTURE.md (o reemplaza README.md
   si el usuario lo confirma)
6. Verifica que los 3 diagramas Mermaid renderizan; si alguno falla,
   regenera ese diagrama con generar_diagrama_mermaid y reemplázalo
7. Confirma al usuario
```

### Flujo "sólo el diagrama"

```
Usuario: "Hazme un sequenceDiagram del login"

Cascade:
1. Identifica los archivos relevantes (auth, login, session) y extrae
   el código si ayuda
2. Llama a:
     generar_diagrama_mermaid(
         tipo="sequenceDiagram",
         descripcion="Flujo de login con email+pwd contra /auth",
         contexto_codigo=<opcional>)
3. Pega el bloque Mermaid donde el usuario lo pidió (chat o archivo)
```
