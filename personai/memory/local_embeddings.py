"""Optional, offline Chinese embeddings with bounded token chunks and CPU inference."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from personai.config import get_personai_dir

MODEL_NAME = 'BAAI/bge-small-zh-v1.5'
MODEL_REPO = 'Qdrant/bge-small-zh-v1.5'
MODEL_REVISION = '46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59'
# Version pooling as well as weights: vectors from a different pipeline cannot mix.
API_MODEL = 'bge-small-zh-v1.5-chunked-v1'
PROVIDER_ID = 'local-bge-small-zh-v1.5'
DIMENSIONS = 512
CHUNK_TOKENS = 448
MAX_TEXTS = 16
MAX_CHARS = 8000
MODEL_FILES = ('model_optimized.onnx', 'config.json', 'ort_config.json', 'tokenizer.json',
               'tokenizer_config.json', 'special_tokens_map.json', 'vocab.txt')


def uses_local_model(config) -> bool:
    return (config.model == API_MODEL and urlsplit(config.base_url).hostname == '127.0.0.1')


def model_directory(root: Path | None = None) -> Path:
    return (root or get_personai_dir()) / 'models' / 'embeddings' / 'bge-small-zh-v1.5'


def model_ready(root: Path | None = None) -> bool:
    folder = model_directory(root)
    try:
        manifest = json.loads((folder / 'installed.json').read_text('utf-8'))
        return (manifest.get('revision') == MODEL_REVISION
                and all((folder / name).is_file() and (folder / name).stat().st_size > 0 for name in MODEL_FILES)
                and (folder / 'model_optimized.onnx').stat().st_size == manifest.get('modelBytes'))
    except (OSError, ValueError, TypeError):
        return False


def download_model(root: Path | None = None) -> dict:
    """Explicit setup only. Neither import nor application startup calls this."""
    from huggingface_hub import snapshot_download
    from personai.config import atomic_write_json
    folder = model_directory(root)
    snapshot_download(MODEL_REPO, revision=MODEL_REVISION, local_dir=folder,
                      allow_patterns=list(MODEL_FILES), max_workers=2)
    model = folder / 'model_optimized.onnx'
    digest = hashlib.sha256()
    with model.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    manifest = {'revision': MODEL_REVISION, 'modelBytes': model.stat().st_size,
                'sha256': digest.hexdigest(), 'apiModel': API_MODEL}
    atomic_write_json(folder / 'installed.json', manifest)
    return manifest


class LocalEmbeddingEncoder:
    """One CPU model, small inference batches, no checkpoint network access."""
    def __init__(self, root: Path | None = None):
        if not model_ready(root):
            raise RuntimeError('local_embedding_model_not_installed')
        from fastembed import TextEmbedding
        from tokenizers import Tokenizer
        folder = model_directory(root)
        self._tokenizer = Tokenizer.from_file(str(folder / 'tokenizer.json'))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        self._model = TextEmbedding(model_name=MODEL_NAME, specific_model_path=str(folder),
                                    cache_dir=str(folder.parent / 'cache'), local_files_only=True,
                                    providers=['CPUExecutionProvider'], threads=2,
                                    enable_cpu_mem_arena=False)
        self._condition = threading.Condition()
        self._active = False
        self._query_waiters = 0

    def _chunks(self, text: str) -> list[tuple[str, int]]:
        encoded = self._tokenizer.encode(text, add_special_tokens=False)
        if not encoded.ids:
            return [(text, 1)]
        parts = []
        for offset in range(0, len(encoded.ids), CHUNK_TOKENS):
            end = min(len(encoded.ids), offset + CHUNK_TOKENS)
            first_char = encoded.offsets[offset][0]
            last_char = encoded.offsets[end - 1][1]
            parts.append((text[first_char:last_char], end - offset))
        return parts

    def embed(self, texts: list[str], *, should_stop=lambda: False, timeout=18.0, query=False) -> tuple[list[list[float]], int]:
        import numpy as np
        if (not isinstance(texts, list) or not 1 <= len(texts) <= MAX_TEXTS
                or any(not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS for text in texts)):
            raise ValueError('invalid_embedding_input')
        deadline = time.monotonic() + timeout
        vectors, tokens = [], 0
        def check():
            if should_stop() or time.monotonic() >= deadline:
                raise TimeoutError('local_embedding_cancelled_or_timed_out')
        for text in texts:
            check()
            chunks = self._chunks(text)
            pooled = np.zeros(DIMENSIONS, dtype=np.float64)
            for offset in range(0, len(chunks), 8):
                check()
                batch = chunks[offset:offset + 8]
                # Release between batches so a foreground query can share CPU with indexing.
                with self._condition:
                    self._query_waiters += int(query)
                    try:
                        while self._active or (not query and self._query_waiters):
                            check()
                            self._condition.wait(.05)
                        check()
                        self._active = True
                    finally:
                        self._query_waiters -= int(query)
                try:
                    check()
                    encoded = list(self._model.embed([part for part, _ in batch], batch_size=8))
                finally:
                    with self._condition:
                        self._active = False
                        self._condition.notify_all()
                check()
                if len(encoded) != len(batch):
                    raise ValueError('invalid_embedding_count')
                for vector, (_, weight) in zip(encoded, batch):
                    vector = np.asarray(vector, dtype=np.float64)
                    if vector.shape != (DIMENSIONS,) or not np.isfinite(vector).all():
                        raise ValueError('invalid_embedding_vector')
                    pooled += vector * weight
                    tokens += weight
            norm = float(np.linalg.norm(pooled))
            if not norm > 0:
                raise ValueError('empty_embedding_vector')
            vectors.append((pooled / norm).tolist())
        return vectors, tokens


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Install the optional local Chinese embedding model.')
    parser.add_argument('action', choices=['download'])
    parser.parse_args()
    print(json.dumps(download_model(), ensure_ascii=False))
