"""Network setup shared by every HTTP client (research, Bedrock)."""
from __future__ import annotations

import logging
import os

log = logging.getLogger("mktagent.net")


def use_system_certificates() -> bool:
    """Verify HTTPS with the operating system's certificate store instead of Python's bundled list.

    Needed on machines where antivirus software, a company proxy or a network filter inspects HTTPS
    with its own root certificate (trusted by Windows, unknown to Python). Disable with
    MKT_SYSTEM_CERTS=false.
    """
    if os.getenv("MKT_SYSTEM_CERTS", "true").strip().lower() in {"0", "false", "no", "off"}:
        return False
    try:
        import truststore
    except ImportError:
        log.warning("truststore not installed; using Python's certificate bundle")
        return False
    truststore.inject_into_ssl()
    return True
