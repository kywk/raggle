"""Optional embedding provider contract reserved for a future search version."""

from collections.abc import Sequence
from typing import Protocol


class EmbeddingProvider(Protocol):
    """A batch provider compatible with the OpenAI /embeddings contract."""

    def embed(self, texts: Sequence[str], /) -> Sequence[Sequence[float]]:
        """Return one vector per input, in the same order."""
        ...
