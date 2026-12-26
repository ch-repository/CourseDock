from __future__ import annotations

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .db import connect_db, init_app as init_db_app, init_db_path


def create_app(test_config: dict | None = None) -> Flask:
    config = Config(test_config)
    config.ensure_directories()
    init_db_path(config.DATABASE_PATH)

    app = Flask(__name__, template_folder="templates", static_folder="static")
    for key, value in vars(config).items():
        if key.isupper():
            app.config[key] = value
    app.extensions["coursedock_config"] = config

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
    init_db_app(app)

    conn = connect_db(config.DATABASE_PATH)
    try:
        from .cli import maybe_create_admin_from_env

        maybe_create_admin_from_env(conn, config)
    finally:
        conn.close()

    from .views import register_web

    register_web(app)
    return app
