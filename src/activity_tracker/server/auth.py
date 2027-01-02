"""Bearer-token device authentication bound to (person_id, device_id)."""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DeviceIdentity:
    """Authorized person/device identity mapped to a Bearer API token."""

    person_id: str
    device_id: str


class TokenRegistry:
    """In-memory constant-time Bearer token registry loaded from env JSON or file."""

    def __init__(self, mapping: dict[str, DeviceIdentity] | None = None) -> None:
        self._tokens: dict[str, DeviceIdentity] = dict(mapping or {})

    @classmethod
    def from_raw_mapping(cls, raw: object) -> TokenRegistry:
        if not isinstance(raw, dict):
            raise ValueError("Token registry must be a JSON object mapping token -> {person_id, device_id}.")
        parsed: dict[str, DeviceIdentity] = {}
        for token, identity in raw.items():
            if not isinstance(token, str) or not token.strip():
                raise ValueError("API token keys must be non-empty strings.")
            if not isinstance(identity, dict):
                raise ValueError(f"Token entry for {token[:4]}... must be an object.")
            person_id = str(identity.get("person_id", "")).strip()
            device_id = str(identity.get("device_id", "")).strip()
            if not person_id or not device_id:
                raise ValueError("Each token entry requires non-empty person_id and device_id.")
            parsed[token.strip()] = DeviceIdentity(person_id=person_id, device_id=device_id)
        return cls(parsed)

    @classmethod
    def from_json_string(cls, raw_json: str) -> TokenRegistry:
        return cls.from_raw_mapping(json.loads(raw_json))

    @classmethod
    def from_json_file(cls, path: Path) -> TokenRegistry:
        return cls.from_raw_mapping(json.loads(path.read_text(encoding="utf-8")))

    def authenticate(self, authorization_header: str | None) -> DeviceIdentity | None:
        if not authorization_header:
            return None
        parts = authorization_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        candidate = parts[1].strip()
        if not candidate:
            return None
        matched: DeviceIdentity | None = None
        for known_token, identity in self._tokens.items():
            if hmac.compare_digest(candidate, known_token):
                matched = identity
        return matched

    def list_identities(self) -> list[DeviceIdentity]:
        """Return deduplicated configured (person_id, device_id) pairs without exposing tokens."""
        unique = {(ident.person_id, ident.device_id): ident for ident in self._tokens.values()}
        return [unique[key] for key in sorted(unique)]

    def __len__(self) -> int:
        return len(self._tokens)


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Extract raw Bearer token from an Authorization header, or None if missing/malformed."""
    if not authorization_header:
        return None
    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    candidate = parts[1].strip()
    return candidate or None


def verify_admin_token(authorization_header: str | None, expected_token: str | None) -> bool:
    """Constant-time check for an admin Bearer token (assumes caller checked header presence)."""
    if not expected_token:
        return False
    candidate = extract_bearer_token(authorization_header)
    if candidate is None:
        return False
    return hmac.compare_digest(candidate, expected_token)
