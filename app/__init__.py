import datetime
import logging
from pathlib import Path

from flask import Flask

BASE_DIR = Path(__file__).resolve().parent.parent


def _hhmm(timestamp_ms) -> str:
    if not timestamp_ms:
        return ""
    return datetime.datetime.fromtimestamp(timestamp_ms / 1000).strftime("%H:%M")


def create_app(start_background: bool = True) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    from app.config import Config

    app.config.from_object(Config)
    app.jinja_env.filters["hhmm"] = _hhmm

    from app.views import bp

    app.register_blueprint(bp)

    if start_background:
        from app.services.archiver import start_archiver
        from app.services.maintenance import start_maintenance

        start_archiver()
        start_maintenance()

    logging.getLogger("chatroom").info("应用初始化完成")
    return app
