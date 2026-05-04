"""
DocBot MCP Server
==================
Servidor MCP que genera documentación técnica de código usando Claude.

Funcionalidades:
- Registro de usuarios por email + generación de API keys
- Autenticación por header Authorization: Bearer <api_key>
- Log de todas las peticiones (quién, cuándo, qué, cuánto duró)
- Herramientas MCP: documentar_codigo, explicar_codigo, generar_readme

Despliegue: Render.com (free tier) con Streamable HTTP transport.
"""

import os
import secrets
import sqlite3
import time
import logging
import contextvars
from datetime import datetime
from contextlib import contextmanager
from typing import Optional

import anthropic
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, EmailStr
from starlette.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

# ============================================================
# CONFIGURACIÓN
# ============================================================

# La DB se guarda en /tmp en Render free tier (filesystem efímero,
# pero suficiente para el workshop). En producción usar Postgres.
DB_PATH = os.getenv("DB_PATH", "/tmp/docbot.db")

# Modelo de Claude a usar para generar documentación
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")

# La ANTHROPIC_API_KEY se inyecta como variable de entorno en Render
anthropic_client = anthropic.Anthropic()

# Logger básico (Render captura stdout automáticamente)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("docbot")

# ContextVar poblado por AuthCaptureMiddleware antes de que la request entre
# en la subapp del MCP. Lo usamos como fuente fiable del header Authorization
# porque get_http_headers() de FastMCP no lo expone de forma consistente en
# todas las versiones bajo Streamable HTTP.
_current_auth: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_auth", default=""
)


# ============================================================
# BASE DE DATOS (SQLite simple, sin dependencias externas)
# ============================================================

