"""Real-data build from FRED / ALFRED (task 8.9 CLI ``data build --source fred``).

Requires a FRED API key (``MACROSIGNAL_FRED_API_KEY`` or ``FRED_API_KEY``).  The key is checked
before any request is made; a missing key raises
:class:`~macrosignal.data.fred.MissingCredentialError` with an actionable message.

For each requested series the builder fetches metadata and the **initial-release** history (first
vintage of every observation, never the latest revision), lets the HTTP client persist every raw
response as a raw snapshot, and registers one ``normalized`` artifact per series containing the
normalized metadata and observations with their availability stamps and snapshot ids.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from macrosignal.artifacts import ArtifactKind, ArtifactRecord, ArtifactRegistry, dump_json_bytes
from macrosignal.data.fred import FredClient, MissingCredentialError
from macrosignal.data.fred_metadata import fetch_series_metadata
from macrosignal.data.fred_observations import fetch_initial_releases
from macrosignal.data.http import HttpClient
from macrosignal.domain.manifest import stable_hash

MISSING_KEY_MESSAGE = (
    "FRED_API_KEY is not configured. Set MACROSIGNAL_FRED_API_KEY (or FRED_API_KEY) in the "
    "environment or a local, untracked .env file. To run without credentials use the offline "
    "free-research demo: `macrosignal demo`."
)


def build_fred_data(
    registry: ArtifactRegistry,
    api_key: SecretStr | str | None,
    series_ids: Sequence[str],
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    limit: int | None = None,
) -> list[ArtifactRecord]:
    key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
    if not key:
        raise MissingCredentialError(MISSING_KEY_MESSAGE)
    if not series_ids:
        raise ValueError("no series requested")
    http = HttpClient("fred", transport=transport, registry=registry, clock=clock)
    out: list[ArtifactRecord] = []
    try:
        client = FredClient(http, key)
        for sid in series_ids:
            retrieved_at = clock()
            meta = fetch_series_metadata(client, sid, retrieved_at)
            obs = fetch_initial_releases(client, meta, retrieved_at, limit=limit)
            payload = {
                "metadata": meta.model_dump(mode="json"),
                "observations": [o.model_dump(mode="json") for o in obs],
            }
            digest = stable_hash(payload).split(":")[1][:12]
            out.append(
                registry.register(
                    ArtifactKind.NORMALIZED,
                    f"fred_{sid.lower()}_{digest}",
                    {
                        "metadata.json": dump_json_bytes(payload["metadata"]),
                        "observations.json": dump_json_bytes(payload["observations"]),
                    },
                    created_at=retrieved_at,
                    source="fred",
                    metadata={"series_id": sid, "n_observations": len(obs), "stage": "initial"},
                )
            )
    finally:
        http.close()
    return out
