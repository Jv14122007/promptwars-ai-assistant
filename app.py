"""Flask application factory and entry point for MedSupply."""

import os

from flask import Flask, jsonify, request

from config import Config
from database import init_db
from routes.api import api_bp
from routes.pages import pages_bp


def create_app(test_config=None) -> Flask:
    """Create and configure the MedSupply Flask application."""
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    init_db(app.config["DATABASE_PATH"], seed=True)

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    @app.context_processor
    def inject_globals():
        return {
            "app_title": app.config["APP_TITLE"],
            "disclaimer_text": app.config["DISCLAIMER_TEXT"],
        }

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return (
            "<h2>404 — Page Not Found</h2><p><a href='/'>Return to MedSupply Dashboard</a></p>",
            404,
        )

    @app.errorhandler(500)
    def handle_500(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal server error."}), 500
        return (
            "<h2>500 — Unexpected Error</h2><p><a href='/'>Return to MedSupply Dashboard</a></p>",
            500,
        )

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    app.run(host="0.0.0.0", port=port, debug=debug)
