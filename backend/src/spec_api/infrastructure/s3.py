"""Adaptateur S3 (RustFS en local) et lecture du zip du dépôt analysé."""

from __future__ import annotations

import asyncio
import hashlib
import json
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from spec_api.application.ports import ArtifactStore, SourceExcerpt, ZipInfo
from spec_api.domain.errors import InvalidInputError, NotFoundError, UpstreamError

MAX_ZIP_FILES = 50_000
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_TEXT_FILE_BYTES = 1024 * 1024
MAX_LINE_CHARS = 2000
CACHED_ARCHIVES = 8


class S3ArtifactStore:
    def __init__(self, *, endpoint_url: str, bucket: str, region: str) -> None:
        self.bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region,
            config=Config(
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3},
                connect_timeout=5,
                read_timeout=30,
                max_pool_connections=32,
            ),
        )

    async def _call(self, func: Any, /, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(func, **kwargs)
        except ClientError:
            raise
        except BotoCoreError as exc:
            raise UpstreamError(f"Stockage S3 injoignable : {type(exc).__name__}") from exc

    @staticmethod
    def _missing(exc: ClientError) -> bool:
        return exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound", "NoSuchBucket")

    async def ensure_bucket(self) -> None:
        try:
            await self._call(self._client.head_bucket, Bucket=self.bucket)
        except ClientError:
            await self._call(self._client.create_bucket, Bucket=self.bucket)

    async def put_text(self, key: str, text: str, content_type: str = "text/markdown; charset=utf-8") -> None:
        try:
            await self._call(
                self._client.put_object,
                Bucket=self.bucket,
                Key=key,
                Body=text.encode("utf-8"),
                ContentType=content_type,
            )
        except ClientError as exc:
            raise UpstreamError("Écriture sur le stockage S3 refusée.") from exc

    async def get_text(self, key: str) -> str | None:
        def read() -> bytes:
            return bytes(self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read())

        try:
            data: bytes = await self._call(read)
            return data.decode("utf-8", errors="replace")
        except ClientError as exc:
            if self._missing(exc):
                return None
            raise UpstreamError("Lecture sur le stockage S3 refusée.") from exc

    async def get_json(self, key: str) -> Any | None:
        text = await self.get_text(key)
        if text is None:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    async def exists(self, key: str) -> bool:
        try:
            await self._call(self._client.head_object, Bucket=self.bucket, Key=key)
            return True
        except ClientError:
            return False

    async def list_keys(self, prefix: str) -> list[str]:
        def collect() -> list[str]:
            keys: list[str] = []
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                keys += [item["Key"] for item in page.get("Contents", [])]
            return keys

        try:
            return list(await self._call(collect))
        except ClientError as exc:
            if self._missing(exc):
                return []
            raise UpstreamError("Lecture sur le stockage S3 refusée.") from exc

    async def upload_file(self, key: str, path: Path) -> None:
        try:
            await self._call(self._client.upload_file, Filename=str(path), Bucket=self.bucket, Key=key)
        except (ClientError, boto3.exceptions.S3UploadFailedError) as exc:
            raise UpstreamError("Dépôt du fichier sur le stockage S3 refusé.") from exc

    async def download_file(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await self._call(self._client.download_file, Bucket=self.bucket, Key=key, Filename=str(path))
        except ClientError as exc:
            if self._missing(exc):
                raise NotFoundError("Fichier introuvable sur le stockage.") from exc
            raise UpstreamError("Lecture sur le stockage S3 refusée.") from exc

    async def delete_prefix(self, prefix: str) -> None:
        keys = await self.list_keys(prefix)
        for start in range(0, len(keys), 500):
            batch = [{"Key": key} for key in keys[start : start + 500]]
            try:
                await self._call(
                    self._client.delete_objects, Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True}
                )
            except ClientError as exc:
                raise UpstreamError("Suppression sur le stockage S3 refusée.") from exc

    async def delete(self, key: str) -> None:
        try:
            await self._call(self._client.delete_object, Bucket=self.bucket, Key=key)
        except ClientError as exc:
            raise UpstreamError("Suppression sur le stockage S3 refusée.") from exc

    async def ping(self) -> None:
        await self._call(self._client.head_bucket, Bucket=self.bucket)


def _file_infos(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    return [info for info in archive.infolist() if not info.is_dir()]


def _escapes(filename: str) -> bool:
    """Chemin absolu ou qui remonte au-dessus de la racine de l'archive."""
    name = filename.replace("\\", "/")
    return name.startswith("/") or ".." in PurePosixPath(name).parts or (len(name) > 1 and name[1] == ":")


def _strip_depth(infos: list[zipfile.ZipInfo]) -> int:
    """1 si l'archive a un unique dossier racine (zipball GitHub), comme le fait le worker."""
    tops = {PurePosixPath(info.filename).parts[0] for info in infos if info.filename}
    nested = all(len(PurePosixPath(info.filename).parts) > 1 for info in infos)
    return 1 if len(tops) == 1 and nested else 0


class ZipRepoArchive:
    """Lit les fichiers directement dans le zip : rien n'est extrait sur le disque ni exécuté."""

    def __init__(self, store: ArtifactStore, cache_dir: Path) -> None:
        self._store = store
        self._dir = cache_dir / "archives"
        self._locks: dict[str, asyncio.Lock] = {}

    def inspect(self, path: Path) -> ZipInfo:
        if not zipfile.is_zipfile(path):
            raise InvalidInputError("Le fichier déposé n'est pas une archive zip valide.")
        try:
            with zipfile.ZipFile(path) as archive:
                infos = _file_infos(archive)
        except zipfile.BadZipFile as exc:
            raise InvalidInputError("Archive zip illisible.") from exc
        total = sum(info.file_size for info in infos)
        if not infos:
            raise InvalidInputError("L'archive est vide.")
        outside = [info.filename for info in infos if _escapes(info.filename)]
        if outside:
            raise InvalidInputError(
                f"Archive refusée : {len(outside)} fichier(s) sortent du dossier du dépôt "
                f"(par exemple « {outside[0][:80]} »). Recréez le zip depuis la racine du dépôt."
            )
        if len(infos) > MAX_ZIP_FILES:
            raise InvalidInputError(f"Trop de fichiers dans l'archive ({len(infos)}).")
        if total > MAX_UNCOMPRESSED_BYTES:
            raise InvalidInputError("Archive trop volumineuse une fois décompressée (plus de 1 Go).")
        return ZipInfo(files=len(infos), uncompressed_bytes=total)

    async def _local(self, zip_key: str) -> Path:
        path = self._dir / f"{hashlib.sha256(zip_key.encode()).hexdigest()[:32]}.zip"
        lock = self._locks.setdefault(zip_key, asyncio.Lock())
        async with lock:
            if not path.exists():
                partial = path.with_suffix(".part")
                await self._store.download_file(zip_key, partial)
                partial.replace(path)
                self._prune(keep=path)
            else:
                path.touch()
        return path

    def _prune(self, keep: Path) -> None:
        archives = sorted(self._dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in archives[CACHED_ARCHIVES:]:
            if old != keep:
                old.unlink(missing_ok=True)

    async def read_excerpt(self, zip_key: str, path: str, first_line: int, last_line: int) -> SourceExcerpt:
        local = await self._local(zip_key)
        return await asyncio.to_thread(self._read, local, path, first_line, last_line)

    @staticmethod
    def _read(local: Path, path: str, first_line: int, last_line: int) -> SourceExcerpt:
        with zipfile.ZipFile(local) as archive:
            infos = _file_infos(archive)
            strip = _strip_depth(infos)
            target = None
            for info in infos:
                if "/".join(PurePosixPath(info.filename).parts[strip:]) == path:
                    target = info
                    break
            if target is None or stat.S_ISLNK(target.external_attr >> 16):
                raise NotFoundError(f"Fichier introuvable dans le dépôt : {path}")
            if target.file_size > MAX_TEXT_FILE_BYTES:
                raise InvalidInputError("Fichier trop volumineux pour être affiché.")
            data = archive.read(target)
        if b"\x00" in data[:8192]:
            raise InvalidInputError("Fichier binaire : pas d'aperçu.")
        lines = data.decode("utf-8", errors="replace").splitlines()
        first = min(first_line, max(len(lines), 1))
        last = min(last_line, len(lines))
        return SourceExcerpt(
            path=path,
            first_line=first,
            last_line=last,
            total_lines=len(lines),
            lines=[line[:MAX_LINE_CHARS] for line in lines[first - 1 : last]],
            truncated=last < len(lines) or first > 1,
        )
