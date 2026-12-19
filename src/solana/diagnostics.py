"""Safe summaries for wallet diagnostics and submission errors."""

import base58


def public_id(value: object, *, size: int = 32) -> str:
    """Return a compact, canonical base58 identifier. Never pass secret fields."""
    full = full_public_id(value, size=size)
    return full if full == "<redacted>" else f"{full[:4]}…{full[-4:]}"


def full_public_id(value: object, *, size: int = 32) -> str:
    """Return a complete public identifier or redact it; never pass secret fields."""
    if size in (32, 64) and type(value) is str and size <= len(value) <= (44 if size == 32 else 88):
        try:
            raw = base58.b58decode(value)
            if len(raw) == size and base58.b58encode(raw).decode("ascii") == value:
                return value
        except ValueError:
            pass
    return "<redacted>"


def submission_failure(response: dict) -> dict:
    """Project a raw RPC response onto the safe, caller-facing failure schema.

    Keep the error envelope and the kind of ``data`` field, not arbitrary RPC
    contents. Only known unsigned counters may cross this boundary. The raw
    response remains unchanged for internal processing and must not be logged.
    """
    failure: dict[str, object] = {}
    if response.get("jsonrpc") == "2.0":
        failure["jsonrpc"] = "2.0"
    if response.get("id") == 1:
        failure["id"] = 1
    error = response.get("error")
    if isinstance(error, dict):
        detail: dict[str, object] = {"message": "Transaction submission failed"}
        code = error.get("code")
        if type(code) is int and -32768 <= code <= 32767:
            detail["code"] = code
        if "data" in error:
            # RPCs may attach an object containing signed bytes and program logs.
            data = error["data"]
            if isinstance(data, dict):
                counters: dict[str, int] = {}
                for name in ("unitsConsumed", "numSlotsBehind"):
                    count = data.get(name)
                    if type(count) is int and 0 <= count < 1 << 64:
                        counters[name] = count
                detail["data"] = counters
            else:
                detail["data"] = [] if isinstance(data, list) else "<redacted>"
        failure["error"] = detail
    else:
        failure["error"] = "Transaction submission failed"
    return failure
