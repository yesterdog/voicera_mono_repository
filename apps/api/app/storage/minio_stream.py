"""Stream MinIO objects through the API (call recordings, simulator audio)."""

from __future__ import annotations

from typing import Iterator

from fastapi.responses import StreamingResponse

from app.storage.minio_client import MinIOStorage


def artifact_content_type(object_name: str, default: str) -> str:
    if object_name.endswith(".wav"):
        return "audio/wav"
    if object_name.endswith(".mp3"):
        return "audio/mpeg"
    if object_name.endswith(".txt"):
        return "text/plain; charset=utf-8"
    return default


def stream_minio_object(
    storage: MinIOStorage, bucket_name: str, object_name: str, content_type: str
) -> StreamingResponse:
    """Stream one object. The caller supplies the storage client (and so owns its lifecycle)."""

    def iterator() -> Iterator[bytes]:
        response = storage.client.get_object(bucket_name, object_name)
        try:
            for chunk in response.stream(32 * 1024):
                yield chunk
        finally:
            response.close()
            response.release_conn()

    return StreamingResponse(iterator(), media_type=content_type)
