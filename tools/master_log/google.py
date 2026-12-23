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
key, the account nor the token (:class:`GoogleError`); the account's address,
where a person needs it, is beside the message.

**What is wrong is told from what is answered**, never guessed: the HTTP
status, the token endpoint's ``error`` / ``error_description``, the Sheets
API's ``error.status`` and the ``reason`` of its ErrorInfo, the ``Date`` of an
answer against this computer's clock, or the kind of network error. What fits
none of them is said as it is, with no advice about a cause.
"""

from __future__ import annotations

import base64
import email.utils
import http.client
import json
import re
import socket
import ssl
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
RETRY_AFTER_MAX = 120                # seconds: the longest a Retry-After is waited for
CLOCK_OFF = 300                      # seconds against the answer's Date: the clock is off
_GUIDE = "design_docs/master-log-sync.md, First connection"
_ID = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


class GoogleError(Exception):
    """The master log could not be read. Nothing was judged or written.

    ``account`` is the service account's address when the person has to use it
    (to share the Sheet with it). It is for a terminal only, never a log."""

    def __init__(self, message, account=None):
        super().__init__(message)
        self.account = account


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
    remake = "make a JSON key for the service account and give --credentials that file"
    try:
        with open(path, encoding="utf-8") as src:
            doc = json.load(src)
    except OSError as exc:
        raise GoogleError("the key file cannot be read (%s): give --credentials the service "
                          "account's JSON key and let this account read it"
                          % (exc.strerror or "error")) from None
    except ValueError:
        raise GoogleError("the key file is not JSON, so it is not a service account's key: " + remake
                          ) from None
    if not isinstance(doc, dict) or doc.get("type") != "service_account":
        kind = doc.get("type") if isinstance(doc, dict) else None
        if isinstance(doc, dict) and kind is None and ("installed" in doc or "web" in doc):
            kind = "OAuth client"
        raise GoogleError("the key file is not a service account's key%s: %s"
                          % (" but of type %s" % kind[:40] if isinstance(kind, str) else
                             " (it has no type service_account)", remake))
    for member in ("client_email", "private_key"):
        if not isinstance(doc.get(member), str) or not doc[member]:
            raise GoogleError("the key file is not a whole service account's key (it has no %s): %s"
                              % (member, remake))
    try:
        key = serialization.load_pem_private_key(doc["private_key"].encode("ascii"), None)
    except Exception:                # cryptography raises several kinds; none is worth quoting
        raise GoogleError("the private key in the key file cannot be read: " + remake) from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise GoogleError("the private key in the key file is not an RSA key: " + remake)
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


def _line(text):
    return " ".join(str(text or "").split())[:300]


def _parts(body):
    """What Google's error answer says: {"error", "message", "status", "reason"}, '' where it
    says nothing. Both forms: the token endpoint's and the API's. All '' when BODY is no
    answer of Google's (a proxy's page, say)."""
    out = dict.fromkeys(("error", "message", "status", "reason"), "")
    try:
        doc = json.loads(body.decode("utf-8"))
        error = doc.get("error")
        if isinstance(error, str):
            out["error"], out["message"] = _line(error), _line(doc.get("error_description"))
        else:
            out["error"] = "api"
            out["message"], out["status"] = _line(error.get("message")), _line(error.get("status"))
            for detail in error.get("details") or ():
                if str(detail.get("@type", "")).endswith("ErrorInfo"):
                    out["reason"] = _line(detail.get("reason"))
    except Exception:
        return dict.fromkeys(out, "")
    return out


def _clock_skew(headers, now):
    """How many seconds this computer's clock is ahead of the answer's Date, or None."""
    try:
        there = email.utils.parsedate_to_datetime(headers["Date"]).timestamp()
    except Exception:
        return None
    return now - there


def _refusal(what, code, body, headers, account):
    """The GoogleError for an answer of HTTP CODE: what is wrong, and what a person does."""
    said, skew = _parts(body), _clock_skew(headers, time.time())
    message, status, reason = said["message"], said["status"], said["reason"]
    text = None
    if what == "token":
        of_time = re.search(r"\biat\b|\bexp\b|timeframe", message)
        if said["error"] == "invalid_grant" and message.endswith("account not found"):
            text = ("Google does not know the service account of the key file: it was deleted, "
                    "or never made; make a service account and a key (%s)" % _GUIDE)
        elif said["error"] == "invalid_grant" and (of_time or (skew is not None
                                                              and abs(skew) > CLOCK_OFF)):
            text = ("the clock of this computer is off%s, so Google refuses the token request: "
                    "set the clock (synchronize the time) and run again"
                    % (" by %d minutes" % round(abs(skew) / 60)
                       if skew is not None and abs(skew) > CLOCK_OFF else ""))
        elif said["error"] == "invalid_grant" and "signature" in message.lower():
            text = ("Google refuses the key file's signature: that key was deleted or the file "
                    "was altered; make a new key for the service account and replace the file")
    elif code == 401:
        text = ("Google did not accept the token it had just given: run again, and if it goes on, "
                "check this computer's clock")
    elif code == 403 and reason == "SERVICE_DISABLED":
        text = ("the Google Sheets API is not enabled in the service account's project: enable it "
                "(Google Cloud console, APIs & Services, Library, Google Sheets API), wait a few "
                "minutes and run again")
    elif code == 403 and status == "PERMISSION_DENIED" and not reason:
        return GoogleError("the Sheet is not shared with the service account: in the Sheet, Share, "
                           "add the account's address (client_email in the key file) as Viewer "
                           "(HTTP 403)", account)
    elif code == 404 and status == "NOT_FOUND":
        text = ("there is no spreadsheet of that id: give --spreadsheet-id the part of the Sheet's "
                "address between /d/ and /edit")
    elif code == 400 and message.startswith("Unable to parse range:"):
        text = ("the spreadsheet has no tab %s: it was renamed or removed, or the id is of another "
                "Sheet; give the tab its name again" % message.partition(":")[2].strip())
    if text is None and code == 429:
        text = ("Google's limit of requests was reached and stayed so: run again later")
    elif text is None and code >= 500:
        text = "Google's service failed and went on failing: run again later"
    if text is None and not said["error"]:
        text = ("%s was refused by something that does not answer as Google does, such as a proxy "
                "or a firewall: let this computer reach oauth2.googleapis.com and "
                "sheets.googleapis.com over HTTPS" % _NAMES[what])
    if text is None:                 # nothing known: said as answered, with no cause guessed
        answered = ", ".join(x for x in (said["error"] if said["error"] != "api" else status,
                                         reason, message) if x)
        text = "%s was refused (%s)" % (_NAMES[what], answered)
    return GoogleError("%s (HTTP %d)" % (text, code))


_NAMES = {"token": "the request for a token", "log": "the request for the master log"}


def _network(what, url, exc):
    """The sentence for a request that got no answer."""
    reason = getattr(exc, "reason", None) or exc
    host = urllib.parse.urlsplit(url).hostname
    through = (" through the proxy of HTTPS_PROXY"
               if urllib.request.getproxies().get("https") and host.endswith(".com") else "")
    said = _line(reason)
    if isinstance(reason, socket.gaierror):
        text = ("the name %s cannot be resolved: connect this computer to the network and check "
                "its DNS" % host)
    elif isinstance(reason, ssl.SSLCertVerificationError):
        text = ("the certificate of %s%s is not trusted (%s): a proxy that opens TLS needs its "
                "certificate installed here; also check the clock" % (
                    host, through, _line(reason.verify_message)))
    elif isinstance(reason, ssl.SSLError):
        text = "the TLS connection to %s%s failed (%s): check the proxy or firewall" % (
            host, through, said)
    elif isinstance(reason, TimeoutError) or said == "timed out":
        text = ("%s did not answer%s in %d seconds: check the network and the firewall, and run "
                "again" % (host, through, TIMEOUT))
    elif said.startswith("Tunnel connection failed"):
        text = ("the proxy did not let the connection to %s through (%s): allow the host in the "
                "proxy, or give HTTPS_PROXY its login" % (host, said))
    else:
        text = ("%s cannot be reached%s (%s): check the network, the firewall and HTTPS_PROXY"
                % (host, through, said))
    return "%s failed: %s" % (_NAMES[what], text)


def _ask(request, what, account=None):
    """The body of the answer to REQUEST, whole; tried again after a passing failure."""
    opener = _opener(request.full_url)
    for attempt in range(len(RETRY_AFTER) + 1):
        wait = None
        try:
            with opener.open(request, timeout=TIMEOUT) as answer:
                return answer.read()             # IncompleteRead when it is cut short
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(65536)
            except (OSError, http.client.HTTPException):
                body = b""
            if 300 <= exc.code < 400:
                problem = GoogleError("%s was answered with a redirect (HTTP %d), as a sign-in "
                                      "page of a network or a proxy does: let this computer reach "
                                      "Google directly" % (_NAMES[what], exc.code))
            else:
                problem = _refusal(what, exc.code, body, exc.headers, account)
            again = exc.code in PASSING
            after = (exc.headers.get("Retry-After") or "").strip()
            if after.isascii() and after.isdigit():
                wait = min(int(after), RETRY_AFTER_MAX)
        except http.client.IncompleteRead:
            problem, again = GoogleError("%s was answered in part only: run again" % _NAMES[what]
                                         ), True
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            problem, again = GoogleError(_network(what, request.full_url, exc)), True
        if not again or attempt == len(RETRY_AFTER):
            raise problem
        time.sleep(RETRY_AFTER[attempt] if wait is None else wait)


def fetch(credentials, spreadsheet_id, tabs, token_url=TOKEN_URL, sheets_url=SHEETS_URL):
    """The JSON (bytes, as answered) of TABS of the spreadsheet, read in one request."""
    check_spreadsheet_id(spreadsheet_id)
    account, key = read_credentials(credentials)
    form = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": signed_request(account, key, token_url, time.time())})
    answer = _ask(urllib.request.Request(
        token_url, data=form.encode("ascii"), method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"}), "token", account)
    try:
        token = json.loads(answer)["access_token"]
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]+", token):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise GoogleError("the request for a token was answered without the member access_token: "
                          "it is not Google's answer (a proxy?) or Google changed it") from None
    query = urllib.parse.urlencode(
        [("ranges", "'%s'" % tab.replace("'", "''")) for tab in tabs] + [("fields", FIELDS)])
    return _ask(urllib.request.Request(
        "%s/v4/spreadsheets/%s?%s" % (sheets_url, spreadsheet_id, query), method="GET",
        headers={"Authorization": "Bearer " + token}), "log", account)
