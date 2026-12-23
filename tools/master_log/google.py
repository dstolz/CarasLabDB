"""The one read of the master log: Google Sheets, as a service account, read-only.

Two kinds of request are made and no other: a POST to the token endpoint and
GETs of ``/v4/spreadsheets/<id>`` (one per run; the same one again after a
passing failure). The token asks for :data:`SCOPE` alone, which cannot write.
Every tab is read in ONE ``spreadsheets.get``, so that the tabs are of one
moment.

A service account signs its token request with RS256. The standard library
has no RSA, so the signature is ``cryptography``'s; the JWT around it and the
HTTPS calls are the standard library's.

Nothing here prints. An error's message names neither the spreadsheet, the
key, the account nor the token (:class:`GoogleError`).
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_URL = "https://sheets.googleapis.com"
# Of each cell: what was typed (which tells a formula from a value), what it
# holds, and the text shown. No notes, no formats.
FIELDS = ("properties.title,sheets(properties.title,data(startRow,startColumn,rowData.values("
          "userEnteredValue,effectiveValue,formattedValue)))")
TIMEOUT = 120                        # seconds, per request
RETRY_AFTER = (2, 10)                # seconds before the second and third try
PASSING = (429, 500, 502, 503, 504)  # answers worth another try
_ID = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


class GoogleError(Exception):
    """The master log could not be read. Nothing was judged or written."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: the token goes to the address it was meant for only."""

    def redirect_request(self, *_args):
        return None


def _opener(url):
    parts = urllib.parse.urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "::1", "localhost")
    if parts.scheme != "https" and not local:
        raise GoogleError("Google is asked over https only")
    handlers = [_NoRedirect]
    if local:                        # the tests' stand-in: never through a proxy
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def check_spreadsheet_id(text):
    if not _ID.match(text or ""):
        raise GoogleError("the spreadsheet id is not one (it is the part of the Sheet's address "
                          "between /d/ and /edit)")
    return text


def read_credentials(path):
    """(client_email, private key object) of a service account's key file."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError:
        raise GoogleError("needs cryptography to sign as the service account: "
                          "pip install cryptography") from None
    try:
        with open(path, encoding="utf-8") as src:
            doc = json.load(src)
    except OSError as exc:
        raise GoogleError("the key file cannot be read (%s)" % (exc.strerror or "error")) from None
    except ValueError:
        raise GoogleError("the key file is not JSON") from None
    if not isinstance(doc, dict) or doc.get("type") != "service_account" \
            or not isinstance(doc.get("client_email"), str) \
            or not isinstance(doc.get("private_key"), str):
        raise GoogleError("the key file is not a service account's key (JSON with type "
                          "service_account, client_email and private_key)")
    try:
        key = serialization.load_pem_private_key(doc["private_key"].encode("ascii"), None)
    except Exception:                # cryptography raises several kinds; none is worth quoting
        raise GoogleError("the private key in the key file cannot be read") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise GoogleError("the private key in the key file is not an RSA key")
    return doc["client_email"], key


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def signed_request(email, key, audience, now):
    """The signed JWT (RS256) that asks AUDIENCE for a token of SCOPE."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    head = {"alg": "RS256", "typ": "JWT"}
    claims = {"iss": email, "scope": SCOPE, "aud": audience, "iat": int(now),
              "exp": int(now) + 3600}
    body = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode("utf-8"))
                    for part in (head, claims))
    return body + "." + _b64(key.sign(body.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()))


def _said(exc):
    """What Google's error answer says, on one line; '' when it says nothing."""
    try:
        doc = json.loads(exc.read(65536).decode("utf-8"))
        error = doc.get("error")
        text = error.get("message") if isinstance(error, dict) else doc.get("error_description",
                                                                            error)
    except Exception:
        return ""
    return " ".join(str(text or "").split())[:300]


def _ask(request, what):
    """The body of the answer to REQUEST, whole; tried again after a passing failure."""
    opener = _opener(request.full_url)
    for attempt in range(len(RETRY_AFTER) + 1):
        try:
            with opener.open(request, timeout=TIMEOUT) as answer:
                return answer.read()             # IncompleteRead when it is cut short
        except urllib.error.HTTPError as exc:
            said = _said(exc)
            problem = "%s was answered with HTTP %d%s" % (what, exc.code,
                                                          ": " + said if said else "")
            if exc.code in (403, 404):
                problem += (" (is the Sheet shared with the service account as Viewer, the "
                            "Google Sheets API enabled in its project, and the id right?)")
            elif exc.code == 400:
                problem += " (was a tab renamed or removed?)"
            again = exc.code in PASSING
        except http.client.IncompleteRead:
            problem, again = "%s was answered in part only" % what, True
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            reason = getattr(exc, "reason", None) or exc
            problem, again = "%s failed: %s" % (what, " ".join(str(reason).split())), True
        if not again or attempt == len(RETRY_AFTER):
            raise GoogleError(problem)
        time.sleep(RETRY_AFTER[attempt])


def fetch(credentials, spreadsheet_id, tabs, token_url=TOKEN_URL, sheets_url=SHEETS_URL):
    """The JSON (bytes, as answered) of TABS of the spreadsheet, read in one request."""
    check_spreadsheet_id(spreadsheet_id)
    email, key = read_credentials(credentials)
    form = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": signed_request(email, key, token_url, time.time())})
    answer = _ask(urllib.request.Request(
        token_url, data=form.encode("ascii"), method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"}),
        "the request for a token")
    try:
        token = json.loads(answer)["access_token"]
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]+", token):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise GoogleError("the request for a token was answered without one") from None
    query = urllib.parse.urlencode(
        [("ranges", "'%s'" % tab.replace("'", "''")) for tab in tabs] + [("fields", FIELDS)])
    return _ask(urllib.request.Request(
        "%s/v4/spreadsheets/%s?%s" % (sheets_url, spreadsheet_id, query), method="GET",
        headers={"Authorization": "Bearer " + token}), "the request for the master log")
