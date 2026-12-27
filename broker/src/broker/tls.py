import os
import ssl

import httpx2


def tls_context() -> ssl.SSLContext:
    """What outgoing calls trust: the usual certificates, and no proxy settings."""
    context = httpx2.create_ssl_context(trust_env=False)
    # A Sprite with network rules needs Fly.io's own certificate, which it names here.
    if extra := os.environ.get("SSL_CERT_FILE"):
        context.load_verify_locations(extra)
    return context
