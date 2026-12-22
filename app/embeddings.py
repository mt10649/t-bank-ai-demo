"""Turns text into 384-number embeddings with all-MiniLM-L6-v2, run locally.

The model is downloaded from Hugging Face on first use (about 90 MB) and
cached in ~/.cache/huggingface after that.

Checked in the installed sentence-transformers 6.3.0 source
(sentence_transformer/model.py): SentenceTransformer.encode() and
get_embedding_dimension(). For a model without prompts, such as this one,
encode(), encode_query() and encode_document() give the same embeddings.
"""

from sentence_transformers import SentenceTransformer

from app.store.base import EMBEDDING_DIMENSIONS

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"


class Embedder:
    def __init__(self, model_name: str = MODEL_NAME) -> None:
        self._model_name = model_name
        self._model: SentenceTransformer | None = None

    def _loaded(self) -> SentenceTransformer:
        if self._model is None:
            model = SentenceTransformer(self._model_name)
            dimensions = model.get_embedding_dimension()
            if dimensions != EMBEDDING_DIMENSIONS:
                raise ValueError(
                    f"{self._model_name} makes {dimensions}-dimension embeddings, "
                    f"expected {EMBEDDING_DIMENSIONS}"
                )
            self._model = model
        return self._model

    @property
    def max_seq_length(self) -> int | None:
        """Word pieces the model reads; anything longer is cut off.

        A property in sentence-transformers 6.3.0 (base/model.py); None if the
        model doesn't say."""
        return self._loaded().max_seq_length

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._loaded().encode(texts, convert_to_numpy=True)
        return [[float(x) for x in vector] for vector in vectors]
