"""Bearer-token authentication.

This is static API-key authentication, not user identity management: each configured key is
one principal, and the principal's ID is the owner of every job created with that key. A real
identity provider can later replace ``Authenticator`` and return a user/tenant ``Principal``;
everything downstream depends only on ``Principal.id``.
"""

import hashlib
import hmac
from collections.abc import Sequence
from dataclasses import dataclass

from username_intel.api.config import MAX_TOKEN_LENGTH, ApiKey


@dataclass(frozen=True)
class Principal:
    id: str
    """Owner identifier for jobs (the API key's configured name)."""


class Authenticator:
    def __init__(self, keys: Sequence[ApiKey]) -> None:
        self._keys = tuple(keys)

    def authenticate(self, token: str | None) -> Principal | None:
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        presented = hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()
        match: ApiKey | None = None
        for key in self._keys:  # compare against every key: no early exit, constant time each
            if hmac.compare_digest(presented, key.digest):
                match = key
        return Principal(match.principal) if match is not None else None
