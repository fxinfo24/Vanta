"""
Error handlers for the web application
"""

from flask import render_template, Flask, jsonify, request


class HTTPError:
    def __init__(self, code: int, name: str, description: str):
        self.code = code
        self.name = name
        self.description = description


def register_handlers(app: Flask):
    """Register error handlers with Flask app.

    One handler per status code. Each branches on the request type, so API
    callers always get JSON and browsers get the error page. Registering two
    handlers for one code silently keeps only the last one in Flask.
    """

    def _page(code, name, description):
        return (
            render_template(
                "error.html",
                error={"code": code, "name": name, "description": description},
            ),
            code,
        )

    def _json(code, message):
        return jsonify({"error": message, "code": code}), code

    @app.errorhandler(404)
    def page_not_found(e):
        """Handle 404 errors"""
        if request_wants_json():
            return _json(404, "Not found")
        return _page(404, "Page Not Found", "The requested page does not exist.")

    @app.errorhandler(403)
    def forbidden(e):
        """Handle 403 errors"""
        if request_wants_json():
            return _json(403, "Forbidden")
        return _page(403, "Forbidden", "You do not have permission to access this resource.")

    @app.errorhandler(500)
    def internal_server_error(e):
        """Handle 500 errors"""
        if request_wants_json():
            return _json(500, "Internal server error")
        return _page(500, "Internal Server Error", "An unexpected error occurred. Our team has been notified.")

    @app.errorhandler(400)
    def bad_request(e):
        """Handle 400 errors"""
        if request_wants_json():
            return _json(400, "Bad request")
        return _page(400, "Bad Request", "The request could not be understood by the server.")


def request_wants_json():
    """Check if the request is expecting JSON response"""
    # Check if the request has Accept header with application/json
    # or if the request is an XHR request
    return (
        request.accept_mimetypes.best_match(["application/json", "text/html"])
        == "application/json"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )
