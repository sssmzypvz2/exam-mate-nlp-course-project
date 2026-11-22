import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.parsers import SUPPORTED, AnalysisError, validate_file
from app.question_service import ScopeServiceError


@dataclass
class StoredFile:
    id: UUID
    filename: str
    path: Path
    sha256: str
    retained: bool = False

    def discard(self):
        if not self.retained:
            self.path.unlink(missing_ok=True)


class FileStorage:
    def __init__(self, cfg: Settings):
        self.cfg = cfg

    async def save(self, file):
        filename = (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(filename).suffix.lower()
        path = None
        try:
            if suffix not in SUPPORTED:
                raise ScopeServiceError("Unsupported file type", 415)
            self.cfg.upload_dir.mkdir(parents=True, exist_ok=True)
            identifier = uuid4()
            path = (self.cfg.upload_dir / f"{identifier}{suffix}").resolve()
            digest = hashlib.sha256()
            total = 0
            with path.open("xb") as stream:
                while part := await file.read(1024 * 1024):
                    total += len(part)
                    if total > self.cfg.max_upload_mb * 1024 * 1024:
                        raise ScopeServiceError("File too large", 413)
                    digest.update(part)
                    await run_in_threadpool(stream.write, part)
            if not total:
                raise ScopeServiceError("Empty file", 422)
            try:
                await run_in_threadpool(validate_file, path, self.cfg)
            except AnalysisError as exc:
                raise ScopeServiceError(exc.code, 422) from exc
            return StoredFile(identifier, filename, path, digest.hexdigest())
        except BaseException:
            if path is not None:
                path.unlink(missing_ok=True)
            raise
        finally:
            await file.close()
