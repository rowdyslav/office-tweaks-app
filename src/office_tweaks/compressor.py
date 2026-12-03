"""Пакетное сжатие изображений с сохранением исходных файлов."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .exceptions import ImageCompressionError
from .fs_manager import validate_directory

type ProgressCallback = Callable[[int, int], None]

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})


@dataclass(frozen=True, slots=True)
class CompressionReport:
    """Сводка исходного и итогового размера обработанных изображений."""

    processed: int
    original_bytes: int
    compressed_bytes: int

    @property
    def saved_bytes(self) -> int:
        """Возвращает разницу размеров в байтах."""
        return self.original_bytes - self.compressed_bytes

    @property
    def saved_megabytes(self) -> float:
        """Возвращает разницу размеров в мебибайтах."""
        return self.saved_bytes / (1024 * 1024)

    @property
    def saved_percent(self) -> float:
        """Возвращает процент изменения размера относительно оригиналов."""
        if self.original_bytes == 0:
            return 0.0
        return self.saved_bytes / self.original_bytes * 100


def _validate_options(quality: int, scale: float | None) -> None:
    if not 1 <= quality <= 95:
        raise ImageCompressionError("Качество должно находиться в диапазоне от 1 до 95")
    if scale is not None and not 0 < scale <= 1:
        raise ImageCompressionError("Масштаб должен быть больше 0 и не больше 1")


def _validate_source(source: Path) -> Path:
    try:
        resolved = source.expanduser().resolve(strict=True)
    except OSError as error:
        raise ImageCompressionError(
            f"Изображение недоступно: {source}: {error}"
        ) from error
    if not resolved.is_file() or resolved.suffix.casefold() not in IMAGE_EXTENSIONS:
        raise ImageCompressionError(
            f"Ожидалось изображение JPEG, PNG или WEBP: {source}"
        )
    return resolved


def compress_image(source: Path, quality: int = 80, scale: float | None = None) -> Path:
    """Сохраняет оптимизированную копию изображения в подкаталог compressed."""
    _validate_options(quality, scale)
    resolved = _validate_source(source)
    destination_directory = resolved.parent / "compressed"
    destination = destination_directory / resolved.name
    image_format = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".png": "PNG",
        ".webp": "WEBP",
    }[resolved.suffix.casefold()]
    try:
        destination_directory.mkdir(exist_ok=True)
        with Image.open(resolved) as opened:
            image = ImageOps.exif_transpose(opened)
            if scale is not None and scale < 1:
                dimensions = tuple(max(1, round(size * scale)) for size in image.size)
                image = image.resize(dimensions, Image.Resampling.LANCZOS)
            options: dict[str, int | bool]
            if image_format == "JPEG":
                if image.mode != "RGB":
                    image = image.convert("RGB")
                options = {"quality": quality, "optimize": True, "progressive": True}
            elif image_format == "PNG":
                options = {"optimize": True, "compress_level": 9}
            else:
                options = {"quality": quality, "method": 6}
            image.save(destination, format=image_format, **options)
    except Exception as error:
        raise ImageCompressionError(f"Не удалось сжать {resolved}: {error}") from error
    return destination


def _collect_sources(sources: Iterable[Path] | Path) -> tuple[Path, ...]:
    if isinstance(sources, Path):
        if sources.is_dir():
            directory = validate_directory(sources)
            return tuple(
                path
                for path in sorted(
                    directory.iterdir(), key=lambda item: item.name.casefold()
                )
                if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS
            )
        return (sources,)
    return tuple(dict.fromkeys(sources))


def compress_images(
    sources: Iterable[Path] | Path,
    quality: int = 80,
    scale: float | None = None,
    progress: ProgressCallback | None = None,
) -> CompressionReport:
    """Сжимает список файлов либо изображения верхнего уровня каталога."""
    _validate_options(quality, scale)
    paths = _collect_sources(sources)
    original_bytes = 0
    compressed_bytes = 0
    processed = 0
    for source in paths:
        resolved = _validate_source(source)
        try:
            original_bytes += resolved.stat().st_size
            destination = compress_image(resolved, quality, scale)
            compressed_bytes += destination.stat().st_size
        except ImageCompressionError:
            raise
        except OSError as error:
            raise ImageCompressionError(
                f"Не удалось получить размер {resolved}: {error}"
            ) from error
        processed += 1
        if progress is not None:
            progress(processed, len(paths))
    return CompressionReport(processed, original_bytes, compressed_bytes)