@contextmanager
def db():
    """Context manager para conexión SQLite."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Crea las tablas si no existen."""
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS usuarios (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                email        TEXT UNIQUE NOT NULL,
                api_key      TEXT UNIQUE NOT NULL,
                created_at   TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS peticiones (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_email      TEXT NOT NULL,
                tool_name       TEXT NOT NULL,
                input_preview   TEXT,
                output_preview  TEXT,
                tokens_input    INTEGER,
                tokens_output   INTEGER,
                duration_ms     INTEGER,
                status          TEXT,
                error_message   TEXT,
                created_at      TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_peticiones_email
                ON peticiones(user_email);
            CREATE INDEX IF NOT EXISTS idx_peticiones_fecha
                ON peticiones(created_at);
        """)
    log.info(f"DB inicializada en {DB_PATH}")


def crear_usuario(email: str) -> str:
    """Registra un nuevo usuario y devuelve su API key."""
    api_key = "dbk_" + secrets.token_urlsafe(32)
    with db() as conn:
        try:
            conn.execute(
                "INSERT INTO usuarios (email, api_key, created_at) VALUES (?, ?, ?)",
                (email.lower(), api_key, datetime.utcnow().isoformat()),
            )
        except sqlite3.IntegrityError:
            # Ya existe -> devolvemos la key existente
            row = conn.execute(
                "SELECT api_key FROM usuarios WHERE email = ?", (email.lower(),)
            ).fetchone()
            return row["api_key"]
    return api_key


def validar_api_key(api_key: str) -> Optional[str]:
    """Devuelve el email si la API key es válida, None si no."""
    if not api_key:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT email FROM usuarios WHERE api_key = ?", (api_key,)
        ).fetchone()
        return row["email"] if row else None


def registrar_peticion(
    email: str,
    tool_name: str,
    input_preview: str,
    output_preview: str,
    tokens_input: int,
    tokens_output: int,
    duration_ms: int,
    status: str,
    error_message: str = "",
):
    """Guarda un log de la petición."""
    with db() as conn:
        conn.execute(
            """INSERT INTO peticiones
               (user_email, tool_name, input_preview, output_preview,
                tokens_input, tokens_output, duration_ms, status,
                error_message, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                email,
                tool_name,
                input_preview[:500],   # Solo guardamos preview
                output_preview[:500],
                tokens_input,
                tokens_output,
                duration_ms,
                status,
                error_message,
                datetime.utcnow().isoformat(),
            ),
        )


# ============================================================
# AUTENTICACIÓN MCP
# ============================================================

def get_authenticated_email() -> str:
    """
    Lee el header Authorization de la request HTTP en curso
    y devuelve el email del usuario. Lanza excepción si no es válido.

    Fuente preferida: ContextVar `_current_auth` poblado por
    AuthCaptureMiddleware. Fallback: get_http_headers() de FastMCP por si
    futuras versiones lo exponen correctamente.
    """
    auth = _current_auth.get("")
    fuente = "middleware"

    if not auth:
        try:
            headers = get_http_headers()
            auth = (
                headers.get("authorization", "")
                or headers.get("Authorization", "")
            )
            fuente = "get_http_headers"
            if not auth:
                log.warning(
                    f"[AUTH] Sin Authorization. Headers vistos: {list(headers.keys())}"
                )
        except Exception as e:
            log.warning(f"[AUTH] get_http_headers fallo: {e}")

    if not auth.lower().startswith("bearer "):
        raise PermissionError(
            "Falta header 'Authorization: Bearer <api_key>'. "
            "Regístrate en /register para obtener una API key."
        )

    api_key = auth.split(" ", 1)[1].strip()
    email = validar_api_key(api_key)

    if not email:
        raise PermissionError("API key inválida o no registrada.")

    log.info(f"[AUTH] OK email={email} via={fuente}")
    return email


# ============================================================
# MCP SERVER + TOOLS
# ============================================================

mcp = FastMCP(
    name="docbot",
    instructions=(
        "Servidor que genera documentación técnica de código Python/JS/TS. "
        "Antes de usarlo, el desarrollador debe registrarse con su email "
        "en el endpoint /register para obtener una API key."
    ),
)


def _llamar_claude(prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
    """Llama a Claude y devuelve (texto, tokens_in, tokens_out)."""
    msg = anthropic_client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    texto = msg.content[0].text
    return texto, msg.usage.input_tokens, msg.usage.output_tokens


@mcp.tool
def documentar_codigo(codigo: str, lenguaje: str = "python") -> str:
    """
    Genera documentación técnica detallada de un fragmento de código.
    Incluye: descripción general, parámetros, valor de retorno, ejemplos
    de uso y posibles excepciones. Devuelve docstrings y comentarios
    listos para pegar en el código.

    Args:
        codigo: El código fuente a documentar.
        lenguaje: Lenguaje del código (python, javascript, typescript...).
    """
    email = get_authenticated_email()
    inicio = time.time()

    prompt = f"""Eres un experto en documentación técnica de código. Tu trabajo es
analizar el siguiente código en {lenguaje} y generar documentación profesional.

Devuelve la documentación en este formato:

## Descripción general
(2-3 frases sobre qué hace el código)

## Documentación lista para pegar
(Devuelve el código original con docstrings/JSDoc añadidos en el formato
estándar del lenguaje, dentro de un bloque de código markdown)

## Parámetros
(Tabla markdown con nombre, tipo, descripción)

## Valor de retorno
(Tipo y descripción)

## Excepciones / errores posibles
(Listado)

## Ejemplo de uso
(Bloque de código)

CÓDIGO A DOCUMENTAR:
```{lenguaje}
{codigo}
```
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=3000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_codigo", codigo, respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_codigo", codigo, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def explicar_codigo(codigo: str, nivel: str = "intermedio") -> str:
    """
    Explica qué hace un fragmento de código en lenguaje natural.
    Útil para onboarding o para entender código heredado.

    Args:
        codigo: El código a explicar.
        nivel: 'principiante', 'intermedio' o 'avanzado'.
    """
    email = get_authenticated_email()
    inicio = time.time()

    prompt = f"""Explica el siguiente código a un desarrollador de nivel {nivel}.
Sé claro, usa analogías si ayuda, e identifica las decisiones de diseño
importantes. Si detectas algún antipatrón o bug potencial, menciónalo
al final en una sección "⚠️ Observaciones".

CÓDIGO:
```
{codigo}
```
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=2000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "explicar_codigo", codigo, respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "explicar_codigo", codigo, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def generar_readme(
    descripcion_proyecto: str,
    lenguaje: str = "python",
    incluir_instalacion: bool = True,
) -> str:
    """
    Genera un README.md profesional para un proyecto a partir
    de una descripción breve.

    Args:
        descripcion_proyecto: Qué hace el proyecto, para qué sirve.
        lenguaje: Lenguaje principal (python, javascript, etc.).
        incluir_instalacion: Si añadir sección de instalación estándar.
    """
    email = get_authenticated_email()
    inicio = time.time()

    secciones_extra = ""
    if incluir_instalacion:
        secciones_extra = "Incluye sección de Instalación con comandos estándar de " + lenguaje + "."

    prompt = f"""Genera un README.md profesional en español, en formato Markdown,
para un proyecto descrito así:

DESCRIPCIÓN:
{descripcion_proyecto}

LENGUAJE PRINCIPAL: {lenguaje}

Estructura mínima esperada:
- Título y badge sugerido
- Descripción
- Características principales (lista)
- Requisitos
- {secciones_extra}
- Uso (con ejemplo de código)
- Estructura del proyecto
- Contribuir
- Licencia (MIT por defecto)

Devuelve SOLO el contenido del README, sin texto introductorio.
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=3000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "generar_readme", descripcion_proyecto, respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "generar_readme", descripcion_proyecto, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def documentar_archivo(
    ruta: str,
    contenido: str,
    lenguaje: str = "auto",
) -> str:
    """
    Documenta un archivo entero en formato Markdown con un diagrama
    Mermaid embebido. Pensado para ficheros de hasta ~800 líneas; para
    archivos más grandes, trocear y usar `documentar_codigo` por bloque.

    Args:
        ruta: Ruta relativa del archivo (se usa como título).
        contenido: Texto íntegro del archivo.
        lenguaje: Lenguaje del archivo o "auto" para inferir por extensión.
    """
    email = get_authenticated_email()
    inicio = time.time()

    lang_tag = "" if lenguaje == "auto" else lenguaje

    prompt = f"""Eres un experto en documentación técnica. Genera la
documentación profesional del siguiente archivo en formato Markdown.
Estructura OBLIGATORIA (no añadas secciones extra ni texto introductorio):

# {ruta}

(Resumen en 2-3 frases sobre qué hace este archivo y su responsabilidad.)

## API pública
(Tabla Markdown con columnas: Símbolo | Firma | Propósito. Sólo
funciones, clases y constantes públicas — las que no empiecen por `_`.)

## Diagrama
(EXACTAMENTE UN bloque ```mermaid ... ``` que represente la estructura
del archivo. Elige el tipo según el contenido:
 - Si hay clases con métodos o herencia → `classDiagram`.
 - Si es un script con flujo lógico claro → `flowchart TD`.
 - Si interactúa con servicios externos / DB / API → `sequenceDiagram`.
Reglas Mermaid estrictas: IDs sin espacios (camelCase o snake_case),
labels con paréntesis, corchetes o ":" entre comillas dobles, no uses
`end` como ID, no incluyas `style` ni colores explícitos.)

## Dependencias
(Lista breve de imports relevantes con una frase explicando para qué se
usan. Omite imports estándar triviales.)

## Notas y riesgos
(Antipatrones, TODOs visibles, side effects, condiciones de carrera o
cualquier cosa que un nuevo dev debería saber. Si no detectas nada,
escribe "Ninguna detectada".)

ARCHIVO ({lenguaje}):
```{lang_tag}
{contenido}
```
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=3000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_archivo",
            f"{ruta} ({len(contenido)} chars)", respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_archivo", ruta, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def documentar_carpeta(
    nombre_carpeta: str,
    arbol: str,
    archivos_clave: list[dict],
) -> str:
    """
    Documenta un módulo / carpeta en Markdown con diagrama de
    dependencias en Mermaid (`graph TD`).

    Args:
        nombre_carpeta: Ruta relativa de la carpeta.
        arbol: Salida en texto plano de un comando tipo `tree` mostrando
            la estructura interna (≤ 3 niveles recomendado).
        archivos_clave: Lista de dicts `{"ruta": str, "contenido": str}`
            con SOLO los ficheros relevantes ya pre-filtrados por el
            cliente. Limita a ~10 ficheros para no saturar tokens.
    """
    email = get_authenticated_email()
    inicio = time.time()

    bloques = "\n\n".join(
        f"### {a.get('ruta', '?')}\n```\n{a.get('contenido', '')}\n```"
        for a in archivos_clave
    )

    prompt = f"""Eres un experto en documentación técnica. Genera la
documentación de la siguiente CARPETA en Markdown. Estructura
OBLIGATORIA (sin texto introductorio):

# {nombre_carpeta}

## Propósito
(2-3 frases sobre la responsabilidad de la carpeta dentro del sistema.)

## Estructura
```
{arbol}
```

## Mapa de dependencias
(EXACTAMENTE UN bloque ```mermaid``` con `graph TD` mostrando qué
ficheros importan/usan a cuáles. Usa los nombres de los archivos como
nodos. Reglas Mermaid: IDs sin espacios, labels con paréntesis entre
comillas dobles, sin `style` ni colores.)

## Ficheros
(Una subsección `### <ruta>` por archivo clave con: 1 frase de
propósito y la lista de símbolos públicos.)

## Cómo encajan entre sí
(Párrafo breve sobre el flujo principal: por dónde entra una llamada y
qué piezas toca, en orden.)

ÁRBOL DE LA CARPETA:
{arbol}

ARCHIVOS CLAVE:
{bloques}
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=4000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_carpeta",
            f"{nombre_carpeta} ({len(archivos_clave)} archivos)",
            respuesta, tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_carpeta", nombre_carpeta, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def documentar_repo(
    nombre: str,
    descripcion: str,
    arbol: str,
    modulos_principales: Optional[list[str]] = None,
    lenguajes: Optional[list[str]] = None,
) -> str:
    """
    Genera documentación completa de un repositorio en Markdown con
    varios diagramas Mermaid (arquitectura, modelo de datos, flujo
    principal end-to-end).

    Args:
        nombre: Nombre del proyecto.
        descripcion: 1-3 frases sobre qué resuelve y para quién.
        arbol: Salida tipo `tree -L 3 -I "node_modules|.venv|.git"`.
        modulos_principales: Lista de carpetas o ficheros clave (opcional).
        lenguajes: Lenguajes principales detectados (opcional).
    """
    email = get_authenticated_email()
    inicio = time.time()

    mods = ", ".join(modulos_principales or []) or "(no especificados)"
    langs = ", ".join(lenguajes or []) or "(no especificados)"

    prompt = f"""Eres un arquitecto de software documentando un proyecto.
Genera un documento técnico COMPLETO en Markdown con la siguiente
estructura OBLIGATORIA (sin texto introductorio):

# {nombre}

> {descripcion}

## Tabla de contenidos
(Lista enlazada a las secciones siguientes.)

## Qué resuelve
(Problema, usuarios objetivo, valor diferencial.)

## Arquitectura
(Bloque ```mermaid``` con `flowchart LR` o `flowchart TB` mostrando los
componentes principales y sus relaciones de alto nivel.)

## Modelo de datos
(Si hay BD/entidades: bloque ```mermaid``` con `erDiagram`. Si no, con
`classDiagram` de las entidades de dominio. Si no aplica, escribe
"No aplica" sin diagrama.)

## Flujo principal
(Bloque ```mermaid``` con `sequenceDiagram` mostrando UNA petición
end-to-end representativa, desde el actor inicial hasta la respuesta.)

## Mapa de módulos
(Tabla Markdown: Módulo | Responsabilidad | Tecnología principal.)

## Cómo correr en local
(Comandos típicos de instalación + arranque, en bloques de código con
lenguaje `bash`. Si no hay info concreta, da los comandos estándar para
los lenguajes indicados.)

## Despliegue
(Resumen del flujo de deploy si se infiere; si no, "Ver render.yaml /
Dockerfile / etc.")

## Glosario
(Lista de 4-8 términos del dominio del proyecto.)

Reglas Mermaid en TODOS los diagramas: IDs sin espacios, labels con
paréntesis o ":" entre comillas dobles, no usar `end` como ID, sin
`style` ni colores explícitos, sin HTML entities.

DATOS DEL PROYECTO:
- Lenguajes: {langs}
- Módulos principales: {mods}
- Árbol del proyecto:
```
{arbol}
```
"""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=4000)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_repo", nombre, respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "documentar_repo", nombre, "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def generar_diagrama_mermaid(
    tipo: str,
    descripcion: str,
    contexto_codigo: str = "",
) -> str:
    """
    Devuelve UN bloque Mermaid listo para pegar.

    Args:
        tipo: Uno de {flowchart, classDiagram, sequenceDiagram,
            erDiagram, stateDiagram, graph}.
        descripcion: Qué se quiere visualizar (actores, pasos, entidades...).
        contexto_codigo: Opcional; código fuente para guiar al modelo.
    """
    email = get_authenticated_email()
    inicio = time.time()

    tipos_validos = {
        "flowchart", "classDiagram", "sequenceDiagram",
        "erDiagram", "stateDiagram", "graph",
    }
    if tipo not in tipos_validos:
        raise ValueError(
            f"tipo='{tipo}' no válido. Usa uno de: {sorted(tipos_validos)}."
        )

    extra = (
        f"\n\nCONTEXTO DE CÓDIGO:\n```\n{contexto_codigo}\n```"
        if contexto_codigo else ""
    )

    prompt = f"""Genera EXCLUSIVAMENTE un bloque Mermaid de tipo `{tipo}`
que represente lo siguiente:

{descripcion}{extra}

Reglas estrictas (críticas para que el diagrama renderice):
- IDs de nodos sin espacios: usa camelCase o snake_case.
- Labels con paréntesis, corchetes o ":" SIEMPRE entre comillas dobles.
  Ej: `A["Process (main)"]`, `B["Step 1: Init"]`.
- Aristas con label especial: `A -->|"O(1) lookup"| B`.
- No uses `end`, `subgraph`, `graph` o `flowchart` como IDs de nodos.
- En subgraphs usa `subgraph id [Label]`.
- NO uses `style`, `classDef` ni colores explícitos.
- NO uses `click`, ni HTML entities (&lt; &gt; &amp;).
- En `sequenceDiagram`, declara los participantes con `participant`.
- En `erDiagram`, sintaxis `ENTITY ||--o{{ OTHER : "label"`.

Devuelve SOLO el bloque ```mermaid ... ``` sin texto adicional, sin
introducción ni explicación posterior."""
    try:
        respuesta, tin, tout = _llamar_claude(prompt, max_tokens=1500)
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "generar_diagrama_mermaid",
            f"{tipo}: {descripcion[:100]}", respuesta,
            tin, tout, duracion, "ok",
        )
        return respuesta
    except Exception as e:
        duracion = int((time.time() - inicio) * 1000)
        registrar_peticion(
            email, "generar_diagrama_mermaid",
            f"{tipo}: {descripcion}", "",
            0, 0, duracion, "error", str(e),
        )
        raise


@mcp.tool
def mis_estadisticas() -> str:
    """
    Devuelve estadísticas de uso del usuario autenticado:
    total de peticiones, tokens consumidos, herramientas más usadas.
    """
    email = get_authenticated_email()
    with db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n, "
            "       COALESCE(SUM(tokens_input), 0)  AS tin, "
            "       COALESCE(SUM(tokens_output), 0) AS tout "
            "FROM peticiones WHERE user_email = ?",
            (email,),
        ).fetchone()

        por_tool = conn.execute(
            "SELECT tool_name, COUNT(*) AS n FROM peticiones "
            "WHERE user_email = ? GROUP BY tool_name ORDER BY n DESC",
            (email,),
        ).fetchall()

    lineas = [
        f"📊 Estadísticas para {email}",
        f"Total de peticiones: {total['n']}",
        f"Tokens de entrada:  {total['tin']:,}",
        f"Tokens de salida:   {total['tout']:,}",
        "",
        "Por herramienta:",
    ]
    for row in por_tool:
        lineas.append(f"  - {row['tool_name']}: {row['n']}")

    return "\n".join(lineas)


# ============================================================
# ENDPOINTS HTTP "EXTRA" (registro y admin)
# ============================================================
# Montamos el MCP sobre una app FastAPI para añadir endpoints
# REST clásicos: registro de email, dashboard de logs, healthcheck.

class RegistroRequest(BaseModel):
    email: EmailStr


def crear_app() -> FastAPI:
    init_db()

    # FastMCP expone una app ASGI con su propio lifespan que arranca el
    # StreamableHTTPSessionManager. CRÍTICO: hay que pasar ese lifespan a
    # FastAPI, si no las peticiones a /mcp/ revientan con
    # "Task group is not initialized" y el MCP sale en rojo.
    mcp_app = mcp.http_app(path="/mcp")

    app = FastAPI(
        title="DocBot MCP",
        version="1.0.0",
        lifespan=mcp_app.lifespan,
    )

    # Middleware que captura el header Authorization en _current_auth ANTES
    # de que la request entre en la subapp del MCP. Workaround a la
    # propagacion inconsistente de get_http_headers() en FastMCP 2.x con
    # Streamable HTTP. Se registra a nivel de la app raiz para que cubra
    # tambien /mcp/ una vez montado mas abajo.
    class AuthCaptureMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            auth = (
                request.headers.get("authorization", "")
                or request.headers.get("Authorization", "")
            )
            token = _current_auth.set(auth)
            try:
                return await call_next(request)
            finally:
                _current_auth.reset(token)

    app.add_middleware(AuthCaptureMiddleware)

    @app.get("/")
    def root():
        return {
            "service": "DocBot MCP",
            "endpoints": {
                "mcp":       "/mcp/   (Streamable HTTP)",
                "register":  "POST /register {email}",
                "health":    "/health",
                "logs":      "GET /logs?api_key=...&limit=20",
            },
        }

    @app.get("/health")
    def health():
        return {"status": "ok", "ts": datetime.utcnow().isoformat()}

    @app.post("/register")
    def register(body: RegistroRequest):
        """Registra un email y devuelve la API key (idempotente)."""
        api_key = crear_usuario(body.email)
        log.info(f"Registro: {body.email}")
        return {
            "email": body.email,
            "api_key": api_key,
            "uso": (
                "Configura este header en Windsurf: "
                f"Authorization: Bearer {api_key}"
            ),
        }

    @app.get("/logs")
    def logs(api_key: str, limit: int = 20):
        """Permite al usuario ver sus últimas peticiones."""
        email = validar_api_key(api_key)
        if not email:
            raise HTTPException(401, "API key inválida")
        with db() as conn:
            rows = conn.execute(
                """SELECT created_at, tool_name, status, duration_ms,
                          tokens_input, tokens_output, input_preview
                   FROM peticiones
                   WHERE user_email = ?
                   ORDER BY id DESC LIMIT ?""",
                (email, min(limit, 100)),
            ).fetchall()
        return {"email": email, "logs": [dict(r) for r in rows]}

    # Montamos el MCP server en /mcp (misma instancia cuyo lifespan
    # acabamos de pasar a FastAPI: tiene que ser el MISMO objeto).
    app.mount("/", mcp_app)

    return app


app = crear_app()


# ============================================================
# ENTRYPOINT (Render usa: gunicorn / uvicorn)
# ============================================================

if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
