# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Interfaz de linea de comandos para administrar Cacao Accounting.

La herramienta ``cacaoctl`` es la interfaz oficial de administración del sistema,
oculta la implementación interna basada en Flask y organiza los comandos por
áreas (base de datos, servidor, desarrollo y sistema) siguiendo el estilo de
herramientas modernas como Git, Docker o Poetry.
"""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# --------------------------------------------------------------------------------------
import os
import sys

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
import click
from sqlalchemy.exc import SQLAlchemyError

# ---------------------------------------------------------------------------------------
# Recursos locales
# --------------------------------------------------------------------------------------
from cacao_accounting.logs import log
from cacao_accounting.config import env_bool
from cacao_accounting.version import APPNAME, VERSION

from cacao_accounting.i18n import _

# <---------------------------------------------------------------------------------------------> #
# Constantes de presentación.
NOMBRE_PROGRAMA = "cacaoctl"
COLOR_EXITO = "green"
COLOR_ADVERTENCIA = "yellow"
COLOR_ERROR = "red"
COLOR_INFO = "cyan"
COLOR_TITULO = "bright_magenta"


class CacaoGroup(click.Group):
    """Grupo de comandos que organiza la ayuda por categorías."""

    ORDEN_GRUPOS = ["Database", "Server", "Development", "System"]

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """Muestra los comandos agrupados bajo encabezados por categoría."""
        comandos = []
        for nombre in self.list_commands(ctx):
            cmd = self.get_command(ctx, nombre)
            if cmd is None or getattr(cmd, "hidden", False):
                continue
            comandos.append((nombre, cmd))

        if not comandos:
            return

        agrupados: dict[str | None, list[tuple[str, click.Command]]] = {}
        for nombre, cmd in comandos:
            grupo = getattr(cmd, "group", None)
            agrupados.setdefault(grupo, []).append((nombre, cmd))

        secciones: list[tuple[str | None, list[tuple[str, click.Command]]]] = []
        for grupo in self.ORDEN_GRUPOS:
            if grupo in agrupados:
                secciones.append((grupo, agrupados.pop(grupo)))
        for grupo, items in agrupados.items():
            secciones.append((grupo, items))

        limite = formatter.width - 6 - max(len(n) for n, _ in comandos)
        for grupo, items in secciones:
            filas = [(nombre, cmd.get_short_help_str(limite)) for nombre, cmd in items]
            encabezado = grupo if grupo else "Commands"
            with formatter.section(encabezado):
                formatter.write_dl(filas)

    def format_epilog(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """Escribe el epílogo respetando los saltos de linea de los ejemplos."""
        if self.epilog:
            formatter.write_paragraph()
            for linea in self.epilog.split("\n"):
                if linea.strip():
                    formatter.write_text(linea)
                else:
                    formatter.write("")


def _mensaje_exito(mensaje: str) -> None:
    """Imprime un mensaje de éxito con formato visual."""
    click.secho(_("[OK] %(message)s") % {"message": mensaje}, fg=COLOR_EXITO)


def _mensaje_advertencia(mensaje: str) -> None:
    """Imprime un mensaje de advertencia con formato visual."""
    click.secho(_("[WARN] %(message)s") % {"message": mensaje}, fg=COLOR_ADVERTENCIA)


def _mensaje_error(mensaje: str) -> None:
    """Imprime un mensaje de error con formato visual."""
    click.secho(_("[ERROR] %(message)s") % {"message": mensaje}, fg=COLOR_ERROR)


def _mensaje_info(mensaje: str) -> None:
    """Imprime un mensaje informativo con formato visual."""
    click.secho(_("[INFO] %(message)s") % {"message": mensaje}, fg=COLOR_INFO)


def _obtener_aplicacion():
    """Construye la aplicación Flask con la configuración predeterminada.

    La aplicación se construye de forma perezosa para mantener rápida la
    invocación de comandos que no requieren el contexto completo, como
    ``--version``.

    ``configuracion`` se resuelve al importar ``cacao_accounting.config``, pero
    ``cacaoctl`` debe respetar ``DATABASE_URL`` del entorno vigente al crear la
    app (por ejemplo, cuando la variable se inyecta tras cargar el módulo).
    Por eso se re-evalúa aquí antes de construir la aplicación.
    """
    from cacao_accounting import create_app
    from cacao_accounting.config import configuracion, resuelve_direccion_base_datos_entorno

    ajustes = dict(configuracion)
    resuelta = resuelve_direccion_base_datos_entorno()
    if resuelta is not None:
        ajustes["SQLALCHEMY_DATABASE_URI"], opciones_motor = resuelta
        if opciones_motor:
            ajustes["SQLALCHEMY_ENGINE_OPTIONS"] = opciones_motor

    return create_app(ajustes)


def _entorno_actual() -> str:
    """Devuelve el nombre del entorno de ejecución configurado."""
    if env_bool("CACAO_TEST"):
        return "test"
    configured_environments = {
        value.strip().lower() for value in (os.environ.get("FLASK_ENV"), os.environ.get("ENV")) if value
    }
    if configured_environments.intersection({"prod", "production"}):
        return "production"
    if configured_environments.intersection({"test", "testing"}):
        return "test"
    return "development"


# <---------------------------------------------------------------------------------------------> #
# Grupo principal de la interfaz de linea de comandos.
@click.group(
    cls=CacaoGroup,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=_("CLI oficial para administrar Cacao Accounting."),
    epilog=(
        _(
            "Ejemplos:\n\n"
            "  cacaoctl run\n"
            "  cacaoctl serve\n"
            "  cacaoctl db init\n"
            "  cacaoctl db migrate\n"
            "  cacaoctl db reset\n"
            "  cacaoctl status\n"
            "  cacaoctl version\n"
        )
    ),
)
@click.option(
    "--env",
    type=click.Choice(["dev", "test", "prod"], case_sensitive=False),
    default=None,
    help=_("Entorno de ejecución (dev, test, prod)."),
)
@click.option("--verbose", is_flag=True, help=_("Muestra información detallada de la ejecución."))
@click.option("--quiet", is_flag=True, help=_("Reduce la salida de la herramienta."))
@click.version_option(version=VERSION, prog_name=NOMBRE_PROGRAMA, message=_("%(prog)s %(version)s"))
@click.pass_context
def linea_comandos(ctx: click.Context, env: str | None, verbose: bool, quiet: bool) -> None:
    """Punto de entrada de la linea de comandos."""
    if verbose:
        log.remove()
        log.add(sys.stderr, level="DEBUG")
    elif quiet:
        log.remove()
        log.add(sys.stderr, level="WARNING")

    selected_environment = env or _entorno_actual()
    if selected_environment == "test":
        os.environ["CACAO_TEST"] = "True"
    elif selected_environment in {"prod", "production"}:
        os.environ["FLASK_ENV"] = "production"
    elif env == "dev" and not os.environ.get("FLASK_ENV") and not os.environ.get("ENV"):
        os.environ["FLASK_ENV"] = "development"

    ctx.ensure_object(dict)
    ctx.obj["ENV"] = selected_environment

    if ctx.invoked_subcommand is None:
        _mostrar_banner()
        click.echo(ctx.get_help())


def _mostrar_banner() -> None:
    """Imprime un encabezado visual para la herramienta."""
    click.secho(_("%(app_name)s CLI") % {"app_name": APPNAME}, fg=COLOR_TITULO, bold=True)
    click.secho(_("Administración del sistema"), fg=COLOR_INFO)
    click.echo("")


# <---------------------------------------------------------------------------------------------> #
# Comandos de base de datos agrupados bajo el subcomando ``db``.
@click.group(help=_("Administración de la base de datos."))
def db() -> None:
    """Comandos relacionados con la base de datos."""


db.group = "Database"  # type: ignore[attr-defined,method-assign,assignment]
linea_comandos.add_command(db)


def _rechazar_seed_en_modo_escritorio() -> None:
    """Rechaza la carga de datos de ejemplo en modo escritorio (#2617).

    El seed demo está diseñado para instalaciones en la nube con múltiples
    entidades; el modo escritorio opera con una sola entidad. Se valida antes
    de tocar la base de datos para no dejar un esquema o datos parciales.
    """
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        _mensaje_error(
            _("La carga de datos de ejemplo no está disponible en modo escritorio; use una instalación en modo nube.")
        )
        raise click.exceptions.Exit(1)


@db.command(name="init", help=_("Crea o verifica la base de datos (idempotente)."))
@click.option("--force", is_flag=True, help=_("Elimina una base existente antes de crear la nueva."))
@click.option("--seed", is_flag=True, help=_("Inserta datos de ejemplo después de crear la base."))
def db_init(force: bool, seed: bool) -> None:
    """Crea el esquema de base de datos e inserta los datos base.

    Contrato #1898/#2234: `init` solo inicializa una base vacía. Si la base
    ya está inicializada o parcialmente inicializada, falla de forma cerrada
    salvo `--force` explícito.
    """
    if seed:
        _rechazar_seed_en_modo_escritorio()

    from cacao_accounting.database import database
    from cacao_accounting.database.helpers import (
        estado_esquema_base_datos,
        inicia_base_de_datos,
        resolver_credenciales_iniciales,
    )

    app = _obtener_aplicacion()
    with app.app_context():
        estado = estado_esquema_base_datos()
        status = str(estado["status"])
        if status != "empty" and not force:
            if status in {"current", "outdated", "unversioned"}:
                _mensaje_info(_("La base de datos ya existe, nada que hacer."))
                raise click.exceptions.Exit(0)
            _mensaje_error(
                _(
                    "La base de datos tiene un esquema parcial o incompatible; "
                    "use --force solo con autorización explícita o restaure un respaldo."
                )
            )
            raise click.exceptions.Exit(1)

        try:
            usuario, contrasena = resolver_credenciales_iniciales()
        except ValueError as exc:
            _mensaje_error(str(exc))
            raise click.exceptions.Exit(1)

        if force and status != "empty":
            _mensaje_advertencia(_("La base de datos existente será reemplazada."))
            database.drop_all()
            try:
                from cacao_accounting import alembic

                alembic.stamp("base")
            except Exception:
                database.session.rollback()

        if usuario == "cacao" and contrasena == "cacao":
            _mensaje_advertencia(_("Se están usando usuario y contraseña predeterminados para el setup inicial."))

        if inicia_base_de_datos(app=app, user=usuario, passwd=contrasena, with_examples=seed):
            _mensaje_exito(_("Base de datos creada."))
        else:
            _mensaje_error(_("No fue posible crear la base de datos."))
            raise click.exceptions.Exit(1)


@db.command(name="migrate", help=_("Aplica migraciones pendientes de Alembic (idempotente)."))
@click.option("--head", default="head", help=_("Revisión destino (por defecto: head)."))
@click.option("--revision", default=None, help=_("Revisión específica a aplicar."))
def db_migrate(head: str, revision: str | None) -> None:
    """Aplica migraciones pendientes de Alembic de forma idempotente.

    Contrato #1898/#2234: `migrate` es la única ruta de evolución de esquema
    para bases existentes. No repara datos ni completa bootstrap parcial.
    """
    from cacao_accounting import alembic
    from cacao_accounting.database.helpers import estado_esquema_base_datos

    app = _obtener_aplicacion()
    with app.app_context():
        try:
            estado = estado_esquema_base_datos()
            status = str(estado["status"])
            if status == "empty":
                raise RuntimeError(_("La base de datos no está inicializada; ejecute primero 'cacaoctl db init'."))
            if status in {"partial", "bootstrap_incomplete"}:
                raise RuntimeError(
                    _(
                        "La base de datos tiene un esquema parcial o inconsistente; "
                        "restaure un respaldo o inicialice una base nueva."
                    )
                )
            if status == "unversioned":
                alembic.stamp("head")
                _mensaje_exito(_("Esquema registrado en Alembic; no se aplicaron cambios de datos."))
                return
            target = revision or head
            before_revisions = tuple(str(r) for r in (estado.get("revisions") or []))
            heads_set = {str(h) for h in (estado.get("heads") or [])}
            alembic.upgrade(target=target)
            after_revisions = tuple(str(rev) for rev in alembic.current())
            if before_revisions == after_revisions and set(after_revisions) == heads_set:
                _mensaje_info(_("No hay migraciones pendientes."))
            else:
                _mensaje_exito(_("Migraciones aplicadas correctamente."))
        except Exception as exc:
            _mensaje_error(_("No fue posible aplicar las migraciones: %(error)s") % {"error": exc})
            raise click.exceptions.Exit(1)


@db.command(name="reset", help=_("Recrea completamente la base de datos."))
@click.option("--force", is_flag=True, help=_("Omite la confirmación de la operación destructiva."))
@click.option("--seed", is_flag=True, help=_("Inserta datos de ejemplo después de recrear la base."))
def db_reset(force: bool, seed: bool) -> None:
    """Elimina y vuelve a crear toda la base de datos."""
    if seed:
        _rechazar_seed_en_modo_escritorio()

    from cacao_accounting.database import database
    from cacao_accounting.database.helpers import (
        entidades_creadas,
        inicia_base_de_datos,
        usuarios_creados,
        resolver_credenciales_iniciales,
    )

    try:
        usuario, contrasena = resolver_credenciales_iniciales()
    except ValueError as exc:
        _mensaje_error(str(exc))
        raise click.exceptions.Exit(1)

    app = _obtener_aplicacion()
    with app.app_context():
        existe = entidades_creadas() or usuarios_creados()

    if existe and not force:
        click.echo(_("Esta operación eliminará toda la base de datos."))
        if not click.confirm(_("¿Desea continuar?")):
            _mensaje_advertencia(_("Operación cancelada por el usuario."))
            raise click.exceptions.Exit(1)

    with app.app_context():
        database.drop_all()
        _mensaje_advertencia(_("Base de datos eliminada."))
        if usuario == "cacao" and contrasena == "cacao":
            _mensaje_advertencia(_("Se están usando usuario y contraseña predeterminados para el setup inicial."))
        if inicia_base_de_datos(app=app, user=usuario, passwd=contrasena, with_examples=seed):
            _mensaje_exito(_("Base de datos recreada correctamente."))
        else:
            _mensaje_error(_("No fue posible recrear la base de datos."))
            raise click.exceptions.Exit(1)


@db.command(name="clean", help=_("Elimina la base de datos (solo desarrollo)."))
@click.option("--force", is_flag=True, help=_("Omite la confirmación y permite ejecutarlo fuera de desarrollo."))
def db_clean(force: bool) -> None:
    """Elimina toda la base de datos; disponible principalmente para desarrollo."""
    from cacao_accounting.config import TESTING_MODE
    from cacao_accounting.database import database
    from cacao_accounting.database.helpers import (
        entidades_creadas,
        usuarios_creados,
    )

    if not TESTING_MODE and not force:
        _mensaje_error(_("Este comando solo está disponible en entornos de desarrollo o con --force."))
        raise click.exceptions.Exit(1)

    app = _obtener_aplicacion()
    with app.app_context():
        existe = entidades_creadas() or usuarios_creados()

    if existe and not force:
        click.echo(_("Esta operación eliminará toda la base de datos."))
        if not click.confirm(_("¿Desea continuar?")):
            _mensaje_advertencia(_("Operación cancelada por el usuario."))
            raise click.exceptions.Exit(1)

    with app.app_context():
        database.drop_all()
        _mensaje_exito(_("Base de datos eliminada."))


def _demo_seed_presente() -> bool:
    """Indica si los datos demo ya están aplicados por completo (#2168)."""
    from cacao_accounting.datos.dev import seed_demo_completo

    return seed_demo_completo()


def _entidad_demo_existente() -> bool:
    """Indica si la entidad demo existe sin señal de seed completo."""
    from cacao_accounting.database import Entity, database

    return database.session.execute(database.select(Entity.id).filter_by(code="CACAO")).first() is not None


@db.command(name="seed", help=_("Inserta datos de ejemplo en la base de datos."))
@click.option("--force", is_flag=True, help=_("Omite la confirmación y permite ejecutarlo fuera de desarrollo."))
def db_seed(force: bool) -> None:
    """Carga datos de ejemplo en una base de datos existente."""
    _rechazar_seed_en_modo_escritorio()

    from cacao_accounting.config import TESTING_MODE
    from cacao_accounting.datos.dev import dev_data

    if not TESTING_MODE and not force:
        _mensaje_error(_("Este comando solo está disponible en entornos de desarrollo o con --force."))
        raise click.exceptions.Exit(1)

    app = _obtener_aplicacion()
    with app.app_context():
        if _demo_seed_presente():
            _mensaje_advertencia(_("Los datos de ejemplo ya están aplicados; no se realizaron cambios."))
            return
        if _entidad_demo_existente():
            # Estado ambiguo: seed parcial interrumpido o entidad CACAO previa
            # sin datos demo. Reanudar duplicaría etapas ya aplicadas (#2168).
            mensaje = _(
                "La base de datos ya contiene la entidad demo sin la señal de"
                " semilla completa; use una base de datos nueva."
            )
            _mensaje_error(mensaje)
            raise click.exceptions.Exit(1)
        try:
            dev_data()
            _mensaje_exito(_("Datos de ejemplo insertados."))
        except (SQLAlchemyError, ValueError) as exc:
            log.exception("Error al insertar datos de ejemplo.")
            _mensaje_error(_("No fue posible insertar los datos de ejemplo: %(error)s") % {"error": exc})
            raise click.exceptions.Exit(1)


# <---------------------------------------------------------------------------------------------> #
# Comandos de servidor.
@linea_comandos.command(name="run", help=_("Inicia el servidor de desarrollo."))
@click.option("--host", default="127.0.0.1", show_default=True, help=_("Dirección de escucha."))
@click.option("--port", default=None, help=_("Puerto de escucha (por defecto el de configuración)."))
@click.option("--debug/--no-debug", default=True, help=_("Activa el depurador de Werkzeug."))
def run(host: str, port: str | None, debug: bool) -> None:
    """Ejecuta el servidor de desarrollo de Flask."""
    from cacao_accounting.config import PORT

    app = _obtener_aplicacion()
    puerto = int(port) if port else int(PORT)
    _mensaje_info(_("Iniciando servidor de desarrollo en http://%(host)s:%(port)s") % {"host": host, "port": puerto})
    app.run(host=host, port=puerto, debug=debug, use_reloader=debug, use_debugger=debug)


run.group = "Server"  # type: ignore[attr-defined]


@linea_comandos.command(name="serve", help=_("Inicia el servidor de producción (Waitress)."))
def serve() -> None:
    """Ejecuta la aplicación con Waitress como servidor WSGI."""
    from cacao_accounting.server import server

    try:
        server()
    except (OSError, ValueError, ImportError, SQLAlchemyError) as exc:
        _mensaje_error(_("No fue posible iniciar el servidor: %(error)s") % {"error": exc})
        raise click.exceptions.Exit(1)


serve.group = "Server"  # type: ignore[attr-defined]


# <---------------------------------------------------------------------------------------------> #
# Comandos de desarrollo.
@linea_comandos.command(
    name="shell",
    help=_("Abre una consola interactiva con el contexto de la aplicación."),
)
def shell() -> None:
    """Abre una shell de Python con la aplicación ya en contexto."""
    app = _obtener_aplicacion()
    ctx = app.app_context()
    ctx.push()
    namespace = {"app": app, "db": _base_datos()}
    banner = f"Consola interactiva de {APPNAME}. El contexto de la aplicación está activo."
    try:
        from IPython import embed  # type: ignore[import-untyped]

        embed(banner1=banner, user_ns=namespace)
    except ImportError:
        import code

        code.interact(banner, local=namespace)
    finally:
        ctx.pop()


def _base_datos():
    """Devuelve la instancia de SQLAlchemy para la consola interactiva."""
    from cacao_accounting.database import database

    return database


shell.group = "Development"  # type: ignore[attr-defined]


@linea_comandos.command(
    name="routes",
    help=_("Lista las rutas registradas en la aplicación."),
)
def routes() -> None:
    """Muestra la tabla de rutas de la aplicación."""
    from cacao_accounting.database.helpers import db_version

    app = _obtener_aplicacion()
    with app.app_context():
        ancho = 0
        reglas = list(app.url_map.iter_rules())
        if reglas:
            ancho = max(len(str(r.rule)) for r in reglas)
        for regla in sorted(reglas, key=lambda r: str(r.rule)):
            metodos = ",".join(sorted(m for m in regla.methods if m not in ("HEAD", "OPTIONS")))
            click.echo(_("%(rule)s  %(methods)s") % {"rule": str(regla.rule).ljust(ancho), "methods": metodos})
        try:
            click.echo("")
            click.secho(_("Motor: %(engine)s") % {"engine": db_version()}, fg=COLOR_INFO)
        except SQLAlchemyError:
            pass


routes.group = "Development"  # type: ignore[attr-defined]


# <---------------------------------------------------------------------------------------------> #
# Comandos de sistema.
@linea_comandos.command(name="version", help=_("Muestra la versión instalada."))
def version() -> None:
    """Imprime la versión de la aplicación."""
    click.echo(VERSION)


version.group = "System"  # type: ignore[attr-defined]


def _redis_status(cache_type: str, redis_url: str | None) -> str:
    """Comprueba conectividad real de Redis cuando está configurado."""
    if str(cache_type).lower() != "rediscache":
        return _("No configurado")
    if not redis_url:
        return _("Configurado sin URL")
    try:
        import redis

        client = redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
    except Exception:
        return _("No disponible")
    return _("Conectado")


@linea_comandos.command(name="status", help=_("Muestra el estado general del sistema."))
def status() -> None:
    """Reporta el estado de la aplicación y sus dependencias."""
    from cacao_accounting.config import configuracion
    from cacao_accounting.database.helpers import verifica_coneccion_db

    base_datos = "Desconectada"
    app = _obtener_aplicacion()
    with app.app_context():
        if verifica_coneccion_db(app):
            base_datos = "Conectada"

    redis = _redis_status(
        str(configuracion.get("CACHE_TYPE", "")),
        str(configuracion.get("CACHE_REDIS_URL", "") or ""),
    )

    filas = [
        ("Application", APPNAME),
        ("Version", VERSION),
        ("Database", base_datos),
        ("Redis", redis),
        ("Environment", _entorno_actual()),
        ("Server", "Waitress"),
    ]
    for etiqueta, valor in filas:
        click.echo(_("%(label)s : %(value)s") % {"label": etiqueta.ljust(12), "value": valor})


status.group = "System"  # type: ignore[attr-defined]


@linea_comandos.command(name="config", help=_("Muestra la configuración activa."))
def config() -> None:
    """Imprime un resumen de la configuración actual del sistema."""
    from cacao_accounting.config import (
        PORT,
        TESTING_MODE,
        THREADS,
        configuracion,
    )

    uri = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    motor = uri.split("://")[0] if "://" in uri else "desconocido"
    depuracion = "True" if TESTING_MODE else "False"

    filas = [
        ("Environment", _entorno_actual()),
        ("Database", motor),
        ("Debug", depuracion),
        ("Host", "0.0.0.0"),  # nosec B104
        ("Port", str(PORT)),
        ("Threads", str(THREADS)),
        ("Cache", str(configuracion.get("CACHE_TYPE", ""))),
    ]
    for etiqueta, valor in filas:
        click.echo(_("%(label)s : %(value)s") % {"label": etiqueta.ljust(12), "value": valor})


config.group = "System"  # type: ignore[attr-defined]


# <---------------------------------------------------------------------------------------------> #
# Comando de autocompletado para shell.
@linea_comandos.command(
    name="completion",
    help=_("Genera script de autocompletado para el shell."),
    hidden=True,
)
@click.argument("shell", type=click.Choice(["bash", "zsh", "fish"]), default="bash")
@click.pass_context
def completion(ctx: click.Context, shell: str) -> None:
    """Muestra las instrucciones para instalar el autocompletado de cacaoctl."""
    comando = f'eval "$(_CACAOCTL_COMPLETE={shell}_source cacaoctl)"'
    archivo = {"bash": "~/.bashrc", "zsh": "~/.zshrc", "fish": "~/.config/fish/completions/cacaoctl.fish"}

    click.echo("")
    if shell == "fish":
        click.echo(_("  %(command)s") % {"command": comando})
        click.echo("")
        click.echo(_("  Agrega la linea anterior a %(file)s:") % {"file": archivo[shell]})
        click.echo(_("  echo '%(command)s' >> %(file)s") % {"command": comando, "file": archivo[shell]})
    else:
        click.echo(_("  Agrega la siguiente linea a tu %(file)s:") % {"file": archivo[shell]})
        click.echo("")
        click.echo(_("  %(command)s") % {"command": comando})
    click.echo("")
    click.echo(_("  Vuelve a cargar tu configuracion o reinicia el terminal."))
    click.echo(_("  source %(file)s") % {"file": archivo[shell]})

    # Muestra tambien las opciones de shell disponibles.
    click.echo("")
    click.echo(_("  Shells disponibles: bash, zsh, fish"))


completion.group = "System"  # type: ignore[attr-defined]


def linea_comandos_main(as_module: bool = False) -> None:  # pragma: no cover
    """Ejecuta la linea de comandos con identidad propia de Cacao Accounting."""
    del as_module
    linea_comandos.main(prog_name=NOMBRE_PROGRAMA, args=sys.argv[1:])


@linea_comandos.command(
    name="audit-verify",
    help=_("Verifica la cadena de hashes del audit_trail (idempotente)."),
)
@click.option(
    "--fail-on-findings/--no-fail-on-findings",
    "fail_on_findings",
    default=True,
    show_default=True,
    help=_("Termina con error si la verificación produce hallazgos."),
)
def audit_verify(fail_on_findings: bool) -> None:
    """Verifica operativamente la integridad del rastro de auditoría.

    Recalcula los hashes del ``audit_trail`` y valida el enlazado de la
    cadena; es el comando pensado para una tarea periódica o el monitoreo de
    despliegues: reporta cada hallazgo a stderr, resalta el total y devuelve
    código de error (1) cuando hay hallazgos si ``--fail-on-findings`` está
    activo, de modo que un job programado o el healthcheck generen la alerta
    observable que exige el control de integridad.
    """
    from cacao_accounting.audit_chain import verify_audit_trail_chain

    app = _obtener_aplicacion()
    with app.app_context():
        hallazgos = verify_audit_trail_chain()
    if not hallazgos:
        _mensaje_exito(_("La cadena de auditoría es íntegra."))
        return
    for hallazgo in hallazgos:
        click.echo(
            _("%(row)s : %(finding)s") % {"row": hallazgo["row"].ljust(30), "finding": hallazgo["finding"]},
            err=fail_on_findings,
        )
    click.echo(
        _("La verificación produjo %(total)s hallazgos; revise el rastro de auditoría.") % {"total": len(hallazgos)},
        err=fail_on_findings,
    )
    if fail_on_findings:
        raise click.exceptions.Exit(1)


audit_verify.group = "System"  # type: ignore[attr-defined]
