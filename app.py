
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

    # Initialize database
    init_db(app.config["DATABASE_PATH"], seed=True)

    # Register application routes
    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    @app.context_processor
    def inject_globals():
        return {
            "app_title": app.config["APP_TITLE"],
            "disclaimer_text": app.config["DISCLAIMER_TEXT"],
        }

    # Browser security headers
    @app.after_request
    def apply_security_headers(response):

        response.headers.setdefault(
            "X-Content-Type-Options", "nosniff"
        )

        response.headers.setdefault(
            "X-Frame-Options", "SAMEORIGIN"
        )

        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )

        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=()"
        )

        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "object-src 'none'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' "
            "https://cdn.jsdelivr.net https://fonts.googleapis.com; "
            "font-src 'self' https://cdn.jsdelivr.net "
            "https://fonts.gstatic.com data:; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'self'; "
            "base-uri 'self'; "
            "form-action 'self';"
        )

        return response

    # 400 - Bad Request
    @app.errorhandler(400)
    def handle_400(err):
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "Malformed or invalid request payload."
            }), 400

        return (
            "<h2>400 — Bad Request</h2>"
            "<p><a href='/'>Return to MedSupply Dashboard</a></p>",
            400,
        )

    # 404 - Not Found
    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "Endpoint not found."
            }), 404

        return (
            "<h2>404 — Page Not Found</h2>"
            "<p><a href='/'>Return to MedSupply Dashboard</a></p>",
            404,
        )

    # 413 - Request Too Large
    @app.errorhandler(413)
    def handle_413(err):
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "Request payload exceeds maximum allowed size."
            }), 413

        return (
            "<h2>413 — Payload Too Large</h2>"
            "<p><a href='/'>Return to MedSupply Dashboard</a></p>",
            413,
        )

    # 500 - Internal Server Error
    @app.errorhandler(500)
    def handle_500(err):
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "Internal server error."
            }), 500

        return (
            "<h2>500 — Unexpected Error</h2>"
            "<p><a href='/'>Return to MedSupply Dashboard</a></p>",
            500,
        )

    return app


# WSGI application entry point
app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))

    debug = (
        os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    )

    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug
    )
