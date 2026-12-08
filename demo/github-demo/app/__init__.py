"""Kudos Board: a tiny web app used for the SAW agentic SDLC demo.

The baseline only serves the page and a health check. The features in
docs/PLAN.md are added by the coding agent, one GitHub issue at a time.
"""
from flask import Flask, jsonify, render_template

from .store import KudosStore

VERSION = "0.1.0"


def create_app(store=None):
    app = Flask(__name__)
    app.config["STORE"] = store if store is not None else KudosStore()

    @app.get("/healthz")
    def healthz():
        return jsonify(status="ok")

    @app.get("/api/version")
    def version():
        return jsonify(version=VERSION)

    @app.get("/")
    def index():
        return render_template("index.html", kudos=app.config["STORE"].all())

    return app
