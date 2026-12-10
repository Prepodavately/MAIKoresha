"""Read profile data after the member authorizes the provider. Tokens stay in memory."""
import base64
import gzip
import io
import json
import re
import time
import zlib
from contextlib import contextmanager
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import jwt
from django.conf import settings
from django.utils.crypto import constant_time_compare


AUTHORIZE_URLS = {
    "github": "https://github.com/login/oauth/authorize",
    "telegram": "https://oauth.telegram.org/auth",
}
TELEGRAM_ISSUER = "https://oauth.telegram.org"
MAX_JSON_BYTES = 1024 * 1024


class ProviderFailure(ValueError):
    def __init__(self, stage, error):
        self.stage = stage
        self.category = type(error).__name__
        self.status = getattr(error, "code", None)
        super().__init__(stage)


@contextmanager
def provider_step(stage):
    try:
        yield
    except (OSError, HTTPException, ValueError, KeyError, TypeError, jwt.PyJWTError) as error:
        raise ProviderFailure(stage, error) from None


class NoProviderRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


open_provider_request = build_opener(NoProviderRedirects()).open


def configured(provider):
    prefix = provider.upper()
    return bool(getattr(settings, prefix + "_CLIENT_ID") and getattr(settings, prefix + "_CLIENT_SECRET"))


def read_json(url, *, form=None, headers=None, timeout=10):
    data = urlencode(form).encode() if form is not None else None
    request = Request(url, data=data, headers={"Accept": "application/json", "User-Agent": "MAIKoresha", **(headers or {})})
    with open_provider_request(request, timeout=timeout) as response:
        raw = response.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("Provider response is too large")
    if raw.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(MAX_JSON_BYTES + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError("Invalid gzip response from provider") from error
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError("Provider response is too large")
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("Expected JSON object")
    return body


class TelegramSigningKeys(jwt.PyJWKClient):
    def fetch_data(self):
        # urllib does not decompress gzip in PyJWT's default JWKS transport.
        try:
            data = read_json(self.uri, timeout=self.timeout)
        except (URLError, TimeoutError, ConnectionError) as error:
            if isinstance(error, HTTPError):
                error.close()
                if error.code not in (502, 503, 504):
                    raise
            # Only the public key lookup is replayable. The login code is single-use.
            data = read_json(self.uri, timeout=self.timeout)
        if self.jwk_set_cache is not None:
            self.jwk_set_cache.put(data)
        self._last_successful_fetch = time.monotonic()
        return data


telegram_keys = TelegramSigningKeys(TELEGRAM_ISSUER + "/.well-known/jwks.json", timeout=8)


def text_value(value, limit=200):
    return value.strip()[:limit] if isinstance(value, str) else ""


def photo_url(value):
    url = text_value(value, 2048)
    try:
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username:
            return url
    except ValueError:
        pass
    return ""


def identity(external_id, *, username="", url="", **details):
    if type(external_id) not in (str, int) or not 0 < len(str(external_id).strip()) <= 128:
        raise ValueError("Invalid provider ID")
    return {"external_id": str(external_id), "username": username, "url": url,
            "details": {key: value for key, value in details.items() if value != "" and value is not None}}


def github_identity(exchange, flow):
    with provider_step("token"):
        token = read_json("https://github.com/login/oauth/access_token", form={
            **exchange, "client_secret": settings.GITHUB_CLIENT_SECRET,
        })["access_token"]
    with provider_step("profile"):
        info = read_json("https://api.github.com/user", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        })
    login = info["login"]
    if type(info["id"]) is not int or info["id"] <= 0 or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", login):
        raise ValueError("Invalid GitHub identity")
    return identity(info["id"], username=login, url=f"https://github.com/{login}",
                    name=text_value(info.get("name"), 100), bio=text_value(info.get("bio"), 500),
                    city=text_value(info.get("location")), company=text_value(info.get("company")),
                    repos=info.get("public_repos"), photo=photo_url(info.get("avatar_url")))


def telegram_identity(exchange, flow):
    credentials = f"{settings.TELEGRAM_CLIENT_ID}:{settings.TELEGRAM_CLIENT_SECRET}".encode()
    with provider_step("token"):
        tokens = read_json(TELEGRAM_ISSUER + "/token", form=exchange, headers={
            "Authorization": "Basic " + base64.b64encode(credentials).decode(),
        })
        token = tokens["id_token"]
    with provider_step("signing_key"):
        key = telegram_keys.get_signing_key_from_jwt(token)
    with provider_step("claims"):
        info = jwt.decode(token, key.key, algorithms=["RS256"], issuer=TELEGRAM_ISSUER,
                          audience=settings.TELEGRAM_CLIENT_ID,
                          options={"require": ["sub", "iat", "exp", "aud", "iss"], "strict_aud": True})
    # Requests started before the switch to Telegram's documented code flow sent a nonce.
    if "nonce" in flow and not constant_time_compare(info.get("nonce", ""), flow["nonce"]):
        raise ValueError("Invalid Telegram nonce")
    username = text_value(info.get("preferred_username"))
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", username):
        username = ""
    first, last = text_value(info.get("given_name")), text_value(info.get("family_name"))
    return identity(info["sub"], username=username, url=f"https://t.me/{username}" if username else "",
                    name=text_value(info.get("name"), 100) or " ".join(filter(None, (first, last)))[:100],
                    first_name=first, last_name=last, photo=photo_url(info.get("picture")))
