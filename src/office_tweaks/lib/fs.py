"""Навигация, поиск файлов и подтверждаемое безопасное удаление."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from .exceptions import DirectoryNotFoundError, InvalidCriteriaError, OfficeTweaksError


class FileCriterion(StrEnum):
    """Поддерживаемые способы сравнения имени файла."""

    EXTENSION = "extension"
    PREFIX = "prefix"
    SUFFIX = "suffix"
    CONTAINS = "contains"


@dataclass(frozen=True, slots=True)
class FileInfo:
    """Снимок сведений об обычном файле."""

    path: Path
    size: int
    modified: datetime


@dataclass(frozen=True, slots=True)
class DeletionResult:
    """Подробный статус одного удалённого файла."""

    path: Path
    size: int
    status: str


@dataclass(frozen=True, slots=True)
class DeletionPreview:
    """Неизменяемый список файлов, предложенных к удалению."""

    directory: Path
    files: tuple[FileInfo, ...]
    total_size: int


type ProgressCallback = Callable[[int, int], None]


def validate_directory(directory: Path) -> Path:
    """Возвращает канонический путь к существующему доступному каталогу."""
    try:
        resolved = directory.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise DirectoryNotFoundError(
            f"Каталог недоступен: {directory}: {error}"
        ) from error
    if not resolved.is_dir():
        raise DirectoryNotFoundError(f"Путь не является каталогом: {resolved}")
    return resolved


def _file_info(path: Path) -> FileInfo:
    try:
        stat = path.stat()
        return FileInfo(
            path, stat.st_size, datetime.fromtimestamp(stat.st_mtime).astimezone()
        )
    except OSError as error:
        raise OfficeTweaksError(f"Не удалось прочитать файл {path}: {error}") from error


def list_files(directory: Path) -> tuple[FileInfo, ...]:
    """Возвращает сведения об обычных файлах верхнего уровня каталога."""
    resolved = validate_directory(directory)
    try:
        paths = sorted(
            (
                path
                for path in resolved.iterdir()
                if path.is_file() and not path.is_symlink()
            ),
            key=lambda path: path.name.casefold(),
        )
    except OSError as error:
        raise OfficeTweaksError(
            f"Не удалось прочитать каталог {resolved}: {error}"
        ) from error
    return tuple(_file_info(path) for path in paths)


def find_files(
    directory: Path, criterion: FileCriterion | str, value: str
) -> DeletionPreview:
    """Находит файлы по критерию и формирует предпросмотр без удаления."""
    resolved = validate_directory(directory)
    try:
        selected_criterion = FileCriterion(criterion)
    except ValueError as error:
        raise InvalidCriteriaError(
            f"Неизвестный критерий поиска: {criterion}"
        ) from error
    normalized = value.strip().casefold()
    if not normalized:
        raise InvalidCriteriaError("Введите непустое значение критерия")
    if selected_criterion is FileCriterion.EXTENSION:
        normalized = normalized.removeprefix(".")
        if not normalized or any(separator in normalized for separator in ("/", "\\")):
            raise InvalidCriteriaError(
                "Расширение должно содержать только имя расширения"
            )

    def matches(info: FileInfo) -> bool:
        name = info.path.name.casefold()
        stem = info.path.stem.casefold()
        return {
            FileCriterion.EXTENSION: info.path.suffix.casefold() == f".{normalized}",
            FileCriterion.PREFIX: stem.startswith(normalized),
            FileCriterion.SUFFIX: stem.endswith(normalized),
            FileCriterion.CONTAINS: normalized in name,
        }[selected_criterion]

    matched = tuple(info for info in list_files(resolved) if matches(info))
    return DeletionPreview(resolved, matched, sum(info.size for info in matched))


def delete_files(
    preview: DeletionPreview, progress: ProgressCallback | None = None
) -> tuple[DeletionResult, ...]:
    """Удаляет предпросмотренные файлы и возвращает статус каждого удаления."""
    directory = validate_directory(preview.directory)
    candidates = preview.files
    if any(info.path.parent != directory for info in candidates):
        raise OfficeTweaksError("Предпросмотр содержит файл вне рабочего каталога")
    for info in candidates:
        if info.path.is_symlink() or not info.path.is_file():
            raise OfficeTweaksError(f"Файл изменился или недоступен: {info.path}")

    deleted: list[DeletionResult] = []
    total = len(candidates)
    for info in candidates:
        try:
            info.path.unlink()
        except OSError as error:
            raise OfficeTweaksError(
                f"Не удалось удалить {info.path}: {error}"
            ) from error
        status = f"Удалён файл {info.path}; размер {info.size} байт"
        deleted.append(DeletionResult(info.path, info.size, status))
        if progress is not None:
            progress(len(deleted), total)
    return tuple(deleted)
