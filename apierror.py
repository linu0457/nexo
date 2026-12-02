"""Gives an Eldorado error a text that says WHICH call failed, e.g.  "API error 404 on GET /api/v1/item-management/me/offers/me/search".
Only the path is shown (never the host, the query or any key), so the text is safe to show on the dashboard and to send to someone."""
from urllib.parse import urlsplit


def api_error_text(e):
    """'API error <code> on <METHOD> <path>' for a requests.HTTPError (just 'API error <code>' when the call is not known)."""
    r = getattr(e, "response", None)
    code = getattr(r, "status_code", None)
    if code is None:
        return "API error ?"
    req = getattr(r, "request", None) or getattr(e, "request", None)
    url = getattr(req, "url", None) or getattr(r, "url", None) or ""
    path = urlsplit(url).path if url else ""
    method = (getattr(req, "method", None) or "").upper()
    return f"API error {code}" + (f" on {method} {path}".replace("  ", " ") if path else "")
