from __future__ import annotations

from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config


def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.from_object(Config)

    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    if app.config.get("COOKIE_SECURE") and app.config.get("SECRET_KEY") == "dev-only-secret":
        app.logger.warning("SECRET_KEY 仍是默认值，邀请码 session 可被伪造，请换成长随机串")

    # 幂等迁移；数据库暂时不可用时不让应用启动失败，首个请求前会再暴露问题。
    try:
        from .db import ensure_invite_schema
        ensure_invite_schema()
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("邀请码表初始化失败（请确认数据库已执行 schema）：%s", exc)

    try:
        from .db import ensure_version_metadata_schema
        ensure_version_metadata_schema()
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("版本字段初始化失败（请确认数据库已执行 schema）：%s", exc)

    from .api import bp
    app.register_blueprint(bp)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app
