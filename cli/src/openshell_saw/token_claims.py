"""Read unverified OIDC identity claims for display and owner selection."""

import base64
import json
import sys
from pathlib import Path


def decode_jwt_payload(token):
    try:
        payload = token.split(".")[1]
        decoded = base64.b64decode(payload + "=" * (-len(payload) % 4),
                                   altchars=b"-_", validate=True)
        claims = json.loads(decoded)
        return claims if isinstance(claims, dict) else {}
    except (AttributeError, IndexError, ValueError):
        return {}


def token_claims(token_dir):
    try:
        token = json.loads((Path(token_dir) / "token.json").read_bytes())
        return decode_jwt_payload(token["access_token"])
    except (OSError, KeyError, TypeError, ValueError):
        return {}


if __name__ == "__main__":
    claims = token_claims(sys.argv[1]) if sys.argv[1:] else decode_jwt_payload(sys.stdin.read().strip())
    if not claims:
        sys.exit("Could not read identity claims from the OIDC access token.")
    print(json.dumps(claims))
