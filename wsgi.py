"""WSGI entry point for Waitress / Gunicorn / cloud hosting."""

from web_app import create_web_app

app = create_web_app()
